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
import onnxruntime as ort
from sensor_msgs.msg import PointCloud2, PointField

_WS_ROOT = Path(os.environ.get("PX4_VISION_WS", str(Path.home() / "px4_vision_ws")))
DEFAULT_DEPTH_ONNX = _WS_ROOT / "models" / "depth_anything_v2_vits_252.onnx"
SECTOR_NAMES = ("far_left", "left", "center", "right", "far_right")
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@dataclass
class DepthPrediction:
    closeness: np.ndarray        # float32 (H, W) in [0..1], 1=nearest
    depth_m: np.ndarray          # float32 (H, W) calibrated pseudo-metric depth in meters
    sectors_m: dict[str, float]  # 5 horizontal clearance distances (15th percentile, meters)
    sector_closeness: dict[str, float]
    inference_ms: float
    scale_factor: float
    scale_source: str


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
        self.min_range_m = float(min_range_m)
        self.max_range_m = float(max_range_m)

        so = ort.SessionOptions()
        so.intra_op_num_threads = int(num_threads)
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(self.model_path), sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

        self._scale_factor: float = 4.4

        # Precompute floor-patch view angles for metric scale grounding when airborne
        sz = self.input_size
        fy = (0.5 * sz) / math.tan(0.5 * self.cam_hfov_rad * (480.0 / 640.0))
        # Using square model grid vs 640x480 aspect: vertical FOV maps 0..sz to -vfov/2..+vfov/2
        vfov_half = math.atan(math.tan(0.5 * self.cam_hfov_rad) * (480.0 / 640.0))
        fy_norm = (0.5 * sz) / math.tan(vfov_half)
        ys = np.arange(sz, dtype=np.float32) - 0.5 * sz
        self._ray_down_angles = self.cam_pitch_rad + np.arctan(ys / fy_norm)

    def estimate(
        self,
        bgr: np.ndarray,
        altitude_agl: Optional[float] = None,
        body_pitch_rad: float = 0.0,
    ) -> DepthPrediction:
        t0 = time.perf_counter()
        sz = self.input_size
        resized = cv2.resize(bgr, (sz, sz), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        norm = (rgb - _IMAGENET_MEAN) / _IMAGENET_STD
        blob = np.transpose(norm, (2, 0, 1))[None, ...].astype(np.float32)

        pred = self.session.run([self.output_name], {self.input_name: blob})[0][0]
        pred = pred.astype(np.float32, copy=False)
        inf_ms = (time.perf_counter() - t0) * 1000.0

        # Use global disparity anchors (0.35 far .. 5.50 close) instead of per-frame
        # min/max percentiles so close flat walls filling the FOV stay flagged as near.
        closeness = np.clip((pred - 0.35) / 5.15, 0.0, 1.0).astype(np.float32)
        raw_inv = np.maximum(pred, 0.30)

        scale_src = "prior"
        if altitude_agl is not None and 0.45 <= altitude_agl <= 4.0:
            # Lower-center floor band rows [0.80*sz : 0.94*sz], cols [0.35*sz : 0.65*sz]
            y0, y1 = int(0.80 * sz), int(0.94 * sz)
            x0, x1 = int(0.35 * sz), int(0.65 * sz)
            mid_y = (y0 + y1) // 2
            down_ang = float(self._ray_down_angles[mid_y] - body_pitch_rad)
            if down_ang > 0.22:
                patch_inv = float(np.median(raw_inv[y0:y1, x0:x1]))
                r_floor = float(altitude_agl) / math.sin(down_ang)
                if 0.6 <= r_floor <= 6.5 and patch_inv > 0.40:
                    s_obs = float(np.clip(0.55 * r_floor * patch_inv, 3.6, 5.4))
                    self._scale_factor = 0.88 * self._scale_factor + 0.12 * s_obs
                    scale_src = "floor_agl"

        depth_m = np.clip(self._scale_factor / raw_inv, self.min_range_m, self.max_range_m).astype(
            np.float32
        )

        # Evaluate 5 horizontal sectors in forward flight horizon window [0.16*sz .. 0.60*sz]
        hy0, hy1 = int(0.16 * sz), int(0.60 * sz)
        sectors_m: dict[str, float] = {}
        sector_close: dict[str, float] = {}
        col_edges = np.linspace(0, sz, 6, dtype=int)
        for i, name in enumerate(SECTOR_NAMES):
            c0, c1 = int(col_edges[i]), int(col_edges[i + 1])
            roi_d = depth_m[hy0:hy1, c0:c1]
            roi_c = closeness[hy0:hy1, c0:c1]
            # 15th percentile depth = conservative clearance to closest salient surface in sector
            sectors_m[name] = float(np.percentile(roi_d, 15))
            sector_close[name] = float(np.percentile(roi_c, 85))

        return DepthPrediction(
            closeness=closeness,
            depth_m=depth_m,
            sectors_m=sectors_m,
            sector_closeness=sector_close,
            inference_ms=inf_ms,
            scale_factor=float(self._scale_factor),
            scale_source=scale_src,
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
        """Render colorized depth preview (hot/bright = close obstacle, dark/blue = far)."""
        u8 = np.clip(pred.closeness * 255.0, 0, 255).astype(np.uint8)
        cm = cv2.applyColorMap(u8, cv2.COLORMAP_INFERNO)
        return cv2.resize(cm, out_size, interpolation=cv2.INTER_NEAREST)


class VoxelMap3D:
    """Online voxel-hashed colored 3D map (world ENU: X=East, Y=North, Z=Up)."""

    def __init__(
        self,
        voxel_size_m: float = 0.14,
        max_voxels: int = 80000,
        cam_hfov_rad: float = 1.5708,
        cam_pitch_rad: float = 0.18,
        cam_offset_frd: tuple[float, float, float] = (0.16, 0.0, -0.04),
        stride: int = 6,
        min_depth_m: float = 0.65,
        max_depth_m: float = 9.0,
    ) -> None:
        self.voxel_size = float(voxel_size_m)
        self.max_voxels = int(max_voxels)
        self.cam_hfov_rad = float(cam_hfov_rad)
        self.cam_pitch_rad = float(cam_pitch_rad)
        self.cam_offset_frd = np.array(cam_offset_frd, dtype=np.float64)
        self.stride = int(stride)
        self.min_depth_m = float(min_depth_m)
        self.max_depth_m = float(max_depth_m)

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

        # Voxel storage: key (ix, iy, iz) -> [x_sum, y_sum, z_sum, r_sum, g_sum, b_sum, count]
        self._voxels: dict[tuple[int, int, int], list[float]] = {}
        self.trajectory_enu: list[tuple[float, float, float]] = []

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
    ) -> int:
        """Back-project depth frame into ENU voxel grid; returns newly added voxel count."""
        h, w = depth_m.shape
        rgb_small = cv2.cvtColor(cv2.resize(bgr, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)

        # Record drone ENU trajectory
        pn, pe, pd = float(pos_ned[0]), float(pos_ned[1]), float(pos_ned[2])
        self.trajectory_enu.append((pe, pn, -pd))

        # Camera intrinsics matching 4:3 image FOV
        fx = (0.5 * w) / math.tan(0.5 * self.cam_hfov_rad)
        vfov_half = math.atan(math.tan(0.5 * self.cam_hfov_rad) * (480.0 / 640.0))
        fy = (0.5 * h) / math.tan(vfov_half)
        cx, cy = 0.5 * w, 0.5 * h

        st = self.stride
        us = np.arange(0, w, st)
        vs = np.arange(int(0.10 * h), int(0.92 * h), st)
        uu, vv = np.meshgrid(us, vs)
        d = depth_m[vv, uu].astype(np.float64)
        valid = (d >= self.min_depth_m) & (d <= self.max_depth_m) & np.isfinite(d)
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

        keep = (zs >= -0.8) & (zs <= 6.5)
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

    def get_points_and_colors(self, max_points: int = 40000) -> tuple[np.ndarray, np.ndarray]:
        """Return float32 (N, 3) ENU coordinates and uint8 (N, 3) RGB colors."""
        if not self._voxels:
            return np.zeros((0, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.uint8)
        vals = np.array(list(self._voxels.values()), dtype=np.float64)
        cnt = np.maximum(vals[:, 6:7], 1.0)
        xyz = (vals[:, 0:3] / cnt).astype(np.float32)
        rgb = np.clip(vals[:, 3:6] / cnt, 0, 255).astype(np.uint8)
        if len(xyz) > max_points:
            step = max(1, len(xyz) // max_points)
            xyz = xyz[::step][:max_points]
            rgb = rgb[::step][:max_points]
        return xyz, rgb

    def to_pointcloud2(self, stamp, frame_id: str = "map", max_points: int = 25000) -> PointCloud2:
        """Pack voxel map into sensor_msgs/PointCloud2 (x, y, z, rgb float32)."""
        xyz, rgb = self.get_points_and_colors(max_points=max_points)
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
        """Write ENU voxel map to standard ASCII PLY file; returns saved vertex count."""
        xyz, rgb = self.get_points_and_colors(max_points=self.max_voxels)
        out = Path(path)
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
