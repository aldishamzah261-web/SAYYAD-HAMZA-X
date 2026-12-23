
import os
import time
from datetime import datetime, timezone

import ccxt
import requests

# ==========================================
# SAYYAD HAMZA X - WHALE INTELLIGENCE V2
# Monitoring ONLY - NO TRADE EXECUTION
# ==========================================

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "50"))

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TIMEFRAMES = ["15m", "1h", "4h"]

EXCHANGES = {
    "BYBIT": ccxt.bybit,
    "OKX": ccxt.okx,
    "GATE": ccxt.gate,
}

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "SAYYAD-HAMZA-X/2.0"})


def log(message):
    print(
        f"[{datetime.now(timezone.utc).isoformat()}] "
        f"{message}",
        flush=True
    )


def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log("TELEGRAM NOT CONFIGURED")
        return False

    try:
        response = SESSION.post(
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
            log("TELEGRAM REJECTED MESSAGE")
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
            "options": {"defaultType": "swap"}
        })

        exchange.load_markets()
        log(f"{name}: CONNECTED")

        return exchange

    except Exception as e:
        log(f"{name}: CONNECTION FAILED: {e}")
        return None


def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = (
            value * multiplier
            + result * (1 - multiplier)
        )

    return result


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


# ==========================================
# MULTI TIMEFRAME ANALYSIS
# ==========================================

def timeframe_analysis(exchange, symbol, timeframe):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            limit=60
        )

        if len(candles) < 30:
            return None

        # Ignore potentially incomplete current candle
        candles = candles[:-1]

        closes = [float(x[4]) for x in candles]
        volumes = [float(x[5]) for x in candles]

        e9 = ema(closes[-30:], 9)
        e21 = ema(closes[-40:], 21)

        if e9 is None or e21 is None:
            return None

        price = closes[-1]

        if price > e9 and e9 > e21:
            trend = "BULLISH"
        elif price < e9 and e9 < e21:
            trend = "BEARISH"
        else:
            trend = "NEUTRAL"

        average_volume = sum(volumes[-21:-1]) / 20

        volume_ratio = (
            volumes[-1] / average_volume
            if average_volume > 0 else 0
        )

        return {
            "trend": trend,
            "price": price,
            "volume_ratio": volume_ratio,
            "ema9": e9,
            "ema21": e21
        }

    except Exception as e:
        log(f"TIMEFRAME ERROR {symbol} {timeframe}: {e}")
        return None


# ==========================================
# CVD / EXECUTED TRADE FLOW
# ==========================================

def get_trade_flow(exchange, symbol):
    try:
        trades = exchange.fetch_trades(
            symbol,
            limit=200
        )

        buy_value = 0.0
        sell_value = 0.0
        buy_count = 0
        sell_count = 0

        for trade in trades:
            side = trade.get("side")
            price = float(trade.get("price") or 0)
            amount = float(trade.get("amount") or 0)

            value = price * amount

            if value <= 0:
                continue

            if side == "buy":
                buy_value += value
                buy_count += 1

            elif side == "sell":
                sell_value += value
                sell_count += 1

        total = buy_value + sell_value

        if total <= 0:
            return None

        delta = buy_value - sell_value

        return {
            "buy_value": buy_value,
            "sell_value": sell_value,
            "delta": delta,
            "buy_ratio": buy_value / total,
            "sell_ratio": sell_value / total,
            "trades": buy_count + sell_count
        }

    except Exception as e:
        log(f"TRADE FLOW ERROR {symbol}: {e}")
        return None


# ==========================================
# OPEN INTEREST HISTORY
# ==========================================

def get_oi_change(exchange, symbol):
    try:
        if not exchange.has.get("fetchOpenInterestHistory"):
            log(f"{symbol}: OI HISTORY NOT SUPPORTED")
            return None

        since = exchange.milliseconds() - 3 * 60 * 60 * 1000

        history = exchange.fetch_open_interest_history(
            symbol,
            timeframe="15m",
            since=since,
            limit=12
        )

        if not history or len(history) < 2:
            return None

        valid = []

        for item in history:
            value = (
                item.get("openInterestValue")
                or item.get("openInterestAmount")
            )

            if value is not None and float(value) > 0:
                valid.append(float(value))

        if len(valid) < 2:
            return None

        old = valid[0]
        latest = valid[-1]

        if old <= 0:
            return None

        change = ((latest / old) - 1) * 100

        return {
            "change": change,
            "latest": latest
        }

    except Exception as e:
        log(f"OI ERROR {symbol}: {e}")
        return None


# ==========================================
# ORDER BOOK
# ==========================================

def get_orderbook(exchange, symbol):
    try:
        book = exchange.fetch_order_book(
            symbol,
            limit=20
        )

        bids = book.get("bids", [])
        asks = book.get("asks", [])

        bid_value = sum(
            float(price) * float(amount)
            for price, amount in bids[:10]
        )

        ask_value = sum(
            float(price) * float(amount)
            for price, amount in asks[:10]
        )

        if bid_value <= 0 or ask_value <= 0:
            return None

        return {
            "ratio": bid_value / ask_value,
            "bid_value": bid_value,
            "ask_value": ask_value
        }

    except Exception as e:
        log(f"ORDERBOOK ERROR {symbol}: {e}")
        return None


# ==========================================
# ABSORPTION - PROXY ONLY
# ==========================================

def detect_absorption(exchange, symbol, flow):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe="15m",
            limit=12
        )

        if len(candles) < 6:
            return None

        candles = candles[:-1]

        recent = candles[-4:]
        old_price = float(recent[0][4])
        latest_price = float(recent[-1][4])

        if old_price <= 0:
            return None

        price_change = (
            latest_price / old_price - 1
        ) * 100

        sell_ratio = flow["sell_ratio"]
        buy_ratio = flow["buy_ratio"]

        # Potential sell absorption:
        # Heavy aggressive selling while price holds.
        sell_absorption = (
            sell_ratio >= 0.65
            and price_change >= -0.10
        )

        # Potential buy absorption:
        # Heavy aggressive buying while price stays weak.
        buy_absorption = (
            buy_ratio >= 0.65
            and price_change <= 0.10
        )

        return {
            "sell_absorption": sell_absorption,
            "buy_absorption": buy_absorption,
            "price_change": price_change
        }

    except Exception as e:
        log(f"ABSORPTION ERROR {symbol}: {e}")
        return None


# ==========================================
# DIRECTION SCORING
# ==========================================

def calculate_score(data, direction):
    score = 0
    reasons = []

    long = direction == "LONG"

    expected = "BULLISH" if long else "BEARISH"

    # 1. Multi-timeframe alignment: 15 points
    trends = [
        data["tf"][tf]["trend"]
        for tf in TIMEFRAMES
    ]

    aligned = sum(
        1 for trend in trends
        if trend == expected
    )

    if aligned == 3:
        score += 15
        reasons.append("توافق 15M/1H/4H")
    elif aligned == 2:
        score += 10
        reasons.append("توافق إطارين زمنيين")

    # 2. Volume: 10 points
    volume = data["tf"]["15m"]["volume_ratio"]

    if volume >= 2:
        score += 10
        reasons.append("ارتفاع قوي في الحجم")
    elif volume >= 1.5:
        score += 7
        reasons.append("ارتفاع ملحوظ في الحجم")
    elif volume >= 1.2:
        score += 4

    # 3. CVD / Trade flow: 15 points
    flow = data["flow"]

    pressure = (
        flow["buy_ratio"]
        if long else flow["sell_ratio"]
    )

    if pressure >= 0.70:
        score += 15
        reasons.append("تدفق صفقات قوي")
    elif pressure >= 0.62:
        score += 11
        reasons.append("أفضلية تدفق الصفقات")
    elif pressure >= 0.55:
        score += 6

    # 4. Open Interest: 15 points
    oi = data["oi"]

    oi_change = oi["change"]

    if oi_change >= 1.0 and pressure >= 0.60:
        score += 15
        reasons.append("ارتفاع OI مع ضغط الاتجاه")
    elif oi_change >= 0.3 and pressure >= 0.55:
        score += 9
        reasons.append("ارتفاع محدود في OI")

    # 5. Potential absorption: 15 points
    absorption = data["absorption"]

    if long and absorption["sell_absorption"]:
        score += 15
        reasons.append("امتصاص بيع محتمل")

    elif not long and absorption["buy_absorption"]:
        score += 15
        reasons.append("امتصاص شراء محتمل")

    # 6. Order book: 10 points
    book = data["book"]["ratio"]

    book_advantage = (
        book if long
        else (1 / book if book > 0 else 0)
    )

    if book_advantage >= 1.5:
        score += 10
        reasons.append("أفضلية قوية في دفتر الأوامر")
    elif book_advantage >= 1.2:
        score += 7
        reasons.append("أفضلية دفتر الأوامر")

    # 7. Momentum: 10 points
    tf15 = data["tf"]["15m"]

    e9 = tf15["ema9"]
    e21 = tf15["ema21"]

    if long and e9 > e21:
        score += 10
        reasons.append("زخم صاعد")

    elif not long and e9 < e21:
        score += 10
        reasons.append("زخم هابط")

    # 8. Directional OI and price confirmation: 10
    if (
        long
        and oi_change > 0
        and tf15["trend"] == "BULLISH"
    ):
        score += 10
        reasons.append("توافق السعر والعقود المفتوحة")

    elif (
        not long
        and oi_change > 0
        and tf15["trend"] == "BEARISH"
    ):
        score += 10
        reasons.append("توافق الهبوط والعقود المفتوحة")

    return score, reasons
def diagnostic_gaps(data, direction):
    gaps = []
    expected = "BULLISH" if direction == "LONG" else "BEARISH"

    trends = [data["tf"][tf]["trend"] for tf in TIMEFRAMES]
    aligned = sum(1 for trend in trends if trend == expected)

    if aligned < 2:
        gaps.append("ضعف توافق الأطر الزمنية")

    if data["tf"]["15m"]["volume_ratio"] < 1.2:
        gaps.append("الحجم غير كافٍ")

    pressure = data["flow"]["buy_ratio"] if direction == "LONG" else data["flow"]["sell_ratio"]

    if pressure < 0.55:
        gaps.append("ضعف ضغط الصفقات")

    if data["oi"]["change"] <= 0:
        gaps.append("لا يوجد ارتفاع في OI")

    absorption = data["absorption"]

    if direction == "LONG" and not absorption["sell_absorption"]:
        gaps.append("لا يوجد امتصاص بيع واضح")

    if direction == "SHORT" and not absorption["buy_absorption"]:
        gaps.append("لا يوجد امتصاص شراء واضح")

    book = data["book"]["ratio"]
    advantage = book if direction == "LONG" else (1 / book if book > 0 else 0)

    if advantage < 1.2:
        gaps.append("دفتر الأوامر لا يدعم الاتجاه")

    tf15 = data["tf"]["15m"]

    if direction == "LONG" and tf15["ema9"] <= tf15["ema21"]:
        gaps.append("الزخم الصاعد غير مؤكد")

    if direction == "SHORT" and tf15["ema9"] >= tf15["ema21"]:
        gaps.append("الزخم الهابط غير مؤكد")

    return gaps

# ==========================================
# SYMBOL ANALYSIS
# ==========================================

def analyze_symbol(exchange, symbol):
    tf = {}

    for timeframe in TIMEFRAMES:
        result = timeframe_analysis(
            exchange, symbol, timeframe
        )

        if result is None:
            log(f"{symbol}: MISSING {timeframe}")
            return None

        tf[timeframe] = result

    flow = get_trade_flow(exchange, symbol)

    if flow is None:
        log(f"{symbol}: MISSING CVD")
        return None

    oi = get_oi_change(exchange, symbol)

    if oi is None:
        log(f"{symbol}: MISSING OI")
        return None

    book = get_orderbook(exchange, symbol)

    if book is None:
        log(f"{symbol}: MISSING ORDERBOOK")
        return None

    absorption = detect_absorption(
        exchange, symbol, flow
    )

    if absorption is None:
        return None

    return {
        "tf": tf,
        "flow": flow,
        "oi": oi,
        "book": book,
        "absorption": absorption,
        "price": tf["15m"]["price"]
    }


# ==========================================
# EXCHANGE SCANNER
# ==========================================

def scan_exchange(name, factory):
    exchange = create_exchange(name, factory)

    if exchange is None:
        return 0, 0

    analyzed = 0
    signals = 0

    try:
        tickers = exchange.fetch_tickers()

        candidates = []

        for symbol, market in exchange.markets.items():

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

            candidates.append((turnover, symbol))

        candidates.sort(
            key=lambda x: x[0],
            reverse=True
        )

        selected = candidates[:MAX_SYMBOLS]

        log(
            f"{name}: AVAILABLE={len(candidates)} "
            f"SELECTED={len(selected)}"
        )

       
        for _, symbol in selected:

            log(f"{name}: ANALYZING {symbol}")

            data = analyze_symbol(exchange, symbol)

            if data is None:
                continue

            analyzed += 1

            for direction in ("LONG", "SHORT"):

                score, reasons = calculate_score(
                    data, direction
                )

                diagnostics[direction].append({
                    "symbol": symbol,
                    "score": score,
                    "price": data["price"],
                    "gaps": diagnostic_gaps(data, direction),
                    "reasons": reasons
                })

                log(
                    f"{name} {symbol} {direction} "
                    f"SCORE={score}/100"
                )

                if score < MIN_SCORE:
                    continue

                signals += 1
 

            

            

            
                

            

            

                            
                    
                

                
                    
                    
                    
                    
                    
                

            
                    
                    
                

                
                    

            
    



    
    
    
    
    

                          
                    
                    
                    
                    
                    
                
                

                
                    
                    
                

                
                    

                

                message = (
                    "🎯 SAYYAD HAMZA X\n"
                    "🐋 WHALE INTELLIGENCE\n"
                    "━━━━━━━━━━━━\n"
                    f"العملة: {symbol}\n"
                    f"المنصة: {name}\n"
                    f"الاتجاه: {direction}\n"
                    f"السعر: {data['price']}\n"
                    f"التقييم: {score}/100\n"
                    "\n"
                    "📊 MULTI TIMEFRAME\n"
                    f"15M: {data['tf']['15m']['trend']}\n"
                    f"1H: {data['tf']['1h']['trend']}\n"
                    f"4H: {data['tf']['4h']['trend']}\n"
                    "\n"
                    "🐋 FLOW\n"
                    f"Buy: {data['flow']['buy_ratio']*100:.1f}%\n"
                    f"Sell: {data['flow']['sell_ratio']*100:.1f}%\n"
                    f"OI Change: {data['oi']['change']:.2f}%\n"
                    f"Book Ratio: {data['book']['ratio']:.2f}\n"
                    "\n"
                    f"الأسباب: {', '.join(reasons)}\n"
                    "\n"
                    "تنبيه: CVD هنا تدفق صفقات حديث، "
                    "والامتصاص تقديري وليس إثباتاً.\n"
                    "لا يوجد تتبع محافظ حيتان في هذه النسخة.\n"
                    "مراقبة فقط - لا تنفيذ صفقات."
                )

                telegram(message)

            time.sleep(0.3)

    except Exception as e:
        for direction in ("LONG", "SHORT"):

    finally:
        try:
            exchange.close()
        except Exception:
            pass

    log(    for direction in ("LONG", "SHORT"):
        ranked = sorted(
            diagnostics[direction],
            key=lambda item: item["score"],
            reverse=True
        )[:10]

        lines = [
            f"🔎 صياد حمزة X - RADAR {direction}",
            f"المنصة: {name}",
            f"العقود المكتملة: {analyzed}",
            "━━━━━━━━━━━━"
        ]

        for item in ranked:
            gaps = "، ".join(item["gaps"]) or "لا توجد فجوات تشخيصية"
            lines.append(
                f"\n{item['symbol']} | {item['score']}/100\n"
                f"السعر: {item['price']}\n"
                f"النواقص: {gaps}"
            )

        if ranked:
            telegram("\n".join(lines))
        else:
            telegram(
                f"🔎 RADAR {direction} - {name}\n"
                "لا توجد عقود مكتملة البيانات."
            )
        f"{name}: ANALYZED={analyzed} "
        f"SIGNALS={signals}"
    )

    return analyzed, signals


# ==========================================
# MAIN
# ==========================================

def main():
    log("SAYYAD HAMZA X WHALE INTELLIGENCE STARTED")
    log(f"MIN SCORE: {MIN_SCORE}")
    log("MODE: MONITORING ONLY")

    analyzed = 0
signals = 0
diagnostics = {"LONG": [], "SHORT": []}


    for name, factory in EXCHANGES.items():

        analyzed, signals = scan_exchange(
            name, factory
        )

        total_analyzed += analyzed
        total_signals += signals

    log("==============================")
    log(f"TOTAL ANALYZED: {total_analyzed}")
    log(f"TOTAL SIGNALS: {total_signals}")
    log("==============================")

    if total_signals == 0:
        telegram(
            "🔎 صياد حمزة X\n"
            "اكتمل الفحص.\n"
            f"العقود المكتملة البيانات: {total_analyzed}\n"
            "لا توجد إشارات مستوفية للشروط حالياً."
        )


if __name__ == "__main__":
    main()
