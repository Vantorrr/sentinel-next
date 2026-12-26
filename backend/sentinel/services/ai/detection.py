"""
YOLOv11 detection service — CPU/CUDA universal build.

No MPS. Device is auto-selected at startup (cuda if available, else cpu).
Runs in a dedicated ThreadPoolExecutor to avoid blocking the event loop.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from loguru import logger

from sentinel.core.config import get_settings

cfg = get_settings()

PERSON_CLASS_ID = 0
RELEVANT_CLASSES = {0: "person"}
# A weak candidate can veto an absence, never establish a person's role.
DESK_CANDIDATE_CONFIDENCE = 0.15
DESK_IMAGE_SIZE = 640
COUNTER_WEIGHTS = Path("/opt/sentinel/yolo11s.pt")
COUNTER_VETO = 0.10
COUNTER_PRESENT = 0.45


@dataclass
class DetectionResult:
    track_id: str
    bbox: list[float]       # [x1, y1, x2, y2] absolute pixels
    confidence: float
    class_id: int
    class_name: str
    cx: float
    cy: float

    @property
    def area(self) -> float:
        return (self.bbox[2] - self.bbox[0]) * (self.bbox[3] - self.bbox[1])


class DetectionService:
    """YOLOv11 wrapper. Loads once, reused across all camera threads."""

    def __init__(self) -> None:
        self._model = None
        self._counter_model = None
        self._counter_retry = 0.0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yolo")
        self._ready = False
        self._frame_count = 0
        self._fps_log_every = 200

    @property
    def ready(self) -> bool:
        return self._ready

    async def load(self) -> None:
        # Cancelling this await does not stop _load_model. PipelineManager keeps
        # a single flight so a second camera cannot start another weight load.
        loop = asyncio.get_running_loop()
        logger.info("🤖 Loading YOLOv11 — model={} device={}", cfg.YOLO_MODEL, cfg.YOLO_DEVICE)
        t0 = time.monotonic()
        self._model = await loop.run_in_executor(self._executor, self._load_model)
        elapsed = time.monotonic() - t0
        self._ready = True
        logger.success("✅ YOLOv11 ready in {:.1f}s — device={}", elapsed, cfg.YOLO_DEVICE)

    def _load_model(self):  # type: ignore[no-untyped-def]
        from ultralytics import YOLO  # lazy import
        model = YOLO(str(cfg.MODELS_DIR / cfg.YOLO_MODEL))
        dummy = np.zeros((640, 640, 3), dtype=np.uint8)
        model(dummy, device=cfg.YOLO_DEVICE, verbose=False)
        return model

    async def detect(self, image: np.ndarray) -> list[DetectionResult]:
        if not self._ready or self._model is None:
            raise RuntimeError("Detection model unavailable")
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(self._executor, self._run_inference, image)

        self._frame_count += 1
        if self._frame_count % self._fps_log_every == 0:
            logger.debug("🔍 YOLO processed {} frames", self._frame_count)

        return results

    async def desk_person_possible(
        self, image: np.ndarray, polygons: list[list[tuple[int, int]]],
    ) -> bool:
        """Check the same snapshot privately, serialized with full-frame inference."""
        if not self._ready or self._model is None:
            raise RuntimeError("Detection model unavailable")
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, self._check_desk, image, polygons,
        )

    async def counter_check(
        self, image: np.ndarray, polygons: list[list[tuple[int, int]]],
    ) -> tuple[bool, bool]:
        """Return a veto of absence and stronger evidence for a counter interaction."""
        if not self.ready:
            raise RuntimeError("Detection model unavailable")
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, self._check_counter, image, polygons,
        )

    def _check_counter(
        self, image: np.ndarray, polygons: list[list[tuple[int, int]]],
    ) -> tuple[bool, bool]:
        if time.monotonic() >= self._counter_retry:
            try:
                if self._counter_model is None:
                    from ultralytics import YOLO

                    path = COUNTER_WEIGHTS if COUNTER_WEIGHTS.is_file() else cfg.MODELS_DIR / "yolo11s.pt"
                    if not path.is_file():
                        raise FileNotFoundError("Counter weights unavailable")
                    self._counter_model = YOLO(str(path))
                    logger.info("Loaded local YOLO11s for calibrated counter checks")
                score = self._desk_score(image, polygons, counter=True)
                return score >= COUNTER_VETO, score >= COUNTER_PRESENT
            except Exception as exc:
                self._counter_retry = time.monotonic() + 300
                logger.warning("Falling back to standard desk checks ({})", type(exc).__name__)
        return self._check_desk(image, polygons), False

    def _check_desk(
        self, image: np.ndarray, polygons: list[list[tuple[int, int]]],
    ) -> bool:
        return self._desk_score(image, polygons, counter=False) >= DESK_CANDIDATE_CONFIDENCE

    def _desk_score(
        self, image: np.ndarray, polygons: list[list[tuple[int, int]]], *, counter: bool,
    ) -> float:
        # One padded crop across all desks bounds the work to two extra passes.
        # A figure reclining sideways can be missed entirely in the wide shot.
        contours = [np.asarray(p, dtype=np.int32) for p in polygons]
        height, width = image.shape[:2]
        if not contours or any(
            len(p) < 3 or not cv2.contourArea(p)
            or p.min() < 0 or p[:, 0].max() > width or p[:, 1].max() > height
            for p in contours
        ):
            raise ValueError("Desk calibration does not fit the snapshot")
        x, y, w, h = cv2.boundingRect(np.concatenate(contours))
        pad = round(0.16 * max(w, h))
        left, top = max(0, x - pad), max(0, y - pad)
        crop = image[top:y + h + pad, left:x + w + pad]
        best = 0.0
        for sideways in (True, False):
            view = np.ascontiguousarray(np.rot90(crop) if sideways else crop)
            candidates = self._run_inference(
                view, confidence=COUNTER_VETO if counter else DESK_CANDIDATE_CONFIDENCE,
                size=512 if counter else DESK_IMAGE_SIZE, counter=counter,
            )
            for person in candidates:
                # YOLO centres are continuous box coordinates, not pixel indices.
                cx, cy = (crop.shape[1] - person.cy, person.cx) if sideways else (person.cx, person.cy)
                point = (float(left + cx), float(top + cy))
                if any(cv2.pointPolygonTest(p, point, False) >= 0 for p in contours):
                    best = max(best, person.confidence)
                    if not counter or best >= COUNTER_PRESENT:
                        return best
        return best

    def _run_inference(
        self, image: np.ndarray, *, confidence: float | None = None, size: int | None = None,
        counter: bool = False,
    ) -> list[DetectionResult]:
        model = self._counter_model if counter else self._model
        results = model(
            image,
            device=cfg.YOLO_DEVICE,
            conf=cfg.YOLO_CONFIDENCE if confidence is None else confidence,
            iou=cfg.YOLO_IOU,
            classes=[PERSON_CLASS_ID],
            verbose=False,
            imgsz=cfg.YOLO_IMGSZ if size is None else size,
        )
        detections: list[DetectionResult] = []
        for r in results:
            if r.boxes is None:
                continue
            for box in r.boxes:
                cls_id = int(box.cls[0])
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                conf = float(box.conf[0])
                detections.append(DetectionResult(
                    track_id="",
                    bbox=[x1, y1, x2, y2],
                    confidence=conf,
                    class_id=cls_id,
                    class_name=RELEVANT_CLASSES.get(cls_id, str(cls_id)),
                    cx=(x1 + x2) / 2,
                    cy=(y1 + y2) / 2,
                ))
        return detections
