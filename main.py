
import os
import time
import json
from datetime import datetime, timezone

import ccxt
import requests


# =====================================================
# SAYYAD HAMZA X - WHALE INTELLIGENCE V4
# MONITORING ONLY - NO TRADE EXECUTION
# =====================================================

VERSION = "V4.0"

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "50"))
MIN_COVERAGE = float(os.getenv("MIN_COVERAGE", "0.60"))

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TIMEFRAMES = ["15m", "1h", "4h"]

REQUEST_TIMEOUT = 20000
SLEEP_BETWEEN_SYMBOLS = 0.25
MAX_TELEGRAM_LENGTH = 3900

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "SAYYAD-HAMZA-X/4.0"
})

EXCHANGES = [
    ("OKX", getattr(ccxt, "okx", None)),
    ("GATE", getattr(ccxt, "gateio", None)),
    ("BYBIT", getattr(ccxt, "bybit", None)),
]

EXCHANGES = [
    (name, factory)
    for name, factory in EXCHANGES
    if factory is not None
]

# Prevent duplicate alerts during the same workflow run.
SENT_ALERTS = set()


# =====================================================
# LOGGING
# =====================================================

def log(message):
    now = datetime.now(timezone.utc).isoformat()
    print(f"[{now}] {message}", flush=True)


# =====================================================
# TELEGRAM
# =====================================================

def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log("TELEGRAM NOT CONFIGURED")
        return False

    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    try:
        response = SESSION.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=15
        )

        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            log(f"TELEGRAM REJECTED: {result}")
            return False

        log("TELEGRAM MESSAGE SENT")
        return True

    except Exception as error:
        log(f"TELEGRAM ERROR: {error}")
        return False


def telegram_long(message):
    if len(message) <= MAX_TELEGRAM_LENGTH:
        return telegram(message)

    chunks = []
    current = ""

    for line in message.split("\n"):
        if len(current) + len(line) + 1 > MAX_TELEGRAM_LENGTH:
            chunks.append(current)
            current = line
        else:
            current += ("\n" if current else "") + line

    if current:
        chunks.append(current)

    success = True

    for chunk in chunks:
        if not telegram(chunk):
            success = False

    return success


# =====================================================
# SAFE NUMERIC CONVERSION
# =====================================================

def number(value, default=0.0):
    try:
        result = float(value)

        if result != result:
            return default

        if result in (float("inf"), float("-inf")):
            return default

        return result

    except (TypeError, ValueError):
        return default


# =====================================================
# EXCHANGE CONNECTION
# =====================================================

def create_exchange(name, factory):
    try:
        exchange = factory({
            "enableRateLimit": True,
            "timeout": REQUEST_TIMEOUT,
            "options": {
                "defaultType": "swap"
            }
        })

        exchange.load_markets()

        log(f"{name}: CONNECTED")

        return exchange

    except Exception as error:
        log(f"{name}: CONNECTION FAILED: {error}")
        return None


# =====================================================
# EMA
# =====================================================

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


# =====================================================
# QUOTE VOLUME
# =====================================================

def quote_volume(ticker):
    value = ticker.get("quoteVolume")

    if value is None:
        info = ticker.get("info", {})

        value = (
            info.get("turnover24h")
            or info.get("turnover")
            or info.get("volCcy24h")
            or info.get("volume_24h_quote")
            or 0
        )

    return number(value)


# =====================================================
# TIMEFRAME ANALYSIS
# =====================================================

def timeframe_analysis(exchange, symbol, timeframe):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            limit=70
        )

        if not candles or len(candles) < 35:
            return None

        # Remove incomplete candle.
        candles = candles[:-1]

        if len(candles) < 30:
            return None

        closes = [number(c[4]) for c in candles]
        volumes = [number(c[5]) for c in candles]

        e9 = ema(closes[-40:], 9)
        e21 = ema(closes[-50:], 21)

        if e9 is None or e21 is None:
            return None

        price = closes[-1]

        if price <= 0:
            return None

        if price > e9 and e9 > e21:
            trend = "BULLISH"

        elif price < e9 and e9 < e21:
            trend = "BEARISH"

        else:
            trend = "NEUTRAL"

        previous_volumes = volumes[-21:-1]

        average_volume = (
            sum(previous_volumes) / len(previous_volumes)
            if previous_volumes else 0
        )

        volume_ratio = (
            volumes[-1] / average_volume
            if average_volume > 0 else 0
        )

        # Recent price structure.
        previous_high = max(
            number(c[2]) for c in candles[-10:-1]
        )

        previous_low = min(
            number(c[3]) for c in candles[-10:-1]
        )

        return {
            "trend": trend,
            "price": price,
            "volume_ratio": volume_ratio,
            "ema9": e9,
            "ema21": e21,
            "previous_high": previous_high,
            "previous_low": previous_low
        }

    except Exception as error:
        log(f"TIMEFRAME ERROR {symbol} {timeframe}: {error}")
        return None


# =====================================================
# EXECUTED TRADE FLOW
# =====================================================

def get_trade_flow(exchange, symbol):
    try:
        trades = exchange.fetch_trades(
            symbol,
            limit=200
        )

        if not trades:
            return None

        buy_value = 0.0
        sell_value = 0.0

        buy_count = 0
        sell_count = 0

        large_buy_value = 0.0
        large_sell_value = 0.0

        valid_values = []

        for trade in trades:
            side = str(trade.get("side") or "").lower()

            price = number(trade.get("price"))
            amount = number(trade.get("amount"))

            value = price * amount

            if price <= 0 or amount <= 0:
                continue

            valid_values.append(value)

            if side == "buy":
                buy_value += value
                buy_count += 1

            elif side == "sell":
                sell_value += value
                sell_count += 1

        total = buy_value + sell_value

        if total <= 0:
            return None

        # Large trade threshold is relative to the sample.
        average_trade = (
            sum(valid_values) / len(valid_values)
            if valid_values else 0
        )

        threshold = max(average_trade * 3, 0)

        for trade in trades:
            side = str(trade.get("side") or "").lower()

            value = (
                number(trade.get("price"))
                * number(trade.get("amount"))
            )

            if value < threshold:
                continue

            if side == "buy":
                large_buy_value += value

            elif side == "sell":
                large_sell_value += value

        return {
            "buy_value": buy_value,
            "sell_value": sell_value,
            "delta": buy_value - sell_value,
            "buy_ratio": buy_value / total,
            "sell_ratio": sell_value / total,
            "large_buy_value": large_buy_value,
            "large_sell_value": large_sell_value,
            "trades": buy_count + sell_count
        }

    except Exception as error:
        log(f"TRADE FLOW ERROR {symbol}: {error}")
        return None


# =====================================================
# OPEN INTEREST
# =====================================================

def get_oi_change(exchange, symbol):
    try:
        if not exchange.has.get("fetchOpenInterestHistory"):
            return None

        since = (
            exchange.milliseconds()
            - 24 * 60 * 60 * 1000
        )

        history = exchange.fetch_open_interest_history(
            symbol,
            timeframe="1h",
            since=since,
            limit=24
        )

        if not history or len(history) < 2:
            return None

        records = []

        for item in history:
            value = (
                item.get("openInterestValue")
                or item.get("openInterestAmount")
            )

            value = number(value)

            timestamp = number(item.get("timestamp"))

            if value > 0 and timestamp > 0:
                records.append((timestamp, value))

        records.sort(key=lambda x: x[0])

        if len(records) < 2:
            return None

        old_time, old_value = records[0]
        new_time, new_value = records[-1]

        if old_value <= 0 or new_time <= old_time:
            return None

        change = (
            (new_value / old_value) - 1
        ) * 100

        return {
            "change": change,
            "latest": new_value,
            "old": old_value,
            "points": len(records),
            "period_hours": (
                new_time - old_time
            ) / 3600000
        }

    except Exception as error:
        log(f"OI ERROR {symbol}: {error}")
        return None


# =====================================================
# ORDER BOOK NORMALIZATION
# =====================================================

def normalize_order_levels(levels):
    result = []

    for level in (levels or [])[:20]:

        try:
            if isinstance(level, dict):
                price = number(
                    level.get("price")
                )

                amount = number(
                    level.get("amount")
                    or level.get("size")
                    or level.get("qty")
                )

            elif isinstance(level, (list, tuple)):
                if len(level) < 2:
                    continue

                price = number(level[0])
                amount = number(level[1])

            else:
                continue

            if price > 0 and amount > 0:
                result.append((price, amount))

        except Exception:
            continue

    return result


# =====================================================
# ORDER BOOK INTELLIGENCE
# =====================================================

def get_orderbook(exchange, symbol):
    try:
        book = exchange.fetch_order_book(
            symbol,
            limit=20
        )

        bids = normalize_order_levels(
            book.get("bids", [])
        )

        asks = normalize_order_levels(
            book.get("asks", [])
        )

        if not bids or not asks:
            return None

        bid_value = sum(
            price * amount
            for price, amount in bids[:10]
        )

        ask_value = sum(
            price * amount
            for price, amount in asks[:10]
        )

        if bid_value <= 0 or ask_value <= 0:
            return None

        best_bid = max(p for p, a in bids)
        best_ask = min(p for p, a in asks)

        if best_ask <= best_bid:
            return None

        mid = (best_bid + best_ask) / 2

        spread = (
            (best_ask - best_bid) / mid
        ) * 100

        return {
            "ratio": bid_value / ask_value,
            "bid_value": bid_value,
            "ask_value": ask_value,
            "spread_pct": spread,
            "levels": min(len(bids), len(asks))
        }

    except Exception as error:
        log(f"ORDERBOOK ERROR {symbol}: {error}")
        return None


# =====================================================
# ABSORPTION PROXY
# NOT DIRECT PROOF OF ABSORPTION
# =====================================================

def detect_absorption(exchange, symbol, flow):
    try:
        if flow is None:
            return None

        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe="15m",
            limit=12
        )

        if not candles or len(candles) < 6:
            return None

        candles = candles[:-1]

        if len(candles) < 4:
            return None

        recent = candles[-4:]

        old_price = number(recent[0][4])
        latest_price = number(recent[-1][4])

        if old_price <= 0:
            return None

        price_change = (
            (latest_price / old_price) - 1
        ) * 100

        sell_absorption = (
            flow["sell_ratio"] >= 0.65
            and price_change >= -0.10
        )

        buy_absorption = (
            flow["buy_ratio"] >= 0.65
            and price_change <= 0.10
        )

        return {
            "sell_absorption": sell_absorption,
            "buy_absorption": buy_absorption,
            "price_change": price_change
        }

    except Exception as error:
        log(f"ABSORPTION ERROR {symbol}: {error}")
        return None


# =====================================================
# DATA COVERAGE
# =====================================================

def data_coverage(data):
    sources = [
        data.get("flow"),
        data.get("oi"),
        data.get("book"),
        data.get("absorption")
    ]

    available = sum(
        source is not None
        for source in sources
    )

    return available / len(sources)


def missing_data(data):
    missing = []

    for key, label in [
        ("flow", "TRADE FLOW"),
        ("oi", "OPEN INTEREST"),
        ("book", "ORDER BOOK"),
        ("absorption", "ABSORPTION")
    ]:
        if data.get(key) is None:
            missing.append(label)

    return missing


# =====================================================
# EVIDENCE SCORING
# MAXIMUM = 100
# NO DUPLICATE EMA POINTS
# =====================================================

def calculate_score(data, direction):
    score = 0
    reasons = []

    is_long = direction == "LONG"

    expected = (
        "BULLISH" if is_long else "BEARISH"
    )

    # 1. Multi-timeframe agreement: 15 points.
    trends = [
        data["tf"][tf]["trend"]
        for tf in TIMEFRAMES
    ]

    aligned = sum(
        trend == expected
        for trend in trends
    )

    if aligned == 3:
        score += 15
        reasons.append("توافق الأطر الزمنية الثلاثة")

    elif aligned == 2:
        score += 10
        reasons.append("توافق إطارين زمنيين")

    # 2. Volume: 10 points.
    volume = data["tf"]["15m"]["volume_ratio"]

    if volume >= 2:
        score += 10
        reasons.append("ارتفاع قوي في الحجم")

    elif volume >= 1.5:
        score += 7
        reasons.append("ارتفاع ملحوظ في الحجم")

    elif volume >= 1.2:
        score += 4

    # 3. Trade flow: 15 points.
    flow = data.get("flow")

    if flow:
        pressure = (
            flow["buy_ratio"]
            if is_long else flow["sell_ratio"]
        )

        if pressure >= 0.70:
            score += 15
            reasons.append("تدفق صفقات قوي")

        elif pressure >= 0.62:
            score += 11
            reasons.append("أفضلية تدفق الصفقات")

        elif pressure >= 0.55:
            score += 6

    # 4. OI: 15 points.
    oi = data.get("oi")

    if oi and flow:
        oi_change = oi["change"]

        pressure = (
            flow["buy_ratio"]
            if is_long else flow["sell_ratio"]
        )

        if oi_change >= 1.0 and pressure >= 0.60:
            score += 15
            reasons.append("ارتفاع OI مع تدفق الاتجاه")

        elif oi_change >= 0.3 and pressure >= 0.55:
            score += 9
            reasons.append("ارتفاع محدود في OI")

    # 5. Absorption proxy: 15 points.
    absorption = data.get("absorption")

    if absorption:
        if (
            is_long
            and absorption["sell_absorption"]
        ):
            score += 15
            reasons.append("امتصاص بيع محتمل")

        elif (
            not is_long
            and absorption["buy_absorption"]
        ):
            score += 15
            reasons.append("امتصاص شراء محتمل")

    # 6. Order book: 10 points.
    book = data.get("book")

    if book:
        ratio = book["ratio"]

        advantage = (
            ratio if is_long
            else 1 / ratio if ratio > 0
            else 0
        )

        if advantage >= 1.5:
            score += 10
            reasons.append("أفضلية واضحة في دفتر الأوامر")

        elif advantage >= 1.2:
            score += 7
            reasons.append("أفضلية دفتر الأوامر")

    # 7. Price structure: 10 points.
    tf15 = data["tf"]["15m"]

    if is_long:
        if tf15["price"] > tf15["previous_high"]:
            score += 10
            reasons.append("اختراق قمة محلية مؤكدة")

    else:
        if tf15["price"] < tf15["previous_low"]:
            score += 10
            reasons.append("كسر قاع محلي مؤكد")

    # 8. Large trade imbalance: 10 points.
    if flow:
        large_buy = flow["large_buy_value"]
        large_sell = flow["large_sell_value"]

        large_total = large_buy + large_sell

        if large_total > 0:
            large_pressure = (
                large_buy / large_total
                if is_long
                else large_sell / large_total
            )

            if large_pressure >= 0.75:
                score += 10
                reasons.append("تفوق الصفقات الكبيرة")

            elif large_pressure >= 0.65:
                score += 6
                reasons.append("أفضلية الصفقات الكبيرة")

    return min(score, 100), reasons


# =====================================================
# DIAGNOSTICS
# =====================================================

def diagnostic_gaps(data, direction):
    gaps = []

    expected = (
        "BULLISH" if direction == "LONG"
        else "BEARISH"
    )

    aligned = sum(
        data["tf"][tf]["trend"] == expected
        for tf in TIMEFRAMES
    )

    if aligned < 2:
        gaps.append("ضعف توافق الأطر الزمنية")

    if data["tf"]["15m"]["volume_ratio"] < 1.2:
        gaps.append("الحجم غير كاف")

    flow = data.get("flow")

    if flow is None:
        gaps.append("تدفق الصفقات مفقود")

    else:
        pressure = (
            flow["buy_ratio"]
            if direction == "LONG"
            else flow["sell_ratio"]
        )

        if pressure < 0.55:
            gaps.append("ضغط الصفقات ضعيف")

    oi = data.get("oi")

    if oi is None:
        gaps.append("بيانات OI مفقودة")

    elif oi["change"] <= 0:
        gaps.append("OI غير متزايد")

    absorption = data.get("absorption")

    if absorption is None:
        gaps.append("بيانات الامتصاص مفقودة")

    elif (
        direction == "LONG"
        and not absorption["sell_absorption"]
    ):
        gaps.append("لا يوجد امتصاص بيع محتمل")

    elif (
        direction == "SHORT"
        and not absorption["buy_absorption"]
    ):
        gaps.append("لا يوجد امتصاص شراء محتمل")

    book = data.get("book")

    if book is None:
        gaps.append("دفتر الأوامر مفقود")

    else:
        ratio = book["ratio"]

        advantage = (
            ratio if direction == "LONG"
            else 1 / ratio if ratio > 0
            else 0
        )

        if advantage < 1.2:
            gaps.append("دفتر الأوامر لا يدعم الاتجاه")

    return gaps


# =====================================================
# SYMBOL ANALYSIS
# =====================================================

def analyze_symbol(exchange, symbol):
    tf = {}

    for timeframe in TIMEFRAMES:
        result = timeframe_analysis(
            exchange,
            symbol,
            timeframe
        )

        if result is None:
            log(
                f"{symbol}: REQUIRED TIMEFRAME "
                f"{timeframe} MISSING"
            )
            return None

        tf[timeframe] = result

    flow = get_trade_flow(exchange, symbol)

    oi = get_oi_change(exchange, symbol)

    book = get_orderbook(exchange, symbol)

    absorption = detect_absorption(
        exchange,
        symbol,
        flow
    )

    data = {
        "tf": tf,
        "flow": flow,
        "oi": oi,
        "book": book,
        "absorption": absorption,
        "price": tf["15m"]["price"]
    }

    coverage = data_coverage(data)

    missing = missing_data(data)

    log(
        f"{symbol}: COVERAGE={coverage:.0%} "
        f"MISSING={','.join(missing) if missing else 'NONE'}"
    )

    return data


# =====================================================
# CONFIDENCE
# Separate from directional score
# =====================================================

def confidence_label(data, score):
    coverage = data_coverage(data)

    if coverage < 0.60:
        return "منخفضة"

    if score >= 85 and coverage >= 0.75:
        return "مرتفعة نسبياً"

    if score >= 75 and coverage >= 0.75:
        return "متوسطة"

    return "محدودة"


# =====================================================
# SIGNAL MESSAGE
# =====================================================

def build_signal_message(
    name,
    symbol,
    direction,
    score,
    data,
    reasons
):
    flow = data.get("flow")
    oi = data.get("oi")
    book = data.get("book")
    absorption = data.get("absorption")

    buy = (
        f"{flow['buy_ratio'] * 100:.1f}%"
        if flow else "غير متاح"
    )

    sell = (
        f"{flow['sell_ratio'] * 100:.1f}%"
        if flow else "غير متاح"
    )

    oi_change = (
        f"{oi['change']:.2f}%"
        if oi else "غير متاح"
    )

    book_ratio = (
        f"{book['ratio']:.2f}"
        if book else "غير متاح"
    )

    large_buy = (
        f"{flow['large_buy_value']:.2f}"
        if flow else "غير متاح"
    )

    large_sell = (
        f"{flow['large_sell_value']:.2f}"
        if flow else "غير متاح"
    )

    coverage = data_coverage(data) * 100

    missing = missing_data(data)

    confidence = confidence_label(data, score)

    absorption_text = "غير متاح"

    if absorption:
        absorption_text = (
            f"Sell absorption: "
            f"{absorption['sell_absorption']}\n"
            f"Buy absorption: "
            f"{absorption['buy_absorption']}"
        )

    return (
        "🎯 SAYYAD HAMZA X V4\n"
        "🐋 WHALE INTELLIGENCE\n"
        "━━━━━━━━━━━━━━\n"
        f"العملة: {symbol}\n"
        f"المنصة: {name}\n"
        f"الاتجاه: {direction}\n"
        f"السعر: {data['price']}\n"
        f"التقييم: {score}/100\n"
        f"الثقة: {confidence}\n"
        f"اكتمال الأدلة: {coverage:.0f}%\n"
        "\n"
        "📊 MULTI TIMEFRAME\n"
        f"15M: {data['tf']['15m']['trend']}\n"
        f"1H: {data['tf']['1h']['trend']}\n"
        f"4H: {data['tf']['4h']['trend']}\n"
        "\n"
        "🐋 MARKET FLOW\n"
        f"Buy ratio: {buy}\n"
        f"Sell ratio: {sell}\n"
        f"Large buys: {large_buy}\n"
        f"Large sells: {large_sell}\n"
        f"OI change: {oi_change}\n"
        f"Book ratio: {book_ratio}\n"
        "\n"
        "🔬 ABSORPTION PROXY\n"
        f"{absorption_text}\n"
        "\n"
        f"الأسباب: {', '.join(reasons)}\n"
        f"البيانات الناقصة: "
        f"{', '.join(missing) if missing else 'لا يوجد'}\n"
        "\n"
        "تنبيه: تدفق الصفقات ليس تتبع محافظ الحيتان.\n"
        "الصفقات الكبيرة تقدير نسبي للعينة.\n"
        "الامتصاص مؤشر تقديري وليس إثباتاً.\n"
        "دفتر الأوامر لا يثبت تنفيذ أوامر معلقة.\n"
        "مراقبة فقط - لا تنفيذ صفقات."
    )


# =====================================================
# RADAR REPORT
# =====================================================

def send_radar_report(
    name,
    direction,
    diagnostics,
    analyzed
):
    ranked = sorted(
        diagnostics[direction],
        key=lambda item: item["score"],
        reverse=True
    )[:10]

    lines = [
        f"🔎 SAYYAD HAMZA X V4",
        f"RADAR: {direction}",
        f"المنصة: {name}",
        f"العقود المحللة: {analyzed}",
        "━━━━━━━━━━━━"
    ]

    for item in ranked:
        gaps = (
            "، ".join(item["gaps"])
            if item["gaps"]
            else "لا توجد فجوات تشخيصية"
        )

        lines.append(
            f"\n{item['symbol']} | "
            f"{item['score']}/100\n"
            f"السعر: {item['price']}\n"
            f"التغطية: {item['coverage']:.0%}\n"
            f"النواقص: {gaps}"
        )

    if ranked:
        telegram_long("\n".join(lines))

    else:
        telegram(
            f"🔎 RADAR {direction} - {name}\n"
            "لا توجد نتائج فنية كافية."
        )


# =====================================================
# EXCHANGE SCANNER
# =====================================================

def scan_exchange(name, factory):
    exchange = create_exchange(name, factory)

    if exchange is None:
        return 0, 0

    analyzed = 0
    signals = 0

    diagnostics = {
        "LONG": [],
        "SHORT": []
    }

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

            if market.get("linear") is False:
                continue

            base = str(
                market.get("base") or ""
            ).upper()

            if base in {
                "NVDA", "SAMSUNG", "SKHYNIX",
                "XAG", "XAU", "CL"
            }:
                continue

            ticker = tickers.get(symbol)

            if not ticker:
                continue

            turnover = quote_volume(ticker)

            if turnover <= 0:
                continue

            candidates.append((turnover, symbol))

        candidates.sort(
            key=lambda item: item[0],
            reverse=True
        )

        selected = candidates[:MAX_SYMBOLS]

        log(
            f"{name}: AVAILABLE={len(candidates)} "
            f"SELECTED={len(selected)}"
        )

        for turnover, symbol in selected:

            log(
                f"{name}: ANALYZING {symbol} "
                f"TURNOVER={turnover:.0f}"
            )

            data = analyze_symbol(
                exchange,
                symbol
            )

            if data is None:
                continue

            analyzed += 1

            coverage = data_coverage(data)

            for direction in ("LONG", "SHORT"):

                score, reasons = calculate_score(
                    data,
                    direction
                )

                gaps = diagnostic_gaps(
                    data,
                    direction
                )

                diagnostics[direction].append({
                    "symbol": symbol,
                    "score": score,
                    "price": data["price"],
                    "coverage": coverage,
                    "gaps": gaps
                })

                log(
                    f"{name} {symbol} {direction} "
                    f"SCORE={score}/100 "
                    f"COVERAGE={coverage:.0%}"
                )

                if score < MIN_SCORE:
                    continue

                if coverage < MIN_COVERAGE:
                    log(
                        f"{symbol}: BLOCKED "
                        f"LOW COVERAGE"
                    )
                    continue

                alert_key = (
                    name,
                    symbol,
                    direction
                )

                if alert_key in SENT_ALERTS:
                    continue

                message = build_signal_message(
                    name,
                    symbol,
                    direction,
                    score,
                    data,
                    reasons
                )

                if telegram(message):
                    SENT_ALERTS.add(alert_key)
                    signals += 1

            time.sleep(SLEEP_BETWEEN_SYMBOLS)

    except Exception as error:
        log(f"{name} SCAN ERROR: {error}")

    finally:
        try:
            exchange.close()
        except Exception as error:
            log(f"{name} CLOSE ERROR: {error}")

    for direction in ("LONG", "SHORT"):
        send_radar_report(
            name,
            direction,
            diagnostics,
            analyzed
        )

    log(
        f"{name}: ANALYZED={analyzed} "
        f"SIGNALS={signals}"
    )

    return analyzed, signals


# =====================================================
# MAIN
# =====================================================

def main():
    log("=" * 50)
    log(f"SAYYAD HAMZA X {VERSION} STARTED")
    log(f"MIN SCORE: {MIN_SCORE}")
    log(f"MIN COVERAGE: {MIN_COVERAGE:.0%}")
    log(f"MAX SYMBOLS: {MAX_SYMBOLS}")
    log("MODE: MONITORING ONLY")
    log("TRADE EXECUTION: DISABLED")
    log("=" * 50)

    total_analyzed = 0
    total_signals = 0

    for name, factory in EXCHANGES:

        analyzed, signals = scan_exchange(
            name,
            factory
        )

        total_analyzed += analyzed
        total_signals += signals

    log("=" * 50)
    log(f"TOTAL ANALYZED: {total_analyzed}")
    log(f"TOTAL SIGNALS: {total_signals}")
    log("=" * 50)

    telegram(
        "🐋 SAYYAD HAMZA X V4\n"
        "اكتمل فحص السوق.\n"
        f"العقود المحللة: {total_analyzed}\n"
        f"الإشارات المرسلة: {total_signals}\n"
        "وضع النظام: مراقبة فقط."
    )


if __name__ == "__main__":
    main()
