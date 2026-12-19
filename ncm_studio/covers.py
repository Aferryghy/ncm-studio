"""Cover validation and conservative device-compatibility normalization."""

from __future__ import annotations

import io
import warnings
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from .utils import sha256_bytes


MAX_COVER_BYTES = 64 * 1024 * 1024
MAX_COVER_PIXELS = 64_000_000
MAX_COVER_SIDE = 16_384
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP"}
COMPAT_MAX_SIDE = 960


def mode_depth(mode: str) -> int:
    return {
        "1": 1,
        "L": 8,
        "LA": 16,
        "P": 8,
        "RGB": 24,
        "RGBA": 32,
        "CMYK": 32,
        "YCbCr": 24,
        "I;16": 16,
        "I": 32,
        "F": 32,
    }.get(mode, 24)


def inspect_cover(data: bytes, mime_hint: str | None = None) -> dict[str, Any] | None:
    """Fully decode a cover candidate; reject corrupt, oversized or exotic files.

    The returned bytes are always the *original* candidate bytes. A non-None
    result means a complete image decode succeeded, not merely matching magic.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    data = bytes(data)
    if len(data) < 12 or len(data) > MAX_COVER_BYTES:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                fmt = (im.format or "").upper()
                if fmt not in SUPPORTED_FORMATS:
                    return None
                w, h = im.size
                if w <= 0 or h <= 0 or w > MAX_COVER_SIDE or h > MAX_COVER_SIDE or w * h > MAX_COVER_PIXELS:
                    return None
                mode = im.mode
                im.verify()
            # verify() does not decode all pixel data: load a fresh decoder.
            with Image.open(io.BytesIO(data)) as im2:
                im2.load()
                if im2.size != (w, h) or (im2.format or "").upper() != fmt:
                    return None
                mime = Image.MIME.get(fmt) or Image.MIME.get("JPEG")
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return None
    return {
        "bytes": data,
        "mime": mime,
        "format": fmt,
        "width": w,
        "height": h,
        "mode": mode,
        "depth": mode_depth(mode),
        "size": len(data),
        "sha256": sha256_bytes(data),
        "mime_hint": mime_hint,
    }


def normalize_for_device(info: dict[str, Any], device_compat: bool = False) -> dict[str, Any]:
    """Return the exact cover that should be embedded.

    Without the compatibility option the original bytes are kept. With it, a
    baseline 24-bit RGB JPEG is produced: alpha flattened on white, aspect
    ratio kept, longest side at most 960 px. The result is re-decoded and its
    format, mode, dimensions and non-progressive flag are checked.
    """
    if not device_compat:
        return {
            "final_bytes": info["bytes"],
            "mime": info["mime"],
            "format": info["format"],
            "width": info["width"],
            "height": info["height"],
            "depth": info["depth"],
            "normalized": False,
            "raw_sha256": info["sha256"],
            "final_sha256": info["sha256"],
            "raw_size": info["size"],
            "final_size": info["size"],
        }

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(info["bytes"])) as im:
                im.seek(0)
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    background.alpha_composite(rgba)
                    rgb = background.convert("RGB")
                else:
                    rgb = im.convert("RGB")
                if max(rgb.size) > COMPAT_MAX_SIDE:
                    rgb.thumbnail((COMPAT_MAX_SIDE, COMPAT_MAX_SIDE), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=90, progressive=False, optimize=False)
                final = out.getvalue()
            check = inspect_cover(final, "image/jpeg")
            if check is None:
                raise ValueError("normalized cover failed re-decode")
            with Image.open(io.BytesIO(final)) as again:
                progressive = bool(again.info.get("progressive") or again.info.get("progression"))
                if again.format != "JPEG" or again.mode != "RGB" or progressive:
                    raise ValueError("normalized cover is not baseline RGB JPEG")
                if max(again.size) > COMPAT_MAX_SIDE:
                    raise ValueError("normalized cover exceeds 960 px bound")
    except Exception as exc:
        raise ValueError(f"封面规范化失败: {type(exc).__name__}: {exc}") from exc
    return {
        "final_bytes": final,
        "mime": "image/jpeg",
        "format": "JPEG",
        "mode": "RGB",
        "progressive": False,
        "width": check["width"],
        "height": check["height"],
        "depth": 24,
        "normalized": True,
        "raw_sha256": info["sha256"],
        "final_sha256": check["sha256"],
        "raw_size": info["size"],
        "final_size": len(final),
    }
