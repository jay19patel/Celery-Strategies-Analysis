"""Offline strategy discovery: regimes, a bounded parameter search, an anti-overfitting gate and a
supervisor that stages what passed. It only reads data and writes a report: it holds no broker, no
settings and no engine, so nothing it finds trades until a person switches that strategy on.

    cd backend && ../.venv/bin/python -m app.discovery.run --data-dir "<Binance CSVs>"
"""
