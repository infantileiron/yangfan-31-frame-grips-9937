import csv
import io

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import select

from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Decision
from src.models.dispatch import DispatchAssignment
from src.services import reviews, runs
from src.utils.csv_data import render_csv


def result_keys():
    return [column["key"] for column in PROFILE["result_columns"]]


# 台架分派交接单列：写明每个签出样框走粗档还是细档，带三段加载力与对应实际压强。
DISPATCH_COLUMNS = [
    ("sample_id", "样框编号"),
    ("gear_label", "台架档位"),
    ("is_small_pad", "是否小垫面"),
    ("proposed_kpa", "建议预压（kPa）"),
    ("total_pad_area_cm2", "垫面总面积（cm²）"),
    ("load_1_n", "一段加载力 50%（N）"),
    ("load_2_n", "二段加载力 75%（N）"),
    ("load_3_n", "三段加载力 100%（N）"),
    ("pressure_1_kpa", "一段实际压强（kPa）"),
    ("pressure_2_kpa", "二段实际压强（kPa）"),
    ("pressure_3_kpa", "三段实际压强（kPa）"),
    ("manual_reason", "转人工原因"),
    ("reviewer", "签出接样员"),
]


def download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        if not run.artifact:
            raise HTTPException(409, "计算完成后才能导出。")
        path = ARTIFACTS / run.artifact
        if not path.is_file():
            raise HTTPException(409, "找不到导出产物，请创建新的计算单。")
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=f"{run_id}-analysis.csv")


def signed_download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        review = reviews.lookup(db, run_id)
        if review is None or review.decision != Decision.APPROVE.value:
            raise HTTPException(409, "复核员签发后才能下载交接单。")
        selected = set(review.samples)
        rows = [
            {**row, "reviewer": review.reviewer, "review_note": review.note}
            for row in run.result["rows"] if row["sample_id"] in selected
        ]
        contents = render_csv(rows, result_keys() + ["reviewer", "review_note"], protect=True)
        return Response(
            "\ufeff" + contents,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
        )


GEAR_LABELS = {"fine": "\u7ec6\u6863", "coarse": "\u7c97\u6863", "manual": "\u4eba\u5de5"}
DISPATCH_BATCH = 500


def _dispatch_csv_row(assignment):
    loads = assignment.staged_loads_n or [None, None, None]
    pressures = assignment.staged_pressures_kpa or [None, None, None]
    return {
        "sample_id": assignment.sample_id,
        "gear_label": GEAR_LABELS.get(assignment.gear, assignment.gear),
        "is_small_pad": "是" if assignment.is_small_pad else "否",
        "proposed_kpa": assignment.proposed_kpa,
        "total_pad_area_cm2": assignment.total_pad_area_cm2,
        "load_1_n": loads[0], "load_2_n": loads[1], "load_3_n": loads[2],
        "pressure_1_kpa": pressures[0], "pressure_2_kpa": pressures[1], "pressure_3_kpa": pressures[2],
        "manual_reason": assignment.manual_reason or "",
        "reviewer": assignment.reviewer,
    }


def dispatch_handoff_chunks(run_id):
    """\u540c\u6b65\u5206\u5757\u751f\u6210\u53f0\u67b6\u5206\u6d3e\u4ea4\u63a5\u5355\uff08CSV \u6587\u672c\u5757\uff09\uff0c\u907f\u514d\u4e00\u6b21\u6027\u8f7d\u5165\u5168\u90e8\u660e\u7ec6\u3002"""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, [key for key, _ in DISPATCH_COLUMNS])
    header = io.StringIO(newline="")
    csv.writer(header).writerow([label for _, label in DISPATCH_COLUMNS])
    yield "\ufeff" + header.getvalue()

    with Session() as db:
        runs.require(db, run_id)
        assignments = db.scalars(
            select(DispatchAssignment)
            .where(DispatchAssignment.run_id == run_id)
            .order_by(DispatchAssignment.created_at, DispatchAssignment.id)
        ).yield_per(DISPATCH_BATCH)
        for assignment in assignments:
            writer.writerow(_dispatch_csv_row(assignment))
            if buffer.tell() >= 64 * 1024:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)
    yield buffer.getvalue()


def dispatch_handoff(run_id):
    """\u6d41\u5f0f\u54cd\u5e94\u5305\u88c5\uff0cCSV \u5185\u5bb9\u7531 :func:`dispatch_handoff_chunks` \u5206\u5757\u4ea7\u51fa\u3002"""
    return StreamingResponse(
        dispatch_handoff_chunks(run_id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{run_id}-dispatch-handoff.csv"'},
    )
