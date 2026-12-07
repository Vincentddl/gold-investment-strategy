"""Historical SQLite account matching the archived Stage 8F conventions."""
from datetime import datetime
from math import floor

from replay_engine import ResearchReplay, ts


class OriginalFReplay(ResearchReplay):
    """Store binary64 values without cent rounding, with calendar-day interest."""

    def setup_original_f(self, account, created, annual_rate):
        config = dict(lot="100", commission="0.00025", minimum="5",
                      slippage="0.0005", buffer="0.03", max_jump="0.15",
                      max_delay_hours=24, annual_rate=annual_rate,
                      research_profile="ORIGINAL_F_FULL_PRECISION",
                      cash_basis="effective calendar-day / 365.25, first session zero")
        version = f"ORIGINAL_F_{annual_rate}"
        self.version(version, config)
        self.account(account, version, "518880", 100000, created)

    def accept_f_session(self, account, snapshot_id, clock):
        clock = ts(clock)
        with self.tx("historical original F session"):
            account_row, config = self.config(account)
            quote = self.one("SELECT * FROM snapshots WHERE id=?", (snapshot_id,))
            if (quote["asset"] != account_row["asset"] or
                    quote["close_at"] != clock or quote["available_at"] > clock):
                raise ValueError("wrong session or unavailable F quote")
            marked = self.db.execute(
                "SELECT * FROM nav WHERE account=? AND close_at=?", (account, clock)
            ).fetchone()
            if marked:
                if marked["snapshot"] != snapshot_id:
                    raise ValueError("valuation conflict")
                return
            position = self.one("SELECT * FROM positions WHERE account=?", (account,))
            last = position["last_close"]
            if clock < account_row["created"] or (last and last >= clock):
                raise ValueError("out of sequence valuation")
            if self.db.execute("""SELECT 1 FROM orders o WHERE account=? AND due<?
                AND (SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1)
                NOT IN ('SETTLED','SKIPPED','EXPIRED')""", (account, clock)).fetchone():
                raise ValueError("earlier unprocessed F order")
            cash, units, price = map(float, (position["cash"], position["units"], quote["price"]))
            days = (datetime.fromisoformat(clock).date() -
                    datetime.fromisoformat(last).date()).days if last else 0
            interest = cash * ((1 + config["annual_rate"]) ** (days / 365.25) - 1)
            cash += interest
            self.db.execute("INSERT INTO cash_events VALUES(?,?,?)", (account, clock, repr(interest)))
            order = self.db.execute("""SELECT o.id,s.target FROM orders o
                JOIN signals s ON o.signal=s.id WHERE o.account=? AND o.due=?""",
                (account, clock)).fetchone()
            if order:
                cash, units = self._fill_original_f(order, config, snapshot_id, clock,
                                                    cash, units, price)
            nav = cash + units * price
            self.db.execute("INSERT INTO nav VALUES(?,?,?,?,?,?)",
                            (account, clock, snapshot_id, repr(cash), repr(units), repr(nav)))
            self.db.execute("UPDATE positions SET cash=?,units=?,last_close=? WHERE account=?",
                            (repr(cash), repr(units), clock, account))

    def _fill_original_f(self, order, config, snapshot_id, clock, cash, units, price):
        order_id = order["id"]
        if self.state(order_id) != "PENDING":
            raise ValueError("unexpected F order state")
        lot, rate, minimum, slip, buffer = (float(config[k]) for k in
                                             ("lot", "commission", "minimum", "slippage", "buffer"))
        target = float(order["target"])
        wealth = cash + units * price
        quantity = 0
        if abs(target - units * price / wealth) >= buffer:
            desired_lots = floor(target * wealth / price / lot)
            quantity = desired_lots * lot - units
        if quantity > 0:
            buy_price = price * (1 + slip)
            available_lots = floor(min(cash / (buy_price * (1 + rate)),
                                       max(0.0, cash - minimum) / buy_price) / lot)
            quantity = min(quantity, available_lots * lot)
        if quantity:
            fill_price = price * (1 + slip if quantity > 0 else 1 - slip)
            fee = max(minimum, abs(quantity) * fill_price * rate)
            if cash - quantity * fill_price - fee >= -1e-8:
                cash -= quantity * fill_price + fee
                units += quantity
                self.event(order_id, "VALIDATED", clock, "original F accounting checks")
                self.db.execute("INSERT INTO fills VALUES(?,?,?,?,?,?,?,?)",
                                (order_id, snapshot_id, repr(quantity), repr(fill_price),
                                 repr(fee), repr(cash), repr(units), clock))
                self.event(order_id, "SETTLED", clock, "original F book convention")
                return cash, units
        self.event(order_id, "SKIPPED", clock, "original F buffer, lot or cash condition")
        return cash, units
