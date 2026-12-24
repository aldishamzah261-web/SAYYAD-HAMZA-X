import os
import logging
import statistics

import ccxt
import requests

# ==========================================
# SAYYAD HAMZA X V9 - MONITORING ONLY
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("SAYYAD_V9")

TOKEN = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

EXCHANGES = os.getenv("EXCHANGES", "okx,gate").split(",")

MAX_SYMBOLS = int(os.getenv("MAX_SYMBOLS", "50"))
MIN_SCORE = float(os.getenv("MIN_SCORE", "75"))


def send_telegram(message):

    if not TOKEN or not CHAT_ID:
        log.warning("TELEGRAM CONFIG MISSING")
        return False

    try:

        response = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": message
            },
            timeout=20
        )

        response.raise_for_status()

        log.info("TELEGRAM SENT SUCCESSFULLY")

        return True

    except Exception as error:

        log.error("TELEGRAM ERROR: %s", error)

        return False


def get_candles(exchange, symbol, timeframe):

    candles = exchange.fetch_ohlcv(
        symbol,
        timeframe=timeframe,
        limit=65
    )

    # استبعاد الشمعة الحالية غير المكتملة
    candles = candles[:-1]

    if len(candles) < 30:
        raise ValueError(
            f"INSUFFICIENT CANDLES {timeframe}"
        )

    return candles


def get_trend(candles):

    closes = [c[4] for c in candles]

    ema_fast = sum(closes[-9:]) / 9
    ema_slow = sum(closes[-21:]) / 21

    if ema_fast > ema_slow:
        return 1

    return -1


def get_volume_ratio(candles):

    volumes = [c[5] for c in candles]

    average_volume = statistics.median(
        volumes[-21:-1]
    )

    if average_volume <= 0:
        return 0

    return volumes[-1] / average_volume


def get_trade_flow(exchange, symbol):

    try:

        trades = exchange.fetch_trades(
            symbol,
            limit=200
        )

        values = []

        for trade in trades:

            price = trade.get("price")
            amount = trade.get("amount")

            if price and amount:
                values.append(price * amount)

        if len(values) < 10:
            return None

        threshold = statistics.quantiles(
            values,
            n=10
        )[8]

        buy = 0
        sell = 0

        large_buy = 0
        large_sell = 0

        for trade in trades:

            price = trade.get("price")
            amount = trade.get("amount")

            if not price or not amount:
                continue

            value = price * amount
            side = trade.get("side")

            if side == "buy":

                buy += value

                if value >= threshold:
                    large_buy += value

            elif side == "sell":

                sell += value

                if value >= threshold:
                    large_sell += value

        total = buy + sell

        if total <= 0:
            return None

        return {

            "buy_ratio": buy / total,

            "large_pressure": (
                large_buy - large_sell
            ) / total

        }

    except Exception as error:

        log.warning(
            "%s FLOW ERROR: %s",
            symbol,
            error
        )

        return None


def get_oi_change(exchange, symbol):

    try:

        history = exchange.fetch_open_interest_history(
            symbol,
            timeframe="1h",
            limit=4
        )

        values = []

        for item in history:

            value = item.get("openInterestValue")

            if value is None:
                value = item.get("openInterestAmount")

            if value is not None:
                values.append(float(value))

        if len(values) < 2:
            return None

        if values[-2] == 0:
            return None

        return (
            values[-1] / values[-2] - 1
        ) * 100

    except Exception as error:

        log.warning(
            "%s OI ERROR: %s",
            symbol,
            error
        )

        return None


def get_orderbook(exchange, symbol):

    try:

        book = exchange.fetch_order_book(
            symbol,
            limit=20
        )

        bids = book.get("bids", [])
        asks = book.get("asks", [])

        if not bids or not asks:
            return None

        mid = (
            bids[0][0] + asks[0][0]
        ) / 2

        bid_value = sum(
            price * amount
            for price, amount in bids
            if price >= mid * 0.995
        )

        ask_value = sum(
            price * amount
            for price, amount in asks
            if price <= mid * 1.005
        )

        total = bid_value + ask_value

        if total <= 0:
            return None

        return bid_value / total

    except Exception as error:

        log.warning(
            "%s ORDERBOOK ERROR: %s",
            symbol,
            error
        )

        return None


def analyze_symbol(exchange, symbol):

    candles_15m = get_candles(
        exchange, symbol, "15m"
    )

    candles_1h = get_candles(
        exchange, symbol, "1h"
    )

    candles_4h = get_candles(
        exchange, symbol, "4h"
    )

    trends = [

        get_trend(candles_15m),

        get_trend(candles_1h),

        get_trend(candles_4h)

    ]

    volume_ratio = get_volume_ratio(
        candles_15m
    )

    flow = get_trade_flow(
        exchange, symbol
    )

    oi_change = get_oi_change(
        exchange, symbol
    )

    orderbook = get_orderbook(
        exchange, symbol
    )

    coverage = sum(

        item is not None

        for item in [

            flow,
            oi_change,
            orderbook

        ]

    ) / 3

    results = {}

    for direction, sign in [

        ("LONG", 1),

        ("SHORT", -1)

    ]:

        score = 0

        reasons = []

        gaps = []

        aligned = trends.count(sign)

        # توافق الأطر الزمنية

        score += aligned * 10

        if aligned == 3:

            reasons.append(
                "توافق الأطر الزمنية الثلاثة"
            )

        else:

            gaps.append(
                "ضعف توافق الأطر الزمنية"
            )

        # الحجم

        if volume_ratio >= 1.3:

            score += 10

            reasons.append(
                "ارتفاع الحجم"
            )

        else:

            gaps.append(
                "الحجم غير كافٍ"
            )

        # تدفق الصفقات

        if flow is not None:

            pressure = (

                flow["buy_ratio"]

                if direction == "LONG"

                else 1 - flow["buy_ratio"]

            )

            if pressure >= 0.55:

                score += 20

                reasons.append(
                    "ضغط صفقات في اتجاه الإشارة"
                )

            else:

                gaps.append(
                    "ضعف ضغط الصفقات"
                )

            # الصفقات الكبيرة نسبياً

            if flow["large_pressure"] * sign > 0.10:

                score += 10

                reasons.append(
                    "ميل الصفقات الكبيرة للاتجاه"
                )

        else:

            gaps.append(
                "بيانات الصفقات مفقودة"
            )

        # العقود المفتوحة

        if oi_change is not None:

            if (

                oi_change > 0.5

                and flow is not None

                and (

                    flow["buy_ratio"] - 0.5

                ) * sign > 0

            ):

                score += 20

                reasons.append(
                    "ارتفاع OI مع ضغط الصفقات"
                )

            else:

                gaps.append(
                    "لا يوجد تأكيد من OI"
                )

        else:

            gaps.append(
                "بيانات OI مفقودة"
            )

        # دفتر الأوامر

        if orderbook is not None:

            if (

                orderbook - 0.5

            ) * sign > 0.10:

                score += 10

                reasons.append(
                    "ميل دفتر الأوامر للاتجاه"
                )

        else:

            gaps.append(
                "بيانات دفتر الأوامر مفقودة"
            )

        # توافق الاتجاه والحجم

        if aligned == 3 and volume_ratio >= 1.3:

            score += 10

        results[direction] = {

            "symbol": symbol,

            "price": candles_15m[-1][4],

            "score": score,

            "coverage": coverage,

            "reasons": reasons,

            "gaps": gaps

        }

    return results


def build_report(
    exchange_name,
    direction,
    results
):

    ranked = sorted(

        results,

        key=lambda item: item["score"],

        reverse=True

    )

    message = (

        f"🔎 صياد حمزة X V9\n"

        f"RADAR {direction}\n"

        f"المنصة: {exchange_name.upper()}\n"

        f"العقود المحللة: {len(results)}\n"

    )

    for item in ranked[:10]:

        message += (

            "━━━━━━━━━━━━\n"

            f"{item['symbol']} | "

            f"{item['score']}/100\n"

            f"السعر: {item['price']:.10g}\n"

            f"اكتمال البيانات: "

            f"{item['coverage']:.0%}\n"

            "الأدلة: "

            + (

                "، ".join(item["reasons"])

                or "لا توجد"

            )

            + "\n"

            "النواقص: "

            + (

                "، ".join(item["gaps"])

                or "لا توجد"

            )

            + "\n"

        )

    signals = sum(

        item["score"] >= MIN_SCORE

        for item in results

    )

    message += (

        f"\nعدد النتائج فوق "

        f"{MIN_SCORE:g}: {signals}\n"

        "وضع التشغيل: مراقبة فقط"

    )

    return message


def run_exchange(exchange_name):

    log.info(
        "%s CONNECTING",
        exchange_name.upper()
    )

    exchange_class = getattr(
        ccxt,
        exchange_name
    )

    exchange = exchange_class({

        "enableRateLimit": True,

        "timeout": 15000,

        "options": {

            "defaultType": "swap"

        }

    })

    markets = exchange.load_markets()

    log.info(
        "%s CONNECTED",
        exchange_name.upper()
    )

    symbols = [

        symbol

        for symbol, market in markets.items()

        if market.get("active")

        and market.get("swap")

        and market.get("quote") == "USDT"

    ]

    # ترتيب OKX حسب حجم التداول
    # عندما تكون بيانات الحجم متاحة

    if exchange_name == "okx":

        def get_market_volume(symbol):

            info = markets[symbol].get(
                "info", {}
            )

            try:

                return float(

                    info.get("volCcy24h") or 0

                )

            except (TypeError, ValueError):

                return 0

        symbols.sort(

            key=get_market_volume,

            reverse=True

        )

    selected = symbols[:MAX_SYMBOLS]

    log.info(

        "%s AVAILABLE=%s SELECTED=%s",

        exchange_name.upper(),

        len(symbols),

        len(selected)

    )

    long_results = []

    short_results = []

    for index, symbol in enumerate(
        selected, start=1
    ):

        try:

            log.info(

                "%s ANALYZING %s/%s %s",

                exchange_name.upper(),

                index,

                len(selected),

                symbol

            )

            results = analyze_symbol(
                exchange,
                symbol
            )

            long_results.append(
                results["LONG"]
            )

            short_results.append(
                results["SHORT"]
            )

            log.info(

                "%s LONG=%s SHORT=%s",

                symbol,

                results["LONG"]["score"],

                results["SHORT"]["score"]

            )

        except Exception as error:

            log.warning(

                "%s ANALYSIS FAILED: %s",

                symbol,

                error

            )

    log.info(

        "%s ANALYZED=%s",

        exchange_name.upper(),

        len(long_results)

    )

    # إرسال LONG وSHORT بشكل منفصل

    for direction, results in [

        ("LONG", long_results),

        ("SHORT", short_results)

    ]:

        report = build_report(

            exchange_name,

            direction,

            results

        )

        log.info(

            "%s RADAR %s SENDING",

            exchange_name.upper(),

            direction

        )

        sent = send_telegram(report)

        log.info(

            "%s RADAR %s SENT=%s",

            exchange_name.upper(),

            direction,

            sent

        )


def main():

    log.info(

        "SAYYAD HAMZA X V9 STARTED"

    )

    for exchange_name in EXCHANGES:

        exchange_name = exchange_name.strip()

        if not exchange_name:
            continue

        try:

            run_exchange(exchange_name)

        except Exception as error:

            log.error(

                "%s CONNECTION ERROR: %s",

                exchange_name.upper(),

                error

            )


if __name__ == "__main__":

    main()
