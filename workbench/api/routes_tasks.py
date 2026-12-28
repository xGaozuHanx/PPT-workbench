"""Task queue submission, inspection, cancellation, and log history routes."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from workbench.jobs import PIPELINE_DEFAULT_PRESETS, PIPELINE_NODE_CATALOG, TASK_KINDS

from .context import WorkbenchRuntime
from .schemas import SubmitCodeRequest, SubmitTaskRequest

router = APIRouter(prefix="/api", tags=["tasks"])


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


@router.get("/task-kinds")
def get_task_kinds():
    return {
        "kinds": [{"kind": k, **v} for k, v in TASK_KINDS.items()],
    }


@router.get("/pipeline/catalog")
def get_pipeline_catalog():
    return {
        "nodes": list(PIPELINE_NODE_CATALOG),
        "default_presets": list(PIPELINE_DEFAULT_PRESETS),
    }


@router.get("/tasks")
def list_tasks(request: Request, limit: int = Query(50, ge=1, le=200)):
    rt = _rt(request)
    return {
        "items": rt.tasks.list_tasks(limit=limit),
        "active_task_ids": rt.engine.active_task_ids(),
    }


@router.get("/tasks/pending-codes")
def list_pending_codes(request: Request):
    return {"items": _rt(request).engine.list_pending_codes()}


@router.get("/tasks/{task_id}")
def get_task(request: Request, task_id: str):
    detail = _rt(request).tasks.get_task_detail(task_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return detail


@router.post("/tasks/{kind}")
def submit_task(request: Request, kind: str, body: SubmitTaskRequest):
    rt = _rt(request)
    try:
        return rt.engine.submit_task(kind, body.emails, config=body.config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/cancel")
def cancel_task(request: Request, task_id: str):
    rt = _rt(request)
    found = rt.engine.cancel_task(task_id)
    return {"ok": found, "task_id": task_id}


@router.post("/tasks/{task_id}/retry-failed")
def retry_failed_task(request: Request, task_id: str, body: dict | None = None):
    rt = _rt(request)
    overrides = body.get("config_overrides") if isinstance(body, dict) and isinstance(body.get("config_overrides"), dict) else None
    try:
        return rt.engine.retry_failed_task(task_id, config_overrides=overrides)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/submit-code")
def submit_task_code(request: Request, task_id: str, body: SubmitCodeRequest):
    rt = _rt(request)
    try:
        ok = rt.engine.submit_task_code(task_id, body.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="当前任务未在等待验证码")
    return {"ok": True, "task_id": task_id}


@router.get("/logs")
def get_logs(
    request: Request,
    email: str = Query(""),
    task_id: str = Query(""),
    level: str = Query(""),
    search: str = Query(""),
    limit: int = Query(500, ge=1, le=5000),
):
    return {
        "items": _rt(request).logs.query_logs(
            email=email,
            task_id=task_id,
            level=level,
            search=search,
            limit=limit,
        )
    }


@router.get("/logs/export")
def export_diagnostic_logs(
    request: Request,
    email: str = Query(""),
    task_id: str = Query(""),
    level: str = Query(""),
    search: str = Query(""),
    limit: int = Query(5000, ge=1, le=10000),
    download: bool = Query(True),
):
    rt = _rt(request)
    bundle = rt.logs.build_diagnostic_export(
        tasks_repo=rt.tasks,
        task_id=task_id,
        email=email,
        level=level,
        search=search,
        limit=limit,
    )
    if download:
        fname = quote(bundle["filename"])
        return Response(
            content=bundle["content"].encode("utf-8"),
            media_type=bundle["content_type"],
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )
    return bundle


@router.delete("/logs")
def clear_persisted_logs(request: Request, task_id: str = Query("")):
    deleted = _rt(request).logs.clear_logs(task_id=task_id)
    return {"deleted": deleted, "task_id": task_id}
