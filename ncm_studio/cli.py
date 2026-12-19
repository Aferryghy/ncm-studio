"""Command-line interface for NCM Studio (also used for acceptance runs)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from . import APP_NAME, __version__
from .config import ALLOWED_CONFLICTS, ALLOWED_MP3_POLICIES, Settings
from .pipeline import Engine
from .state import JOB_SCHEMA


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ncm_studio",
        description=f"{APP_NAME} · 网易云 NCM 无损提取、标签/封面整理与确定性歌词清洗（Windows 优先）",
    )
    parser.add_argument("--version", action="version", version=f"NCM Studio {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="命令")
    conv = sub.add_parser("convert", help="转换一个或多个 .ncm 文件 / 文件夹，并写出 JSON 报告")
    conv.add_argument("inputs", nargs="*", help=".ncm 文件，或包含它们的递归文件夹（--resume 时可省略）")
    conv.add_argument("-o", "--output-dir", default=None, help="输出根目录；省略时为源文件旁的 NCM整理输出（archive 模式为源目录）")
    conv.add_argument("--archive", action="store_true", help="平铺到输出根目录，不按 语种/歌手 归档")
    conv.add_argument("--conflict", choices=ALLOWED_CONFLICTS, default="skip", help="目标已存在：skip / rename / overwrite")
    conv.add_argument("--mp3-policy", choices=ALLOWED_MP3_POLICIES, default="preserve", help="内部 MP3：preserve 原样保留 / skip 跳过 / transcode-flac 显式有损转码")
    conv.add_argument("--workers", type=int, default=2, help="并行文件数（1–8）")
    conv.add_argument("--no-cover-online", action="store_true", help="不联网补抓缺失封面")
    conv.add_argument("--no-lyrics-online", action="store_true", help="完全不联网获取歌词（仅内嵌/同名 LRC）")
    conv.add_argument("--no-lrclib", action="store_true", help="不启用 LRCLIB 备用歌词源")
    conv.add_argument("--device-compat-cover", action="store_true", help="将封面规范化为兼容设备（JPEG、≤960、RGB、非渐进、无透明）")
    conv.add_argument("--embed-lyrics", action="store_true", help="额外把清洗后的主歌词嵌入 FLAC 标签（仍保留侧车 .lrc）")
    conv.add_argument("--keep-credits", action="store_true", help="保留作词/作曲/制作人员等署名行（默认移除）")
    conv.add_argument("--strip-credits", action="store_true", help=argparse.SUPPRESS)  # 兼容旧命令；现为默认行为
    conv.add_argument("--keep-source", action="store_true", help="转换成功后保留源 NCM 和已采用的原歌词（默认校验成功后删除）")
    conv.add_argument("--allow-utf-only", action="store_true", help="禁用旧 GB18030 歌词解码，仅接受严格 UTF-8/UTF-16")
    conv.add_argument("--data-dir", default=None, help="状态/报告/缓存目录；默认 %%LOCALAPPDATA%%\\NCMStudio")
    conv.add_argument("--ffmpeg", default=None, help="指定 ffmpeg 可执行文件；默认自动发现 imageio-ffmpeg / PATH")
    conv.add_argument("--cookie", action="store_true", help="从环境变量 NCM_STUDIO_COOKIE 读取网易云 Cookie（绝不写入日志/报告）")
    conv.add_argument("--dry-run", action="store_true", help="只发现输入并打印，不转换")
    conv.add_argument("--json", action="store_true", help="结束时向 stdout 输出一行机器可读摘要")
    conv.add_argument("--resume", metavar="JOB_ID", help="恢复状态目录中已有的任务；省略 inputs 时使用")
    gui = sub.add_parser("gui", help="启动 PySide6 拖拽桌面界面")
    gui.add_argument("inputs", nargs="*", help="可选：启动时预载入的文件或文件夹")
    return parser


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _make_settings(ns: argparse.Namespace) -> Settings:
    cookie = os.environ.get("NCM_STUDIO_COOKIE") if getattr(ns, "cookie", False) else None
    settings = Settings(
        output_dir=ns.output_dir,
        output_mode="archive" if ns.archive else "organize",
        conflict_policy=ns.conflict,
        mp3_policy=ns.mp3_policy,
        device_compat_cover=ns.device_compat_cover,
        fetch_cover_online=not ns.no_cover_online,
        fetch_lyrics_online=not ns.no_lyrics_online,
        use_lrclib=not ns.no_lrclib,
        strip_credits=not ns.keep_credits,
        embed_lyrics_in_flac=ns.embed_lyrics,
        allow_legacy_gb18030=not ns.allow_utf_only,
        remove_source=not ns.keep_source,
        max_workers=ns.workers,
        ffmpeg_path=ns.ffmpeg,
        data_dir=ns.data_dir,
        cookie=cookie or None,
    )
    settings.validate()
    return settings


def _print_event(state: dict[str, Any], event: str, payload: dict[str, Any]) -> None:
    if event in ("stage", "item_started", "item_finished", "progress"):
        item = payload.get("item") or {}
        ident = item.get("id", "?")
        if event == "progress":
            # Progress-only churn is noisy in a terminal; the GUI paints it.
            return
        key = (ident, item.get("stage_key"), item.get("stage_status"))
        if event == "stage" and state.get("last", {}).get(ident) == key:
            return
        state.setdefault("last", {})[ident] = key
        name = item.get("file_name") or item.get("source_path", "")
        print(f"[{ident}] {name} | {item.get('stage', '')} ({item.get('stage_status', '')}) {item.get('progress', 0) * 100:.0f}%", flush=True)
    elif event == "job_finished":
        job = payload.get("job") or {}
        summary = job.get("summary") or {}
        print(
            "任务结束: {status} | 完成 {completed} · 需关注 {needs_attention} · 跳过 {skipped} · 失败 {failed} · 取消 {cancelled} · 待处理 {pending}".format(
                status=job.get("status"), **{k: summary.get(k, 0) for k in ("completed", "needs_attention", "skipped", "failed", "cancelled", "pending")}
            ),
            flush=True,
        )
        print(f"JSON 报告: {payload.get('report_path')}", flush=True)


def run_convert(ns: argparse.Namespace) -> int:
    _configure_stdio()
    settings = _make_settings(ns)
    inputs = list(ns.inputs or [])
    if ns.resume:
        engine = Engine(settings)
        try:
            job = engine.store.load(ns.resume)
        except Exception as exc:
            print(f"无法加载任务 {ns.resume}: {exc}", file=sys.stderr)
            return 2
        engine.settings = engine.settings.copy(
            output_dir=ns.output_dir if ns.output_dir is not None else engine.settings.output_dir,
            output_mode="archive" if ns.archive else (engine.settings.output_mode if ns.output_dir is None and not ns.archive else engine.settings.output_mode),
            conflict_policy=ns.conflict if ns.conflict != "skip" else engine.settings.conflict_policy,
            max_workers=ns.workers if ns.workers != 2 else engine.settings.max_workers,
            remove_source=not ns.keep_source,
            strip_credits=not ns.keep_credits,
            cookie=settings.cookie,
        )
    else:
        if not inputs:
            print("需要至少一个 .ncm 文件或包含它们的文件夹（或使用 --resume JOB_ID）", file=sys.stderr)
            return 2
        from .pipeline import discover_inputs

        disc = discover_inputs(inputs)
        if ns.dry_run:
            print(json.dumps({"inputs": disc.inputs, "ignored": disc.ignored}, ensure_ascii=False, indent=2))
            return 0 if disc.inputs else 1
        engine = Engine(settings)
        job, disc = engine.new_job(inputs)
    state: dict[str, Any] = {}
    job = engine.run_job(job, listener=lambda e, p: _print_event(state, e, p))
    if ns.json:
        summary = {"job_id": job["job_id"], "status": job["status"], "summary": job["summary"], "report_path": job.get("report_path")}
        # Keep the human lines readable while still printing one JSON line at the end.
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    s = job["summary"]
    if job["status"] == "cancelled":
        return 130
    if s.get("failed") or s.get("pending") or s.get("running"):
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        raw = ["gui"]
    ns = parser.parse_args(raw)
    if ns.command == "gui":
        from .gui import launch_gui

        return launch_gui(list(ns.inputs or []))
    if ns.command == "convert":
        return run_convert(ns)
    parser.print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
