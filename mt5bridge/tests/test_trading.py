"""Order endpoints against a fake MT5 terminal."""
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from bridge import Bridge, create_app
from trading import MAGIC


class FakeTradeMT5:
    ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_REAL = 0, 2
    SYMBOL_TRADE_MODE_DISABLED = 0
    ORDER_TYPE_BUY, ORDER_TYPE_SELL, ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT = 0, 1, 2, 3
    POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
    TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP, TRADE_ACTION_REMOVE = 1, 5, 6, 8
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN, ORDER_TIME_GTC = 0, 1, 2, 0
    DEAL_ENTRY_IN, DEAL_ENTRY_OUT = 0, 1

    def __init__(self, demo=True, balance=5000.0):
        self.demo, self.balance = demo, balance
        self.positions, self.orders, self.sent, self.deals = [], [], [], []
        self.next = 1000

    def initialize(self, **kw): return True
    def last_error(self): return (1, "ok")
    def terminal_info(self): return SimpleNamespace(connected=True, trade_allowed=True)
    def symbols_get(self): return [SimpleNamespace(name=n) for n in ("EURUSDm", "XAUUSDm")]
    def symbol_select(self, n, on): return True

    def account_info(self):
        return SimpleNamespace(login=1, server="Exness-MT5Trial9", currency="USD", balance=self.balance,
                               equity=self.balance, margin_free=self.balance, trade_mode=0 if self.demo else 2)

    def symbol_info(self, n):
        return SimpleNamespace(trade_mode=4, digits=5, point=0.00001, volume_min=0.01, volume_max=100,
                               volume_step=0.01, trade_stops_level=10, filling_mode=1)

    def symbol_info_tick(self, n):
        t = time.time()
        return SimpleNamespace(bid=1.10000, ask=1.10010, time=int(t), time_msc=int(t * 1000))

    def order_calc_profit(self, otype, name, vol, p_open, p_close):
        sign = 1 if otype == 0 else -1
        return round((p_close - p_open) * sign * 100_000 * vol, 2)     # $10 per pip per lot

    def positions_get(self, ticket=None):
        return [p for p in self.positions if ticket is None or p.ticket == ticket]

    def orders_get(self, ticket=None):
        return [o for o in self.orders if ticket is None or o.ticket == ticket]

    def history_deals_get(self, *window, position=None):
        if window:
            lo, hi = (w.timestamp() for w in window)
            return [d for d in self.deals if lo <= d.time <= hi]
        return [d for d in self.deals if d.position_id == position]

    def history_orders_get(self, *window):
        return list(getattr(self, "old_orders", []))

    def order_send(self, req):
        self.sent.append(req)
        self.next += 1
        if req["action"] == 1 and "position" not in req:
            self.positions.append(SimpleNamespace(ticket=self.next, symbol=req["symbol"], type=req["type"],
                                                  volume=req["volume"], price_open=req["price"], sl=req["sl"],
                                                  tp=req["tp"], price_current=req["price"], profit=0.0, swap=0.0,
                                                  comment=req["comment"], magic=req["magic"], time=int(time.time())))
        elif req["action"] == 1:
            p = self.positions_get(req["position"])[0]
            self.positions.remove(p)
            self.deals.append(SimpleNamespace(position_id=p.ticket, entry=1, price=req["price"], profit=-12.5,
                                              swap=0.0, commission=-0.7, fee=0.0, time=int(time.time()), comment="ti:close"))
        elif req["action"] == 5:
            self.orders.append(SimpleNamespace(ticket=self.next, symbol=req["symbol"], type=req["type"],
                                               volume_current=req["volume"], price_open=req["price"], sl=req["sl"],
                                               tp=req["tp"], comment=req["comment"], magic=req["magic"],
                                               time_setup=int(time.time())))
        elif req["action"] == 6:
            p = self.positions_get(req["position"])[0]
            p.sl, p.tp = req["sl"], req["tp"]
        elif req["action"] == 8:
            self.orders = [o for o in self.orders if o.ticket != req["order"]]
        return SimpleNamespace(retcode=10009, order=self.next, deal=self.next, volume=req.get("volume", 0),
                               price=req.get("price", 0), comment="done")


def make(fake, **env):
    b = Bridge(fake, {"BRIDGE_TOKEN": "t", "MT5_SERVER_TIMEZONE": "utc", **env})
    return TestClient(create_app(b), headers={"X-Bridge-Token": "t"})


BUY = {"symbol": "EURUSD", "side": "BUY", "sl": 1.09810, "tp": 1.10410, "risk_money": 50, "client_id": "s1"}


def test_trading_is_off_unless_enabled():
    c = make(FakeTradeMT5())
    r = c.post("/trade/order", json=BUY)
    assert r.status_code == 403 and "MT5_TRADING" in r.json()["detail"]
    assert c.get("/trade/account").json()["trading_enabled_on_bridge"] is False


def test_live_account_refused_unless_allowed():
    fake = FakeTradeMT5(demo=False)
    r = make(fake, MT5_TRADING="on").post("/trade/order", json=BUY)
    assert r.status_code == 403 and "real-money" in r.json()["detail"]
    assert fake.sent == []
    assert make(fake, MT5_TRADING="on", MT5_ALLOW_LIVE="yes").post("/trade/order", json=BUY).status_code == 200


def test_market_order_sizes_from_risk_and_is_idempotent():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on")
    r = c.post("/trade/order", json=BUY).json()
    # entry at ask 1.10010, stop 1.09810 = 20 pips = $200 per lot -> $50 risk = 0.25 lots
    assert r["status"] == "placed" and r["volume"] == 0.25 and r["risk_money"] == 50.0
    req = fake.sent[-1]
    assert req["magic"] == MAGIC and req["comment"] == "ti:s1" and req["sl"] == 1.0981 and req["type_filling"] == 0
    again = c.post("/trade/order", json=BUY).json()
    assert again["status"] == "exists" and len(fake.sent) == 1


def test_order_safeguards():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on", MT5_MAX_RISK_PCT="2")
    assert c.post("/trade/order", json={**BUY, "sl": 1.1005}).status_code == 422            # wrong side
    assert c.post("/trade/order", json={k: v for k, v in BUY.items() if k != "sl"}).status_code == 422
    big = c.post("/trade/order", json={**BUY, "risk_money": None, "volume": 1.0, "client_id": "s2"})
    assert big.status_code == 409 and "MT5_MAX_RISK_PCT" in big.json()["detail"]            # $200 is 4% of 5000
    tiny = c.post("/trade/order", json={**BUY, "risk_money": 0.5, "client_id": "s3"})
    assert tiny.status_code == 409 and "minimum lot" in tiny.json()["detail"]
    lim = c.post("/trade/order", json={**BUY, "kind": "limit", "price": 1.1050, "client_id": "s4"})
    assert lim.status_code == 409 and "through the market" in lim.json()["detail"]
    assert fake.sent == []


def test_limit_modify_close_cancel_and_foreign_positions_untouched():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on")
    lim = c.post("/trade/order", json={**BUY, "kind": "limit", "price": 1.0995, "client_id": "s5"}).json()
    assert lim["status"] == "placed" and fake.sent[-1]["action"] == 5
    mkt = c.post("/trade/order", json=BUY).json()
    fake.positions.append(SimpleNamespace(ticket=1, symbol="EURUSDm", type=0, volume=1, price_open=1.1, sl=0, tp=0,
                                          price_current=1.1, profit=0, swap=0, comment="manual", magic=0, time=0))
    listed = c.get("/trade/positions").json()
    assert [p["comment"] for p in listed["positions"]] == ["ti:s1"] and len(listed["orders"]) == 1
    assert listed["positions"][0]["symbol"] == "EURUSD"
    ticket = listed["positions"][0]["ticket"]
    assert c.post(f"/trade/positions/{ticket}/modify", json={"sl": 1.0990}).status_code == 200
    assert c.post(f"/trade/positions/{ticket}/modify", json={"sl": 1.1003}).status_code == 409   # through price
    assert c.post("/trade/positions/1/close").status_code == 404                                  # not ours
    assert c.post(f"/trade/orders/{listed['orders'][0]['ticket']}/cancel").status_code == 200
    closed = c.post(f"/trade/positions/{ticket}/close").json()
    assert closed["closed"] and mkt["status"] == "placed"
    res = c.get(f"/trade/closed/{ticket}").json()
    assert res["closed"] and res["profit"] == -13.2 and res["exit_price"] == 1.1


def test_closing_works_with_trading_switched_off():
    fake = FakeTradeMT5()
    make(fake, MT5_TRADING="on").post("/trade/order", json=BUY)
    off = make(fake)
    t = off.get("/trade/positions").json()["positions"][0]["ticket"]
    assert off.post(f"/trade/positions/{t}/close").status_code == 200


def test_default_max_risk_is_20_pct():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on")
    ok = c.post("/trade/order", json={**BUY, "risk_money": None, "volume": 1.0, "client_id": "d1"})
    assert ok.status_code == 200 and ok.json()["status"] == "placed"                       # $200 is 4% of 5000
    big = c.post("/trade/order", json={**BUY, "risk_money": None, "volume": 6.0, "client_id": "d2"})
    assert big.status_code == 409 and "MT5_MAX_RISK_PCT" in big.json()["detail"]            # $1200 is 24% of 5000


def test_stop_entry_orders():
    fake = FakeTradeMT5()                                   # bid 1.10000, ask 1.10010
    c = make(fake, MT5_TRADING="on")
    sell = {"symbol": "EURUSD", "side": "SELL", "kind": "stop", "price": 1.0990, "sl": 1.1030, "tp": 1.0970,
            "risk_money": 50, "client_id": "r1"}
    r = c.post("/trade/order", json=sell).json()
    assert r["status"] == "placed" and r["volume"] == 0.12          # 40 pips = $400 per lot
    assert fake.sent[-1]["type"] == 5 and fake.sent[-1]["price"] == 1.0990       # SELL_STOP
    assert c.get("/trade/positions").json()["orders"][0]["side"] == "SELL"
    buy = {**sell, "side": "BUY", "price": 1.1020, "sl": 1.0980, "tp": 1.1040, "client_id": "r2"}
    assert c.post("/trade/order", json=buy).json()["status"] == "placed" and fake.sent[-1]["type"] == 4
    n = len(fake.sent)
    for bad in ({**sell, "price": 1.1005}, {**buy, "price": 1.1000}):            # already through the market
        assert c.post("/trade/order", json={**bad, "client_id": "r3"}).status_code == 409
    assert len(fake.sent) == n


SPLIT = {**BUY, "tp1": 1.10310, "tp1_pct": 50}


def test_split_order_opens_two_positions_with_one_risk():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on")
    r = c.post("/trade/order", json={**SPLIT, "tp1_pct": 40}).json()
    assert r["volume"] == 0.25 and r["risk_money"] == 50.0 and r["split"]["volume"] == 0.1
    main, part = fake.positions
    assert (main.volume, main.tp, main.comment) == (0.15, 1.1041, "ti:s1")
    assert (part.volume, part.tp, part.comment) == (0.1, 1.1031, "ti:s1:tp1")
    assert main.sl == part.sl == 1.0981 and r["split"]["position"] == part.ticket
    assert c.post("/trade/order", json=SPLIT).json()["status"] == "exists" and len(fake.sent) == 2


def test_split_limit_order_places_two_orders():
    fake = FakeTradeMT5()
    r = make(fake, MT5_TRADING="on").post("/trade/order", json={**SPLIT, "kind": "limit", "price": 1.0995}).json()
    assert [o.comment for o in fake.orders] == ["ti:s1", "ti:s1:tp1"] and r["split"]["order"] == fake.orders[1].ticket


def test_split_respects_the_minimum_lot():
    for risk, pct, lots in ((2, 50, None), (4, 10, (0.01, 0.01)), (6, 50, (0.01, 0.02)), (20, 99, (0.01, 0.09))):
        fake = FakeTradeMT5()                                    # $200 risk per lot
        r = make(fake, MT5_TRADING="on").post("/trade/order", json={**SPLIT, "risk_money": risk, "tp1_pct": pct}).json()
        if lots is None:
            assert r["split"] is None and "cannot be split" in r["split_note"]
            assert [(p.volume, p.tp) for p in fake.positions] == [(0.01, 1.1041)]     # whole, at the further target
        else:
            assert tuple(p.volume for p in fake.positions) == lots


def test_no_split_on_a_netting_account():
    fake = FakeTradeMT5()
    info = fake.account_info
    fake.account_info = lambda: SimpleNamespace(**vars(info()), margin_mode=0)
    r = make(fake, MT5_TRADING="on").post("/trade/order", json=SPLIT).json()
    assert r["split"] is None and "nets positions" in r["split_note"] and len(fake.positions) == 1


def test_refused_tp1_part_leaves_a_smaller_trade_and_says_so():
    fake = FakeTradeMT5()
    send = fake.order_send
    fake.order_send = lambda req: SimpleNamespace(retcode=10019, comment="No money") if req["comment"].endswith("tp1") else send(req)
    r = make(fake, MT5_TRADING="on").post("/trade/order", json=SPLIT).json()
    assert r["status"] == "placed" and r["split"] is None and r["volume"] == 0.12 and r["risk_money"] == 24.0
    assert "only 0.12 of 0.25 lots" in r["split_note"]


def test_move_a_take_profit_and_keep_the_stop():
    fake = FakeTradeMT5()
    c = make(fake, MT5_TRADING="on")
    c.post("/trade/order", json=SPLIT)
    t = fake.positions[1].ticket
    assert c.post(f"/trade/positions/{t}/modify", json={"tp": 1.1035}).status_code == 200
    assert (fake.positions[1].tp, fake.positions[1].sl) == (1.1035, 1.0981)
    r = c.post(f"/trade/positions/{t}/modify", json={"tp": 1.0999})
    assert r.status_code == 409 and "already past" in r.json()["detail"]


def test_max_risk_money_limits_the_lots():
    fake = FakeTradeMT5()                                   # ask 1.10010, so BUY's stop is 20 pips = $200 per lot
    c = make(fake, MT5_TRADING="on")

    def place(n, **kw):
        return c.post("/trade/order", json={**BUY, "client_id": f"m{n}", **kw})
    # A market order may fill up to 20 points worse: 22 pips = $220 per lot.
    r = place(1, risk_money=40, max_risk_money=30).json()
    assert r["volume"] == 0.13 and r["volume"] * 220 <= 30
    assert place(2, risk_money=None, volume=1.0, max_risk_money=30).json()["volume"] == 0.13     # fixed lots too
    assert place(3, risk_money=10, max_risk_money=30).json()["volume"] == 0.05                   # already below it
    # A limit order fills at its price or better, so it can use the whole amount.
    lim = place(4, kind="limit", price=1.0998, sl=1.0968, risk_money=40, max_risk_money=30).json()
    assert lim["volume"] == 0.1 and lim["risk_money"] == 30.0
    # Split at TP1: both parts together stay within it.
    sent = len(fake.sent)
    r = place(5, risk_money=40, max_risk_money=30, tp1=1.1021, tp1_pct=50).json()
    assert r["split"] and round(sum(q["volume"] for q in fake.sent[sent:]), 2) == 0.13
    sent = len(fake.sent)
    small = place(6, risk_money=40, max_risk_money=2)                                            # 0.01 lots lose $2.20
    assert small.status_code == 409 and "minimum lot" in small.json()["detail"] and len(fake.sent) == sent


def test_manual_trades_are_listed_and_the_platforms_and_other_experts_are_not():
    fake, now = FakeTradeMT5(), int(time.time())

    def deal(pos, entry, price, ago, vol=0.1, profit=0.0, magic=0, reason=0, type_=0, order=0):
        return SimpleNamespace(position_id=pos, entry=entry, price=price, volume=vol, profit=profit, swap=0.0, commission=-0.5,
                               fee=0.0, time=now - ago, comment="", magic=magic, reason=reason, type=type_, symbol="EURUSDm",
                               order=order or pos)
    day = 86400
    fake.old_orders = [SimpleNamespace(ticket=11, sl=1.0950, tp=1.11), SimpleNamespace(ticket=12, sl=0.0, tp=0.0)]
    fake.deals = [
        SimpleNamespace(position_id=0, entry=0, type=2, time=now, profit=1000.0),                   # a deposit
        deal(11, 0, 1.1000, 5000), deal(11, 1, 1.1040, 3000, 0.05, 20, type_=1), deal(11, 1, 1.0950, 1000, 0.05, -25, type_=1, reason=4),
        deal(12, 0, 1.1000, 40 * day, reason=1, type_=1), deal(12, 1, 1.0990, 100, profit=10),      # a sell opened before the window
        deal(13, 0, 1.1, 500, magic=MAGIC), deal(13, 1, 1.1, 400, magic=0),                         # ours, closed by hand
        deal(14, 0, 1.1, 500, reason=3), deal(14, 1, 1.1, 400, reason=3),                           # another expert without a number
        deal(15, 0, 1.1, 500), deal(15, 1, 1.1, 400, 0.05)]                                         # half of it is still open
    pos = dict(symbol="EURUSDm", type=0, volume=0.05, price_open=1.1, sl=1.099, tp=0.0, price_current=1.101, profit=5.0,
               swap=-0.1, comment="", time=now - 500)
    fake.positions = [SimpleNamespace(ticket=15, magic=0, reason=0, **pos), SimpleNamespace(ticket=16, magic=MAGIC, reason=3, **pos)]
    c = make(fake)                                                                                  # reading needs no trading switch
    got = c.get("/trade/manual", params={"days": 3, "symbols": "EURUSD,XAUUSD"}).json()
    assert [p["ticket"] for p in got["open"]] == [15] and got["open"][0]["profit"] == 4.9 and got["open"][0]["sl"] == 1.099
    a, b = sorted(got["closed"], key=lambda x: x["ticket"])
    assert (a["symbol"], a["side"], a["volume"], a["order_sl"], a["exit"]) == ("EURUSD", "BUY", 0.1, 1.095, "stop")
    assert abs(a["exit_price"] - 1.0995) < 1e-9 and a["profit"] == -6.5
    assert abs(a["risk_per_price"] - 10_000) < 100                                                  # 0.1 lots: 1 per pip
    assert (b["ticket"], b["side"], b["order_sl"], b["exit"], b["profit"]) == (12, "SELL", None, "hand", 9.0)
    assert fake.sent == []
