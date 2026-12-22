"""Vision-language model readers for door-number plates and doors.

The readers return PaddleOCR 2.x shaped lines (`[[[polygon, (text, confidence)], ...]]`),
so `DoorNumberOCR` wraps them like every reader in `core.ocr_backends`. The model is
asked for every house or door number in the tile with a box and a legibility flag.
`GatewayReader.doors` asks instead for every entrance in a wide tile, for the door
inventory of docs/agents/door-sequence-plan.md.
Each model is asked for boxes in the convention it was trained on, both on a 0-1000
scale: Gemini's and Gemma's `box_2d` is `[ymin, xmin, ymax, xmax]`, Qwen-VL's `bbox_2d`
is `[x1, y1, x2, y2]`. They are converted to pixels here. Confidence is categorical: a
clearly legible plate is 0.99, an unclear one 0.70.

`GeminiReader` calls a Gemini model on Vertex AI (Google Cloud project, service-account
key, optional proxy). `LocalVLMReader` calls an OpenAI-compatible chat endpoint on the
local machine, such as llama-server with a Qwen3-VL or Gemma 4 model. `GatewayReader` calls the
company's OpenAI-compatible AI gateway (LiteLLM). No reader is given coordinates, labels
or registry data: only the image and a fixed instruction.
"""

import base64
import json
import logging
import math
import re
import threading
from dataclasses import asdict, dataclass
from io import BytesIO
from ipaddress import ip_address
from urllib.parse import urlsplit

import numpy as np
import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

# Flash is the cheap tier that still reads small text well; Flash-Lite is cheaper again
# and can be chosen with --model if it reads well enough.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_LOCATION = "global"
THINKING_LEVELS = ("minimal", "low", "medium", "high")
MEDIA_RESOLUTIONS = ("low", "medium", "high", "ultra_high")
DEFAULT_GATEWAY_MODEL = "gpt-6-luna"
# "omit" leaves the parameter out, for models or gateways that reject it.
REASONING_EFFORTS = ("omit", "none", "low", "medium", "high")
MAX_SIDE = 1024
MAX_PLATES = 20
MAX_TEXT_LENGTH = 24
BOX_SCALE = 1000
LEGIBLE_CONFIDENCE = 0.99
UNCLEAR_CONFIDENCE = 0.70
SURFACES = ("door", "gate", "wall", "mailbox", "other")
DOOR_KINDS = ("door", "gate", "garage", "shop", "other")
VISIBILITY = ("yes", "no", "unsure")
MAX_DOORS = 40
# Gemini finish reasons that mean the model declined to answer.
BLOCKED_FINISH_REASONS = {
    "SAFETY",
    "PROHIBITED_CONTENT",
    "BLOCKLIST",
    "SPII",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "RECITATION",
}

Line = list  # [polygon, (text, confidence)], as PaddleOCR 2.x returns it


def _plate_schema(box_key: str, *, bounded: bool) -> dict[str, object]:
    """Response schema; `bounded` adds the size limits that stop a local model rambling."""
    text: dict[str, object] = {"type": "string"}
    box: dict[str, object] = {"type": "array", "items": {"type": "integer"}}
    plates: dict[str, object] = {"type": "array"}
    if bounded:
        text["maxLength"] = MAX_TEXT_LENGTH
        box |= {"minItems": 4, "maxItems": 4}
        plates["maxItems"] = MAX_PLATES
    plates["items"] = {
        "type": "object",
        "properties": {
            "text": text,
            box_key: box,
            "on": {"type": "string", "enum": list(SURFACES)},
            "legible": {"type": "boolean"},
        },
        "required": ["text", box_key, "on", "legible"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"plates": plates},
        "required": ["plates"],
        "additionalProperties": False,
    }


def _instruction(box: str) -> str:
    return (
        "This is a street-level photo of building fronts. List every house or door number "
        "that is visible: numbers on doors, gates, walls, pillars or mailboxes, with their "
        "letter suffixes (12A) and prefixes such as LOTE 7 when printed. For each one give "
        f"the text exactly as printed, its {box} normalized to "
        f"0-{BOX_SCALE}, what it is on, and whether every character is clearly legible. Do "
        "not include phone numbers, postcodes, dates, years, licence plates, prices, "
        "street-name signs, shop names or the Google watermark. If a number is small or "
        "partly hidden, include your best reading with legible=false only when you can "
        "actually see its characters; never guess. Return an empty list when there is none."
    )


PLATE_SCHEMA = _plate_schema("box_2d", bounded=False)
INSTRUCTION = _instruction("box_2d as [ymin, xmin, ymax, xmax]")
DOOR_INSTRUCTION = (
    "This is a street-level photo of building fronts. List every entrance you can see, "
    "from left to right: house doors, gates, garage doors and shop entrances. For each "
    f"one give its box_2d as [ymin, xmin, ymax, xmax] normalized to 0-{BOX_SCALE} "
    "covering the whole door or gate including its frame, its kind, whether a house "
    "number is visible on or beside it, and that number's text if you can read it, "
    "otherwise an empty string. Do not list windows, balconies, vehicles or openings in "
    "fences without a gate. Return an empty list when there is none."
)
DOOR_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "doors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "box_2d": {"type": "array", "items": {"type": "integer"}},
                    "kind": {"type": "string", "enum": list(DOOR_KINDS)},
                    "number_visible": {"type": "string", "enum": list(VISIBILITY)},
                    "number_text": {"type": "string"},
                },
                "required": ["box_2d", "kind", "number_visible", "number_text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["doors"],
    "additionalProperties": False,
}
# Box conventions of the local model families: (key, order as written, x comes first).
BOX_FORMATS = {
    "qwen": ("bbox_2d", "[x1, y1, x2, y2]", True),
    "gemini": ("box_2d", "[ymin, xmin, ymax, xmax]", False),
}


def local_box_format(model: str) -> str:
    """Gemma is trained on Gemini's convention; other local models get Qwen-VL's."""
    return "gemini" if model.lower().startswith("gemma") else "qwen"


@dataclass
class ReaderUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Of `input_tokens`, those the gateway read from its prompt cache and those it wrote to
    # it. Only the gateway reader reports them; the other readers leave them at 0.
    cache_read_tokens: int = 0
    cache_written_tokens: int = 0
    refusals: int = 0
    invalid_responses: int = 0
    plates_dropped: int = 0
    doors_dropped: int = 0

    def as_dict(self) -> dict[str, int]:
        return {f"reader_{key}": value for key, value in asdict(self).items()}


def encode_jpeg(image: Image.Image, *, max_side: int = MAX_SIDE, quality: int = 90) -> bytes:
    """JPEG bytes of the image, scaled down so its longest side is at most `max_side`."""
    rgb = image.convert("RGB")
    longest = max(rgb.size)
    if longest > max_side:
        scale = max_side / longest
        rgb = rgb.resize(
            (max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale))),
            Image.Resampling.LANCZOS,
        )
    buffer = BytesIO()
    rgb.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def _box_edges(box: object, *, x_first: bool) -> tuple[float, float, float, float] | None:
    """(left, top, right, bottom) of a model box, clipped to the 0-1000 scale; None when
    it is not four finite numbers or has no area."""
    if (
        not isinstance(box, list)
        or len(box) != 4
        or any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in box)
        or any(not math.isfinite(value) for value in box)
    ):
        return None
    clipped = [min(BOX_SCALE, max(0, float(value))) for value in box]
    if x_first:
        left, top, right, bottom = clipped
    else:
        top, left, bottom, right = clipped
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def plate_lines(
    payload: object,
    width: int,
    height: int,
    *,
    box_key: str = "box_2d",
    x_first: bool = False,
) -> tuple[list[Line], int]:
    """Convert the model's plates into pixel lines; returns (lines, dropped_count).

    Invalid entries are dropped: empty or overlong text, a box that is not four
    numbers, or a box with no area. Boxes are clipped to the 0-1000 scale. A box is
    `[ymin, xmin, ymax, xmax]`, or `[x1, y1, x2, y2]` with `x_first`.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("plates"), list):
        return [], 0
    lines: list[Line] = []
    dropped = 0
    for item in payload["plates"][:MAX_PLATES]:
        if not isinstance(item, dict):
            dropped += 1
            continue
        text = item.get("text")
        edges = _box_edges(item.get(box_key), x_first=x_first)
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.strip()) > MAX_TEXT_LENGTH
            or edges is None
        ):
            dropped += 1
            continue
        left, top, right, bottom = edges
        confidence = LEGIBLE_CONFIDENCE if item.get("legible") is True else UNCLEAR_CONFIDENCE
        points = [
            [left * width / BOX_SCALE, top * height / BOX_SCALE],
            [right * width / BOX_SCALE, top * height / BOX_SCALE],
            [right * width / BOX_SCALE, bottom * height / BOX_SCALE],
            [left * width / BOX_SCALE, bottom * height / BOX_SCALE],
        ]
        lines.append([points, (text.strip(), confidence)])
    dropped += max(0, len(payload["plates"]) - MAX_PLATES)
    return lines, dropped


def door_records(payload: object) -> tuple[list[dict[str, object]], int]:
    """Convert the model's doors into records with a `[left, top, width, height]` box on
    a 0-1 scale, sorted by their left edge; returns (records, dropped_count).

    Entries with a malformed box or no area are dropped. An unknown kind or visibility
    becomes "other" or "unsure", and overlong number text is cleared.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("doors"), list):
        return [], 0
    records: list[tuple[float, dict[str, object]]] = []
    dropped = 0
    for item in payload["doors"][:MAX_DOORS]:
        edges = _box_edges(item.get("box_2d"), x_first=False) if isinstance(item, dict) else None
        if edges is None:
            dropped += 1
            continue
        left, top, right, bottom = (value / BOX_SCALE for value in edges)
        kind = item.get("kind")
        visible = item.get("number_visible")
        text = item.get("number_text")
        text = text.strip() if isinstance(text, str) else ""
        records.append(
            (
                left,
                {
                    # min() keeps a rounding error from pushing the box off the image.
                    "box": [left, top, min(right - left, 1 - left), min(bottom - top, 1 - top)],
                    "kind": kind if kind in DOOR_KINDS else "other",
                    "number_visible": visible if visible in VISIBILITY else "unsure",
                    "number_text": text if len(text) <= MAX_TEXT_LENGTH else "",
                },
            )
        )
    dropped += max(0, len(payload["doors"]) - MAX_DOORS)
    return [record for _, record in sorted(records, key=lambda item: item[0])], dropped


def bgr_array(image: Image.Image) -> np.ndarray:
    """An image as the blue-green-red array the readers take."""
    return np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])


def _parse_json(text: str) -> object | None:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _rgb(image: np.ndarray) -> Image.Image:
    return Image.fromarray(np.ascontiguousarray(image[:, :, ::-1]))


class GeminiReader:
    """Read plates with a Gemini model on Vertex AI."""

    def __init__(
        self,
        model: str = DEFAULT_GEMINI_MODEL,
        *,
        client=None,
        project: str = "",
        location: str = DEFAULT_GEMINI_LOCATION,
        credentials_file: str = "",
        proxy: str = "",
        thinking_level: str = "low",
        media_resolution: str = "high",
        timeout: float = 120,
        max_side: int = MAX_SIDE,
    ):
        if not model or len(model) > 64:
            raise ValueError("model must be a short model identifier")
        if thinking_level not in THINKING_LEVELS:
            raise ValueError(f"thinking_level must be one of {', '.join(THINKING_LEVELS)}")
        if media_resolution not in MEDIA_RESOLUTIONS:
            raise ValueError(f"media_resolution must be one of {', '.join(MEDIA_RESOLUTIONS)}")
        from google.genai import types

        if client is None:
            from google import genai

            credentials = None
            if credentials_file:
                from google.oauth2 import service_account

                credentials = service_account.Credentials.from_service_account_file(
                    credentials_file,
                    scopes=["https://www.googleapis.com/auth/cloud-platform"],
                )
                project = project or getattr(credentials, "project_id", "") or ""
            if not project:
                raise ValueError(
                    "set GOOGLE_CLOUD_PROJECT, or a service-account key that names its project"
                )
            client = genai.Client(
                vertexai=True,
                project=project,
                location=location or DEFAULT_GEMINI_LOCATION,
                credentials=credentials,
                http_options=types.HttpOptions(
                    timeout=int(timeout * 1000),
                    client_args={"proxy": proxy} if proxy else None,
                    retry_options=types.HttpRetryOptions(attempts=6, initial_delay=2, max_delay=60),
                ),
            )
        self.client = client
        self.model = model
        self.max_side = max_side
        # Gemini 2.5 models take a token budget; Gemini 3 models take a level.
        thinking = (
            types.ThinkingConfig(thinking_budget=0)
            if model.startswith("gemini-2.")
            else types.ThinkingConfig(thinking_level=types.ThinkingLevel(thinking_level.upper()))
        )
        self.media_resolution = types.PartMediaResolutionLevel(
            f"MEDIA_RESOLUTION_{media_resolution.upper()}"
        )
        self.config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=PLATE_SCHEMA,
            max_output_tokens=2048,
            thinking_config=thinking,
        )
        self.usage = ReaderUsage()
        self._lock = threading.Lock()  # readers are shared across worker threads

    def ocr(self, image: np.ndarray) -> list[list[Line]]:
        from google.genai import types

        rgb = _rgb(image)
        part = types.Part.from_bytes(
            data=encode_jpeg(rgb, max_side=self.max_side),
            mime_type="image/jpeg",
            media_resolution=types.PartMediaResolution(level=self.media_resolution),
        )
        response = self.client.models.generate_content(
            model=self.model, contents=[part, INSTRUCTION], config=self.config
        )
        usage = getattr(response, "usage_metadata", None)
        candidates = getattr(response, "candidates", None) or []
        finish = getattr(candidates[0], "finish_reason", None) if candidates else None
        finish_name = getattr(finish, "name", str(finish or ""))
        prompt_feedback = getattr(response, "prompt_feedback", None)
        blocked = finish_name in BLOCKED_FINISH_REASONS or bool(
            getattr(prompt_feedback, "block_reason", None)
        )
        text = None if blocked else getattr(response, "text", None)
        payload = _parse_json(text) if isinstance(text, str) else None
        lines, dropped = (
            plate_lines(payload, rgb.width, rgb.height) if payload is not None else ([], 0)
        )
        with self._lock:
            self.usage.calls += 1
            self.usage.input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
            self.usage.output_tokens += int(getattr(usage, "candidates_token_count", 0) or 0) + int(
                getattr(usage, "thoughts_token_count", 0) or 0
            )
            self.usage.refusals += blocked
            self.usage.invalid_responses += not blocked and payload is None
            self.usage.plates_dropped += dropped
        return [lines]


def _require_loopback(url: str) -> None:
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    try:
        is_loopback = hostname.lower() == "localhost" or ip_address(hostname).is_loopback
    except ValueError:
        is_loopback = False
    if parsed.scheme != "http" or not is_loopback:
        raise ValueError("local model URL must be an http loopback address")


class LocalVLMReader:
    """Read plates through an OpenAI-compatible chat endpoint on this machine."""

    def __init__(
        self,
        chat_url: str,
        model: str,
        *,
        session=None,
        timeout: float = 600,
        max_side: int = MAX_SIDE,
        box_format: str | None = None,
    ):
        _require_loopback(chat_url)
        if not model or len(model) > 128:
            raise ValueError("model must be a short model identifier")
        box_format = box_format or local_box_format(model)
        if box_format not in BOX_FORMATS:
            raise ValueError(f"box_format must be one of {', '.join(BOX_FORMATS)}")
        self.box_key, box_order, self.x_first = BOX_FORMATS[box_format]
        # llama-server turns the schema into a grammar, so its limits bound what the
        # model can generate.
        self.schema = _plate_schema(self.box_key, bounded=True)
        self.instruction = _instruction(f"{self.box_key} as {box_order}")
        self.chat_url = chat_url
        self.model = model
        self.timeout = timeout
        self.max_side = max_side
        if session is None:
            session = requests.Session()
            session.trust_env = False  # never send loopback traffic through a proxy
        self.session = session
        self.usage = ReaderUsage()
        self._lock = threading.Lock()

    def ocr(self, image: np.ndarray) -> list[list[Line]]:
        rgb = _rgb(image)
        encoded = base64.standard_b64encode(encode_jpeg(rgb, max_side=self.max_side)).decode(
            "ascii"
        )
        request = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 1024,
            # Models that can think first (Gemma 4, Qwen3.5) would spend the token limit
            # and minutes of CPU on it; templates without the switch ignore this.
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "plates", "strict": True, "schema": self.schema},
            },
            "messages": [
                {
                    "role": "user",
                    # Image first, as Qwen-VL and Gemma prompts are written.
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + encoded},
                        },
                        {"type": "text", "text": self.instruction},
                    ],
                }
            ],
        }
        response = self.session.post(self.chat_url, json=request, timeout=self.timeout)
        response.raise_for_status()
        data = response.json()
        usage = data.get("usage", {}) if isinstance(data, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            text = None
        payload = _parse_json(text) if isinstance(text, str) else None
        lines, dropped = (
            plate_lines(payload, rgb.width, rgb.height, box_key=self.box_key, x_first=self.x_first)
            if payload is not None
            else ([], 0)
        )
        with self._lock:
            self.usage.calls += 1
            self.usage.input_tokens += int(usage.get("prompt_tokens", 0) or 0)
            self.usage.output_tokens += int(usage.get("completion_tokens", 0) or 0)
            self.usage.invalid_responses += payload is None
            self.usage.plates_dropped += dropped
        return [lines]


class GatewayError(RuntimeError):
    """A gateway failure described without its URL, key, headers or response text."""


def gateway_chat_url(base_url: str) -> str:
    """Chat-completions URL of a gateway base URL, with or without `/v1`.

    HTTPS is required because the request carries the key; plain HTTP is accepted on
    loopback only.
    """
    parsed = urlsplit(base_url)
    if parsed.scheme != "https":
        try:
            _require_loopback(base_url)
        except ValueError:
            raise ValueError("AI_GATEWAY_BASE_URL must be an https URL") from None
    if not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("AI_GATEWAY_BASE_URL must be a plain base URL")
    base = base_url.rstrip("/").removesuffix("/chat/completions").removesuffix("/v1")
    return base + "/v1/chat/completions"


def _gateway_status(response) -> str:
    """HTTP status plus the short error code and parameter name, never the message."""
    parts = [f"HTTP {response.status_code}"]
    try:
        error = response.json()["error"]
        for key in ("type", "code", "param"):
            value = error.get(key)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,39}", value):
                parts.append(f"{key}={value}")
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    return " ".join(parts)


def _token_count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def cache_tokens(usage: dict) -> tuple[int, int]:
    """(tokens read from the prompt cache, tokens written to it) in a gateway's `usage`.

    Both are part of `prompt_tokens`. The gateway reports them at the top level, as
    Anthropic does, and in `prompt_tokens_details`, as OpenAI does; a gateway that reports
    one style only is read as well. Anything that is not a count counts as 0.
    """
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    read = max(
        _token_count(usage.get("cache_read_input_tokens")),
        _token_count(details.get("cached_tokens")),
    )
    written = max(
        _token_count(usage.get("cache_creation_input_tokens")),
        _token_count(details.get("cache_creation_tokens")),
        _token_count(details.get("cache_write_tokens")),
    )
    return read, written


class GatewayReader:
    """Read plates and doors with a vision model behind an OpenAI-compatible gateway
    (LiteLLM)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = DEFAULT_GATEWAY_MODEL,
        *,
        session=None,
        ca_file: str = "",
        reasoning_effort: str = "low",
        timeout: float = 120,
        max_side: int = MAX_SIDE,
    ):
        if not base_url or not api_key:
            raise ValueError("set AI_GATEWAY_BASE_URL and AI_GATEWAY_API_KEY")
        self.chat_url = gateway_chat_url(base_url)
        if not model or len(model) > 128:
            raise ValueError("model must be a short model identifier")
        if reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}")
        # GPT models have no documented box convention, so the order is spelled out; the
        # Stage 1 script checks it on a drawn plate.
        self.box_key, box_order, self.x_first = BOX_FORMATS["qwen"]
        self.schema = _plate_schema(self.box_key, bounded=False)
        self.instruction = _instruction(f"{self.box_key} as {box_order}")
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.timeout = timeout
        self.max_side = max_side
        if session is None:
            session = requests.Session()
            # HTTPS_PROXY on 402 is for Google only, and .netrc could replace the key.
            session.trust_env = False
            session.verify = ca_file or True
            retry = Retry(
                total=5,
                connect=2,
                backoff_factor=2,
                status_forcelist=(408, 429, 500, 502, 503, 504),
                allowed_methods=None,  # reading an image twice is harmless
                raise_on_status=False,
            )
            session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
        self.session = session
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.usage = ReaderUsage()
        self._lock = threading.Lock()

    def ocr(self, image: np.ndarray) -> list[list[Line]]:
        rgb = _rgb(image)
        payload, refused, usage = self._ask(rgb, self.instruction, "plates", self.schema)
        lines, dropped = (
            plate_lines(payload, rgb.width, rgb.height, box_key=self.box_key, x_first=self.x_first)
            if payload is not None
            else ([], 0)
        )
        self._count(usage, refused=refused, payload=payload, plates_dropped=dropped)
        return [lines]

    def doors(self, image: np.ndarray) -> list[dict[str, object]]:
        """Every entrance the model lists in a wide tile, as `door_records`."""
        payload, refused, usage = self._ask(_rgb(image), DOOR_INSTRUCTION, "doors", DOOR_SCHEMA)
        records, dropped = door_records(payload) if payload is not None else ([], 0)
        self._count(usage, refused=refused, payload=payload, doors_dropped=dropped)
        return records

    def chat(
        self,
        messages: list[dict[str, object]],
        name: str,
        schema: dict[str, object],
        *,
        max_tokens: int = 8192,
    ) -> tuple[object | None, bool]:
        """(answer as JSON or None, whether the model declined) for one turn of a
        conversation, counted in `usage`; failures raise GatewayError."""
        payload, refused, usage = self._send(messages, name, schema, max_tokens)
        self._count(usage, refused=refused, payload=payload)
        return payload, refused

    def image_part(self, image: Image.Image, *, max_side: int | None = None) -> dict[str, object]:
        """An image as a message content part, sent at high detail."""
        encoded = base64.standard_b64encode(
            encode_jpeg(image, max_side=max_side or self.max_side)
        ).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + encoded, "detail": "high"},
        }

    def _ask(
        self, rgb: Image.Image, instruction: str, name: str, schema: dict[str, object]
    ) -> tuple[object | None, bool, dict]:
        """(answer as JSON or None, whether the model declined, token usage) for one image
        and instruction; transport and HTTP failures raise GatewayError."""
        content = [self.image_part(rgb), {"type": "text", "text": instruction}]
        # 4096 is the name the gateway is known to take; includes the model's reasoning.
        return self._send([{"role": "user", "content": content}], name, schema, 4096)

    def _send(
        self,
        messages: list[dict[str, object]],
        name: str,
        schema: dict[str, object],
        max_tokens: int,
    ) -> tuple[object | None, bool, dict]:
        request: dict[str, object] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": True, "schema": schema},
            },
            "messages": messages,
        }
        if self.reasoning_effort != "omit":
            request["reasoning_effort"] = self.reasoning_effort
        try:
            response = self.session.post(
                self.chat_url,
                json=request,
                headers=self._headers,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except (requests.RequestException, OSError) as exc:
            # The original message names the gateway host.
            raise GatewayError(type(exc).__name__) from None
        if response.status_code != 200:
            raise GatewayError(_gateway_status(response))
        try:
            data = response.json()
        except ValueError:
            raise GatewayError("answer is not JSON") from None
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        try:
            choice = data["choices"][0]
            message = choice["message"]
            text = message.get("content")
            refused = bool(message.get("refusal")) or choice.get("finish_reason") == (
                "content_filter"
            )
        except (KeyError, IndexError, TypeError, AttributeError):
            text, refused = None, False
        payload = _parse_json(text) if isinstance(text, str) and not refused else None
        return payload, refused, usage

    def _count(self, usage: dict, *, refused: bool, payload: object, **dropped: int) -> None:
        with self._lock:
            self.usage.calls += 1
            self.usage.input_tokens += int(usage.get("prompt_tokens", 0) or 0)
            self.usage.output_tokens += int(usage.get("completion_tokens", 0) or 0)
            read, written = cache_tokens(usage)
            self.usage.cache_read_tokens += read
            self.usage.cache_written_tokens += written
            self.usage.refusals += refused
            self.usage.invalid_responses += not refused and payload is None
            for name, count in dropped.items():
                setattr(self.usage, name, getattr(self.usage, name) + count)
