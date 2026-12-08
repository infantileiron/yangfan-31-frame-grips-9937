from fastapi import APIRouter, Depends

from src.business.profile import PROFILE
from src.controllers import workspace
from src.routes.dependencies import analyst, current_account, reviewer
from src.schemas.requests import DispatchRequest, Import, ReviewRequest, RunRequest
from src.services import audit, datasets, dispatch, exports, reviews, runs

router = APIRouter(dependencies=[Depends(current_account)])


@router.get("/profile")
def profile():
    return PROFILE


@router.get("/datasets")
def list_datasets():
    return datasets.list_datasets()


@router.post("/datasets")
def import_dataset(body: Import, account=Depends(analyst)):
    return datasets.ingest(body.name, body.csv, account.email)


router.add_api_route("/datasets/{dataset_id}", workspace.dataset_details, methods=["GET"])
router.add_api_route("/datasets/{dataset_id}/csv", workspace.dataset_csv, methods=["GET"])


@router.get("/runs")
def list_runs():
    return runs.list_runs()


@router.post("/runs", status_code=202)
def queue_run(body: RunRequest, account=Depends(analyst)):
    return runs.submit(body, account.email)


router.add_api_route("/runs/{run_id}", workspace.run_details, methods=["GET"])
router.add_api_route("/runs/{run_id}/csv", exports.download, methods=["GET"])
router.add_api_route("/runs/{run_id}/handoff.csv", exports.signed_download, methods=["GET"])


@router.post("/runs/{run_id}/review", status_code=201)
def review_run(run_id: str, body: ReviewRequest, account=Depends(reviewer)):
    return reviews.sign(run_id, body, account.email)


@router.post("/runs/{run_id}/dispatch", status_code=201, summary="并发分派细档/粗档台架名额")
def dispatch_run(run_id: str, body: DispatchRequest, account=Depends(reviewer)):
    assignments, summary = dispatch.dispatch(run_id, body.samples, account.email)
    return {"run_id": run_id, "summary": summary, "assignments": assignments}


@router.get("/runs/{run_id}/dispatch", summary="读取台架分派交接数据与细档名额占用")
def get_dispatch(run_id: str):
    return dispatch.list_assignments(run_id)


router.add_api_route("/runs/{run_id}/dispatch-handoff.csv", exports.dispatch_handoff, methods=["GET"])

router.add_api_route("/reviews", reviews.list_reviews, methods=["GET"])
router.add_api_route("/audit", audit.recent, methods=["GET"])
