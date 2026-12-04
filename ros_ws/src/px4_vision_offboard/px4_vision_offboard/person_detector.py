"""ONNX YOLO11n person detector + lightweight IoU/EMA target tracker."""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import time
from typing import Optional

import cv2
import numpy as np
import onnxruntime as ort


def _default_yolo_model() -> str:
    ws = os.environ.get("PX4_VISION_WS", "").strip()
    if ws:
        cand = Path(ws) / "models" / "yolo11n.onnx"
        if cand.exists():
            return str(cand)
    fallback = Path.home() / "px4_vision_ws" / "models" / "yolo11n.onnx"
    if fallback.exists():
        return str(fallback)
    return str(Path.home() / "PycharmProjects" / "GCS" / "vision" / "models" / "yolo11n.onnx")


DEFAULT_YOLO_MODEL = _default_yolo_model()
COCO_PERSON_CLASS_ID = 0


@dataclass
class PersonDetection:
    x1: float
    y1: float
    x2: float
    y2: float
    conf: float

    @property
    def w(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def h(self) -> float:
        return max(1.0, self.y2 - self.y1)

    @property
    def cx(self) -> float:
        return 0.5 * (self.x1 + self.x2)

    @property
    def cy(self) -> float:
        return 0.5 * (self.y1 + self.y2)

    @property
    def area(self) -> float:
        return self.w * self.h


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (area_a + area_b - inter)


class OnnxPersonDetector:
    """CPU-fast YOLO11n/YOLOv8 ONNX detector restricted to COCO person (class 0)."""

    def __init__(
        self,
        model_path: str = DEFAULT_YOLO_MODEL,
        conf_thresh: float = 0.35,
        nms_iou: float = 0.45,
        num_threads: int = 4,
    ) -> None:
        self.model_path = model_path
        self.conf_thresh = float(conf_thresh)
        self.nms_iou = float(nms_iou)

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape
        self.in_h = int(shape[2]) if isinstance(shape[2], int) else 640
        self.in_w = int(shape[3]) if isinstance(shape[3], int) else 640

    def detect(self, bgr: np.ndarray) -> list[PersonDetection]:
        if bgr is None or bgr.size == 0:
            return []
        orig_h, orig_w = bgr.shape[:2]

        # Letterbox resize keeping aspect ratio
        scale = min(self.in_w / orig_w, self.in_h / orig_h)
        new_w = int(round(orig_w * scale))
        new_h = int(round(orig_h * scale))
        pad_x = (self.in_w - new_w) * 0.5
        pad_y = (self.in_h - new_h) * 0.5

        resized = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.in_h, self.in_w, 3), 114, dtype=np.uint8)
        top = int(round(pad_y - 0.1))
        left = int(round(pad_x - 0.1))
        canvas[top:top + new_h, left:left + new_w] = resized

        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        blob = np.transpose(rgb.astype(np.float32) / 255.0, (2, 0, 1))[None, ...]

        raw = self.session.run(None, {self.input_name: blob})[0]
        preds = np.squeeze(raw, axis=0)
        # Ultralytics ONNX is (4 + num_classes, N) -> transpose to (N, 4 + num_classes)
        if preds.ndim == 2 and preds.shape[0] < preds.shape[1]:
            preds = preds.T

        if preds.shape[1] < 5:
            return []

        person_scores = preds[:, 4 + COCO_PERSON_CLASS_ID]
        mask = person_scores >= self.conf_thresh
        if not np.any(mask):
            return []

        cand = preds[mask]
        scores = person_scores[mask]

        cx = cand[:, 0]
        cy = cand[:, 1]
        bw = cand[:, 2]
        bh = cand[:, 3]
        x1 = (cx - 0.5 * bw - left) / scale
        y1 = (cy - 0.5 * bh - top) / scale
        x2 = (cx + 0.5 * bw - left) / scale
        y2 = (cy + 0.5 * bh - top) / scale

        boxes_xywh = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1).tolist()
        indices = cv2.dnn.NMSBoxes(
            boxes_xywh,
            scores.tolist(),
            self.conf_thresh,
            self.nms_iou,
        )
        if len(indices) == 0:
            return []

        out: list[PersonDetection] = []
        for idx in np.array(indices).reshape(-1):
            bx1 = float(max(0.0, min(orig_w - 1.0, x1[idx])))
            by1 = float(max(0.0, min(orig_h - 1.0, y1[idx])))
            bx2 = float(max(bx1 + 1.0, min(float(orig_w), x2[idx])))
            by2 = float(max(by1 + 1.0, min(float(orig_h), y2[idx])))
            out.append(PersonDetection(bx1, by1, bx2, by2, float(scores[idx])))

        out.sort(key=lambda d: d.conf * d.area, reverse=True)
        return out


@dataclass
class TrackState:
    active: bool
    box: Optional[tuple[float, float, float, float]]  # smoothed (x1, y1, x2, y2)
    conf: float
    cx_norm: float
    cy_norm: float
    h_norm: float
    last_seen_cx_norm: float
    lost_s: float
    locked_manual: bool


class PersonTracker:
    """Tracks one locked person across frames with hysteresis and gesture lock."""

    def __init__(
        self,
        ema_alpha: float = 0.78,
        acquire_frames: int = 2,
        reacquire_iou: float = 0.15,
    ) -> None:
        self.ema_alpha = ema_alpha
        self.acquire_frames = acquire_frames
        self.reacquire_iou = reacquire_iou

        self._box: Optional[tuple[float, float, float, float]] = None
        self._conf: float = 0.0
        self._last_seen_ts: float = 0.0
        self._last_seen_cx_norm: float = 0.5
        self._locked_manual: bool = False
        self._pending_count: int = 0
        self._pending_box: Optional[tuple[float, float, float, float]] = None
        self._requested_pixel_norm: Optional[tuple[float, float]] = None
        self._requested_box_norm: Optional[tuple[float, float, float, float]] = None

    def clear(self) -> None:
        self._box = None
        self._conf = 0.0
        self._locked_manual = False
        self._pending_count = 0
        self._pending_box = None
        self._requested_pixel_norm = None
        self._requested_box_norm = None

    def request_lock_pixel(self, u_norm: float, v_norm: float) -> None:
        self._requested_pixel_norm = (u_norm, v_norm)
        self._requested_box_norm = None

    def request_lock_box(self, x1n: float, y1n: float, x2n: float, y2n: float) -> None:
        self._requested_box_norm = (min(x1n, x2n), min(y1n, y2n), max(x1n, x2n), max(y1n, y2n))
        self._requested_pixel_norm = None

    def update(
        self,
        detections: list[PersonDetection],
        frame_w: int,
        frame_h: int,
        now: Optional[float] = None,
    ) -> TrackState:
        now = time.monotonic() if now is None else now
        fw = max(1.0, float(frame_w))
        fh = max(1.0, float(frame_h))

        chosen: Optional[PersonDetection] = None

        # 1. Explicit UI gesture lock (click or drag-box)
        if self._requested_pixel_norm is not None and detections:
            px = self._requested_pixel_norm[0] * fw
            py = self._requested_pixel_norm[1] * fh
            inside = [d for d in detections if d.x1 <= px <= d.x2 and d.y1 <= py <= d.y2]
            if inside:
                chosen = max(inside, key=lambda d: d.conf)
            else:
                chosen = min(detections, key=lambda d: math.hypot(d.cx - px, d.cy - py))
            self._requested_pixel_norm = None
            self._locked_manual = True
            self._box = (chosen.x1, chosen.y1, chosen.x2, chosen.y2)
        elif self._requested_box_norm is not None and detections:
            rx1, ry1, rx2, ry2 = self._requested_box_norm
            rbox = (rx1 * fw, ry1 * fh, rx2 * fw, ry2 * fh)
            chosen = max(detections, key=lambda d: _iou((d.x1, d.y1, d.x2, d.y2), rbox))
            self._requested_box_norm = None
            self._locked_manual = True
            self._box = (chosen.x1, chosen.y1, chosen.x2, chosen.y2)

        # 2. Match existing track
        if chosen is None and self._box is not None and detections:
            best_iou = 0.0
            best_det = None
            prev_cx = 0.5 * (self._box[0] + self._box[2])
            prev_cy = 0.5 * (self._box[1] + self._box[3])
            since_seen = (now - self._last_seen_ts) if self._last_seen_ts > 0.0 else 0.0
            max_dist = 0.45 if since_seen > 0.35 else 0.25
            best_dist = float("inf")
            for d in detections:
                val = _iou(self._box, (d.x1, d.y1, d.x2, d.y2))
                dist = math.hypot(d.cx - prev_cx, d.cy - prev_cy) / max(fw, fh)
                if val >= self.reacquire_iou and val > best_iou:
                    best_iou = val
                    best_det = d
                elif best_det is None and dist < max_dist and dist < best_dist:
                    best_dist = dist
                    best_det = d
            chosen = best_det

        # 3. Auto-acquire when not locked manually
        if chosen is None and self._box is None and detections and not self._locked_manual:
            top = detections[0]
            top_box = (top.x1, top.y1, top.x2, top.y2)
            if self._pending_box is not None and _iou(self._pending_box, top_box) >= 0.2:
                self._pending_count += 1
            else:
                self._pending_count = 1
            self._pending_box = top_box
            if self._pending_count >= self.acquire_frames:
                chosen = top
                self._box = top_box
                self._pending_count = 0

        if chosen is not None:
            raw_box = (chosen.x1, chosen.y1, chosen.x2, chosen.y2)
            since_seen = (now - self._last_seen_ts) if self._last_seen_ts > 0.0 else 0.0
            if self._box is None or since_seen > 0.35 or _iou(self._box, raw_box) < 0.12:
                self._box = raw_box
            else:
                a = self.ema_alpha
                self._box = tuple(
                    a * n + (1.0 - a) * o for o, n in zip(self._box, raw_box)
                )  # type: ignore[assignment]
            self._conf = chosen.conf
            self._last_seen_ts = now
            cx = 0.5 * (self._box[0] + self._box[2]) / fw
            cy = 0.5 * (self._box[1] + self._box[3]) / fh
            hn = (self._box[3] - self._box[1]) / fh
            self._last_seen_cx_norm = cx
            return TrackState(
                active=True,
                box=self._box,
                conf=self._conf,
                cx_norm=cx,
                cy_norm=cy,
                h_norm=hn,
                last_seen_cx_norm=self._last_seen_cx_norm,
                lost_s=0.0,
                locked_manual=self._locked_manual,
            )

        lost_s = (now - self._last_seen_ts) if self._last_seen_ts > 0.0 else 999.0
        # If auto-locked and lost for a couple seconds, allow re-locking onto any new detection
        if not self._locked_manual and lost_s > 2.5:
            self._box = None
        if self._locked_manual and lost_s > 12.0:
            self._locked_manual = False
            self._box = None

        return TrackState(
            active=False,
            box=self._box,
            conf=0.0,
            cx_norm=self._last_seen_cx_norm,
            cy_norm=0.5,
            h_norm=0.0,
            last_seen_cx_norm=self._last_seen_cx_norm,
            lost_s=lost_s,
            locked_manual=self._locked_manual,
        )
