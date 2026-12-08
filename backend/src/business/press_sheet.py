from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP


def tenth_up(value):
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_CEILING))


def recommend(row, estimate, gap, buffer_kpa):
    proposed = tenth_up(Decimal(str(estimate)) + Decimal(str(buffer_kpa))) if estimate is not None else None
    limit = row["surface_limit_kpa"]
    if gap:
        decision = "补做试片"
        reason = f"{gap}超历史范围"
    elif proposed > limit:
        decision = "换背衬或扩大垫面"
        reason = "建议预压超过压痕限值"
    else:
        decision = "安排样框预压"
        reason = "建议预压落在试片限值内"
    area_cm2 = row["pad_area_cm2"] * int(row["pad_count"])
    # 1 kPa applied to 1 cm² equals 0.1 N.
    force = round(proposed * area_cm2 * 0.1, 2) if decision == "安排样框预压" else None
    return {
        "sample_id": row["sample_id"], "frame": row["frame"], "backing_grade": row["backing_grade"],
        "load_g": row["coupon_load_g"], "surface_limit_kpa": limit,
        "stop_prediction_kpa": round(estimate, 3) if estimate is not None else None,
        "proposed_kpa": proposed, "pad_count": int(row["pad_count"]),
        "total_pad_area_cm2": round(area_cm2, 4),
        "trial_force_n": force, "decision": decision, "reason": reason,
    }


def press_sheet(rows):
    rows = sorted(rows, key=lambda row: (row["frame"], row["sample_id"]))
    bench_setup = [
        {
            "sample_id": row["sample_id"], "frame": row["frame"],
            "loads_n": staged_loads(row["trial_force_n"]),
            "hold_seconds_per_step": 8,
            "pad_count": row["pad_count"],
        }
        for row in rows if row["trial_force_n"] is not None
    ]
    return {
        "rows": rows, "bench_setup": bench_setup,
        "manual_queue": [{"sample_id": row["sample_id"], "reason": row["reason"]}
                         for row in rows if row["trial_force_n"] is None],
        "stop_when": "台架观察到织物起皱或压痕就停止升压，记录当前档。",
    }


def staged_loads(total_newtons):
    force = Decimal(str(total_newtons))
    return [
        float((force * step).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        for step in (Decimal("0.5"), Decimal("0.75"), Decimal("1"))
    ]
