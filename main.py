
"""
SAYYAD HAMZA X V7
Multi-exchange Spot + Futures scanner
Telegram alerts only - NO TRADE EXECUTION

Exchanges: OKX, Gate.io, Bybit, Bitget
Timeframes: 15m, 1h, 4h
"""

import os
import json
import time
import logging
from datetime import datetime, timezone

import ccxt
import requests


# =========================
# CONFIGURATION
# =========================

EXCHANGE_IDS = ["okx", "gateio", "bybit", "bitget"]

MIN_SCORE = float(os.getenv("MIN_SCORE", "75"))
MIN_COVERAGE = float(os.getenv("MIN_COVERAGE", "0.75"))

MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "20"))
MIN_QUOTE_VOLUME = float(
    os.getenv("MIN_QUOTE_VOLUME", "1000000")
)

COOLDOWN_HOURS = float(
    os.getenv("COOLDOWN_HOURS", "6")
)

STATE_FILE = ".sayyad_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TIMEFRAMES = ["15m", "1h", "4h"]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("SAYYAD")


# =========================
# GENERAL HELPERS
# =========================

def now_ms():
    return int(time.time() * 1000)


def utc_now():
    return datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def number(value, default=0.0):
    try:
        result = float(value)
        if result != result:
            return default
        return result
    except (TypeError, ValueError):
        return default


def clamp(value, low, high):
    return max(low, min(high, value))


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        log.error("State save failed: %s", exc)


def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram credentials missing.")
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            data={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=15
        )

        if response.status_code == 200:
            return True

        log.error(
            "Telegram error: %s %s",
            response.status_code,
            response.text[:300]
        )

    except requests.RequestException as exc:
        log.error("Telegram connection failed: %s", exc)

    return False


def alert_key(exchange, market, symbol, direction):
    return f"{exchange}:{market}:{symbol}:{direction}"


def can_alert(state, key):
    last = number(state.get(key), 0)

    elapsed = time.time() - last

    return elapsed >= COOLDOWN_HOURS * 3600


def mark_alert(state, key):
    state[key] = time.time()


# =========================
# EXCHANGE CONNECTIONS
# =========================

def create_exchange(exchange_id, market_type):
    exchange_class = getattr(ccxt, exchange_id)

    options = {
        "defaultType": market_type,
        "adjustForTimeDifference": True
    }

    exchange = exchange_class({
        "enableRateLimit": True,
        "timeout": 20000,
        "options": options
    })

    return exchange


def safe_close(exchange):
    try:
        if exchange:
            exchange.close()
    except Exception:
        pass


# =========================
# MARKET DISCOVERY
# =========================

def get_market_map(exchange):
    markets = exchange.load_markets()

    result = {}

    for symbol, market in markets.items():
        if not market.get("active", True):
            continue

        if not market.get("quote") == "USDT":
            continue

        if market.get("spot"):
            market_type = "spot"

        elif market.get("swap"):
            market_type = "future"

        else:
            continue

        base = market.get("base")

        if not base:
            continue

        result[(base, market_type)] = symbol

    return result


def get_common_pairs(spot, future):
    spot_map = get_market_map(spot)
    future_map = get_market_map(future)

    bases = set(
        base for base, kind in spot_map
        if kind == "spot"
    )

    common = []

    for base in bases:
        spot_symbol = spot_map.get((base, "spot"))
        future_symbol = future_map.get((base, "future"))

        if spot_symbol and future_symbol:
            common.append({
                "base": base,
                "spot": spot_symbol,
                "future": future_symbol
            })

    return common


def get_ranked_pairs(spot, future):
    pairs = get_common_pairs(spot, future)

    try:
        spot_tickers = spot.fetch_tickers()
    except Exception as exc:
        log.warning("Spot ticker failure: %s", exc)
        spot_tickers = {}

    try:
        future_tickers = future.fetch_tickers()
    except Exception as exc:
        log.warning("Futures ticker failure: %s", exc)
        future_tickers = {}

    ranked = []

    for pair in pairs:
        spot_ticker = spot_tickers.get(pair["spot"], {})
        future_ticker = future_tickers.get(pair["future"], {})

        spot_volume = number(
            spot_ticker.get("quoteVolume")
        )

        future_volume = number(
            future_ticker.get("quoteVolume")
        )

        combined_volume = spot_volume + future_volume

        if combined_volume < MIN_QUOTE_VOLUME:
            continue

        pair["spot_quote_volume"] = spot_volume
        pair["future_quote_volume"] = future_volume
        pair["combined_volume"] = combined_volume

        ranked.append(pair)

    ranked.sort(
        key=lambda item: item["combined_volume"],
        reverse=True
    )

    return ranked[:MAX_SYMBOLS]


# =========================
# CANDLE ANALYSIS
# =========================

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


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]

        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss

    return 100 - (100 / (1 + rs))


def analyze_candles(exchange, symbol, timeframe):
    candles = exchange.fetch_ohlcv(
        symbol,
        timeframe=timeframe,
        limit=100
    )

    if not candles or len(candles) < 55:
        raise ValueError("Insufficient candle history")

    # Exclude the currently forming candle.
    closed = candles[:-1]

    if len(closed) < 55:
        raise ValueError("Insufficient closed candles")

    closes = [number(row[4]) for row in closed]
    volumes = [number(row[5]) for row in closed]

    last_close = closes[-1]

    e9 = ema(closes, 9)
    e21 = ema(closes, 21)
    e50 = ema(closes, 50)

    current_volume = volumes[-1]
    previous_volumes = volumes[-21:-1]

    avg_volume = (
        sum(previous_volumes) / len(previous_volumes)
        if previous_volumes else 0
    )

    volume_ratio = (
        current_volume / avg_volume
        if avg_volume > 0 else 0
    )

    return {
        "close": last_close,
        "ema9": e9,
        "ema21": e21,
        "ema50": e50,
        "rsi": rsi(closes),
        "volume_ratio": volume_ratio,
        "high": number(closed[-1][2]),
        "low": number(closed[-1][3]),
        "previous_high": max(
            number(row[2]) for row in closed[-21:-1]
        ),
        "previous_low": min(
            number(row[3]) for row in closed[-21:-1]
        ),
        "timestamp": closed[-1][0]
    }


def trend_direction(data):
    if not data:
        return None

    close = data["close"]
    e9 = data["ema9"]
    e21 = data["ema21"]
    e50 = data["ema50"]

    if None in (e9, e21, e50):
        return None

    if close > e9 > e21 > e50:
        return "LONG"

    if close < e9 < e21 < e50:
        return "SHORT"

    return None


# =========================
# TRADE FLOW
# =========================

def analyze_trade_flow(exchange, symbol):
    trades = exchange.fetch_trades(
        symbol,
        limit=300
    )

    cutoff = now_ms() - 15 * 60 * 1000

    recent = [
        trade for trade in trades
        if number(trade.get("timestamp")) >= cutoff
    ]

    if len(recent) < 10:
        raise ValueError("Insufficient recent trades")

    buy_value = 0.0
    sell_value = 0.0

    buckets = [0.0, 0.0, 0.0, 0.0]

    start = cutoff
    bucket_width = (15 * 60 * 1000) / 4

    for trade in recent:
        price = number(trade.get("price"))
        amount = number(trade.get("amount"))

        value = price * amount

        if value <= 0:
            continue

        side = trade.get("side")

        if side == "buy":
            buy_value += value
            signed_value = value

        elif side == "sell":
            sell_value += value
            signed_value = -value

        else:
            continue

        bucket_index = int(
            (number(trade.get("timestamp")) - start)
            / bucket_width
        )

        bucket_index = clamp(bucket_index, 0, 3)

        buckets[int(bucket_index)] += signed_value

    total = buy_value + sell_value

    if total <= 0:
        raise ValueError("No valid trade notional")

    buy_ratio = buy_value / total

    delta = buy_value - sell_value

    progressive = (
        buckets[0] < buckets[1]
        and buckets[1] < buckets[2]
        and buckets[2] < buckets[3]
    )

    return {
        "buy": buy_value,
        "sell": sell_value,
        "total": total,
        "buy_ratio": buy_ratio,
        "delta": delta,
        "progressive": progressive,
        "trade_count": len(recent)
    }


# =========================
# ORDER BOOK
# =========================

def analyze_orderbook(exchange, symbol):
    book = exchange.fetch_order_book(
        symbol,
        limit=50
    )

    bids = book.get("bids", [])
    asks = book.get("asks", [])

    if not bids or not asks:
        raise ValueError("Empty order book")

    def notional(levels):
        total = 0.0

        for level in levels:
            if not isinstance(level, (list, tuple)):
                continue

            if len(level) < 2:
                continue

            price = number(level[0])
            amount = number(level[1])

            if price > 0 and amount > 0:
                total += price * amount

        return total

    bid_value = notional(bids[:20])
    ask_value = notional(asks[:20])

    total = bid_value + ask_value

    if total <= 0:
        raise ValueError("Invalid order book notional")

    return {
        "bid_value": bid_value,
        "ask_value": ask_value,
        "bid_ratio": bid_value / total,
        "ask_ratio": ask_value / total
    }


# =========================
# OPEN INTEREST
# =========================

def analyze_open_interest(exchange, symbol):
    method = getattr(
        exchange,
        "fetch_open_interest_history",
        None
    )

    if not callable(method):
        raise ValueError("OI history unsupported")

    history = method(
        symbol,
        timeframe="5m",
        limit=6
    )

    if not history or len(history) < 2:
        raise ValueError("Insufficient OI history")

    first = history[0]
    last = history[-1]

    def oi_value(item):
        info = item.get("info", {})

        for key in (
            "openInterestValue",
            "openInterestAmount",
            "openInterest"
        ):
            value = item.get(key)

            if value is None:
                value = info.get(key)

            parsed = number(value)

            if parsed > 0:
                return parsed, key

        return None, None

    first_value, first_key = oi_value(first)
    last_value, last_key = oi_value(last)

    if first_value is None or last_value is None:
        raise ValueError("OI value unavailable")

    if first_key != last_key:
        raise ValueError("OI units cannot be verified")

    first_time = number(first.get("timestamp"))
    last_time = number(last.get("timestamp"))

    if last_time <= first_time:
        raise ValueError("Invalid OI timestamps")

    if now_ms() - last_time > 15 * 60 * 1000:
        raise ValueError("Stale OI history")

    change = (
        (last_value - first_value)
        / first_value
    ) * 100

    return {
        "change_pct": change,
        "first": first_value,
        "last": last_value
    }


# =========================
# FUNDING
# =========================

def analyze_funding(exchange, symbol):
    funding = exchange.fetch_funding_rate(symbol)

    rate = number(funding.get("fundingRate"))

    return {
        "rate": rate,
        "available": funding.get("fundingRate") is not None
    }


# =========================
# FAILED BREAKOUT PROXY
# =========================

def failed_breakout(data, direction):
    high = data["high"]
    low = data["low"]
    close = data["close"]

    previous_high = data["previous_high"]
    previous_low = data["previous_low"]

    candle_range = high - low

    if candle_range <= 0:
        return False

    upper_wick = high - close
    lower_wick = close - low

    if direction == "LONG":
        return (
            high > previous_high
            and close < previous_high
            and upper_wick / candle_range > 0.45
        )

    return (
        low < previous_low
        and close > previous_low
        and lower_wick / candle_range > 0.45
    )


# =========================
# SCORING
# =========================

WEIGHTS = {
    "trend": 25,
    "volume": 10,
    "spot_flow": 15,
    "future_flow": 15,
    "book": 10,
    "funding": 5,
    "oi": 5,
    "cross": 5,
    "accumulation": 5,
    "absorption": 5
}


def score_direction(
    direction,
    candles,
    spot_flow,
    future_flow,
    book,
    funding,
    oi
):
    score = 0.0
    coverage = 0.0
    reasons = []

    # Trend: three closed timeframes.
    trend_points = 0

    for timeframe, points in (
        ("15m", 8),
        ("1h", 8),
        ("4h", 9)
    ):
        data = candles.get(timeframe)

        if data is None:
            continue

        coverage += points

        if trend_direction(data) == direction:
            trend_points += points

    score += trend_points

    if trend_points:
        reasons.append(
            f"اتجاه الأطر الزمنية: {trend_points}/25"
        )

    # Volume.
    data_15m = candles.get("15m")

    if data_15m:
        coverage += 10

        ratio = data_15m["volume_ratio"]

        if ratio >= 2:
            score += 10
            reasons.append("ارتفاع قوي في حجم التداول")

        elif ratio >= 1.4:
            score += 7
            reasons.append("ارتفاع ملحوظ في حجم التداول")

        elif ratio >= 1.1:
            score += 4

    # Spot trade flow.
    coverage += 15

    spot_aligned = (
        spot_flow["buy_ratio"] >= 0.56
        if direction == "LONG"
        else spot_flow["buy_ratio"] <= 0.44
    )

    if spot_aligned:
        score += 15
        reasons.append("تدفق التداول الفوري مؤيد للاتجاه")

    # Futures trade flow.
    coverage += 15

    future_aligned = (
        future_flow["buy_ratio"] >= 0.56
        if direction == "LONG"
        else future_flow["buy_ratio"] <= 0.44
    )

    if future_aligned:
        score += 15
        reasons.append("تدفق العقود مؤيد للاتجاه")

    # Order book.
    coverage += 10

    book_aligned = (
        book["bid_ratio"] >= 0.58
        if direction == "LONG"
        else book["ask_ratio"] >= 0.58
    )

    if book_aligned:
        score += 10
        reasons.append("ميزان دفتر الأوامر يميل للاتجاه")

    # Funding is contextual, not a standalone signal.
    coverage += 5

    rate = funding["rate"]

    if direction == "LONG" and rate < 0:
        score += 5
        reasons.append("تمويل سلبي مع اتجاه صاعد")

    elif direction == "SHORT" and rate > 0:
        score += 5
        reasons.append("تمويل إيجابي مع اتجاه هابط")

    # OI is useful only when aligned with trade flow.
    coverage += 5

    oi_change = oi["change_pct"]

    if (
        oi_change > 0.5
        and spot_aligned
        and future_aligned
    ):
        score += 5
        reasons.append("ارتفاع العقود المفتوحة مع تدفق مؤيد")

    # Cross-market confirmation.
    coverage += 5

    if spot_aligned and future_aligned:
        score += 5
        reasons.append("توافق السوق الفوري والعقود")

    # Progressive trade flow.
    coverage += 5

    if (
        spot_flow["progressive"]
        and direction == "LONG"
    ):
        score += 5
        reasons.append("تدرج إيجابي في تدفق الصفقات الفورية")

    elif (
        not spot_flow["progressive"]
        and direction == "SHORT"
        and spot_flow["delta"] < 0
    ):
        score += 5
        reasons.append("تدرج سلبي في تدفق الصفقات الفورية")

    # Approximate absorption proxy.
    coverage += 5

    if (
        direction == "LONG"
        and spot_flow["buy_ratio"] > 0.55
        and data_15m
        and data_15m["close"] >= data_15m["previous_low"]
    ):
        score += 5
        reasons.append("مؤشر تقريبي على امتصاص ضغط البيع")

    elif (
        direction == "SHORT"
        and spot_flow["buy_ratio"] < 0.45
        and data_15m
        and data_15m["close"] <= data_15m["previous_high"]
    ):
        score += 5
        reasons.append("مؤشر تقريبي على امتصاص ضغط الشراء")

    # Failed breakout penalty.
    trap = (
        failed_breakout(data_15m, direction)
        if data_15m else False
    )

    if trap:
        score -= 20
        reasons.append(
            "تحذير: احتمال اختراق فاشل من بيانات الشموع"
        )

    return {
        "score": round(clamp(score, 0, 100), 1),
        "coverage": round(coverage / 100, 2),
        "reasons": reasons,
        "trap": trap,
        "spot_aligned": spot_aligned,
        "future_aligned": future_aligned
    }


# =========================
# DATA COLLECTION
# =========================

def collect_market_data(spot, future, pair):
    candles = {}

    for timeframe in TIMEFRAMES:
        candles[timeframe] = analyze_candles(
            future,
            pair["future"],
            timeframe
        )

    spot_flow = analyze_trade_flow(
        spot,
        pair["spot"]
    )

    future_flow = analyze_trade_flow(
        future,
        pair["future"]
    )

    book = analyze_orderbook(
        future,
        pair["future"]
    )

    oi = analyze_open_interest(
        future,
        pair["future"]
    )

    funding = analyze_funding(
        future,
        pair["future"]
    )

    return {
        "candles": candles,
        "spot_flow": spot_flow,
        "future_flow": future_flow,
        "book": book,
        "oi": oi,
        "funding": funding
    }


# =========================
# ALERT GENERATION
# =========================

def build_alert(
    exchange_id,
    pair,
    direction,
    result,
    data
):
    candles = data["candles"]
    current = candles["15m"]

    spot_flow = data["spot_flow"]
    future_flow = data["future_flow"]

    reasons = "\n".join(
        f"• {reason}"
        for reason in result["reasons"]
    )

    return f"""
🎯 SAYYAD HAMZA X V7

📡 المنصة: {exchange_id.upper()}
🪙 العملة: {pair["base"]}/USDT
📊 السوق: Spot + Futures

📍 الاتجاه المحتمل: {direction}
⭐ التقييم: {result["score"]}/100
📡 تغطية البيانات: {result["coverage"] * 100:.0f}%

💰 السعر المرجعي: {current["close"]:.8g}

📈 تدفق Spot:
شراء: {spot_flow["buy_ratio"] * 100:.1f}%
بيع: {(1 - spot_flow["buy_ratio"]) * 100:.1f}%

📉 تدفق Futures:
شراء: {future_flow["buy_ratio"] * 100:.1f}%
بيع: {(1 - future_flow["buy_ratio"]) * 100:.1f}%

📊 تغير OI: {data["oi"]["change_pct"]:.2f}%
💵 Funding: {data["funding"]["rate"]:.6f}

🔍 أسباب الإشارة:
{reasons}

⚠️ هذه إشارة مراقبة وليست ضماناً للحركة.
لا يوجد تنفيذ صفقات آلي.

🕒 {utc_now()}
""".strip()


# =========================
# SCAN ONE EXCHANGE
# =========================

def scan_exchange(exchange_id, state):
    spot = None
    future = None

    log.info("Starting exchange: %s", exchange_id)

    try:
        spot = create_exchange(
            exchange_id,
            "spot"
        )

        future = create_exchange(
            exchange_id,
            "swap"
        )

        pairs = get_ranked_pairs(spot, future)

        log.info(
            "%s: %s eligible pairs",
            exchange_id,
            len(pairs)
        )

        for pair in pairs:
            try:
                data = collect_market_data(
                    spot,
                    future,
                    pair
                )

                # Both Spot and Futures flow are mandatory.
                if not data["spot_flow"] or not data["future_flow"]:
                    continue

                for direction in ("LONG", "SHORT"):
                    result = score_direction(
                        direction,
                        data["candles"],
                        data["spot_flow"],
                        data["future_flow"],
                        data["book"],
                        data["funding"],
                        data["oi"]
                    )

                    score = result["score"]
                    coverage = result["coverage"]

                    log.info(
                        "%s %s %s score=%.1f coverage=%.2f",
                        exchange_id,
                        pair["base"],
                        direction,
                        score,
                        coverage
                    )

                    if coverage < MIN_COVERAGE:
                        continue

                    if score < MIN_SCORE:
                        continue

                    if result["trap"]:
                        continue

                    if not result["spot_aligned"]:
                        continue

                    if not result["future_aligned"]:
                        continue

                    key = alert_key(
                        exchange_id,
                        "SPOT+FUTURE",
                        pair["base"],
                        direction
                    )

                    if not can_alert(state, key):
                        continue

                    message = build_alert(
                        exchange_id,
                        pair,
                        direction,
                        result,
                        data
                    )

                    if telegram(message):
                        mark_alert(state, key)
                        save_state(state)

            except Exception as exc:
                log.warning(
                    "%s %s skipped: %s",
                    exchange_id,
                    pair["base"],
                    str(exc)[:180]
                )

    except Exception as exc:
        log.error(
            "%s unavailable: %s",
            exchange_id,
            str(exc)[:250]
        )

    finally:
        safe_close(spot)
        safe_close(future)


# =========================
# MAIN
# =========================

def main():
    log.info("=" * 55)
    log.info("SAYYAD HAMZA X V7 STARTED")
    log.info("Mode: MONITORING ONLY")
    log.info("Minimum score: %s", MIN_SCORE)
    log.info("Minimum coverage: %s", MIN_COVERAGE)
    log.info("Exchanges: %s", ", ".join(EXCHANGE_IDS))
    log.info("=" * 55)

    state = load_state()

    for exchange_id in EXCHANGE_IDS:
        scan_exchange(
            exchange_id,
            state
        )

        save_state(state)

    log.info("Scan completed: %s", utc_now())


if __name__ == "__main__":
    main()
