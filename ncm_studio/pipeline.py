"""Conversion pipeline: NCM -> verified audio + lyrics, with recovery.

Design invariants
----------------
* The source ``.ncm`` is opened read-only and its SHA-256 is rechecked before
  publication.  With the default ``remove_source=True`` it is deleted only
  after every delivered file has been published and re-read successfully;
  ``remove_source=False`` keeps the historical keep-source behaviour.
* Native FLAC is only ever copied/tagged.  MP3 stays MP3 by default; the
  explicit ``transcode-flac`` policy decodes with FFmpeg and always reports the
  result as lossy-sourced, never as lossless.
* Every metadata/cover write is staged in the job workspace and compared with
  the baseline: FLAC audio region + STREAMINFO + decoded PCM, or MP3 MPEG
  region + decoded PCM.  The staged file is then copied to a same-directory
  temporary and atomically replaced.
* Cleaned lyric files are published before the audio file (audio is the commit
  marker).  No raw/original backup assets are written.  A durable publish
  intent lets the next run finish a crash-interrupted item and source cleanup.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Settings
from .covers import inspect_cover, normalize_for_device
from .errors import (
    AudioInvariantError,
    AudioDecodeError,
    CancelledTask,
    NCMStudioError,
    PublishError,
    TaggingError,
)
from .language import detect_language
from .lyrics import LyricResolution, find_sidecar, resolve_lyrics
from .ncm_crypto import NCMHeader, detect_audio_format, extract_payload, read_header
from .online import OnlineClient, redact
from .state import JobStore, StateError, summarize_job
from .tags import apply_mutations, merge_trusted_metadata, parse_ncm_metadata, plan_mutations, read_audio_tags
from .utils import (
    atomic_write_bytes,
    clean_message,
    copy_file_atomic,
    now_iso,
    safe_rmtree,
    sha256_bytes,
    sha256_file,
    sleep_with_cancel,
)
from .verifier import FFmpegAudio, find_ffmpeg, validate_audio, verify_metadata_edit

STAGES: list[tuple[str, str]] = [
    ("read", "读取 NCM 容器"),
    ("extract", "解密内部载荷"),
    ("validate", "魔数识别与严格校验"),
    ("enrich", "封面、标签与歌词整理"),
    ("stage", "写入暂存文件并复核"),
    ("publish", "原子发布与结果校验"),
]
STAGE_LABEL = dict(STAGES)

# Collision selection and publication are serialized within this process so
# two workers cannot choose and replace the same newly-created output name.
_PUBLISH_SERIAL_LOCK = threading.RLock()


class _SkipItem(Exception):
    def __init__(self, status: str, reason: str, message: str, *, stage: str = "enrich") -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message
        self.stage = stage


@dataclass
class Discovery:
    inputs: list[str]
    ignored: list[dict[str, str]]


def discover_inputs(paths: list[str], *, recursive: bool = True, cancel_event: threading.Event | None = None) -> Discovery:
    """Expand files/folders into a stable, de-duplicated list of .ncm files."""
    found: list[str] = []
    seen: set[str] = set()
    ignored: list[dict[str, str]] = []
    for raw in paths:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledTask()
        p = Path(str(raw)).expanduser()
        try:
            is_dir = p.is_dir()
            is_file = p.is_file()
        except OSError as exc:
            ignored.append({"path": str(p), "reason": "unreadable", "detail": clean_message(exc)})
            continue
        if is_file:
            if p.suffix.casefold() == ".ncm":
                ap = os.path.abspath(str(p))
                key = os.path.normcase(ap)
                if key not in seen:
                    seen.add(key)
                    found.append(ap)
            else:
                ignored.append({"path": str(p), "reason": "not_ncm", "detail": "仅处理 .ncm 文件（歌词请与它放在同一目录）"})
        elif is_dir:
            before = len(found)
            errors: list[str] = []

            def _onerror(err: OSError) -> None:
                errors.append(f"{getattr(err, 'filename', '')}: {err.strerror or err}")

            if recursive:
                walker = os.walk(p, onerror=_onerror)
                try:
                    for root, dirs, files in walker:
                        dirs.sort(key=str.casefold)
                        for fn in sorted(files, key=str.casefold):
                            if fn.casefold().endswith(".ncm"):
                                ap = os.path.abspath(os.path.join(root, fn))
                                key = os.path.normcase(ap)
                                if key not in seen:
                                    seen.add(key)
                                    found.append(ap)
                        if cancel_event is not None and cancel_event.is_set():
                            raise CancelledTask()
                except OSError as exc:
                    errors.append(clean_message(exc))
            else:
                try:
                    for child in sorted(p.iterdir(), key=lambda x: x.name.casefold()):
                        if child.is_file() and child.suffix.casefold() == ".ncm":
                            ap = os.path.abspath(str(child))
                            key = os.path.normcase(ap)
                            if key not in seen:
                                seen.add(key)
                                found.append(ap)
                except OSError as exc:
                    errors.append(clean_message(exc))
            if errors:
                ignored.append({"path": str(p), "reason": "partial_walk_error", "detail": "; ".join(errors)[:500]})
            if len(found) == before and not errors:
                ignored.append({"path": str(p), "reason": "no_ncm_found", "detail": "文件夹内未找到 .ncm 文件"})
        else:
            ignored.append({"path": str(p), "reason": "missing", "detail": "路径不存在或不可访问"})
    found.sort(key=str.casefold)
    return Discovery(found, ignored)


def _sanitize_component(name: str | None, fallback: str, max_len: int = 72) -> str:
    raw = name if isinstance(name, str) else ""
    out: list[str] = []
    for ch in raw:
        o = ord(ch)
        if o < 32 or o == 127 or ch in '<>:"/\\|?*':
            out.append("_")
        else:
            out.append(ch)
    s = " ".join("".join(out).split()).strip(" .")
    if not s:
        s = fallback
    if len(s) > max_len:
        s = s[:max_len].rstrip(" .")
    if not s:
        s = fallback
    stem = s.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        s = "_" + s
    return s


def _public_mapping(info: dict[str, Any] | None, *, drop: tuple[str, ...] = ("bytes", "data", "final_bytes")) -> dict[str, Any] | None:
    if info is None:
        return None
    return {k: v for k, v in info.items() if k not in drop}


def _redacted(text: str, settings: Settings) -> str:
    try:
        return redact(text, settings.cookie)
    except Exception:
        return text[:500]


def _event_fields(stage_key: str, status: str, progress: float | None, detail: str, mode: str = "determinate") -> dict[str, Any]:
    return {
        "stage_key": stage_key,
        "stage": STAGE_LABEL.get(stage_key, stage_key),
        "stage_status": status,
        "progress": None if progress is None else max(0.0, min(1.0, float(progress))),
        "progress_mode": mode,
        "detail": detail,
    }


def _result_skeleton(item_id: str, source: Path) -> dict[str, Any]:
    return {
        "id": item_id,
        "source_path": str(source),
        "source_file_name": source.name,
        "status": "running",
        "reason": None,
        "message": "",
        "started_at": now_iso(),
        "finished_at": None,
        "duration_s": None,
        "delivered": None,
        "audio": {},
        "metadata": {},
        "cover": {"status": "not_processed", "attempts": []},
        "lyrics": {"state": "not_processed", "source": "none", "attempts": []},
        "output": {"audio_path": None, "sidecar_paths": {}, "backup_paths": {}, "published": False},
        "source_preserved": None,
        "source_removed": None,
        "source_removed_paths": [],
        "warnings": [],
        "error": None,
        "environment": {"app_version": __version__, "pipeline": "ncm-studio-mvp"},
    }


def _sidecar_plan(
    audio_path: Path,
    *,
    resolution: LyricResolution | None,
    embed_lyric: bool,
    cover_original: dict[str, Any] | None = None,
    cover_final: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return only cleaned lyric sidecars; raw originals are never written."""
    stem = audio_path.stem
    folder = audio_path.parent
    out: list[dict[str, Any]] = []

    def add(role: str, path: Path, data: bytes | None, text: str | None = None) -> None:
        if data is None and text is not None:
            data = text.encode("utf-8")
        if not data:
            return
        out.append({"role": role, "path": path, "data": data, "sha256": sha256_bytes(data), "size": len(data), "kind": "sidecar"})

    if resolution is not None and resolution.cleaned and resolution.cleaned.cleaned_text:
        add("lyrics_main", folder / f"{stem}.lrc", None, resolution.cleaned.cleaned_text)
    if resolution is not None and resolution.translation and resolution.translation.cleaned_text:
        add("lyrics_translation", folder / f"{stem}.translation.lrc", None, resolution.translation.cleaned_text)
    if resolution is not None and resolution.romanization and resolution.romanization.cleaned_text:
        add("lyrics_romanization", folder / f"{stem}.romanization.lrc", None, resolution.romanization.cleaned_text)
    for spec in out:
        spec["path"] = str(spec["path"])
    return out


def _choose_collision(
    folder: Path,
    base: str,
    ext: str,
    sidecar_builder: Callable[[Path], list[dict[str, Any]]],
    policy: str,
) -> dict[str, Any]:
    """Pick the first non-conflicting stem or mark/choose a conflict action."""
    for n in range(0, 10000):
        stem = base if n == 0 else f"{base} ({n + 1})"
        audio = folder / f"{stem}.{ext}"
        sidecars = sidecar_builder(audio)
        existing = [str(audio)] if audio.exists() else []
        existing += [spec["path"] for spec in sidecars if Path(spec["path"]).exists()]
        if not existing:
            return {"stem": stem, "audio": audio, "sidecars": sidecars, "existing": [], "action": "write"}
        if policy == "skip":
            return {"stem": stem, "audio": audio, "sidecars": sidecars, "existing": existing, "action": "skip"}
        if policy == "overwrite":
            return {"stem": stem, "audio": audio, "sidecars": sidecars, "existing": existing, "action": "overwrite"}
    raise PublishError("同名冲突过多，无法生成安全的新文件名", code="TOO_MANY_CONFLICTS")


def _source_cleanup_plan(
    source: Path,
    source_sha256: str,
    *,
    lyrics_path: Path | None = None,
) -> list[dict[str, str]]:
    """Files that belong to this source and may be removed after a verified publish."""
    entries: list[dict[str, str]] = [
        {"role": "source_ncm", "path": str(source), "sha256": source_sha256},
    ]
    if lyrics_path is not None:
        # Pass the exact local lyric that was resolved and is going to be
        # replaced by its cleaned output. Re-searching here could select a
        # different file if the source folder changed while processing.
        try:
            entries.append({"role": "source_lyrics", "path": str(lyrics_path), "sha256": sha256_file(lyrics_path)})
        except OSError:
            pass
    return entries


def _cleanup_allowed_by_intent(intent: dict[str, Any], cleanup: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return source files that may be removed after verifying the publish intent.

    A source lyric is only eligible when its cleaned counterpart is part of the
    verified output.  Also, when the user explicitly chose ``overwrite`` and the
    cleaned output now occupies the original lyric's exact path, that path is a
    converted output and must never be deleted as if it were still the source.
    """
    roles = {entry.get("role") for entry in intent.get("files", [])}
    output_paths: set[str] = set()
    for output in intent.get("files", []):
        path_text = output.get("path")
        if isinstance(path_text, str) and path_text:
            output_paths.add(os.path.normcase(os.path.abspath(path_text)))

    allowed: list[dict[str, str]] = []
    for entry in cleanup:
        role = entry.get("role")
        if role == "source_lyrics":
            if "lyrics_main" not in roles:
                continue
            path_text = entry.get("path")
            if isinstance(path_text, str) and os.path.normcase(os.path.abspath(path_text)) in output_paths:
                continue
        allowed.append(entry)
    return allowed


def _remove_source_files(entries: list[dict[str, str]]) -> tuple[list[str], list[str]]:
    """Delete only unchanged, intent-recorded source files; return removed paths and problems."""
    removed: list[str] = []
    problems: list[str] = []
    for entry in entries:
        role = entry.get("role")
        path_text = entry.get("path")
        expected = entry.get("sha256")
        if role not in ("source_ncm", "source_lyrics") or not path_text or not expected:
            problems.append("源文件清理清单无效，已保留未识别的路径")
            continue
        path = Path(path_text)
        try:
            if not path.exists():
                # Already removed before a crash; the durable intent still proves completion.
                removed.append(str(path))
                continue
            if not path.is_file():
                problems.append(f"{path.name} 已不是普通文件，未删除")
                continue
            if sha256_file(path) != expected:
                problems.append(f"{path.name} 在处理期间发生变化，未删除")
                continue
            path.unlink()
            removed.append(str(path))
        except OSError as exc:
            problems.append(f"{path.name} 删除失败：{clean_message(exc)}")
    return removed, problems


def process_single(
    source: str | os.PathLike[str],
    *,
    item_id: str,
    settings: Settings,
    online: OnlineClient,
    ffmpeg: FFmpegAudio,
    work_dir: Path,
    emit: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
    before_publish: Callable[[dict[str, Any], dict[str, Any], list[dict[str, Any]]], None] | None = None,
) -> dict[str, Any]:
    """Process one NCM file. Never raises ordinary failures; returns a result."""
    source = Path(source).expanduser().resolve()
    started = time.monotonic()
    result = _result_skeleton(item_id, source)
    state = {"stage_key": "read", "last_pct": -1, "last_emit": 0.0}

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledTask()

    def emit_stage(stage_key: str, status: str, progress: float | None, detail: str = "", mode: str = "determinate") -> None:
        state["stage_key"] = stage_key
        if emit is not None:
            emit(_event_fields(stage_key, status, progress, detail, mode))

    def progress_fn(base: float, span: float, detail: str) -> Callable[[int, int], None]:
        def cb(done: int, total: int) -> None:
            p = base + span * (done / total if total else 0.0)
            pct = int(p * 100)
            now = time.monotonic()
            if pct != state["last_pct"] or now - state["last_emit"] >= 0.5 or done >= total:
                state["last_pct"] = pct
                state["last_emit"] = now
                emit_stage(state["stage_key"], "running", p, detail)

        return cb

    work_dir = Path(work_dir)
    current_stage = "read"
    publish_lock_acquired = False
    source_cleanup: list[dict[str, str]] = []
    try:
        check_cancel()
        # ------------------------------------------------------------ read
        emit_stage("read", "running", 0.02, "读取 NCM 文件头、元数据与封面区")
        source_sha_before = sha256_file(source, cancel_event=cancel_event)
        result["source_sha256_before"] = source_sha_before
        result["source_size"] = source.stat().st_size
        if settings.remove_source:
            source_cleanup = _source_cleanup_plan(source, source_sha_before)
            result["source_cleanup_plan"] = list(source_cleanup)
        header: NCMHeader = read_header(source)
        ncm_meta = parse_ncm_metadata(header.metadata)
        result["container"] = header.public_dict()
        result["metadata"]["ncm"] = ncm_meta
        emit_stage("read", "done", 0.06, "容器头解析完成")

        # --------------------------------------------------------- extract
        check_cancel()
        current_stage = "extract"
        work_dir.mkdir(parents=True, exist_ok=True)
        for old in work_dir.iterdir():
            try:
                if old.is_dir():
                    shutil.rmtree(old)
                else:
                    old.unlink()
            except OSError:
                pass
        payload = work_dir / "payload.bin"
        emit_stage("extract", "running", 0.07, "解密载荷（分块，不触碰源文件）")
        ex = extract_payload(
            source,
            payload,
            header,
            progress=progress_fn(0.07, 0.20, "解密载荷"),
            cancel_event=cancel_event,
        )
        readback_sha = sha256_file(payload, cancel_event=cancel_event)
        if readback_sha != ex["sha256"]:
            raise AudioInvariantError("解密载荷落盘后 SHA-256 不一致", code="EXTRACT_HASH_MISMATCH")
        result["audio"]["extracted"] = {"sha256": readback_sha, "size": ex["size"]}
        emit_stage("extract", "done", 0.28, f"已解密 {ex['size']} 字节并回读核对 SHA-256")

        # -------------------------------------------------------- validate
        check_cancel()
        current_stage = "validate"
        emit_stage("validate", "running", 0.29, "按真实魔数识别内部音频")
        fmt = detect_audio_format(payload)
        claim = ncm_meta.get("format_claim")
        claim_mismatch = bool(claim and claim != fmt)
        result["audio"].update({"detected_format": fmt, "format_claim": claim, "format_claim_mismatch": claim_mismatch})
        if claim_mismatch:
            result["warnings"].append(f"NCM 元数据宣称格式为 {claim!r}，真实魔数为 {fmt}；已以真实格式为准")
        result["audio"]["source_losslessness"] = fmt == "flac"
        emit_stage("validate", "running", 0.31, f"真实格式 {fmt.upper()}，严格解码并核对基线与 PCM")
        initial = validate_audio(payload, fmt, ffmpeg, cancel_event=cancel_event)
        result["audio"]["baseline_validation"] = initial
        result["audio"]["baseline_pcm_sha256"] = initial["pcm"]["pcm_s32le"]
        # Existing tags are read before any policy decision.
        source_existing = read_audio_tags(payload, fmt)
        ncm_lyrics = ncm_meta.get("lyrics_tags")
        if isinstance(ncm_lyrics, dict) and ncm_lyrics:
            # Some NCM files keep their lyric inside the encrypted metadata
            # JSON instead of inner audio tags. Reuse the trusted local source
            # without letting it override an existing embedded lyric.
            tag_map = source_existing.setdefault("lyrics_tags", {})
            for lyric_key, lyric_text in ncm_lyrics.items():
                if lyric_key not in tag_map:
                    tag_map[lyric_key] = lyric_text

        policy = settings.mp3_policy if fmt == "mp3" else "preserve"
        if fmt == "mp3" and settings.mp3_policy == "skip":
            raise _SkipItem("skipped", "mp3_policy_skip", "内部音频为 MP3，按设置跳过（未转换、未输出）", stage="validate")

        base_audio = payload
        out_fmt = fmt
        target_existing = source_existing
        merge_source = ncm_meta
        backfilled_fields: list[str] = []
        if fmt == "mp3" and settings.mp3_policy == "transcode-flac":
            check_cancel()
            emit_stage("validate", "running", 0.36, "显式有损转码 MP3→FLAC（将明确标记为非无损）")
            base_audio = work_dir / "transcoded.flac"
            ffmpeg.transcode_mp3_to_flac(payload, base_audio, cancel_event=cancel_event)
            decoded = validate_audio(base_audio, "flac", ffmpeg, cancel_event=cancel_event)
            # Compare in the MP3 decoder's native 16-bit PCM domain. Comparing
            # s32 here would compare zero-padding/sample-format conversions and
            # is not a like-for-like check of the explicit s16 FLAC output.
            pcm_src = ffmpeg.pcm_hash(payload, "pcm_s16le", cancel_event=cancel_event)["sha256"]
            pcm_dst = ffmpeg.pcm_hash(base_audio, "pcm_s16le", cancel_event=cancel_event)["sha256"]
            if pcm_src != pcm_dst:
                raise AudioInvariantError("MP3→FLAC 转码后解码 PCM 与源 MP3 不一致", code="TRANSCODE_PCM_MISMATCH")
            out_fmt = "flac"
            target_existing = read_audio_tags(base_audio, "flac")
            merge_source = dict(ncm_meta)
            for key in ("title", "artists", "album"):
                if not target_existing.get(key) and not merge_source.get(key) and source_existing.get(key):
                    merge_source[key] = source_existing[key]
                    backfilled_fields.append(key)
            result["audio"]["transcode"] = {
                "from": "mp3",
                "to": "flac",
                "lossless": False,
                "lossy_source_preserved_information": False,
                "decoded_output_validation": decoded,
                "pcm_compare_codec": "pcm_s16le",
                "pcm_src_sha256": pcm_src,
                "pcm_dst_sha256": pcm_dst,
                "pcm_equal": True,
                "note": "解码后的 PCM 完全一致；但 MP3 源本身有损，转入 FLAC 容器不会恢复被丢弃的信息。",
            }
            result["warnings"].append("有损转码：MP3→FLAC 只是无损封装解码后的 PCM，不是无损来源，也不会冒充 Hi-Res/无损音质")
        result["audio"]["delivered_format"] = out_fmt
        result["audio"]["transcoded"] = out_fmt != fmt
        # ---------------------------------------------------- metadata merge
        emit_stage("validate", "done", 0.42, f"{fmt.upper()} 严格解码通过，PCM SHA-256 已记录")
        current_stage = "enrich"
        emit_stage("enrich", "running", 0.43, "合并已有可信标签与 NCM 元数据")
        merged = merge_trusted_metadata(target_existing, merge_source)
        if backfilled_fields:
            for key in backfilled_fields:
                merged["fields"][key]["source"] = "source_inner_tag"
        result["metadata"].update(
            {
                "merged": {k: merged.get(k) for k in ("title", "artists", "album")},
                "fields": merged.get("fields", {}),
                "inner_tags": {
                    "title": source_existing.get("title"),
                    "artists": source_existing.get("artists"),
                    "album": source_existing.get("album"),
                    "picture_count": source_existing.get("picture_count"),
                    "lyrics_tag_keys": sorted((source_existing.get("lyrics_tags") or {}).keys()),
                },
            }
        )

        # Resolve the output root now; the language folder is chosen after the
        # main lyrics/tags have been inspected.
        source_root = source.parent
        if settings.output_dir:
            out_root = Path(settings.output_dir).expanduser()
            if not out_root.is_absolute():
                out_root = Path(os.path.abspath(str(out_root)))
        else:
            out_root = source_root / "NCM整理输出" if settings.output_mode == "organize" else source_root
        ext = "flac" if out_fmt == "flac" else "mp3"

        # ------------------------------------------------------------ cover
        check_cancel()
        cover_attempts: list[dict[str, Any]] = []
        chosen_info: dict[str, Any] | None = None
        chosen_source: str | None = None
        chosen_origin: dict[str, Any] = {}

        def consider(data: bytes | None, source_name: str, origin: dict[str, Any], hint: str | None = None) -> bool:
            nonlocal chosen_info, chosen_source, chosen_origin
            if not data:
                return False
            info = inspect_cover(data, hint)
            attempt = {"source": source_name, **origin, "ok": info is not None}
            if info is None:
                attempt["reason"] = "封面候选为空、过大、格式不支持或像素解码失败"
                cover_attempts.append(attempt)
                return False
            attempt.update({"format": info["format"], "mime": info["mime"], "width": info["width"], "height": info["height"], "size": info["size"], "sha256": info["sha256"]})
            cover_attempts.append(attempt)
            chosen_info, chosen_source, chosen_origin = info, source_name, origin
            return True

        # 1) NCM header original bytes (or existing inner cover as fallback)
        consider(header.cover_bytes, "ncm_original", {"priority": 1, "embedded_in_ncm": True})
        if chosen_info is None and source_existing.get("cover_bytes"):
            consider(source_existing["cover_bytes"], "inner_tag", {"priority": 2, "inner_media_type": source_existing.get("cover_mime")}, source_existing.get("cover_mime"))
        if chosen_info is None and settings.fetch_cover_online:
            check_cancel()
            pic_url = ncm_meta.get("album_pic")
            if pic_url:
                try:
                    got = online.download_cover(pic_url, cancel_event=cancel_event)
                    consider(got.get("data"), "netease_album_pic", {"url": got.get("url"), "from_cache": bool(got.get("from_cache")), "origin": "ncm_metadata.albumPic"}, got.get("content_type"))
                except CancelledTask:
                    raise
                except Exception as exc:
                    cover_attempts.append({"source": "netease_album_pic", "url": pic_url, "ok": False, "error": _redacted(clean_message(exc), settings)})
            if chosen_info is None and ncm_meta.get("song_id"):
                try:
                    detail = online.fetch_netease_song_detail(ncm_meta["song_id"], cancel_event=cancel_event)
                    detail_url = detail.get("pic_url")
                    if detail_url:
                        got = online.download_cover(detail_url, cancel_event=cancel_event)
                        consider(got.get("data"), "netease_song_detail", {"url": got.get("url"), "from_cache": bool(got.get("from_cache")), "origin": "official_song_detail", "song_id": ncm_meta["song_id"], "detail_from_cache": detail.get("from_cache")}, got.get("content_type"))
                    else:
                        cover_attempts.append({"source": "netease_song_detail", "ok": False, "reason": "官方详情未返回封面地址"})
                except CancelledTask:
                    raise
                except Exception as exc:
                    cover_attempts.append({"source": "netease_song_detail", "ok": False, "error": _redacted(clean_message(exc), settings)})
            if chosen_info is None and not ncm_meta.get("album_pic") and not ncm_meta.get("song_id"):
                cover_attempts.append({"source": "online", "ok": False, "reason": "NCM 无 albumPic 且无 songId，无法在线补抓"})
        cover_public: dict[str, Any] = {
            "status": "missing",
            "source": chosen_source,
            "attempts": cover_attempts,
            "original": _public_mapping(chosen_info),
            "device_compat_requested": bool(settings.device_compat_cover),
        }
        normalized: dict[str, Any] | None = None
        if chosen_info is not None:
            try:
                normalized = normalize_for_device(chosen_info, settings.device_compat_cover)
            except ValueError as exc:
                if chosen_source in ("ncm_original", "inner_tag"):
                    # A fully decoded candidate should not fail normalization, but
                    # keep the failure visible if Pillow cannot encode it.
                    result["warnings"].append(str(exc))
                    normalized = None
                else:
                    result["warnings"].append(str(exc))
                    normalized = None
            if normalized is not None:
                cover_public.update(
                    {
                        "status": "embedded" if chosen_source in ("ncm_original", "inner_tag") else "downloaded",
                        "selected": _public_mapping(normalized),
                        "origin": chosen_origin,
                        "embedded_in_output": True,
                        "normalized": bool(normalized.get("normalized")),
                    }
                )
        result["cover"] = cover_public

        # ----------------------------------------------------------- lyrics
        check_cancel()
        emit_stage("enrich", "running", 0.50, "歌词：内嵌/同名 LRC → songId 官方 → 高置信搜索")
        meta_for_lyrics = {
            "title": merged.get("title"),
            "artists": list(merged.get("artists") or []),
            "album": merged.get("album"),
            "song_id": ncm_meta.get("song_id"),
            "duration_ms": ncm_meta.get("duration_ms"),
        }
        resolution: LyricResolution = resolve_lyrics(
            meta=meta_for_lyrics,
            existing_tags=source_existing,
            source_path=source,
            settings=settings,
            online=online,
            cancel_event=cancel_event,
        )
        local_sidecar = find_sidecar(source, meta_for_lyrics)
        lyr_public = resolution.public_dict()
        lyr_public["sidecar_path"] = None
        lyr_public["translation_paths"] = {}
        lyr_public["backup_paths"] = {}
        lyr_public["embedded_in_flac"] = False
        lyr_public["local_sidecar_found"] = str(local_sidecar) if local_sidecar else None
        result["lyrics"] = lyr_public
        emit_stage("enrich", "done", 0.60, "元数据、封面与歌词整理完成")

        # Organize library layout: language / artist / "title.ext".
        # Album never participates in the target path and the artist is not
        # repeated in the filename.
        main_lyrics = resolution.cleaned.cleaned_text if resolution.cleaned is not None else ""
        cleanup_local_lyrics = (
            local_sidecar is not None
            and bool(main_lyrics)
            and resolution.state in ("local", "instrumental")
            and resolution.source == "sidecar_lrc"
        )
        if settings.remove_source:
            # A local LRC is only a cleanup target when it was actually read as
            # the selected lyric source AND its cleaned main lyric will be
            # published and verified with the audio.
            source_cleanup = _source_cleanup_plan(
                source,
                source_sha_before,
                lyrics_path=local_sidecar if cleanup_local_lyrics else None,
            )
            result["source_cleanup_plan"] = list(source_cleanup)
            if local_sidecar is not None and not cleanup_local_lyrics:
                result["warnings"].append(f"未采用本地歌词生成清洗结果，已保留原歌词文件：{local_sidecar.name}")
        fallback_tags = " ".join(
            part
            for part in (
                str(merged.get("title") or source.stem),
                " ".join(merged.get("artists") or []),
            )
            if part
        )
        # An explicit instrumental notice has no sung language; do not mistake
        # the notice text (often Chinese) for the track's vocal language.
        if resolution.cleaned is not None and resolution.cleaned.is_instrumental:
            language_label = "其他"
        else:
            language_label = detect_language(main_lyrics, fallback_text=fallback_tags)
        result["output"]["language"] = language_label
        if settings.output_mode == "organize":
            artists_label = "、".join(merged.get("artists") or []) or "未知艺人"
            artist_dir = _sanitize_component(artists_label, "未知艺人", max_len=56)
            title_label = merged.get("title") or source.stem or "track"
            folder = out_root / language_label / artist_dir
            base_stem = _sanitize_component(
                title_label,
                source.stem or "track",
                max_len=128,
            )
        else:
            folder = out_root
            base_stem = _sanitize_component(source.stem, "track", max_len=80)
        if settings.conflict_policy == "skip":
            early_audio = folder / f"{base_stem}.{ext}"
            if early_audio.exists():
                result["output"]["audio_path"] = str(early_audio)
                result["output"]["target_existing"] = True
                result["delivered"] = {
                    "path": str(early_audio),
                    "existed_before": True,
                    "format": out_fmt,
                    "published": False,
                }
                raise _SkipItem("skipped", "target_exists", "目标文件已存在；按“跳过”策略未改动任何输出", stage="enrich")

        # ------------------------------------------------- stage + verify
        check_cancel()
        current_stage = "stage"
        emit_stage("stage", "running", 0.62, "在暂存副本上写入标签/封面/可选歌词")
        stage_suffix = "flac" if out_fmt == "flac" else "mp3"
        staged = work_dir / f"staged.{stage_suffix}"
        shutil.copyfile(base_audio, staged)
        embed_request = None
        if out_fmt == "flac" and settings.embed_lyrics_in_flac and resolution.usable and resolution.cleaned and resolution.cleaned.cleaned_text:
            embed_request = {"key": "LYRICS", "text": resolution.cleaned.cleaned_text}
        plan = plan_mutations(target_existing, merged, cover=normalized, embed_lyric=embed_request)
        applied = apply_mutations(staged, out_fmt, plan)

        baseline_for_edit = initial if base_audio == payload else decoded
        changed_any = bool(applied.get("changed"))
        if changed_any:
            emit_stage("stage", "running", 0.70, "严格复核：音频数据区/STREAMINFO/PCM 必须与基线一致")
            check_cancel()
            payload_sha_expected = sha256_file(base_audio, cancel_event=cancel_event)
            edit_verification = verify_metadata_edit(
                baseline_for_edit,
                staged,
                ffmpeg=ffmpeg,
                payload_sha256=None if out_fmt != fmt else payload_sha_expected,
                cancel_event=cancel_event,
            )
            if out_fmt == "flac":
                if not edit_verification.get("audio_region_equal") or not edit_verification.get("streaminfo_equal") or not edit_verification.get("pcm_equal"):
                    raise AudioInvariantError("写标签/封面后 FLAC 音频帧、STREAMINFO 或 PCM 不再一致", code="FLAC_METADATA_INVARIANT")
            else:
                if not edit_verification.get("audio_region_equal") or not edit_verification.get("pcm_equal"):
                    raise AudioInvariantError("写标签/封面后 MP3 音频区或 PCM 不再一致", code="MP3_METADATA_INVARIANT")
        else:
            staged_sha_now = sha256_file(staged, cancel_event=cancel_event)
            base_sha_now = sha256_file(base_audio, cancel_event=cancel_event)
            if staged_sha_now != base_sha_now:
                raise AudioInvariantError("无需写标签但暂存副本与原载荷字节不一致", code="STAGED_COPY_MISMATCH")
            edit_verification = {
                "changed": False,
                "verified": True,
                "reason": "无需写标签/封面/嵌入歌词；暂存副本与已校验基线逐字节相同",
                "exact_copy": True,
            }
        staged_sha = sha256_file(staged, cancel_event=cancel_event)
        staged_size = staged.stat().st_size
        result["metadata"]["applied"] = applied
        result["audio"]["metadata_edit_verification"] = edit_verification
        result["audio"]["staged_sha256"] = staged_sha
        result["audio"]["staged_size"] = staged_size
        result["audio"]["exact_payload_copy"] = bool(base_audio == payload and staged_sha == ex["sha256"])
        if out_fmt == "flac" and fmt == "flac":
            result["audio"]["strict_verified"] = True
            result["audio"]["delivered_lossless"] = True
            result["audio"]["label"] = "无损 · 原生 FLAC 直出（仅元数据整理）"
            result["audio"]["losslessness_note"] = "解密提取的 FLAC 载荷逐字节回读核对；如写标签/封面，仅修改元数据并验证音频区、STREAMINFO 与 PCM 不变。未解码重编码。"
        elif out_fmt == "flac" and fmt == "mp3":
            result["audio"]["strict_verified"] = True
            result["audio"]["delivered_lossless"] = False
            result["audio"]["label"] = "有损转码 · MP3→FLAC（FLAC 容器，非无损来源）"
            result["audio"]["losslessness_note"] = result["audio"]["transcode"]["note"]
        else:
            result["audio"]["strict_verified"] = True
            result["audio"]["delivered_lossless"] = False
            result["audio"]["label"] = "有损源 · 内部 MP3 原样保留（非无损）"
            result["audio"]["losslessness_note"] = "内部载荷真实魔数为 MP3；按设置保留 MP3 而不伪装成 FLAC，音频区与 PCM 在写标签后保持不变。"
        emit_stage("stage", "done", 0.82, "暂存文件已写入并通过音频不变性复核")

        # ----------------------------------------------------------- publish
        check_cancel()
        current_stage = "publish"

        def build_sidecars(audio_path: Path) -> list[dict[str, Any]]:
            return _sidecar_plan(
                audio_path,
                resolution=resolution,
                embed_lyric=bool(embed_request),
                cover_original=chosen_info,
                cover_final=normalized,
            )

        _PUBLISH_SERIAL_LOCK.acquire()
        publish_lock_acquired = True
        choice = _choose_collision(folder, base_stem, "flac" if out_fmt == "flac" else "mp3", build_sidecars, settings.conflict_policy)
        audio_target = choice["audio"]
        sidecar_specs = choice["sidecars"]
        if choice["action"] == "skip":
            result["output"]["audio_path"] = str(audio_target)
            result["output"]["conflict_paths"] = choice["existing"]
            result["output"]["target_existing"] = True
            result["delivered"] = {"path": str(audio_target), "existed_before": True, "format": out_fmt, "published": False}
            raise _SkipItem("skipped", "target_exists", "目标音频或同名歌词侧车已存在；按跳过策略未改动输出", stage="publish")

        # Final source-preservation check before touching any final directory.
        source_sha_after = sha256_file(source, cancel_event=cancel_event)
        if source_sha_after != source_sha_before:
            raise PublishError("源 NCM 在校验期间发生变化，已中止发布", code="SOURCE_CHANGED")
        result["source_preserved"] = None if settings.remove_source else True
        result["source_removed"] = False if settings.remove_source else None
        result["source_sha256_after"] = source_sha_after

        # Public result fields for this target.
        result["output"].update(
            {
                "audio_path": str(audio_target),
                "sidecar_paths": {s["role"]: s["path"] for s in sidecar_specs if s["role"].startswith("lyrics_")},
                "backup_paths": {},
                "cover_backup_paths": {},
                "conflict_action": choice["action"],
                "replaced_existing": choice["existing"] if choice["action"] == "overwrite" else [],
                "published": True,
                "public_order": "cleaned lyrics first; audio last as commit marker",
            }
        )
        result["delivered"] = {
            "path": str(audio_target),
            "format": out_fmt,
            "ext": "flac" if out_fmt == "flac" else "mp3",
            "lossless_source": bool(fmt == "flac"),
            "delivered_lossless": bool(out_fmt == "flac" and fmt == "flac"),
            "transcoded": out_fmt != fmt,
            "losslessness_label": result["audio"]["label"],
            "sha256": staged_sha,
            "size": staged_size,
            "published": True,
        }
        for role in ("lyrics_main", "lyrics_translation", "lyrics_romanization"):
            if role == "lyrics_main" and result["output"]["sidecar_paths"].get(role):
                result["lyrics"]["sidecar_path"] = result["output"]["sidecar_paths"][role]
            elif role == "lyrics_translation" and result["output"]["sidecar_paths"].get(role):
                result["lyrics"]["translation_paths"]["main"] = result["output"]["sidecar_paths"][role]
            elif role == "lyrics_romanization" and result["output"]["sidecar_paths"].get(role):
                result["lyrics"]["translation_paths"]["romanization"] = result["output"]["sidecar_paths"][role]
        result["lyrics"]["backup_paths"] = dict(result["output"]["backup_paths"])
        result["lyrics"]["embedded_in_flac"] = bool(applied.get("lyric_embedded"))
        result["cover"]["backup_paths"] = dict(result["output"]["cover_backup_paths"])
        result["duration_s"] = round(time.monotonic() - started, 3)
        planned_status = "needs_attention" if resolution.needs_attention else "completed"
        result["status"] = planned_status
        result["reason"] = f"lyrics_{resolution.state}" if resolution.needs_attention else None
        result["message"] = (
            "音频与标签已完成并通过校验；歌词需要人工确认或接口失败，未自动采用低置信结果"
            if resolution.needs_attention
            else ("转换、整理与严格校验完成，源文件已清理" if settings.remove_source else "转换、整理与严格校验完成（按设置保留源文件）")
        )

        # Persist intent before the first final-directory write.  Sidecars and
        # backups go first; audio is last and serves as the commit marker.
        publish_plan: list[dict[str, Any]] = []
        for spec in sidecar_specs:
            publish_plan.append({"role": spec["role"], "path": spec["path"], "sha256": spec["sha256"], "size": spec["size"], "data": spec["data"], "kind": spec["kind"]})
        publish_plan.append({"role": "audio", "path": str(audio_target), "sha256": staged_sha, "size": staged_size, "src": str(staged), "kind": "audio"})
        intent = {
            "files": [{k: v for k, v in s.items() if k in ("role", "path", "sha256", "size", "kind")} for s in publish_plan],
            "source": str(source),
            "source_cleanup": list(source_cleanup),
        }
        if before_publish is not None:
            draft = _copy_result(result)
            draft["finished_at"] = now_iso()
            before_publish(draft, intent, publish_plan)
        emit_stage("publish", "running", 0.90, f"原子写入 {audio_target.name} 及 {len(sidecar_specs)} 个歌词文件")
        _publish_plan(publish_plan, cancel_event=None)
        # Verify final bytes and source preservation after publication.
        final_sha = sha256_file(audio_target)
        if final_sha != staged_sha:
            raise PublishError("发布后的音频 SHA-256 与暂存文件不一致", code="PUBLISH_HASH_MISMATCH")
        source_sha_final = sha256_file(source)
        if source_sha_final != source_sha_before:
            raise PublishError("发布后发现源 NCM 变化", code="SOURCE_CHANGED")
        cleanup_problems: list[str] = []
        if settings.remove_source:
            cleanup_entries = _cleanup_allowed_by_intent(intent, source_cleanup)
            removed_paths, cleanup_problems = _remove_source_files(cleanup_entries)
            result["source_removed_paths"] = removed_paths
            result["source_removed"] = bool(cleanup_entries) and not cleanup_problems
            result["source_preserved"] = bool(cleanup_problems)
            result["output"]["source_removed"] = result["source_removed"]
            if cleanup_problems:
                result["source_cleanup_error"] = "；".join(cleanup_problems)
                result["warnings"].extend(cleanup_problems)
                planned_status = "needs_attention"
                result["reason"] = "source_cleanup_failed"
                result["message"] = "转换文件已校验，但源文件未能完全清理：" + "；".join(cleanup_problems)
            elif removed_paths:
                result["message"] = "转换、整理与严格校验完成，源文件已清理" if not resolution.needs_attention else "音频已交付并校验；歌词需要确认；源文件已清理"
        result["output"]["final_audio_sha256"] = final_sha
        result["output"]["intent_files"] = [{k: s[k] for k in ("role", "path", "sha256", "size")} for s in publish_plan]
        result["finished_at"] = now_iso()
        result["status"] = planned_status
        if result.get("reason") is None:
            result["reason"] = f"lyrics_{resolution.state}" if resolution.needs_attention else None
        result["duration_s"] = round(time.monotonic() - started, 3)
        emit_stage("publish", "done", 1.0, "发布完成，最终文件哈希已复核；源文件已清理" if settings.remove_source and result["source_removed"] else "发布完成，最终文件哈希已复核")
        return result
    except CancelledTask:
        raise
    except _SkipItem as skip:
        result["status"] = skip.status
        result["reason"] = skip.reason
        result["message"] = skip.message
        result["finished_at"] = now_iso()
        result["duration_s"] = round(time.monotonic() - started, 3)
        # A skipped song has no delivered audio from this run.
        if result.get("delivered") and not result["delivered"].get("existed_before"):
            result["delivered"]["published"] = False
        if result.get("delivered") and result["delivered"].get("existed_before"):
            result["delivered"]["published"] = False
        emit_stage(skip.stage, "skipped", 1.0, skip.message)
        return result
    except Exception as exc:  # noqa: BLE001 - every item gets a structured failure record
        if isinstance(exc, NCMStudioError):
            code, retryable = exc.code, bool(getattr(exc, "retryable", False))
        elif isinstance(exc, OSError):
            code, retryable = "FILE_IO_ERROR", True
        else:
            code, retryable = "UNEXPECTED_ERROR", False
        msg = _redacted(clean_message(exc), settings)
        result["status"] = "failed"
        result["reason"] = "error"
        result["message"] = msg
        cur = state.get("stage_key") or current_stage
        result["error"] = {"code": code, "message": msg, "stage_key": cur, "stage": STAGE_LABEL.get(cur, cur), "retryable": retryable}
        if isinstance(result.get("delivered"), dict):
            result["delivered"]["published"] = False
        result["output"]["published"] = False
        result["finished_at"] = now_iso()
        result["duration_s"] = round(time.monotonic() - started, 3)
        if isinstance(exc, OnlineError):
            pass
        emit_stage(cur, "failed", None, msg, mode="indeterminate")
        return result
    finally:
        if publish_lock_acquired:
            _PUBLISH_SERIAL_LOCK.release()
        safe_rmtree(work_dir)


def _copy_result(result: dict[str, Any]) -> dict[str, Any]:
    import copy

    return copy.deepcopy(result)


def _publish_plan(publish_plan: list[dict[str, Any]], *, cancel_event: threading.Event | None = None) -> None:
    """Write each planned file atomically in order.  Never called with source paths."""
    for spec in publish_plan:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledTask()
        target = Path(spec["path"])
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if spec["kind"] == "audio":
                copy_file_atomic(spec["src"], target, cancel_event=None)
            else:
                data = spec.get("data")
                if data is None:
                    raise PublishError("发布计划缺少侧车字节", code="PUBLISH_PLAN_INVALID")
                atomic_write_bytes(target, data, fsync=True)
            got = sha256_file(target)
        except PublishError:
            raise
        except OSError as exc:
            raise PublishError(f"原子发布 {target.name} 失败: {exc}", code="PUBLISH_IO_ERROR", retryable=True) from exc
        if got != spec["sha256"]:
            raise PublishError(f"发布后的 {target.name} 哈希与计划不一致", code="PUBLISH_HASH_MISMATCH")


def _verify_intent_outputs(intent: dict[str, Any]) -> bool:
    files = intent.get("files") or []
    if not files or not any(f.get("role") == "audio" for f in files):
        return False
    for spec in files:
        p = Path(spec["path"])
        if not p.is_file():
            return False
        try:
            if p.stat().st_size != int(spec["size"]) or sha256_file(p) != spec["sha256"]:
                return False
        except OSError:
            return False
    return True


class Engine:
    """Thread-safe-enough orchestrator for interactive UI and CLI tests.

    Create one Engine per running job.  ``run_job`` executes in the calling
    thread; the PySide6 UI invokes it from a QThread worker.
    """

    def __init__(self, settings: Settings, *, store: JobStore | None = None, online: OnlineClient | None = None, ffmpeg: FFmpegAudio | None = None) -> None:
        self.settings = settings.copy(cookie=settings.cookie)
        self.settings.validate()
        self.store = store or JobStore(self.settings)
        self.online = online or OnlineClient(self.settings, cache_dir=self.store.root / "_cache")
        ff = ffmpeg or FFmpegAudio(find_ffmpeg(self.settings.ffmpeg_path))
        self.ffmpeg = ff
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._save_interval = 0.05
        self._last_counts: dict[str, int] = {}

    # ---- job lifecycle -------------------------------------------------
    def new_job(self, input_paths: list[str], *, recursive: bool = True) -> tuple[dict[str, Any], Discovery]:
        disc = discover_inputs(input_paths, recursive=recursive)
        job = self.store.create_job(disc.inputs, self.settings)
        job["ignored_inputs"] = disc.ignored
        job["requested_inputs"] = list(input_paths)
        job["environment"] = {"app_version": __version__, "ffmpeg": self.ffmpeg.version()}
        job["report_path"] = str(self.store.report_file(job["job_id"]))
        self.store.save(job)
        return job, disc

    def remove_job_work(self, job_id: str) -> None:
        safe_rmtree(self.store.job_dir(job_id) / "work")

    def run_job(
        self,
        job: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        retry_failed: bool = False,
        listener: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Run or resume a job to a terminal state (completed/cancelled)."""
        cancel = cancel_event or threading.Event()
        job_id = job["job_id"]

        def notify(event: str, payload: dict[str, Any]) -> None:
            if listener is not None:
                try:
                    listener(event, payload)
                except Exception:
                    pass

        # Normalize stale states from an earlier crash and recover committed publishes.
        for item in job["items"]:
            if item.get("status") == "running" and item.get("_publish_intent"):
                recovered = self._recover_item(job, item)
                if recovered:
                    continue
            if item.get("status") in ("completed", "needs_attention", "skipped"):
                continue
            if item.get("status") == "failed" and not retry_failed:
                continue
            if item.get("status") in ("running", "cancelled", "publishing") or item.get("_publish_intent"):
                # Partial outputs from an unrecovered publish are removed only
                # if they match our own intent hashes; never delete foreign files.
                intent = item.pop("_publish_intent", None)
                if intent:
                    audio_left = next((Path(s.get("path", "")) for s in intent.get("files", []) if s.get("role") == "audio" and Path(s.get("path", "")).exists()), None)
                    if audio_left is not None:
                        item["status"] = "failed"
                        item["error"] = {"code": "PUBLISH_RECOVERY_CONFLICT", "message": f"恢复时发现发布结果与清单不一致，请人工检查: {audio_left}", "stage": STAGE_LABEL["publish"], "stage_key": "publish", "retryable": False}
                        self.store.save(job)
                        continue
                    self._cleanup_partial(intent)
                item["_publish_intent"] = None
                item["status"] = "pending"
                item["result"] = None
                item["error"] = None
            if retry_failed and item.get("status") == "failed":
                item["status"] = "pending"
                item["result"] = None
                item["error"] = None
        if not job.get("started_at"):
            job["started_at"] = now_iso()
        job["finished_at"] = None
        job["status"] = "running"
        job["settings"] = self.settings.public_dict()
        self.store.save(job)
        notify("job_started", {"job_id": job_id, "job": job})
        self._last_counts = {}

        todo = [it for it in job["items"] if it.get("status") == "pending"]
        workers = max(1, min(int(self.settings.max_workers), 8))
        was_cancelled = False
        if todo:
            with ThreadPoolExecutor(max_workers=min(workers, len(todo)), thread_name_prefix=f"ncm-{job_id}") as pool:
                futures = {pool.submit(self._run_item, job, it, cancel, listener): it for it in todo}
                for fut in as_completed(futures):
                    it = futures[fut]
                    try:
                        fut.result()
                    except CancelledTask:
                        was_cancelled = True
                    except Exception as exc:  # defensive: _run_item should never leak
                        it["status"] = "failed"
                        it["stage_status"] = "failed"
                        it["error"] = {"code": "ORCHESTRATOR_ERROR", "message": _redacted(clean_message(exc), self.settings), "retryable": False}
                        it["result"] = {"id": it["id"], "source_path": it["source_path"], "status": "failed", "error": it["error"]}
                        with self._lock:
                            self.store.save(job)
                        notify("item_finished", {"job_id": job_id, "item": self._public_item(it)})
            # If cancellation happened, unstarted tasks are cancelled before
            # they begin; return them to pending for a later resume.
            for it in todo:
                if it.get("status") in ("pending", "running"):
                    it["status"] = "pending"
                    it["stage"] = "已取消，等待恢复"
                    it["stage_key"] = "queued"
                    it["stage_status"] = "pending"
                    it["progress"] = 0.0

        if cancel.is_set():
            was_cancelled = True
        job["finished_at"] = now_iso()
        if was_cancelled:
            job["status"] = "cancelled"
        else:
            summary = summarize_job(job)
            if summary["failed"] == 0 and summary["cancelled"] == 0 and summary["pending"] == 0 and summary["running"] == 0:
                job["status"] = "completed_with_issues" if summary["needs_attention"] else "completed"
            else:
                job["status"] = "interrupted" if summary["pending"] or summary["running"] else "completed_with_issues"
        job["report_path"] = str(self.store.report_file(job_id))
        self.store.save(job)
        self.store.write_report(job)
        notify("job_finished", {"job_id": job_id, "job": job, "report_path": str(self.store.report_file(job_id))})
        self.remove_job_work(job_id)
        return job

    def _recover_item(self, job: dict[str, Any], item: dict[str, Any]) -> bool:
        intent = item.get("_publish_intent") or {}
        draft = item.get("result")
        if not isinstance(draft, dict):
            return False
        if _verify_intent_outputs(intent):
            cleanup = intent.get("source_cleanup")
            if isinstance(cleanup, list) and cleanup:
                cleanup = _cleanup_allowed_by_intent(intent, cleanup)
                removed_paths, cleanup_problems = _remove_source_files(cleanup)
                draft["source_removed_paths"] = removed_paths
                draft["source_removed"] = bool(cleanup) and not cleanup_problems
                draft["source_preserved"] = bool(cleanup_problems)
                draft.setdefault("output", {})["source_removed"] = draft["source_removed"]
                if cleanup_problems:
                    draft["source_cleanup_error"] = "；".join(cleanup_problems)
                    draft.setdefault("warnings", []).extend(cleanup_problems)
                    draft["status"] = "needs_attention"
                    draft["reason"] = "source_cleanup_failed"
                    draft["message"] = "转换文件已校验，但源文件未能完全清理：" + "；".join(cleanup_problems)
                elif removed_paths:
                    draft["output"]["source_removed"] = True
                    draft["message"] = "崩溃恢复完成：已采用校验通过的输出，并清理源文件"
            child = "needs_attention" if draft.get("status") == "needs_attention" else "completed"
            item["status"] = child
            item["stage_key"] = "publish"
            item["stage"] = STAGE_LABEL["publish"]
            item["stage_status"] = "done"
            item["progress"] = 1.0
            draft["status"] = child
            draft["finished_at"] = draft.get("finished_at") or now_iso()
            item["result"] = draft
            item["error"] = None
            item.pop("_publish_intent", None)
            item["stage_history"].append({"stage_key": "publish", "stage": STAGE_LABEL["publish"], "status": "done", "ts": now_iso(), "detail": "崩溃恢复：发布清单内的全部文件已存在且哈希吻合"})
            return True
        return False

    def _cleanup_partial(self, intent: dict[str, Any]) -> None:
        for spec in reversed(intent.get("files") or []):
            if spec.get("role") == "audio":
                continue
            p = Path(spec.get("path", ""))
            try:
                if p.is_file() and p.stat().st_size == int(spec.get("size", -1)) and sha256_file(p) == spec.get("sha256"):
                    p.unlink()
            except OSError:
                pass

    def _public_item(self, item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if not k.startswith("_")}

    def _run_item(self, job: dict[str, Any], item: dict[str, Any], cancel: threading.Event, listener: Callable[[str, dict[str, Any]], None] | None) -> None:
        def notify(event: str, payload: dict[str, Any]) -> None:
            if listener is not None:
                try:
                    listener(event, payload)
                except Exception:
                    pass

        if cancel.is_set():
            return
        with self._lock:
            item["attempts"] = int(item.get("attempts") or 0) + 1
            item["status"] = "running"
            item["stage_status"] = "running"
            item["stage"] = "准备处理"
            item["error"] = None
            item["stages"] = []
            item["stage_history"] = item.get("stage_history") or []
            item["_publish_intent"] = None
            self.store.save(job)
        notify("item_started", {"job_id": job["job_id"], "item": self._public_item(item)})

        last_ui = 0.0
        last_pct = -1

        def on_event(ev: dict[str, Any]) -> None:
            nonlocal last_ui, last_pct
            now = time.monotonic()
            with self._lock:
                item["stage"] = ev["stage"]
                item["stage_key"] = ev["stage_key"]
                item["stage_status"] = ev["stage_status"]
                if ev.get("progress") is not None:
                    item["progress"] = ev["progress"]
                item["progress_mode"] = ev.get("progress_mode") or "determinate"
                item["detail"] = ev.get("detail") or ""
                stages = item.setdefault("stages", [])
                for st in stages:
                    if st.get("stage_key") == ev["stage_key"]:
                        st.update(ev)
                        break
                else:
                    stages.append(dict(ev))
            changed = ev["stage_key"] != item.get("_last_stage") or ev["stage_status"] != item.get("_last_stage_status")
            pct = -1 if ev.get("progress") is None else int(ev["progress"] * 100)
            if changed:
                with self._lock:
                    item["_last_stage"] = ev["stage_key"]
                    item["_last_stage_status"] = ev["stage_status"]
                    item["stage_history"].append({"stage_key": ev["stage_key"], "stage": ev["stage"], "status": ev["stage_status"], "ts": now_iso(), "detail": ev.get("detail") or ""})
                    self.store.save(job)
                last_ui = now
                last_pct = pct
                notify("stage", {"job_id": job["job_id"], "item": self._public_item(item)})
            elif now - last_ui >= 0.10 or pct != last_pct:
                last_ui = now
                last_pct = pct
                notify("progress", {"job_id": job["job_id"], "item": self._public_item(item)})

        def before_publish(draft: dict[str, Any], intent: dict[str, Any], plan: list[dict[str, Any]]) -> None:
            with self._lock:
                item["status"] = "running"
                item["stage_key"] = "publish"
                item["stage"] = STAGE_LABEL["publish"]
                item["stage_status"] = "running"
                item["progress"] = 0.86
                item["result"] = draft
                item["_publish_intent"] = intent
                self.store.save(job)
            notify("stage", {"job_id": job["job_id"], "item": self._public_item(item)})

        work_dir = self.store.work_root(job["job_id"]) / item["id"]
        try:
            result = process_single(
                item["source_path"],
                item_id=item["id"],
                settings=self.settings,
                online=self.online,
                ffmpeg=self.ffmpeg,
                work_dir=work_dir,
                emit=on_event,
                cancel_event=cancel,
                before_publish=before_publish,
            )
            with self._lock:
                intent = item.get("_publish_intent")
                if result.get("status") == "failed" and isinstance(intent, dict):
                    audio_left = next((Path(s.get("path", "")) for s in intent.get("files", []) if s.get("role") == "audio" and Path(s.get("path", "")).exists()), None)
                    if audio_left is None:
                        self._cleanup_partial(intent)
                status = result.get("status")
                item["result"] = _copy_result(result)
                item["status"] = status if status in ("completed", "needs_attention", "skipped", "failed") else "failed"
                item["error"] = result.get("error")
                item["progress"] = 1.0 if item["status"] != "failed" else 0.0
                item["stage_status"] = "done" if item["status"] in ("completed", "needs_attention") else item["status"]
                item["stage"] = STAGE_LABEL.get(item.get("stage_key") or "publish", item.get("stage") or "")
                if item["status"] == "failed":
                    item["stage_status"] = "failed"
                item["finished_at"] = result.get("finished_at")
                item.pop("_publish_intent", None)
                item.pop("_last_stage", None)
                item.pop("_last_stage_status", None)
                self.store.save(job)
            notify("item_finished", {"job_id": job["job_id"], "item": self._public_item(item)})
        except CancelledTask:
            with self._lock:
                item["status"] = "cancelled"
                item["stage"] = "已取消"
                item["stage_key"] = "cancelled"
                item["stage_status"] = "cancelled"
                item["progress"] = 0.0
                item["result"] = None
                item["error"] = None
                item["finished_at"] = now_iso()
                item["stage_history"].append({"stage_key": "cancelled", "stage": "已取消", "status": "cancelled", "ts": now_iso(), "detail": "用户取消；未完成的暂存文件已清理"})
                self.store.save(job)
            notify("item_finished", {"job_id": job["job_id"], "item": self._public_item(item)})
            raise


# Imported at bottom to keep exception references explicit for readers.
from .errors import OnlineError  # noqa: E402
