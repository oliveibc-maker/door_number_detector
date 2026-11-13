"""Local, label-blind plaque localization and crop transcription."""

import asyncio
import base64
from io import BytesIO
from typing import Protocol

from PIL import Image

from door_number_detector.core.guided import LocalHTTPPlanner, _fields, _number

Region = tuple[float, float, float, float]


class VisualPerception(Protocol):
    def locate_regions(self, image: Image.Image, *, cancel_event=None) -> tuple[Region, ...]: ...

    def read_crop(self, image: Image.Image, *, cancel_event=None) -> str | None: ...


class LocalHTTPPerception(LocalHTTPPlanner):
    _LOCALIZATION_SIDE = 896

    def locate_regions(self, image: Image.Image, *, cancel_event=None) -> tuple[Region, ...]:
        width, height = image.size
        if width <= 0 or height <= 0:
            raise ValueError("localization image dimensions must be positive")
        side = self._LOCALIZATION_SIDE
        scale = min(side / width, side / height)
        content_width = max(1, min(side, round(width * scale)))
        content_height = max(1, min(side, round(height * scale)))
        offset_x = (side - content_width) // 2
        offset_y = (side - content_height) // 2
        canvas = Image.new("RGB", (side, side))
        canvas.paste(
            image.convert("RGB").resize((content_width, content_height), Image.Resampling.LANCZOS),
            (offset_x, offset_y),
        )
        schema = {
            "type": "object",
            "properties": {
                "boxes": {
                    "type": "array",
                    "maxItems": 3,
                    "items": {
                        "type": "array",
                        "items": {"type": "number", "minimum": 0, "maximum": side},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                }
            },
            "required": ["boxes"],
            "additionalProperties": False,
        }
        response = self._perceive(
            canvas,
            f"Find at most three house-number plaques or door-number regions. "
            f"The image is {side} pixels wide and {side} pixels high. "
            'Return {"boxes": [[left, top, right, bottom]]} in image PIXELS, '
            "not fractions. Ignore black padding. Include gates and wall plaques. Exclude watermarks, "
            "phone numbers, advertisements and road signs. Return an empty list "
            "when no region is identifiable. Do not guess missing regions.",
            schema,
            cancel_event,
        )
        _fields(response, {"boxes"})
        boxes = response["boxes"]
        if not isinstance(boxes, list) or len(boxes) > 3:
            raise ValueError("invalid plaque boxes")
        regions = []
        for box in boxes:
            if not isinstance(box, list) or len(box) != 4:
                raise ValueError("invalid plaque box")
            left, top, right, bottom = (_number(axis, "box coordinate") for axis in box)
            if not (0 <= left < right <= side and 0 <= top < bottom <= side):
                raise ValueError("plaque box outside image")
            left = max(left, offset_x)
            top = max(top, offset_y)
            right = min(right, offset_x + content_width)
            bottom = min(bottom, offset_y + content_height)
            if right <= left or bottom <= top:
                continue
            region = (
                (left - offset_x) / content_width,
                (top - offset_y) / content_height,
                (right - left) / content_width,
                (bottom - top) / content_height,
            )
            if region not in regions:
                regions.append(region)
        return tuple(regions)

    def read_crop(self, image: Image.Image, *, cancel_event=None) -> str | None:
        response = self._perceive(
            image,
            'Transcribe the house number in this crop as {"text": "12A"}. '
            "Preserve letter suffixes and visible LOTE, BLOCO or SECTOR prefixes. "
            'Return {"text": null} when unreadable or ambiguous. Do not infer '
            "missing characters or transcribe advertisements or watermarks.",
            {
                "type": "object",
                "properties": {"text": {"type": ["string", "null"], "maxLength": 32}},
                "required": ["text"],
                "additionalProperties": False,
            },
            cancel_event,
        )
        _fields(response, {"text"})
        text = response["text"]
        if text is not None and (not isinstance(text, str) or not text.strip() or len(text) > 32):
            raise ValueError("invalid crop transcription")
        return text.strip() if isinstance(text, str) else None

    def _perceive(self, image, prompt, schema, cancel_event):
        if self.closed:
            raise RuntimeError("local perception reader is closed")
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("guided search cancelled")
        image_buffer = BytesIO()
        image.convert("RGB").save(image_buffer, format="JPEG", quality=85)
        image_bytes = image_buffer.getvalue()
        if len(image_bytes) > self._MAX_IMAGE_BYTES:
            raise ValueError("perception image exceeds the configured size limit")
        request = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 256,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "plaque_perception", "strict": True, "schema": schema},
            },
            "messages": [
                {
                    "role": "system",
                    "content": "Inspect only the image. Return only the requested JSON.",
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/jpeg;base64,"
                                + base64.b64encode(image_bytes).decode("ascii")
                            },
                        },
                    ],
                },
            ],
        }
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._send_cancellable(request, cancel_event))
        raise RuntimeError("synchronous perception cannot run inside an active asyncio event loop")
