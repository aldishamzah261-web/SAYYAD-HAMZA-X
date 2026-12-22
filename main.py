
import os
import time
from datetime import datetime, timezone

import ccxt

# ==========================================
# SAYYAD HAMZA X - MULTI EXCHANGE SCANNER
# Monitoring only - NO TRADE EXECUTION
# ==========================================

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "10"))
TIMEFRAME = "15m"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

EXCHANGES = {
    "BYBIT": ccxt.bybit,
    "OKX": ccxt.okx,
    "GATE": ccxt.gate,
}
    
    
    
}


def log(message):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {message}")


def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log("TELEGRAM NOT CONFIGURED")
        return False

    try:
        import requests

        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message
            },
            timeout=15
        )
        response.raise_for_status()

        result = response.json()
        if not result.get("ok"):
            log("TELEGRAM API REJECTED MESSAGE")
            return False

        log("TELEGRAM MESSAGE SENT")
        return True

    except Exception as e:
        log(f"TELEGRAM ERROR: {e}")
        return False


def create_exchange(name, factory):
    try:
        exchange = factory({
            "enableRateLimit": True,
            "timeout": 20000,
            "options": {
                "defaultType": "swap"
            }
        })

        exchange.load_markets()

        log(f"{name}: CONNECTED")
        return exchange

    except Exception as e:
        log(f"{name}: CONNECTION FAILED: {e}")
        return None


def quote_volume(ticker):
    value = ticker.get("quoteVolume")

    if value is None:
        info = ticker.get("info", {})
        value = (
            info.get("turnover")
            or info.get("volCcy24h")
            or info.get("volume_24h_quote")
            or 0
        )

    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = value * multiplier + result * (1 - multiplier)

    return result


def analyze(exchange, symbol, ticker):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe=TIMEFRAME,
            limit=60
        )

        if len(candles) < 30:
            return None

        closes = [float(x[4]) for x in candles]
        volumes = [float(x[5]) for x in candles]

        current = closes[-1]
        if current <= 0:
            return None

        ema9 = ema(closes[-30:], 9)
        ema21 = ema(closes[-40:], 21)

        if ema9 is None or ema21 is None:
            return None

        avg_volume = sum(volumes[-21:-1]) / 20
        volume_ratio = (
            volumes[-1] / avg_volume
            if avg_volume > 0 else 0
        )

        momentum = (
            (closes[-1] / closes[-4]) - 1
        ) * 100

        # Recent executed trades
        trades = exchange.fetch_trades(symbol, limit=100)

        buy_volume = sum(
            float(t.get("amount") or 0)
            for t in trades
            if t.get("side") == "buy"
        )

        sell_volume = sum(
            float(t.get("amount") or 0)
            for t in trades
            if t.get("side") == "sell"
        )

        total_trades = buy_volume + sell_volume

        if total_trades <= 0:
            return None

        buy_ratio = buy_volume / total_trades

        # Order book
        book = exchange.fetch_order_book(symbol, limit=20)

        bid_volume = sum(
            float(x[1]) for x in book["bids"][:10]
        )

        ask_volume = sum(
            float(x[1]) for x in book["asks"][:10]
        )

        if bid_volume <= 0 or ask_volume <= 0:
            return None

        book_ratio = bid_volume / ask_volume

        # Breakout levels exclude current candle
        previous_high = max(
            float(x[2]) for x in candles[-21:-1]
        )

        previous_low = min(
            float(x[3]) for x in candles[-21:-1]
        )

        return {
            "price": current,
            "volume_ratio": volume_ratio,
            "momentum": momentum,
            "buy_ratio": buy_ratio,
            "book_ratio": book_ratio,
            "ema9": ema9,
            "ema21": ema21,
            "breakout_long": current > previous_high,
            "breakout_short": current < previous_low,
            "change24": ticker.get("percentage"),
            "quote_volume": quote_volume(ticker)
        }

    except Exception as e:
        log(f"ANALYSIS ERROR {symbol}: {e}")
        return None


def calculate_score(data, direction):
    score = 0
    reasons = []

    is_long = direction == "LONG"

    # 1. Relative volume: 20 points
    ratio = data["volume_ratio"]

    if ratio >= 2.2:
        score += 20
        reasons.append("ارتفاع قوي في الحجم")
    elif ratio >= 1.7:
        score += 15
        reasons.append("ارتفاع ملحوظ في الحجم")
    elif ratio >= 1.3:
        score += 10
        reasons.append("ارتفاع متوسط في الحجم")

    # 2. EMA trend: 20 points
    e9 = data["ema9"]
    e21 = data["ema21"]
    price = data["price"]

    if is_long:
        if e9 > e21 and price > e9:
            score += 20
            reasons.append("اتجاه صاعد EMA")
        elif price > e21:
            score += 12
            reasons.append("السعر فوق EMA21")
    else:
        if e9 < e21 and price < e9:
            score += 20
            reasons.append("اتجاه هابط EMA")
        elif price < e21:
            score += 12
            reasons.append("السعر تحت EMA21")

    # 3. Momentum: 15 points
    momentum = data["momentum"]

    if is_long:
        if momentum >= 0.4:
            score += 15
            reasons.append("زخم صاعد")
        elif momentum >= 0.15:
            score += 10
            reasons.append("زخم إيجابي")
        elif momentum > 0:
            score += 5
    else:
        if momentum <= -0.4:
            score += 15
            reasons.append("زخم هابط")
        elif momentum <= -0.15:
            score += 10
            reasons.append("زخم سلبي")
        elif momentum < 0:
            score += 5

    # 4. Executed buy/sell pressure: 20 points
    buy = data["buy_ratio"]

    pressure = buy if is_long else 1 - buy

    if pressure >= 0.65:
        score += 20
        reasons.append("ضغط تداول قوي")
    elif pressure >= 0.60:
        score += 15
        reasons.append("ضغط تداول ملحوظ")
    elif pressure >= 0.55:
        score += 10

    # 5. Order book imbalance: 15 points
    book = data["book_ratio"]

    imbalance = book if is_long else 1 / book

    if imbalance >= 1.4:
        score += 15
        reasons.append("اختلال دفتر الأوامر")
    elif imbalance >= 1.2:
        score += 10
        reasons.append("أفضلية دفتر الأوامر")
    elif imbalance >= 1.05:
        score += 5

    # 6. Breakout: 10 points
    breakout = (
        data["breakout_long"]
        if is_long
        else data["breakout_short"]
    )

    if breakout:
        score += 10
        reasons.append("اختراق نطاق سابق")

    return score, reasons


def scan_exchange(name, factory):
    exchange = create_exchange(name, factory)

    if exchange is None:
        return 0, 0

    found = 0
    signals = 0

    try:
        markets = exchange.load_markets()
        tickers = exchange.fetch_tickers()

        candidates = []

        for symbol, market in markets.items():
            if not market.get("swap"):
                continue

            if market.get("quote") != "USDT":
                continue

            if market.get("settle") != "USDT":
                continue

            if not market.get("active", True):
                continue

            ticker = tickers.get(symbol)

            if not ticker:
                continue

            turnover = quote_volume(ticker)

            if turnover <= 0:
                continue

            candidates.append((turnover, symbol, ticker))

        candidates.sort(reverse=True, key=lambda x: x[0])

        selected = candidates[:MAX_SYMBOLS]

        log(f"{name}: CONTRACTS AVAILABLE = {len(candidates)}")
        log(f"{name}: SCANNING = {len(selected)}")

        for _, symbol, ticker in selected:
            data = analyze(exchange, symbol, ticker)

            if not data:
                continue

            found += 1

            for direction in ("LONG", "SHORT"):
                score, reasons = calculate_score(
                    data, direction
                )

                log(
                    f"{name} {symbol} {direction} "
                    f"SCORE={score}/100"
                )

                if score < MIN_SCORE:
                    continue

                signals += 1

                message = (
                    "🎯 صياد حمزة X\n"
                    "━━━━━━━━━━━━\n"
                    f"العملة: {symbol}\n"
                    f"المنصة: {name}\n"
                    f"الاتجاه: {direction}\n"
                    f"السعر: {data['price']}\n"
                    f"التقييم: {score}/100\n"
                    f"حجم التداول النسبي: "
                    f"{data['volume_ratio']:.2f}x\n"
                    f"نسبة ضغط الشراء: "
                    f"{data['buy_ratio'] * 100:.1f}%\n"
                    f"دفتر الأوامر: "
                    f"{data['book_ratio']:.2f}\n"
                    f"الزخم: {data['momentum']:.2f}%\n"
                    f"الأسباب: {', '.join(reasons)}\n"
                    "━━━━━━━━━━━━\n"
                    "مراقبة فقط - لا تنفيذ صفقات.\n"
                    "هذه إشارة فنية وليست إثباتاً "
                    "لتجميع الحيتان."
                )

                telegram(message)

            time.sleep(0.2)

    except Exception as e:
        log(f"{name} SCAN ERROR: {e}")

    finally:
        try:
            exchange.close()
        except Exception:
            pass

    log(
        f"{name}: ANALYZED={found}, "
        f"SIGNALS={signals}"
    )

    return found, signals


def main():
    log("SAYYAD HAMZA X STARTED")
    log("MODE: MONITORING ONLY")
    log(f"MINIMUM SCORE: {MIN_SCORE}")

    total_analyzed = 0
    total_signals = 0

    for name, factory in EXCHANGES.items():
        analyzed, signals = scan_exchange(name, factory)

        total_analyzed += analyzed
        total_signals += signals

    log("==============================")
    log(f"TOTAL ANALYZED: {total_analyzed}")
    log(f"TOTAL SIGNALS: {total_signals}")
    log("==============================")

    if total_signals == 0:
        log("NO QUALIFIED SIGNALS")
        telegram(
            "🔎 صياد حمزة X\n"
            f"العقود المحللة: {total_analyzed}\n"
            "لا توجد إشارات اجتازت شرط "
            f"{MIN_SCORE}/100 حالياً."
        )


if __name__ == "__main__":
    main()
