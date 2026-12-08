"""Evaluate a timestamped 518880 paper quote, without placing or simulating a fill."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import json
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
D = Decimal
TICK = D("0.001")


def stamp(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError("timestamp requires offset")
    return t.astimezone(timezone.utc)


def positive(v):
    n = D(str(v))
    if not n.is_finite() or n <= 0:
        raise ValueError("expected finite positive number")
    return n


def evaluate(row):
    """Evidence preflight only. Authenticity and venue status must come from the capture layer."""
    out = {"mode": "paper_only", "fill": None}
    def result(status, **detail):
        return dict(out, status=status, **detail)

    if row.get("asset") != "518880" or row.get("side") not in {"BUY", "SELL"}:
        return result("INVALID_ASSET_OR_SIDE")
    try:
        start, end, decision = map(stamp, (row["session_open"], row["session_close"], row["decision_at"]))
    except (ValueError, TypeError, KeyError):
        return result("MISSING_OR_INVALID_SESSION")
    if (row.get("calendar_verified") is not True or row.get("venue_open") is not True
            or not start <= decision < end
            or start.astimezone(TZ).date() != end.astimezone(TZ).date()):
        return result("SESSION_NOT_VERIFIED_OR_NOT_OPEN")

    def observation(key):
        item = row[key]
        point, available = stamp(item["observed_at"]), stamp(item["available_at"])
        source = item.get("source", "")
        if (not isinstance(source, str) or not source.strip()
                or not start <= point <= available <= decision
                or decision - point > timedelta(seconds=60)):
            raise ValueError("stale, unavailable, or unaudited observation")
        return positive(item["value"])

    side = row["side"]
    try:
        bid, ask = observation("bid"), observation("ask")
        if bid > ask:
            raise ValueError("crossed quote")
    except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError):
        return result("MISSING_OR_INVALID_BOOK")
    if side == "SELL":
        return result("SELL_PAPER_REVIEW", observed_bid=str(bid))
    try:
        if row["iopv"].get("kind") != "published_iopv":
            raise ValueError("proxy is not a published IOPV")
        iopv = observation("iopv")
    except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError):
        return result("MISSING_OR_INVALID_IOPV")
    premium = ask / iopv - 1
    if premium > D("0.010"):
        return result("BUY_PREMIUM_BLOCK", observed_ask=str(ask), premium=str(premium))
    # Shadow-only cap: quantize down so the rounded value never exceeds the cap.
    cap = (iopv * D("1.002")).quantize(TICK, rounding=ROUND_DOWN)
    return result("BUY_PAPER_REVIEW" if ask <= cap else "WAIT_PRICE_OUTSIDE_PAPER_CAP",
                  observed_ask=str(ask), premium=str(premium), paper_limit_cap=str(cap))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate(json.loads(args.input.read_text(encoding="utf-8"))), indent=2))
