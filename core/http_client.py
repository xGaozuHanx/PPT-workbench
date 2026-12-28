"""Optional curl_cffi HTTP client export kept at Layer 0 to avoid pulling heavy adapters."""
from __future__ import annotations

try:
    from curl_cffi.requests import Session as CurlCffiSession  # type: ignore
except ImportError:
    CurlCffiSession = None  # type: ignore

__all__ = ["CurlCffiSession"]
