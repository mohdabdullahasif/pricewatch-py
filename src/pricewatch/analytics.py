"""Price analytics: anomaly detection, forecasting, cross-site matching, and backtesting."""
from __future__ import annotations

import warnings
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import precision_recall_fscore_support
from sklearn.metrics.pairwise import cosine_similarity
from statsmodels.tsa.holtwinters import ExponentialSmoothing


def detect_price_anomalies(
    prices: list[float],
    z_threshold: float = 2.5,
    parse_error_drop_pct: float = 80.0,
) -> list[dict[str, Any]]:
    """Flag price anomalies using rolling median + z-score and Isolation Forest."""
    if len(prices) < 5:
        return []

    arr = np.array(prices, dtype=float)
    anomalies: list[dict[str, Any]] = []

    # Isolation Forest ML anomaly detection
    iso = IsolationForest(contamination=0.1, random_state=42)
    iso_preds = iso.fit_predict(arr.reshape(-1, 1))

    for i in range(3, len(arr)):
        window = arr[max(0, i - 7) : i]
        med = float(np.median(window))
        std = float(np.std(window))
        z = abs(arr[i] - med) / std if std > 1e-6 else 0.0
        drop_pct = ((med - arr[i]) / med * 100.0) if med > 0 else 0.0

        is_stat_anomaly = z >= z_threshold or drop_pct >= 25.0
        is_ml_anomaly = iso_preds[i] == -1

        if is_stat_anomaly or is_ml_anomaly:
            kind = "likely_parse_error" if drop_pct >= parse_error_drop_pct else "price_anomaly"
            anomalies.append(
                {
                    "index": i,
                    "price": float(arr[i]),
                    "rolling_median": med,
                    "z_score": round(z, 2),
                    "drop_pct": round(drop_pct, 2),
                    "kind": kind,
                }
            )
    return anomalies


def forecast_prices(
    prices: list[float], horizon: int = 7
) -> dict[str, Any]:
    """Forecast next *horizon* prices with confidence interval and buy/wait signal."""
    if len(prices) < 4:
        last = float(prices[-1]) if prices else 0.0
        return {
            "forecast": [last] * horizon,
            "lower": [last] * horizon,
            "upper": [last] * horizon,
            "signal": "buy",
            "reason": "Insufficient history for forecast",
        }

    arr = np.array(prices, dtype=float)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ExponentialSmoothing(arr, trend="add", damped_trend=True).fit()
        preds = np.maximum(0.01, model.forecast(horizon))
        resid_std = float(np.std(arr - model.fittedvalues)) if len(arr) > 2 else 0.0

    lower = np.maximum(0.01, preds - 1.96 * resid_std)
    upper = preds + 1.96 * resid_std

    current = float(arr[-1])
    mean_future = float(np.mean(preds))
    percentile = float(np.mean(arr <= current) * 100.0)
    signal = "wait" if mean_future < current * 0.97 else "buy"

    return {
        "forecast": [round(float(x), 2) for x in preds],
        "lower": [round(float(x), 2) for x in lower],
        "upper": [round(float(x), 2) for x in upper],
        "current_price": current,
        "current_percentile": round(percentile, 1),
        "signal": signal,
    }


def match_products_across_sites(
    products: list[dict[str, Any]], threshold: float = 0.75
) -> list[tuple[int, int, float]]:
    """Find cross-site duplicate products using TF-IDF cosine similarity."""
    if len(products) < 2:
        return []

    titles = [str(p["title"]) for p in products]
    vec = TfidfVectorizer(ngram_range=(1, 2), stop_words="english")
    mat = vec.fit_transform(titles)
    sim_matrix = cosine_similarity(mat)

    matches: list[tuple[int, int, float]] = []
    for i in range(len(products)):
        for j in range(i + 1, len(products)):
            if products[i].get("site_id") == products[j].get("site_id"):
                continue
            sim = float(sim_matrix[i, j])
            if sim >= threshold:
                matches.append((int(products[i]["id"]), int(products[j]["id"]), round(sim, 4)))
    return matches


def backtest_forecast(
    prices: list[float], test_size: int = 7
) -> dict[str, float]:
    """Hold out the last *test_size* points and compare MAE/MAPE vs naive baseline."""
    if len(prices) <= test_size + 4:
        raise ValueError("Series too short for backtesting")

    train = prices[:-test_size]
    test = np.array(prices[-test_size:], dtype=float)

    fc = forecast_prices(train, horizon=test_size)["forecast"]
    preds = np.array(fc, dtype=float)
    naive = np.full(test_size, float(train[-1]))

    mae_model = float(np.mean(np.abs(test - preds)))
    mae_naive = float(np.mean(np.abs(test - naive)))
    mape_model = float(np.mean(np.abs((test - preds) / np.maximum(test, 1e-6))) * 100.0)
    mape_naive = float(np.mean(np.abs((test - naive) / np.maximum(test, 1e-6))) * 100.0)

    return {
        "mae_model": round(mae_model, 4),
        "mae_naive": round(mae_naive, 4),
        "mape_model_pct": round(mape_model, 2),
        "mape_naive_pct": round(mape_naive, 2),
    }


def evaluate_anomaly_detector(seed: int = 42) -> dict[str, float]:
    """Measure precision/recall/F1 on a synthetic series with injected anomalies."""
    rng = np.random.default_rng(seed)
    series = (50.0 + rng.normal(0.0, 0.8, size=60)).tolist()
    injected_indices = {20, 35, 50}
    series[20] = 5.0   # 90% fake drop (parse error)
    series[35] = 30.0  # 40% price drop
    series[50] = 85.0  # spike anomaly

    detected = {a["index"] for a in detect_price_anomalies(series)}
    y_true = [1 if i in injected_indices else 0 for i in range(len(series))]
    y_pred = [1 if i in detected else 0 for i in range(len(series))]
    prec, rec, f1, _ = precision_recall_fscore_support(
        y_true, y_pred, average="binary", zero_division=0
    )
    return {
        "precision": round(float(prec), 4),
        "recall": round(float(rec), 4),
        "f1": round(float(f1), 4),
    }
