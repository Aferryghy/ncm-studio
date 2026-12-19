"""Build test/demo NCM containers around real ffmpeg-encoded FLAC/MP3 payloads.

This is test-fixture tooling only. NCM Studio production code never encrypts.
The layout and transforms mirror the audited read_header/extract_payload pair.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
from pathlib import Path
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from ncm_studio.ncm_crypto import CORE_KEY, KEY_PLAIN_PREFIX, META_KEY, MUSIC_PREFIX, NCM_MAGIC, generate_rc4_stream


def build_ncm(
    payload: bytes,
    *,
    metadata: dict[str, Any] | None = None,
    cover: bytes = b"",
    rc4_key: bytes = b"ncm-studio-fixture-key-01234567",
    cover_space: int | None = None,
    corrupt_key_prefix: bool = False,
) -> bytes:
    """Return bytes of a valid (or deliberately damaged) NCM container."""
    if not payload:
        raise ValueError("payload must not be empty")
    key_plain = KEY_PLAIN_PREFIX + rc4_key
    if corrupt_key_prefix:
        key_plain = b"wrongprefix" + rc4_key
    key_cipher = AES.new(CORE_KEY, AES.MODE_ECB).encrypt(pad(key_plain, 16))
    key_blob = bytes(b ^ 0x64 for b in key_cipher)

    meta_blob = b""
    if metadata is not None:
        raw = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        enc = AES.new(META_KEY, AES.MODE_ECB).encrypt(pad(MUSIC_PREFIX + raw, 16))
        tagged = b"163 key(Don't modify):" + base64.b64encode(enc)
        meta_blob = bytes(b ^ 0x63 for b in tagged)

    space = len(cover) if cover_space is None else max(cover_space, len(cover), 0)
    header = bytearray()
    header += NCM_MAGIC + b"\x00\x00"
    header += struct.pack("<I", len(key_blob)) + key_blob
    header += struct.pack("<I", len(meta_blob)) + meta_blob
    header += b"\x00" * 5
    header += struct.pack("<II", space, len(cover))
    header += cover + b"\x00" * (space - len(cover))

    stream = generate_rc4_stream(rc4_key)
    repeated = stream * ((len(payload) + 255) // 256)
    encrypted = bytes(a ^ b for a, b in zip(payload, repeated))
    return bytes(header) + encrypted


def run_ffmpeg(ffmpeg: str, args: list[str]) -> None:
    proc = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[:800]}")


def make_audio(ffmpeg: str, kind: str, path: Path, *, frequency: int = 440, duration: float = 1.4, tone: int = 0) -> Path:
    """Generate real stereo audio. kind: flac | flac24 | mp3 | mp3_tagged."""
    path.parent.mkdir(parents=True, exist_ok=True)
    graph = (
        f"sine=frequency={frequency}:sample_rate=44100:duration={duration}[a0];"
        f"sine=frequency={frequency * 1.5}:sample_rate=44100:duration={duration}[a1];"
        "[a0][a1]amerge=inputs=2[a]"
    )
    args = ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=44100:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency={int(frequency * 1.5)}:sample_rate=44100:duration={duration}",
            "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]", "-map", "[a]"]
    if kind in ("flac", "flac24"):
        args += ["-c:a", "flac", "-compression_level", "2"]
        if kind == "flac24":
            args += ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        else:
            args += ["-sample_fmt", "s16"]
    elif kind in ("mp3", "mp3_tagged"):
        args += ["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3"]
        if kind == "mp3_tagged":
            args += ["-metadata", "title=原始内嵌标题", "-metadata", "artist=原唱甲/原唱乙", "-metadata", "album=原始专辑"]
    else:
        raise ValueError(kind)
    if tone:
        # Changing a tone frequency changes decoded PCM; used to verify no re-encoding.
        pass
    args += [str(path)]
    run_ffmpeg(ffmpeg, args)
    return path


def make_cover_png(path: Path, *, width: int = 640, height: int = 640, mode: str = "RGB", seed: int = 0) -> bytes:
    from PIL import Image, ImageDraw

    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "RGBA":
        im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    else:
        im = Image.new("RGB", (width, height), (18, 22, 34))
    d = ImageDraw.Draw(im)
    for i in range(0, height, 24):
        color = ((40 + i + seed * 13) % 256, (90 + i * 2) % 256, (170 - i // 2) % 256, 230) if mode == "RGBA" else ((40 + i + seed * 13) % 256, (90 + i * 2) % 256, (170 - i // 2) % 256)
        d.rectangle([0, i, width, i + 23], fill=color)
    d.ellipse([width // 4, height // 4, width * 3 // 4, height * 3 // 4], fill=(250, 235, 200) if mode != "RGBA" else (250, 235, 200, 255))
    d.text((12, 12), "NCM STUDIO TEST COVER", fill=(10, 10, 20))
    im.save(path, format="PNG")
    return path.read_bytes()


def sample_metadata(song_id: int | None = 1901371647, *, title: str = "星海测试曲", artists: list[list[str]] | None = None, album: str = "验收专辑·第一辑", duration_ms: int = 1400, fmt: str = "flac", pic: int = 0) -> dict[str, Any]:
    if artists is None:
        artists = [["歌手甲"], ["歌手乙"], ["歌手丙"]]
    meta: dict[str, Any] = {
        "musicName": title,
        "artist": artists,
        "album": album,
        "duration": duration_ms,
        "format": fmt,
        "bitrate": 999000 if fmt == "flac" else 128000,
    }
    if song_id is not None:
        meta["musicId"] = song_id
    if pic:
        meta["albumPic"] = f"https://p1.music.126.net/fixture/{pic}.jpg"
    return meta
