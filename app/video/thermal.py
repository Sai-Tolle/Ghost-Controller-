"""GCS-side colouring of a thermal video stream.

Most thermal cores (and gimbal cameras in "raw" output) send a grayscale
picture in which brightness is heat. Colouring it here, with a 256-entry
lookup table, gives the operator the usual palettes and an isotherm without
any support from the camera. Cameras that already colour their stream should
stay on "Off" (the camera's own palette is passed through untouched).

These are RELATIVE colours: brightness → colour. Temperatures are never
inferred from pixels; real °C only come from a radiometric camera over
MAVLink (CAMERA_THERMAL_RANGE, see backend/mavlink/camera.py).
"""
from __future__ import annotations

import numpy as np

# name → colour stops (position 0..1, (R, G, B))
_STOPS: dict[str, list[tuple[float, tuple[int, int, int]]]] = {
    "whitehot": [(0.0, (0, 0, 0)), (1.0, (255, 255, 255))],
    "blackhot": [(0.0, (255, 255, 255)), (1.0, (0, 0, 0))],
    "ironbow": [
        (0.00, (0, 0, 0)), (0.15, (32, 0, 96)), (0.35, (140, 0, 140)),
        (0.55, (220, 50, 30)), (0.75, (250, 150, 0)), (0.90, (255, 220, 60)),
        (1.00, (255, 255, 230)),
    ],
    "rainbow": [
        (0.00, (0, 0, 80)), (0.20, (0, 60, 255)), (0.40, (0, 220, 220)),
        (0.60, (60, 230, 40)), (0.80, (255, 200, 0)), (1.00, (255, 20, 0)),
    ],
    "arctic": [
        (0.00, (8, 16, 64)), (0.35, (20, 90, 200)), (0.60, (120, 200, 255)),
        (0.80, (255, 190, 60)), (1.00, (255, 250, 220)),
    ],
    "lava": [
        (0.00, (0, 0, 0)), (0.30, (40, 40, 120)), (0.55, (200, 30, 40)),
        (0.80, (255, 160, 20)), (1.00, (255, 255, 255)),
    ],
}

PALETTES: list[dict] = [
    {"id": "off", "label": "Off"},
    {"id": "whitehot", "label": "White hot"},
    {"id": "blackhot", "label": "Black hot"},
    {"id": "ironbow", "label": "Ironbow"},
    {"id": "rainbow", "label": "Rainbow"},
    {"id": "arctic", "label": "Arctic"},
    {"id": "lava", "label": "Lava"},
]
PALETTE_IDS = tuple(p["id"] for p in PALETTES)
IR_MODES: list[dict] = [
    {"id": "off", "label": "Off"},
    {"id": "ir_boost", "label": "IR Boost"},
    {"id": "nv_green", "label": "NV Green"},
]
IR_MODE_IDS = tuple(m["id"] for m in IR_MODES)
ISOTHERM_BGR = np.array([40, 40, 255], dtype=np.uint8)     # vivid red


def _build_lut(stops) -> np.ndarray:
    """256×3 uint8 LUT in BGR (the video pipeline's channel order)."""
    xs = np.array([s[0] for s in stops]) * 255.0
    rgb = np.array([s[1] for s in stops], dtype=np.float64)
    i = np.arange(256, dtype=np.float64)
    lut = np.stack([np.interp(i, xs, rgb[:, c]) for c in range(3)], axis=1)
    return np.clip(np.rint(lut), 0, 255).astype(np.uint8)[:, ::-1].copy()


_LUTS = {name: _build_lut(stops) for name, stops in _STOPS.items()}


def palette_lut(name: str) -> np.ndarray | None:
    return _LUTS.get(name)


def palette_gradient(name: str, steps: int = 16) -> list[str]:
    """Hex colours (low → high) for drawing the palette's scale bar in QML."""
    lut = _LUTS.get(name)
    if lut is None:
        return []
    idx = np.linspace(0, 255, max(2, steps)).round().astype(int)
    return ["#%02X%02X%02X" % (int(lut[k, 2]), int(lut[k, 1]), int(lut[k, 0])) for k in idx]


def intensity(frame_bgr: np.ndarray) -> np.ndarray:
    """Luma 0..255 (uint8) of a BGR frame; cheap integer Rec.601 weights."""
    f = frame_bgr.astype(np.uint16)
    return ((f[..., 0] * 29 + f[..., 1] * 150 + f[..., 2] * 77) >> 8).astype(np.uint8)


def colorize(frame_bgr: np.ndarray, palette: str, isotherm: int | None = None) -> np.ndarray:
    """Return a new BGR frame coloured with `palette`. With `isotherm`
    (0..255), every pixel at least that bright is painted red on top.
    Unknown palette / "off" returns the frame unchanged."""
    lut = _LUTS.get(palette)
    if lut is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        return frame_bgr
    gray = intensity(frame_bgr)
    out = lut[gray]
    if isotherm is not None:
        out[gray >= int(isotherm)] = ISOTHERM_BGR
    return out


def enhance_ir(frame_bgr: np.ndarray, ir_mode: str) -> np.ndarray:
    """Apply GCS-side low-light / NIR enhancement (`ir_boost` grayscale stretch
    with gamma 0.72, or `nv_green` night-vision phosphor green tint)."""
    if ir_mode not in ("ir_boost", "nv_green") or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        return frame_bgr
    gray = intensity(frame_bgr)
    lo = int(np.percentile(gray, 2))
    hi = int(np.percentile(gray, 99))
    span = max(16, hi - lo)
    norm = np.clip((gray.astype(np.float32) - lo) / span, 0.0, 1.0)
    luma = np.clip(np.rint(np.power(norm, 0.72) * 255.0), 0, 255).astype(np.uint8)
    if ir_mode == "ir_boost":
        return np.repeat(luma[..., None], 3, axis=2)
    out = np.empty_like(frame_bgr)
    # BGR order: subtle blue/red shoulder with crisp phosphor green channel
    out[..., 0] = (luma.astype(np.uint16) * 72 >> 8).astype(np.uint8)
    out[..., 1] = luma
    out[..., 2] = (luma.astype(np.uint16) * 52 >> 8).astype(np.uint8)
    return out
