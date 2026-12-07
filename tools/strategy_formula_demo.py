"""Reproduce the execution specification on two synthetic CNY weeks."""
import json
import sys
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/G7_validation/inputs/Gold_Stage8G_Hotfix"))
from integration import Integrated

FIRST_WEEK = date(2025, 1, 4)
OBSERVATIONS = (FIRST_WEEK, FIRST_WEEK + timedelta(days=7))
ACCOUNT = "CNY_B"
FIXTURE = "SYNTHETIC_EXECUTION_SPEC"


def timestamp(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), timezone.utc).isoformat()


def dates_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def run_demo():
    days = [day for day in dates_between(FIRST_WEEK - timedelta(days=350),
                                         OBSERVATIONS[-1] + timedelta(days=3))
            if day.weekday() < 5]
    with TemporaryDirectory(prefix="gold_formula_") as folder:
        # Use a fresh SQLite database and only synthetic snapshots.
        with closing(Integrated(Path(folder) / "formula-demo.db")) as engine:
            engine.setup("CNY", "100000", timestamp(FIRST_WEEK - timedelta(days=1), 0))
            engine.calendar("Au99.99", [timestamp(day, 7, 30) for day in days])
            engine.calendar("518880", [timestamp(day, 7) for day in days])
            result = []
            next_price = iter(enumerate(days))
            pending = next(next_price, None)
            for index, day in enumerate(OBSERVATIONS, 1):
                now = timestamp(day, 12)
                with engine.tx("synthetic quotes"):
                    while pending is not None and pending[1] < day:
                        i, market_day = pending
                        close = timestamp(market_day, 7, 30)
                        available = timestamp(market_day, 7, 40)
                        engine.snapshot("Au99.99", close, available, str(700 + i / 10), FIXTURE, now)
                        pending = next(next_price, None)
                plan = engine.weekly("CNY", now, now)
                model = plan["models"]["B"]
                due = engine.one("SELECT due FROM orders WHERE id=?", (model["order"],))["due"]
                due_day = datetime.fromisoformat(due).date()
                seen = timestamp(due_day, 7, 40)
                snapshot = engine.snapshot("518880", due, seen, "10.00", FIXTURE, seen)
                settled = engine.settle_session("518880", due, snapshot, seen)
                if any("error" in item for item in settled.values()):
                    raise RuntimeError(f"synthetic settlement failed: {settled}")
                fill = engine.one("SELECT * FROM fills WHERE order_id=?", (model["order"],))
                count = engine.one("SELECT COUNT(*) AS n FROM fills")["n"]
                repeated = engine.execute(model["order"], snapshot, seen)
                after = engine.one("SELECT COUNT(*) AS n FROM fills")["n"]
                result.append({
                    "week": index, "factors": plan["factors"], "raw": model["raw"],
                    "u": model["u"], "w": model["target"], "due": due,
                    "quantity": fill["qty"], "fee": fill["fee"], "cash": fill["cash_after"],
                    "units": fill["units_after"], "nav": settled[ACCOUNT]["value"],
                    "repeat_kept_fill": count == after and repeated == dict(fill),
                })
            return {"data": "synthetic", "mode": "paper_only", "model": "B", "weeks": result}


if __name__ == "__main__":
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
