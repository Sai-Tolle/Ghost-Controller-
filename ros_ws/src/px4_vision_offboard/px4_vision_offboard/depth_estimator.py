"""Monocular depth estimation (Depth Anything V2 Small ONNX) and 3D voxel mapping."""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import time
from typing import Optional

import cv2
import numpy as np
from sensor_msgs.msg import PointCloud2, PointField

from .ort_utils import create_ort_session, resolve_vision_model

DEFAULT_DEPTH_ONNX = resolve_vision_model("depth_anything_v2_vits_252.onnx")
SECTOR_NAMES = ("far_left", "left", "center", "right", "far_right")
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@dataclass
class DepthPrediction:
    closeness: np.ndarray        # float32 (H, W) in [0..1], 1=nearest
    depth_m: np.ndarray          # float32 (H, W) calibrated metric depth in meters
    sectors_m: dict[str, float]  # 5 horizontal clearance distances (6th percentile, meters)
    sector_closeness: dict[str, float]
    inference_ms: float
    scale_factor: float
    scale_source: str
    valid_mask: Optional[np.ndarray] = None  # bool (H, W), False at flying-pixel discontinuities
    grad_rel: Optional[np.ndarray] = None    # float32 (H, W) normalized spatial depth gradient


def quat_to_rotmat(q: list[float] | tuple[float, float, float, float]) -> np.ndarray:
    """Convert Hamilton quaternion [w, x, y, z] (FRD->NED) to 3x3 rotation matrix."""
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-9:
        return np.eye(3, dtype=np.float64)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)],
            [2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)],
            [2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


class OnnxDepthEstimator:
    """Runs Depth-Anything-V2-Small ONNX on CPU and computes obstacle sector clearances."""

    def __init__(
        self,
        model_path: str | Path = DEFAULT_DEPTH_ONNX,
        input_size: int = 252,
        num_threads: int = 4,
        cam_hfov_rad: float = 1.5708,
        cam_pitch_rad: float = 0.18,
        min_range_m: float = 0.45,
        max_range_m: float = 12.0,
    ) -> None:
        self.model_path = Path(model_path)
        self.input_size = int(input_size)
        self.cam_hfov_rad = float(cam_hfov_rad)
        self.cam_pitch_rad = float(cam_pitch_rad)
        self.aspect_ratio = 0.75
        self.min_range_m = float(min_range_m)
        self.max_range_m = float(max_range_m)

        self.session, self.active_provider = create_ort_session(
            self.model_path, num_threads=num_threads, allow_spinning=False
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

        self._affine_a: float = 0.21
        self._affine_b: float = 0.04
        self._affine_calibrated: bool = False
        self._scale_factor: float = 4.4
        self._ray_x: np.ndarray
        self._ray_y: np.ndarray
        self._ray_down_angles: np.ndarray
        self._R_frd_cam: np.ndarray = np.eye(3, dtype=np.float64)
        self._cam_offset_frd: np.ndarray = np.array([0.12, 0.03, -0.002], dtype=np.float64)
        self._hy0: int
        self._hy1: int
        self.configure_camera(self.cam_hfov_rad, self.cam_pitch_rad, self.aspect_ratio)

    def configure_camera(
        self,
        cam_hfov_rad: float,
        cam_pitch_rad: float,
        aspect_ratio: float = 0.75,
        cam_offset_frd: tuple[float, float, float] | list[float] | None = None,
    ) -> None:
        """Update camera intrinsics/pitch and recompute ray angles & forward horizon ROI."""
        self.cam_hfov_rad = float(cam_hfov_rad)
        self.cam_pitch_rad = float(cam_pitch_rad)
        self.aspect_ratio = max(0.3, min(2.0, float(aspect_ratio)))
        if cam_offset_frd is not None:
            self._cam_offset_frd = np.array(cam_offset_frd, dtype=np.float64)

        ca = math.cos(self.cam_pitch_rad)
        sa = math.sin(self.cam_pitch_rad)
        self._R_frd_cam = np.array(
            [
                [0.0, -sa, ca],
                [1.0, 0.0, 0.0],
                [0.0, ca, sa],
            ],
            dtype=np.float64,
        )

        sz = self.input_size
        fx_norm = (0.5 * sz) / math.tan(0.5 * self.cam_hfov_rad)
        vfov_half = math.atan(math.tan(0.5 * self.cam_hfov_rad) * self.aspect_ratio)
        fy_norm = (0.5 * sz) / math.tan(vfov_half)
        xs = (np.arange(sz, dtype=np.float32) - 0.5 * sz) / fx_norm
        ys = (np.arange(sz, dtype=np.float32) - 0.5 * sz) / fy_norm
        self._ray_x, self._ray_y = np.meshgrid(xs, ys)
        self._ray_down_angles = self.cam_pitch_rad + np.arctan(ys)

        # Forward flight corridor: -0.18 rad (~10 deg above horizon) to +0.32 rad (~18 deg below).
        # Avoids misreading low indoor ceilings as close walls when camera pitch is 0 deg.
        hy0 = int(round(0.5 * sz + fy_norm * math.tan(-0.18 - self.cam_pitch_rad)))
        hy1 = int(round(0.5 * sz + fy_norm * math.tan(0.32 - self.cam_pitch_rad)))
        self._hy0 = int(np.clip(hy0, int(0.16 * sz), int(0.45 * sz)))
        self._hy1 = int(np.clip(hy1, max(self._hy0 + int(0.20 * sz), int(0.52 * sz)), int(0.74 * sz)))

    def _fit_affine_floor(
        self,
        pred: np.ndarray,
        altitude_agl: float,
        q_ned: Optional[list[float]] = None,
    ) -> Optional[tuple[float, float]]:
        """RANSAC + least-squares affine fit: 1 / z_cam ≈ a * pred + b on the flat ground plane."""
        sz = self.input_size
        if q_ned is not None:
            R_ned_cam = quat_to_rotmat(q_ned) @ self._R_frd_cam
            cam_down_off = float((quat_to_rotmat(q_ned) @ self._cam_offset_frd)[2])
            h_cam = max(0.35, float(altitude_agl) - cam_down_off)
        else:
            R_ned_cam = self._R_frd_cam
            h_cam = max(0.35, float(altitude_agl))

        r_down = R_ned_cam[2, :]  # World-down projection of camera axes [rx, ry, 1]
        y0, y1 = int(0.64 * sz), int(0.93 * sz)
        x0, x1 = int(0.24 * sz), int(0.76 * sz)
        rx = self._ray_x[y0:y1:2, x0:x1:3]
        ry = self._ray_y[y0:y1:2, x0:x1:3]
        p_sub = pred[y0:y1:2, x0:x1:3]

        d_down = r_down[0] * rx + r_down[1] * ry + r_down[2]
        valid = d_down > 0.08
        if int(valid.sum()) < 40:
            return None

        inv_z_true = (d_down[valid] / h_cam).astype(np.float64)
        p_vals = p_sub[valid].astype(np.float64)
        range_ok = (inv_z_true >= 0.10) & (inv_z_true <= 1.45) & (p_vals > 0.12)
        if int(range_ok.sum()) < 36:
            return None

        inv_z_true = inv_z_true[range_ok]
        p_vals = p_vals[range_ok]
        true_z = 1.0 / inv_z_true
        n = len(p_vals)

        # Deterministic spaced pair hypotheses + best inlier refinement (sub-millisecond)
        rng = np.random.default_rng(13)
        idx = rng.integers(0, n, size=(72, 2))
        p0, p1 = p_vals[idx[:, 0]], p_vals[idx[:, 1]]
        iz0, iz1 = inv_z_true[idx[:, 0]], inv_z_true[idx[:, 1]]
        dp = p1 - p0
        good = np.abs(dp) > 0.22
        a_cand = np.where(good, (iz1 - iz0) / np.where(good, dp, 1.0), -1.0)
        b_cand = iz0 - a_cand * p0
        cand_ok = good & (a_cand >= 0.04) & (a_cand <= 0.65) & (b_cand >= -0.30) & (b_cand <= 0.40)
        if not np.any(cand_ok):
            return None

        best_cnt = 0
        best_inl = None
        for k in np.where(cand_ok)[0]:
            z_hat = 1.0 / np.clip(a_cand[k] * p_vals + b_cand[k], 0.04, 4.0)
            inl = np.abs(z_hat - true_z) < 0.16
            cnt = int(inl.sum())
            if cnt > best_cnt:
                best_cnt = cnt
                best_inl = inl

        if best_inl is None or best_cnt < max(24, int(0.25 * n)):
            return None

        A = np.column_stack([p_vals[best_inl], np.ones(best_cnt, dtype=np.float64)])
        a_fit, b_fit = np.linalg.lstsq(A, inv_z_true[best_inl], rcond=None)[0]
        if not (0.04 <= a_fit <= 0.65 and -0.30 <= b_fit <= 0.40):
            return None
        z_ref = 1.0 / np.clip(a_fit * p_vals[best_inl] + b_fit, 0.04, 4.0)
        rms = float(np.sqrt(np.mean((z_ref - true_z[best_inl]) ** 2)))
        if rms > 0.16:
            return None
        return float(a_fit), float(b_fit)

    def estimate(
        self,
        bgr: np.ndarray,
        altitude_agl: Optional[float] = None,
        body_pitch_rad: float = 0.0,
        q_ned: Optional[list[float]] = None,
    ) -> DepthPrediction:
        t0 = time.perf_counter()
        sz = self.input_size
        resized = cv2.resize(bgr, (sz, sz), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        norm = (rgb - _IMAGENET_MEAN) / _IMAGENET_STD
        blob = np.transpose(norm, (2, 0, 1))[None, ...].astype(np.float32)

        raw_pred = self.session.run([self.output_name], {self.input_name: blob})[0][0]
        raw_pred = raw_pred.astype(np.float32, copy=False)
        # Edge-preserving bilateral filter suppresses planar disparity ripple on walls/floors
        pred = cv2.bilateralFilter(raw_pred, d=5, sigmaColor=0.24, sigmaSpace=2.5)
        inf_ms = (time.perf_counter() - t0) * 1000.0

        scale_src = "prior"
        if altitude_agl is not None and 0.45 <= altitude_agl <= 4.5:
            fitted = self._fit_affine_floor(pred, float(altitude_agl), q_ned=q_ned)
            if fitted is not None:
                a_obs, b_obs = fitted
                if not self._affine_calibrated:
                    self._affine_a = float(a_obs)
                    self._affine_b = float(b_obs)
                    self._affine_calibrated = True
                else:
                    self._affine_a = 0.75 * self._affine_a + 0.25 * a_obs
                    self._affine_b = 0.75 * self._affine_b + 0.25 * b_obs
                self._scale_factor = float(1.0 / max(self._affine_a, 0.05))
                scale_src = "affine_floor"

        inv_z = np.maximum(self._affine_a * pred + self._affine_b, 0.045)
        depth_m = np.clip(1.0 / inv_z, self.min_range_m, self.max_range_m).astype(np.float32)

        # Flying-pixel edge discontinuity mask (eliminates silhouette streaks between foreground & walls)
        gx = cv2.Sobel(depth_m, cv2.CV_32F, 1, 0, ksize=3) * 0.25
        gy = cv2.Sobel(depth_m, cv2.CV_32F, 0, 1, ksize=3) * 0.25
        grad_rel = (np.hypot(gx, gy) / np.maximum(depth_m, 0.5)).astype(np.float32)
        flying = cv2.dilate((grad_rel > 0.085).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1)
        valid_mask = (flying == 0)
        if self.cam_pitch_rad < 0.08:
            valid_mask[: int(0.18 * sz), :] = False

        # Smooth log-metric closeness [0.65m .. 14.0m] for readable depth preview + consistent safety alerts
        log_min = math.log(0.65)
        log_max = math.log(14.0)
        closeness = np.clip(
            (log_max - np.log(np.clip(depth_m, 0.65, 14.0))) / (log_max - log_min),
            0.0,
            1.0,
        ).astype(np.float32)

        # Evaluate 5 horizontal sectors in forward flight horizon window
        hy0, hy1 = self._hy0, self._hy1
        sectors_m: dict[str, float] = {}
        sector_close: dict[str, float] = {}
        col_edges = np.linspace(0, sz, 6, dtype=int)
        for i, name in enumerate(SECTOR_NAMES):
            c0, c1 = int(col_edges[i]), int(col_edges[i + 1])
            roi_d = depth_m[hy0:hy1, c0:c1]
            roi_c = closeness[hy0:hy1, c0:c1]
            # 6th percentile depth = conservative clearance catching narrow columns/racks early
            sectors_m[name] = float(np.percentile(roi_d, 6))
            sector_close[name] = float(np.percentile(roi_c, 94))

        return DepthPrediction(
            closeness=closeness,
            depth_m=depth_m,
            sectors_m=sectors_m,
            sector_closeness=sector_close,
            inference_ms=inf_ms,
            scale_factor=float(self._scale_factor),
            scale_source=scale_src,
            valid_mask=valid_mask,
            grad_rel=grad_rel,
        )

    @staticmethod
    def sample_point(pred: DepthPrediction, u_norm: float, v_norm: float) -> tuple[float, float]:
        """Return (depth_m, closeness) around normalized image coordinates [0..1]."""
        h, w = pred.depth_m.shape
        cx = int(np.clip(round(u_norm * (w - 1)), 0, w - 1))
        cy = int(np.clip(round(v_norm * (h - 1)), 0, h - 1))
        x0, x1 = max(0, cx - 2), min(w, cx + 3)
        y0, y1 = max(0, cy - 2), min(h, cy + 3)
        return float(np.median(pred.depth_m[y0:y1, x0:x1])), float(np.median(pred.closeness[y0:y1, x0:x1]))

    @staticmethod
    def colorize(pred: DepthPrediction, out_size: tuple[int, int] = (320, 240)) -> np.ndarray:
        """Render perceptual metric depth preview (TURBO + crisp edge outlines + range scale)."""
        u8 = np.clip(pred.closeness * 255.0, 0, 255).astype(np.uint8)
        cm = cv2.applyColorMap(u8, cv2.COLORMAP_TURBO)
        if pred.grad_rel is not None:
            shade = np.clip(pred.grad_rel * 2.8, 0.0, 0.42)[..., None]
            cm = (cm.astype(np.float32) * (1.0 - shade)).astype(np.uint8)
        vis = cv2.resize(cm, out_size, interpolation=cv2.INTER_LINEAR)
        # Compact bottom distance legend strip (0.7m close/red -> 14m far/blue)
        vh, vw = vis.shape[:2]
        if vw >= 160 and vh >= 100:
            bar_w = vw - 16
            grad_bar = np.linspace(255, 0, bar_w, dtype=np.uint8)[None, :]
            grad_rgb = cv2.applyColorMap(np.repeat(grad_bar, 5, axis=0), cv2.COLORMAP_TURBO)
            vis[vh - 9 : vh - 4, 8 : 8 + bar_w] = grad_rgb
            cv2.putText(vis, "0.7m", (8, vh - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (255, 255, 255), 1)
            cv2.putText(vis, "14m", (vw - 32, vh - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (255, 255, 255), 1)
        return vis


class VoxelMap3D:
    """Online voxel-hashed colored 3D map (world ENU: X=East, Y=North, Z=Up)."""

    def __init__(
        self,
        voxel_size_m: float = 0.08,
        max_voxels: int = 120000,
        cam_hfov_rad: float = 1.5708,
        cam_pitch_rad: float = 0.18,
        cam_offset_frd: tuple[float, float, float] = (0.16, 0.0, -0.04),
        stride: int = 3,
        min_depth_m: float = 0.65,
        max_depth_m: float = 10.5,
    ) -> None:
        self.voxel_size = float(voxel_size_m)
        self.max_voxels = int(max_voxels)
        self.cam_hfov_rad = float(cam_hfov_rad)
        self.cam_pitch_rad = float(cam_pitch_rad)
        self.cam_offset_frd = np.array(cam_offset_frd, dtype=np.float64)
        self.aspect_ratio = 0.75
        self.stride = int(stride)
        self.min_depth_m = float(min_depth_m)
        self.max_depth_m = float(max_depth_m)
        self._R_frd_cam = np.eye(3, dtype=np.float64)
        self.configure_camera(self.cam_hfov_rad, self.cam_pitch_rad, cam_offset_frd, self.aspect_ratio)

        # Voxel storage: key (ix, iy, iz) -> [x_sum, y_sum, z_sum, r_sum, g_sum, b_sum, count]
        self._voxels: dict[tuple[int, int, int], list[float]] = {}
        self.trajectory_enu: list[tuple[float, float, float]] = []

    def configure_camera(
        self,
        cam_hfov_rad: float,
        cam_pitch_rad: float,
        cam_offset_frd: tuple[float, float, float] | list[float] = (0.16, 0.0, -0.04),
        aspect_ratio: float = 0.75,
    ) -> None:
        """Update camera extrinsics/intrinsics for accurate 3D back-projection."""
        self.cam_hfov_rad = float(cam_hfov_rad)
        self.cam_pitch_rad = float(cam_pitch_rad)
        self.cam_offset_frd = np.array(cam_offset_frd, dtype=np.float64)
        self.aspect_ratio = max(0.3, min(2.0, float(aspect_ratio)))
        # Rotate camera optical frame (X=right, Y=down, Z=forward) into drone FRD
        # with downward camera pitch alpha around drone +Y (right):
        ca = math.cos(self.cam_pitch_rad)
        sa = math.sin(self.cam_pitch_rad)
        self._R_frd_cam = np.array(
            [
                [0.0, -sa, ca],
                [1.0, 0.0, 0.0],
                [0.0, ca, sa],
            ],
            dtype=np.float64,
        )

    def clear(self) -> None:
        self._voxels.clear()
        self.trajectory_enu.clear()

    def __len__(self) -> int:
        return len(self._voxels)

    def integrate(
        self,
        bgr: np.ndarray,
        depth_m: np.ndarray,
        pos_ned: tuple[float, float, float],
        q_ned: list[float],
        valid_mask: Optional[np.ndarray] = None,
    ) -> int:
        """Back-project filtered depth frame into ENU voxel grid; returns newly added voxel count."""
        h, w = depth_m.shape
        rgb_small = cv2.cvtColor(cv2.resize(bgr, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)

        # Record drone ENU trajectory
        pn, pe, pd = float(pos_ned[0]), float(pos_ned[1]), float(pos_ned[2])
        self.trajectory_enu.append((pe, pn, -pd))

        # Camera intrinsics matching actual camera FOV & aspect ratio
        fx = (0.5 * w) / math.tan(0.5 * self.cam_hfov_rad)
        vfov_half = math.atan(math.tan(0.5 * self.cam_hfov_rad) * self.aspect_ratio)
        fy = (0.5 * h) / math.tan(vfov_half)
        cx, cy = 0.5 * w, 0.5 * h

        st = self.stride
        # Skip extreme top band on level cameras where rotor tips can intrude
        y_frac = 0.18 if self.cam_pitch_rad < 0.08 else 0.10
        us = np.arange(0, w, st)
        vs = np.arange(int(y_frac * h), int(0.92 * h), st)
        uu, vv = np.meshgrid(us, vs)
        d = depth_m[vv, uu].astype(np.float64)
        valid = (d >= self.min_depth_m) & (d <= self.max_depth_m) & np.isfinite(d)
        if valid_mask is not None and valid_mask.shape == depth_m.shape:
            valid &= valid_mask[vv, uu]
        if not np.any(valid):
            return 0

        dv = d[valid]
        uv = uu[valid].astype(np.float64)
        vv_f = vv[valid].astype(np.float64)
        cols = rgb_small[vv[valid], uu[valid]]

        xc = (uv - cx) / fx * dv
        yc = (vv_f - cy) / fy * dv
        zc = dv
        pts_cam = np.stack([xc, yc, zc], axis=0)  # (3, N)

        pts_frd = (self._R_frd_cam @ pts_cam) + self.cam_offset_frd[:, None]
        R_ned_frd = quat_to_rotmat(q_ned)
        pts_ned = (R_ned_frd @ pts_frd) + np.array([[pn], [pe], [pd]], dtype=np.float64)

        # Convert world NED -> world ENU (E, N, Up)
        xs = pts_ned[1, :]
        ys = pts_ned[0, :]
        zs = -pts_ned[2, :]

        keep = (zs >= -0.25) & (zs <= 5.2)
        xs, ys, zs, cols = xs[keep], ys[keep], zs[keep], cols[keep]
        if xs.size == 0:
            return 0

        inv_v = 1.0 / self.voxel_size
        ixs = np.rint(xs * inv_v).astype(np.int32)
        iys = np.rint(ys * inv_v).astype(np.int32)
        izs = np.rint(zs * inv_v).astype(np.int32)

        added = 0
        voxels = self._voxels
        max_v = self.max_voxels
        for i in range(xs.shape[0]):
            key = (int(ixs[i]), int(iys[i]), int(izs[i]))
            acc = voxels.get(key)
            if acc is None:
                if len(voxels) >= max_v:
                    continue
                voxels[key] = [
                    float(xs[i]),
                    float(ys[i]),
                    float(zs[i]),
                    float(cols[i, 0]),
                    float(cols[i, 1]),
                    float(cols[i, 2]),
                    1.0,
                ]
                added += 1
            elif acc[6] < 20.0:
                acc[0] += float(xs[i])
                acc[1] += float(ys[i])
                acc[2] += float(zs[i])
                acc[3] += float(cols[i, 0])
                acc[4] += float(cols[i, 1])
                acc[5] += float(cols[i, 2])
                acc[6] += 1.0
        return added

    def get_points_and_colors(
        self,
        max_points: int = 40000,
        min_hits: int = 1,
        filter_outliers: bool = False,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return float32 (N, 3) ENU coordinates and uint8 (N, 3) RGB colors."""
        if not self._voxels:
            return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.uint8)

        items = list(self._voxels.items())
        if min_hits > 1 and len(items) >= 1200:
            supported = [(k, v) for k, v in items if v[6] >= float(min_hits)]
            if len(supported) >= 300:
                items = supported

        if filter_outliers and len(items) >= 500:
            vmap = self._voxels
            neighbors = (
                (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1),
                (1, 1, 0), (1, -1, 0), (-1, 1, 0), (-1, -1, 0),
                (1, 0, 1), (1, 0, -1), (-1, 0, 1), (-1, 0, -1),
                (0, 1, 1), (0, 1, -1), (0, -1, 1), (0, -1, -1),
            )
            dense = [
                (k, v) for k, v in items
                if any((k[0] + dx, k[1] + dy, k[2] + dz) in vmap for dx, dy, dz in neighbors)
            ]
            if len(dense) >= 300:
                items = dense

        vals = np.array([v for _, v in items], dtype=np.float64)
        cnt = np.maximum(vals[:, 6:7], 1.0)
        xyz = (vals[:, 0:3] / cnt).astype(np.float32)
        rgb = np.clip(vals[:, 3:6] / cnt, 0, 255).astype(np.uint8)
        if len(xyz) > max_points:
            step = max(1, len(xyz) // max_points)
            xyz = xyz[::step][:max_points]
            rgb = rgb[::step][:max_points]
        return xyz, rgb

    def to_pointcloud2(self, stamp, frame_id: str = "map", max_points: int = 30000) -> PointCloud2:
        """Pack denoised voxel map into sensor_msgs/PointCloud2 (x, y, z, rgb float32)."""
        xyz, rgb = self.get_points_and_colors(
            max_points=max_points,
            min_hits=2 if len(self._voxels) >= 1200 else 1,
        )
        msg = PointCloud2()
        msg.header.stamp = stamp
        msg.header.frame_id = frame_id
        msg.height = 1
        msg.width = int(len(xyz))
        msg.is_bigendian = False
        msg.is_dense = True
        msg.fields = [
            PointField(name="x", offset=0, datatype=PointField.FLOAT32, count=1),
            PointField(name="y", offset=4, datatype=PointField.FLOAT32, count=1),
            PointField(name="z", offset=8, datatype=PointField.FLOAT32, count=1),
            PointField(name="rgb", offset=12, datatype=PointField.FLOAT32, count=1),
        ]
        msg.point_step = 16
        msg.row_step = 16 * int(len(xyz))
        if len(xyz) == 0:
            msg.data = b""
            return msg

        packed_u32 = (
            (rgb[:, 0].astype(np.uint32) << 16)
            | (rgb[:, 1].astype(np.uint32) << 8)
            | rgb[:, 2].astype(np.uint32)
        )
        rgb_f32 = packed_u32.view(np.float32)
        buf = np.empty((len(xyz), 4), dtype=np.float32)
        buf[:, 0:3] = xyz
        buf[:, 3] = rgb_f32
        msg.data = buf.tobytes()
        return msg

    def save_ply(self, path: str | Path) -> int:
        """Write denoised ENU voxel map to standard ASCII PLY file; returns saved vertex count."""
        xyz, rgb = self.get_points_and_colors(
            max_points=self.max_voxels,
            min_hits=2 if len(self._voxels) >= 1200 else 1,
            filter_outliers=True,
        )
        out = Path(path)
        if out.suffix.lower() != ".ply":
            raise ValueError("save_ply target must have a .ply extension")
        if out.is_symlink():
            raise ValueError("Refusing to write PLY map through a symlink")
        out.parent.mkdir(parents=True, exist_ok=True)
        n = int(len(xyz))
        header = (
            "ply\n"
            "format ascii 1.0\n"
            "comment px4_vision_offboard VoxelMap3D (ENU: X=East Y=North Z=Up meters)\n"
            f"element vertex {n}\n"
            "property float x\n"
            "property float y\n"
            "property float z\n"
            "property uchar red\n"
            "property uchar green\n"
            "property uchar blue\n"
            "end_header\n"
        )
        with out.open("w", encoding="ascii") as f:
            f.write(header)
            for i in range(n):
                f.write(
                    f"{xyz[i, 0]:.3f} {xyz[i, 1]:.3f} {xyz[i, 2]:.3f} "
                    f"{int(rgb[i, 0])} {int(rgb[i, 1])} {int(rgb[i, 2])}\n"
                )
        return n
