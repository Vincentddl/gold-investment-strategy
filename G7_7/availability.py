"""Validate timestamps and source provenance for a read-only shadow run."""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from calendar_audit import CHINA, Session, h10_release_time


@dataclass(frozen=True)
class Response:
    url: str
    received_at: datetime
    sha256: str
    raw: bytes
    evidence_file: Path


@dataclass(frozen=True)
class Quote:
    source: str
    asset: str
    day: date
    value: Decimal
    response: Response


def load_response(folder: Path,event: dict):
    if not event.get("file"):
        return None
    file=folder/event["file"]
    if Path(event["file"]).name!=event["file"]:
        raise ValueError("archive response path is outside its capture folder")
    raw=file.read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    if digest!=event["sha256"]:
        raise ValueError(f"corrupt archived response: {file.name}")
    when=datetime.fromisoformat(event.get("received_at") or event["retrieved_at"])
    if when.utcoffset() is None:
        raise ValueError("capture clock must include its timezone")
    return Response(event.get("effective_url") or event.get("final_url") or event["url"],
                    when,digest,raw,file)


def read_manifest(folder, name="manifest.json"):
    return json.loads((folder/name).read_text(encoding="utf-8"))


def known_response(folder, name, manifest="manifest.json"):
    for item in read_manifest(folder,manifest):
        if item.get("name",item.get("source"))==name:
            return load_response(folder,item)
    return None


def host_path(response, host, path, port=None):
    url=urlsplit(response.url)
    if url.scheme!="https" or url.hostname!=host or url.path!=path or url.port!=port:
        raise ValueError(f"unexpected official evidence URL {response.url}")
    return url


def decimal_price(value):
    n=Decimal(str(value).replace(",",""))
    if not n.is_finite() or n<=0:
        raise ValueError("invalid market value")
    return n


def sse_quotes(response):
    url=host_path(response,"yunhq.sse.com.cn","/v1/sh1/dayk/518880",32042)
    names=parse_qs(url.query).get("select",[""])[0].split(",")
    if not names or names[0]!="date" or "close" not in names:
        raise ValueError("required SSE dayk fields absent")
    data=json.loads(response.raw,parse_float=Decimal)
    if str(data.get("code"))!="518880" or not isinstance(data.get("kline"),list):
        raise ValueError("wrong official SSE instrument or payload")
    quotes={}
    for raw in data["kline"]:
        if len(raw)!=len(names):
            raise ValueError("unknown SSE row schema")
        day=datetime.strptime(str(raw[0]),"%Y%m%d").date()
        if day in quotes:
            raise ValueError("duplicate official SSE session")
        quotes[day]=Quote("SSE","518880",day,decimal_price(raw[names.index("close")]),response)
    return quotes


def html_rows(response):
    doc=BeautifulSoup(response.raw,"html.parser",from_encoding="utf-8")
    for row in doc.find_all("tr"):
        yield [cell.get_text(" ",strip=True) for cell in row.find_all(["td","th"])]


def sge_quotes(response):
    host_path(response,"www.sge.com.cn","/sjzx/quotation_daily_new")
    quotes={}
    rows=list(html_rows(response))
    header=next((r for r in rows if {"日期","合约","收盘价"}.issubset(r)),None)
    if header is None:
        return quotes
    contract, date_index, close_index=(header.index(key) for key in ("合约","日期","收盘价"))
    for cells in rows:
        if len(cells)<=max(contract,date_index,close_index) or cells[contract]!="Au99.99":
            continue
        day=date.fromisoformat(cells[date_index])
        if day in quotes:
            raise ValueError("duplicate SGE date")
        quotes[day]=Quote("SGE","Au99.99",day,decimal_price(cells[close_index]),response)
    return quotes


def sge_legacy_quote(response,day):
    match=re.fullmatch(r"/sjzx/mrhqsj/\d+",urlsplit(response.url).path)
    if not match:
        raise ValueError("expected SGE daily archive article")
    host_path(response,"www.sge.com.cn",match.group(0))
    doc=BeautifulSoup(response.raw,"html.parser",from_encoding="utf-8")
    label=f"上海黄金交易所{day.year}年{day.month}月{day.day}日交易行情"
    if label not in set(doc.stripped_strings):
        raise ValueError("SGE article trade date mismatch")
    rows=list(html_rows(response))
    header=next(r for r in rows if {"合约","收盘价"}.issubset(r))
    contract, close_index=(header.index(key) for key in ("合约","收盘价"))
    row=next(r for r in rows if len(r)>max(contract,close_index) and r[contract]=="Au99.99")
    return Quote("SGE legacy","Au99.99",day,decimal_price(row[close_index]),response)


def release_h10(response):
    target=urlsplit(response.url)
    if not target.path.lower().startswith("/releases/h10/"):
        raise ValueError("expected Federal Reserve H.10 release")
    host_path(response,"www.federalreserve.gov",target.path)
    doc=BeautifulSoup(response.raw,"html.parser",from_encoding="utf-8")
    label=re.search(r"Release Date:\s*([A-Za-z]+ \d+, \d{4})",doc.get_text(" ",strip=True))
    if not label:
        raise ValueError("H.10 issue date missing")
    released_on=datetime.strptime(label.group(1),"%B %d, %Y").date()
    edition=re.fullmatch(r"/releases/h10/(\d{8})/?",target.path.lower())
    if edition and datetime.strptime(edition.group(1),"%Y%m%d").date()!=released_on:
        raise ValueError("H.10 dated URL does not match its issue")
    release_at=h10_release_time(released_on)
    if response.received_at<release_at:
        raise ValueError("response predates official release schedule")
    table=list(html_rows(response))
    header=next(r for r in table if len(r)==7 and r[0]=="COUNTRY")
    values=next(r[2:] for r in table if len(r)==7 and r[:2]==["CHINA, P.R.","YUAN"])
    observations=[]
    for month_day,value in zip(header[2:],values):
        cleaned=re.sub(r"[.]","",month_day)+f" {released_on.year}"
        try:
            parsed=datetime.strptime(cleaned,"%b %d %Y").date()
        except ValueError:
            parsed=datetime.strptime(cleaned,"%B %d %Y").date()
        if parsed>released_on and released_on.month==1 and parsed.month==12:
            parsed=parsed.replace(year=parsed.year-1)
        if parsed>=released_on:
            raise ValueError("H.10 observation label is not before the release date")
        observations.append((parsed,None if value=="ND" else decimal_price(value)))
    return released_on,release_at,observations


def review_session(session: Session, official: list[Quote], backup: list[Quote],
                   asof: datetime):
    """Admit evidence only to shadow review; never assert publication at close."""
    def result(status,available=None,evidence=()):
        return dict(status=status,available_at=available.isoformat() if available else None,
                    evidence_sha256=[q.response.sha256 for q in evidence],
                    verified_for_orders=False)
    if asof.utcoffset() is None:
        raise ValueError("decision needs timezone")
    if session.close is None:
        return result("HOLD_CALENDAR")
    if asof<session.close:
        return result("HOLD_BEFORE_CLOSE")
    asset="518880" if session.market=="SSE" else "Au99.99"
    def eligible(items,sources):
        return [q for q in items if q.day==session.day and q.asset==asset and q.source in sources
                and session.close<=q.response.received_at<=asof
                and q.response.received_at.astimezone(CHINA).date()==session.day]
    authoritative=eligible(official,{session.market})
    corroborating=eligible(backup,{"Tencent","Sina"}) if session.market=="SSE" else []
    if not authoritative:
        return result("HOLD_NO_OFFICIAL_POSTCLOSE_OBSERVATION")
    if session.market=="SSE" and not corroborating:
        return result("HOLD_NO_POSTCLOSE_CORROBORATION")
    relevant=authoritative+corroborating
    if len({q.value for q in relevant})!=1:
        return result("HOLD_PRICE_CONFLICT",evidence=relevant)
    first=min(authoritative,key=lambda q:q.response.received_at)
    selected=[first]
    if corroborating:
        selected.append(min(corroborating,key=lambda q:q.response.received_at))
    return result("ADMIT_SHADOW_EVIDENCE",max(q.response.received_at for q in selected),selected)
