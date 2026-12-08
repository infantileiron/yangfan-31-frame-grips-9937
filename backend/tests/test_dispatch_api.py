"""端到端：通过 FastAPI 路由走完整登录 → 计算 → 分派 → 交接单流程。"""
import io

import pytest
from fastapi.testclient import TestClient

from src.business.dispatch import FINE_SLOT_LIMIT
from src.business.profile import PROFILE
from src.config import settings
from src.main import app
from src.models.account import Account
from src.models.dataset import Dataset
from src.models.dispatch import DispatchAssignment
from src.models.run import Run
from src.constants.workflow import Stage
from src.utils.csv_data import render_csv
from src.utils.passwords import hash_password

client = TestClient(app)

PASSWORD = "Yangfan-demo-2026"


@pytest.fixture
def accounts():
    with settings.Session.begin() as db:
        for role in ("analyst", "reviewer", "viewer"):
            email = f"{role}@demo.local"
            if db.get(Account, email) is None:
                db.add(Account(email=email, role=role, password_hash=hash_password(PASSWORD)))


def token(role):
    resp = client.post("/api/auth/login", json={"email": f"{role}@demo.local", "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def auth(role):
    return {"Authorization": f"Bearer {token(role)}"}


def _csv_rows(rows):
    keys = [c["key"] for c in PROFILE["columns"]]
    return render_csv(rows, keys)


def _build_dataset_rows():
    """构造满足算法门槛（≥32 训练、≥8 留出、多个待压）的数据，含小垫面待压框。"""
    from src.business.demo import demo_rows

    rows = demo_rows()
    # 追加 45 个小垫面待压框（粗档不可分），覆盖细档争抢场景。
    for i in range(45):
        rows.append({
            "sample_id": f"SM{i:02d}", "split": "待压", "frame": f"薄纱框-{i % 9:02d}",
            "backing_grade": "薄衬", "coupon_load_g": 60 + (i % 5) * 10,
            "fabric_mm": 0.8, "surface_limit_kpa": 15.0,
            "pad_area_cm2": 1.0, "pad_count": 2, "slip_stop_kpa": None,
        })
    return rows


def test_full_dispatch_workflow_over_http(accounts):
    # 1. 分析员导入数据
    csv_text = _csv_rows(_build_dataset_rows())
    resp = client.post("/api/datasets", headers=auth("analyst"),
                       json={"name": "薄纱巡展小垫面批", "csv": csv_text})
    assert resp.status_code == 200, resp.text
    dataset_id = resp.json()["id"]

    # 2. 分析员提交计算单并直接置为成功（绕过 worker，写入算法结果）
    resp = client.post("/api/runs", headers=auth("analyst"),
                       json={"dataset_id": dataset_id, "label": "薄纱分派", "parameter": 0.8})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["id"]

    # 直接在库内运行算法并落结果，模拟 worker 完成。
    from src.business.algorithm import analyze

    with settings.Session() as db:
        dataset = db.get(Dataset, dataset_id)
        result = analyze(dataset.rows, 0.8)
    with settings.Session.begin() as db:
        run = db.get(Run, run_id)
        run.status = Stage.SUCCEEDED.value
        run.result = result
        run.finished_at = run.created_at

    pending_small = [f"SM{i:02d}" for i in range(45)]

    # 3. 观察员无分派权限
    resp = client.post(f"/api/runs/{run_id}/dispatch", headers=auth("viewer"),
                       json={"samples": pending_small[:5]})
    assert resp.status_code == 403

    # 4. 复核员分两批并发分派（模拟两个接样员）
    r1 = client.post(f"/api/runs/{run_id}/dispatch", headers=auth("reviewer"),
                     json={"samples": pending_small[:25]})
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"/api/runs/{run_id}/dispatch", headers=auth("reviewer"),
                     json={"samples": pending_small[20:]})
    assert r2.status_code == 201, r2.text

    # 5. 名额汇总：细档绝不超过 20
    resp = client.get(f"/api/runs/{run_id}/dispatch", headers=auth("reviewer"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["fine_slot_limit"] == FINE_SLOT_LIMIT
    assert body["summary"]["fine_used"] <= FINE_SLOT_LIMIT
    assert body["summary"]["total_count"] == 45

    # 每条交接数据都写明档位；非人工项带三段力与三段压强
    from src.business.dispatch import ideal_stage_pressures
    for item in body["assignments"]:
        assert item["gear"] in ("fine", "coarse", "manual")
        if item["gear"] == "manual":
            assert item["manual_reason"]
            assert item["staged_loads_n"] is None
        else:
            assert len(item["staged_loads_n"]) == 3
            assert len(item["staged_pressures_kpa"]) == 3
            # 三段压强相对理想比例偏差 ≤ 0.05 kPa
            ideal = ideal_stage_pressures(item["proposed_kpa"])
            for actual, target in zip(item["staged_pressures_kpa"], ideal):
                assert abs(actual - target) <= 0.05

    # 6. 重试完全相同的请求：幂等，名额不增加
    before = body["summary"]["fine_used"]
    again = client.post(f"/api/runs/{run_id}/dispatch", headers=auth("reviewer"),
                        json={"samples": pending_small[:25]})
    assert again.status_code == 201
    assert again.json()["summary"]["fine_used"] == before
    with settings.Session() as db:
        total = db.query(DispatchAssignment).filter(DispatchAssignment.run_id == run_id).count()
    assert total == 45

    # 7. 下载流式交接单 CSV，含档位/三段力/三段压强列
    resp = client.get(f"/api/runs/{run_id}/dispatch-handoff.csv", headers=auth("reviewer"))
    assert resp.status_code == 200
    text = resp.content.decode("utf-8-sig")
    assert "台架档位" in text
    assert "是否小垫面" in text
    assert "一段加载力 50%（N）" in text and "三段实际压强（kPa）" in text
    rows = list(io.StringIO(text))
    assert len(rows) - 1 == 45


def test_dispatch_requires_succeeded_run(accounts):
    # 构造一个 queued 状态的 run
    with settings.Session.begin() as db:
        run = Run(dataset_id="x" * 36, label="未完成", parameter=0.8,
                  actor="analyst@demo.local", status=Stage.QUEUED.value)
        db.add(run)
        db.flush()
        run_id = run.id
    resp = client.post(f"/api/runs/{run_id}/dispatch", headers=auth("reviewer"),
                       json={"samples": ["X1"]})
    assert resp.status_code == 409


def test_unknown_run_returns_404(accounts):
    resp = client.post(f"/api/runs/{'0' * 36}/dispatch", headers=auth("reviewer"),
                       json={"samples": ["X1"]})
    assert resp.status_code == 404
