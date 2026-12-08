"""薄纱巡展小垫面样框：细档/粗档分派域逻辑测试。"""
import math

import pytest

from src.business.dispatch import (
    COARSE_STEP_N,
    FINE_SLOT_LIMIT,
    FINE_STEP_N,
    STAGE_RATIOS,
    coarse_executable,
    coarse_stage_loads,
    coarse_within_pressure_tolerance,
    fine_stage_loads,
    ideal_stage_pressures,
    is_small_pad,
    plan_allocation,
    pressure_from_force,
    separable_on_coarse,
    stage_pressures,
)


def make_row(sample_id, pad_area_cm2=2.0, pad_count=4, proposed_kpa=5.0, force_n=4.0,
             decision="安排样框预压", reason="建议预压落在试片限值内"):
    return {
        "sample_id": sample_id,
        "frame": f"框-{sample_id}",
        "backing_grade": "薄衬",
        "load_g": 100,
        "surface_limit_kpa": 15.0,
        "stop_prediction_kpa": round(proposed_kpa - 0.8, 3),
        "proposed_kpa": proposed_kpa,
        "pad_count": pad_count,
        "total_pad_area_cm2": round(pad_area_cm2 * pad_count, 4),
        "trial_force_n": force_n,
        "decision": decision,
        "reason": reason,
        # 保留单垫面积用于小垫面判定
        "pad_area_cm2": pad_area_cm2,
    }


def test_small_pad_threshold():
    assert is_small_pad(make_row("S1", pad_area_cm2=2.0)) is True
    assert is_small_pad(make_row("S2", pad_area_cm2=2.0001)) is False
    assert is_small_pad(make_row("S3", pad_area_cm2=3.2)) is False


def test_coarse_quantizes_to_step_and_never_negative():
    # 总力 4.0 N，面积 8 cm²
    loads = coarse_stage_loads(4.0)
    assert all(load % COARSE_STEP_N == 0 for load in loads)
    # 50% = 2.0, 75% = 3.0, 100% = 4.0
    assert loads == [2.0, 3.0, 4.0]
    assert all(load >= 0 for load in loads)


def test_coarse_collapses_small_force_to_equal_or_zero():
    # 极小总力：50%/75% 都量化到同一档（或 0），三段不可分
    row = make_row("TINY", pad_area_cm2=1.0, pad_count=2, proposed_kpa=1.0, force_n=0.4)
    loads = coarse_stage_loads(row["trial_force_n"])
    assert separable_on_coarse(row["trial_force_n"]) is False
    # 至少出现相邻相等或为 0
    assert loads[0] == 0 or loads[0] == loads[1] or loads[1] == loads[2]


def test_separable_when_three_distinct_positive():
    # 总力足够大，量化后三档不同且为正
    assert separable_on_coarse(10.0) is True
    loads = coarse_stage_loads(10.0)
    assert loads == [5.0, 8.0, 10.0]
    assert loads[0] > 0 and loads[0] < loads[1] < loads[2]


def test_fine_loads_keep_three_distinct_stages():
    loads = fine_stage_loads(0.4)
    assert loads[0] > 0
    assert loads[0] < loads[1] < loads[2]
    # 比例严格 0.5 / 0.75 / 1
    assert loads[1] == pytest.approx(loads[2] * 0.75, abs=0.001)
    assert loads[0] == pytest.approx(loads[2] * 0.5, abs=0.001)


def test_pressure_matches_kpa_identity():
    # 1 kPa over 1 cm² = 0.1 N => 力/面积*10 = kPa
    assert pressure_from_force(0.1, 1.0) == pytest.approx(1.0, abs=1e-9)
    # 4 N over 8 cm² => 5 kPa
    assert pressure_from_force(4.0, 8.0) == pytest.approx(5.0, abs=1e-9)


def test_stage_pressures_fine_match_proposed_within_tolerance():
    row = make_row("P1", pad_area_cm2=2.0, pad_count=4, proposed_kpa=5.0, force_n=4.0)
    area = row["total_pad_area_cm2"]
    pressures = stage_pressures(fine_stage_loads(row["trial_force_n"]), area)
    # 100% 档实际压强应等于建议预压（力本身由该压强反算）
    assert pressures[2] == pytest.approx(row["proposed_kpa"], abs=0.05)
    # 比例 0.5 / 0.75 / 1
    assert pressures[0] == pytest.approx(pressures[2] * STAGE_RATIOS[0], abs=0.02)
    assert pressures[1] == pytest.approx(pressures[2] * STAGE_RATIOS[1], abs=0.02)


def test_ratio_consistency_small_and_large_pad_same_preload():
    """小垫面与大垫面在同一预压值下，细档三段比例一致，压强偏差 ≤ 0.05 kPa。"""
    preload = 6.0
    small = make_row("SM", pad_area_cm2=1.5, pad_count=4, proposed_kpa=preload,
                     force_n=preload * 1.5 * 4 * 0.1)
    large = make_row("LG", pad_area_cm2=5.0, pad_count=4, proposed_kpa=preload,
                     force_n=preload * 5.0 * 4 * 0.1)
    ps_small = stage_pressures(fine_stage_loads(small["trial_force_n"]), small["total_pad_area_cm2"])
    ps_large = stage_pressures(fine_stage_loads(large["trial_force_n"]), large["total_pad_area_cm2"])
    for a, b in zip(ps_small, ps_large):
        assert abs(a - b) <= 0.05


def test_ideal_stage_pressures_follow_fixed_ratios():
    ideal = ideal_stage_pressures(8.0)
    assert ideal == [4.0, 6.0, 8.0]


def test_coarse_pressure_tolerance_gates_small_pad_but_passes_large_pad():
    # 小垫面总面积小，1N 量化导致压强偏差远超 0.05 kPa
    small = make_row("SM", pad_area_cm2=1.0, pad_count=2, proposed_kpa=5.0, force_n=1.0)
    assert coarse_within_pressure_tolerance(small) is False
    assert coarse_executable(small) is False

    # 大垫面总面积足够大，量化误差折算压强偏差在 0.05 kPa 内
    large = make_row("LG", pad_area_cm2=10.0, pad_count=12, proposed_kpa=8.0,
                     force_n=8.0 * 10.0 * 12 * 0.1)
    assert separable_on_coarse(large["trial_force_n"]) is True
    assert coarse_within_pressure_tolerance(large) is True
    assert coarse_executable(large) is True


def test_fine_gear_always_keeps_pressure_within_tolerance():
    # 即使是最苛刻的小垫面，细档 0.01N 分辨率也能把压强偏差控制在 0.05 内
    row = make_row("SM", pad_area_cm2=1.0, pad_count=2, proposed_kpa=3.0, force_n=0.6)
    pressures = stage_pressures(fine_stage_loads(row["trial_force_n"]), row["total_pad_area_cm2"])
    ideal = ideal_stage_pressures(row["proposed_kpa"])
    assert all(abs(a - b) <= 0.05 for a, b in zip(pressures, ideal))


def test_fine_resolution_separates_three_stages_at_tiny_force():
    # 粗档会把这种小力三段全部量化为 0；细档仍保留三个严格递增的正值
    row = make_row("TINY", pad_area_cm2=1.0, pad_count=2, proposed_kpa=1.0, force_n=0.2)
    assert separable_on_coarse(row["trial_force_n"]) is False
    fine_loads = fine_stage_loads(row["trial_force_n"])
    assert fine_loads[0] > 0 and fine_loads[0] < fine_loads[1] < fine_loads[2]
    # 细档分辨率常量生效，所有力值都是 0.01 的整数倍
    assert all(abs(round(load / FINE_STEP_N) - load / FINE_STEP_N) < 1e-9 for load in fine_loads)


def test_plan_prefers_fine_for_indistinguishable_small_pads():
    # 45 个小垫面，其中大部分在粗档上不可分；细档只有 20 个名额
    rows = []
    for i in range(45):
        # 让总力偏小，确保粗档不可分
        rows.append(make_row(f"S{i:02d}", pad_area_cm2=1.0, pad_count=2,
                             proposed_kpa=1.0 + (i % 3) * 0.5, force_n=0.5 + (i % 3) * 0.4))
    plan = plan_allocation(rows, occupied_fine=0)
    fine = [item for item in plan if item["gear"] == "fine"]
    coarse = [item for item in plan if item["gear"] == "coarse"]
    manual = [item for item in plan if item["gear"] == "manual"]
    assert len(fine) == FINE_SLOT_LIMIT
    # 所有细档都给了粗档不可分的小垫面
    assert all(not separable_on_coarse(next(r["trial_force_n"] for r in rows if r["sample_id"] == item["sample_id"]))
               for item in fine)
    # 粗档上能分清的才允许走粗档
    assert all(separable_on_coarse(next(r["trial_force_n"] for r in rows if r["sample_id"] == item["sample_id"]))
               for item in coarse)
    # 名额不够的小垫面转人工，并写明原因
    assert manual, "名额不足时应转人工"
    assert all("细档名额" in item["manual_reason"] for item in manual)
    # 全部 45 个都有归宿
    assert len(fine) + len(coarse) + len(manual) == 45


def test_plan_large_pads_always_coarse_and_never_take_fine_slots():
    rows = [make_row(f"L{i}", pad_area_cm2=5.0, pad_count=6, proposed_kpa=8.0, force_n=24.0)
            for i in range(10)]
    plan = plan_allocation(rows, occupied_fine=0)
    assert all(item["gear"] == "coarse" for item in plan)
    # 大垫面粗档三段必须可分
    for item in plan:
        assert item["staged_loads_n"][0] > 0
        assert item["staged_loads_n"][0] < item["staged_loads_n"][1] < item["staged_loads_n"][2]


def test_plan_respects_already_occupied_slots():
    rows = [make_row(f"S{i:02d}", pad_area_cm2=1.0, pad_count=2, force_n=0.5) for i in range(45)]
    plan = plan_allocation(rows, occupied_fine=15)
    fine = [item for item in plan if item["gear"] == "fine"]
    assert len(fine) == FINE_SLOT_LIMIT - 15


def test_plan_unexecutable_rows_go_manual_with_reason():
    bad = make_row("BAD", force_n=None, decision="补做试片", reason="织物厚度超历史范围")
    # 总面积足够大（10*12=120 cm²），粗档量化压强偏差在 0.05 kPa 内，可走粗档
    good = make_row("OK", pad_area_cm2=10.0, pad_count=12, proposed_kpa=8.0,
                    force_n=8.0 * 10.0 * 12 * 0.1)
    plan = plan_allocation([bad, good], occupied_fine=0)
    by_id = {item["sample_id"]: item for item in plan}
    assert by_id["BAD"]["gear"] == "manual"
    assert "超历史范围" in by_id["BAD"]["manual_reason"]
    assert by_id["OK"]["gear"] == "coarse"


def test_every_allocation_carries_loads_and_pressures():
    rows = [make_row("A", pad_area_cm2=1.0, pad_count=2, force_n=0.5),
            make_row("B", pad_area_cm2=5.0, pad_count=6, force_n=24.0)]
    plan = plan_allocation(rows, occupied_fine=0)
    for item in plan:
        if item["gear"] == "manual":
            continue
        assert len(item["staged_loads_n"]) == 3
        assert len(item["staged_pressures_kpa"]) == 3
        for load, pressure in zip(item["staged_loads_n"], item["staged_pressures_kpa"]):
            assert math.isfinite(load) and math.isfinite(pressure)
            assert pressure == pytest.approx(
                pressure_from_force(load, item["total_pad_area_cm2"]), abs=1e-9)
