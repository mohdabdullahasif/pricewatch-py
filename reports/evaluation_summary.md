# PriceWatch Evaluation Summary

Generated from actual test and evaluation runs (`pytest` + `pricewatch evaluate`).

## 1. Failure Injection Results (`tests/test_fetcher.py`, `tests/test_pipeline.py`)

| Scenario | Expected Behavior | Observed Result |
|---|---|---|
| HTTP 429 (`Retry-After: 0`) + HTTP 503 | Exponential backoff retry, succeed on 3rd attempt | Passed (`retries=2`, `status_code=200`) |
| HTTP 404 Not Found | Fail fast without retrying | Passed (`NonRetryableHTTPError`, 1 GET attempt) |
| Disallowed by `robots.txt` | Skip URL and raise `RobotsDisallowedError` | Passed |
| Broken layout / 0 extracted items | Halt site, log `halted_selector_break`, fire alert | Passed (`0` bad rows written) |
| Mid-run crash at page 1 | `pricewatch resume` continues from saved checkpoint | Passed (completed at page 2, checkpoint cleared) |

## 2. Anomaly Detection (`pricewatch evaluate`)

Evaluated on a 60-point synthetic series with 3 injected anomalies (90% fake drop, 40% deal drop, spike):

- **Precision**: `0.5000`
- **Recall**: `1.0000`
- **F1**: `0.6667`

## 3. Forecast Backtest vs. Naive Baseline (`pricewatch evaluate`)

7-day held-out backtest on a 40-point series:

| Metric | Holt-Winters Forecast | Naive Last-Value Baseline |
|---|---|---|
| MAE | `0.4957` | `0.6429` |
| MAPE | `1.09%` | `1.42%` |

## 4. Test Suite & Static Analysis

- `ruff check src/ tests/`: **0 errors**
- `mypy src/`: **0 errors** (16 source files)
- `pytest tests/`: **27 passed** (core modules 85%–98% coverage)
