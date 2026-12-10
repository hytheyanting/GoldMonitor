import json
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests


EASTMONEY_SOURCE = "东方财富 XAU/USD 现货"
SINA_SOURCE = "新浪 XAU/USD 现货"
SOURCE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SINA_HISTORY_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20gold=/GlobalFuturesService."
)
SOURCE_TIMEZONE = ZoneInfo("Asia/Shanghai")
PERIODS = {"5m": (5, 7, 2400), "1d": (101, 365, 370)}


def fetch_history(period, now, *, get=requests.get):
    interval, lookback_days, limit = PERIODS[period]
    source_now = now.astimezone(SOURCE_TIMEZONE)
    start = source_now.date() - timedelta(days=lookback_days)
    response = get(SOURCE_URL, params={
        "secid": "122.XAU",
        "klt": interval,
        "fqt": 0,
        "lmt": limit,
        "beg": start.strftime("%Y%m%d"),
        "end": "20500101",
        "fields1": "f1,f2,f3",
        "fields2": "f51,f52,f53,f54,f55",
    }, timeout=8)
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if (
        not isinstance(data, dict)
        or payload.get("rc") != 0
        or data.get("code") != "XAU"
        or data.get("market") != 122
        or not isinstance(data.get("klines"), list)
    ):
        raise ValueError("黄金历史行情返回格式异常")

    rows = []
    for line in data["klines"]:
        if not isinstance(line, str):
            continue
        try:
            date, _open, close, *_unused = line.split(",")
            timestamp = datetime.fromisoformat(date).replace(tzinfo=SOURCE_TIMEZONE)
            close = float(close)
        except ValueError:
            continue
        if timestamp.date() < start or not math.isfinite(close) or close <= 0:
            continue
        if period == "1d":
            if timestamp.date() < source_now.date():
                rows.append((timestamp.date().isoformat() + "T00:00:00", close))
        elif timestamp <= source_now:
            rows.append((timestamp.isoformat(timespec="seconds"), close))
    if not rows:
        raise ValueError("黄金历史行情没有返回可用的已完成报价")
    return rows


def fetch_sina_history(period, now, *, get=requests.get):
    method = "getGlobalFuturesDailyKLine" if period == "1d" else "getGlobalFuturesMinLine"
    response = get(
        SINA_HISTORY_URL + method,
        params={"symbol": "XAU"},
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=8,
    )
    response.raise_for_status()
    data = json.loads(response.text.partition("var gold=(")[2].rpartition(");")[0])
    source_now = now.astimezone(SOURCE_TIMEZONE)
    rows = []
    if period == "1d" and isinstance(data, list):
        start = source_now.date() - timedelta(days=365)
        for bar in data:
            try:
                day = datetime.fromisoformat(bar["date"]).date()
                close = float(bar["close"])
            except (KeyError, ValueError, TypeError):
                continue
            if start <= day < source_now.date() and math.isfinite(close) and close > 0:
                rows.append((day.isoformat() + "T00:00:00", close))
    elif period == "5m" and isinstance(data, dict):
        for quote in data.get("minLine_1d") or []:
            try:
                minute = datetime.fromisoformat(quote[-1]).replace(tzinfo=SOURCE_TIMEZONE)
                close = float(quote[1])
            except (IndexError, ValueError, TypeError):
                continue
            end = minute + timedelta(minutes=1)
            if end.minute % 5 == 0 and end <= source_now and math.isfinite(close) and close > 0:
                rows.append((end.isoformat(timespec="seconds"), close))
    if not rows:
        raise ValueError("新浪历史行情没有返回可用的已完成报价")
    return rows


def download_history(period, now):
    providers = (
        [(SINA_SOURCE, fetch_sina_history), (EASTMONEY_SOURCE, fetch_history)] if period == "1d"
        else [(EASTMONEY_SOURCE, fetch_history), (SINA_SOURCE, fetch_sina_history)]
    )
    source, fetch = providers[0]
    try:
        return source, fetch(period, now)
    except (requests.RequestException, ValueError):
        source, fetch = providers[1]
        return source, fetch(period, now)
