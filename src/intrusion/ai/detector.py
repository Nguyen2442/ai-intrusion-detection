"""Shared thread-safe YOLO11 detector supporting MPS, CUDA, and CPU."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import cv2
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
        max_input_width: int = 960,
    ) -> None:
        self.model_path = model_path
        self.device = resolve_device(device)
        self.imgsz = imgsz
        self.max_input_width = max_input_width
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
        h, w = frame_bgr.shape[:2]
        scale_back = 1.0
        infer_img = frame_bgr
        if self.max_input_width > 0 and w > self.max_input_width:
            ratio = self.max_input_width / float(w)
            new_h = max(32, round(h * ratio))
            infer_img = cv2.resize(frame_bgr, (self.max_input_width, new_h), interpolation=cv2.INTER_LINEAR)
            scale_back = w / float(self.max_input_width)

        with self._lock, torch.inference_mode():
            results = self._model.predict(
                infer_img,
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
        if scale_back != 1.0:
            xyxy_arr = xyxy_arr * scale_back
            xyxy_arr[:, [0, 2]] = np.clip(xyxy_arr[:, [0, 2]], 0.0, float(w))
            xyxy_arr[:, [1, 3]] = np.clip(xyxy_arr[:, [1, 3]], 0.0, float(h))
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
