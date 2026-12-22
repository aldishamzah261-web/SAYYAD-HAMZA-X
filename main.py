
import os
import time
import requests
from datetime import datetime, timezone
from bybit_feed import scan_bybit




# SAYYAD HAMZA X
# Multi-exchange market scanner
# Monitoring only - NO trade execution

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
TIMEFRAME = "15"
LIMIT = 100

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "SAYYAD-HAMZA-X/1.0"})

EXCHANGES = {
    "BYBIT": "https://api.bybit.com/v5/market/tickers",
    "OKX": "https://www.okx.com/api/v5/market/tickers",
    "GATE": "https://api.gateio.ws/api/v4/futures/usdt/tickers"
}


def get_json(url, params=None):
    try:
        r = SESSION.get(url, params=params, timeout=12)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print("DATA ERROR:", url, str(e))
        return None


def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("TELEGRAM NOT CONFIGURED")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    try:
        SESSION.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message
            },
            timeout=15
        ).raise_for_status()
    except Exception as e:
        print("TELEGRAM ERROR:", e)


def get_bybit():
    data = get_json(
        EXCHANGES["BYBIT"],
        {"category": "linear"}
    )
    if not data or data.get("retCode") != 0:
        return []

    return [
        {
            "symbol": x["symbol"],
            "price": float(x["lastPrice"]),
            "volume": float(x["volume24h"]),
            "change": float(x["price24hPcnt"]) * 100,
            "exchange": "BYBIT"
        }
        for x in data["result"]["list"]
        if x["symbol"].endswith("USDT")
    ]


def get_okx():
    data = get_json(
        EXCHANGES["OKX"],
        {"instType": "SWAP"}
    )
    if not data or data.get("code") != "0":
        return []

    return [
        {
            "symbol": x["instId"].replace("-", ""),
            "price": float(x["last"]),
            "volume": float(x["volCcy24h"]),
            "change": (
                float(x["last"]) / float(x["open24h"]) - 1
            ) * 100 if float(x["open24h"]) else 0,
            "exchange": "OKX"
        }
        for x in data["data"]
        if x["instId"].endswith("-USDT-SWAP")
    ]


def get_gate():
    data = get_json(EXCHANGES["GATE"])
    if not isinstance(data, list):
        return []

    return [
        {
            "symbol": x["contract"].replace("_", ""),
            "price": float(x["last"]),
            "volume": float(x["volume_24h"]),
            "change": float(x["change_percentage"]) * 100,
            "exchange": "GATE"
        }
        for x in data
        if x["contract"].endswith("_USDT")
    ]


def score_coin(coin):
    score = 0
    reasons = []

    change = coin["change"]

    if 0.5 <= change <= 5:
        score += 15
        reasons.append("ارتفاع سعري معتدل")

    if coin["volume"] > 0:
        score += 5
        reasons.append("حجم تداول متاح")

    if 0 < coin["price"]:
        score += 5

    # Price/volume alone cannot prove whale accumulation.
    return min(score, 25), reasons


def scan():
    collectors = [get_bybit, get_okx, get_gate]
    results = []

    for collector in collectors:
        try:
            results.extend(collector())
        except Exception as e:
            print("EXCHANGE ERROR:", e)

    print("Total contracts:", len(results))

    for coin in results:
        score, reasons = score_coin(coin)

        if score >= MIN_SCORE:
            message = (
                "🎯 صياد حمزة X\n"
                f"العملة: {coin['symbol']}\n"
                f"المنصة: {coin['exchange']}\n"
                f"السعر: {coin['price']}\n"
                f"التغير: {coin['change']:.2f}%\n"
                f"التقييم: {score}/100\n"
                f"الأسباب: {', '.join(reasons)}\n"
                "تنبيه: يحتاج إلى تأكيد تدفق الحيتان."
            )
            telegram(message)



if __name__ == "__main__":
    print("SAYYAD HAMZA X STARTED")
    print(datetime.now(timezone.utc).isoformat())

    telegram(
        "🎯 صياد حمزة X\n"
        "تم تشغيل محرك المراقبة بنجاح.\n"
        "اتصال Telegram: نشط\n"
        "حالة النظام: يعمل\n"
        "وضع التداول: مراقبة فقط\n"
        "لا توجد صفقات آلية."
    )

    results = scan_bybit()

for item in results:
    print(item)

    
    
    
