
import os
import time
import logging
from datetime import datetime, timezone

import ccxt
import requests

# =========================================================
# SAYYAD HAMZA X V6
# SPOT + FUTURES | MULTI EXCHANGE | ALERTS ONLY
# =========================================================

VERSION = "SAYYAD HAMZA X V6"

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
MIN_COVERAGE = float(os.getenv("MIN_COVERAGE", "0.60"))
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "12"))
MIN_QUOTE_VOLUME = float(os.getenv("MIN_QUOTE_VOLUME", "1000000"))

TIMEFRAMES = ["15m", "1h", "4h"]
EXCHANGE_IDS = ["okx", "gateio", "bybit", "bitget"]

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STABLE_BASES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD",
    "USDE", "USDP", "PYUSD", "EURC", "USD1",
    "USTC", "USDD", "FRAX"
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

log = logging.getLogger(VERSION)

session_alerts = set()
exchange_status = {}
total_analyzed = 0
total_signals = 0


# =========================================================
# GENERAL
# =========================================================

def number(value, default=0.0):
    try:
        result = float(value)
        if result != result or result in (float("inf"), float("-inf")):
            return default
        return result
    except (TypeError, ValueError):
        return default


def pct_change(new, old):
    if not old:
        return 0.0
    return ((new - old) / abs(old)) * 100


def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.info("Telegram not configured. Message printed only.")
        log.info(message)
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    try:
        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=15
        )

        if response.status_code != 200:
            log.error("Telegram error: %s", response.text[:300])
            return False

        return True

    except Exception as exc:
        log.error("Telegram connection error: %s", exc)
        return False


# =========================================================
# EXCHANGE CONNECTION
# =========================================================

def create_exchange(exchange_id, market_type):
    class_names = {
        "okx": "okx",
        "gateio": "gate",
        "bybit": "bybit",
        "bitget": "bitget"
    }

    class_name = class_names.get(exchange_id)

    if not class_name or not hasattr(ccxt, class_name):
        raise RuntimeError(
            f"CCXT exchange class unavailable: {class_name}"
        )

    exchange_class = getattr(ccxt, class_name)

    exchange = exchange_class({
        "enableRateLimit": True,
        "timeout": 20000,
        "options": {
            "defaultType": market_type,
            "adjustForTimeDifference": True
        }
    })

    exchange.load_markets()
    return exchange


def connect_exchange(exchange_id):
    log.info("Connecting to %s", exchange_id)

    spot = create_exchange(exchange_id, "spot")
    futures = create_exchange(exchange_id, "swap")

    log.info(
        "%s connected: Spot=%s Futures=%s",
        exchange_id,
        len(spot.markets),
        len(futures.markets)
    )

    return spot, futures


# =========================================================
# SYMBOL UNIVERSE
# =========================================================

def valid_market(market):
    if not market:
        return False

    if market.get("active") is False:
        return False

    if market.get("quote") != "USDT":
        return False

    base = market.get("base", "")

    if base in STABLE_BASES:
        return False

    if market.get("spot") is not True:
        return False

    return True


def build_common_symbols(spot, futures):
    spot_bases = {}
    futures_bases = {}

    for symbol, market in spot.markets.items():
        if valid_market(market):
            spot_bases[market["base"]] = symbol

    for symbol, market in futures.markets.items():
        if not market.get("active", True):
            continue

        if market.get("quote") != "USDT":
            continue

        if market.get("base") in STABLE_BASES:
            continue

        if not market.get("swap"):
            continue

        futures_bases[market["base"]] = symbol

    common = set(spot_bases) & set(futures_bases)

    return [
        {
            "base": base,
            "spot_symbol": spot_bases[base],
            "future_symbol": futures_bases[base]
        }
        for base in common
    ]


def rank_symbols(spot, futures, symbols):
    ranked = []

    try:
        spot_tickers = spot.fetch_tickers()
    except Exception as exc:
        log.warning("Spot tickers unavailable: %s", exc)
        spot_tickers = {}

    try:
        future_tickers = futures.fetch_tickers()
    except Exception as exc:
        log.warning("Futures tickers unavailable: %s", exc)
        future_tickers = {}

    for item in symbols:
        spot_ticker = spot_tickers.get(item["spot_symbol"], {})
        future_ticker = future_tickers.get(item["future_symbol"], {})

        spot_volume = number(spot_ticker.get("quoteVolume"))
        future_volume = number(future_ticker.get("quoteVolume"))

        volume = max(spot_volume, future_volume)

        if volume < MIN_QUOTE_VOLUME:
            continue

        ranked.append((volume, item))

    ranked.sort(key=lambda x: x[0], reverse=True)

    return [item for _, item in ranked[:MAX_SYMBOLS]]


# =========================================================
# MARKET DATA
# =========================================================

def get_ohlcv(exchange, symbol, timeframe, limit=120):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            limit=limit
        )

        if not candles or len(candles) < 30:
            return None

        return candles

    except Exception as exc:
        log.warning(
            "OHLCV unavailable %s %s: %s",
            symbol, timeframe, exc
        )
        return None


def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = (
            (value - result) * multiplier
        ) + result

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    gains = []
    losses = []

    for i in range(-period, 0):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def analyze_timeframe(candles):
    if not candles or len(candles) < 30:
        return None

    closes = [number(c[4]) for c in candles]
    volumes = [number(c[5]) for c in candles]

    last_price = closes[-1]
    previous_price = closes[-2]

    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)
    ema50 = ema(closes, 50)

    if None in (ema9, ema21, ema50):
        return None

    avg_volume = sum(volumes[-21:-1]) / 20
    current_volume = volumes[-1]

    volume_ratio = (
        current_volume / avg_volume
        if avg_volume > 0 else 0
    )

    return {
        "price": last_price,
        "change": pct_change(last_price, previous_price),
        "ema9": ema9,
        "ema21": ema21,
        "ema50": ema50,
        "rsi": rsi(closes),
        "volume_ratio": volume_ratio
    }


# =========================================================
# TRADE FLOW
# =========================================================

def get_trade_flow(exchange, symbol):
    try:
        trades = exchange.fetch_trades(symbol, limit=150)

        if not trades:
            return None

        buy_volume = 0.0
        sell_volume = 0.0
        buy_count = 0
        sell_count = 0

        for trade in trades:
            amount = number(trade.get("amount"))
            side = trade.get("side")

            if amount <= 0:
                continue

            if side == "buy":
                buy_volume += amount
                buy_count += 1

            elif side == "sell":
                sell_volume += amount
                sell_count += 1

        total = buy_volume + sell_volume

        if total <= 0:
            return None

        return {
            "buy": buy_volume,
            "sell": sell_volume,
            "buy_ratio": buy_volume / total,
            "sell_ratio": sell_volume / total,
            "delta": pct_change(
                buy_volume,
                sell_volume
            ) if sell_volume else 100.0,
            "buy_count": buy_count,
            "sell_count": sell_count
        }

    except Exception as exc:
        log.warning("Trade flow unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# OPEN INTEREST
# =========================================================

def extract_oi(item):
    if isinstance(item, dict):
        info = item.get("info")

        if not isinstance(info, dict):
            info = {}

        keys = (
            "openInterestValue",
            "openInterestAmount",
            "openInterest",
            "sumOpenInterestValue",
            "sumOpenInterest"
        )

        for key in keys:
            value = number(item.get(key))

            if value <= 0:
                value = number(info.get(key))

            if value > 0:
                return value

        return None

    # بعض ردود المنصات قد تكون قوائم غير موحدة.
    # لا نخمن ترتيب الأعمدة أو معنى القيم.
    return None


def get_oi_change(exchange, symbol):
    if not exchange.has.get("fetchOpenInterestHistory"):
        return None

    try:
        history = exchange.fetch_open_interest_history(
            symbol,
            timeframe="1h",
            limit=3
        )

        if not isinstance(history, list) or len(history) < 2:
            return None

        first = extract_oi(history[-2])
        last = extract_oi(history[-1])

        if first is None or last is None:
            log.warning(
                "OI format unsupported for %s; excluded from score",
                symbol
            )
            return None

        return pct_change(last, first)

    except Exception as exc:
        log.warning("OI unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# FUNDING
# =========================================================

def get_funding(exchange, symbol):
    if not exchange.has.get("fetchFundingRate"):
        return None

    try:
        data = exchange.fetch_funding_rate(symbol)

        if not isinstance(data, dict):
            return None

        value = data.get("fundingRate")

        if value is None:
            info = data.get("info", {})
            if isinstance(info, dict):
                value = info.get("fundingRate")

        if value is None:
            return None

        return number(value)

    except Exception as exc:
        log.warning("Funding unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# ORDER BOOK
# =========================================================

def get_orderbook_pressure(exchange, symbol):
    try:
        book = exchange.fetch_order_book(symbol, limit=20)

        bids = book.get("bids", [])
        asks = book.get("asks", [])

        bid_value = sum(
            number(price) * number(amount)
            for price, amount in bids[:10]
        )

        ask_value = sum(
            number(price) * number(amount)
            for price, amount in asks[:10]
        )

        total = bid_value + ask_value

        if total <= 0:
            return None

        return {
            "bid_value": bid_value,
            "ask_value": ask_value,
            "bid_ratio": bid_value / total
        }

    except Exception as exc:
        log.warning("Order book unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# SCORING
# =========================================================

def score_direction(data, direction):
    score = 0
    reasons = []
    available = 0
    possible = 0

    def add(condition, points, reason):
        nonlocal score
        possible_points = points
        nonlocal available, possible

        possible += possible_points
        available += possible_points

        if condition:
            score += points
            reasons.append(reason)

    # Trend: 30 points
    for timeframe in ("15m", "1h", "4h"):
        item = data["timeframes"].get(timeframe)

        if not item:
            continue

        if direction == "LONG":
            condition = (
                item["ema9"] > item["ema21"]
                and item["price"] > item["ema21"]
            )
        else:
            condition = (
                item["ema9"] < item["ema21"]
                and item["price"] < item["ema21"]
            )

        add(
            condition,
            10,
            f"{timeframe} trend confirms {direction}"
        )

    # Volume: 15 points
    volume_data = data["timeframes"].get("15m")

    if volume_data:
        ratio = volume_data["volume_ratio"]

        add(
            ratio >= 1.5,
            10,
            f"15m volume spike x{ratio:.2f}"
        )

        add(
            ratio >= 2.0,
            5,
            "Strong volume expansion"
        )

    # Trade flow: 20 points
    flow = data.get("flow")

    if flow:
        ratio = (
            flow["buy_ratio"]
            if direction == "LONG"
            else flow["sell_ratio"]
        )

        add(
            ratio >= 0.58,
            15,
            f"Trade flow supports {direction}: {ratio:.0%}"
        )

        add(
            ratio >= 0.65,
            5,
            "Strong trade-flow imbalance"
        )

    # Open interest: 10 points
    oi = data.get("oi")

    if oi is not None:
        favorable = (
            oi > 0.5 if direction == "LONG"
            else oi > 0.5
        )

        add(
            favorable,
            10,
            f"Open interest rising {oi:.2f}%"
        )

    # Order book: 10 points
    book = data.get("book")

    if book:
        ratio = (
            book["bid_ratio"]
            if direction == "LONG"
            else 1 - book["bid_ratio"]
        )

        add(
            ratio >= 0.58,
            10,
            f"Order book pressure supports {direction}"
        )

    # Funding: 5 points, only as context
    funding = data.get("funding")

    if funding is not None:
        if direction == "LONG":
            condition = funding <= 0.0005
        else:
            condition = funding >= -0.0005

        add(
            condition,
            5,
            "Funding not strongly against direction"
        )

    coverage = available / possible if possible else 0

    return min(score, 100), coverage, reasons


# =========================================================
# ABSORPTION PROXY
# =========================================================

def detect_absorption(data, direction):
    flow = data.get("flow")
    candle = data["timeframes"].get("15m")

    if not flow or not candle:
        return False

    price_change = candle["change"]

    if direction == "LONG":
        return (
            flow["buy_ratio"] >= 0.60
            and price_change <= 0.30
        )

    return (
        flow["sell_ratio"] >= 0.60
        and price_change >= -0.30
    )


# =========================================================
# ANALYZE SYMBOL
# =========================================================

def analyze_symbol(spot, futures, item):
    spot_symbol = item["spot_symbol"]
    future_symbol = item["future_symbol"]
    base = item["base"]

    data = {
        "base": base,
        "timeframes": {},
        "flow": None,
        "oi": None,
        "funding": None,
        "book": None
    }

    for timeframe in TIMEFRAMES:
        candles = get_ohlcv(
            futures,
            future_symbol,
            timeframe
        )

        result = analyze_timeframe(candles)

        if result:
            data["timeframes"][timeframe] = result

    if "15m" not in data["timeframes"]:
        log.warning("%s skipped: missing 15m candles", base)
        return []

    # Spot and futures trade flow are separate observations.
    spot_flow = get_trade_flow(spot, spot_symbol)
    future_flow = get_trade_flow(futures, future_symbol)

    if spot_flow and future_flow:
        data["flow"] = {
            "buy": spot_flow["buy"] + future_flow["buy"],
            "sell": spot_flow["sell"] + future_flow["sell"],
            "buy_ratio": (
                spot_flow["buy"] + future_flow["buy"]
            ) / max(
                spot_flow["buy"] + spot_flow["sell"]
                + future_flow["buy"] + future_flow["sell"],
                1e-12
            ),
            "sell_ratio": (
                spot_flow["sell"] + future_flow["sell"]
            ) / max(
                spot_flow["buy"] + spot_flow["sell"]
                + future_flow["buy"] + future_flow["sell"],
                1e-12
            )
        }

    elif future_flow:
        data["flow"] = future_flow

    data["oi"] = get_oi_change(futures, future_symbol)
    data["funding"] = get_funding(futures, future_symbol)
    data["book"] = get_orderbook_pressure(
        futures,
        future_symbol
    )

    results = []

    for direction in ("LONG", "SHORT"):
        score, coverage, reasons = score_direction(
            data,
            direction
        )

        absorption = detect_absorption(
            data,
            direction
        )

        if absorption:
            reasons.append(
                "Possible absorption proxy; requires confirmation"
            )
            score = min(score + 5, 100)

        results.append({
            "symbol": future_symbol,
            "base": base,
            "direction": direction,
            "score": score,
            "coverage": coverage,
            "price": data["timeframes"]["15m"]["price"],
            "oi": data["oi"],
            "funding": data["funding"],
            "flow": data["flow"],
            "absorption": absorption,
            "reasons": reasons
        })

    return results


# =========================================================
# ALERT
# =========================================================

def format_alert(result, exchange_id):
    direction = result["direction"]
    arrow = "🟢" if direction == "LONG" else "🔴"

    reasons = "\n".join(
        f"• {reason}"
        for reason in result["reasons"][:7]
    )

    oi_text = (
        f"{result['oi']:.2f}%"
        if result["oi"] is not None
        else "غير متاح"
    )

    funding_text = (
        f"{result['funding']:.6f}"
        if result["funding"] is not None
        else "غير متاح"
    )

    flow = result["flow"]

    if flow:
        flow_text = (
            f"شراء {flow['buy_ratio']:.0%} | "
            f"بيع {flow['sell_ratio']:.0%}"
        )
    else:
        flow_text = "غير متاح"

    return (
        f"{arrow} SAYYAD HAMZA X V6\n"
        f"━━━━━━━━━━━━━━\n"
        f"المنصة: {exchange_id}\n"
        f"العملة: {result['symbol']}\n"
        f"الاتجاه: {direction}\n"
        f"التقييم: {result['score']}/100\n"
        f"تغطية البيانات: {result['coverage']:.0%}\n"
        f"السعر: {result['price']}\n"
        f"تدفق الصفقات: {flow_text}\n"
        f"تغير OI: {oi_text}\n"
        f"Funding: {funding_text}\n"
        f"امتصاص محتمل: "
        f"{'نعم - مؤشر تقريبي' if result['absorption'] else 'غير مؤكد'}\n"
        f"━━━━━━━━━━━━━━\n"
        f"الأدلة:\n{reasons}\n"
        f"━━━━━━━━━━━━━━\n"
        f"مراقبة فقط - لا يتم تنفيذ صفقات.\n"
        f"هذه إشارة رصد وليست ضماناً للحركة."
    )


def process_results(exchange_id, results):
    global total_analyzed, total_signals

    for result in results:
        total_analyzed += 1

        log.info(
            "%s %s SCORE=%s COVERAGE=%.0f%%",
            result["symbol"],
            result["direction"],
            result["score"],
            result["coverage"] * 100
        )

        if result["score"] < MIN_SCORE:
            continue

        if result["coverage"] < MIN_COVERAGE:
            log.info(
                "%s rejected: insufficient data coverage",
                result["symbol"]
            )
            continue

        key = (
            exchange_id,
            result["symbol"],
            result["direction"]
        )

        if key in session_alerts:
            continue

        session_alerts.add(key)

        message = format_alert(result, exchange_id)

        if send_telegram(message):
            total_signals += 1


# =========================================================
# EXCHANGE SCAN
# =========================================================

def scan_exchange(exchange_id):
    log.info("Starting exchange: %s", exchange_id)

    try:
        spot, futures = connect_exchange(exchange_id)

        symbols = build_common_symbols(spot, futures)

        log.info(
            "%s common Spot/Futures symbols: %s",
            exchange_id,
            len(symbols)
        )

        symbols = rank_symbols(
            spot,
            futures,
            symbols
        )

        log.info(
            "%s selected symbols: %s",
            exchange_id,
            len(symbols)
        )

        if not symbols:
            exchange_status[exchange_id] = (
                "Connected, no eligible symbols"
            )
            return

        successful = 0

        for index, item in enumerate(symbols, 1):
            log.info(
                "%s scanning %s/%s: %s",
                exchange_id,
                index,
                len(symbols),
                item["base"]
            )

            try:
                results = analyze_symbol(
                    spot,
                    futures,
                    item
                )

                if results:
                    successful += 1
                    process_results(exchange_id, results)

            except Exception as exc:
                log.exception(
                    "%s symbol %s failed: %s",
                    exchange_id,
                    item["base"],
                    exc
                )

        exchange_status[exchange_id] = (
            f"Connected; {successful}/{len(symbols)} symbols analyzed"
        )

    except Exception as exc:
        exchange_status[exchange_id] = (
            f"FAILED: {str(exc)[:180]}"
        )
        log.error(
            "%s connection/scanning failed: %s",
            exchange_id,
            exc
        )


# =========================================================
# FINAL REPORT
# =========================================================

def send_report():
    status_lines = []

    for exchange_id in EXCHANGE_IDS:
        status = exchange_status.get(
            exchange_id,
            "Not scanned"
        )

        status_lines.append(
            f"• {exchange_id}: {status}"
        )

    report = (
        f"📡 {VERSION} - تقرير الفحص\n"
        f"━━━━━━━━━━━━━━\n"
        + "\n".join(status_lines)
        + "\n━━━━━━━━━━━━━━\n"
        f"إجمالي نتائج الاتجاهات: {total_analyzed}\n"
        f"التنبيهات المرسلة: {total_signals}\n"
        f"الحد الأدنى: {MIN_SCORE}/100\n"
        f"الحد الأدنى للتغطية: {MIN_COVERAGE:.0%}\n"
        f"الوضع: مراقبة فقط\n"
        f"الوقت: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )

    log.info(report)
    send_telegram(report)


# =========================================================
# MAIN
# =========================================================

def main():
    log.info("%s STARTED", VERSION)
    log.info("Mode: SPOT + FUTURES")
    log.info("Execution: DISABLED")
    log.info("Minimum score: %s", MIN_SCORE)

    for exchange_id in EXCHANGE_IDS:
        scan_exchange(exchange_id)

    send_report()

    working = sum(
        1 for status in exchange_status.values()
        if status.startswith("Connected")
    )

    log.info("Working exchanges: %s", working)
    log.info("Total analyzed results: %s", total_analyzed)
    log.info("Total signals sent: %s", total_signals)
    log.info("SCAN COMPLETED")


if __name__ == "__main__":
    main()
