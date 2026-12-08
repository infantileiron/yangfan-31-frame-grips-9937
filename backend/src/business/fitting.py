from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .grades import GRADES, RANGES, cumulative


class PressureModel:
    def __init__(self, training):
        self.bounds = {
            field: (min(row[field] for row in training), max(row[field] for row in training))
            for field in RANGES
        }
        self.model = fit(training, ordinal=False)
        self.baseline = fit(training, ordinal=True)

    def outside(self, row):
        return "、".join(
            label for field, label in RANGES.items()
            if not self.bounds[field][0] <= row[field] <= self.bounds[field][1]
        )

    def predict(self, row):
        return max(0, float(self.model.predict([features(row)])[0]))

    def evaluate(self, holdout):
        seen = [row for row in holdout if not self.outside(row)]
        if len(seen) < 8:
            raise ValueError("至少需要 8 条载荷和厚度均落在训练范围内的留出试样。")
        truth = [row["slip_stop_kpa"] for row in seen]
        ordinary = self.baseline.predict([features(row, ordinal=True) for row in seen])
        cumulative_predictions = [self.predict(row) for row in seen]
        return [
            {"label": "等间距整数基线留出 MAE（kPa）", "value": round(mean_absolute_error(truth, ordinary), 3)},
            {"label": "累计对比留出 MAE（kPa）", "value": round(mean_absolute_error(truth, cumulative_predictions), 3)},
            {"label": "纳入留出的试样", "value": len(seen)},
        ]


def features(row, ordinal=False):
    grade = row["backing_grade"]
    encoded = [GRADES.index(grade)] if ordinal else cumulative(grade)
    return [row[field] for field in RANGES] + encoded


def fit(training, ordinal):
    model = make_pipeline(StandardScaler(), Ridge(alpha=0.25))
    return model.fit(
        [features(row, ordinal=ordinal) for row in training],
        [row["slip_stop_kpa"] for row in training],
    )
