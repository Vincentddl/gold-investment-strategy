"""Build exchange-specific dated schedules from preserved holiday notices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

CHINA = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
DATE_WORD = r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?"
NUMBERED = re.compile(r"^[（(]?[一二三四五六七][、）)]")
EXPECTED_HOLIDAYS = {2017:6,2018:7,2019:7,2020:6,2021:7,2022:7,2023:6,
                     2024:7,2025:6,2026:7}
CLOSES = {"SSE":time(15),"SGE":time(15,30)}


def days(lo,hi):
    for delta in range((hi-lo).days+1):
        yield lo+timedelta(days=delta)


def holiday_rows(raw):
    page=BeautifulSoup(raw,"html.parser",from_encoding="utf-8")
    for block in ([p.get_text("",strip=True) for p in page.find_all("p")],page.stripped_strings):
        selected=[]
        for text in block:
            line=re.sub(r"\s+","",text)
            if (NUMBERED.match(line) and "休市" in line and "：" in line
                    and re.search(r"节|春节|元旦",line.split("：")[0])):
                selected.append(line)
        if selected:
            return list(dict.fromkeys(selected))
    return []


def resolve_day(match,year):
    y,m,d=match.groups()
    return date(int(y) if y else year,int(m),int(d))


def parse_annual(raw,year):
    holidays = {}
    no_night = set()
    lines=list(holiday_rows(raw))
    if len(lines)!=EXPECTED_HOLIDAYS[year]:
        raise ValueError(f"unexpected holiday paragraphs in {year}: {len(lines)}")
    for line in lines:
        plain=re.sub(r"[（(][^）)]*[）)]","",line)
        head,tail=plain.split("：",1)
        date_texts=list(re.finditer(DATE_WORD,tail.split("休市",1)[0]))
        if len(date_texts) not in (1,2):
            raise ValueError(f"unparsed closure in {year}")
        first,last=(resolve_day(date_texts[0],year),resolve_day(date_texts[-1],year))
        if first>last:
            raise ValueError("reversed holiday range")
        for day in days(first,last):
            holidays[day]=head.strip("一二三四五六七、")
        # A closure to a day and an overnight cancellation are distinct notices.
        for clause in re.split(r"[。；]",plain):
            night=re.search(r"无夜[市盘]",clause)
            if night:
                night_dates=list(re.finditer(DATE_WORD,clause[:night.start()]))
                if not night_dates:
                    raise ValueError(f"missing overnight cancellation date in {year}")
                no_night.add(resolve_day(night_dates[-1],year))
    return holidays,no_night


@dataclass(frozen=True)
class Session:
    market: str
    day: date
    status: str
    source: str
    close: datetime|None = None


class MarketCalendar:
    def __init__(self, official: Path, last_confirmed=date(2026,12,31), sge_annual_overrides=None):
        self.last_confirmed=last_confirmed
        self.official=official
        self.holidays={}
        self.canceled_nights=set()
        for market in CLOSES:
            for year in range(2017,2027):
                path=self.official/f"{market.lower()}_{year}.raw"
                if market=="SGE" and year in (2018,2020) and sge_annual_overrides is not None:
                    path=sge_annual_overrides/f"sge_annual_{year}.raw"
                closures,canceled=parse_annual(path.read_bytes(),year)
                self.holidays[market,year]=closures
                if market=="SGE":
                    self.canceled_nights.update(canceled)
            self._overrides(market)

    def _overrides(self,market):
        corrections=(
            (2019,date(2019,5,1),date(2019,5,4),r"5月1日.*5月4日","劳动节调整"),
            (2020,date(2020,1,31),date(2020,2,2),r"春节休市至2月2日|1月31日继续休市","春节延长"),
        )
        for year,start,end,pattern,title in corrections:
            raw=(self.official/f"{market.lower()}_{year}_adjustment.raw").read_bytes()
            note=BeautifulSoup(raw,"html.parser",from_encoding="utf-8").get_text("",strip=True)
            if not re.search(pattern,note):
                raise ValueError(f"missing closure correction {market} {year}")
            for day in days(start,end):
                self.holidays[market,year][day]=title
        if market=="SGE":
            self.canceled_nights.add(date(2019,4,30))

    def session(self,market,day):
        if market not in CLOSES:
            raise ValueError("unknown exchange")
        year=day.year
        if not (2017<=year<=2026 and day<=self.last_confirmed):
            return Session(market,day,"unconfirmed","outside verified calendar")
        source=f"{market}_{year}"
        # Cross-year New Year's ranges, including explicit prior-year dates.
        holiday=self.holidays[market,year].get(day)
        if not holiday and year<2026:
            holiday=self.holidays[market,year+1].get(day)
            if holiday:
                source=f"{market}_{year+1}"
        if holiday:
            if holiday.endswith(("调整","延长")):
                source=f"{market}_{year}_adjustment"
            return Session(market,day,"holiday",source)
        if day.weekday()>=5:
            return Session(market,day,"weekend",source)
        return Session(market,day,"scheduled_open",source,
                       datetime.combine(day,CLOSES[market],CHINA))

    def next_session(self,market,after):
        for day in days(after+timedelta(days=1),self.last_confirmed):
            session=self.session(market,day)
            if session.close:
                return session
        return None


def h10_release_time(official_release_date):
    """Resolve the clock of an actual release date, not a weekly-date guess."""
    return datetime.combine(official_release_date,time(16,15),NEW_YORK)
