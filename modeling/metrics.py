"""Dependency-light multiclass metrics used for model artifacts and tests."""

from __future__ import annotations

import math
from typing import Sequence


def accuracy_score(actual: Sequence[int], predicted: Sequence[int]) -> float:
    if len(actual) != len(predicted):
        raise ValueError("actual and predicted lengths differ")
    if not actual:
        return 0.0
    return sum(a == p for a, p in zip(actual, predicted)) / len(actual)


def macro_f1_score(
    actual: Sequence[int],
    predicted: Sequence[int],
    classes: Sequence[int] = (0, 1, 2),
) -> float:
    if len(actual) != len(predicted):
        raise ValueError("actual and predicted lengths differ")
    scores = []
    for class_id in classes:
        true_positive = sum(a == class_id and p == class_id for a, p in zip(actual, predicted))
        false_positive = sum(a != class_id and p == class_id for a, p in zip(actual, predicted))
        false_negative = sum(a == class_id and p != class_id for a, p in zip(actual, predicted))
        denominator = 2 * true_positive + false_positive + false_negative
        scores.append((2 * true_positive / denominator) if denominator else 0.0)
    return sum(scores) / len(scores) if scores else 0.0


def multiclass_log_loss(actual: Sequence[int], probabilities: Sequence[Sequence[float]]) -> float:
    if len(actual) != len(probabilities):
        raise ValueError("actual and probability lengths differ")
    if not actual:
        return 0.0
    epsilon = 1e-15
    total = 0.0
    for label, row in zip(actual, probabilities):
        if label < 0 or label >= len(row):
            raise ValueError(f"class {label} is outside probability vector")
        probability = min(max(float(row[label]), epsilon), 1.0 - epsilon)
        total -= math.log(probability)
    return total / len(actual)


def classification_metrics(
    actual: Sequence[int],
    probabilities: Sequence[Sequence[float]],
) -> dict[str, float]:
    predicted = [max(range(len(row)), key=lambda idx: row[idx]) for row in probabilities]
    return {
        "accuracy": accuracy_score(actual, predicted),
        "macro_f1": macro_f1_score(actual, predicted),
        "log_loss": multiclass_log_loss(actual, probabilities),
    }
