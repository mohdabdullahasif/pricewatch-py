# PriceWatch

Fault-tolerant web scraping and price-tracking pipeline with append-only history, selector-break detection, anomaly detection, forecasting, alerts, FastAPI, and Streamlit dashboard.

## Architecture

```
Scheduler -> Fetcher (retry, backoff, rate-limit, robots.txt, disk cache)
          -> Parser (CSS -> XPath -> JSON-LD fallback)
          -> Validator (Pydantic -> rejects table on failure)
          -> Storage (SQLAlchemy upsert + append-only price_history + checkpoints)
          -> Monitor (JSON logs, selector-break halt, circuit breaker, /health)
          -> Analytics (rolling z-score + IsolationForest, Holt-Winters forecast, TF-IDF matching)
          -> Delivery (Telegram/SMTP alerts, FastAPI read-only API, Streamlit dashboard)
```

## Reliability and Handled Failure Modes

| Failure Mode | Handling |
|---|---|
| Network timeouts, 429, 5xx | Exponential backoff with jitter (`tenacity`), honoring `Retry-After`; non-retryable 4xx fail fast |
| Rate limits & politeness | Per-domain rate limiter (`rate_limit_rps`) and `robots.txt` enforcement |
| Malformed HTML or bad prices | Pydantic validation routes invalid records to `rejects` table without halting valid items |
| Site layout changes | `detect_selector_break()` halts site and fires alert if parse rate drops below threshold/baseline |
| Mid-run crashes | Checkpoints saved every N pages; `pricewatch resume <run_id>` continues from saved frontier |
| Repeated / duplicate runs | Unique `(site_id, external_id)` upsert and append-only `price_history` only on price/stock change |

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Usage

```bash
# Run configured scrapers
pricewatch run

# Resume an interrupted run
pricewatch resume <run_id> --site books

# Check health and recent runs
pricewatch status

# Start FastAPI read-only server
pricewatch serve --port 8000

# Start Streamlit dashboard
streamlit run src/pricewatch/dashboard.py

# Run ML anomaly & forecast backtest evaluation
pricewatch evaluate

# Export stored products
pricewatch export --output products.csv --format csv
```

## Docker

```bash
docker compose up --build
```

## Tests and Quality Checks

```bash
ruff check src/ tests/
mypy src/
pytest tests/ -v
```

## License

MIT © 2026 mohdabdullahasif
