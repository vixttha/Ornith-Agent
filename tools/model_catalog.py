"""Offline model compatibility catalog (v0.0.4).

Uses the `HardwareSpec` and `ModelSpec` contracts from `tools/hardware_optimizer.py`
without modifying existing Ollama aliases or downloading weights.
"""

from __future__ import annotations

from tools.hardware_optimizer import HardwareSpec, ModelSpec, analyze_resources

MODEL_CATALOG: tuple[ModelSpec, ...] = (
    ModelSpec(
        name="ornith-1.5:9b",
        size_gb=6.6,
        architecture="dense",
        default_ctx=16384,
        min_ctx=4096,
        max_ctx=65536,
        active_params_b=9.0,
    ),
    ModelSpec(
        name="ornith-1.5:35b",
        size_gb=23.0,
        architecture="moe",
        default_ctx=8192,
        min_ctx=4096,
        max_ctx=32768,
        active_params_b=3.0,
    ),
    ModelSpec(
        name="ornith-1.5:122b",
        size_gb=77.0,
        architecture="moe",
        default_ctx=8192,
        min_ctx=4096,
        max_ctx=32768,
    ),
    ModelSpec(
        name="ornith-1.5:397b",
        size_gb=242.0,
        architecture="moe",
        default_ctx=8192,
        min_ctx=4096,
        max_ctx=32768,
    ),
)


def check_model_compatibility(hw: HardwareSpec, model: ModelSpec) -> dict[str, object]:
    """Classify a model against hardware memory headroom."""
    res = analyze_resources(hw)
    if model.size_gb <= res["usable_vram_gb"]:
        status = "compatible_gpu"
    elif model.size_gb <= res["combined_usable_gb"] * 0.60:
        status = "compatible_hybrid"
    elif model.size_gb <= res["combined_usable_gb"]:
        status = "conditional"
    else:
        status = "insufficient_memory"
    return {
        "model": model.name,
        "architecture": model.architecture,
        "size_gb": model.size_gb,
        "status": status,
        "combined_usable_gb": res["combined_usable_gb"],
    }


def compatibility_matrix(hw: HardwareSpec) -> list[dict[str, object]]:
    """Evaluate all catalog models for a given `HardwareSpec`."""
    return [check_model_compatibility(hw, model) for model in MODEL_CATALOG]
