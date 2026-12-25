"""Offline mechanical hardware optimizer contract (v0.0.3).

Implements the coupled `(hardware_spec, model_spec) -> runtime_profile`
interface locked in `docs/ROADMAP.md` using only the Python standard library.
No root/admin access, fan control, background daemon, or hardware probing is
performed here; callers pass explicit `HardwareSpec` and `ModelSpec` values.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

DEFAULT_MAX_TEMP_C = 85.0
OS_RAM_RESERVE_GB = 6.0


class ThermalLimitError(RuntimeError):
    """Raised when an optional read-only thermal reading exceeds the limit."""


class HardwareInsufficientError(ValueError):
    """Raised when a model cannot fit safely in available memory."""


@dataclass(frozen=True)
class HardwareSpec:
    cpu_cores: int
    ram_gb: float
    vram_gb: float
    gpu_vendor: str  # "nvidia" | "amd" | "intel" | "apple" | "none"
    gpu_name: str
    os_name: str  # "windows" | "linux" | "macos"
    thermal_c: float | None = None


@dataclass(frozen=True)
class ModelSpec:
    name: str
    size_gb: float
    architecture: str  # "dense" | "moe"
    default_ctx: int = 16384
    min_ctx: int = 4096
    max_ctx: int = 65536
    active_params_b: float | None = None


@dataclass(frozen=True)
class RuntimeProfile:
    model_name: str
    num_ctx: int
    num_thread: int
    num_batch: int
    kv_cache_type: str
    flash_attention: bool
    num_parallel: int
    max_loaded_models: int
    placement_mode: str  # "gpu" | "hybrid" | "cpu"
    support_tier: str
    warnings: tuple[str, ...] = ()


def analyze_resources(hw: HardwareSpec) -> dict[str, float]:
    """Compute conservative usable RAM/VRAM headroom estimates."""
    usable_ram_gb = max(0.0, round(hw.ram_gb - OS_RAM_RESERVE_GB, 2))
    usable_vram_gb = max(0.0, round(hw.vram_gb * 0.85, 2))
    return {
        "usable_ram_gb": usable_ram_gb,
        "usable_vram_gb": usable_vram_gb,
        "combined_usable_gb": round(usable_ram_gb + usable_vram_gb, 2),
    }


def check_thermal_safety(hw: HardwareSpec, max_temp_c: float = DEFAULT_MAX_TEMP_C) -> tuple[bool, str]:
    """Optional read-only thermal gate before/between benchmark runs."""
    if hw.thermal_c is None:
        return (True, "SKIPPED_NO_SENSOR")
    if hw.thermal_c >= max_temp_c:
        return (False, f"OVER_TEMP_{hw.thermal_c:.1f}C_LIMIT_{max_temp_c:.1f}C")
    return (True, "THERMAL_OK")


def optimize_profile(
    hw: HardwareSpec,
    model: ModelSpec,
    max_temp_c: float = DEFAULT_MAX_TEMP_C,
) -> RuntimeProfile:
    """Deterministically compute a bounded runtime profile from (hw, model)."""
    safe, reason = check_thermal_safety(hw, max_temp_c=max_temp_c)
    if not safe:
        raise ThermalLimitError(f"Thermal safety check failed: {reason}")

    res = analyze_resources(hw)
    if model.size_gb > res["combined_usable_gb"]:
        raise HardwareInsufficientError(
            f"{model.name} ({model.size_gb} GB) exceeds combined usable memory "
            f"({res['combined_usable_gb']} GB)"
        )

    warnings: list[str] = []
    if hw.gpu_vendor == "none" or res["usable_vram_gb"] < 1.0:
        placement = "cpu"
    elif model.size_gb <= res["usable_vram_gb"]:
        placement = "gpu"
    else:
        placement = "hybrid"

    if model.architecture == "moe":
        num_ctx = min(model.min_ctx * 2, model.default_ctx, 8192)
        num_batch = 128
        warnings.append("MoE hybrid placement may experience memory pressure under multitasking.")
    elif placement == "gpu":
        num_ctx = min(model.default_ctx, model.max_ctx)
        num_batch = 512 if res["usable_vram_gb"] >= 10.0 else 256
    else:
        num_ctx = min(model.default_ctx, 16384 if res["combined_usable_gb"] >= 20.0 else 8192)
        num_batch = 256

    num_ctx = max(model.min_ctx, min(num_ctx, model.max_ctx))
    num_thread = max(1, min(hw.cpu_cores, 8))
    kv_cache_type = "q8_0" if hw.vram_gb <= 8.0 or placement != "gpu" else "f16"

    if hw.os_name == "windows" and hw.gpu_vendor == "nvidia" and "1660 SUPER" in hw.gpu_name.upper():
        support_tier = "Tier 1 (verified)"
    elif hw.os_name in ("windows", "linux", "macos"):
        support_tier = "Tier 2 (best-effort)"
    else:
        support_tier = "Tier 3 (experimental)"

    return RuntimeProfile(
        model_name=model.name,
        num_ctx=num_ctx,
        num_thread=num_thread,
        num_batch=num_batch,
        kv_cache_type=kv_cache_type,
        flash_attention=True,
        num_parallel=1,
        max_loaded_models=1,
        placement_mode=placement,
        support_tier=support_tier,
        warnings=tuple(warnings),
    )


def benchmark_summary(eval_counts: list[int], eval_durations_ns: list[int]) -> dict[str, float | list[float]]:
    """Compute tokens/s rates separating first-run cold start from steady state."""
    if not eval_counts or len(eval_counts) != len(eval_durations_ns):
        raise ValueError("eval_counts and eval_durations_ns must be non-empty and equal length")
    rates: list[float] = []
    for count, duration in zip(eval_counts, eval_durations_ns):
        if count < 0 or duration <= 0:
            raise ValueError("eval_count must be >= 0 and eval_duration_ns must be > 0")
        rates.append(round(count * 1e9 / duration, 2))
    steady = rates[1:] if len(rates) > 1 else rates
    return {
        "first_run_tps": rates[0],
        "steady_state_tps": steady,
        "median_tps": round(float(statistics.median(rates)), 2),
        "all_rates_tps": rates,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from dataclasses import asdict
    from tools.model_catalog import MODEL_CATALOG, compatibility_matrix

    parser = argparse.ArgumentParser(
        description="Read-only hardware/model profile optimizer (v0.0.3 / v0.0.4)."
    )
    parser.add_argument("--cpu-cores", type=int, required=True)
    parser.add_argument("--ram-gb", type=float, required=True)
    parser.add_argument("--vram-gb", type=float, required=True)
    parser.add_argument("--gpu-vendor", choices=("nvidia", "amd", "intel", "apple", "none"), required=True)
    parser.add_argument("--gpu-name", default="generic")
    parser.add_argument("--os", dest="os_name", choices=("windows", "linux", "macos"), required=True)
    parser.add_argument("--thermal-c", type=float, default=None)
    parser.add_argument("--model", default="ornith-1.5:9b")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)

    hw = HardwareSpec(
        cpu_cores=args.cpu_cores,
        ram_gb=args.ram_gb,
        vram_gb=args.vram_gb,
        gpu_vendor=args.gpu_vendor,
        gpu_name=args.gpu_name,
        os_name=args.os_name,
        thermal_c=args.thermal_c,
    )
    model = next((m for m in MODEL_CATALOG if m.name == args.model), None)
    if model is None:
        raise SystemExit(f"Unknown model {args.model!r}. Available: {[m.name for m in MODEL_CATALOG]}")

    profile = optimize_profile(hw, model)
    payload = {
        "hardware": asdict(hw),
        "resources": analyze_resources(hw),
        "recommended_profile": asdict(profile),
        "compatibility_matrix": compatibility_matrix(hw),
    }
    if args.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        print(f"### Recommended Profile: `{profile.model_name}` ({profile.support_tier})")
        print(f"- Placement: `{profile.placement_mode}` | Context: `{profile.num_ctx}` | Threads: `{profile.num_thread}` | Batch: `{profile.num_batch}`")
        print(f"- KV cache: `{profile.kv_cache_type}` | Flash Attention: `{profile.flash_attention}` | Parallel: `{profile.num_parallel}`")
        if profile.warnings:
            for w in profile.warnings:
                print(f"- Warning: {w}")
        print("")
        print("| Model | Arch | Size (GB) | Status |")
        print("|---|---|---:|---|")
        for row in payload["compatibility_matrix"]:
            print(f"| `{row['model']}` | {row['architecture']} | {row['size_gb']} | `{row['status']}` |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
