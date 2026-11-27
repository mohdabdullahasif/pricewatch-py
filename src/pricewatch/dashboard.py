"""Streamlit dashboard for PriceWatch."""
from __future__ import annotations

import os

import pandas as pd
import streamlit as st

from pricewatch.analytics import detect_price_anomalies, forecast_prices
from pricewatch.monitor import build_health_report
from pricewatch.storage import StorageRepository

st.set_page_config(page_title="PriceWatch", layout="wide")

db_url = os.environ.get("DATABASE_URL", "sqlite:///pricewatch.db")
repo = StorageRepository(db_url)
repo.create_tables()

st.title("PriceWatch")

health = build_health_report(repo)
runs = repo.list_runs(limit=20)
products = repo.list_products(limit=200)
rejects = repo.list_rejects(limit=50)

c1, c2, c3, c4 = st.columns(4)
c1.metric("System Status", str(health.get("status", "unknown")).upper())
c2.metric("Tracked Products", len(products))
c3.metric("Recent Runs", len(runs))
c4.metric("Recent Rejects", len(rejects))

tab_products, tab_runs, tab_rejects = st.tabs(["Products & History", "Runs", "Rejects"])

with tab_products:
    search = st.text_input("Filter by title", "")
    filtered = repo.list_products(limit=200, search=search or None)
    if not filtered:
        st.info("No products stored yet. Run `pricewatch run` to scrape data.")
    else:
        df = pd.DataFrame(filtered)
        st.dataframe(
            df[["id", "title", "price", "currency", "in_stock", "rating", "last_seen"]],
            use_container_width=True,
            hide_index=True,
        )

        options = {f"{p['id']}: {p['title']}": int(p["id"]) for p in filtered}
        selected_label = st.selectbox("Inspect product history", list(options.keys()))
        if selected_label:
            pid = options[selected_label]
            hist = repo.get_product_history(pid)
            if hist:
                hdf = pd.DataFrame(hist)
                hdf["scraped_at"] = pd.to_datetime(hdf["scraped_at"])
                st.line_chart(hdf.set_index("scraped_at")["price"])
                prices = [float(h["price"]) for h in hist]
                anomalies = detect_price_anomalies(prices)
                fc = forecast_prices(prices, horizon=7)
                m1, m2 = st.columns(2)
                m1.metric("Signal", str(fc.get("signal", "buy")).upper())
                m2.metric("Anomalies Detected", len(anomalies))

with tab_runs:
    if not runs:
        st.info("No runs recorded.")
    else:
        st.dataframe(pd.DataFrame(runs), use_container_width=True, hide_index=True)

with tab_rejects:
    if not rejects:
        st.info("No rejected records.")
    else:
        st.dataframe(pd.DataFrame(rejects), use_container_width=True, hide_index=True)
