"""Small filesystem/hash helpers shared by all layers."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: str | os.PathLike[str], *, cancel_event: Any = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                from .errors import CancelledTask

                raise CancelledTask()
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_region(path: str | os.PathLike[str], offset: int, size: int) -> str:
    h = hashlib.sha256()
    remaining = size
    with open(path, "rb") as fh:
        fh.seek(offset)
        while remaining > 0:
            chunk = fh.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    if remaining:
        raise IOError(f"region extends past EOF: {path}")
    return h.hexdigest()


def tmp_sibling(path: Path, *, tag: str = "tmp") -> Path:
    """A hidden temp name in the same directory as *path*."""
    return path.with_name(f".{path.name}.{tag}-{os.getpid()}-{secrets.token_hex(4)}")


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes, *, fsync: bool = True) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_sibling(path, tag="atomic")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            if fsync:
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def atomic_write_text(path: str | os.PathLike[str], text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: str | os.PathLike[str], data: Any, *, indent: int = 2) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=indent, default=str) + "\n"
    atomic_write_text(path, text)


def copy_file_atomic(src: str | os.PathLike[str], dst: str | os.PathLike[str], *, cancel_event: Any = None) -> None:
    """Copy to a same-directory temporary file then atomically replace dst."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_sibling(dst, tag="copy")
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    from .errors import CancelledTask

                    raise CancelledTask()
                chunk = fi.read(1024 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(tmp, dst)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def safe_rmtree(path: str | os.PathLike[str]) -> None:
    shutil.rmtree(path, ignore_errors=True)


def read_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def clean_message(exc: BaseException, limit: int = 500) -> str:
    msg = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
    msg = " ".join(str(msg).split())
    return msg[:limit]


def human_size(num: int | float) -> str:
    n = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def dedupe_sorted(paths: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for p in sorted(paths, key=lambda s: s.casefold()):
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def sleep_with_cancel(seconds: float, cancel_event: Any = None) -> None:
    end = time.monotonic() + seconds
    while True:
        if cancel_event is not None and cancel_event.is_set():
            from .errors import CancelledTask

            raise CancelledTask()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 0.1))

