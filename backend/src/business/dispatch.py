"""台架细档/粗档分派域逻辑。

业务背景
========
薄纱巡展的小垫面样框总加载力很小。台架粗档按固定步进（1 N）量化，
三段（50%/75%/100%）力在粗档上常常被量化成同一个数或零，分不清三段力；
只有细档（0.01 N 分辨率）能保留三段区别。细档台架名额有限（全局 20 个），
两个接样员并发分派，需要在数据库事务里原子占用名额，重试不得重复占用。

纯函数部分（本模块）不触碰数据库，保证 O(n)、无重型依赖，
可对 5,000 个样框在毫秒级、低内存下完成分派规划。
"""
from decimal import ROUND_HALF_UP, Decimal

# 小垫面判定：单垫接触面积不超过该阈值（cm²）。
SMALL_PAD_AREA_CM2 = 2.0
# 粗档量化步进（N）。
COARSE_STEP_N = 1.0
# 细档分辨率（N），与既有 staged_loads 的 0.01 N 对齐。
FINE_STEP_N = 0.01
# 全局限额：并发分派合计可占用的细档名额。
FINE_SLOT_LIMIT = 20
# 三段加载比例。
STAGE_RATIOS = (0.5, 0.75, 1.0)
# 同预压值下，大小垫面三段压强允许偏差（kPa）。
PRESSURE_TOLERANCE_KPA = 0.05


def is_small_pad(row):
    """单垫接触面积不超过阈值即视为小垫面样框。"""
    return float(row["pad_area_cm2"]) <= SMALL_PAD_AREA_CM2


def _quantize(value, step):
    """按给定步进做最近档量化（半值向上），结果不低于 0。"""
    step_d = Decimal(str(step))
    scaled = (Decimal(str(value)) / step_d).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    quantized = scaled * step_d
    return float(max(quantized, Decimal("0")))


def fine_stage_loads(total_newtons):
    """细档三段力：按 50%/75%/100% 比例，保留细档分辨率（0.01 N）。"""
    force = Decimal(str(total_newtons))
    precision = Decimal(str(FINE_STEP_N))
    return [
        float((force * Decimal(str(ratio))).quantize(precision, rounding=ROUND_HALF_UP))
        for ratio in STAGE_RATIOS
    ]


def coarse_stage_loads(total_newtons):
    """粗档三段力：先按比例切三段，再各自量化到 1 N 步进。"""
    return [_quantize(total_newtons * ratio, COARSE_STEP_N) for ratio in STAGE_RATIOS]


def separable_on_coarse(total_newtons):
    """粗档上能否分清三段力。

    量化后三段必须严格递增且首档为正；任一档为零或相邻相等都算分不清。
    """
    loads = coarse_stage_loads(total_newtons)
    return loads[0] > 0 and loads[0] < loads[1] < loads[2]


def ideal_stage_pressures(proposed_kpa):
    """按 50%/75%/100% 比例得到的理想三段压强（kPa）。"""
    return [round(proposed_kpa * ratio, 3) for ratio in STAGE_RATIOS]


def coarse_within_pressure_tolerance(row):
    """粗档量化后的三段实际压强，相对理想比例压强偏差是否都 ≤ 0.05 kPa。

    粗档 1 N 量化会改变各段实际力；垫面总面积越小，同样的力误差折算成
    压强偏差越大。该规则保证大小垫面在同一预压值下三段比例一致。
    """
    actual = stage_pressures(coarse_stage_loads(row["trial_force_n"]), row["total_pad_area_cm2"])
    ideal = ideal_stage_pressures(row["proposed_kpa"])
    return all(abs(a - b) <= PRESSURE_TOLERANCE_KPA for a, b in zip(actual, ideal))


def coarse_executable(row):
    """粗档可执行：三段力分得清，且压强偏差在允许范围内。"""
    return separable_on_coarse(row["trial_force_n"]) and coarse_within_pressure_tolerance(row)


def pressure_from_force(force_n, area_cm2):
    """实际压强（kPa）= 实际力（N）/ 面积（cm²）× 10。

    1 kPa 作用在 1 cm² 上等于 0.1 N，因此 kPa = N / cm² × 10。
    """
    return force_n / area_cm2 * 10.0


def stage_pressures(staged_loads_n, total_pad_area_cm2):
    """由三段实际力反算每段实际压强（kPa），保留 3 位小数。"""
    return [round(pressure_from_force(load, total_pad_area_cm2), 3) for load in staged_loads_n]


def _executable(row):
    return row.get("trial_force_n") is not None and row["decision"] == "安排样框预压"


def _manual(row, reason):
    return {
        "sample_id": row["sample_id"],
        "frame": row["frame"],
        "gear": "manual",
        "is_small_pad": is_small_pad(row),
        "manual_reason": reason,
        "staged_loads_n": None,
        "staged_pressures_kpa": None,
        "total_pad_area_cm2": row["total_pad_area_cm2"],
        "proposed_kpa": row["proposed_kpa"],
    }


def _allocation(row, gear, staged_loads_n):
    return {
        "sample_id": row["sample_id"],
        "frame": row["frame"],
        "gear": gear,
        "is_small_pad": is_small_pad(row),
        "manual_reason": None,
        "staged_loads_n": staged_loads_n,
        "staged_pressures_kpa": stage_pressures(staged_loads_n, row["total_pad_area_cm2"]),
        "total_pad_area_cm2": row["total_pad_area_cm2"],
        "proposed_kpa": row["proposed_kpa"],
    }


def _fine_rejection_reason(row):
    """样框不能走粗档的具体原因，用于人工交接说明。"""
    subject = "小垫面样框" if is_small_pad(row) else "该样框"
    if not separable_on_coarse(row["trial_force_n"]):
        return f"{subject}在粗档上三段力量化后重合或为零，无法区分三段加载力。"
    return f"{subject}在粗档上量化后，三段实际压强相对理想比例的偏差超过 0.05 kPa。"


def plan_allocation(rows, occupied_fine=0):
    """对一批待压样框做细档/粗档/人工分派规划（纯函数）。

    名额策略（尽量多签出可执行样框）：
    1. 不可执行（补做试片、超压痕限值等）直接转人工并写明原因，不占名额；
    2. 粗档可执行（三段力可分且压强偏差 ≤ 0.05 kPa）的样框走粗档，不占细档名额；
    3. 粗档不可执行的小垫面按确定性顺序（frame、sample_id）占用细档名额，
       细档 0.01 N 分辨率能保留三段区别并把压强偏差控制在允许范围内；
    4. 名额耗尽仍不可分的小垫面转人工，原因写明粗档问题与细档名额不足。

    ``occupied_fine`` 为本规划之外已经占用的细档名额（并发场景由调用方
    在数据库事务内统计后传入）。
    """
    plan = []
    fine_remaining = max(FINE_SLOT_LIMIT - int(occupied_fine), 0)

    ordered = sorted(rows, key=lambda row: (row["frame"], row["sample_id"]))

    # 先分流不可执行与粗档可执行的样框，收集真正需要细档的小垫面。
    fine_candidates = []
    for row in ordered:
        if not _executable(row):
            plan.append(_manual(row, row.get("reason") or "该样框不可执行台架预压。"))
            continue
        if coarse_executable(row):
            plan.append(_allocation(row, "coarse", coarse_stage_loads(row["trial_force_n"])))
        else:
            fine_candidates.append(row)

    for row in fine_candidates:
        if fine_remaining > 0:
            fine_remaining -= 1
            plan.append(_allocation(row, "fine", fine_stage_loads(row["trial_force_n"])))
        else:
            reason = (
                _fine_rejection_reason(row)
                + f" 需细档，但细档名额（{FINE_SLOT_LIMIT} 个）已占满，转人工分派。"
            )
            plan.append(_manual(row, reason))

    # 恢复与输入一致的稳定顺序输出。
    order = {row["sample_id"]: index for index, row in enumerate(rows)}
    plan.sort(key=lambda item: order[item["sample_id"]])
    return plan
