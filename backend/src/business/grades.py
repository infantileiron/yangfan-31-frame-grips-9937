from collections import Counter

GRADES = ("裸背", "薄衬", "中衬", "厚衬")
RANGES = {"coupon_load_g": "挂样载荷", "fabric_mm": "织物厚度"}


def cumulative(level):
    """Each flag records whether the backing reaches a named threshold."""
    index = GRADES.index(level)
    return [int(index >= threshold) for threshold in range(1, len(GRADES))]


def partition(rows):
    stages = {"训练": [], "留出": [], "待压": []}
    for row in rows:
        if (row["split"] == "待压") != (row["slip_stop_kpa"] is None):
            raise ValueError(f"{row['sample_id']} 的停滑压强只应写在历史试样中。")
        if row["pad_count"] != int(row["pad_count"]):
            raise ValueError(f"{row['sample_id']} 的防滑垫数量须为整数。")
        stages[row["split"]].append(row)
    training, holdout, candidates = stages.values()
    if len(training) < 32 or len(holdout) < 8 or not candidates:
        raise ValueError("至少需要 32 条训练试样、8 条留出试样和 1 个待压展框。")
    support = Counter(row["backing_grade"] for row in training)
    sparse = [grade for grade in GRADES if support[grade] < 4]
    if sparse:
        raise ValueError(f"下列背衬等级各需至少 4 个训练试样：{'、'.join(sparse)}。")
    return training, holdout, candidates
