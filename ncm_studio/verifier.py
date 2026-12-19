"""Strict audio validation and metadata-edit invariants.

For FLAC we compare (a) the audio-frame region after the last metadata block,
(b) decoded STREAMINFO, and (c) a SHA-256 of ffmpeg's strictly decoded PCM.
For MP3 we compare the MPEG audio region and decoded PCM. A metadata edit is
accepted only if these are unchanged; a full-file SHA change is expected.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .errors import AudioDecodeError, AudioInvariantError, CancelledTask
from .utils import sha256_file, sha256_region


def find_ffmpeg(explicit: str | None = None) -> str:
    """Locate a working ffmpeg without requiring a system PATH install."""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("NCM_STUDIO_FFMPEG")
    if env:
        candidates.append(env)
    # A packaged release carries its own FFmpeg next to the extracted runtime.
    # Prefer that known-good build to whatever happens to be on the user's PATH.
    bundle = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and bundle:
        candidates.append(str(Path(bundle) / "ffmpeg.exe"))
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(which)
    try:
        import imageio_ffmpeg  # bundled static ffmpeg wheel

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    for c in candidates:
        p = Path(c)
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    raise AudioDecodeError(
        "未找到 ffmpeg。请安装 imageio-ffmpeg，或在设置中指定 ffmpeg 路径。",
        code="FFMPEG_NOT_FOUND",
    )


class FFmpegAudio:
    def __init__(self, explicit_path: str | None = None, *, timeout: float = 180.0) -> None:
        self.executable = find_ffmpeg(explicit_path)
        self.timeout = timeout

    def pcm_hash(
        self,
        path: str | os.PathLike[str],
        codec: str = "pcm_s32le",
        *,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        """Strictly decode all audio to PCM and return the hash of raw PCM.

        ``-xerror`` and ``-err_detect explode`` make corrupt frames fatal.
        stderr is treated as an error too, because successful runs are silent
        under ``-v error``. Nothing is written to disk by ffmpeg.
        """
        if codec not in ("pcm_s16le", "pcm_s24le", "pcm_s32le", "f32le"):
            raise ValueError("unsupported PCM hash codec")
        cmd = [
            self.executable,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-xerror",
            "-err_detect",
            "explode",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-c:a",
            codec,
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except OSError as exc:
            raise AudioDecodeError(f"无法启动 ffmpeg: {exc}", code="FFMPEG_LAUNCH_FAILED") from exc
        started = time.monotonic()
        out = err = ""
        while True:
            try:
                out, err = proc.communicate(timeout=0.15)
                break
            except subprocess.TimeoutExpired:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    try:
                        proc.communicate(timeout=2)
                    except Exception:
                        pass
                    raise CancelledTask()
                if time.monotonic() - started > self.timeout:
                    proc.kill()
                    try:
                        proc.communicate(timeout=2)
                    except Exception:
                        pass
                    raise AudioDecodeError(
                        f"ffmpeg 解码超过 {self.timeout:.0f} 秒，已中止", code="AUDIO_DECODE_TIMEOUT"
                    )
        if proc.returncode != 0 or err.strip():
            detail = " ".join((err or "").split())[:500]
            raise AudioDecodeError(
                f"ffmpeg 严格解码失败（退出码 {proc.returncode}）: {detail or '未知错误'}",
                code="AUDIO_DECODE_FAILED",
                detail=detail,
            )
        m = re.search(r"SHA256=([0-9a-f]{64})", out or "", re.IGNORECASE)
        if not m:
            raise AudioDecodeError(
                f"无法解析 ffmpeg PCM 哈希输出: {(out or '').strip()[:120]}",
                code="AUDIO_DECODE_FAILED",
            )
        return {"codec": codec, "sha256": m.group(1).lower()}

    def version(self) -> str:
        try:
            p = subprocess.run(
                [self.executable, "-version"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            first = (p.stdout or "").splitlines()[0].strip()
            return first[:160]
        except Exception:
            return "unknown"

    def transcode_mp3_to_flac(
        self,
        mp3_path: str | os.PathLike[str],
        flac_path: str | os.PathLike[str],
        *,
        cancel_event: Any = None,
    ) -> None:
        """Explicit user-selected lossy-source conversion. Never lossless."""
        flac_path = Path(flac_path)
        tmp = flac_path.with_name(f".{flac_path.name}.ffmpeg-tmp.flac")
        cmd = [
            self.executable,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-xerror",
            "-err_detect",
            "explode",
            "-y",
            "-i",
            str(mp3_path),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-c:a",
            "flac",
            # MP3 decoding is natively 16-bit. Pin the FLAC stream to the same
            # sample format so the decoded integers can be compared bit-for-bit
            # against the source instead of comparing different bit depths.
            "-sample_fmt",
            "s16",
            "-compression_level",
            "5",
            "-f",
            "flac",
            str(tmp),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            started = time.monotonic()
            while True:
                try:
                    _, err = proc.communicate(timeout=0.15)
                    break
                except subprocess.TimeoutExpired:
                    if cancel_event is not None and cancel_event.is_set():
                        proc.kill()
                        proc.communicate(timeout=2)
                        raise CancelledTask()
                    if time.monotonic() - started > self.timeout:
                        proc.kill()
                        proc.communicate(timeout=2)
                        raise AudioDecodeError(
                            f"ffmpeg 转码超过 {self.timeout:.0f} 秒，已中止",
                            code="AUDIO_DECODE_TIMEOUT",
                        )
            if proc.returncode != 0 or (err or "").strip():
                raise AudioDecodeError(
                    f"ffmpeg MP3→FLAC 转码失败（退出码 {proc.returncode}）: {' '.join((err or '').split())[:300]}",
                    code="TRANSCODE_FAILED",
                )
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise AudioDecodeError("ffmpeg 未生成 FLAC 输出", code="TRANSCODE_FAILED")
            os.replace(tmp, flac_path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def flac_fingerprint(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Parse FLAC metadata blocks from byte zero and hash the audio region."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as fh:
        if fh.read(4) != b"fLaC":
            raise AudioDecodeError("不是 FLAC（缺少 fLaC 魔数）", code="INVALID_FLAC")
        first = True
        last = False
        blocks = 0
        streaminfo_raw = b""
        streaminfo: dict[str, Any] = {}
        while not last:
            hdr = fh.read(4)
            if len(hdr) != 4:
                raise AudioDecodeError("FLAC 元数据块头被截断", code="INVALID_FLAC")
            last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            length = int.from_bytes(hdr[1:4], "big")
            if btype == 127:
                raise AudioDecodeError("FLAC 元数据块类型非法", code="INVALID_FLAC")
            pos = fh.tell()
            if pos + length > size:
                raise AudioDecodeError("FLAC 元数据块超出文件末尾", code="INVALID_FLAC")
            if first:
                if btype != 0 or length != 34:
                    raise AudioDecodeError("FLAC 首个元数据块不是合法的 STREAMINFO", code="INVALID_FLAC")
                streaminfo_raw = fh.read(34)
                if len(streaminfo_raw) != 34:
                    raise AudioDecodeError("FLAC STREAMINFO 被截断", code="INVALID_FLAC")
                x = int.from_bytes(streaminfo_raw[10:18], "big")
                streaminfo = {
                    "min_block_size": int.from_bytes(streaminfo_raw[0:2], "big"),
                    "max_block_size": int.from_bytes(streaminfo_raw[2:4], "big"),
                    "min_frame_size": int.from_bytes(streaminfo_raw[4:7], "big"),
                    "max_frame_size": int.from_bytes(streaminfo_raw[7:10], "big"),
                    "sample_rate": (x >> 44) & 0xFFFFF,
                    "channels": ((x >> 41) & 0x7) + 1,
                    "bits_per_sample": ((x >> 36) & 0x1F) + 1,
                    "total_samples": x & 0xFFFFFFFFF,
                    "md5": streaminfo_raw[18:34].hex(),
                }
                first = False
            else:
                fh.seek(length, os.SEEK_CUR)
            blocks += 1
            if blocks > 100000:
                raise AudioDecodeError("FLAC 元数据块数量异常", code="INVALID_FLAC")
        audio_offset = fh.tell()
    if audio_offset >= size:
        raise AudioDecodeError("FLAC 没有音频帧数据", code="INVALID_FLAC")
    audio_size = size - audio_offset
    return {
        "format": "flac",
        "file_size": size,
        "audio_offset": audio_offset,
        "audio_size": audio_size,
        "audio_sha256": sha256_region(path, audio_offset, audio_size),
        "streaminfo": streaminfo,
        "streaminfo_sha256": __import__("hashlib").sha256(streaminfo_raw).hexdigest(),
    }


def mp3_audio_fingerprint(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Return ID3v2-aware MPEG audio region fingerprint.

    ID3v2 is at the head and excluded; a trailing ID3v1 tag is excluded too.
    Everything between must remain byte-identical after APIC/text edits.
    """
    path = Path(path)
    size = path.stat().st_size
    if size < 4:
        raise AudioDecodeError("MP3 文件过短", code="INVALID_MP3")
    start = 0
    with open(path, "rb") as fh:
        head = fh.read(10)
        if head.startswith(b"ID3"):
            if len(head) < 10:
                raise AudioDecodeError("ID3v2 头被截断", code="INVALID_MP3")
            flags = head[5]
            if (head[6] | head[7] | head[8] | head[9]) & 0x80:
                raise AudioDecodeError("ID3v2 长度字段非法", code="INVALID_MP3")
            tag_size = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
            start = 10 + tag_size + (10 if (head[3] == 4 and (flags & 0x10)) else 0)
            if start >= size:
                raise AudioDecodeError("ID3v2 大小超出文件", code="INVALID_MP3")
        end = size
        if size - start >= 128:
            fh.seek(size - 128)
            if fh.read(3) == b"TAG":
                end -= 128
        if start >= end:
            raise AudioDecodeError("MP3 没有 MPEG 音频数据", code="INVALID_MP3")
    return {
        "format": "mp3",
        "file_size": size,
        "audio_offset": start,
        "audio_size": end - start,
        "audio_sha256": sha256_region(path, start, end - start),
        "audio_tail_offset": end,
    }


def fingerprint(path: str | os.PathLike[str], fmt: str) -> dict[str, Any]:
    if fmt == "flac":
        return flac_fingerprint(path)
    if fmt == "mp3":
        return mp3_audio_fingerprint(path)
    raise UnsupportedAudioFormatError(f"unsupported audio format: {fmt}")


# Imported late to keep the error class list close to its usage.
from .errors import UnsupportedAudioFormatError  # noqa: E402


def validate_audio(
    path: str | os.PathLike[str],
    fmt: str,
    ffmpeg: FFmpegAudio,
    *,
    cancel_event: Any = None,
    include_s32: bool = True,
    include_s16: bool = False,
) -> dict[str, Any]:
    """Fingerprint + strict decode. Raises AudioDecodeError on any defect."""
    fp = fingerprint(path, fmt)
    pcm: dict[str, Any] = {}
    if include_s32:
        pcm["pcm_s32le"] = ffmpeg.pcm_hash(path, "pcm_s32le", cancel_event=cancel_event)["sha256"]
    if include_s16:
        pcm["pcm_s16le"] = ffmpeg.pcm_hash(path, "pcm_s16le", cancel_event=cancel_event)["sha256"]
    return {"fingerprint": fp, "pcm": pcm}


def verify_metadata_edit(
    before: dict[str, Any],
    after_path: str | os.PathLike[str],
    *,
    ffmpeg: FFmpegAudio,
    payload_sha256: str | None = None,
    cancel_event: Any = None,
) -> dict[str, Any]:
    """Compare untagged payload baseline with the final tagged/remuxed file.

    Handles native FLAC and MP3 (tag-only). Raises AudioInvariantError if any
    invariant fails; never mutates either file.
    """
    fmt = before["fingerprint"]["format"]
    after = validate_audio(after_path, fmt, ffmpeg, cancel_event=cancel_event, include_s32=True)
    bfp, afp = before["fingerprint"], after["fingerprint"]
    same_region = bfp["audio_sha256"] == afp["audio_sha256"] and bfp["audio_size"] == afp["audio_size"]
    same_streaminfo = True
    if fmt == "flac":
        same_streaminfo = bfp["streaminfo"] == afp["streaminfo"] and bfp.get("streaminfo_sha256") == afp.get("streaminfo_sha256")
    same_pcm = before["pcm"]["pcm_s32le"] == after["pcm"]["pcm_s32le"]
    after_sha = sha256_file(after_path, cancel_event=cancel_event)
    exact_copy = payload_sha256 is not None and after_sha == payload_sha256
    ok = same_region and same_streaminfo and same_pcm
    result = {
        "format": fmt,
        "lossless": fmt == "flac",
        "payload_sha256": payload_sha256,
        "output_sha256": after_sha,
        "exact_payload_copy": exact_copy,
        "audio_region_sha256_before": bfp["audio_sha256"],
        "audio_region_sha256_after": afp["audio_sha256"],
        "audio_region_size_before": bfp["audio_size"],
        "audio_region_size_after": afp["audio_size"],
        "audio_region_equal": same_region,
        "streaminfo_before": bfp.get("streaminfo"),
        "streaminfo_after": afp.get("streaminfo"),
        "streaminfo_equal": same_streaminfo,
        "pcm_codec": "pcm_s32le",
        "pcm_sha256_before": before["pcm"]["pcm_s32le"],
        "pcm_sha256_after": after["pcm"]["pcm_s32le"],
        "pcm_equal": same_pcm,
        "strict_decode_ok": True,
        "ok": ok,
    }
    if not ok:
        failed = []
        if not same_region:
            failed.append("音频帧区字节")
        if not same_streaminfo:
            failed.append("STREAMINFO")
        if not same_pcm:
            failed.append("严格解码 PCM")
        raise AudioInvariantError(
            "写标签/封面后音频不变量变化：" + "、".join(failed),
            detail=str({k: result[k] for k in ("audio_region_equal", "streaminfo_equal", "pcm_equal")}),
        )
    return result
