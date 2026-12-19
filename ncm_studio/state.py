"""Durable job manifests, deterministic summaries and JSON reports.

The manifest is written atomically after every stage transition.  Credentials
are never placed in it: only ``Settings.public_dict()`` is persisted.
"""

from __future__ import annotations

import copy
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .config import Settings, data_root, default_report_dir
from .errors import NCMStudioError
from .utils import atomic_write_json, now_iso, read_json

JOB_SCHEMA = 1
ACTIVE_STATUSES = ("pending", "running")
RESUMABLE_JOB_STATUSES = ("pending", "running", "interrupted", "cancelled")


class StateError(NCMStudioError):
    code = "JOB_STATE_ERROR"


def new_job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def summarize_job(job: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for item in job.get("items", []):
        st = str(item.get("status") or "pending")
        counts[st] = counts.get(st, 0) + 1
    total = len(job.get("items", []))
    done = counts.get("completed", 0) + counts.get("needs_attention", 0)
    skipped = counts.get("skipped", 0)
    terminal = done + skipped + counts.get("failed", 0)
    summary = {
        "total": total,
        "completed": counts.get("completed", 0),
        "needs_attention": counts.get("needs_attention", 0),
        "skipped": skipped,
        "failed": counts.get("failed", 0),
        "cancelled": counts.get("cancelled", 0),
        "pending": counts.get("pending", 0),
        "running": counts.get("running", 0),
        "counts": counts,
        "terminal": terminal,
        "percent": round((100.0 * terminal / total), 1) if total else 100.0,
    }
    return summary


def public_report(job: dict[str, Any]) -> dict[str, Any]:
    """Return a report copy with internal recovery fields removed."""
    report = copy.deepcopy(job)
    report["report_generated_at"] = now_iso()
    report["summary"] = summarize_job(report)
    for item in report.get("items", []):
        for key in list(item.keys()):
            if key.startswith("_"):
                item.pop(key, None)
    return report


class JobStore:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.root = data_root(self.settings) / "jobs"
        self.reports_dir = default_report_dir(self.settings)

    def job_dir(self, job_id: str) -> Path:
        if not job_id or any(c not in "0123456789abcdef-" for c in job_id):
            raise StateError("任务编号格式非法")
        return self.root / job_id

    def job_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "job.json"

    def report_file(self, job_id: str) -> Path:
        return self.reports_dir / f"{job_id}.json"

    def work_root(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "work"

    def create_job(self, sources: list[str], settings: Settings) -> dict[str, Any]:
        settings.validate()
        job_id = new_job_id()
        stamp = now_iso()
        items: list[dict[str, Any]] = []
        for i, src in enumerate(sources):
            p = Path(src)
            items.append(
                {
                    "id": f"{i + 1:04d}",
                    "source_path": str(p.resolve()),
                    "file_name": p.name,
                    "status": "pending",
                    "stage": "等待处理",
                    "stage_key": "queued",
                    "stage_status": "pending",
                    "progress": 0.0,
                    "progress_mode": "determinate",
                    "stages": [],
                    "stage_history": [],
                    "attempts": 0,
                    "result": None,
                    "error": None,
                }
            )
        job = {
            "schema": JOB_SCHEMA,
            "app_version": __version__,
            "job_id": job_id,
            "created_at": stamp,
            "updated_at": stamp,
            "started_at": None,
            "finished_at": None,
            "status": "pending",
            "settings": settings.public_dict(),
            "items": items,
            "summary": {},
        }
        job["summary"] = summarize_job(job)
        self.save(job)
        return job

    def save(self, job: dict[str, Any]) -> None:
        job["updated_at"] = now_iso()
        job["summary"] = summarize_job(job)
        atomic_write_json(self.job_file(job["job_id"]), job)

    def load(self, job_id: str) -> dict[str, Any]:
        data = read_json(self.job_file(job_id))
        if not isinstance(data, dict) or data.get("job_id") != job_id or not isinstance(data.get("items"), list):
            raise StateError(f"找不到或无法解析任务状态: {job_id}")
        return data

    def write_report(self, job: dict[str, Any]) -> Path:
        report = public_report(job)
        path = self.report_file(job["job_id"])
        atomic_write_json(path, report)
        return path

    def list_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        jobs: list[dict[str, Any]] = []
        for entry in self.root.iterdir():
            if not entry.is_dir():
                continue
            data = read_json(entry / "job.json")
            if isinstance(data, dict) and data.get("job_id") == entry.name:
                jobs.append(data)
        jobs.sort(key=lambda j: str(j.get("created_at") or ""), reverse=True)
        return jobs[:limit]

    def latest_resumable(self) -> dict[str, Any] | None:
        for job in self.list_jobs():
            if job.get("status") in RESUMABLE_JOB_STATUSES and any(
                it.get("status") in ("pending", "running", "cancelled", "publishing") for it in job.get("items", [])
            ):
                return job
        return None
