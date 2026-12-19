"""NCM container parser and streaming payload extraction.

Adapted from lissettecarlr/ncmdump ``ncmdump/core.py`` (MIT,
Copyright (c) 2024 kala; original core credits Nzix and kuon), with input
bounds checks, independent key/metadata validation, streaming extraction to a
work file, cancellation and hashing added for NCM Studio.

Only the container layer lives here. No audio format is inferred from file
size or from metadata: callers must inspect the extracted payload's magic.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from Crypto.Util.strxor import strxor

from .errors import (
    CancelledTask,
    CorruptNCMError,
    NCMKeyError,
    NCMMetaError,
    NCMStudioError,
    NotNCMError,
    UnsupportedAudioFormatError,
)

# Constants cross-checked against taurusxin/ncmdump v2 and lissettecarlr/ncmdump.
NCM_MAGIC = b"CTENFDAM"
CORE_KEY = bytes.fromhex("687A4852416D736F356B496E62617857")
META_KEY = bytes.fromhex("2331346C6A6B5F215C5D2630553C2728")
KEY_PLAIN_PREFIX = b"neteasecloudmusic"
META_PREFIX = b"163 key(Don't modify):"
MUSIC_PREFIX = b"music:"

MAX_KEY_LENGTH = 4096
MAX_METADATA_LENGTH = 16 * 1024 * 1024
MAX_IMAGE_SIZE = 64 * 1024 * 1024
CHUNK_SIZE = 64 * 1024  # multiple of the 256-byte RC4 period


@dataclass
class NCMHeader:
    """Parsed container envelope. ``rc4_stream`` is a runtime-only secret."""

    audio_offset: int
    file_size: int
    rc4_stream: bytes = field(repr=False)
    metadata: dict[str, Any] = field(default_factory=dict)
    metadata_present: bool = False
    cover_bytes: bytes | None = field(default=None, repr=False)
    cover_space: int = 0
    cover_size: int = 0
    format_hint: str | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "audio_offset": self.audio_offset,
            "file_size": self.file_size,
            "metadata_present": self.metadata_present,
            "cover_space": self.cover_space,
            "cover_size": self.cover_size,
            "embedded_cover_present": bool(self.cover_bytes),
            "format_hint": self.format_hint,
            "metadata_keys": sorted(str(k) for k in self.metadata.keys()),
        }


def _read_exact(fh: Any, n: int, what: str) -> bytes:
    if n < 0:
        raise CorruptNCMError(f"invalid length while reading {what}")
    data = fh.read(n)
    if len(data) != n:
        raise CorruptNCMError(
            f"文件被截断：读取 {what} 需要 {n} 字节，实际只有 {len(data)} 字节",
            code="TRUNCATED_NCM",
        )
    return data


def _u32(fh: Any, what: str) -> int:
    return struct.unpack("<I", _read_exact(fh, 4, what))[0]


def generate_rc4_stream(key_data: bytes) -> bytes:
    """Standard RC4 KSA; payload byte N uses ``rotated[N % 256]``.

    The one-byte rotation (index 1 first) is the NetEase variant and is kept
    exactly as in the upstream implementations.
    """
    if not key_data:
        raise NCMKeyError("RC4 密钥为空")
    key = bytearray(key_data)
    s = bytearray(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % klen]) & 0xFF
        s[i], s[j] = s[j], s[i]
    stream = bytes(s[(s[i] + s[(i + s[i]) & 0xFF]) & 0xFF] for i in range(256))
    return stream[1:] + stream[:1]


def _aes_decrypt_unpad(key: bytes, ciphertext: bytes, *, error_cls: type[NCMStudioError]) -> bytes:
    if not ciphertext or len(ciphertext) % 16 != 0:
        raise error_cls("AES 密文长度不是 16 的倍数")
    try:
        raw = AES.new(key, AES.MODE_ECB).decrypt(ciphertext)
        return unpad(raw, AES.block_size)
    except ValueError as exc:
        raise error_cls("AES 解密或 PKCS#7 去填充失败") from exc


def read_header(path: str | os.PathLike[str]) -> NCMHeader:
    """Parse an NCM envelope without extracting audio.

    Raises NotNCMError for a different magic, CorruptNCMError for truncated or
    inconsistent lengths, and typed key/metadata errors for bad encrypted
    fields. Nothing from the file is executed or interpreted beyond JSON.
    """
    path = Path(path)
    try:
        file_size = path.stat().st_size
        fh = open(path, "rb")
    except OSError as exc:
        raise CorruptNCMError(f"无法读取源文件: {exc}", code="SOURCE_READ_FAILED") from exc
    with fh:
        head = fh.read(8)
        if len(head) < 8:
            # Recognize a truncated NCM if the available prefix still matches.
            if NCM_MAGIC.startswith(head) and head:
                raise CorruptNCMError("NCM 文件头被截断", code="TRUNCATED_NCM")
            raise NotNCMError("不是标准 NCM 文件（缺少 CTENFDAM 魔数）")
        if head != NCM_MAGIC:
            raise NotNCMError("不是标准 NCM 文件（缺少 CTENFDAM 魔数）")
        _read_exact(fh, 2, "保留字段")

        key_len = _u32(fh, "RC4 密钥长度")
        if key_len == 0 or key_len > MAX_KEY_LENGTH:
            raise CorruptNCMError(f"RC4 密钥长度异常: {key_len}")
        key_cipher = bytes(b ^ 0x64 for b in _read_exact(fh, key_len, "RC4 密钥密文"))
        key_plain = _aes_decrypt_unpad(CORE_KEY, key_cipher, error_cls=NCMKeyError)
        if not key_plain.startswith(KEY_PLAIN_PREFIX):
            raise NCMKeyError("RC4 密钥明文前缀校验失败")
        rc4_key = key_plain[len(KEY_PLAIN_PREFIX) :]
        if not rc4_key:
            raise NCMKeyError("RC4 密钥为空")
        rc4_stream = generate_rc4_stream(rc4_key)

        meta_len = _u32(fh, "元数据长度")
        if meta_len > MAX_METADATA_LENGTH:
            raise CorruptNCMError(f"元数据长度异常: {meta_len}")
        metadata: dict[str, Any] = {}
        metadata_present = False
        if meta_len:
            meta_xored = bytes(b ^ 0x63 for b in _read_exact(fh, meta_len, "元数据密文"))
            if not meta_xored.startswith(META_PREFIX):
                raise NCMMetaError("元数据前缀校验失败")
            b64_part = meta_xored[len(META_PREFIX) :]
            try:
                cipher = base64.b64decode(b64_part, validate=True)
            except Exception as exc:
                raise NCMMetaError("元数据 Base64 解码失败") from exc
            plain = _aes_decrypt_unpad(META_KEY, cipher, error_cls=NCMMetaError)
            if not plain.startswith(MUSIC_PREFIX):
                raise NCMMetaError("元数据 music: 前缀校验失败")
            try:
                obj = json.loads(plain[len(MUSIC_PREFIX) :].decode("utf-8", errors="strict"))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                raise NCMMetaError("元数据 JSON 解析失败") from exc
            if not isinstance(obj, dict):
                raise NCMMetaError("元数据 JSON 顶层不是对象")
            metadata = obj
            metadata_present = True

        _read_exact(fh, 5, "CRC/保留字段")
        image_space = _u32(fh, "封面预留长度")
        image_size = _u32(fh, "封面数据长度")
        if image_size > image_space:
            raise CorruptNCMError("封面长度大于预留区长度")
        if image_size > MAX_IMAGE_SIZE:
            raise CorruptNCMError(f"封面数据异常大: {image_size}")
        cover_pos = fh.tell()
        audio_offset = cover_pos + image_space
        if audio_offset >= file_size:
            raise CorruptNCMError(
                "音频载荷为空：封面区之后没有数据",
                code="TRUNCATED_NCM",
            )
        if audio_offset > file_size:
            raise CorruptNCMError(
                "文件被截断：封面区超出文件末尾",
                code="TRUNCATED_NCM",
            )
        cover_bytes: bytes | None = None
        if image_size:
            cover_bytes = _read_exact(fh, image_size, "内嵌封面")

        hint = metadata.get("format")
        return NCMHeader(
            audio_offset=audio_offset,
            file_size=file_size,
            rc4_stream=rc4_stream,
            metadata=metadata,
            metadata_present=metadata_present,
            cover_bytes=cover_bytes,
            cover_space=image_space,
            cover_size=image_size,
            format_hint=str(hint)[:32] if hint is not None else None,
        )


ProgressFn = Callable[[int, int], None]


def extract_payload(
    source: str | os.PathLike[str],
    output: str | os.PathLike[str],
    header: NCMHeader | None = None,
    *,
    progress: ProgressFn | None = None,
    cancel_event: Any = None,
    chunk_size: int = CHUNK_SIZE,
) -> dict[str, Any]:
    """Decrypt the payload to *output* in fixed-period chunks.

    The destination's parent is used for the temporary file; ``os.replace``
    publishes only a fully written and hashed payload. The caller's work
    directory (not the final music path) is written here.
    """
    if chunk_size <= 0 or chunk_size % 256 != 0:
        raise ValueError("chunk_size must be a positive multiple of 256")
    source, output = Path(source), Path(output)
    header = header or read_header(source)
    total = header.file_size - header.audio_offset
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f".{output.name}.extract-{os.getpid()}.tmp")
    h = hashlib.sha256()
    written = 0
    try:
        with open(source, "rb") as fi, open(tmp, "wb") as fo:
            fi.seek(header.audio_offset)
            remaining = total
            while remaining > 0:
                if cancel_event is not None and cancel_event.is_set():
                    raise CancelledTask()
                chunk = fi.read(min(chunk_size, remaining))
                if not chunk:
                    raise CorruptNCMError("解密过程中源文件提前结束", code="TRUNCATED_NCM")
                keystream = header.rc4_stream * ((len(chunk) + 255) // 256)
                plain = strxor(chunk, keystream[: len(chunk)])
                fo.write(plain)
                h.update(plain)
                written += len(chunk)
                remaining -= len(chunk)
                if progress is not None:
                    progress(written, total)
            fo.flush()
            os.fsync(fo.fileno())
        if written != total:
            raise CorruptNCMError("解密载荷大小不一致", code="TRUNCATED_NCM")
        os.replace(tmp, output)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return {
        "sha256": h.hexdigest(),
        "size": written,
        "source_audio_offset": header.audio_offset,
    }


def detect_audio_format(payload: str | os.PathLike[str] | bytes) -> str:
    """Detect the inner codec from real magic bytes.

    ``fLaC`` → ``flac``. ID3v2 or an MPEG audio frame sync → ``mp3``.
    Anything else raises UnsupportedAudioFormatError; metadata is never used.
    """
    if isinstance(payload, (bytes, bytearray)):
        head = bytes(payload[:16])
    else:
        with open(payload, "rb") as fh:
            head = fh.read(16)
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"ID3"):
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        # MPEG audio frame sync (version/layer bits are validated by ffmpeg).
        return "mp3"
    label = head[:8].hex() if head else "<empty>"
    raise UnsupportedAudioFormatError(
        f"载荷魔数不是 FLAC 或 MP3（前 16 字节: {label}）"
    )

