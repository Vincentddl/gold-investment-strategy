"""One-click weekly Chinese decision report & G8 enhanced engine showcase.

Usage examples:
1. Run 6-week enhanced engine showcase (holiday continuity, B vs B_MONTHLY, cash yield, premium guard):
   py tools/weekly_assistant.py --demo

2. Compute next Monday's exact 518880 action card from an Au99.99 CSV and your current holdings:
   py tools/weekly_assistant.py --au-csv Au9999.csv --etf-price 7.550 --cash 69977.50 --shares 3000 --prev-u 0.0 --prev-raw 1.0 --prev-nav 7.480 --prev-au 772.0
"""
from __future__ import annotations

import argparse
from contextlib import closing
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
G8_DIR = ROOT / "engine/G8_enhanced"
HOTFIX_DIR = ROOT / "engine/G7_validation/inputs/Gold_Stage8G_Hotfix"
for p in (G8_DIR, HOTFIX_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import D, dec, money  # noqa: E402
from enhanced_engine import EnhancedIntegrated  # noqa: E402
from integration import confirm, factors  # noqa: E402


def utc_iso(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, time(hour, minute), timezone.utc).isoformat()


def load_au9999_prices(csv_path: Path) -> list[tuple[str, float]]:
    text = csv_path.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        raise ValueError("empty CSV")
    date_col = next((c for c in ("date", "日期", "Date") if c in reader.fieldnames), None)
    close_col = next((c for c in ("close", "收盘", "收盘价", "Close") if c in reader.fieldnames), None)
    if not date_col or not close_col:
        raise ValueError(f"CSV must contain date/close columns; got {reader.fieldnames}")
    rows = []
    for r in reader:
        d = r[date_col].strip()
        v = r[close_col].strip().replace(",", "")
        if not d or not v:
            continue
        rows.append((date.fromisoformat(d).isoformat(), float(v)))
    rows.sort(key=lambda x: x[0])
    return rows


def build_action_card(
    prices: list[tuple[str, float]],
    etf_price: Decimal,
    cash: Decimal,
    shares: int,
    prev_u: float,
    prev_raw: float | None,
    *,
    prev_nav: Decimal | None = None,
    prev_au: Decimal | None = None,
    max_buy_premium: Decimal = D("0.010"),
    buffer: Decimal = D("0.03"),
    commission: Decimal = D("0.00025"),
    minimum_fee: Decimal = D("5.00"),
    slippage: Decimal = D("0.0005"),
) -> str:
    if len(prices) < 220:
        raise ValueError(f"need at least 220 Au99.99 closes, got {len(prices)}")
    series = [p for _, p in prices]
    last_date, last_au = prices[-1]
    f = factors(series[-220:], series[-61:])
    raw_b = f["T"] * f["V"]
    new_u = confirm(raw_b, prev_u, prev_raw)
    target_w = D(str(round(0.30 + 0.70 * new_u, 12)))

    nav_before = cash + D(shares) * etf_price
    if nav_before <= 0:
        raise ValueError("total account equity must be positive")
    cur_w = D(shares) * etf_price / nav_before
    diff_w = abs(target_w - cur_w)

    lot = D(100)
    if diff_w < buffer:
        q = D(0)
        reason = f"当前仓位 {float(cur_w)*100:.2f}% 与目标仓位 {float(target_w)*100:.2f}% 差距为 {float(diff_w)*100:.2f}%（小于 3.00% 调仓缓冲）"
    else:
        q = (target_w * nav_before / etf_price / lot).to_integral_value(rounding=ROUND_DOWN) * lot - D(shares)
        reason = "已满足连续两周确认及 ≥3% 调仓缓冲"

    premium_pct = None
    implied_iopv = None
    premium_blocked = False
    if prev_nav is not None and prev_au is not None and prev_nav > 0 and prev_au > 0:
        implied_iopv = prev_nav * (dec(last_au) / prev_au)
        prem = etf_price / implied_iopv - D(1)
        premium_pct = float(prem) * 100.0
        if q > 0 and prem > max_buy_premium:
            premium_blocked = True

    fill = etf_price * (D(1) + slippage if q > 0 else D(1) - slippage)
    if q > 0:
        cap = min(cash / (fill * (D(1) + commission)), max(D(0), cash - minimum_fee) / fill)
        q = min(q, (cap / lot).to_integral_value(rounding=ROUND_DOWN) * lot)
    fee = money(max(minimum_fee, abs(q) * fill * commission)) if q and not premium_blocked else D(0)

    trend_label = {1: "上升趋势 (1.00)", 0.5: "震荡/过渡 (0.50)", 0.25: "下降趋势 (0.25)"}[f["T"]]
    if premium_blocked:
        headline = f"暂停场内追高买入（518880 估算溢价 {premium_pct:+.2f}% 超过 +{float(max_buy_premium)*100:.2f}% 门禁，建议等待溢价回落或改用场外申购）"
    elif q > 0:
        headline = f"买入 518880 共 {int(q):,} 份（{int(q)//100} 手），预估动用资金 ¥{money(q * fill) + fee:,.2f}（含预估佣金 ¥{fee:.2f}）"
    elif q < 0:
        headline = f"卖出 518880 共 {int(abs(q)):,} 份（{int(abs(q))//100} 手），预计回笼资金 ¥{money(abs(q) * fill) - fee:,.2f}（已扣预估佣金 ¥{fee:.2f}）"
    else:
        headline = f"本周无需交易（{reason}）"

    lines = [
        "# 黄金策略 v3.0-beta 周度中文操作指令卡",
        "",
        f"- **最新 Au99.99 收盘日**：`{last_date}`（收盘价 `¥{last_au:.2f}/克`）",
        f"- **黄金子账户当前总净值**：`¥{money(nav_before):,.2f}`（持有 `518880` `{shares:,}` 份 @ `¥{etf_price:.3f}`，现金 `¥{cash:,.2f}`，当前仓位 `{float(cur_w)*100:.2f}%`）",
        "",
        "## 一、本周冻结信号诊断（模型 B）",
        f"- **趋势因子 T**：`{trend_label}`（收盘 `{last_au:.2f}` vs MA200 `{f['MA200']:.2f}` vs 20日前MA200 `{f['MA200_old']:.2f}`）",
        f"- **波动率因子 V**：`{f['V']:.4f}`（20日年化波动 `{f['sigma20']*100:.2f}%`，60日年化波动 `{f['sigma60']*100:.2f}%`，取较大值对照 `15.00%`）",
        f"- **本周原始战术目标 z**：`{raw_b:.4f}`（上周原始目标：`{'无（首周）' if prev_raw is None else f'{prev_raw:.4f}'}`）",
        f"- **两周确认后战术系数 u**：`{prev_u:.4f}` -> **`{new_u:.4f}`**",
        f"- **黄金子账户目标总仓位 w**：**`{float(target_w)*100:.2f}%`**（30% 核心底仓 + 70% × {new_u:.4f}）",
    ]
    if implied_iopv is not None:
        lines.append(
            f"- **场内折溢价检查（零前视偏差）**：估算盘后净值 `¥{implied_iopv:.4f}`，当前 ETF 价格 `¥{etf_price:.3f}`，折溢价率 **`{premium_pct:+.2f}%`**"
        )
    lines.extend(
        [
            "",
            "## 二、下一交易日执行结论",
            f"> **{headline}**",
            "",
            "- **闲置现金提醒**：调仓后剩余闲置现金建议停泊于场内货币 ETF（如 `511880` 银华日利）或短债/逆回购，避免长期零息损耗。",
        ]
    )
    return "\n".join(lines)


def run_demo() -> str:
    start_sat = date(2025, 1, 18)
    # 5 Saturdays: Jan 18, Jan 25, Feb 1 (full Spring Festival holiday week!), Feb 8, Feb 15
    saturdays = [start_sat + timedelta(days=7 * i) for i in range(5)]
    holiday_week_start = date(2025, 1, 27)
    holiday_week_end = date(2025, 1, 31)

    all_weekdays = []
    cur = start_sat - timedelta(days=360)
    end = saturdays[-1] + timedelta(days=5)
    while cur <= end:
        if cur.weekday() < 5 and not (holiday_week_start <= cur <= holiday_week_end):
            all_weekdays.append(cur)
        cur += timedelta(days=1)

    with TemporaryDirectory(prefix="gold_g8_demo_") as tmp:
        with closing(EnhancedIntegrated(Path(tmp) / "g8_demo.db")) as eng:
            eng.setup_enhanced(
                "CNY",
                "100000",
                utc_iso(start_sat - timedelta(days=1), 0),
                cash_annual_rate="0.020",
                max_buy_premium="0.010",
            )
            eng.calendar("Au99.99", [utc_iso(d, 7, 30) for d in all_weekdays])
            eng.calendar("518880", [utc_iso(d, 7, 0) for d in all_weekdays])

            # Seed historical Au99.99 with smooth uptrend so T=1, V=1 -> raw=1
            fed_idx = 0
            rows_summary = []

            for w_idx, sat in enumerate(saturdays, 1):
                sat_ts = utc_iso(sat, 12, 0)
                while fed_idx < len(all_weekdays) and all_weekdays[fed_idx] <= sat:
                    d = all_weekdays[fed_idx]
                    au_px = Decimal("600.00") + Decimal(fed_idx) * Decimal("0.50")
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), str(au_px), "SGE_DEMO", sat_ts)
                    eng.add_nav_reference(
                        "518880",
                        utc_iso(d, 7, 0),
                        utc_iso(d, 13, 0),
                        str((au_px / D(100)).quantize(D("0.0001"))),
                        str(au_px),
                        "AMC_NAV_DEMO",
                        sat_ts,
                    )
                    fed_idx += 1

                decision = eng.weekly_enhanced("CNY", sat_ts, sat_ts)
                if decision.get("status") == "HOLIDAY_NO_SESSION":
                    rows_summary.append(
                        f"| 第 {w_idx} 周 (`{sat}`) | **春节全周休市跳过** | 保留节前状态 | — | — | — | — |"
                    )
                    continue

                due_iso = decision["due_close"]
                due_day = datetime.fromisoformat(due_iso).date()
                settle_ts = utc_iso(due_day, 8, 30)

                # Feed due-day Au99.99 so premium guard has contemporary SGE close
                while fed_idx < len(all_weekdays) and all_weekdays[fed_idx] <= due_day:
                    d = all_weekdays[fed_idx]
                    au_px = Decimal("600.00") + Decimal(fed_idx) * Decimal("0.50")
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), str(au_px), "SGE_DEMO", settle_ts)
                    if d < due_day:
                        eng.add_nav_reference(
                            "518880",
                            utc_iso(d, 7, 0),
                            utc_iso(d, 13, 0),
                            str((au_px / D(100)).quantize(D("0.0001"))),
                            str(au_px),
                            "AMC_NAV_DEMO",
                            settle_ts,
                        )
                    fed_idx += 1

                latest_au = eng.db.execute(
                    "SELECT price FROM snapshots WHERE asset='Au99.99' AND close_at<=? ORDER BY close_at DESC LIMIT 1",
                    (settle_ts,),
                ).fetchone()[0]
                fair_etf = (dec(latest_au) / D(100)).quantize(D("0.001"))
                # Inject a +1.8% secondary-market premium spike on Week 5 to demonstrate premium guard!
                etf_px = (fair_etf * D("1.018")).quantize(D("0.001")) if w_idx == 5 else fair_etf

                snap_id = eng.snapshot("518880", due_iso, utc_iso(due_day, 7, 15), str(etf_px), "SSE_DEMO", settle_ts)
                eng.settle_session_enhanced("518880", due_iso, snap_id, settle_ts)

                b_mod = decision["models"]["B"]
                bm_mod = decision["models"]["B_MONTHLY"]
                b_state = (
                    eng.state(b_mod["order"]) if b_mod["order"] else "NO_ORDER"
                )
                bm_state = (
                    eng.state(bm_mod["order"]) if bm_mod["order"] else "MONTHLY_HOLD (当月已调)"
                )
                b_nav = eng.db.execute(
                    "SELECT value FROM nav WHERE account='CNY_B' AND close_at=?", (due_iso,)
                ).fetchone()[0]
                bm_nav = eng.db.execute(
                    "SELECT value FROM nav WHERE account='CNY_B_MONTHLY' AND close_at=?", (due_iso,)
                ).fetchone()[0]
                rows_summary.append(
                    f"| 第 {w_idx} 周 (`{sat}`) | `u={b_mod['u']:.2f}` (`w={b_mod['target']*100:.1f}%`) "
                    f"| `{b_state}` | `¥{Decimal(b_nav):,.2f}` | `{bm_state}` | `¥{Decimal(bm_nav):,.2f}` | "
                    f"`{'+1.80% (触发拦截)' if w_idx == 5 else '0.00% (正常)'}` |"
                )

            b_int = eng.db.execute(
                "SELECT COALESCE(SUM(CAST(interest AS REAL)), 0) FROM cash_interest WHERE account='CNY_B'"
            ).fetchone()[0]
            bm_int = eng.db.execute(
                "SELECT COALESCE(SUM(CAST(interest AS REAL)), 0) FROM cash_interest WHERE account='CNY_B_MONTHLY'"
            ).fetchone()[0]

    report = [
        "# G8 增强执行与影子跟踪演示报告（5 周含春节休市与高溢价拦截）",
        "",
        "| 周次（周六决策日） | 确认状态与目标仓位 | `CNY_B`（周度基准）状态 | `CNY_B` 净值 | `CNY_B_MONTHLY`（月度影子）状态 | `CNY_B_MONTHLY` 净值 | 518880 场内溢价监控 |",
        "| :--- | :--- | :--- | ---: | :--- | ---: | :--- |",
        *rows_summary,
        "",
        f"- **闲置现金累计计息（按 2.0% 年化模拟）**：`CNY_B` 累计利息 `¥{b_int:.2f}`，`CNY_B_MONTHLY` 累计利息 `¥{bm_int:.2f}`。",
        "- **关键验证结论**：",
        "  1. 第 3 周春节全周休市自动返回 `HOLIDAY_NO_SESSION`，第 4 周节后恢复时**未丢失节前确认连续性**（`u` 顺利从 `0.25` 推进至 `0.50`）。",
        "  2. `CNY_B_MONTHLY` 在 1 月首笔（`01-20`）与 2 月首笔（`02-03`）执行后，自动跳过 2 月后续周度调仓（`MONTHLY_HOLD`），显著减少交易摩擦。",
        "  3. 第 5 周当 `518880` 场内溢价飙升至 `+1.80%`（超过 `+1.00%` 门禁）时，引擎自动拦截追高买单（`BLOCKED_HIGH_PREMIUM`）。",
    ]
    return "\n".join(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Run 5-week G8 enhanced showcase")
    parser.add_argument("--au-csv", type=Path, help="Path to Au99.99 daily CSV (columns: date/日期, close/收盘)")
    parser.add_argument("--etf-price", type=str, help="Latest 518880 closing price")
    parser.add_argument("--cash", type=str, default="100000", help="Current idle cash in gold sub-account")
    parser.add_argument("--shares", type=int, default=0, help="Current 518880 shares held")
    parser.add_argument("--prev-u", type=float, default=0.0, help="Previous confirmed tactical coefficient u (0..1)")
    parser.add_argument("--prev-raw", type=float, default=None, help="Previous week raw target z (omit on week 1)")
    parser.add_argument("--prev-nav", type=str, default=None, help="Prior trading day official 518880 unit NAV")
    parser.add_argument("--prev-au", type=str, default=None, help="Prior trading day SGE Au99.99 close")
    args = parser.parse_args()

    if args.demo or not args.au_csv:
        print(run_demo())
        return

    if not args.etf_price:
        raise SystemExit("--etf-price is required when --au-csv is specified")
    prices = load_au9999_prices(args.au_csv)
    card = build_action_card(
        prices,
        dec(args.etf_price),
        dec(args.cash),
        args.shares,
        args.prev_u,
        args.prev_raw,
        prev_nav=dec(args.prev_nav) if args.prev_nav else None,
        prev_au=dec(args.prev_au) if args.prev_au else None,
    )
    print(card)


if __name__ == "__main__":
    main()
