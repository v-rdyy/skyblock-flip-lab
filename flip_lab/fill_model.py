"""Fit a binary full-fill baseline after real manual trial labels exist."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path

from .ledger import FEATURES, canonical, full_fill_label, read_events, verify


def feature_vector(book: dict, side: str, quantity: int, limit_millis: int) -> list[float]:
    if side not in {"buy", "sell"} or quantity <= 0 or limit_millis <= 0:
        raise ValueError("choose a valid order side and positive quantity")
    bid, ask = book["bids"][0], book["asks"][0]
    bid_depth, ask_depth = bid["quantity"], ask["quantity"]
    spread = 20_000 * (ask["price_millis"] - bid["price_millis"]) / (
        ask["price_millis"] + bid["price_millis"]
    )
    imbalance = (bid_depth - ask_depth) / (bid_depth + ask_depth)
    touch_depth = bid_depth if side == "buy" else ask_depth
    touch_price = bid["price_millis"] if side == "buy" else ask["price_millis"]
    signed_distance = limit_millis - touch_price if side == "buy" else touch_price - limit_millis
    aggressiveness = 10_000 * signed_distance / touch_price
    return [float(side == "buy"), spread, imbalance, math.log1p(quantity / touch_depth), aggressiveness]


def fit(path: Path, cutoff_ms: int) -> dict:
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    ledger = verify(path)
    trials: dict[str, list[dict]] = defaultdict(list)
    for row in read_events(path):
        if row["recorded_ms"] < cutoff_ms:
            trials[row["trial_id"]].append(json.loads(row["payload"]))

    features, labels = [], []
    for events in trials.values():
        forecast = events[0]["data"]
        if forecast["provenance"] != "manual_trial" or "features" not in forecast:
            continue
        label = full_fill_label([event["data"] for event in events[1:]], forecast["quantity"])
        if label is not None:
            features.append(forecast["features"])
            labels.append(label)
    if len(set(labels)) < 2:
        raise ValueError(
            "Training requires real, observable full-fill and non-fill labels before the cutoff "
            f"({len(labels)} usable trials found)"
        )
    scaler = StandardScaler()
    scaled = scaler.fit_transform(features)
    model = LogisticRegression(random_state=42).fit(scaled, labels)
    report = {
        "feature_names": list(FEATURES),
        "training_cutoff_ms": cutoff_ms,
        "training_orders": len(labels),
        "filled_orders": sum(labels),
        "baseline_probability": (sum(labels) + 1) / (len(labels) + 2),
        "ledger_head_at_fit": ledger["head"],
        "mean": scaler.mean_.tolist(),
        "scale": scaler.scale_.tolist(),
        "coefficients": model.coef_[0].tolist(),
        "intercept": float(model.intercept_[0]),
    }
    report["model_id"] = "logistic-" + hashlib.sha256(canonical(report).encode()).hexdigest()[:16]
    return report


def probability(model: dict, features: list[float]) -> float:
    if tuple(model["feature_names"]) != FEATURES:
        raise ValueError("saved model uses a different feature definition")
    values = zip(features, model["mean"], model["scale"], model["coefficients"], strict=True)
    logit = model["intercept"] + sum(((x - mean) / scale) * weight for x, mean, scale, weight in values)
    if logit >= 0:
        return 1 / (1 + math.exp(-logit))
    ratio = math.exp(logit)
    return ratio / (1 + ratio)
