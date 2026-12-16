"""Shared ONNX Runtime session & execution-provider selection helpers."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

import onnxruntime as ort

DEFAULT_PROVIDER_PRIORITY: tuple[str, ...] = (
    "TensorrtExecutionProvider",
    "CUDAExecutionProvider",
    "ROCMExecutionProvider",
    "OpenVINOExecutionProvider",
    "DmlExecutionProvider",
    "CPUExecutionProvider",
)


def resolve_vision_model(filename: str) -> Path:
    """Resolve an ONNX model across PX4_VISION_WS, managed GhostHandler ros_ws, and repo checkouts."""
    candidates: list[Path] = []
    env_ws = os.environ.get("PX4_VISION_WS", "").strip()
    if env_ws:
        candidates.append(Path(env_ws) / "models" / filename)
    candidates.append(Path.home() / ".local" / "share" / "GhostHandler" / "ros_ws" / "models" / filename)
    candidates.append(Path.home() / "px4_vision_ws" / "models" / filename)
    # Walk up from .../ros_ws/install/.../px4_vision_offboard/ort_utils.py or .../ros_ws/src/...
    for parent in Path(__file__).resolve().parents:
        if (parent / "models" / filename).is_file():
            candidates.append(parent / "models" / filename)
            break
    candidates.append(Path.home() / "PycharmProjects" / "GCS" / "vision" / "models" / filename)
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


def select_onnx_providers(
    preferred: Sequence[str] | None = None,
) -> list[str]:
    """Select the best available ONNX Runtime execution providers (GPU -> CPU fallback)."""
    available = set(ort.get_available_providers())
    override = os.environ.get("GH_ONNX_PROVIDERS", "").strip()
    if override:
        chosen = [p.strip() for p in override.split(",") if p.strip() and p.strip() in available]
        if chosen:
            if "CPUExecutionProvider" in available and "CPUExecutionProvider" not in chosen:
                chosen.append("CPUExecutionProvider")
            return chosen

    order = preferred if preferred is not None else DEFAULT_PROVIDER_PRIORITY
    chosen = [p for p in order if p in available]
    if not chosen and "CPUExecutionProvider" in available:
        chosen = ["CPUExecutionProvider"]
    return chosen or list(available)


def create_ort_session(
    model_path: str | Path,
    num_threads: int = 4,
    allow_spinning: bool = False,
) -> tuple[ort.InferenceSession, str]:
    """Create a tuned ONNX Runtime session and return (session, primary_provider)."""
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, int(num_threads))
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if not allow_spinning:
        try:
            opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        except Exception:
            pass

    providers = select_onnx_providers()
    try:
        session = ort.InferenceSession(str(model_path), sess_options=opts, providers=providers)
    except Exception:
        # Fallback cleanly to CPU if a GPU EP fails initialization at runtime
        session = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
    active = session.get_providers()
    return session, (active[0] if active else "CPUExecutionProvider")
