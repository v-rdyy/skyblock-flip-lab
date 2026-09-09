import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from modeling.metrics import (
    accuracy_score,
    classification_metrics,
    macro_f1_score,
    multiclass_log_loss,
)


def test_perfect_classification_metrics():
    actual = [0, 1, 2]
    probabilities = [[0.9, 0.05, 0.05], [0.05, 0.9, 0.05], [0.05, 0.05, 0.9]]

    metrics = classification_metrics(actual, probabilities)

    assert metrics["accuracy"] == 1.0
    assert metrics["macro_f1"] == 1.0
    assert metrics["log_loss"] == pytest.approx(-__import__("math").log(0.9))


def test_metric_lengths_must_match():
    with pytest.raises(ValueError, match="lengths differ"):
        accuracy_score([0], [])
    with pytest.raises(ValueError, match="lengths differ"):
        macro_f1_score([0], [])
    with pytest.raises(ValueError, match="lengths differ"):
        multiclass_log_loss([0], [])

