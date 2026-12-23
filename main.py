
"""
SAYYAD HAMZA X V5
Spot + Futures Cross-Market Whale Intelligence Scanner

Monitoring only. No order execution.
Exchanges: OKX, Gate.io, Bybit
"""

import os
import time
import logging
import traceback
from datetime import datetime, timezone

import ccxt
import requests


# =========================================================
# CONFIGURATION
# =========================================================

BOT_NAME = "SAYYAD HAMZA X V5"

MIN_SCORE = int(os.getenv("MIN_SCORE", "75"))
MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "12"))
MIN_QUOTE_VOLUME = float(os.getenv("MIN_QUOTE_VOLUME", "1000000"))

TIMEFRAMES = ["15m", "1h", "4h"]
CANDLE_LIMIT = 60
TRADE_LIMIT = 150
ORDERBOOK_LIMIT = 20

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

EXCHANGE_IDS = ["okx", "gateio", "bybit"]

SENT_ALERTS = set()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger(BOT_NAME)


# =========================================================
# GENERAL HELPERS
# =========================================================

def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def number(value, default=0.0):
    try:
        result = float(value)
        if result != result or result in (float("inf"), float("-inf")):
            return default
        return result
    except (TypeError, ValueError):
        return default


def percentage_change(new, old):
    if not old:
        return None
    return ((new - old) / abs(old)) * 100


def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.info("Telegram not configured. Message printed locally.")
        print(message)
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
            timeout=20
        )
        response.raise_for_status()
        return True
    except Exception as exc:
        log.error("Telegram error: %s", exc)
        return False


# =========================================================
# EXCHANGE CONNECTIONS
# =========================================================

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

    exchange.load_markets()
    return exchange


def market_map(exchange, market_type):
    result = {}

    for symbol, market in exchange.markets.items():
        if not market.get("active", True):
            continue

        if market.get("quote") != "USDT":
            continue

        if market_type == "spot":
            if not market.get("spot"):
                continue

        elif market_type == "swap":
            if not market.get("swap"):
                continue
            if not market.get("linear"):
                continue
            if market.get("settle") != "USDT":
                continue

        base = market.get("base")

        if not base:
            continue

        result[base] = symbol

    return result


# =========================================================
# MARKET UNIVERSE
# =========================================================

def get_universe(spot, futures):
    spot_symbols = market_map(spot, "spot")
    futures_symbols = market_map(futures, "swap")

    common_bases = set(spot_symbols) & set(futures_symbols)

    if not common_bases:
        return []

    try:
        spot_tickers = spot.fetch_tickers()
    except Exception as exc:
        log.error("Spot tickers unavailable: %s", exc)
        return []

    try:
        futures_tickers = futures.fetch_tickers()
    except Exception as exc:
        log.error("Futures tickers unavailable: %s", exc)
        return []

    ranked = []

    for base in common_bases:
        spot_symbol = spot_symbols[base]
        futures_symbol = futures_symbols[base]

        st = spot_tickers.get(spot_symbol, {})
        ft = futures_tickers.get(futures_symbol, {})

        spot_volume = number(st.get("quoteVolume"))
        futures_volume = number(ft.get("quoteVolume"))

        combined_volume = spot_volume + futures_volume

        if combined_volume < MIN_QUOTE_VOLUME:
            continue

        ranked.append({
            "base": base,
            "spot_symbol": spot_symbol,
            "futures_symbol": futures_symbol,
            "volume": combined_volume
        })

    ranked.sort(key=lambda item: item["volume"], reverse=True)

    return ranked[:MAX_SYMBOLS]


# =========================================================
# CANDLE ANALYSIS
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = (value * multiplier) + (
            result * (1 - multiplier)
        )

    return result


def rsi(values, period=14):
    if len(values) <= period:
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


def analyze_timeframe(exchange, symbol, timeframe):
    try:
        candles = exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            limit=CANDLE_LIMIT
        )

        if len(candles) < 30:
            return None

        closes = [number(c[4]) for c in candles]
        volumes = [number(c[5]) for c in candles]

        last_price = closes[-1]
        fast = ema(closes, 9)
        slow = ema(closes, 21)

        if not fast or not slow:
            return None

        previous_volume = sum(volumes[-21:-1]) / 20
        current_volume = volumes[-1]

        volume_ratio = (
            current_volume / previous_volume
            if previous_volume > 0 else 0
        )

        momentum = percentage_change(
            closes[-1], closes[-5]
        )

        current_rsi = rsi(closes)

        bullish = fast > slow and last_price > slow
        bearish = fast < slow and last_price < slow

        return {
            "price": last_price,
            "ema_fast": fast,
            "ema_slow": slow,
            "volume_ratio": volume_ratio,
            "momentum": momentum,
            "rsi": current_rsi,
            "bullish": bullish,
            "bearish": bearish
        }

    except Exception as exc:
        log.warning(
            "Candle error %s %s: %s",
            symbol, timeframe, exc
        )
        return None


def analyze_market_timeframes(exchange, symbol):
    results = {}

    for timeframe in TIMEFRAMES:
        data = analyze_timeframe(
            exchange, symbol, timeframe
        )

        if data:
            results[timeframe] = data

    return results


# =========================================================
# PUBLIC TRADE FLOW
# =========================================================

def get_trade_flow(exchange, symbol):
    try:
        trades = exchange.fetch_trades(
            symbol,
            limit=TRADE_LIMIT
        )

        buy_value = 0.0
        sell_value = 0.0
        buy_count = 0
        sell_count = 0

        for trade in trades:
            price = number(trade.get("price"))
            amount = number(trade.get("amount"))
            value = price * amount

            side = trade.get("side")

            if side == "buy":
                buy_value += value
                buy_count += 1

            elif side == "sell":
                sell_value += value
                sell_count += 1

        total = buy_value + sell_value

        if total <= 0:
            return None

        return {
            "buy_value": buy_value,
            "sell_value": sell_value,
            "buy_ratio": buy_value / total,
            "sell_ratio": sell_value / total,
            "buy_count": buy_count,
            "sell_count": sell_count,
            "total_value": total
        }

    except Exception as exc:
        log.warning("Trade flow unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# OPEN INTEREST
# =========================================================

def get_oi_change(exchange, symbol):
    if not exchange.has.get("fetchOpenInterestHistory"):
        return None

    try:
        history = exchange.fetch_open_interest_history(
            symbol,
            timeframe="1h",
            limit=3
        )

        if len(history) < 2:
            return None

        def oi_value(item):
            info = item.get("info", {})

            for key in (
                "openInterestValue",
                "openInterestAmount",
                "openInterest"
            ):
                value = number(
                    item.get(key, info.get(key))
                )
                if value > 0:
                    return value

            return None

        first = oi_value(history[-2])
        last = oi_value(history[-1])

        if first is None or last is None:
            return None

        return percentage_change(last, first)

    except Exception as exc:
        log.warning("OI unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# FUNDING RATE
# =========================================================

def get_funding(exchange, symbol):
    if not exchange.has.get("fetchFundingRate"):
        return None

    try:
        result = exchange.fetch_funding_rate(symbol)

        rate = result.get("fundingRate")

        if rate is None:
            rate = result.get("info", {}).get("fundingRate")

        if rate is None:
            return None

        return number(rate)

    except Exception as exc:
        log.warning("Funding unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# ORDER BOOK
# =========================================================

def get_orderbook(exchange, symbol):
    try:
        book = exchange.fetch_order_book(
            symbol,
            limit=ORDERBOOK_LIMIT
        )

        def side_value(levels):
            total = 0.0

            for level in (levels or [])[:10]:
                try:
                    price = number(level[0])
                    amount = number(level[1])
                    total += price * amount
                except (IndexError, TypeError):
                    continue

            return total

        bids = side_value(book.get("bids"))
        asks = side_value(book.get("asks"))
        total = bids + asks

        if total <= 0:
            return None

        return {
            "bid_value": bids,
            "ask_value": asks,
            "imbalance": (bids - asks) / total
        }

    except Exception as exc:
        log.warning("Order book unavailable %s: %s", symbol, exc)
        return None


# =========================================================
# ABSORPTION PROXY
# =========================================================

def detect_absorption(candles, flow):
    if not candles or not flow:
        return None

    data = candles.get("15m")

    if not data:
        return None

    momentum = data.get("momentum") or 0
    buy_ratio = flow.get("buy_ratio", 0.5)
    sell_ratio = flow.get("sell_ratio", 0.5)

    # Proxy only: not proof of hidden institutional orders.
    if buy_ratio >= 0.60 and momentum <= 0.3:
        return "BUY_PRESSURE_WITH_WEAK_PRICE_RESPONSE"

    if sell_ratio >= 0.60 and momentum >= -0.3:
        return "SELL_PRESSURE_WITH_WEAK_PRICE_RESPONSE"

    return None


# =========================================================
# SCORING ENGINE
# =========================================================

def calculate_score(direction, spot_data, futures_data,
                    spot_flow, futures_flow, oi,
                    funding, spot_book, futures_book,
                    absorption):

    score = 0
    reasons = []

    bullish = direction == "LONG"

    def award(condition, points, reason):
        nonlocal score

        if condition:
            score += points
            reasons.append(reason)

    # 1. Multi-timeframe trend: 15 points
    spot_trends = [
        d["bullish"] if bullish else d["bearish"]
        for d in spot_data.values()
    ]

    futures_trends = [
        d["bullish"] if bullish else d["bearish"]
        for d in futures_data.values()
    ]

    trend_count = sum(spot_trends) + sum(futures_trends)

    award(
        trend_count >= 4,
        15,
        "توافق اتجاه عدة أطر زمنية"
    )

    # 2. Volume confirmation: 10 points
    volume_values = []

    for data in list(spot_data.values()) + list(futures_data.values()):
        volume_values.append(data["volume_ratio"])

    strong_volume = any(v >= 1.5 for v in volume_values)

    award(
        strong_volume,
        10,
        "ارتفاع حجم التداول مقارنة بمتوسطه"
    )

    # 3. Spot trade flow: 12 points
    if spot_flow:
        ratio = (
            spot_flow["buy_ratio"]
            if bullish else spot_flow["sell_ratio"]
        )

        award(
            ratio >= 0.60,
            12,
            "تدفق تداول فوري يميل إلى اتجاه الإشارة"
        )

    # 4. Futures trade flow: 12 points
    if futures_flow:
        ratio = (
            futures_flow["buy_ratio"]
            if bullish else futures_flow["sell_ratio"]
        )

        award(
            ratio >= 0.60,
            12,
            "تدفق تداول العقود يميل إلى اتجاه الإشارة"
        )

    # 5. Open interest change: 10 points
    if oi is not None:
        award(
            oi >= 1.0 if bullish else oi <= -1.0,
            10,
            "تغير الفائدة المفتوحة يدعم الاتجاه"
        )

    # 6. Funding: 5 points
    if funding is not None:
        award(
            funding < 0 if bullish else funding > 0,
            5,
            "معدل التمويل في الجانب المقابل"
        )

    # 7. Spot / Futures cross-market agreement: 10
    if spot_flow and futures_flow:
        spot_ratio = (
            spot_flow["buy_ratio"]
            if bullish else spot_flow["sell_ratio"]
        )
        futures_ratio = (
            futures_flow["buy_ratio"]
            if bullish else futures_flow["sell_ratio"]
        )

        award(
            spot_ratio >= 0.55 and futures_ratio >= 0.55,
            10,
            "توافق تدفق السوق الفوري والعقود"
        )

    # 8. Order book: 10 points
    if spot_book and futures_book:
        spot_imbalance = spot_book["imbalance"]
        futures_imbalance = futures_book["imbalance"]

        award(
            spot_imbalance >= 0.15 and futures_imbalance >= 0.15
            if bullish else
            spot_imbalance <= -0.15 and futures_imbalance <= -0.15,
            10,
            "اختلال دفتر الأوامر يدعم الاتجاه"
        )

    # 9. Absorption proxy: 6 points
    award(
        absorption == (
            "BUY_PRESSURE_WITH_WEAK_PRICE_RESPONSE"
            if bullish else
            "SELL_PRESSURE_WITH_WEAK_PRICE_RESPONSE"
        ),
        6,
        "ظهور نمط ضغط تداول مع استجابة سعرية ضعيفة"
    )

    # 10. Momentum: 10 points
    momentum_values = []

    for data in list(spot_data.values()) + list(futures_data.values()):
        momentum = data.get("momentum")

        if momentum is not None:
            momentum_values.append(momentum)

    if momentum_values:
        average_momentum = sum(momentum_values) / len(momentum_values)

        award(
            average_momentum > 0.3 if bullish else average_momentum < -0.3,
            10,
            "زخم سعري متوافق مع الاتجاه"
        )

    return min(score, 100), reasons


# =========================================================
# SYMBOL ANALYSIS
# =========================================================

def analyze_symbol(spot, futures, item):
    spot_symbol = item["spot_symbol"]
    futures_symbol = item["futures_symbol"]

    spot_data = analyze_market_timeframes(
        spot, spot_symbol
    )

    futures_data = analyze_market_timeframes(
        futures, futures_symbol
    )

    if not spot_data or not futures_data:
        return None

    spot_flow = get_trade_flow(spot, spot_symbol)
    futures_flow = get_trade_flow(futures, futures_symbol)

    oi = get_oi_change(futures, futures_symbol)
    funding = get_funding(futures, futures_symbol)

    spot_book = get_orderbook(spot, spot_symbol)
    futures_book = get_orderbook(futures, futures_symbol)

    absorption = detect_absorption(
        spot_data, spot_flow
    )

    price = (
        futures_data.get("15m", {}).get("price")
        or spot_data.get("15m", {}).get("price")
    )

    results = []

    for direction in ("LONG", "SHORT"):
        score, reasons = calculate_score(
            direction,
            spot_data,
            futures_data,
            spot_flow,
            futures_flow,
            oi,
            funding,
            spot_book,
            futures_book,
            absorption
        )

        results.append({
            "exchange": spot.id,
            "symbol": spot_symbol,
            "futures_symbol": futures_symbol,
            "direction": direction,
            "score": score,
            "price": price,
            "oi_change": oi,
            "funding": funding,
            "spot_buy_ratio": (
                spot_flow["buy_ratio"] if spot_flow else None
            ),
            "futures_buy_ratio": (
                futures_flow["buy_ratio"] if futures_flow else None
            ),
            "absorption": absorption,
            "reasons": reasons
        })

    return results


# =========================================================
# ARABIC ALERT
# =========================================================

def format_percent(value):
    if value is None:
        return "غير متاح"
    return f"{value:.2f}%"


def build_signal_message(signal):
    direction = (
        "شراء محتمل LONG"
        if signal["direction"] == "LONG"
        else "بيع محتمل SHORT"
    )

    reasons = "\n".join(
        f"• {reason}"
        for reason in signal["reasons"]
    )

    return (
        f"🎯 {BOT_NAME}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"المنصة: {signal['exchange'].upper()}\n"
        f"العملة: {signal['symbol']}\n"
        f"الاتجاه: {direction}\n"
        f"التقييم: {signal['score']}/100\n"
        f"السعر: {signal['price']}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📊 أدلة السوق:\n"
        f"Spot Buy Ratio: "
        f"{format_percent(signal['spot_buy_ratio'] * 100 if signal['spot_buy_ratio'] is not None else None)}\n"
        f"Futures Buy Ratio: "
        f"{format_percent(signal['futures_buy_ratio'] * 100 if signal['futures_buy_ratio'] is not None else None)}\n"
        f"OI Change: {format_percent(signal['oi_change'])}\n"
        f"Funding: "
        f"{signal['funding'] if signal['funding'] is not None else 'غير متاح'}\n"
        f"Absorption Proxy: {signal['absorption'] or 'غير ظاهر'}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🧠 أسباب التقييم:\n"
        f"{reasons or 'لا توجد أدلة كافية'}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ مراقبة فقط، لا يوجد تنفيذ صفقات.\n"
        f"⚠️ تدفق الصفقات عينة عامة وليس تحديداً لهوية الحيتان.\n"
        f"الوقت: {now_utc()}"
    )


# =========================================================
# EXCHANGE SCANNER
# =========================================================

def scan_exchange(exchange_id):
    spot = None
    futures = None
    signals = []

    try:
        log.info("Connecting to %s Spot...", exchange_id)
        spot = create_exchange(exchange_id, "spot")

        log.info("Connecting to %s Futures...", exchange_id)
        futures = create_exchange(exchange_id, "swap")

        universe = get_universe(spot, futures)

        log.info(
            "%s: %s common Spot/Futures symbols",
            exchange_id,
            len(universe)
        )

        for index, item in enumerate(universe, 1):
            try:
                log.info(
                    "%s scanning %s/%s: %s",
                    exchange_id,
                    index,
                    len(universe),
                    item["base"]
                )

                results = analyze_symbol(
                    spot,
                    futures,
                    item
                )

                if not results:
                    continue

                for signal in results:
                    signals.append(signal)

                    if signal["score"] < MIN_SCORE:
                        continue

                    key = (
                        signal["exchange"],
                        signal["symbol"],
                        signal["direction"]
                    )

                    if key in SENT_ALERTS:
                        continue

                    message = build_signal_message(signal)

                    if send_telegram(message):
                        SENT_ALERTS.add(key)

                time.sleep(0.2)

            except Exception as exc:
                log.error(
                    "Symbol error %s: %s",
                    item["base"],
                    exc
                )

    except Exception as exc:
        log.error(
            "%s connection/scanning failed: %s",
            exchange_id,
            exc
        )

    finally:
        for client in (spot, futures):
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    return signals


# =========================================================
# RADAR REPORT
# =========================================================

def send_radar_report(all_signals):
    ranked = sorted(
        all_signals,
        key=lambda item: item["score"],
        reverse=True
    )

    top = ranked[:10]

    lines = [
        f"📡 {BOT_NAME} - تقرير الرادار",
        f"الوقت: {now_utc()}",
        f"عدد التحليلات: {len(all_signals)}",
        f"حد التنبيه: {MIN_SCORE}/100",
        "━━━━━━━━━━━━━━━━━━"
    ]

    if not top:
        lines.append("لم تتوفر تحليلات كافية في هذه الجولة.")
    else:
        for item in top:
            lines.append(
                f"{item['exchange'].upper()} | "
                f"{item['symbol']} | "
                f"{item['direction']} | "
                f"{item['score']}/100"
            )

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "النظام يعمل بوضع المراقبة فقط.",
        "لا توجد صفقات آلية.",
        "النتائج ليست ضماناً لحركة السعر."
    ])

    send_telegram("\n".join(lines))


# =========================================================
# MAIN
# =========================================================

def main():
    log.info("=" * 55)
    log.info("%s STARTED", BOT_NAME)
    log.info("Mode: SPOT + FUTURES")
    log.info("Execution: DISABLED")
    log.info("Minimum score: %s", MIN_SCORE)
    log.info("=" * 55)

    all_signals = []
    working_exchanges = 0

    for exchange_id in EXCHANGE_IDS:
        log.info("Starting exchange: %s", exchange_id)

        signals = scan_exchange(exchange_id)

        if signals:
            working_exchanges += 1
            all_signals.extend(signals)

    send_radar_report(all_signals)

    log.info("=" * 55)
    log.info("SCAN COMPLETED")
    log.info("Working exchanges: %s", working_exchanges)
    log.info("Total analyzed results: %s", len(all_signals))
    log.info("Alerts threshold: %s", MIN_SCORE)
    log.info("=" * 55)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.error("FATAL ERROR:\n%s", traceback.format_exc())
        raise
