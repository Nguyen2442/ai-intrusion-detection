"""Shared thread-safe YOLO11 detector supporting MPS, CUDA, and CPU."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np
import torch
from ultralytics import YOLO

from intrusion.domain import CLASS_TO_CATEGORY, COCO_TARGET_CLASSES, Detection

logger = logging.getLogger(__name__)


def resolve_device(preferred: str = "auto") -> str:
    """Select the fastest available inference device."""
    pref = preferred.lower().strip()
    if pref != "auto":
        return pref
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class SharedYoloDetector:
    """Thread-safe shared YOLO11 object detector for people and vehicles."""

    def __init__(
        self,
        model_path: str = "models/yolo11s.pt",
        device: str = "auto",
        imgsz: int = 640,
    ) -> None:
        self.model_path = model_path
        self.device = resolve_device(device)
        self.imgsz = imgsz
        self._lock = threading.Lock()
        self._target_class_ids = list(COCO_TARGET_CLASSES.keys())

        Path(model_path).parent.mkdir(parents=True, exist_ok=True)
        logger.info("Loading YOLO model %s on device=%s", model_path, self.device)
        self._model = YOLO(model_path)
        self._warmup()

    def _warmup(self) -> None:
        dummy = np.zeros((360, 640, 3), dtype=np.uint8)
        with self._lock:
            self._model.predict(
                dummy,
                device=self.device,
                imgsz=self.imgsz,
                classes=self._target_class_ids,
                conf=0.35,
                verbose=False,
            )

    def detect(self, frame_bgr: np.ndarray, *, conf_threshold: float = 0.25) -> list[Detection]:
        """Run inference on a single BGR frame and return person/vehicle detections."""
        with self._lock:
            results = self._model.predict(
                frame_bgr,
                device=self.device,
                imgsz=self.imgsz,
                classes=self._target_class_ids,
                conf=conf_threshold,
                verbose=False,
            )

        if not results or results[0].boxes is None or len(results[0].boxes) == 0:
            return []

        boxes = results[0].boxes
        xyxy_arr = boxes.xyxy.cpu().numpy()
        conf_arr = boxes.conf.cpu().numpy()
        cls_arr = boxes.cls.cpu().numpy().astype(int)

        detections: list[Detection] = []
        for xyxy, conf, cls_id in zip(xyxy_arr, conf_arr, cls_arr, strict=True):
            class_name = COCO_TARGET_CLASSES.get(int(cls_id))
            if class_name is None:
                continue
            detections.append(
                Detection(
                    bbox_xyxy=(
                        float(xyxy[0]),
                        float(xyxy[1]),
                        float(xyxy[2]),
                        float(xyxy[3]),
                    ),
                    confidence=float(conf),
                    class_id=int(cls_id),
                    class_name=class_name,
                    category=CLASS_TO_CATEGORY[class_name],
                )
            )
        return detections
