"""
FastAPI: Excel upload, storage, and preprocessing.

Reload loop: with bare ``uvicorn --reload``, writing ``collections_run.log`` or
``outputs/*.csv`` makes the file watcher restart repeatedly (``1 change detected``).
Use ``python web_api.py`` or ``--reload-exclude`` for outputs, uploads, and logs.

Run from project root::

    python web_api.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.config
import os
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from config import GEMINI_API_KEY, GEMINI_MODEL, LOG_FILE, OUTPUT_DIR, SHEET_NAME, UPLOAD_DIR
from main import run_pipeline

logger = logging.getLogger("web_api")

_PIPELINE_LOGGERS = (
    "web_api",
    "stages",
    "stages.preprocessing",
    "stages.eligibility",
    "stages.response_handler",
    "stages.decision_engine",
    "stages.email_generator",
    "stages.retry_utils",
)


def build_logging_config() -> dict[str, Any]:
    """Logging config for uvicorn and pipeline code (console + collections_run.log)."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "pipeline": {
                "format": "%(asctime)s | %(levelname)s | %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "pipeline",
                "stream": "ext://sys.stderr",
            },
            "file": {
                "class": "logging.FileHandler",
                "formatter": "pipeline",
                "filename": LOG_FILE,
                "mode": "a",
                "encoding": "utf-8",
            },
        },
        "root": {
            "level": "INFO",
            "handlers": ["console", "file"],
        },
        "loggers": {
            "uvicorn": {
                "level": "INFO",
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "uvicorn.error": {
                "level": "INFO",
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "uvicorn.access": {
                "level": "INFO",
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "watchfiles": {"level": "WARNING", "handlers": [], "propagate": False},
            "watchfiles.main": {"level": "WARNING", "handlers": [], "propagate": False},
            **{
                name: {
                    "level": "INFO",
                    "handlers": ["console", "file"],
                    "propagate": False,
                }
                for name in _PIPELINE_LOGGERS
            },
        },
    }


def configure_logging() -> None:
    """Apply pipeline logging (safe to call again after uvicorn reconfigures)."""
    logging.config.dictConfig(build_logging_config())


configure_logging()

_ALLOWED_SUFFIXES = {".xlsx", ".xls"}
_META_NAME = "meta.json"
_PREPROCESSED_NAME = "preprocessed.parquet"

_CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if o.strip()
]


class PreprocessStats(BaseModel):
    rows_eligible: int = 0
    columns: list[str] = Field(default_factory=list)


class BucketCounts(BaseModel):
    initial: int = 0
    first: int = 0
    second: int = 0
    third: int = 0
    escalation: int = 0
    ignored: int = 0


class PipelineSummary(BaseModel):
    pipeline_run_id: str = ""
    action_counts: dict[str, int] = Field(default_factory=dict)
    total_action_rows: int = 0
    action_log_csv: str = ""


class PreprocessResponse(BaseModel):
    upload_id: str
    status: str
    message: str
    stats: PreprocessStats | None = None
    buckets: BucketCounts | None = None
    csv_files: list[str] = Field(default_factory=list)
    preview: list[dict] = Field(default_factory=list)
    pipeline: PipelineSummary | None = None
    error: str | None = None


def _upload_root() -> Path:
    root = Path(UPLOAD_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _upload_dir(upload_id: str) -> Path:
    return _upload_root() / upload_id


def _write_meta(upload_id: str, data: dict[str, Any]) -> None:
    (_upload_dir(upload_id) / _META_NAME).write_text(
        json.dumps(data, indent=2, default=str), encoding="utf-8"
    )


def _read_meta(upload_id: str) -> dict[str, Any] | None:
    path = _upload_dir(upload_id) / _META_NAME
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _df_preview(df: pd.DataFrame, *, limit: int = 10) -> list[dict[str, Any]]:
    if df.empty:
        return []
    sample = df.head(limit).copy()
    for col in ("issue_date", "due_date"):
        if col in sample.columns:
            sample[col] = pd.to_datetime(sample[col]).dt.date.astype(str)
    return sample.to_dict(orient="records")


def _save_upload(file: UploadFile) -> dict[str, Any]:
    original = (file.filename or "upload.xlsx").strip()
    suffix = Path(original).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise ValueError(f"Only Excel files are allowed ({', '.join(_ALLOWED_SUFFIXES)})")

    upload_id = str(uuid.uuid4())
    dest_dir = _upload_dir(upload_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"source{suffix}"

    with dest_path.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    now = datetime.now(timezone.utc).isoformat()
    meta = {
        "upload_id": upload_id,
        "filename": original,
        "status": "uploaded",
        "created_at": now,
        "updated_at": now,
        "source_path": str(dest_path),
        "sheet_name": SHEET_NAME,
        "preprocessed_path": None,
        "stats": None,
        "error": None,
    }
    _write_meta(upload_id, meta)
    logger.info("Saved upload %s | file=%s | path=%s", upload_id, original, dest_path)
    return meta


def _csv_output_paths() -> list[str]:
    return [
        str(Path(OUTPUT_DIR) / fname)
        for fname in (
            "initial_reminder.csv",
            "first_reminder.csv",
            "second_reminder.csv",
            "third_reminder.csv",
            "escalation.csv",
            "ignored.csv",
            "action_log.csv",
        )
    ]


def _run_full_pipeline(upload_id: str) -> dict[str, Any]:
    """Preprocess + buckets + Gemini classify + email (same as ``python main.py``)."""
    meta = _read_meta(upload_id)
    if meta is None:
        raise FileNotFoundError(f"Upload not found: {upload_id}")

    source = Path(meta["source_path"])
    if not source.is_file():
        raise FileNotFoundError(f"Source file missing for upload {upload_id}")

    meta["status"] = "processing"
    meta["updated_at"] = datetime.now(timezone.utc).isoformat()
    meta["error"] = None
    _write_meta(upload_id, meta)

    logger.info(
        "Starting full pipeline for upload %s | source=%s | GEMINI_MODEL=%s | key_set=%s",
        upload_id,
        source,
        GEMINI_MODEL,
        bool(GEMINI_API_KEY),
    )

    try:
        summary = run_pipeline(excel_path=source, setup_logging=False, log_file_mode="a")

        bucket_counts = summary.get("buckets") or {}
        stats = {
            "rows_eligible": int(summary.get("rows_preprocessed", 0)),
            "columns": [
                "customer_name",
                "customer_email",
                "document_number",
                "invoice_amount",
                "issue_date",
                "due_date",
                "aging_days",
            ],
        }

        meta["status"] = "ready"
        meta["preprocessed_path"] = str(_upload_dir(upload_id) / _PREPROCESSED_NAME)
        meta["stats"] = stats
        meta["buckets"] = bucket_counts
        meta["csv_files"] = _csv_output_paths()
        meta["preview"] = summary.get("preview") or []
        meta["pipeline"] = {
            "pipeline_run_id": summary.get("pipeline_run_id", ""),
            "action_counts": summary.get("action_counts", {}),
            "total_action_rows": summary.get("total_action_rows", 0),
            "action_log_csv": summary.get("action_log_csv", ""),
        }
        meta["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_meta(upload_id, meta)
        logger.info(
            "Pipeline OK for %s | actions=%s",
            upload_id,
            meta["pipeline"].get("action_counts"),
        )
        return meta
    except Exception as exc:
        logger.exception("Pipeline failed for upload %s", upload_id)
        meta["status"] = "failed"
        meta["error"] = str(exc)
        meta["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_meta(upload_id, meta)
        raise


def _to_response(meta: dict) -> PreprocessResponse:
    stats = PreprocessStats(**meta["stats"]) if meta.get("stats") else None
    buckets = BucketCounts(**meta["buckets"]) if meta.get("buckets") else None
    pipeline = None
    if meta.get("pipeline"):
        pipeline = PipelineSummary(**meta["pipeline"])

    if meta.get("status") == "ready":
        n = stats.rows_eligible if stats else 0
        actions = pipeline.action_counts if pipeline else {}
        msg = (
            f"Pipeline complete — {n} eligible row(s). "
            f"Outputs in {OUTPUT_DIR}/. Actions: {actions or 'none'}."
        )
    elif meta.get("status") == "failed":
        msg = "Preprocessing failed"
    else:
        msg = f"Status: {meta.get('status')}"
    return PreprocessResponse(
        upload_id=meta["upload_id"],
        status=meta["status"],
        message=msg,
        stats=stats,
        buckets=buckets,
        csv_files=meta.get("csv_files") or [],
        preview=meta.get("preview") or [],
        pipeline=pipeline,
        error=meta.get("error"),
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    logger.info("AR Collections API ready | CORS=%s | log_file=%s", _CORS_ORIGINS, LOG_FILE)
    yield


app = FastAPI(
    title="AR Collections API",
    description="Upload AR Excel and run the full collections pipeline (preprocess, Gemini, emails).",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_http_requests(request, call_next):
    """Ensure each API call is visible in the terminal (same format as pipeline logs)."""
    logger.info("HTTP %s %s", request.method, request.url.path)
    response = await call_next(request)
    logger.info("HTTP %s %s -> %s", request.method, request.url.path, response.status_code)
    return response


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/upload-and-process", response_model=PreprocessResponse)
async def upload_and_process(file: UploadFile = File(...)) -> PreprocessResponse:
    """Save Excel, then run full pipeline (preprocess → classify → email) like main.py."""
    logger.info("POST /api/upload-and-process | filename=%s", file.filename)
    meta: dict | None = None
    try:
        meta = _save_upload(file)
        meta = await asyncio.to_thread(_run_full_pipeline, meta["upload_id"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        if meta and meta.get("upload_id"):
            reread = _read_meta(meta["upload_id"])
            if reread:
                return _to_response(reread)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _to_response(meta)


# Paths that change during a run must be excluded from --reload or uvicorn reloads in a loop.
_RELOAD_EXCLUDES = [
    "outputs",
    "outputs/*",
    "uploads",
    "uploads/*",
    "*.log",
    "collections_run.log",
    "frontend",
    "frontend/*",
    ".git",
    ".git/*",
    "__pycache__",
    "__pycache__/*",
    "*.pyc",
    ".env",
]


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "web_api:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info",
        log_config=build_logging_config(),
        reload_excludes=_RELOAD_EXCLUDES,
    )
