"""Pipeline orchestration and utility node handlers."""
from __future__ import annotations

from typing import Any

from core.task_control import TaskCancelledError, check_task_cancelled

from .common import ExecutionContext, TaskHandler, _PoolLease


def handle_set_group(ctx: ExecutionContext) -> dict[str, Any]:
    """Move an account to a target group (standalone or inside a pipeline)."""
    target_group = str(ctx.cfg.get("group") or "").strip()
    if not target_group:
        raise ValueError("自动改分组节点未填写目标分组名")
    ctx.accounts.update_account_fields(
        ctx.email,
        group=target_group,
        last_activity=f"流水线归档至分组「{target_group}」",
    )
    return {"group": target_group, "message": f"已移入分组「{target_group}」"}


def handle_pipeline(ctx: ExecutionContext) -> dict[str, Any]:
    """Execute a composed sequence of allowed task steps with per-step pool leasing."""
    allowed_steps = ctx.deps.PIPELINE_ALLOWED_STEPS
    task_kinds = ctx.deps.TASK_KINDS
    raw_steps = ctx.cfg.get("steps") or ["protocol_login", "protocol_mfa", "promo_check"]
    active_steps: list[tuple[str, dict[str, Any]]] = []
    for item in raw_steps:
        if isinstance(item, str):
            sid = item.strip()
            if sid in allowed_steps:
                active_steps.append((sid, {}))
        elif isinstance(item, dict):
            if item.get("enabled") is False:
                continue
            sid = str(item.get("id") or item.get("kind") or "").strip()
            if sid in allowed_steps:
                scfg = item.get("config") if isinstance(item.get("config"), dict) else {}
                active_steps.append((sid, dict(scfg)))
    if not active_steps:
        raise ValueError("流水线至少需要启用 1 个有效执行步骤")

    step_results: dict[str, Any] = {}
    summary_parts: list[str] = []
    base_cfg = {k: v for k, v in ctx.cfg.items() if k != "steps"}
    executed_ids: list[str] = []

    for idx, (step, step_cfg) in enumerate(active_steps, start=1):
        check_task_cancelled(ctx.stop_event)
        step_label = task_kinds.get(step, {}).get("label", step)
        stage_label = f"[{idx}/{len(active_steps)}] {step_label}"
        ctx.tasks.update_task_item(ctx.task_id, ctx.email, stage=stage_label)
        ctx.bus.publish(
            "task_item",
            {"task_id": ctx.task_id, "email": ctx.email, "status": "running", "stage": stage_label},
        )
        ctx.log(f"[流水线 {idx}/{len(active_steps)}] 开始执行：{step_label}")
        merged_cfg = {**base_cfg, **step_cfg}
        step_pool = task_kinds.get(step, {}).get("pool", "protocol")
        try:
            with _PoolLease(ctx.engine, ctx.stop_event) as step_lease:
                step_lease.acquire(step_pool)
                check_task_cancelled(ctx.stop_event)
                out = ctx.engine._execute_item(
                    ctx.task_id,
                    step,
                    ctx.email,
                    merged_cfg,
                    ctx.stop_event,
                    pool_lease=step_lease,
                )
        except TaskCancelledError:
            raise
        except Exception as exc:
            raise RuntimeError(f"[{idx}/{len(active_steps)} {step_label}] {exc}") from exc

        result_key = step if step not in step_results else f"{step}#{idx}"
        step_results[result_key] = out
        executed_ids.append(step)
        msg = str(out.get("message") or "完成")
        summary_parts.append(f"{step_label}:{msg}")
        ctx.bus.publish("account_updated", {"email": ctx.email, "task_id": ctx.task_id, "step": step})

    return {
        "steps": executed_ids,
        "results": step_results,
        "message": " → ".join(summary_parts),
    }


PIPELINE_HANDLERS: dict[str, TaskHandler] = {
    "pipeline": handle_pipeline,
    "set_group": handle_set_group,
}

__all__ = [
    "PIPELINE_HANDLERS",
    "handle_pipeline",
    "handle_set_group",
]
