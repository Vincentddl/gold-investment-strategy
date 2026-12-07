"""G8 execution & shadow enhancements layered cleanly over frozen v3.0-beta rules.

Preserves all v3.0-beta signal formulas and frozen parameters untouched while adding:
1. Official-calendar-aware weekly continuity across full-holiday weeks (Spring Festival / National Day).
2. Parallel `B_MONTHLY` shadow account (weekly signal & confirmation, monthly execution gate).
3. Immutable idle-cash yield accrual ledger (money-market / 511880 proxy, zero look-ahead).
4. Zero-look-ahead ETF secondary-market buy-premium guard using lagged NAV * (Au_t / Au_{t-1}).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN
import json
from pathlib import Path
import sys

HOTFIX_DIR = Path(__file__).resolve().parents[1] / "G7_validation/inputs/Gold_Stage8G_Hotfix"
if str(HOTFIX_DIR) not in sys.path:
    sys.path.insert(0, str(HOTFIX_DIR))

from core import D, canon, dec, digest, money, ts  # noqa: E402
from integration import ASSETS, FROZEN, Integrated, confirm, factors  # noqa: E402

ENHANCED_MODELS = ("A", "B", "B_MONTHLY", "C", "HOLD", "FIXED70")


class EnhancedIntegrated(Integrated):
    """Non-breaking extension of Integrated for forward shadow comparison & execution safety."""

    def __init__(self, path):
        super().__init__(path)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS cash_interest(
                id TEXT PRIMARY KEY,
                account TEXT NOT NULL REFERENCES accounts(id),
                from_close TEXT NOT NULL,
                to_close TEXT NOT NULL,
                days INTEGER NOT NULL,
                annual_rate TEXT NOT NULL,
                cash_before TEXT NOT NULL,
                interest TEXT NOT NULL,
                cash_after TEXT NOT NULL,
                at TEXT NOT NULL,
                UNIQUE(account, to_close)
            );
            CREATE TABLE IF NOT EXISTS nav_reference(
                id TEXT PRIMARY KEY,
                asset TEXT NOT NULL,
                close_at TEXT NOT NULL,
                available_at TEXT NOT NULL,
                unit_nav TEXT NOT NULL,
                au_close TEXT NOT NULL,
                source TEXT NOT NULL,
                UNIQUE(asset, close_at)
            );
            """
        )
        for table in ("cash_interest", "nav_reference"):
            for op in ("UPDATE", "DELETE"):
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS no_{op}_{table} BEFORE {op} ON {table} "
                    "BEGIN SELECT RAISE(ABORT,'immutable record'); END"
                )

    def setup_enhanced(
        self,
        branch: str,
        capital,
        created: str,
        *,
        cash_annual_rate: str = "0.018",
        max_buy_premium: str = "0.010",
    ):
        """Initialize the 6 parallel accounts (adding B_MONTHLY) with execution safety guards."""
        _, asset = ASSETS[branch]
        rate_dec = dec(cash_annual_rate)
        prem_dec = dec(max_buy_premium)
        if not D(0) <= rate_dec < D("0.20"):
            raise ValueError("invalid cash_annual_rate")
        if not D(0) <= prem_dec < D("0.20"):
            raise ValueError("invalid max_buy_premium")
        cfg = dict(
            lot="0.00000001" if branch == "GLOBAL" else "100",
            commission="0.001" if branch == "GLOBAL" else "0.00025",
            minimum="0" if branch == "GLOBAL" else "5",
            slippage="0" if branch == "GLOBAL" else "0.0005",
            buffer="0" if branch == "GLOBAL" else "0.03",
            max_jump="0.15",
            max_delay_hours=24,
            cash_annual_rate=str(rate_dec),
            max_buy_premium=str(prem_dec),
            frozen=FROZEN,
            branch=branch,
            schema="G8_ENHANCED_V1",
        )
        ver_id = f"{branch}-G8E"
        with self.tx("setup_enhanced"):
            self.version(ver_id, cfg)
            for m in ENHANCED_MODELS:
                self.account(f"{branch}_{m}", ver_id, asset, capital, created)

    def add_nav_reference(
        self,
        asset: str,
        close_at: str,
        available_at: str,
        unit_nav,
        au_close,
        source: str,
        asof: str,
    ) -> str:
        """Record verified prior-day ETF unit NAV and same-day SGE Au99.99 close for IOPV estimation."""
        c, a, t = map(ts, (close_at, available_at, asof))
        nav_v, au_v = dec(unit_nav), dec(au_close)
        if not c <= a <= t or nav_v <= 0 or au_v <= 0 or not source.strip():
            raise ValueError("invalid nav_reference")
        payload = [asset, c, a, str(nav_v), str(au_v), source]
        rid = digest(payload)
        with self.tx("nav_reference"):
            self.put("nav_reference", "id", (rid, asset, c, a, str(nav_v), str(au_v), source))
        return rid

    def estimate_etf_premium(self, asset: str, due_close_at: str, etf_price: Decimal, asof: str):
        """Zero-look-ahead secondary-market premium using lagged unit NAV * (Au_t / Au_{t-1}).

        Returns (premium_decimal_or_None, diagnostic_dict).
        """
        due_c, t = ts(due_close_at), ts(asof)
        ref = self.db.execute(
            "SELECT * FROM nav_reference WHERE asset=? AND close_at<? AND available_at<=? "
            "ORDER BY close_at DESC, available_at DESC LIMIT 1",
            (asset, due_c, t),
        ).fetchone()
        if ref is None:
            return None, {"status": "no_prior_nav_reference"}
        au_today = self.db.execute(
            "SELECT * FROM snapshots WHERE asset='Au99.99' AND close_at>=? AND close_at<=? AND available_at<=? "
            "ORDER BY close_at DESC, available_at DESC LIMIT 1",
            (ref["close_at"], ts((datetime.fromisoformat(due_c) + timedelta(hours=2)).isoformat()), t),
        ).fetchone()
        if au_today is None or au_today["close_at"] <= ref["close_at"]:
            return None, {"status": "no_contemporary_au9999"}
        implied_iopv = dec(ref["unit_nav"]) * (dec(au_today["price"]) / dec(ref["au_close"]))
        premium = etf_price / implied_iopv - D(1)
        return premium, {
            "status": "ok",
            "ref_close_at": ref["close_at"],
            "ref_unit_nav": ref["unit_nav"],
            "ref_au_close": ref["au_close"],
            "au_today": au_today["price"],
            "implied_iopv": str(implied_iopv.quantize(D("0.0001"))),
            "etf_price": str(etf_price),
            "premium": str(premium.quantize(D("0.000001"))),
        }

    def _is_calendar_consecutive(self, trend_asset: str, prior_observed: str, current_observed: str) -> bool:
        """True iff every intermediate Saturday between prior_observed and current_observed had 0 sessions."""
        p_dt = datetime.fromisoformat(prior_observed)
        c_dt = datetime.fromisoformat(current_observed)
        delta_days = (c_dt.date() - p_dt.date()).days
        if delta_days <= 0 or delta_days % 7 != 0:
            return False
        if delta_days == 7:
            return True
        cursor = p_dt
        while cursor + timedelta(days=7) < c_dt:
            nxt = cursor + timedelta(days=7)
            has_session = self.db.execute(
                "SELECT 1 FROM calendar WHERE asset=? AND close_at>? AND close_at<=? LIMIT 1",
                (trend_asset, ts(cursor.isoformat()), ts(nxt.isoformat())),
            ).fetchone()
            if has_session:
                return False
            cursor = nxt
        return True

    def weekly_enhanced(self, branch: str, observed: str, asof: str):
        """Holiday-safe weekly evaluation supporting 6 parallel accounts including B_MONTHLY."""
        o, t = ts(observed), ts(asof)
        dt = datetime.fromisoformat(o)
        week = dt.date().isoformat()
        trend, asset = ASSETS[branch]
        if dt.weekday() != 5 or o != t:
            raise ValueError("Saturday UTC decision required")

        with self.tx("weekly_enhanced"):
            existing = self.db.execute(
                "SELECT payload FROM weekly WHERE branch=? AND week=?", (branch, week)
            ).fetchone()
            if existing:
                return json.loads(existing[0])

            prior = self.db.execute(
                "SELECT * FROM weekly WHERE branch=? ORDER BY week DESC LIMIT 1", (branch,)
            ).fetchone()
            if prior and (datetime.fromisoformat(week) - datetime.fromisoformat(prior["week"])).days <= 0:
                raise ValueError("out of sequence weekly state")

            if not self.db.execute("SELECT 1 FROM calendar WHERE asset=? AND close_at>?", (trend, o)).fetchone():
                raise ValueError("future calendar missing")

            week_window_start = ts((dt - timedelta(days=7)).isoformat())
            week_sessions = self.db.execute(
                "SELECT close_at FROM calendar WHERE asset=? AND close_at>? AND close_at<=? ORDER BY close_at",
                (trend, week_window_start, o),
            ).fetchall()
            if not week_sessions:
                return {
                    "status": "HOLIDAY_NO_SESSION",
                    "branch": branch,
                    "week": week,
                    "observed": o,
                    "detail": "full holiday week with zero eligible sessions; confirmation state preserved",
                }

            tr = self.history(trend, o, 220)
            if tr[-1]["close_at"] != week_sessions[-1][0]:
                raise ValueError("missing latest session close of current week")

            if branch == "GLOBAL":
                vol, fxids = [], []
                for r in tr[-61:]:
                    fx = self.db.execute(
                        'SELECT * FROM snapshots WHERE asset="USDCNY" AND available_at<=? AND close_at<=? '
                        "ORDER BY close_at DESC,available_at DESC,id DESC LIMIT 1",
                        (r["close_at"], r["close_at"]),
                    ).fetchone()
                    if fx is None or datetime.fromisoformat(r["close_at"]) - datetime.fromisoformat(
                        fx["close_at"]
                    ) > timedelta(days=14):
                        raise ValueError("missing/stale FX")
                    vol.append(float(r["price"]) * float(fx["price"]) / 31.1034768)
                    fxids.append(fx["id"])
            else:
                vol, fxids = [float(r["price"]) for r in tr[-61:]], []

            f = factors([float(r["price"]) for r in tr], vol)
            m, cb = self.gate(o)
            f.update(M=m, cb=cb)

            prev = json.loads(prior["payload"]) if prior else None
            consecutive = bool(prior and self._is_calendar_consecutive(trend, prior["observed"], o))

            due_row = self.one(
                "SELECT close_at FROM calendar WHERE asset=? AND close_at>? ORDER BY close_at LIMIT 1",
                (asset, o),
            )
            due_month = due_row[0][:7]

            raw = {"A": f["V"], "B": f["T"] * f["V"], "B_MONTHLY": f["T"] * f["V"], "C": f["T"] * f["V"] * m}
            result = dict(
                status="OK",
                branch=branch,
                week=week,
                observed=o,
                consecutive=consecutive,
                due_close=due_row[0],
                factors=f,
                models={},
            )
            ids = [r["id"] for r in tr] + fxids

            for model in ENHANCED_MODELS:
                name = f"{branch}_{model}"
                _, cfg = self.config(name)
                if cfg.get("frozen") != FROZEN:
                    raise ValueError("frozen config mismatch")
                old = prev["models"][model] if prev and model in prev["models"] else {}
                u = old.get("u", 0)
                z = raw.get(model)
                if z is not None:
                    u = confirm(z, u, old.get("raw") if consecutive else None)
                    target = 0.3 + 0.7 * u
                else:
                    target = 1.0 if model == "HOLD" else 0.7

                last_exec_month = old.get("last_order_month")
                should_schedule = True
                if model == "HOLD" and prior:
                    should_schedule = False
                elif model == "B_MONTHLY" and prior and last_exec_month == due_month:
                    should_schedule = False

                oid = self.signal(name, o, round(target, 12), ids, t) if should_schedule else None
                order_month = due_month if should_schedule else last_exec_month
                result["models"][model] = dict(
                    raw=z,
                    u=u,
                    target=target,
                    order=oid,
                    last_order_month=order_month,
                )

            self.db.execute("INSERT INTO weekly VALUES(?,?,?,?)", (branch, week, o, canon(result)))
            return result

    def _accrue_cash_interest(self, account: str, due_close_at: str, asof: str):
        """Credit calendar-day compounded idle-cash interest up to due_close_at (idempotent)."""
        _, cfg = self.config(account)
        annual_rate = dec(cfg.get("cash_annual_rate", "0"))
        if annual_rate <= 0:
            return D(0)
        existing = self.db.execute(
            "SELECT interest FROM cash_interest WHERE account=? AND to_close=?",
            (account, due_close_at),
        ).fetchone()
        if existing:
            return dec(existing[0])

        a_row = self.one("SELECT * FROM accounts WHERE id=?", (account,))
        pos = self.one("SELECT * FROM positions WHERE account=?", (account,))
        start_ts = pos["last_close"] or a_row["created"]
        d0 = datetime.fromisoformat(start_ts).date()
        d1 = datetime.fromisoformat(due_close_at).date()
        days = (d1 - d0).days
        if days <= 0:
            return D(0)

        cash_before = dec(pos["cash"])
        if cash_before <= 0:
            return D(0)

        # Compounded calendar-day yield matching Stage 8F convention: (1 + r)^(days/365) - 1
        factor = D(str((1.0 + float(annual_rate)) ** (days / 365.0) - 1.0))
        interest = money(cash_before * factor)
        cash_after = cash_before + interest
        rec_id = digest([account, start_ts, due_close_at, str(annual_rate), str(cash_before)])
        self.db.execute(
            "INSERT INTO cash_interest VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                rec_id,
                account,
                start_ts,
                due_close_at,
                days,
                str(annual_rate),
                str(cash_before),
                str(interest),
                str(cash_after),
                asof,
            ),
        )
        if interest > 0:
            self.db.execute("UPDATE positions SET cash=? WHERE account=?", (str(cash_after), account))
        return interest

    def execute_enhanced(self, oid: str, snapshot: str, asof: str):
        """Execute an order with idle-cash interest accrual and zero-look-ahead buy-premium guard."""
        t = ts(asof)
        with self.tx("execute_enhanced"):
            order = self.one("SELECT * FROM orders WHERE id=?", (oid,))
            state = self.state(oid)
            if state == "SETTLED":
                return dict(self.one("SELECT * FROM fills WHERE order_id=?", (oid,)))
            if state in ("SKIPPED", "EXPIRED", "BLOCKED_HIGH_PREMIUM"):
                return {"state": state}

            a, cfg = self.config(order["account"])
            s = self.one("SELECT * FROM snapshots WHERE id=?", (snapshot,))
            due = order["due"]
            if t < due or s["available_at"] > t or s["close_at"] != due or s["asset"] != a["asset"]:
                raise ValueError("wrong session or unavailable quote")

            if (datetime.fromisoformat(t) - datetime.fromisoformat(due)).total_seconds() > float(
                cfg["max_delay_hours"]
            ) * 3600:
                self.event(oid, "EXPIRED", t, "execution window elapsed")
                return {"state": "EXPIRED"}

            # 1. Accrue idle cash interest prior to sizing & settlement
            self._accrue_cash_interest(a["id"], due, t)

            pos = self.one("SELECT * FROM positions WHERE account=?", (a["id"],))
            if pos["last_close"] and due <= pos["last_close"]:
                raise ValueError("out of sequence or already marked")

            p = dec(s["price"])
            prev = self.db.execute(
                "SELECT price FROM snapshots WHERE asset=? AND close_at<? AND available_at<=? "
                "ORDER BY close_at DESC,available_at DESC LIMIT 1",
                (a["asset"], due, t),
            ).fetchone()
            if prev and abs(p / dec(prev[0]) - 1) > dec(cfg["max_jump"]):
                self.event(oid, "BLOCKED", t, "abnormal price jump")
                self.db.execute(
                    "INSERT INTO alerts(at,operation,detail) VALUES(?,?,?)",
                    (t, "execute_enhanced", "abnormal price jump " + oid),
                )
                return {"state": "BLOCKED"}

            cash, units = dec(pos["cash"]), dec(pos["units"])
            nav = cash + units * p
            w = dec(self.one("SELECT target FROM signals WHERE id=?", (order["signal"],))[0])
            lot = dec(cfg["lot"])
            rate = dec(cfg["commission"])
            minimum = dec(cfg["minimum"])
            slip = dec(cfg["slippage"])

            if abs(w - units * p / nav) < dec(cfg["buffer"]):
                q = D(0)
            else:
                q = (w * nav / p / lot).to_integral_value(rounding=ROUND_DOWN) * lot - units

            # 2. Zero-look-ahead buy-premium guard (never blocks protective SELL orders!)
            max_prem = dec(cfg.get("max_buy_premium", "0"))
            if q > 0 and max_prem > 0 and a["asset"] == "518880":
                prem, diag = self.estimate_etf_premium(a["asset"], due, p, t)
                if prem is not None and prem > max_prem:
                    detail = f"buy blocked: ETF premium {float(prem)*100:.2f}% > {float(max_prem)*100:.2f}% ({canon(diag)})"
                    self.event(oid, "BLOCKED_HIGH_PREMIUM", t, detail)
                    self.db.execute(
                        "INSERT INTO alerts(at,operation,detail) VALUES(?,?,?)",
                        (t, "premium_guard", detail),
                    )
                    return {"state": "BLOCKED_HIGH_PREMIUM", "premium": str(prem), "diagnostic": diag}

            fill = p * (1 + slip if q > 0 else 1 - slip)
            if q > 0:
                cap = min(cash / (fill * (1 + rate)), max(D(0), cash - minimum) / fill)
                q = min(q, (cap / lot).to_integral_value(rounding=ROUND_DOWN) * lot)
            fee = money(max(minimum, abs(q) * fill * rate)) if q else D(0)
            debit = money(q * fill) + fee
            if q and (cash - debit < 0 or units + q < 0):
                raise ValueError("insufficient funds")
            if not q:
                self.event(oid, "SKIPPED", t, "buffer or lot constraint")
                return {"state": "SKIPPED"}

            cash -= debit
            units += q
            self.event(oid, "VALIDATED", t, "checks passed")
            self.db.execute(
                "INSERT INTO fills VALUES(?,?,?,?,?,?,?,?)",
                (oid, snapshot, str(q), str(fill), str(fee), str(cash), str(units), t),
            )
            self.db.execute(
                "UPDATE positions SET cash=?,units=?,last_close=? WHERE account=?",
                (str(cash), str(units), due, a["id"]),
            )
            self.event(oid, "SETTLED", t, "atomic fill and position update")
            return dict(self.one("SELECT * FROM fills WHERE order_id=?", (oid,)))

    def settle_session_enhanced(self, asset: str, close_at: str, snapshot: str, asof: str):
        """Settle all enhanced accounts for a trading session (including idle cash interest on no-order weeks)."""
        c, t = ts(close_at), ts(asof)
        out = {}
        self.expire(t)
        for a in self.db.execute("SELECT id FROM accounts WHERE asset=? ORDER BY id", (asset,)).fetchall():
            name = a[0]
            try:
                orders = self.db.execute(
                    "SELECT id FROM orders WHERE account=? AND due=?", (name, c)
                ).fetchall()
                if orders:
                    for order in orders:
                        self.execute_enhanced(order[0], snapshot, t)
                else:
                    with self.tx("accrue_no_order"):
                        self._accrue_cash_interest(name, c, t)
                out[name] = self._mark_allowing_premium_hold(name, snapshot, t)
            except Exception as exc:
                out[name] = {"error": str(exc)}
        return out

    def _mark_allowing_premium_hold(self, account: str, snapshot: str, t: str):
        """Mark account NAV after terminal states (including BLOCKED_HIGH_PREMIUM)."""
        with self.tx("mark_enhanced"):
            a, _ = self.config(account)
            s = self.one("SELECT * FROM snapshots WHERE id=?", (snapshot,))
            p = self.one("SELECT * FROM positions WHERE account=?", (account,))
            c = s["close_at"]
            existing = self.db.execute(
                "SELECT * FROM nav WHERE account=? AND close_at=?", (account, c)
            ).fetchone()
            if existing:
                if existing["snapshot"] != snapshot:
                    raise ValueError("immutable valuation conflict")
                return dict(existing)
            if (
                s["asset"] != a["asset"]
                or s["available_at"] > t
                or c < a["created"]
                or (p["last_close"] and c < p["last_close"])
            ):
                raise ValueError("invalid valuation sequence")
            pending = self.db.execute(
                "SELECT o.id FROM orders o WHERE o.account=? AND o.due<=? AND "
                "(SELECT state FROM events WHERE order_id=o.id ORDER BY seq DESC LIMIT 1) "
                "NOT IN ('SETTLED','SKIPPED','EXPIRED','BLOCKED_HIGH_PREMIUM')",
                (account, c),
            ).fetchone()
            if pending:
                raise ValueError("unresolved order before mark")
            value = money(dec(p["cash"]) + dec(p["units"]) * dec(s["price"]))
            self.db.execute(
                "INSERT INTO nav VALUES(?,?,?,?,?,?)",
                (account, c, snapshot, p["cash"], p["units"], str(value)),
            )
            self.db.execute("UPDATE positions SET last_close=? WHERE account=?", (c, account))
            return dict(self.one("SELECT * FROM nav WHERE account=? AND close_at=?", (account, c)))
