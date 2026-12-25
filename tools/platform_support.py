"""Cross-platform portability helpers and honest support-tier labels (v0.0.6)."""

from __future__ import annotations


def normalize_os_name(raw: str) -> str:
    value = raw.strip().lower()
    if value in ("win32", "windows"):
        return "windows"
    if value in ("darwin", "macos", "osx"):
        return "macos"
    if value in ("linux",):
        return "linux"
    raise ValueError(f"Unsupported OS name: {raw!r}")


def detect_platform_tier(os_name: str, arch: str, gpu_vendor: str) -> str:
    """Return the honest support tier for a given OS / arch / GPU tuple."""
    norm_os = normalize_os_name(os_name)
    vendor = gpu_vendor.strip().lower()
    norm_arch = arch.strip().lower()

    if norm_os == "windows" and norm_arch in ("amd64", "x86_64") and vendor == "nvidia":
        return "Tier 1 (verified)"
    if norm_os == "macos" and norm_arch in ("arm64", "aarch64") and vendor == "apple":
        return "Tier 2 (best-effort)"
    if norm_os == "linux" and norm_arch in ("x86_64", "amd64", "arm64", "aarch64"):
        return "Tier 2 (best-effort)"
    return "Tier 3 (experimental)"


def launcher_filename(os_name: str, client: str) -> str:
    """Return the expected thin OS wrapper filename for a client."""
    norm_os = normalize_os_name(os_name)
    clean_client = client.strip().lower()
    if not clean_client or not clean_client.isalnum():
        raise ValueError(f"Invalid client name: {client!r}")
    ext = "cmd" if norm_os == "windows" else "sh"
    return f"ornith-{clean_client}.{ext}"
