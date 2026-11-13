"""Image OCR and candidate ranking for door-number detection."""

import logging
import math
import os
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from door_number_detector.core.candidate_selection import Candidate
from door_number_detector.core.parsing import parse_ocr_text

# Street View draws its logo and copyright text in the bottom strip of every image.
WATERMARK_STRIP_FRACTION = 0.06
WATERMARK_CORNER_WIDTH_FRACTION = 0.15


@dataclass(frozen=True)
class OCRReading:
    text: str
    confidence: float
    box: tuple[float, float, float, float]
    number_candidates: tuple[str, ...]


@dataclass(frozen=True)
class OCRSettings:
    """PaddleOCR detection settings; defaults reproduce the current production reader."""

    upscale: int = 2
    det_db_thresh: float = 0.2
    det_db_box_thresh: float = 0.4
    det_db_unclip_ratio: float = 1.5
    det_limit_side_len: int = 960

    def __post_init__(self) -> None:
        if isinstance(self.upscale, bool) or not isinstance(self.upscale, int):
            raise ValueError("upscale must be an integer")
        if not 1 <= self.upscale <= 4:
            raise ValueError("upscale must be in [1, 4]")
        for name in ("det_db_thresh", "det_db_box_thresh"):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 < value < 1:
                raise ValueError(f"{name} must be in (0, 1)")
        if not math.isfinite(self.det_db_unclip_ratio) or not 1 <= self.det_db_unclip_ratio <= 4:
            raise ValueError("det_db_unclip_ratio must be in [1, 4]")
        if (
            isinstance(self.det_limit_side_len, bool)
            or not isinstance(self.det_limit_side_len, int)
            or not 320 <= self.det_limit_side_len <= 4096
        ):
            raise ValueError("det_limit_side_len must be an integer in [320, 4096]")


class DoorNumberOCR:
    def __init__(
        self,
        reader=None,
        logger: logging.Logger | None = None,
        settings: OCRSettings | None = None,
    ):
        self.settings = settings or OCRSettings()
        if reader is None:
            os.environ["FLAGS_use_mkldnn"] = "0"
            os.environ["PADDLE_DISABLE_MKLDNN"] = "1"
            os.environ["FLAGS_enable_pir_in_executor"] = "0"
            root_level = logging.getLogger().level
            from paddleocr import PaddleOCR

            logging.getLogger().setLevel(root_level)  # Paddle import resets it to WARNING.
            logger = logger or logging.getLogger(__name__)
            logger.info("Loading PaddleOCR model (first run downloads models)...")
            reader = PaddleOCR(
                lang="en",
                use_angle_cls=True,
                use_gpu=False,
                show_log=False,
                det_db_thresh=self.settings.det_db_thresh,
                det_db_box_thresh=self.settings.det_db_box_thresh,
                det_db_unclip_ratio=self.settings.det_db_unclip_ratio,
                det_limit_side_len=self.settings.det_limit_side_len,
            )
        self.reader = reader
        self.logger = logger or logging.getLogger(__name__)

    @staticmethod
    def _upscale(image: np.ndarray, scale: int = 2) -> np.ndarray:
        height, width = image.shape[:2]
        return cv2.resize(
            image,
            (width * scale, height * scale),
            interpolation=cv2.INTER_CUBIC,
        )

    def extract_crop_observations(self, image: Image.Image) -> list[OCRReading]:
        return self.extract_observations(image, mask_watermark=False)

    def extract_observations(
        self, image: Image.Image, *, mask_watermark: bool = True
    ) -> list[OCRReading]:
        """Return OCR lines with boxes normalized to the supplied image dimensions."""
        image_width, image_height = image.size
        if image_width <= 0 or image_height <= 0:
            return []
        cv_image = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        height = cv_image.shape[0]
        watermark_height = int(height * WATERMARK_STRIP_FRACTION)
        watermark_width = int(cv_image.shape[1] * WATERMARK_CORNER_WIDTH_FRACTION)
        if mask_watermark and watermark_height and watermark_width:
            cv_image[height - watermark_height :, :watermark_width] = 0
            cv_image[height - watermark_height :, -watermark_width:] = 0
        scale = self.settings.upscale
        scan_image = self._upscale(cv_image, scale=scale) if scale > 1 else cv_image
        ocr_result = self.reader.ocr(scan_image)
        if not ocr_result:
            return []
        if (
            isinstance(ocr_result[0], list)
            and len(ocr_result[0]) >= 2
            and isinstance(ocr_result[0][1], tuple)
        ):
            page = ocr_result
        else:
            page = ocr_result[0] or []

        observations: list[OCRReading] = []
        for line in page:
            try:
                polygon, (text, confidence) = line
                confidence = float(confidence)
            except (TypeError, ValueError):
                continue
            if not isinstance(text, str) or not text.strip():
                continue
            if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                continue
            try:
                points = [(float(point[0]) / scale, float(point[1]) / scale) for point in polygon]
            except (TypeError, ValueError, IndexError):
                continue
            if not points or any(not math.isfinite(axis) for point in points for axis in point):
                continue
            left = max(0.0, min(point[0] for point in points))
            top = max(0.0, min(point[1] for point in points))
            right = min(float(image_width), max(point[0] for point in points))
            bottom = min(float(image_height), max(point[1] for point in points))
            if right <= left or bottom <= top:
                continue
            box = (
                left / image_width,
                top / image_height,
                (right - left) / image_width,
                (bottom - top) / image_height,
            )
            observations.append(
                OCRReading(text.strip(), confidence, box, tuple(parse_ocr_text(text)))
            )
        return observations

    def extract_door_number(self, image: Image.Image) -> list[Candidate]:
        cv_image = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
        height = cv_image.shape[0]
        watermark_height = int(height * WATERMARK_STRIP_FRACTION)
        watermark_width = int(cv_image.shape[1] * WATERMARK_CORNER_WIDTH_FRACTION)
        if watermark_height and watermark_width:
            cv_image[height - watermark_height :, :watermark_width] = 0
            cv_image[height - watermark_height :, -watermark_width:] = 0
        # The sweep keeps its fixed 2x scan; OCRSettings.upscale applies to guided observations.
        scan_image = self._upscale(cv_image, scale=2)
        candidates: list[Candidate] = []

        self.logger.info("OCR [PaddleOCR]: full image 2x upscale...")
        ocr_result = self.reader.ocr(scan_image)
        if ocr_result:
            if (
                isinstance(ocr_result[0], list)
                and len(ocr_result[0]) >= 2
                and isinstance(ocr_result[0][1], tuple)
            ):
                page = ocr_result
            else:
                page = ocr_result[0]

            for line in page or []:
                bbox, (text, confidence) = line
                for number in parse_ocr_text(text, self.logger.info):
                    candidates.append(Candidate(number, int(confidence * 100)))
                    self.logger.info(
                        "PaddleOCR [full_2x] '%s' <- '%s' (%.0f%%)",
                        number,
                        text,
                        confidence * 100,
                    )

        if not candidates:
            self.logger.info("No candidates found")
            return []
        return candidates
