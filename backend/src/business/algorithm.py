from .fitting import PressureModel
from .grades import partition
from .press_sheet import press_sheet, recommend


def analyze(rows, parameter):
    training, holdout, candidates = partition(rows)
    model = PressureModel(training)
    metrics = model.evaluate(holdout)
    output = [
        recommend(row, None if (gap := model.outside(row)) else model.predict(row), gap, parameter)
        for row in candidates
    ]
    sheet = press_sheet(output)
    return {
        "summary": f"{len(output)} 个待压展框，{len(sheet['bench_setup'])} 个可排台架预压。",
        "rows": sheet["rows"], "metrics": metrics,
        "notes": [
            "累计标记仅应用于固定四级背衬，训练或留出缺档需要补测。",
            "试片停滑压强加预留值后向上取至 0.1 kPa，再核对压痕限值。",
            "力值用于样框台架，按垫片有效接触面积计算，展件装框由人工复验。",
        ],
    }
