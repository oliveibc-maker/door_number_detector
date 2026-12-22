"""Prompt-caching probe for the street agent's gateway. Step 1 of WP4 in
docs/agents/application-plan.md, phase 2.

Question: if the street agent marks the last content block of its conversation with a
Claude-style `cache_control`, does the gateway pass the marker on, and does it report the
tokens it read from the cache? The street agent re-sends the whole conversation on every
turn, so most of its 153 thousand input tokens per record are repeats.

The probe sends 5 calls through the same `GatewayReader.chat` path the agent uses, with
the agent's own instruction, response schema, model and reasoning effort, and synthetic
pictures only (no Street View, no map, no record, no coordinates):

- series `marked`, 3 calls: the conversation grows by one assistant turn and one picture
  per call, and the marker sits on the last block of the last message, as WP4 plans.
  Expected if caching works: call 1 writes the cache, calls 2 and 3 read the previous
  call's whole conversation from it.
- series `plain`, 2 calls with a different prefix and no marker: shows whether the gateway
  caches by itself (the control).

Without --confirm-spend it prints the plan and sends nothing. With it, the cost is about
40 thousand input tokens and a few thousand output tokens. It prints counts only: every
numeric field of each call's `usage`, in the shape the gateway returns it, and which
series show a cache read. It never prints the URL, the key, the pictures or the model's
text.

    uv run --locked --no-sync python scripts/cache_probe.py --confirm-spend
        --output PATH/cache-probe.json
"""

import argparse
import json
import random
import sys
import time
import uuid
from copy import deepcopy
from pathlib import Path

# The repository's own code must win over any installed copy.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

from PIL import Image, ImageDraw  # noqa: E402

from door_number_detector.core.config import Config  # noqa: E402
from door_number_detector.core.street_agent import (  # noqa: E402
    GATEWAY_TIMEOUT_S,
    INSTRUCTION,
    STEP_SCHEMA,
)
from door_number_detector.core.vlm_reader import GatewayError, GatewayReader  # noqa: E402

DEFAULT_MODEL = "Core: Claude Sonnet 5.5"
DEFAULT_EFFORT = "medium"  # the confirmation's setting (settings.json of its folder)
MARKED_CALLS = 3
PLAIN_CALLS = 2
MARKER = {"type": "ephemeral"}
PICTURE = 1000  # pixels on a side, as the agent's maps and views
OPENING_PICTURES = 3  # the agent opens with three maps


class ProbeReader(GatewayReader):
    """The agent's reader, keeping the raw `usage` of the last call."""

    last_usage: dict = {}

    def _count(self, usage: dict, **kwargs) -> None:  # type: ignore[override]
        self.last_usage = usage
        super()._count(usage, **kwargs)


def picture(nonce: str, index: int) -> Image.Image:
    """A synthetic picture, different for every run and index, so that no earlier run's
    cache can answer for it."""
    rng = random.Random(f"{nonce}:{index}")
    image = Image.new("RGB", (PICTURE, PICTURE), (rng.randrange(256),) * 3)
    draw = ImageDraw.Draw(image)
    for _ in range(60):
        x, y = rng.randrange(PICTURE), rng.randrange(PICTURE)
        w, h = rng.randrange(20, 250), rng.randrange(20, 250)
        colour = tuple(rng.randrange(256) for _ in range(3))
        draw.rectangle((x, y, x + w, y + h), fill=colour, outline=(0, 0, 0))
    draw.text((40, 40), f"synthetic probe picture {index} of run {nonce}", fill=(0, 0, 0))
    return image


def user(*parts: object) -> dict[str, object]:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": part} if isinstance(part, str) else part for part in parts
        ],
    }


def conversation(
    reader: GatewayReader, nonce: str, replies: list[str], *, marked: bool
) -> list[dict[str, object]]:
    """The messages of call `len(replies) + 1`: the agent's instruction as the system
    message, an opening turn with three pictures, then one assistant reply and one
    picture per earlier call. With `marked`, the last content block of the last message
    carries the marker and no other block does."""
    messages: list[dict[str, object]] = [
        {"role": "system", "content": f"Probe run {nonce}. Caching test.\n\n{INSTRUCTION}"},
        user(
            "This is a test of message caching, not a real record. The pictures are "
            "synthetic. Reply with the JSON step object only: action answer, number "
            "null, sure false, and a one-line reasoning.",
            *(reader.image_part(picture(nonce, i)) for i in range(OPENING_PICTURES)),
            "Reply now.",
        ),
    ]
    for turn, reply in enumerate(replies, start=1):
        messages.append({"role": "assistant", "content": reply})
        messages.append(
            user(
                f"Turn {turn + 1}: one more synthetic picture.",
                reader.image_part(picture(nonce, OPENING_PICTURES + turn)),
                "Reply again with the JSON step object only.",
            )
        )
    if marked:
        messages[-1]["content"][-1]["cache_control"] = dict(MARKER)  # type: ignore[index]
    return messages


def numbers(value: object, prefix: str = "") -> dict[str, float]:
    """Every numeric field of a `usage` dict, nested ones as `a.b`."""
    found: dict[str, float] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            found.update(numbers(item, f"{prefix}{key}."))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        found[prefix.rstrip(".")] = value
    return found


def cached_tokens(usage: dict[str, float]) -> float:
    """Tokens read from the cache, under the names LiteLLM and Anthropic use."""
    return max(
        (
            value
            for key, value in usage.items()
            if key.endswith("cached_tokens") or key.endswith("cache_read_input_tokens")
        ),
        default=0,
    )


def written_tokens(usage: dict[str, float]) -> float:
    return max(
        (value for key, value in usage.items() if key.endswith("cache_creation_input_tokens")),
        default=0,
    )


def run_series(
    reader: ProbeReader, name: str, calls: int, *, marked: bool, pause: float
) -> list[dict[str, object]]:
    nonce = uuid.uuid4().hex[:12]
    replies: list[str] = []
    results: list[dict[str, object]] = []
    for number in range(1, calls + 1):
        messages = conversation(reader, nonce, replies, marked=marked)
        started = time.monotonic()
        try:
            payload, refused = reader.chat(messages, "step", deepcopy(STEP_SCHEMA))
            error = ""
        except GatewayError as exc:
            payload, refused, error = None, False, str(exc)
        usage = numbers(reader.last_usage) if not error else {}
        results.append(
            {
                "series": name,
                "call": number,
                "markers_sent": int(marked),
                "seconds": round(time.monotonic() - started, 1),
                "error": error,
                "answered": payload is not None,
                "refused": refused,
                "usage": usage,
                "cache_read_tokens": cached_tokens(usage),
                "cache_written_tokens": written_tokens(usage),
            }
        )
        if error:
            break
        # The next call's history: this reply, fixed once so that the bytes repeat.
        replies.append(json.dumps(payload) if payload is not None else '{"action": "answer"}')
        time.sleep(pause)
    return results


def verdict(results: list[dict[str, object]]) -> dict[str, object]:
    def reads(series: str) -> list[float]:
        return [
            float(r["cache_read_tokens"])  # type: ignore[arg-type]
            for r in results
            if r["series"] == series and not r["error"]
        ]

    marked, plain = reads("marked"), reads("plain")
    return {
        "calls_sent": len(results),
        "calls_failed": sum(bool(r["error"]) for r in results),
        "marked_series_cache_reads": marked,
        "plain_series_cache_reads": plain,
        "markers_work": len(marked) >= 2 and all(value > 0 for value in marked[1:]),
        "gateway_caches_without_markers": any(value > 0 for value in plain[1:]),
    }


def plan(model: str, effort: str) -> dict[str, object]:
    return {
        "model": model,
        "reasoning_effort": effort,
        "marked_calls": MARKED_CALLS,
        "plain_calls": PLAIN_CALLS,
        "pictures_per_call": f"{OPENING_PICTURES} to {OPENING_PICTURES + MARKED_CALLS - 1}",
        "street_view_calls": 0,
        "sends": "synthetic pictures and the agent's instruction only",
        "to_send": "add --confirm-spend",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--reasoning-effort", default=DEFAULT_EFFORT)
    parser.add_argument("--confirm-spend", action="store_true", help="send the 5 calls")
    parser.add_argument("--output", help="write the result JSON here (counts only)")
    parser.add_argument("--pause", type=float, default=2.0, help="seconds between calls")
    args = parser.parse_args(argv)
    if not args.confirm_spend:
        print(json.dumps(plan(args.model, args.reasoning_effort), indent=2))
        return 0
    config = Config()
    reader = ProbeReader(
        config.ai_gateway_base_url,
        config.ai_gateway_api_key,
        args.model,
        ca_file=config.ai_gateway_ca_file,
        reasoning_effort=args.reasoning_effort,
        timeout=GATEWAY_TIMEOUT_S,
    )
    results = run_series(reader, "marked", MARKED_CALLS, marked=True, pause=args.pause)
    if not results[-1]["error"]:
        results += run_series(reader, "plain", PLAIN_CALLS, marked=False, pause=args.pause)
    report = {"verdict": verdict(results), "calls": results}
    text = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 0 if not report["verdict"]["calls_failed"] else 1  # type: ignore[index]


if __name__ == "__main__":
    sys.exit(main())
