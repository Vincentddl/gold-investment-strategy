"""Compare archived CNY F signals with simple same-cost controls; no scheduling or trading."""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "archive/legacy/stage8F_robustness"))
from engine import sim

METRICS = "cagr mdd vol sharpe_zero_rf final fees slippage turnover trades interest weight gap skips".split()


def summarize_segment(nav, capital):
    r = np.diff(np.log(np.r_[capital, nav]))
    values = np.r_[capital, nav]
    mdd = np.min(values / np.maximum.accumulate(values) - 1)
    return r, mdd


def compare(archive, out):
    with ZipFile(archive) as z:
        def read(model):
            with z.open("stage8F/inputs/" + model + ".csv") as stream:
                return pd.read_csv(stream, parse_dates=["Date"]).set_index("Date")
        price = read("price").Close
        if not price.index.is_unique or not price.index.is_monotonic_increasing:
            raise ValueError("bad price chronology")
        targets = {m: read(m).target.reindex(price.index) for m in ("A", "B", "C", "fixed70", "hold")}
    weekly = targets["fixed70"].notna()
    targets["fixed80"] = targets["fixed70"].where(~weekly, .80)
    targets["core30"] = targets["fixed70"].where(~weekly, .30)
    targets["cash"] = targets["fixed70"].where(~weekly, 0)
    monthly = targets["B"].iloc[1:].dropna()
    keep = monthly.groupby(monthly.index.to_period("M")).head(1).index
    targets["B_month_first_frozen_schedule"] = targets["B"].where(targets["B"].index.isin(keep.union(price.index[:1])))
    days = np.r_[0, np.diff(price.index.values).astype("timedelta64[D]").astype(int)].astype(float)
    rows, sensitivity, differences = [], [], []
    for principal in (10000., 100000.):
        for y in (0., .02):
            for minimum, slip in ((5., .0005), (5., .0015)):
                book = {}
                for label, target in targets.items():
                    stats, log = sim(price.to_numpy(float), days, target.to_numpy(float), principal,
                                     .00025, minimum, slip, .03, y)
                    assert np.min(log[:, 1]) >= -1e-7 and np.all(log[:, 2] % 100 == 0)
                    np.testing.assert_allclose(log[:, 0], log[:, 1] + log[:, 2]*price, atol=1e-7, rtol=0)
                    rows.append(dict(capital=principal, cash_yield=y, min_fee=minimum, slip=slip,
                                     model=label, start=price.index[0].date(), end=price.index[-1].date(),
                                     **dict(zip(METRICS, stats))))
                    book[label] = log[:, 0]
                if principal == 100000 and slip == .0005:
                    masks = {"all": np.ones(len(price), dtype=bool),
                             "through_2021": price.index < "2022-01-01",
                             "2022_to_2025_06_05": (price.index >= "2022-01-01") & (price.index < "2025-06-06"),
                             "since_2025_06_06": price.index >= "2025-06-06"}
                    for period, mask in masks.items():
                        ix = np.flatnonzero(mask)
                        annual_days = days[mask].sum() / 365.25
                        for label, nav in book.items():
                            start = nav[ix[0]-1] if ix[0] else principal
                            r, dd = summarize_segment(nav[mask], start)
                            sensitivity.append(dict(cash_yield=y, period=period, model=label,
                                                    cagr=np.expm1(r.sum()/annual_days), mdd=dd,
                                                    start=price.index[ix[0]].date(), end=price.index[ix[-1]].date()))
                    for candidate, base in (("B", "fixed80"), ("B_month_first_frozen_schedule", "B"), ("C", "B")):
                        x = np.diff(np.log(np.r_[principal, book[candidate]])) - np.diff(np.log(np.r_[principal, book[base]]))
                        n = len(x)
                        for block in (20, 60, 120):
                            rng = np.random.default_rng(42)
                            offsets = rng.integers(0, n, (2000, ((n+block-1)//block), 1))
                            ix = ((offsets+np.arange(block))%n).reshape(2000, -1)[:, :n]
                            dist = x[ix].sum(axis=1)/(days.sum()/365.25)
                            lo, hi = np.quantile(dist, [.025, .975])
                            differences.append(dict(cash_yield=y, candidate=candidate, base=base, block=block,
                                                    annual_log_diff=x.sum()/(days.sum()/365.25), low=lo, high=hi))
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("stage8f_new_comparison", rows), ("stage8f_subperiods", sensitivity), ("stage8f_paired_blocks", differences)):
        pd.DataFrame(data).to_csv(out/(name+".csv"), index=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage8f_zip", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    compare(a.stage8f_zip, a.output)
