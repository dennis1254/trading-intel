"""Order execution for the MT5 bridge. Off unless MT5_TRADING=on is set on the bridge PC.

Safeguards enforced here, independent of the backend:
  * MT5_TRADING must be "on" for new orders (403 otherwise). Listing, moving stops and closing
    still work with it off, so positions the platform opened can always be managed or closed.
  * Real-money accounts are refused unless MT5_ALLOW_LIVE=yes is also set.
  * Every new order must carry a stop-loss on the correct side of the entry.
  * The loss at the stop-loss may not exceed MT5_MAX_RISK_PCT of the balance (default 20%).
  * With max_risk_money on the request, the lots are cut so that the loss at the stop-loss stays within that
    amount, even if a market order fills at the worst slippage it allows.
  * Only positions and orders carrying this bridge's magic number are changed or closed, so trades you
    place by hand in MT5 are never touched. /trade/manual lists those, read only.
  * A client_id (kept in the order comment) makes a repeated request return the existing order
    instead of opening a second one.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

MAGIC = 20261212
RETCODE_DONE, RETCODE_PLACED, RETCODE_DONE_PARTIAL = 10009, 10008, 10010
OK_CODES = {RETCODE_DONE, RETCODE_PLACED, RETCODE_DONE_PARTIAL}


class OrderIn(BaseModel):
    symbol: str
    side: str = Field(pattern="^(BUY|SELL)$")
    kind: str = Field("market", pattern="^(market|limit|stop)$")
    price: float | None = None          # required for limit and stop orders
    sl: float
    tp: float | None = None
    tp1: float | None = None            # with tp1_pct: this share of the lots gets tp1, as a second position
    tp1_pct: float | None = Field(None, ge=1, le=99)
    risk_money: float | None = Field(None, gt=0)    # the bridge works out the lot size from this
    volume: float | None = Field(None, gt=0)
    max_risk_money: float | None = Field(None, gt=0)    # the loss at the stop may not exceed this, however it is sized
    max_slippage_points: int = Field(20, ge=0, le=1000)
    client_id: str = Field(min_length=1, max_length=20)


class ModifyIn(BaseModel):
    sl: float | None = None
    tp: float | None = None


class Trader:
    def __init__(self, bridge):
        self.b = bridge
        self.mt5 = bridge.mt5
        env = bridge.env
        self.enabled = (env.get("MT5_TRADING") or "").strip().lower() == "on"
        self.allow_live = (env.get("MT5_ALLOW_LIVE") or "").strip().lower() == "yes"
        self.max_risk_pct = float(env.get("MT5_MAX_RISK_PCT") or 20.0)

    # ---------------------------------------------------------------- guards
    def _c(self, name: str, default=None):
        return getattr(self.mt5, name, default)

    def _is_demo(self, acc) -> bool:
        return acc is not None and acc.trade_mode == self._c("ACCOUNT_TRADE_MODE_DEMO", 0)

    def _guard(self, writing: bool = True, opening: bool = False):
        """opening: a new order. Reading, protecting (stop changes) and closing stay possible with
        trading switched off, so you can always get out of positions the platform opened."""
        if opening and not self.enabled:
            raise HTTPException(403, "Trading is switched off on the bridge (set MT5_TRADING=on in mt5bridge/.env).")
        acc = self.mt5.account_info()
        if acc is None:
            raise HTTPException(502, f"MT5 account unavailable: {self.mt5.last_error()}")
        if writing and not self._is_demo(acc) and not self.allow_live:
            raise HTTPException(403, "This MT5 login is a real-money account. The bridge only trades demo "
                                     "accounts unless MT5_ALLOW_LIVE=yes is set in mt5bridge/.env.")
        if writing:
            term = self.mt5.terminal_info()
            if term is not None and getattr(term, "trade_allowed", True) is False:
                raise HTTPException(409, "Algo Trading is switched off in the MT5 terminal (toolbar button).")
        return acc

    # ---------------------------------------------------------------- reads
    def account(self) -> dict:
        with self.b.lock:
            self.b.ensure()
            acc = self.mt5.account_info()
            term = self.mt5.terminal_info()
        if acc is None:
            raise HTTPException(502, f"MT5 account unavailable: {self.mt5.last_error()}")
        return {"login": acc.login, "server": acc.server, "currency": acc.currency, "balance": acc.balance,
                "equity": acc.equity, "margin_free": getattr(acc, "margin_free", None),
                "demo": self._is_demo(acc), "trading_enabled_on_bridge": self.enabled,
                "live_allowed_on_bridge": self.allow_live,
                "algo_trading_on": bool(getattr(term, "trade_allowed", False)) if term is not None else False}

    def _canonical(self, broker: str) -> str:
        for c, n in self.b._resolved.items():
            if n == broker:
                return c
        for c, n in self.b.overrides.items():
            if n == broker:
                return c
        return broker

    def _pos(self, p, mode) -> dict:
        buy = p.type == self._c("POSITION_TYPE_BUY", 0)
        return {"ticket": p.ticket, "symbol": self._canonical(p.symbol), "broker_symbol": p.symbol,
                "side": "BUY" if buy else "SELL", "volume": p.volume, "price_open": p.price_open,
                "sl": p.sl or None, "tp": p.tp or None, "price_current": p.price_current, "profit": p.profit,
                "swap": getattr(p, "swap", 0.0), "comment": p.comment,
                "opened": self.b.to_utc(float(p.time), mode).isoformat()}

    def _ord(self, o, mode) -> dict:
        buy = o.type in (self._c("ORDER_TYPE_BUY_LIMIT", 2), self._c("ORDER_TYPE_BUY_STOP", 4))
        return {"ticket": o.ticket, "symbol": self._canonical(o.symbol), "broker_symbol": o.symbol,
                "side": "BUY" if buy else "SELL", "volume": o.volume_current, "price": o.price_open,
                "sl": o.sl or None, "tp": o.tp or None, "comment": o.comment,
                "placed": self.b.to_utc(float(o.time_setup), mode).isoformat()}

    def positions(self) -> dict:
        with self.b.lock:
            self.b.ensure()
            self._guard(writing=False)
            mode = self.b.clock_mode()
            ps = [p for p in (self.mt5.positions_get() or []) if p.magic == MAGIC]
            os_ = [o for o in (self.mt5.orders_get() or []) if o.magic == MAGIC]
            return {"positions": [self._pos(p, mode) for p in ps], "orders": [self._ord(o, mode) for o in os_]}

    def closed(self, ticket: int) -> dict:
        """Result of a closed position: exit price, time and net profit (profit + swap + commission)."""
        with self.b.lock:
            self.b.ensure()
            self._guard(writing=False)
            mode = self.b.clock_mode()
            deals = list(self.mt5.history_deals_get(position=ticket) or [])
        outs = [d for d in deals if d.entry in (self._c("DEAL_ENTRY_OUT", 1), self._c("DEAL_ENTRY_OUT_BY", 3))]
        if not outs:
            return {"ticket": ticket, "closed": False}
        last = outs[-1]
        net = sum(d.profit + getattr(d, "swap", 0.0) + getattr(d, "commission", 0.0) + getattr(d, "fee", 0.0) for d in deals)
        return {"ticket": ticket, "closed": True, "exit_price": last.price, "profit": round(net, 2),
                "closed_at": self.b.to_utc(float(last.time), mode).isoformat(), "comment": last.comment}

    def _by_hand(self, magic: int, reason: int | None) -> bool:
        """Opened by you: no magic number, and placed from the desktop, mobile or web terminal, not by an expert."""
        mine = {self._c("DEAL_REASON_CLIENT", 0), self._c("DEAL_REASON_MOBILE", 1), self._c("DEAL_REASON_WEB", 2)}
        return not magic and (reason is None or reason in mine)

    def _risk_per_price(self, name: str, buy: bool, volume: float, entry: float) -> float | None:
        """Account money lost per 1.0 the price moves against this position."""
        dist = entry * 0.001
        self.mt5.symbol_select(name, True)
        otype = self._c("ORDER_TYPE_BUY", 0) if buy else self._c("ORDER_TYPE_SELL", 1)
        loss = self.mt5.order_calc_profit(otype, name, volume, entry, entry - dist if buy else entry + dist)
        return abs(loss) / dist if loss and dist else None

    def manual(self, days: int, symbols: list[str]) -> dict:
        """Trades you opened by hand on this account: the open ones, and those closed in the last `days` days. Reads only.
        `symbols`: the platform's names, so that broker names can be translated back."""
        with self.b.lock:
            self.b.ensure()
            acc = self._guard(writing=False)
            mode = self.b.clock_mode()
            for s in symbols:
                self.b.resolve(s)
            now = datetime.now(timezone.utc)
            window = self.b.to_server(now - timedelta(days=days), mode), self.b.to_server(now + timedelta(days=1), mode)
            placed = {o.ticket: o for o in self.mt5.history_orders_get(*window) or []}
            by_pos: dict[int, list] = {}
            for d in self.mt5.history_deals_get(*window) or []:
                if d.position_id and d.type in (0, 1):          # buys and sells; not deposits or corrections
                    by_pos.setdefault(d.position_id, []).append(d)
            live = {p.ticket: p for p in self.mt5.positions_get() or []}
            out, d_in = {"open": [], "closed": []}, self._c("DEAL_ENTRY_IN", 0)

            def row(ticket, name, buy, volume, entry, opened, order) -> dict:
                return {"ticket": ticket, "symbol": self._canonical(name), "broker_symbol": name,
                        "side": "BUY" if buy else "SELL", "volume": round(volume, 8), "entry": entry,
                        "opened": self.b.to_utc(float(opened), mode).isoformat(),
                        # The stop and target the opening order carried; ones added later are only on the position.
                        "order_sl": (getattr(order, "sl", 0) or None) if order else None,
                        "order_tp": (getattr(order, "tp", 0) or None) if order else None,
                        "risk_per_price": self._risk_per_price(name, buy, volume, entry)}

            for p in live.values():
                if not self._by_hand(p.magic, getattr(p, "reason", None)):
                    continue
                order = placed.get(getattr(p, "identifier", p.ticket)) or placed.get(p.ticket)
                out["open"].append(row(p.ticket, p.symbol, p.type == self._c("POSITION_TYPE_BUY", 0), p.volume,
                                       p.price_open, p.time, order)
                                   | {"sl": p.sl or None, "tp": p.tp or None, "price": p.price_current,
                                      "profit": round(p.profit + getattr(p, "swap", 0.0), 2)})
            for ticket, deals in by_pos.items():
                if ticket in live:
                    continue
                if not any(d.entry == d_in for d in deals):     # opened before the window
                    deals = list(self.mt5.history_deals_get(position=ticket) or [])
                ins = [d for d in deals if d.entry == d_in]
                outs = [d for d in deals if d.entry != d_in]
                if not ins or not outs or not self._by_hand(ins[0].magic, getattr(ins[0], "reason", None)):
                    continue
                vol, gone = sum(d.volume for d in ins), sum(d.volume for d in outs)
                if gone < vol - 1e-8:
                    continue
                last = outs[-1]
                why = {self._c("DEAL_REASON_SL", 4): "stop", self._c("DEAL_REASON_TP", 5): "target",
                       self._c("DEAL_REASON_SO", 6): "stop_out"}.get(getattr(last, "reason", None), "hand")
                net = sum(d.profit + getattr(d, "swap", 0.0) + getattr(d, "commission", 0.0) + getattr(d, "fee", 0.0)
                          for d in deals)
                out["closed"].append(
                    row(ticket, ins[0].symbol, ins[0].type == 0, vol, sum(d.price * d.volume for d in ins) / vol,
                        ins[0].time, placed.get(ins[0].order))
                    | {"exit_price": sum(d.price * d.volume for d in outs) / gone, "profit": round(net, 2),
                       "closed": self.b.to_utc(float(last.time), mode).isoformat(), "exit": why})
        return {"login": acc.login, "demo": self._is_demo(acc), "currency": acc.currency, "balance": acc.balance, **out}

    # ---------------------------------------------------------------- writes
    def _filling(self, info, pending: bool):
        if pending:
            return self._c("ORDER_FILLING_RETURN", 2)
        fm = getattr(info, "filling_mode", 0) or 0
        if fm & 1:
            return self._c("ORDER_FILLING_FOK", 0)
        if fm & 2:
            return self._c("ORDER_FILLING_IOC", 1)
        return self._c("ORDER_FILLING_RETURN", 2)

    def _send(self, req: dict) -> object:
        res = self.mt5.order_send(req)
        if res is None:
            raise HTTPException(502, f"order_send failed: {self.mt5.last_error()}")
        if res.retcode not in OK_CODES:
            raise HTTPException(409, f"MT5 refused the request: retcode {res.retcode} {getattr(res, 'comment', '')}".strip())
        return res

    def _volume(self, info, side: str, name: str, entry: float, sl: float, risk_money: float) -> float:
        otype = self._c("ORDER_TYPE_BUY", 0) if side == "BUY" else self._c("ORDER_TYPE_SELL", 1)
        loss_1lot = self.mt5.order_calc_profit(otype, name, 1.0, entry, sl)
        if loss_1lot is None or loss_1lot >= 0:
            raise HTTPException(502, f"cannot work out the loss per lot for {name}: {self.mt5.last_error()}")
        step = info.volume_step or 0.01
        vol = math.floor(risk_money / abs(loss_1lot) / step + 1e-9) * step
        vol = min(round(vol, 8), info.volume_max)
        if vol < info.volume_min:
            raise HTTPException(409, f"Risk {risk_money:.2f} is too small for {name}: the minimum lot "
                                     f"{info.volume_min} would risk {abs(loss_1lot) * info.volume_min:.2f}.")
        return vol

    def _split(self, info, acc, vol: float, pct: float) -> tuple[float, str | None]:
        """Lots for the TP1 part, to the nearest lot step; both parts get at least the minimum lot. 0 with the reason
        when the position has to stay whole."""
        hedging = self._c("ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2)
        if getattr(acc, "margin_mode", hedging) != hedging:
            return 0.0, "this MT5 account nets positions, so it cannot hold two parts with their own targets"
        step, low = info.volume_step or 0.01, info.volume_min
        if vol < 2 * low - 1e-9:
            return 0.0, f"{vol:g} lots cannot be split, the broker's minimum is {low:g} lots per part"
        part = math.floor(vol * pct / 100 / step + 0.5 + 1e-9) * step
        return round(min(max(part, low), vol - low), 8), None

    def order(self, o: OrderIn) -> dict:
        comment = f"ti:{o.client_id}"
        with self.b.lock:
            self.b.ensure()
            acc = self._guard(opening=True)
            mode = self.b.clock_mode()
            # Idempotency: same client_id already working or filled -> return it.
            for p in self.mt5.positions_get() or []:
                if p.magic == MAGIC and p.comment == comment:
                    return {"status": "exists", "position": self._pos(p, mode)}
            for od in self.mt5.orders_get() or []:
                if od.magic == MAGIC and od.comment == comment:
                    return {"status": "exists", "order": self._ord(od, mode)}
            name = self.b._need(o.symbol)
            self.b._select(name)
            info = self.mt5.symbol_info(name)
            tick = self.mt5.symbol_info_tick(name)
            if info is None or tick is None or not tick.bid or not tick.ask:
                raise HTTPException(502, f"no price for {name}")
            if info.trade_mode == self._c("SYMBOL_TRADE_MODE_DISABLED", 0):
                raise HTTPException(409, f"{name} is not tradeable right now")
            buy = o.side == "BUY"
            if o.kind == "market":
                entry = tick.ask if buy else tick.bid
            else:
                if o.price is None:
                    raise HTTPException(422, f"price is required for a {o.kind} order")
                entry = o.price
                # A buy limit waits below the market and a buy stop above it; sells are mirrored.
                below = buy == (o.kind == "limit")
                market = tick.ask if buy else tick.bid
                if (entry >= market) if below else (entry <= market):
                    raise HTTPException(409, f"{o.kind} price is already through the market; send a market order instead")
            if (o.sl >= entry) if buy else (o.sl <= entry):
                raise HTTPException(422, "stop-loss is on the wrong side of the entry")
            if o.tp is not None and ((o.tp <= entry) if buy else (o.tp >= entry)):
                raise HTTPException(422, "take-profit is on the wrong side of the entry")
            if o.tp1 is not None and o.tp1_pct and (o.tp is None or not (
                    entry < o.tp1 < o.tp if buy else entry > o.tp1 > o.tp)):
                raise HTTPException(422, "the TP1 part's target must lie between the entry and the take-profit")
            stops = (getattr(info, "trade_stops_level", 0) or 0) * info.point
            if abs(entry - o.sl) < stops or any(
                    x is not None and abs(x - entry) < stops for x in (o.tp, o.tp1)):
                raise HTTPException(409, f"stop-loss or take-profit is closer than the broker minimum ({stops})")
            if o.volume:
                vol = o.volume
            elif o.risk_money:
                vol = self._volume(info, o.side, name, entry, o.sl, o.risk_money)
            else:
                raise HTTPException(422, "give risk_money or volume")
            if o.max_risk_money:
                slip = o.max_slippage_points * info.point if o.kind == "market" else 0.0
                worst = entry + slip if buy else entry - slip
                vol = min(vol, self._volume(info, o.side, name, worst, o.sl, o.max_risk_money))
            otype = self._c("ORDER_TYPE_BUY", 0) if buy else self._c("ORDER_TYPE_SELL", 1)
            loss = self.mt5.order_calc_profit(otype, name, vol, entry, o.sl)
            if loss is not None and abs(loss) > acc.balance * self.max_risk_pct / 100 + 1e-6:
                raise HTTPException(409, f"Refused: the loss at the stop ({abs(loss):.2f}) is above "
                                         f"{self.max_risk_pct}% of the balance (MT5_MAX_RISK_PCT).")
            d = info.digits
            req = {"symbol": name, "volume": vol, "sl": round(o.sl, d), "tp": round(o.tp, d) if o.tp else 0.0,
                   "magic": MAGIC, "comment": comment, "type_time": self._c("ORDER_TIME_GTC", 0)}
            if o.kind == "market":
                req |= {"action": self._c("TRADE_ACTION_DEAL", 1), "type": otype, "price": entry,
                        "deviation": o.max_slippage_points, "type_filling": self._filling(info, False)}
            else:
                if o.kind == "limit":
                    pending = self._c("ORDER_TYPE_BUY_LIMIT", 2) if buy else self._c("ORDER_TYPE_SELL_LIMIT", 3)
                else:
                    pending = self._c("ORDER_TYPE_BUY_STOP", 4) if buy else self._c("ORDER_TYPE_SELL_STOP", 5)
                req |= {"action": self._c("TRADE_ACTION_PENDING", 5), "price": round(entry, d),
                        "type": pending,
                        "type_filling": self._filling(info, True)}
            part, note = self._split(info, acc, vol, o.tp1_pct) if o.tp1 is not None and o.tp1_pct else (0.0, None)
            if part:
                req["volume"] = round(vol - part, 8)
            res = self._send(req)
            done = getattr(res, "volume", 0) or req["volume"]
            split = None
            if part:
                second = {**req, "volume": part, "tp": round(o.tp1, d), "comment": f"{comment}:tp1"}
                if o.kind == "market":
                    tick = self.mt5.symbol_info_tick(name) or tick
                    second["price"] = tick.ask if buy else tick.bid
                try:
                    r2 = self._send(second)
                except HTTPException as exc:
                    # The rest is in the market with its stop, so report it: the trade is just smaller than planned.
                    note = f"MT5 refused the TP1 part ({exc.detail}), so only {done:g} of {vol:g} lots were traded"
                    if loss is not None:
                        loss = loss * done / vol
                else:
                    got = getattr(r2, "volume", 0) or part
                    split = {"order": r2.order, "position": r2.order if o.kind == "market" else None,
                             "volume": got, "tp": second["tp"], "price": getattr(r2, "price", 0) or entry}
                    done = round(done + got, 8)
        return {"status": "placed", "kind": o.kind, "order": res.order, "deal": getattr(res, "deal", 0),
                "position": getattr(res, "order", 0) if o.kind == "market" else None,
                "volume": done, "split": split, "split_note": note, "price": getattr(res, "price", 0) or entry,
                "broker_symbol": name, "risk_money": round(abs(loss), 2) if loss is not None else None}

    def _own_position(self, ticket: int):
        ps = [p for p in (self.mt5.positions_get(ticket=ticket) or []) if p.magic == MAGIC]
        if not ps:
            raise HTTPException(404, f"no open position {ticket} from this platform")
        return ps[0]

    def modify(self, ticket: int, m: ModifyIn) -> dict:
        with self.b.lock:
            self.b.ensure()
            self._guard(writing=False)
            p = self._own_position(ticket)
            info = self.mt5.symbol_info(p.symbol)
            sl = m.sl if m.sl is not None else p.sl
            tp = m.tp if m.tp is not None else p.tp
            if not sl:
                raise HTTPException(422, "a position must keep a stop-loss")
            buy = p.type == self._c("POSITION_TYPE_BUY", 0)
            tick = self.mt5.symbol_info_tick(p.symbol)
            if tick is not None and ((buy and sl >= tick.bid) or (not buy and sl <= tick.ask)):
                raise HTTPException(409, "stop-loss would be through the current price")
            if m.tp and tick is not None and ((buy and tp <= tick.bid) or (not buy and tp >= tick.ask)):
                raise HTTPException(409, "price is already past that take-profit")
            self._send({"action": self._c("TRADE_ACTION_SLTP", 6), "position": ticket, "symbol": p.symbol,
                        "sl": round(sl, info.digits), "tp": round(tp, info.digits) if tp else 0.0, "magic": MAGIC})
        return {"ticket": ticket, "sl": sl, "tp": tp or None}

    def close(self, ticket: int, max_slippage_points: int = 50) -> dict:
        with self.b.lock:
            self.b.ensure()
            self._guard(writing=False)   # closing is always allowed, even on a live account
            p = self._own_position(ticket)
            info = self.mt5.symbol_info(p.symbol)
            tick = self.mt5.symbol_info_tick(p.symbol)
            buy = p.type == self._c("POSITION_TYPE_BUY", 0)
            res = self._send({"action": self._c("TRADE_ACTION_DEAL", 1), "position": ticket, "symbol": p.symbol,
                              "volume": p.volume, "type": self._c("ORDER_TYPE_SELL", 1) if buy else self._c("ORDER_TYPE_BUY", 0),
                              "price": tick.bid if buy else tick.ask, "deviation": max_slippage_points,
                              "magic": MAGIC, "comment": "ti:close", "type_filling": self._filling(info, False)})
        return {"ticket": ticket, "closed": True, "price": getattr(res, "price", None)}

    def cancel(self, ticket: int) -> dict:
        with self.b.lock:
            self.b.ensure()
            self._guard(writing=False)
            os_ = [o for o in (self.mt5.orders_get(ticket=ticket) or []) if o.magic == MAGIC]
            if not os_:
                raise HTTPException(404, f"no pending order {ticket} from this platform")
            self._send({"action": self._c("TRADE_ACTION_REMOVE", 8), "order": ticket})
        return {"ticket": ticket, "cancelled": True}


def router(trader: Trader) -> APIRouter:
    r = APIRouter(prefix="/trade")

    @r.get("/account")
    def account():
        return trader.account()

    @r.get("/positions")
    def positions():
        return trader.positions()

    @r.get("/closed/{ticket}")
    def closed(ticket: int):
        return trader.closed(ticket)

    @r.get("/manual")
    def manual(days: int = Query(3, ge=1, le=3650), symbols: str = ""):
        return trader.manual(days, [s for s in symbols.upper().split(",") if s])

    @r.post("/order")
    def order(body: OrderIn):
        return trader.order(body)

    @r.post("/positions/{ticket}/modify")
    def modify(ticket: int, body: ModifyIn):
        return trader.modify(ticket, body)

    @r.post("/positions/{ticket}/close")
    def close(ticket: int):
        return trader.close(ticket)

    @r.post("/orders/{ticket}/cancel")
    def cancel(ticket: int):
        return trader.cancel(ticket)

    return r
