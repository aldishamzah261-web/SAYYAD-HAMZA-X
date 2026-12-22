
"""
SAYYAD HAMZA X - BYBIT DATA FEED
Public market data only. No trading permissions.
"""

import requests
import time

from whale_engine import WhaleEngine

BASE = "https://api.bybit.com"
TIMEOUT = 12
MAX_SYMBOLS = 8

session = requests.Session()
session.headers.update({"User-Agent": "SAYYAD-HAMZA-X/2.0"})

engine = WhaleEngine()


def api(path, params):
    try:
        response = session.get(
            BASE + path,
            params=params,
            timeout=TIMEOUT
        )
        response.raise_for_status()
        data = response.json()

        if data.get("retCode") != 0:
            return None

        return data.get("result", {})

    except Exception as error:
        print("BYBIT API ERROR:", error)
        return None


def get_symbols():
    data = api(
        "/v5/market/tickers",
        {"category": "linear"}
    )

    if not data:
        return []

    markets = []

    for item in data.get("list", []):
        symbol = item.get("symbol", "")

        if not symbol.endswith("USDT"):
            continue

        try:
            turnover = float(item["turnover24h"])
            price = float(item["lastPrice"])

            if turnover > 0 and price > 0:
                markets.append({
                    "symbol": symbol,
                    "price": price,
                    "turnover": turnover
                })
        except (ValueError, KeyError):
            continue

    markets.sort(
        key=lambda x: x["turnover"],
        reverse=True
    )

    return markets[:MAX_SYMBOLS]


def get_trades(symbol):
    data = api(
        "/v5/market/recent-trade",
        {
            "category": "linear",
            "symbol": symbol,
            "limit": 100
        }
    )

    if not data:
        return []

    trades = []

    for item in data.get("list", []):
        try:
            trades.append({
                "price": float(item["price"]),
                "amount": float(item["size"]),
                "side": item["side"].lower()
            })
        except (ValueError, KeyError):
            continue

    return trades


def get_orderbook(symbol):
    data = api(
        "/v5/market/orderbook",
        {
            "category": "linear",
            "symbol": symbol,
            "limit": 50
        }
    )

    if not data:
        return {}

    return {
        "bids": data.get("b", []),
        "asks": data.get("a", [])
    }


def get_oi_change(symbol):
    data = api(
        "/v5/market/open-interest",
        {
            "category": "linear",
            "symbol": symbol,
            "intervalTime": "15min",
            "limit": 2
        }
    )

    if not data:
        return None

    records = data.get("list", [])

    if len(records) < 2:
        return None

    try:
        records.sort(key=lambda x: int(x["timestamp"]))

        previous = float(records[-2]["openInterest"])
        current = float(records[-1]["openInterest"])

        if previous <= 0:
            return None

        return (current / previous - 1) * 100

    except (ValueError, KeyError):
        return None


def scan_bybit():
    symbols = get_symbols()

    print("BYBIT SYMBOLS:", len(symbols))

    results = []

    for market in symbols:
        symbol = market["symbol"]

        trades = get_trades(symbol)
        orderbook = get_orderbook(symbol)
        oi_change = get_oi_change(symbol)

        if not trades or not orderbook:
            print("INCOMPLETE DATA:", symbol)
            continue

        result = engine.analyze(
            symbol=symbol,
            trades=trades,
            orderbook=orderbook,
            price=market["price"],
            open_interest_change=oi_change
        )

        if result.get("valid"):
            result["turnover24h"] = market["turnover"]
            results.append(result)

            print(
                symbol,
                "CVD:", result["cvd"],
                "OI:", oi_change,
                "SCORE:", result["score"],
                "EVIDENCE:", result["evidence"]
            )

        time.sleep(0.15)

    return results


if __name__ == "__main__":
    print("SAYYAD HAMZA X - BYBIT FEED")
    output = scan_bybit()
    print("VALID RESULTS:", len(output))
