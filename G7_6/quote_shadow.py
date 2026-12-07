"""Strict, offline-first review of non-adjusted 518880 daily close candidates."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

SYMBOL = "518880"
TENCENT_SYMBOL = "sh518880"
SHANGHAI = timezone(timedelta(hours=8))
TENCENT = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
EASTMONEY = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SINA = "https://finance.sina.com.cn/realstock/company/sh518880/hisdata_klc2/klc_kl.js"
MAX_BODY = 2_000_000
MIN_ANCHORS = 10
LOOKBACK_DAYS = 35


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def iso_day(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("expected ISO calendar date")
    return date.fromisoformat(value)


def price(value) -> Decimal:
    try:
        value = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("invalid price") from exc
    if (not value.is_finite() or not 0 < value < 1_000_000 or
            value.normalize().as_tuple().exponent < -3):
        raise ValueError("price must be positive, finite and at most three decimals")
    return value


def normalize(rows) -> dict[date, Decimal]:
    quotes = {}
    for day, open_, close, high, low in rows:
        day = iso_day(day)
        if day.weekday() >= 5 or day < date(2013, 7, 29):
            raise ValueError(f"invalid session label for 518880: {day}")
        if day in quotes:
            raise ValueError(f"duplicate session: {day}")
        o, c, h, l = map(price, (open_, close, high, low))
        if not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError(f"inconsistent OHLC: {day}")
        quotes[day] = c
    if not quotes:
        raise ValueError("empty daily bars")
    return quotes


def from_eastmoney(raw: bytes) -> dict[date, Decimal]:
    result = json.loads(raw)
    data = result.get("data")
    if result.get("rc") != 0 or not isinstance(data, dict):
        raise ValueError("Eastmoney has no successful data payload")
    if str(data.get("code")) != SYMBOL or data.get("market") != 1:
        raise ValueError("Eastmoney instrument mismatch")
    return normalize(row.split(",")[:5] for row in data["klines"])


def from_tencent(raw: bytes) -> dict[date, Decimal]:
    result = json.loads(raw)
    data = result.get("data")
    if result.get("code") != 0 or not isinstance(data, dict) or set(data) != {TENCENT_SYMBOL}:
        raise ValueError("Tencent instrument mismatch or unsuccessful result")
    bars = data[TENCENT_SYMBOL]
    if "day" not in bars or "qfqday" in bars or "hfqday" in bars:
        raise ValueError("Tencent must return an explicit unadjusted day series")
    return normalize(row[:5] for row in bars["day"])


def from_sina(raw: bytes) -> dict[date, Decimal]:
    # Decode with the installed AKShare decoder. Pass only validated encoded
    # data to it. JavaScript from the remote response is never evaluated.
    from akshare.fund.fund_etf_sina import hk_js_decode, py_mini_racer
    match = re.match(rb'\s*var KLC_K2_sh518880\s*=\s*"([A-Za-z0-9+/=]+)"\s*;', raw)
    if not match:
        raise ValueError("Sina instrument or compressed payload mismatch")
    vm = py_mini_racer.MiniRacer()
    vm.eval(hk_js_decode)
    data = vm.call("d", match.group(1).decode("ascii"))
    return normalize((r["date"][:10],r["open"],r["close"],r["high"],r["low"]) for r in data)


def from_archive(raw: bytes) -> dict[date, Decimal]:
    table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    return normalize((r["日期"],r["开盘"],r["收盘"],r["最高"],r["最低"]) for r in table)


PARSE = {"eastmoney": from_eastmoney, "tencent": from_tencent, "sina": from_sina}


def capture(source: str, directory: Path, name: str, start: date, end: date, limit=110) -> dict:
    """Do one bounded HTTPS request, persisting the response before decoding."""
    if source == "eastmoney":
        url = EASTMONEY + "?" + urlencode({
            "fields1":"f1,f2,f3,f4,f5,f6",
            "fields2":"f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt":"101","fqt":"0","beg":start.strftime("%Y%m%d"),"end":end.strftime("%Y%m%d"),
            "secid":"1.518880","ut":"7eea3edcaed734bea9cbfc24409ed989"})
    elif source == "tencent":
        if not 1 <= limit <= 640:
            raise ValueError("Tencent limit outside supported window")
        url = TENCENT + "?" + urlencode({"param":f"sh518880,day,{start},{end},{limit},"})
    elif source == "sina":
        url = SINA
    else:
        raise ValueError("unknown source")
    event = dict(source=source, url=url, start=str(start),end=str(end),
                 started_at=datetime.now(timezone.utc).isoformat())
    try:
        with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0","Accept":"*/*"}),
                     timeout=12) as response:
            payload = response.read(MAX_BODY + 1)
            if len(payload) > MAX_BODY:
                raise ValueError("response exceeds size limit")
            path = directory/f"{name}.raw"
            with path.open("xb") as stream:
                stream.write(payload)
            event.update(file=path.name, bytes=len(payload),http_status=response.status,
                         final_url=response.url,sha256=fingerprint(payload))
    except FileExistsError:
        raise
    except (OSError, ValueError) as exc:
        event["error"] = f"{type(exc).__name__}: {exc}"
    event["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    return event


@dataclass(frozen=True)
class Receipt:
    source: str
    payload: bytes | None
    error: str | None = None
    url: str = ""
    received_at: str = ""

    @classmethod
    def read(cls, directory: Path, event: dict) -> Receipt:
        if "file" in event and Path(event["file"]).name != event["file"]:
            raise ValueError("evidence file must be inside capture directory")
        raw = (directory/event["file"]).read_bytes() if "file" in event else None
        if raw is not None and fingerprint(raw) != event["sha256"]:
            raise ValueError("raw evidence checksum mismatch")
        return cls(event["source"],raw,event.get("error"),event["url"],event["retrieved_at"])

    @property
    def sha256(self) -> str:
        return fingerprint(self.payload) if self.payload is not None else ""

    def verify_request(self):
        if not self.url:
            return  # Injected fixtures, with no asserted remote origin.
        request_url = urlsplit(self.url)
        endpoint = urlsplit({"eastmoney":EASTMONEY,"tencent":TENCENT,"sina":SINA}[self.source])
        if (request_url.scheme,request_url.netloc,request_url.path)!=(endpoint.scheme,endpoint.netloc,endpoint.path):
            raise ValueError("unexpected evidence request URL")
        query = parse_qs(request_url.query)
        if self.source=="eastmoney" and (query.get("secid"),query.get("fqt"),query.get("klt"))!=(
                ["1.518880"],["0"],["101"]):
            raise ValueError("Eastmoney evidence must request 518880 raw daily quotes")
        if self.source=="tencent":
            params = query.get("param",[""])[0].split(",")
            if len(params)!=6 or params[:2]!=[TENCENT_SYMBOL,"day"] or params[-1]!="":
                raise ValueError("Tencent evidence must request 518880 raw daily quotes")


class ShadowStore:
    """An isolated SQLite ledger for candidates. The frozen archive is read-only."""

    def __init__(self,path: Path):
        if path.exists():
            raise FileExistsError("use a fresh G7.6 shadow database")
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE baseline(day TEXT PRIMARY KEY, close TEXT, sha256 TEXT NOT NULL);
            CREATE TABLE runs(id TEXT PRIMARY KEY, asof TEXT, cutoff TEXT,
                expected_dates TEXT, status TEXT, detail TEXT, selected_source TEXT,
                verified_for_orders INTEGER NOT NULL CHECK(verified_for_orders=0));
            CREATE TABLE receipts(run_id TEXT REFERENCES runs(id), source TEXT, url TEXT,
                received_at TEXT, sha256 TEXT, status TEXT, detail TEXT,
                PRIMARY KEY(run_id,source));
            CREATE TABLE candidates(run_id TEXT REFERENCES runs(id), day TEXT, close TEXT,
                source TEXT, sha256 TEXT, verified_for_orders INTEGER NOT NULL
                CHECK(verified_for_orders=0), PRIMARY KEY(run_id,day));
            CREATE TRIGGER no_baseline_update BEFORE UPDATE ON baseline
                BEGIN SELECT RAISE(ABORT,'immutable primary archive'); END;
            CREATE TRIGGER no_baseline_delete BEFORE DELETE ON baseline
                BEGIN SELECT RAISE(ABORT,'immutable primary archive'); END;
        """)

    def seed(self, archive_raw: bytes, through: date):
        if self.baseline():
            raise ValueError("primary archive already seeded")
        digest = fingerprint(archive_raw)
        quotes = from_archive(archive_raw)
        with self.db:
            self.db.executemany("INSERT INTO baseline VALUES(?,?,?)",
                                [(str(d),str(p),digest) for d,p in sorted(quotes.items()) if d<=through])

    def baseline(self) -> dict[date, Decimal]:
        return {iso_day(d):Decimal(p) for d,p in self.db.execute("SELECT day,close FROM baseline")}

    def review(self, name: str, asof: datetime, cutoff: date, expected: list[date],
               primary: Receipt, backup: Receipt, *, source_start: date | None = None) -> dict:
        if asof.utcoffset() is None or cutoff >= asof.astimezone(SHANGHAI).date():
            raise ValueError("use only dates strictly before the observed Shanghai date")
        if primary.source!="eastmoney" or backup.source!="tencent":
            raise ValueError("unexpected primary or backup provider")
        if not expected or max(expected)!=cutoff or len(set(expected))!=len(expected):
            raise ValueError("expected completed sessions must be unique and end at cutoff")
        if any(d.weekday()>=5 for d in expected):
            raise ValueError("expected session falls on weekend")
        baseline = self.baseline()
        if not baseline:
            raise ValueError("primary archive is empty")
        scope_start = source_start if source_start is not None else cutoff-timedelta(days=LOOKBACK_DAYS)
        if not scope_start <= min(expected) or not scope_start <= cutoff:
            raise ValueError("required sessions precede the review window")

        results = {}
        for receipt in (primary,backup):
            if receipt.received_at:
                seen = datetime.fromisoformat(receipt.received_at)
                if seen.utcoffset() is None or seen > asof:
                    raise ValueError("receipt comes after the review clock")
            try:
                receipt.verify_request()
                if receipt.payload is None:
                    results[receipt.source] = ("unavailable",receipt.error or "no payload",{},[])
                    continue
                data = PARSE[receipt.source](receipt.payload)
                eligible = {d:p for d,p in data.items() if scope_start<=d<=cutoff}
                if not eligible:
                    results[receipt.source] = ("missing","no data in requested window",{},
                                               sorted(d for d in data if d>cutoff))
                    continue
                results[receipt.source] = ("parsed","valid response",eligible,
                                           sorted(d for d in data if d>cutoff))
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                results[receipt.source] = ("invalid",str(exc),{},[])

        status_primary, _, main, _ = results["eastmoney"]
        _, _, alternate, _ = results["tencent"]
        conflicts = []
        for label,left,right in (("archive/eastmoney",baseline,main),
                                  ("archive/tencent",baseline,alternate),
                                  ("eastmoney/tencent",main,alternate)):
            conflicts.extend((label,str(d),str(left[d]),str(right[d]))
                             for d in sorted(left.keys() & right.keys()) if left[d]!=right[d])
        required = set(expected)
        unexpected = {source:sorted(d for d in quotes if d>max(baseline) and d not in required)
                      for source,(_,_,quotes,_) in results.items()}
        missing = {source:sorted(required-quotes.keys())
                   for source,(_,_,quotes,_) in results.items()}
        recent_start = cutoff-timedelta(days=LOOKBACK_DAYS)
        anchors = {source:sum(d>=recent_start for d in baseline.keys() & quotes.keys())
                   for source,(_,_,quotes,_) in results.items()}
        selected = None
        if conflicts:
            status = "HOLD_PRICE_CONFLICT"
        elif status_primary=="invalid":
            status = "HOLD_INVALID_PRIMARY"
        elif any(unexpected.values()):
            status = "HOLD_UNEXPECTED_SESSION"
        elif not missing["eastmoney"] and anchors["eastmoney"]>=MIN_ANCHORS:
            selected, status = primary, "PRIMARY_QUARANTINE"
        elif results["tencent"][0]=="invalid":
            status = "HOLD_INVALID_BACKUP"
        elif not missing["tencent"] and anchors["tencent"]>=MIN_ANCHORS:
            selected, status = backup, "BACKUP_QUARANTINE"
        elif missing["tencent"]:
            status = "HOLD_MISSING_SESSION"
        else:
            status = "HOLD_INSUFFICIENT_OVERLAP"
        chosen = results[selected.source][2] if selected else {}
        new = sorted((d,p) for d,p in chosen.items() if d in required and d not in baseline)
        report = dict(status=status,selected_source=selected.source if selected else None,
                      new_candidates=len(new),verified_for_orders=False, order_gate="HOLD",
                      primary_cache_last=str(max(baseline)),
                      anchors=anchors, missing=missing, unexpected=unexpected, conflicts=conflicts,
                      discarded_future={s:r[3] for s,r in results.items()},
                      receipts={s:{"status":r[0],"detail":r[1]} for s,r in results.items()})
        with self.db:
            self.db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,0)",
                            (name,asof.isoformat(),str(cutoff),dump(expected),status,
                             dump(report),report["selected_source"]))
            for receipt in (primary,backup):
                state,detail,_,_ = results[receipt.source]
                self.db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?,?)",
                                (name,receipt.source,receipt.url,receipt.received_at,
                                 receipt.sha256,state,detail))
            if selected is not None:
                self.db.executemany("INSERT INTO candidates VALUES(?,?,?,?,?,0)",
                                    [(name,str(d),str(p),selected.source,selected.sha256)
                                     for d,p in new])
        return report


def dump(value) -> str:
    return json.dumps(value,ensure_ascii=False,default=str,indent=2)
