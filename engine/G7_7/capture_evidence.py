"""Download bounded public source observations, preserving the real receive time."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import argparse
import json
import re
from urllib.parse import urljoin
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
SSE_PATH = "https://www.sse.com.cn/disclosure/announcement/general/c/"
SGE_PATH = "https://www.sge.com.cn/jjsnotice/"
SSE_ANN = {
    2017:"20161222_4218613", 2018:"20171222_4438363", 2019:"20181220_4696473",
    2020:"20191220_4969627", 2021:"20201224_5286949", 2022:"20211220_5662606",
    2023:"20221227_5714458", 2024:"20231226_5733939", 2025:"20241223_10767108",
    2026:"20251222_10802507",
}
SGE_ANN = {
    2017:SGE_PATH+"5140849",
    2018:SGE_PATH+"5142675",
    2019:SGE_PATH+"5144701",
    2020:SGE_PATH+"5146682",
    2021:SGE_PATH+"10000445", 2022:SGE_PATH+"10002317",
    2023:SGE_PATH+"10004144", 2024:SGE_PATH+"10005742",
    2025:SGE_PATH+"10006448", 2026:SGE_PATH+"10007108",
}
SSE_DAYK = "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/518880"
SGE_DAILY = "https://www.sge.com.cn/sjzx/quotation_daily_new"
TENCENT = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
SINA = "https://finance.sina.com.cn/realstock/company/sh518880/hisdata_klc2/klc_kl.js"


def sse_dayk(begin,end):
    return SSE_DAYK+"?"+urlencode(dict(select="date,open,high,low,close,volume",
                                        begin=begin.replace("-",""),end=end.replace("-","")))


def sge_daily(begin,end):
    return SGE_DAILY+"?"+urlencode(dict(start_date=begin,end_date=end))


def acquire(item,folder):
    name,url=item
    received=dict(name=name,url=url,started_at=datetime.now(timezone.utc).isoformat())
    try:
        headers={"User-Agent":"Mozilla/5.0","Accept":"*/*"}
        if "sse.com.cn" in url:
            headers["Referer"]="https://www.sse.com.cn/"
        with urlopen(Request(url,headers=headers),timeout=12) as response:
            blob=response.read(3_000_001)
            if len(blob)>3_000_000:
                raise ValueError("response size limit")
            path=folder/(name+".raw")
            with path.open("xb") as stream:
                stream.write(blob)
            received.update(file=path.name,sha256=sha256(blob).hexdigest(),bytes=len(blob),
                            status=response.status,effective_url=response.url,
                            content_type=response.headers.get("Content-Type"),
                            server_date=response.headers.get("Date"))
    except FileExistsError:
        raise
    except (ValueError,OSError) as exc:
        received["error"]=f"{type(exc).__name__}: {exc}"
    received["received_at"]=datetime.now(timezone.utc).isoformat()
    return received


def captures(folder,targets):
    folder.mkdir(parents=True,exist_ok=False)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=list(pool.map(lambda item:acquire(item,folder),targets.items()))
    (folder/"manifest.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    for row in rows:
        print(row["name"],row.get("status",row.get("error")),row["received_at"],flush=True)


def catalog():
    urls={f"sse_{year}":SSE_PATH+"c_"+ref+".shtml" for year,ref in SSE_ANN.items()}
    urls.update({f"sge_{year}":ref for year,ref in SGE_ANN.items()})
    urls.update({
        "sse_2019_adjustment":SSE_PATH+"c_20190418_4771364.shtml",
        "sge_2019_adjustment":SGE_PATH+"5145254",
        "sse_2020_adjustment":"https://www.sse.com.cn/star/media/news/c/c_20200127_4991583.shtml",
        "sge_2020_adjustment":SGE_PATH+"5146910",
        "sse_2026_national":SSE_PATH+"c_20260915_10832273.shtml",
        "sge_2026_national":"https://en.sge.com.cn/eng_news_Announcement/10002700",
        "sse_2026_rule":"https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml",
        "sse_2026_rule_attachment":"https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/10816482/files/e3a3b98e36894edca77841837936e006.docx",
        "sse_2026_rule_deferred":"https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/10816482/files/c4510656662e48dc9d8d0deb8cc864b3.docx",
        "sse_2026_rule_summary":"https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20260424_10816474.shtml",
        "sge_contract":"https://www.sge.com.cn/cpfw/Product_service_details?cplx=7&parent_cplx=0&pro_id=793730879941324800",
        "sse_holidays_latest":"https://www.sse.com.cn/disclosure/dealinstruc/closed/list/",
        "sge_holidays_latest":"https://www.sge.com.cn/jjsnotice",
        "h10_schedule":"https://www.federalreserve.gov/releases/h10/",
        "h10_dates":"https://www.federalreserve.gov/releases/h10/Update/",
        "alfred_dexchus":"https://alfred.stlouisfed.org/series?seid=DEXCHUS",
        "wgc_q326":"https://www.gold.org/goldhub/research/gold-demand-trends/gold-demand-trends-q3-2026",
        "wgc_q326_release":"https://www.gold.org/news-and-events/press-releases/central-bank-buying-and-etf-inflows-support-gold-demand-q3",
        "dukascopy_candles":"https://wiki.dukascopy.com/en/manuals/jforex4-desktop/trading-sessions-logic/",
        "dukascopy_breaks":"https://www.dukascopy.com/swiss/english/marketwatch/trading-breaks-calendar/",
        "dukascopy_node_cli":"https://www.dukascopy-node.app/config/cli",
    })
    return urls


def quote_targets(day):
    return {
        "sse_518880":sse_dayk(day,day),
        "sge_au9999":sge_daily(day,day),
        "tencent_518880":TENCENT+"?"+urlencode({"param":f"sh518880,day,{day},{day},12,"}),
        "sina_518880":SINA,
    }


def find_legacy_sessions(folder,dates):
    """Look up only the missing dates in the exchange's paginated archive."""
    from bs4 import BeautifulSoup
    base="https://www.sge.com.cn/sjzx/mrhqsj"
    folder.mkdir(parents=True,exist_ok=False)
    receipts={}
    hit={}

    def listing(page):
        name=f"legacy_index_{page}"
        if name not in receipts:
            receipts[name]=acquire((name,f"{base}?p={page}"),folder)
        row=receipts[name]
        if not row.get("file"):
            raise ValueError(row)
        html=BeautifulSoup((folder/row["file"]).read_bytes(),"html.parser",from_encoding="utf-8")
        entries=[]
        for link in html.select(".articleList ul li a[href^='/sjzx/mrhqsj/']"):
            title=link.get_text("",strip=True)
            m=re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日",title)
            if m:
                entries.append((date(*map(int,m.groups())),urljoin(base,link["href"])))
        if not entries:
            raise ValueError(f"legacy index page {page} has no dated entries")
        return entries,html

    _,index=listing(1)
    bounds=[int(m) for m in re.findall(r"gotoPage\('/sjzx/mrhqsj\?p=','(\d+)'\)",
                                        index.decode())]
    if not bounds:
        raise ValueError("cannot determine legacy pagination")
    pages=max(bounds)
    for target in dates:
        lower,upper=1,pages
        while lower<=upper:
            page=(lower+upper)//2
            entries,_=listing(page)
            values=dict(entries)
            if target in values:
                key=f"sge_legacy_{target}"
                receipts[key]=acquire((key,values[target]),folder)
                hit[str(target)]=receipts[key]
                break
            if target<min(values):
                lower=page+1
            elif target>max(values):
                upper=page-1
            else:
                break
    (folder/"manifest.json").write_text(json.dumps(list(receipts.values()),indent=2,
                                                  ensure_ascii=False),encoding="utf-8")
    (folder/"results.json").write_text(json.dumps(hit,indent=2,ensure_ascii=False),encoding="utf-8")
    print({k:v.get("effective_url") for k,v in hit.items()},flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("kind",choices=["catalog","sse-history","quote","sge-quote"])
    parser.add_argument("--name",required=True)
    parser.add_argument("--date",default="2026-12-07")
    args=parser.parse_args()
    if Path(args.name).name!=args.name or args.name in {".",".."}:
        raise ValueError("single capture directory name required")
    match args.kind:
        case "catalog":
            targets=catalog()
        case "sse-history":
            targets={f"sse_dayk_{year}":sse_dayk(f"{year}-01-01",
                     min("2026-12-04",f"{year+1}-12-31")) for year in range(2013,2027,2)}
        case "quote":
            targets=quote_targets(args.date)
        case "sge-quote":
            targets={"sge_au9999":sge_daily(args.date,args.date)}
    captures(ROOT/"outputs"/args.name,targets)
