"""What an AgentRTC call asks Signals to put on the heavy GPUs.

The activity's claims are the queue configuration Signals asserts while the
call runs. The postures tell Gaius to yield ``thinking`` and deploy Inkling
on those cards. The weights are non-FP4: FP8 fits two 24 GB cards (TP=2);
BF16 needs four (TP=4). NVFP4 is refused — these 4090s do not run it.
"""
from __future__ import annotations

HEAVY = "root.internal.inference.heavy"
MODEL = "thinkingmachines/Inkling-2-Mini"
GPU_GIB = 24.0
UTIL = 0.90
# Weight files, GiB, before the KV cache. FP8 is the smaller non-FP4 build.
WEIGHT_GIB = {"fp8": 28.0, "bf16": 53.0}
LEGAL = frozenset(WEIGHT_GIB)


def tensor_parallel(precision: str, *, gpu_gib: float = GPU_GIB) -> int:
    """TP=2 when two cards hold the weights, otherwise TP=4."""
    name = (precision or "").strip().lower()
    if name in {"nvfp4", "fp4"}:
        raise ValueError("Inkling on these 4090s is non-FP4")
    weights = WEIGHT_GIB.get(name)
    if weights is None:
        raise ValueError(f"unknown precision {precision!r}")
    usable = 2 * float(gpu_gib) * UTIL
    return 2 if weights <= usable else 4


def vision_enabled() -> bool:
    try:
        from hsengine.config import load_config

        raw = load_config().get("hermes.engine.webrtc.interactive.vision")
    except Exception:
        raw = None
    if raw is None:
        return True
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def precision() -> str:
    try:
        from hsengine.config import load_config

        raw = load_config().get("hermes.engine.webrtc.interactive.vision_precision")
    except Exception:
        raw = None
    name = str(raw or "bf16").strip().lower()
    return name if name in LEGAL else "bf16"


def postures() -> dict[str, str]:
    name = precision()
    tp = tensor_parallel(name)
    return {
        "gaius.endpoint.thinking": "yield",
        "gaius.endpoint.vision": "deploy",
        "gaius.vision.model": MODEL,
        "gaius.vision.precision": name,
        "gaius.vision.tensor_parallel": str(tp),
    }


def heavy_claim() -> tuple[str, int]:
    return (HEAVY, tensor_parallel(precision()))


def local_url() -> str:
    try:
        from hsengine.config import load_config

        raw = load_config().get("hermes.engine.webrtc.interactive.vision_url")
    except Exception:
        raw = None
    text = str(raw or "").strip()
    return text or "http://127.0.0.1:8082/v1"
