
"""
SAYYAD HAMZA X - WHALE INTELLIGENCE ENGINE
Real-time market evidence analysis.
Monitoring only. No trade execution.
"""

from collections import deque
from statistics import mean
from time import time


class WhaleEngine:

    def __init__(self):
        self.history = {}
        self.max_history = 100

    def _state(self, symbol):
        if symbol not in self.history:
            self.history[symbol] = {
                "buy": deque(maxlen=self.max_history),
                "sell": deque(maxlen=self.max_history),
                "prices": deque(maxlen=self.max_history),
                "volumes": deque(maxlen=self.max_history),
            }
        return self.history[symbol]

    def analyze(
        self,
        symbol,
        trades,
        orderbook,
        price,
        open_interest_change=None
    ):
        """
        trades:
        [{"price": 1.0, "amount": 100, "side": "buy"}]

        orderbook:
        {
            "bids": [[price, amount], ...],
            "asks": [[price, amount], ...]
        }

        open_interest_change: percentage change, optional.
        """

        state = self._state(symbol)

        if not trades or price <= 0:
            return {
                "symbol": symbol,
                "valid": False,
                "reason": "Insufficient market data"
            }

        buy_volume = 0.0
        sell_volume = 0.0
        large_buys = 0.0
        large_sells = 0.0

        amounts = [
            float(t.get("amount", 0))
            for t in trades
            if float(t.get("amount", 0)) > 0
        ]

        if not amounts:
            return {"symbol": symbol, "valid": False}

        # Large trade threshold: 95th percentile
        ordered = sorted(amounts)
        threshold = ordered[int((len(ordered) - 1) * 0.95)]

        for trade in trades:
            amount = float(trade.get("amount", 0))
            side = str(trade.get("side", "")).lower()

            if amount <= 0:
                continue

            if side == "buy":
                buy_volume += amount
                if amount >= threshold:
                    large_buys += amount

            elif side == "sell":
                sell_volume += amount
                if amount >= threshold:
                    large_sells += amount

        total = buy_volume + sell_volume

        if total <= 0:
            return {"symbol": symbol, "valid": False}

        cvd = buy_volume - sell_volume
        buy_ratio = buy_volume / total

        state["buy"].append(buy_volume)
        state["sell"].append(sell_volume)
        state["prices"].append(price)
        state["volumes"].append(total)

        # Order book imbalance
        bids = orderbook.get("bids", [])
        asks = orderbook.get("asks", [])

        bid_depth = sum(
            float(x[1]) for x in bids[:10]
        )
        ask_depth = sum(
            float(x[1]) for x in asks[:10]
        )

        depth_total = bid_depth + ask_depth

        imbalance = (
            (bid_depth - ask_depth) / depth_total
            if depth_total > 0 else 0
        )

        # Price change over collected observations
        prices = list(state["prices"])

        price_change = (
            (prices[-1] / prices[0] - 1) * 100
            if len(prices) >= 2 and prices[0] > 0
            else 0
        )

        # Potential sell absorption:
        # positive aggressive buying while price barely moves
        absorption = (
            buy_ratio > 0.60
            and -0.15 <= price_change <= 0.20
        )

        score = 0
        evidence = []

        if buy_ratio > 0.60:
            score += 15
            evidence.append("Aggressive buying pressure")

        if large_buys > large_sells * 1.5 and large_buys > 0:
            score += 15
            evidence.append("Large buy trades dominate")

        if imbalance > 0.20:
            score += 10
            evidence.append("Bid depth imbalance")

        if absorption:
            score += 20
            evidence.append("Possible sell absorption")

        if open_interest_change is not None:
            if open_interest_change > 1:
                score += 15
                evidence.append("Open interest increased")
            elif open_interest_change < -1:
                evidence.append("Open interest decreased")

        # Data coverage and independent confirmations
        score = min(score, 75)

        if len(prices) < 5:
            evidence.append("Insufficient observation history")

        return {
            "symbol": symbol,
            "valid": True,
            "timestamp": int(time()),
            "buy_volume": round(buy_volume, 4),
            "sell_volume": round(sell_volume, 4),
            "cvd": round(cvd, 4),
            "buy_ratio": round(buy_ratio * 100, 2),
            "large_buys": round(large_buys, 4),
            "large_sells": round(large_sells, 4),
            "orderbook_imbalance": round(imbalance, 4),
            "price_change": round(price_change, 3),
            "open_interest_change": open_interest_change,
            "possible_absorption": absorption,
            "score": score,
            "evidence": evidence,
            "signal": (
                "WATCH"
                if score >= 40
                else "NO_CLEAR_ACCUMULATION"
            )
        }
