from fastapi import APIRouter, HTTPException

from src.config.settings import Session
from src.constants.workflow import Stage
from src.services.runs import require

from .press_sheet import press_sheet

router = APIRouter()


@router.get("/domain/frame-press-sheet/{run_id}", summary="读取样框三段加载表和需补试片的展框")
def read_press_sheet(run_id: str):
    with Session() as db:
        run = require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能生成台架预压表。")
        return {"run_id": run.id, **press_sheet(run.result["rows"])}
