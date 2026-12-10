import json
import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests


EASTMONEY_SOURCE = "东方财富 XAU/USD 现货"
SINA_SOURCE = "新浪 XAU/USD 现货"
SOURCE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SINA_HISTORY_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20gold=/GlobalFuturesService."
)
SINA_FX_URL = "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var%20fx=/NewForexService.getDayKLine"
FRANKFURTER_URL = "https://api.frankfurter.dev/v1"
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


def fetch_sina_daily_fx(start, end, *, get=requests.get):
    response = get(
        SINA_FX_URL,
        params={"symbol": "fx_susdcny", "num": 400},
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=8,
    )
    response.raise_for_status()
    data = json.loads(response.text.partition("var fx=(")[2].rpartition(");")[0])
    if not isinstance(data, str):
        raise ValueError("新浪历史汇率返回格式异常")
    return _valid_fx_rates(
        ((row[0], row[4]) for entry in data.split("|") if len(row := entry.split(",")) >= 5),
        start, end,
    )


def fetch_frankfurter_daily_fx(start, end, *, get=requests.get):
    response = get(
        f"{FRANKFURTER_URL}/{start.isoformat()}..{end.isoformat()}",
        params={"base": "USD", "symbols": "CNY"},
        timeout=8,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("base") != "USD" or not isinstance(data.get("rates"), dict):
        raise ValueError("Frankfurter 历史汇率返回格式异常")
    return _valid_fx_rates(
        ((day, row.get("CNY")) for day, row in data["rates"].items() if isinstance(row, dict)),
        start, end,
    )


def _valid_fx_rates(values, start, end):
    rates = {}
    for day, value in values:
        try:
            trading_date = date.fromisoformat(day)
            rate = float(value)
        except (TypeError, ValueError):
            continue
        if start <= trading_date <= end and math.isfinite(rate) and rate > 0:
            rates[trading_date.isoformat()] = rate
    return rates


def download_fx_history(now):
    today = now.astimezone(SOURCE_TIMEZONE).date()
    start, end = today - timedelta(days=365), today - timedelta(days=1)
    rates = {}
    for source, fetch in (
        ("新浪 USD/CNY", fetch_sina_daily_fx),
        ("Frankfurter USD/CNY", fetch_frankfurter_daily_fx),
    ):
        try:
            for day, rate in fetch(start, end).items():
                rates.setdefault(day, (day, rate, source))
        except (requests.RequestException, ValueError):
            continue
    if not rates:
        raise ValueError("没有获取到可用的历史美元兑人民币汇率")
    return sorted(rates.values())
