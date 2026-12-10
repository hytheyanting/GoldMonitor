from datetime import datetime

from goldmonitor.price_history import PriceHistoryStore


def test_backfill_imports_completed_spot_bars_only():
    from goldmonitor.price_history_backfill import fetch_history

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"rc": 0, "data": {"code": "XAU", "market": 122, "klines": [
                "2026-12-10 09:00,3800,3810,3820,3790",
                "2026-12-10 09:05,3810,3820,3830,3800",
            ]}}

    def get(url, *, params, **kwargs):
        assert params["secid"] == "122.XAU"
        assert params["klt"] == 5
        return Response()

    rows = fetch_history("5m", datetime.fromisoformat("2026-12-10T09:03:00+08:00"), get=get)
    assert rows == [("2026-12-10T09:00:00+08:00", 3810)]


def test_intraday_backfill_uses_sina_if_eastmoney_is_unavailable(monkeypatch):
    import requests

    from goldmonitor import price_history_backfill as history

    class Response:
        text = ('var gold=({"minLine_1d":['
                '["08:54","3800","0","0","3800","2026-12-10 08:54:00"],'
                '["08:59","3810","0","0","3810","2026-12-10 08:59:00"]'
                ']});')

        def raise_for_status(self):
            pass

    def unavailable(*args, **kwargs):
        raise requests.ConnectionError("temporary outage")

    fetch_sina = history.fetch_sina_history

    def sina(period, now):
        return fetch_sina(period, now, get=lambda *args, **kwargs: Response())

    monkeypatch.setattr(history, "fetch_history", unavailable)
    monkeypatch.setattr(history, "fetch_sina_history", sina)
    source, rows = history.download_history("5m", datetime.fromisoformat("2026-12-10T08:59:00+08:00"))
    assert source == history.SINA_SOURCE
    assert rows == [("2026-12-10T08:55:00+08:00", 3800)]


def test_chart_merges_backfill_without_replacing_live_samples(tmp_path):
    store = PriceHistoryStore(tmp_path / "prices.json")
    store.upsert_points([{
        "timestamp": "2026-12-10T08:59:30", "usd": 3805, "rmb": 810, "rate": 6.67
    }])
    store.save_backfill("5m", [
        ("2026-12-10T08:55:00", 3800),
        ("2026-12-10T09:00:00", 3810),
        ("2026-12-10T09:05:00", 3820),
    ], source="东方财富 XAU/USD 现货")
    store.save_backfill("1d", [("2025-12-11T00:00:00", 4200)], source="新浪 XAU/USD 现货")
    store.save_backfill("1d", [("2025-12-11T00:00:00", 4300)], source="东方财富 XAU/USD 现货")

    now = datetime(2026, 12, 10, 9, 10)
    chart = store.build_state([], minutes=60, limit=360, chart=True, now=now)
    assert [p["usd"] for p in chart["items"]] == [3800, 3805, 3820]
    assert chart["items"][1]["rmb"] == 810
    assert chart["items"][0]["rmb"] is None
    assert chart["backfill"]["count"] == 2

    year = store.build_state([], minutes=365 * 1440, limit=366, chart=True, now=now)
    assert [p["usd"] for p in year["items"]] == [4200, 3805]
    assert [p["usd"] for p in store.load_from_db()] == [3805]
    assert [p["usd"] for p in store.build_state([], minutes=60)["items"]] == [3805]


def test_chart_socket_exposes_the_external_price_source(monkeypatch, tmp_path):
    import app

    monkeypatch.setattr(app, "PRICE_HISTORY_PATH", str(tmp_path / "prices.json"))
    app._price_history_store().save_backfill("1d", [
        (datetime.now().strftime("%Y-%m-%dT00:00:00"), 4000)
    ], source="东方财富 XAU/USD 现货")
    client = app.socketio.test_client(app.app, auth={"token": app.SOCKET_ACCESS_TOKEN})
    try:
        client.get_received()
        client.emit("get_price_history", {"scope": "chart", "period": "1y", "minutes": 525600, "limit": 366})
        state = next(event["args"][0] for event in client.get_received()
                     if event["name"] == "price_history_updated")
        assert state["resolution"] == "1d"
        assert state["backfill"]["source"] == "东方财富 XAU/USD 现货"
        assert state["backfill"]["count"] == 1
        assert state["items"][0]["usd"] == 4000
    finally:
        client.disconnect()


def test_annual_rmb_backfill_uses_only_same_day_fx(tmp_path):
    store = PriceHistoryStore(tmp_path / "prices.json")
    store.save_backfill("1d", [
        ("2025-12-11T00:00:00", 4200),
        ("2025-12-12T00:00:00", 4250),
    ], source="新浪 XAU/USD 现货")
    store.save_backfill_fx([("2025-12-11", 7.05, "新浪 USD/CNY")])
    chart = store.build_state(
        [], minutes=525600, limit=366, chart=True, now=datetime(2026, 12, 10, 9, 0)
    )
    assert [p["rmb"] for p in chart["items"]] == [round(4200 * 7.05 / 31.1035, 2), None]
    assert chart["items"][0]["rate"] == 7.05
    assert chart["backfill"]["fx_source"] == "新浪 USD/CNY"
    assert chart["backfill"]["rmb_count"] == 1
    assert store.load_from_db() == []
