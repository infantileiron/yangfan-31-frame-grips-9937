"""分派服务：持久化、并发名额、幂等重试、交接导出与性能测试。"""
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from src.business.dispatch import FINE_SLOT_LIMIT
from src.config import settings
from src.constants.workflow import Stage
from src.models.dispatch import DispatchAssignment
from src.models.run import Run
from src.services import dispatch as dispatch_service
from src.services.exports import dispatch_handoff, dispatch_handoff_chunks


def make_result_row(sample_id, pad_area_cm2, pad_count, proposed_kpa, force_n=None,
                    decision="安排样框预压", reason="建议预压落在试片限值内"):
    total_area = round(pad_area_cm2 * pad_count, 4)
    if force_n is None and proposed_kpa is not None:
        # 与生产 press_sheet.recommend 保持一致：力 = 压强(kPa) * 面积(cm²) * 0.1
        force_n = round(proposed_kpa * total_area * 0.1, 2)
    return {
        "sample_id": sample_id,
        "frame": f"框-{sample_id}",
        "backing_grade": "薄衬",
        "load_g": 100,
        "surface_limit_kpa": 15.0,
        "stop_prediction_kpa": round(proposed_kpa - 0.8, 3) if proposed_kpa is not None else None,
        "proposed_kpa": proposed_kpa,
        "pad_count": pad_count,
        "total_pad_area_cm2": total_area,
        "trial_force_n": force_n,
        "decision": decision,
        "reason": reason,
    }


@pytest.fixture
def run_with_45_small_pads():
    """45 个小垫面样框（总面积 2 cm²），力与预压自洽，粗档上三段全部不可分。"""
    rows = [
        make_result_row(
            f"S{index:02d}", pad_area_cm2=1.0, pad_count=2,
            proposed_kpa=1.0 + (index % 3) * 0.5,
        )
        for index in range(45)
    ]
    with settings.Session.begin() as db:
        run = Run(dataset_id="x" * 36, label="45 个小垫面", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.SUCCEEDED.value,
                  result={"rows": rows})
        db.add(run)
        db.flush()
        run_id = run.id
    return run_id


def count_gears(run_id):
    with settings.Session() as db:
        gears = [a.gear for a in db.query(DispatchAssignment)
                 .filter(DispatchAssignment.run_id == run_id).all()]
    return {g: gears.count(g) for g in set(gears)}


def test_single_dispatch_caps_fine_slots_and_manuals_rest(run_with_45_small_pads):
    run_id = run_with_45_small_pads
    all_ids = [f"S{i:02d}" for i in range(45)]
    _, summary = dispatch_service.dispatch(run_id, all_ids, "reviewer@demo.local")

    counts = count_gears(run_id)
    assert counts.get("fine", 0) == FINE_SLOT_LIMIT
    assert counts.get("coarse", 0) == 0
    assert counts.get("manual", 0) == 45 - FINE_SLOT_LIMIT
    assert summary["fine_used"] == FINE_SLOT_LIMIT
    assert summary["fine_remaining"] == 0

    # 人工记录必须写明原因
    with settings.Session() as db:
        manuals = db.query(DispatchAssignment).filter(
            DispatchAssignment.run_id == run_id, DispatchAssignment.gear == "manual").all()
        assert all("细档名额" in (a.manual_reason or "") for a in manuals)


def test_two_reviewers_concurrent_never_exceed_slot_limit(run_with_45_small_pads):
    run_id = run_with_45_small_pads
    all_ids = [f"S{i:02d}" for i in range(45)]
    # 两个接样员同时分派，各自提交一批（含重叠样本，模拟争抢同一批样框）。
    batch_a = all_ids[:25]
    batch_b = all_ids[20:]
    barrier = threading.Barrier(2)

    results = {}

    def worker(name, batch):
        barrier.wait()
        assignments, summary = dispatch_service.dispatch(run_id, batch, f"{name}@demo.local")
        results[name] = (assignments, summary)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, "reviewer-a", batch_a),
                   pool.submit(worker, "reviewer-b", batch_b)]
        for future in futures:
            future.result()

    counts = count_gears(run_id)
    # 全局细档名额绝不超过 20
    assert counts.get("fine", 0) <= FINE_SLOT_LIMIT
    # 每个样框只分派一次（唯一约束 + 幂等）
    with settings.Session() as db:
        total = db.query(DispatchAssignment).filter(DispatchAssignment.run_id == run_id).count()
        distinct = db.query(DispatchAssignment.sample_id).filter(
            DispatchAssignment.run_id == run_id).distinct().count()
    assert total == distinct
    assert total == len(set(batch_a) | set(batch_b))


def test_retry_is_idempotent_and_does_not_reconsume_slot(run_with_45_small_pads):
    run_id = run_with_45_small_pads
    first_batch = [f"S{i:02d}" for i in range(20)]
    assignments_1, summary_1 = dispatch_service.dispatch(run_id, first_batch, "reviewer@demo.local")
    assert summary_1["fine_used"] == 20

    # 完全相同的请求重试：应原样返回，名额不增加、不产生重复记录
    assignments_2, summary_2 = dispatch_service.dispatch(run_id, first_batch, "reviewer@demo.local")
    assert summary_2["fine_used"] == 20
    assert {a["sample_id"] for a in assignments_2} == {a["sample_id"] for a in assignments_1}

    with settings.Session() as db:
        count = db.query(DispatchAssignment).filter(
            DispatchAssignment.run_id == run_id).count()
    assert count == 20

    # 重试后新到的样框已无细档名额，应转人工
    more, summary_3 = dispatch_service.dispatch(run_id, ["S20"], "reviewer@demo.local")
    assert summary_3["fine_used"] == 20
    assert more[0]["gear"] == "manual"
    assert "细档名额" in more[0]["manual_reason"]


def test_large_pad_uses_coarse_without_consuming_fine_slots():
    rows = [make_result_row(f"L{i}", pad_area_cm2=5.0, pad_count=6,
                            proposed_kpa=8.0, force_n=24.0) for i in range(10)]
    with settings.Session.begin() as db:
        run = Run(dataset_id="y" * 36, label="大垫面", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.SUCCEEDED.value,
                  result={"rows": rows})
        db.add(run)
        db.flush()
        run_id = run.id

    assignments, summary = dispatch_service.dispatch(
        run_id, [f"L{i}" for i in range(10)], "reviewer@demo.local")
    assert all(a["gear"] == "coarse" for a in assignments)
    assert summary["fine_used"] == 0
    assert summary["coarse_count"] == 10
    # 粗档三段力与压强齐全且严格递增
    for a in assignments:
        loads, pressures = a["staged_loads_n"], a["staged_pressures_kpa"]
        assert loads[0] > 0 and loads[0] < loads[1] < loads[2]
        assert pressures[0] < pressures[1] < pressures[2]


def test_every_signed_assignment_meets_pressure_tolerance(run_with_45_small_pads):
    """所有签出（非人工）样框，三段压强相对理想比例偏差都 ≤ 0.05 kPa。"""
    from src.business.dispatch import ideal_stage_pressures

    run_id = run_with_45_small_pads
    assignments, _ = dispatch_service.dispatch(
        run_id, [f"S{i:02d}" for i in range(45)], "reviewer@demo.local")
    signed = [a for a in assignments if a["gear"] in ("fine", "coarse")]
    assert signed, "应当有成功签出的样框"
    for a in signed:
        ideal = ideal_stage_pressures(a["proposed_kpa"])
        for actual, target in zip(a["staged_pressures_kpa"], ideal):
            assert abs(actual - target) <= 0.05, (
                f"{a['sample_id']} 档位 {a['gear']} 压强 {actual} 偏离理想 {target} 超 0.05 kPa")


def test_large_pad_with_small_force_is_routed_to_fine_when_coarse_exceeds_tolerance():
    """大垫面若总力偏小、粗档压强超差，同样需要细档，而非强行粗档。"""
    # 总面积 30cm2 但总力仅 1.2N，粗档量化后压强严重失真
    rows = [make_result_row(f"Q{i}", pad_area_cm2=5.0, pad_count=6,
                            proposed_kpa=0.4, force_n=1.2) for i in range(3)]
    with settings.Session.begin() as db:
        run = Run(dataset_id="q" * 36, label="小力大垫面", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.SUCCEEDED.value,
                  result={"rows": rows})
        db.add(run)
        db.flush()
        run_id = run.id
    assignments, summary = dispatch_service.dispatch(
        run_id, [f"Q{i}" for i in range(3)], "reviewer@demo.local")
    assert all(a["gear"] == "fine" for a in assignments)
    assert summary["fine_used"] == 3
    # 细档下压强仍达标
    from src.business.dispatch import ideal_stage_pressures
    for a in assignments:
        for actual, target in zip(a["staged_pressures_kpa"], ideal_stage_pressures(a["proposed_kpa"])):
            assert abs(actual - target) <= 0.05


def test_none_preload_non_executable_row_persists_without_retry_loop():
    """回归：补做试片样框 proposed_kpa 为 None，应转人工并正常落库，不触发完整性错误。"""
    rows = [
        make_result_row("GAP", pad_area_cm2=2.0, pad_count=4, proposed_kpa=None, force_n=None,
                        decision="补做试片", reason="织物厚度超历史范围"),
        make_result_row("OK", pad_area_cm2=10.0, pad_count=12, proposed_kpa=8.0),
    ]
    with settings.Session.begin() as db:
        run = Run(dataset_id="g" * 36, label="含空预压", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.SUCCEEDED.value,
                  result={"rows": rows})
        db.add(run)
        db.flush()
        run_id = run.id

    assignments, summary = dispatch_service.dispatch(
        run_id, ["GAP", "OK"], "reviewer@demo.local")
    by_id = {a["sample_id"]: a for a in assignments}
    assert by_id["GAP"]["gear"] == "manual"
    assert by_id["GAP"]["proposed_kpa"] is None
    assert "超历史范围" in by_id["GAP"]["manual_reason"]
    assert by_id["OK"]["gear"] == "coarse"
    assert summary["manual_count"] == 1 and summary["coarse_count"] == 1


def test_unknown_sample_rejected(run_with_45_small_pads):
    with pytest.raises(HTTPException) as exc:
        dispatch_service.dispatch(run_with_45_small_pads, ["NOPE"], "reviewer@demo.local")
    assert exc.value.status_code == 422


def test_empty_sample_list_rejected(run_with_45_small_pads):
    with pytest.raises(HTTPException) as exc:
        dispatch_service.dispatch(run_with_45_small_pads, [], "reviewer@demo.local")
    assert exc.value.status_code == 422


def test_handoff_csv_documents_gear_loads_and_pressures(run_with_45_small_pads):
    run_id = run_with_45_small_pads
    dispatch_service.dispatch(run_id, [f"S{i:02d}" for i in range(45)], "reviewer@demo.local")
    response = dispatch_handoff(run_id)
    text = "".join(dispatch_handoff_chunks(run_id))
    assert "台架档位" in text and "细档" in text and "人工" in text
    assert "一段加载力 50%（N）" in text and "三段实际压强（kPa）" in text
    # 每个样框恰好一行
    assert sum(1 for _ in io.StringIO(text)) - 1 == 45
    # 路由仍返回流式响应
    assert response.media_type == "text/csv; charset=utf-8"


def test_5000_frames_under_10_seconds_and_bounded_memory():
    """5000 个样框：分派规划与持久化耗时 ≤ 10 s，内存峰值远低于 256 MiB。"""
    import resource

    rows = [
        make_result_row(
            f"B{i:05d}", pad_area_cm2=1.0, pad_count=2,
            proposed_kpa=1.0 + (i % 3) * 0.5,
        )
        for i in range(5000)
    ]
    with settings.Session.begin() as db:
        run = Run(dataset_id="z" * 36, label="五千框", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.SUCCEEDED.value,
                  result={"rows": rows})
        db.add(run)
        db.flush()
        run_id = run.id

    ids = [f"B{i:05d}" for i in range(5000)]
    start = time.perf_counter()
    _, summary = dispatch_service.dispatch(run_id, ids, "reviewer@demo.local")
    elapsed = time.perf_counter() - start

    assert elapsed <= 10.0, f"分派耗时 {elapsed:.2f}s 超过 10s"
    assert summary["fine_used"] == FINE_SLOT_LIMIT
    assert summary["total_count"] == 5000

    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mib = peak_kb / 1024  # Linux ru_maxrss 单位为 KiB
    assert peak_mib < 256, f"内存峰值 {peak_mib:.1f} MiB 超过 256 MiB"

    # 流式交接单也能在预算内生成，且分块产出（不一次性物化整表）
    start = time.perf_counter()
    chunks = list(dispatch_handoff_chunks(run_id))
    csv_elapsed = time.perf_counter() - start
    assert csv_elapsed <= 10.0
    assert len(chunks) > 1, "交接单应分块流式产出"
    assert sum(len(chunk) for chunk in chunks) > 0
    assert dispatch_handoff(run_id).media_type == "text/csv; charset=utf-8"
