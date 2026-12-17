"""Free Solana Hourly Bars Sprint bot (agent-fun/bars-replay/v1).

Deterministic hourly strategy written for this entry. It speaks the
bars-replay wire itself: hello/batch/done JSON lines in, one reply of
orders per batch out. No clock, no randomness, no network, so the two
grading runs produce byte-identical action logs.

Idea, in plain terms
--------------------
The prize needs net PnL strictly above buy-and-hold over 72 forward
hours, at least 8 trades, and drawdown at or under 25%. Holding the
whole complex through a down tape loses to cash; sitting in cash
through an up tape loses to buy-and-hold. So the bot follows the
complex's own trend: it ranks the seven symbols by volatility-scaled
momentum over the last day or two, holds only the strongest names
while the median symbol is trending up, holds a smaller book when the
trend is faint, and goes to cash when the median trend is down.
Per-symbol exits (trend break, stop, trailing giveback) cut single
names that crack even while the complex holds up. A rebalance
dead-band and a per-symbol cooldown keep hourly noise from churning
through the roughly 15 bps a side of fees plus slippage, before the
constant-product impact that punishes size in thin pools.
"""

import json
import math
import sys

# --- strategy constants -------------------------------------------------
MAX_WEIGHT = 0.23          # under the 25% per-symbol harness cap
UP_TARGET = 0.23           # per-name weight in a clear uptrend
NEUTRAL_TARGET = 0.14      # per-name weight in a faint trend
UP_NAMES = 4
NEUTRAL_NAMES = 3
UP_MEDIAN = 0.004          # median score that counts as trending up
NEUTRAL_MEDIAN = 0.001
MIN_SCORE = 0.0015         # a name must clear this to be held at all
BAND = 0.055               # rebalance dead-band, fraction of equity
COOLDOWN = 6               # bars between orders in one symbol
STOP_LOSS = 0.94           # vs average cost
TRAIL_ARM = 1.04           # peak gain that arms the trailing exit
TRAIL_GIVEBACK = 0.955     # exit this far under the peak close
PACE_AFTER = 14            # tradable bars before the pace probe
MIN_TRADES = 8             # guardrail
LAST_BUY_BAR = 66          # tradable index; no fresh buys after this
SLIPPAGE_BPS = 250
HISTORY = 96               # closes kept per symbol


def log_returns(closes):
    return [math.log(closes[i] / closes[i - 1])
            for i in range(1, len(closes))
            if closes[i] > 0 and closes[i - 1] > 0]


def momentum_score(closes):
    """Volatility-scaled momentum: 12h/24h/48h log returns, weighted.

    Dividing by realised hourly volatility keeps a wild memecoin from
    outranking a steady climber just by being noisy.
    """
    if len(closes) < 13:
        return None
    rets = log_returns(closes[-49:])
    if len(rets) < 12:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    vol = math.sqrt(var) or 1e-9

    def horizon(hours):
        if len(closes) <= hours:
            return None
        return math.log(closes[-1] / closes[-1 - hours])

    parts = []
    for hours, weight in ((12, 0.45), (24, 0.35), (48, 0.20)):
        h = horizon(hours)
        if h is not None:
            parts.append((h / (vol * math.sqrt(hours)), weight))
    if not parts:
        return None
    total_w = sum(w for _v, w in parts)
    return sum(v * w for v, w in parts) / total_w * 0.01


def ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


class Bot:
    def __init__(self, hello):
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        caps = hello.get("caps", {})
        self.max_orders = int(caps.get("max_orders_per_bar", 16))
        self.max_positions = int(caps.get("max_open_positions", 10))
        self.weight_cap = min(MAX_WEIGHT,
                              int(caps.get("max_weight_bps", 2500)) / 10_000)
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {sym: [] for sym in self.symbols}
        self.last_order_bar = {}
        self.peak_close = {}       # symbol -> highest close since entry
        self.held_since = {}       # symbol -> seq first seen held
        self.trades = 0
        self.counter = 0

    # -- helpers ----------------------------------------------------------
    def next_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def price(self, symbol):
        closes = self.closes.get(symbol) or []
        return closes[-1] if closes else None

    def position_value(self, symbol, qty_raw):
        """Quote units a raw quantity is worth at the latest close."""
        meta = self.symbols[symbol]
        closes = self.closes[symbol]
        if not closes:
            return 0
        # closes are stored as floats in quote currency per whole token,
        # so value = qty / 10**qty_scale * price, in quote units.
        return int(qty_raw / (10 ** meta["qty_scale"]) * closes[-1]
                   * (10 ** self.quote_scale))

    def qty_for_value(self, symbol, value_units):
        """Raw quantity worth roughly value_units at the latest close."""
        meta = self.symbols[symbol]
        closes = self.closes[symbol]
        if not closes or closes[-1] <= 0:
            return 0
        whole = value_units / (10 ** self.quote_scale) / closes[-1]
        return int(whole * (10 ** meta["qty_scale"]))

    # -- main decision ----------------------------------------------------
    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym not in self.symbols:
                continue
            meta = self.symbols[sym]
            close = int(bar["c"]) / (10 ** meta["price_scale"])
            hist = self.closes[sym]
            hist.append(close)
            if len(hist) > HISTORY:
                del hist[: len(hist) - HISTORY]
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.trades += 1
                if fill.get("side") == "buy":
                    sym = fill["symbol"]
                    if self.price(sym):
                        self.peak_close[sym] = self.price(sym)
                else:
                    self.peak_close.pop(fill["symbol"], None)
        if seq < self.warmup:
            return []              # warm-up bars only build history

        tradable = seq - self.warmup
        account = batch.get("account", {})
        cash = int(account.get("cash_quote_units") or 0)
        equity = int(account.get("equity_quote_units") or cash)
        held = {p["symbol"]: p for p in account.get("positions", [])}
        for sym in held:
            self.held_since.setdefault(sym, seq)
        for sym in list(self.held_since):
            if sym not in held:
                del self.held_since[sym]
        if equity <= 0:
            return []

        scores = {}
        for sym in self.symbols:
            s = momentum_score(self.closes[sym])
            if s is not None:
                scores[sym] = s
        if not scores:
            return []
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        ordered = sorted(scores.values())
        mid = len(ordered) // 2
        median = (ordered[mid] if len(ordered) % 2
                  else (ordered[mid - 1] + ordered[mid]) / 2)
        breadth = sum(1 for v in scores.values() if v > 0) / len(scores)

        if median > UP_MEDIAN and breadth >= 0.5:
            names, target = UP_NAMES, min(UP_TARGET, self.weight_cap)
        elif median > NEUTRAL_MEDIAN:
            names, target = NEUTRAL_NAMES, NEUTRAL_TARGET
        else:
            names, target = 0, 0.0
        wanted = {sym: target for sym, s in ranked[:names] if s > MIN_SCORE}

        # Pace probe: the guardrail needs 8 trades; if the trend never
        # gave us a book, take one small position in the strongest name
        # rather than finish unqualified in cash.
        if (not wanted and tradable >= PACE_AFTER
                and self.trades < MIN_TRADES and tradable <= LAST_BUY_BAR):
            sym, s = ranked[0]
            if s > -0.03:
                # above the rebalance dead-band, or the buy never fires
                wanted = {sym: 0.08}
        # Late pace override: halfway through the window with the trade
        # guardrail still unmet, hold the two strongest names small
        # whatever the regime says — unqualified in cash is worse.
        if (tradable >= 36 and self.trades < MIN_TRADES
                and tradable <= LAST_BUY_BAR and len(wanted) < 2):
            wanted = {sym: 0.08 for sym, _s in ranked[:2]}

        orders = []
        # Exits and trims first; their proceeds cannot fund buys in the
        # same reply, so buys below are sized against cash on hand.
        for sym in sorted(held):
            if len(orders) >= self.max_orders:
                break
            if seq - self.last_order_bar.get(sym, -10 ** 9) < COOLDOWN:
                continue
            pos = held[sym]
            qty = int(pos["qty"])
            cost = int(pos.get("cost_quote_units") or 0)
            value = self.position_value(sym, qty)
            close = self.price(sym)
            peak = self.peak_close.get(sym)
            if close and (peak is None or close > peak):
                peak = close
                self.peak_close[sym] = close
            trend_break = (
                len(self.closes[sym]) >= 12
                and close is not None
                and close < ema(self.closes[sym][-24:], 12)
                and scores.get(sym, 0) < 0
            )
            stop = cost > 0 and value <= cost * STOP_LOSS
            trail = (
                peak and cost > 0 and value >= cost * TRAIL_ARM
                and close is not None and close <= peak * TRAIL_GIVEBACK
            )
            # A pace probe held a week of bars has done its job; closing
            # it banks the trade count the guardrail needs, and the next
            # probe can rotate into whatever is strongest then.
            pace_done = (
                tradable >= PACE_AFTER and self.trades < MIN_TRADES
                and len(wanted) <= 2 and sym in wanted
                and wanted[sym] <= 0.08
                and seq - self.held_since.get(sym, seq) >= 5
            )
            if sym not in wanted or trend_break or stop or trail or pace_done:
                orders.append({
                    "side": "sell", "client_id": self.next_id(),
                    "symbol": sym, "qty": str(qty),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.last_order_bar[sym] = seq
                continue
            excess = value - wanted[sym] * equity
            if excess > BAND * equity:
                sell_qty = min(qty, self.qty_for_value(sym, int(excess)))
                if sell_qty > 0:
                    orders.append({
                        "side": "sell", "client_id": self.next_id(),
                        "symbol": sym, "qty": str(sell_qty),
                        "max_slippage_bps": SLIPPAGE_BPS,
                    })
                    self.last_order_bar[sym] = seq

        # Buys: top up wanted names that are under target by more than
        # the dead-band, sized against cash actually in hand.
        if tradable <= LAST_BUY_BAR:
            for sym in sorted(wanted, key=lambda s: -scores.get(s, 0)):
                if len(orders) >= self.max_orders or cash <= 0:
                    break
                if seq - self.last_order_bar.get(sym, -10 ** 9) < COOLDOWN:
                    continue
                if sym not in held and len(held) >= self.max_positions:
                    continue
                current = (self.position_value(sym, int(held[sym]["qty"]))
                           if sym in held else 0)
                deficit = wanted[sym] * equity - current
                if deficit <= BAND * equity:
                    continue
                spend = int(min(deficit, cash * 0.98,
                                self.weight_cap * equity - current))
                if spend <= 0:
                    continue
                orders.append({
                    "side": "buy", "client_id": self.next_id(),
                    "symbol": sym, "notional_quote_units": str(spend),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.last_order_bar[sym] = seq
                cash -= spend
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot else []
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
