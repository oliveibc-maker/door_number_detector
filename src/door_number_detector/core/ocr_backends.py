"""Alternative OCR readers for the offline comparison in `core.ocr_eval`.

Each reader exposes `ocr(image)` for a BGR `numpy` image and returns PaddleOCR 2.x
shaped output (`[[[polygon, (text, confidence)], ...]]`), so `DoorNumberOCR` can wrap
it unchanged. PP-OCRv5 and Florence-2 conflict with the pinned PaddleOCR 2.7 runtime,
so they are imported lazily and installed only in separate evaluation environments;
their models are loaded from a local directory and never downloaded. The `gemini`,
`localvlm` and `gateway` readers (`core.vlm_reader`) call a vision-language model instead.
"""

import math
import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
from PIL import Image

READERS = ("paddle", "ppocrv5", "florence2", "gemini", "localvlm", "gateway")
VLM_READERS = ("gemini", "localvlm", "gateway")
PPOCRV5_MODELS = ("PP-OCRv5_server_det", "PP-OCRv5_server_rec")
PPOCRV5_DET_LIMIT = 1280
FLORENCE_TASK = "<OCR_WITH_REGION>"
_LOCATION_TOKEN = re.compile(r"<loc_(\d{1,3})>")
_SPECIAL_TOKENS = {"<s>", "</s>", "<pad>", "<unk>"}

Line = list  # [polygon, (text, confidence)], as PaddleOCR 2.x returns it


class PPOCRv5Reader:
    """PaddleOCR 3.x with the PP-OCRv5 server detection and recognition models."""

    def __init__(self, model_dir: Path, *, engine=None):
        if engine is None:
            for name in PPOCRV5_MODELS:
                if not (Path(model_dir) / name).is_dir():
                    raise ValueError(f"model directory must contain {name}")
            # Skip PaddleX's model-host connectivity check; models come from model_dir.
            os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
            from paddleocr import PaddleOCR

            detection, recognition = PPOCRV5_MODELS
            engine = PaddleOCR(
                text_detection_model_name=detection,
                text_detection_model_dir=str(Path(model_dir) / detection),
                text_recognition_model_name=recognition,
                text_recognition_model_dir=str(Path(model_dir) / recognition),
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                # PaddleOCR 3 does not shrink large inputs by default; cap the detector
                # input so memory stays bounded (about 2 GB at 1280 px with oneDNN).
                text_det_limit_type="max",
                text_det_limit_side_len=PPOCRV5_DET_LIMIT,
            )
        self.engine = engine

    def ocr(self, image: np.ndarray) -> list[list[Line]]:
        lines: list[Line] = []
        for page in self.engine.predict(image) or []:
            for text, score, polygon in zip(
                page["rec_texts"], page["rec_scores"], page["rec_polys"], strict=True
            ):
                points = [[float(x), float(y)] for x, y in np.asarray(polygon).reshape(-1, 2)]
                lines.append([points, (str(text), float(score))])
        return [lines]


def florence_lines(
    tokens: Sequence[str],
    probabilities: Sequence[float],
    width: int,
    height: int,
    to_text: Callable[[list[str]], str],
) -> list[Line]:
    """Turn Florence-2 OCR_WITH_REGION tokens into lines with quad boxes.

    Each line is its text tokens followed by eight `<loc_N>` tokens (x, y for four
    corners, quantized to 1000 bins). Line confidence is the product of its text
    token probabilities; location tokens do not count. Incomplete lines are dropped.
    """
    lines: list[Line] = []
    text_tokens: list[str] = []
    text_probability = 1.0
    locations: list[int] = []
    for token, probability in zip(tokens, probabilities, strict=True):
        if token in _SPECIAL_TOKENS:
            continue
        match = _LOCATION_TOKEN.fullmatch(token)
        if match is None:
            if locations:
                text_tokens, text_probability, locations = [], 1.0, []
            text_tokens.append(token)
            text_probability *= probability
            continue
        locations.append(int(match.group(1)))
        if len(locations) < 8:
            continue
        text = to_text(text_tokens).strip()
        if text and text_tokens:
            points = [
                [
                    (locations[index] + 0.5) * width / 1000,
                    (locations[index + 1] + 0.5) * height / 1000,
                ]
                for index in range(0, 8, 2)
            ]
            lines.append([points, (text, text_probability)])
        text_tokens, text_probability, locations = [], 1.0, []
    return lines


class Florence2Reader:
    """Florence-2 OCR_WITH_REGION through Transformers' native implementation."""

    def __init__(self, model_dir: Path, *, model=None, processor=None, max_new_tokens=1024):
        if model is None or processor is None:
            if not Path(model_dir).is_dir():
                raise ValueError("model directory does not exist")
            import torch
            from transformers import AutoProcessor, Florence2ForConditionalGeneration

            processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True)
            model = Florence2ForConditionalGeneration.from_pretrained(
                model_dir, local_files_only=True, dtype=torch.float32
            ).eval()
        self.model = model
        self.processor = processor
        self.max_new_tokens = max_new_tokens

    def ocr(self, image: np.ndarray) -> list[list[Line]]:
        import torch

        rgb = Image.fromarray(np.ascontiguousarray(image[:, :, ::-1]))
        inputs = self.processor(text=FLORENCE_TASK, images=rgb, return_tensors="pt")
        with torch.inference_mode():
            output = self.model.generate(
                **inputs,
                max_new_tokens=self.max_new_tokens,
                num_beams=1,
                do_sample=False,
                output_scores=True,
                return_dict_in_generate=True,
            )
            scores = self.model.compute_transition_scores(
                output.sequences, output.scores, normalize_logits=True
            )[0]
        generated = output.sequences[0][-scores.shape[0] :]
        tokenizer = self.processor.tokenizer
        tokens = tokenizer.convert_ids_to_tokens(generated.tolist())
        probabilities = [math.exp(float(value)) for value in scores]
        return [
            florence_lines(
                tokens, probabilities, rgb.width, rgb.height, tokenizer.convert_tokens_to_string
            )
        ]


def build_reader(
    name: str,
    model_dir: Path | None,
    *,
    model: str | None = None,
    model_url: str | None = None,
    config=None,
):
    """Return an alternative reader, or None for the production PaddleOCR 2.7 reader.

    `config` (a `Config`) supplies the Google Cloud project, location, key file and
    proxy for the Gemini reader, and the AI gateway settings for the gateway reader.
    """
    if name not in READERS:
        raise ValueError(f"unknown reader {name}")
    if name == "paddle":
        return None
    if name in VLM_READERS:
        if model_dir is not None:
            raise ValueError("--model-dir applies only to --reader ppocrv5 or florence2")
        from door_number_detector.core.vlm_reader import (
            DEFAULT_GATEWAY_MODEL,
            DEFAULT_GEMINI_MODEL,
            GatewayReader,
            GeminiReader,
            LocalVLMReader,
        )

        if name == "gemini":
            if model_url:
                raise ValueError("--model-url applies only to --reader localvlm")
            if config is None:
                raise ValueError("the gemini reader needs the application configuration")
            return GeminiReader(
                model or DEFAULT_GEMINI_MODEL,
                project=config.google_cloud_project,
                location=config.google_cloud_location,
                credentials_file=config.google_application_credentials,
                proxy=config.https_proxy,
            )
        if name == "gateway":
            if model_url:
                raise ValueError("--model-url applies only to --reader localvlm")
            if config is None:
                raise ValueError("the gateway reader needs the application configuration")
            return GatewayReader(
                config.ai_gateway_base_url,
                config.ai_gateway_api_key,
                model or config.ai_gateway_model or DEFAULT_GATEWAY_MODEL,
                ca_file=config.ai_gateway_ca_file,
                reasoning_effort=config.ai_gateway_reasoning_effort,
            )
        if not model_url or not model:
            raise ValueError("--model-url and --model are required for reader localvlm")
        return LocalVLMReader(model_url, model)
    if model or model_url:
        raise ValueError("--model and --model-url apply only to vision-language readers")
    if model_dir is None:
        raise ValueError(f"--model-dir is required for reader {name}")
    if name == "ppocrv5":
        return PPOCRv5Reader(model_dir)
    return Florence2Reader(model_dir)
