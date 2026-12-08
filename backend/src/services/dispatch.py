"""细档/粗档分派服务：并发名额占用、幂等重试与交接数据。"""
import logging
import time

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from src.business.dispatch import FINE_SLOT_LIMIT, plan_allocation
from src.config.settings import Session
from src.constants.workflow import Stage
from src.models.dispatch import DispatchAssignment
from src.models.run import Run
from src.services import runs
from src.services.audit import record

logger = logging.getLogger(__name__)

# 数据库写锁冲突时的重试次数（SQLite 串行写、Postgres 锁等待均可能触发）。
LOCK_RETRIES = 12
LOCK_RETRY_DELAY_SECONDS = 0.02


def _enrich(rows):
    """用垫面总面积与垫片数反推单垫面积，供小垫面判定使用。"""
    enriched = []
    for row in rows:
        item = dict(row)
        item.setdefault(
            "pad_area_cm2",
            round(row["total_pad_area_cm2"] / int(row["pad_count"]), 4),
        )
        enriched.append(item)
    return enriched


def _view(assignment):
    return {
        "id": assignment.id,
        "run_id": assignment.run_id,
        "sample_id": assignment.sample_id,
        "gear": assignment.gear,
        "gear_label": {"fine": "细档", "coarse": "粗档", "manual": "人工"}[assignment.gear],
        "is_small_pad": assignment.is_small_pad,
        "staged_loads_n": assignment.staged_loads_n,
        "staged_pressures_kpa": assignment.staged_pressures_kpa,
        "total_pad_area_cm2": assignment.total_pad_area_cm2,
        "proposed_kpa": assignment.proposed_kpa,
        "manual_reason": assignment.manual_reason,
        "reviewer": assignment.reviewer,
        "created_at": assignment.created_at.replace(microsecond=0).isoformat() if assignment.created_at else None,
    }


def _summary(db, run_id):
    counts = dict(db.execute(
        select(DispatchAssignment.gear, func.count())
        .where(DispatchAssignment.run_id == run_id)
        .group_by(DispatchAssignment.gear)
    ).all())
    fine_used = int(counts.get("fine", 0))
    return {
        "fine_slot_limit": FINE_SLOT_LIMIT,
        "fine_used": fine_used,
        "fine_remaining": max(FINE_SLOT_LIMIT - fine_used, 0),
        "coarse_count": int(counts.get("coarse", 0)),
        "manual_count": int(counts.get("manual", 0)),
        "total_count": int(sum(counts.values())),
    }


def list_assignments(run_id):
    with Session() as db:
        runs.require(db, run_id)
        assignments = db.scalars(
            select(DispatchAssignment)
            .where(DispatchAssignment.run_id == run_id)
            .order_by(DispatchAssignment.created_at, DispatchAssignment.id)
        ).all()
        return {
            "run_id": run_id,
            "summary": _summary(db, run_id),
            "assignments": [_view(item) for item in assignments],
        }


def _dispatch_once(run_id, sample_ids, reviewer):
    """单次事务尝试。返回 (交接视图列表, 名额汇总)。

    并发正确性不依赖行锁，而由两道独立保证叠加：
    1. ``(run_id, sample_id)`` 唯一约束：同一样框不会被两个事务同时插入，
       冲突时整体回滚并重试，重试把该样框识别为「已分派」而幂等返回；
    2. 插入后在同一事务内原子统计该计算单的细档总数，若超过全局名额
       （说明另一事务先提交占用了名额），整体回滚并重试。
    这样在 PostgreSQL（行级锁）和 SQLite（库级串行写）上都不会超额。
    """
    with Session.begin() as db:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "计算单不存在。")
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算成功后才能分派台架档位。")

        valid_rows = run.result["rows"]
        valid_ids = {row["sample_id"] for row in valid_rows}
        unknown = set(sample_ids) - valid_ids
        if unknown:
            raise HTTPException(422, f"分派样本不属于这次计算：{'、'.join(sorted(unknown))}")

        existing = {
            item.sample_id: item
            for item in db.scalars(
                select(DispatchAssignment).where(DispatchAssignment.run_id == run_id)
            ).all()
        }
        # 幂等：重试或重复提交时，已分派样本原样返回，不再占用名额。
        pending_ids = [sid for sid in sample_ids if sid not in existing]
        already = [existing[sid] for sid in sample_ids if sid in existing]

        fine_used = sum(1 for item in existing.values() if item.gear == "fine")
        rows_by_id = {row["sample_id"]: row for row in _enrich(valid_rows)}
        plan = plan_allocation([rows_by_id[sid] for sid in pending_ids], occupied_fine=fine_used)

        created = []
        for item in plan:
            assignment = DispatchAssignment(
                run_id=run_id,
                sample_id=item["sample_id"],
                gear=item["gear"],
                is_small_pad=item["is_small_pad"],
                staged_loads_n=item["staged_loads_n"],
                staged_pressures_kpa=item["staged_pressures_kpa"],
                total_pad_area_cm2=item["total_pad_area_cm2"],
                proposed_kpa=item["proposed_kpa"],
                manual_reason=item["manual_reason"],
                reviewer=reviewer,
            )
            db.add(assignment)
            created.append(assignment)

        try:
            db.flush()
        except IntegrityError as exc:
            # 仅唯一约束冲突（并发下另一事务已插入相同 run_id+sample_id）才幂等重试；
            # 其余完整性错误（如 NOT NULL）属于数据问题，直接交给上层报错，不盲目重试。
            if _is_unique_violation(exc):
                raise _RetryableDispatch("唯一约束冲突") from exc
            raise HTTPException(422, f"分派数据无法落库：{exc.orig}") from exc

        # 原子校验：本事务提交视角下细档总数不得超过全局名额。
        fine_total = db.scalar(
            select(func.count())
            .select_from(DispatchAssignment)
            .where(DispatchAssignment.run_id == run_id, DispatchAssignment.gear == "fine")
        )
        if int(fine_total) > FINE_SLOT_LIMIT:
            raise _RetryableDispatch("细档名额超限")

        record(db, reviewer, "dispatch_signed", run_id)
        # 直接用内存对象组装视图，避免在事务内回查刚插入的行。
        all_items = already + created
        summary = _summary(db, run_id)
        return [_view(item) for item in all_items], summary


class _RetryableDispatch(Exception):
    """内部信号：唯一约束冲突或细档超额，需要回滚后幂等重试。"""


def _is_unique_violation(exc):
    """跨数据库识别唯一约束冲突（SQLite/PostgreSQL/MySQL）。"""
    orig = getattr(exc, "orig", None)
    # SQLite: UNIQUE constraint failed；PG: UniqueViolation；MySQL: 1062。
    text = str(orig).lower()
    if "unique" in text or "duplicate" in text:
        return True
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return pgcode in ("23505",) or getattr(orig, "args", (None,))[0] in (1062, 2067)


def dispatch(run_id, sample_ids, reviewer):
    """并发安全地分派样框档位，返回交接数据与名额汇总。"""
    if not sample_ids:
        raise HTTPException(422, "请至少选择一个样框进行分派。")
    # 去重并保持稳定顺序。
    sample_ids = list(dict.fromkeys(sample_ids))

    last_error = None
    for attempt in range(LOCK_RETRIES):
        try:
            return _dispatch_once(run_id, sample_ids, reviewer)
        except _RetryableDispatch as exc:
            last_error = exc
            logger.info("分派并发冲突 run=%s，第 %s 次幂等重试", run_id, attempt + 1)
            time.sleep(LOCK_RETRY_DELAY_SECONDS * (attempt + 1))
        except OperationalError as exc:
            # SQLite: database is locked；Postgres 锁等待超时等。
            last_error = exc
            logger.info("分派写锁冲突 run=%s，第 %s 次重试：%s", run_id, attempt + 1, exc)
            time.sleep(LOCK_RETRY_DELAY_SECONDS * (attempt + 1))
    raise HTTPException(409, "分派冲突且重试未成功，请稍后再次提交（已分派部分不会重复占用名额）。") from last_error
