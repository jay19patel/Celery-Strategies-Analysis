"""Bars for a search: Binance CSVs of Master Backtester (`DateTime` with an offset, OHLCV), folded
to the strategy's interval, or the bars this database stores. A bar is returned only once its
bucket has closed (`resample.fold`)."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any

from app.market import resample

SOURCES = ("4h", "1h", "15m", "5m")  # coarsest first: the least data that still folds to the interval
PREFIX = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "XAUT": "PAXGUSDT"}  # PAXG is gold, as XAUT is


def load(data_dir: Path, underlying: str, interval: str) -> list[dict[str, Any]]:
    want = resample.seconds(interval)
    source = next((s for s in SOURCES if want % resample.seconds(s) == 0 and resample.seconds(s) <= want), None)
    files = sorted(data_dir.glob(f"{PREFIX[underlying]}_{source}_*.csv")) if source else []
    if not files:
        raise FileNotFoundError(f"no {PREFIX[underlying]} {interval} data in {data_dir}")
    with files[0].open() as f:
        rows = [
            {"time": int(datetime.fromisoformat(r["DateTime"]).timestamp()), "open": float(r["Open"]), "high": float(r["High"]),
             "low": float(r["Low"]), "close": float(r["Close"]), "volume": float(r["Volume"])}
            for r in csv.DictReader(f)
        ]
    rows.sort(key=lambda r: r["time"])
    return resample.fold(rows, source, interval) if source != interval else rows
