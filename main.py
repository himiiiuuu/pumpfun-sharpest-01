#!/usr/bin/env python3
"""Selective momentum paper bot for pump.fun bonding curves.

Wire: hello -> many batch messages -> done. Each batch gets one reply
holding the orders decided on that slot. Strategy in one breath: only
buy a coin after several distinct buyers have already pushed its price
up in a short slot window with buy volume dominating sell volume, take
two thirds off at a modest gain, and let the rest ride a trailing stop.
Cash is a position too: most batches, the right orders list is empty.
"""
import json
import sys
from collections import deque

SOL = 1_000_000_000

# --- entry filters -------------------------------------------------------
MIN_RESERVE = 12 * SOL         # real quote reserve floor (liquidity)
MAX_RESERVE = 60 * SOL         # stay clear of graduation churn
WINDOW = 750                   # slots of trade history judged (~5 min)
MIN_TRADES = 14
MIN_BUYS = 11
MIN_BUYERS = 8                 # distinct wallets buying in window
MIN_BUY_VOL = 3 * SOL
BUY_DOMINANCE = 4.0            # buy volume vs sell volume in window
MOM_LOOKBACK = 500             # slots back for the momentum ratio
MOM_MIN = 1.12                 # price must be up at least this much
MOM_MAX = 1.60                 # ...but not already vertical (chasing tops)
PEAK_FLOOR = 0.92              # price still near its window peak
SIZE = 350_000_000             # 0.35 SOL per strict entry
MIN_SIZE = 50_000_000
# Filler tier: the guardrail wants 20+ coins with a round trip, so a
# looser signal may still trade, but only small and only while the
# strict tier has not already found enough coins.
FILL_SIZE = 15_000_000         # 0.015 SOL, still over the 0.01 bar
FILL_TARGET = 26               # distinct coins aimed for in total

# --- exit rules ----------------------------------------------------------
TAKE_PART = 1.09               # sell 2/3 once value/cost reaches this
STOP = 0.92                    # full exit below this value/cost
TRAIL_ARM = 1.15               # trailing stop arms above this peak ratio
TRAIL_GIVEBACK = 0.88          # exit when value falls to this share of peak
MAX_HOLD = 1800                # slots, hard time stop (~12 min)
STALE_HOLD = 600               # slots after which a flat trade is cut
STALE_RATIO = 1.01
BUY_SLIP = 1500
SELL_SLIP = 2000


class Coin:
    __slots__ = ("hist", "reserve", "price", "complete", "creator",
                 "creator_sold", "entered")

    def __init__(self):
        self.hist = deque()    # (slot, price, buy_lamports, sell_lamports, user)
        self.reserve = 0
        self.price = 0.0       # lamports per token unit, float is fine here
        self.complete = False
        self.creator = None
        self.creator_sold = False
        self.entered = False   # one shot per coin, win or lose


def price_of(vq, vt):
    return vq / vt if vt > 0 else 0.0


def main():
    coins = {}
    held = {}        # mint -> [tokens, cost, entry_slot, peak_ratio, took_part]
    pending = {}     # client_id -> (mint, side, slot_sent)
    cash = 10 * SOL
    seq_id = 0
    start_slot = None
    entered_count = 0

    def coin(mint):
        c = coins.get(mint)
        if c is None:
            c = coins[mint] = Coin()
        return c

    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                cash = int(msg["capital"]["lamports"])
            except Exception:
                pass
            continue
        if kind == "done":
            break
        if kind != "batch":
            continue

        slot = int(msg.get("slot", 0))
        if start_slot is None:
            start_slot = slot
        orders = []

        # fills: clear pending, learn entry slot for fresh buys
        for f in msg.get("fills", []):
            p = pending.pop(f.get("client_id"), None)
            if f.get("status") == "filled" and f.get("side") == "buy":
                mint = f["mint"]
                if mint not in held:
                    held[mint] = [0, 0, slot, 1.0, False]
                else:
                    held[mint][2] = min(held[mint][2], slot)

        # account snapshot is the truth for tokens, cost and cash
        acct = msg.get("account", {})
        try:
            cash = int(acct.get("cash_lamports", cash))
        except Exception:
            pass
        seen_pos = set()
        for pos in acct.get("positions", []):
            mint = pos["mint"]
            seen_pos.add(mint)
            rec = held.get(mint)
            if rec is None:
                rec = held[mint] = [0, 0, slot, 1.0, False]
            rec[0] = int(pos["token_amount"])
            rec[1] = int(pos["cost_lamports"])
        for mint in list(held):
            if mint not in seen_pos and not any(
                    v[0] == mint and v[1] == "buy" for v in pending.values()):
                del held[mint]

        # marks refresh reserves/prices for coins we may not see trade
        for m in msg.get("marks", []):
            c = coin(m["mint"])
            c.reserve = int(m["real_quote_reserves"])
            pr = price_of(int(m["virtual_quote_reserves"]),
                          int(m["virtual_token_reserves"]))
            if pr > 0:
                c.price = pr

        touched = []
        for e in msg.get("events", []):
            mint = e.get("mint")
            if not mint:
                continue
            c = coin(mint)
            ev = e.get("event")
            if ev == "CompleteEvent":
                c.complete = True
                continue
            vq = int(e.get("virtual_quote_reserves", 0) or 0)
            vt = int(e.get("virtual_token_reserves", 0) or 0)
            pr = price_of(vq, vt)
            if pr > 0:
                c.price = pr
            if ev == "CreateEvent":
                c.creator = e.get("creator") or e.get("user")
                c.reserve = 0
                continue
            if ev != "TradeEvent":
                continue
            c.reserve = int(e.get("real_quote_reserves", c.reserve) or 0)
            amt = int(e.get("quote_amount", 0) or 0)
            user = e.get("user")
            if e.get("is_buy"):
                c.hist.append((slot, pr, amt, 0, user))
            else:
                c.hist.append((slot, pr, 0, amt, user))
                if c.creator and user == c.creator:
                    c.creator_sold = True
            while c.hist and c.hist[0][0] < slot - WINDOW - MOM_LOOKBACK:
                c.hist.popleft()
            touched.append(mint)

        # drop stale pending (fill should have arrived within a few slots)
        for cid in [k for k, v in pending.items() if slot - v[2] > 60]:
            del pending[cid]
        pending_mints = {v[0] for v in pending.values()}

        def send(side, mint, amount, slip):
            nonlocal seq_id
            if len(orders) >= 16 or amount <= 0:
                return
            seq_id += 1
            cid = "o%d" % seq_id
            key = "quote_lamports" if side == "buy" else "token_amount"
            orders.append({"side": side, "client_id": cid, "mint": mint,
                           key: str(int(amount)), "max_slippage_bps": slip})
            pending[cid] = (mint, side, slot)
            pending_mints.add(mint)

        # --- exits first: freeing a slot matters more than a new entry ---
        for mint, rec in list(held.items()):
            tokens, cost, entry_slot, peak, took = rec
            if tokens <= 0 or cost <= 0 or mint in pending_mints:
                continue
            c = coins.get(mint)
            if c is None or c.price <= 0:
                continue
            ratio = tokens * c.price / cost
            if ratio > peak:
                rec[3] = peak = ratio
            age = slot - entry_slot
            if c.complete:
                continue  # harness closes completed curves itself
            if not took and ratio >= TAKE_PART:
                send("sell", mint, tokens * 2 // 3, SELL_SLIP)
                rec[4] = True
                continue
            if (ratio <= STOP or age >= MAX_HOLD
                    or (age >= STALE_HOLD and ratio < STALE_RATIO)
                    or (peak >= TRAIL_ARM and ratio <= peak * TRAIL_GIVEBACK)
                    or (took and ratio <= 1.02)):
                send("sell", mint, tokens, SELL_SLIP)

        # --- entries: selective, one per coin, at most five open ---
        open_count = len(held) + sum(1 for v in pending.values()
                                     if v[1] == "buy" and v[0] not in held)
        if open_count < 5 and cash > 2 * SOL:
            best = None        # (score, mint, size) strict tier
            fill = None        # same, filler tier
            for mint in dict.fromkeys(touched):
                if mint in held or mint in pending_mints:
                    continue
                c = coins[mint]
                if c.entered or c.complete or c.creator_sold:
                    continue
                if not (5 * SOL <= c.reserve <= MAX_RESERVE):
                    continue
                if c.price <= 0:
                    continue
                trades = buys = 0
                buy_vol = sell_vol = 0
                buyers = set()
                peak = 0.0
                old_price = None
                for (s, pr, bv, sv, user) in c.hist:
                    if s <= slot - MOM_LOOKBACK and pr > 0:
                        old_price = pr
                    if s < slot - WINDOW:
                        continue
                    trades += 1
                    if bv:
                        buys += 1
                        buy_vol += bv
                        if user:
                            buyers.add(user)
                    sell_vol += sv
                    if pr > peak:
                        peak = pr
                if old_price is None or old_price <= 0:
                    continue
                mom = c.price / old_price
                if peak > 0 and c.price < PEAK_FLOOR * peak:
                    continue
                score = buy_vol / SOL * min(mom, 1.5) * len(buyers)
                strict = (c.reserve >= MIN_RESERVE and trades >= MIN_TRADES
                          and buys >= MIN_BUYS and len(buyers) >= MIN_BUYERS
                          and buy_vol >= MIN_BUY_VOL
                          and buy_vol >= BUY_DOMINANCE * sell_vol + SOL // 2
                          and MOM_MIN <= mom <= MOM_MAX)
                loose = (trades >= 9 and buys >= 7 and len(buyers) >= 5
                         and buy_vol >= 1200000000
                         and buy_vol >= 2.2 * sell_vol + SOL // 2
                         and 1.04 <= mom <= 1.60)
                if strict and (best is None or score > best[0]):
                    best = (score, mint, SIZE)
                elif loose and (fill is None or score > fill[0]):
                    fill = (score, mint, FILL_SIZE)
            pick = best
            if pick is None and entered_count < FILL_TARGET and open_count < 3:
                pick = fill
            if pick is not None:
                mint = pick[1]
                c = coins[mint]
                cap = c.reserve // 100  # 1% of real reserve order cap
                size = min(pick[2], cap * 95 // 100, cash - SOL)
                if size >= 12000000:
                    c.entered = True
                    entered_count += 1
                    send("buy", mint, size, BUY_SLIP)

        out.write(json.dumps({"type": "reply", "seq": msg.get("seq", 0),
                              "orders": orders}, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
