"""User-facing settings and data-directory helpers."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from . import __version__


ALLOWED_OUTPUT_MODES = ("organize", "archive")
ALLOWED_CONFLICTS = ("skip", "rename", "overwrite")
ALLOWED_MP3_POLICIES = ("preserve", "skip", "transcode-flac")


@dataclass
class Settings:
    # Output and policy
    output_dir: str | None = None
    output_mode: str = "organize"
    conflict_policy: str = "skip"
    mp3_policy: str = "preserve"
    device_compat_cover: bool = False
    # Enrichment
    fetch_cover_online: bool = True
    fetch_lyrics_online: bool = True
    use_lrclib: bool = True
    strip_credits: bool = True
    embed_lyrics_in_flac: bool = False
    allow_legacy_gb18030: bool = True
    # Only converted files are kept by default. Deletion happens after every
    # output of an item has been published, re-read and verified.
    remove_source: bool = True
    # Performance / endpoints
    max_workers: int = 2
    ffmpeg_path: str | None = None
    netease_api_base: str = "https://music.163.com"
    lrclib_api_base: str = "https://lrclib.net/api"
    request_timeout: float = 12.0
    netease_min_interval: float = 0.35
    lrclib_min_interval: float = 0.25
    online_retries: int = 2
    online_cache_ttl: int = 7 * 86400
    confidence_threshold: float = 0.88
    data_dir: str | None = None
    # Runtime secret. Never persisted, serialized, compared, or logged.
    cookie: str | None = field(default=None, repr=False, compare=False)

    def validate(self) -> None:
        if self.output_mode not in ALLOWED_OUTPUT_MODES:
            raise ValueError(f"output_mode must be one of {ALLOWED_OUTPUT_MODES}")
        if self.conflict_policy not in ALLOWED_CONFLICTS:
            raise ValueError(f"conflict_policy must be one of {ALLOWED_CONFLICTS}")
        if self.mp3_policy not in ALLOWED_MP3_POLICIES:
            raise ValueError(f"mp3_policy must be one of {ALLOWED_MP3_POLICIES}")
        if not (1 <= int(self.max_workers) <= 8):
            raise ValueError("max_workers must be between 1 and 8")
        if self.request_timeout <= 0:
            raise ValueError("request_timeout must be positive")
        if not (0.0 < float(self.confidence_threshold) <= 1.0):
            raise ValueError("confidence_threshold must be in (0, 1]")
        if self.output_dir is not None and not str(self.output_dir).strip():
            raise ValueError("output_dir must not be an empty string")

    def public_dict(self, *, for_job_key: bool = False) -> dict[str, Any]:
        """Cookie-free settings suitable for reports and job fingerprints."""
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "cookie"}
        if for_job_key:
            # These affect scheduling/transport, not the produced content.
            for k in (
                "max_workers",
                "request_timeout",
                "netease_min_interval",
                "lrclib_min_interval",
                "online_retries",
                "online_cache_ttl",
                "data_dir",
                "ffmpeg_path",
            ):
                d.pop(k, None)
        d["app_version"] = __version__
        return d

    def copy(self, **changes: Any) -> "Settings":
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        d.update(changes)
        return Settings(**d)


def data_root(settings: Settings | None = None) -> Path:
    override = os.environ.get("NCM_STUDIO_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if settings is not None and settings.data_dir:
        return Path(settings.data_dir).expanduser().resolve()
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "NCMStudio"
        return Path.home() / "AppData" / "Local" / "NCMStudio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "NCMStudio"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "ncm-studio"


def default_report_dir(settings: Settings | None = None) -> Path:
    return data_root(settings) / "reports"
