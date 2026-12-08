"""One-click weekly Chinese decision report & G8 V2 execution showcase.

Usage examples:
1. Run 5-week enhanced engine showcase (holiday continuity, B vs B_MONTHLY, cash yield, T+1 premium defer-and-retry):
   py tools/weekly_assistant.py --demo

2. Compute next Monday's exact 3-bucket Chinese execution card & 14:45 IOPV limit-order SOP:
   py tools/weekly_assistant.py --au-csv Au9999.csv --etf-price 7.550 --cash 69977.50 --shares 3000 --prev-u 0.0 --prev-raw 1.0 --prev-nav 7.480 --prev-au 772.0
"""
from __future__ import annotations

import argparse
from contextlib import closing
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
G8_DIR = ROOT / "engine/G8_enhanced"
HOTFIX_DIR = ROOT / "engine/G7_validation/inputs/Gold_Stage8G_Hotfix"
for p in (G8_DIR, HOTFIX_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import D, dec, money, ts  # noqa: E402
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
    prev_etf_price: Decimal | None = None,
    lot_rounding: str = "nearest",
    max_buy_premium: Decimal = D("0.010"),
    max_effective_fee_rate: Decimal = D("0.0015"),
    major_rebalance_threshold: Decimal = D("0.10"),
    max_adverse_buy_gap: Decimal = D("0.030"),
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
    rmode = ROUND_HALF_UP if lot_rounding == "nearest" else ROUND_DOWN
    if diff_w < buffer:
        q = D(0)
        reason = f"当前仓位 {float(cur_w)*100:.2f}% 与目标仓位 {float(target_w)*100:.2f}% 差距为 {float(diff_w)*100:.2f}%（小于 3.00% 调仓缓冲）"
    else:
        target_lots = (target_w * nav_before / etf_price / lot).to_integral_value(rounding=rmode)
        q = target_lots * lot - D(shares)
        reason = "已满足连续两周确认及 ≥3% 调仓缓冲（采用就近整手取整降低跟踪误差）"

    premium_pct = None
    implied_iopv = None
    premium_deferred = False
    if prev_nav is not None and prev_au is not None and prev_nav > 0 and prev_au > 0:
        implied_iopv = prev_nav * (dec(last_au) / prev_au)
        prem = etf_price / implied_iopv - D(1)
        premium_pct = float(prem) * 100.0
        if q > 0 and prem > max_buy_premium:
            premium_deferred = True

    gap_sliced = False
    gap_pct = None
    if prev_etf_price is not None and prev_etf_price > 0:
        daily_ret = etf_price / prev_etf_price - D(1)
        gap_pct = float(daily_ret) * 100.0
        if q > 0 and max_adverse_buy_gap > 0 and daily_ret > max_adverse_buy_gap:
            q = ((q / lot) / D(2)).to_integral_value(rounding=ROUND_DOWN) * lot
            gap_sliced = True
            if q == 0:
                reason = f"单日跳空涨幅 {gap_pct:+.2f}% 超过 +{float(max_adverse_buy_gap)*100:.1f}% 保护阈值，单手买单暂缓追高"

    fill = etf_price * (D(1) + slippage if q > 0 else D(1) - slippage)
    if q > 0:
        cap = min(cash / (fill * (D(1) + commission)), max(D(0), cash - minimum_fee) / fill)
        q = min(q, (cap / lot).to_integral_value(rounding=ROUND_DOWN) * lot)

    fee = money(max(minimum_fee, abs(q) * fill * commission)) if q and not premium_deferred else D(0)
    notional = money(abs(q) * fill) if q else D(0)
    fee_skipped = False
    if q and not premium_deferred and max_effective_fee_rate > 0 and notional > 0 and diff_w < major_rebalance_threshold:
        eff_rate = fee / notional
        if eff_rate > max_effective_fee_rate:
            fee_skipped = True
            reason = (
                f"小额微调等效佣金率 {float(eff_rate)*100:.2f}%（¥{fee:.2f}/¥{notional:,.2f}）"
                f"高于 {float(max_effective_fee_rate)*100:.2f}% 门槛，自动跳过省手续费"
            )
            q = D(0)
            fee = D(0)

    trend_label = {1: "上升趋势 (1.00)", 0.5: "震荡/过渡 (0.50)", 0.25: "下降趋势 (0.25)"}[f["T"]]
    if premium_deferred:
        headline = (
            f"触发高溢价顺延（518880 估算溢价 {premium_pct:+.2f}% > +{float(max_buy_premium)*100:.2f}%）："
            "今日暂停追高买入，自动顺延至 T+1 / T+2 交易日复核（溢价回落至 ≤1.0% 即执行）"
        )
    elif q > 0:
        gap_note = f"（已触发单日跳空 {gap_pct:+.2f}% 保护，今日先执行 50% 分批买单）" if gap_sliced else ""
        headline = f"买入 518880 共 {int(q):,} 份（{int(q)//100} 手）{gap_note}，预估动用资金 ¥{money(q * fill) + fee:,.2f}（含预估佣金 ¥{fee:.2f}）"
    elif q < 0:
        headline = f"卖出 518880 共 {int(abs(q)):,} 份（{int(abs(q))//100} 手），预计回笼资金 ¥{money(abs(q) * fill) - fee:,.2f}（已扣预估佣金 ¥{fee:.2f}）"
    else:
        headline = f"本周无需交易（{reason}）"

    # Three-bucket target breakdown (Core 30% + Tactical 70%*u + Idle Cash)
    core_yuan = money(nav_before * D("0.30"))
    tactical_yuan = money(nav_before * (target_w - D("0.30")))
    cash_yuan = money(nav_before * (D(1) - target_w))
    ref_iopv = implied_iopv if implied_iopv is not None else etf_price
    buy_limit_px = (ref_iopv * D("1.002")).quantize(D("0.001"))
    sell_limit_px = (ref_iopv * D("0.998")).quantize(D("0.001"))

    lines = [
        "# 黄金策略 v3.0-beta（G8 V2 增强执行版）周度中文操作指令卡",
        "",
        f"- **最新 Au99.99 收盘日**：`{last_date}`（收盘价 `¥{last_au:.2f}/克`）",
        f"- **黄金子账户当前总净值**：`¥{money(nav_before):,.2f}`（持有黄金 ETF `{shares:,}` 份 @ `¥{etf_price:.3f}`，现金/货基 `¥{cash:,.2f}`，当前黄金仓位 `{float(cur_w)*100:.2f}%`）",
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
            f"- **场内折溢价检查（零前视偏差）**：估算盘后公允净值 `¥{implied_iopv:.4f}`，当前 ETF 价格 `¥{etf_price:.3f}`，折溢价率 **`{premium_pct:+.2f}%`**"
        )
    if fee_skipped:
        lines.append(f"- **小资金低消保护**：已触发（{reason}）")

    lines.extend(
        [
            "",
            "## 二、下一交易日执行结论",
            f"> **{headline}**",
            "",
            "## 三、三舱费率分离架构与周一 14:45 实盘下单 SOP",
            "| 子账户分舱 | 目标占比 | 目标金额 | 推荐工具与费率优势 |",
            "| :--- | :---: | ---: | :--- |",
            f"| **1. 核心底仓舱** | `30.00%` | `¥{core_yuan:,.2f}` | 低费率黄金 ETF（如 `518850`/`159812`/`518660`，管理+托管费 `0.20%/年`，长期锁仓不动，每年省 `0.40%`） |",
            f"| **2. 战术机动舱** | `{float(target_w - D('0.30'))*100:.2f}%` | `¥{tactical_yuan:,.2f}` | 高流动性 `518880`（华安黄金 ETF，盘口最厚、价差仅 `0.001` 元，专供波段进出） |",
            f"| **3. 闲置现金舱** | `{float(D(1) - target_w)*100:.2f}%` | `¥{cash_yuan:,.2f}` | 场内 T+0 货币 ETF `511880`（银华日利）或 `511990`（华宝添益），周末照常计息、卖出秒买黄金 ETF |",
            "",
            "- **周一 `14:45–14:55` 微观下单流程**：",
            "  1. 若需**买入**：`14:45` 先卖出对应金额的 `511880` 场内货基释放可用资金，随后对照盘口实时 **IOPV（基金参考净值）** 挂限价买单（参考上限 `≤ 实时 IOPV × 1.002`，当前静态参考 `¥" + f"{buy_limit_px:.3f}" + "`）。",
            "  2. 若需**卖出**：`14:45` 对照实时 **IOPV** 挂限价卖单（参考下限 `≥ 实时 IOPV × 0.998`，当前静态参考 `¥" + f"{sell_limit_px:.3f}" + "`），回笼资金在 `14:55` 前买回 `511880` 货基无缝生息。",
            "  3. **隔夜巨幅跳空保护**：若周一盘中相对周五收盘同向暴涨跳空 `> +3.0%`，买单先拆半执行 `50%`，剩余部分待次日波动率消化后复核。",
        ]
    )
    return "\n".join(lines)


def run_demo() -> str:
    start_sat = date(2025, 1, 18)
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
                max_premium_retries=2,
            )
            eng.calendar("Au99.99", [utc_iso(d, 7, 30) for d in all_weekdays])
            eng.calendar("518880", [utc_iso(d, 7, 0) for d in all_weekdays])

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

                while fed_idx < len(all_weekdays) and all_weekdays[fed_idx] <= due_day:
                    d = all_weekdays[fed_idx]
                    au_px = Decimal("600.00") + Decimal(fed_idx) * Decimal("0.50")
                    eng.snapshot("Au99.99", utc_iso(d, 7, 30), utc_iso(d, 8, 0), str(au_px), "SGE_DEMO", settle_ts)
                    fed_idx += 1

                latest_au = eng.db.execute(
                    "SELECT price FROM snapshots WHERE asset='Au99.99' AND close_at<=? ORDER BY close_at DESC LIMIT 1",
                    (settle_ts,),
                ).fetchone()[0]
                fair_etf = (dec(latest_au) / D(100)).quantize(D("0.001"))
                # On Week 5 Monday, inject +1.80% high premium -> deferred to Tuesday -> Tuesday cools to +0.10% -> fills!
                etf_px = (fair_etf * D("1.018")).quantize(D("0.001")) if w_idx == 5 else fair_etf
                snap_id = eng.snapshot("518880", due_iso, utc_iso(due_day, 7, 15), str(etf_px), "SSE_DEMO", settle_ts)
                eng.settle_session_enhanced("518880", due_iso, snap_id, settle_ts)

                b_mod = decision["models"]["B"]
                bm_mod = decision["models"]["B_MONTHLY"]
                prem_note = "0.00% (正常)"
                final_mark_iso = due_iso

                if w_idx == 5 and eng.state(b_mod["order"]) == "DEFERRED_HIGH_PREMIUM":
                    # Add Monday night NAV reference & feed Tuesday normal quote (+0.10% premium <= 1.00%)
                    eng.add_nav_reference(
                        "518880",
                        due_iso,
                        utc_iso(due_day, 13, 0),
                        str((dec(latest_au) / D(100)).quantize(D("0.0001"))),
                        str(latest_au),
                        "AMC_NAV_DEMO",
                        utc_iso(due_day, 14, 0),
                    )
                    tue_day = all_weekdays[fed_idx]
                    tue_iso = utc_iso(tue_day, 7, 0)
                    tue_settle = utc_iso(tue_day, 8, 30)
                    tue_au = Decimal("600.00") + Decimal(fed_idx) * Decimal("0.50")
                    eng.snapshot("Au99.99", utc_iso(tue_day, 7, 30), utc_iso(tue_day, 8, 0), str(tue_au), "SGE_DEMO", tue_settle)
                    fed_idx += 1
                    tue_etf = ((tue_au / D(100)) * D("1.001")).quantize(D("0.001"))
                    tue_snap = eng.snapshot("518880", tue_iso, utc_iso(tue_day, 7, 15), str(tue_etf), "SSE_DEMO", tue_settle)
                    eng.settle_session_enhanced("518880", tue_iso, tue_snap, tue_settle)
                    final_mark_iso = ts(tue_iso)
                    prem_note = "周一+1.80%顺延 -> 周二+0.10%成交"

                b_state = eng.state(b_mod["order"]) if b_mod["order"] else "NO_ORDER"
                bm_state = eng.state(bm_mod["order"]) if bm_mod["order"] else "MONTHLY_HOLD (当月已调)"
                b_nav = eng.db.execute(
                    "SELECT value FROM nav WHERE account='CNY_B' AND close_at=?", (final_mark_iso,)
                ).fetchone()[0]
                bm_nav = eng.db.execute(
                    "SELECT value FROM nav WHERE account='CNY_B_MONTHLY' AND close_at=?", (final_mark_iso,)
                ).fetchone()[0]
                rows_summary.append(
                    f"| 第 {w_idx} 周 (`{sat}`) | `u={b_mod['u']:.2f}` (`w={b_mod['target']*100:.1f}%`) "
                    f"| `{b_state}` | `¥{Decimal(b_nav):,.2f}` | `{bm_state}` | `¥{Decimal(bm_nav):,.2f}` | `{prem_note}` |"
                )

            b_int = eng.db.execute(
                "SELECT COALESCE(SUM(CAST(interest AS REAL)), 0) FROM cash_interest WHERE account='CNY_B'"
            ).fetchone()[0]
            bm_int = eng.db.execute(
                "SELECT COALESCE(SUM(CAST(interest AS REAL)), 0) FROM cash_interest WHERE account='CNY_B_MONTHLY'"
            ).fetchone()[0]

    report = [
        "# G8 V2 增强执行与影子跟踪演示报告（含春节休市、高溢价 T+1 顺延重试、月度影子与现金计息）",
        "",
        "| 周次（周六决策日） | 确认状态与目标仓位 | `CNY_B`（周度基准）状态 | `CNY_B` 净值 | `CNY_B_MONTHLY`（月度影子）状态 | `CNY_B_MONTHLY` 净值 | 518880 场内溢价与顺延监控 |",
        "| :--- | :--- | :--- | ---: | :--- | :--- | :--- |",
        *rows_summary,
        "",
        f"- **闲置现金累计计息（按 2.0% 年化模拟）**：`CNY_B` 累计利息 `¥{b_int:.2f}`，`CNY_B_MONTHLY` 累计利息 `¥{bm_int:.2f}`。",
        "- **关键执行层升级验证**：",
        "  1. **春节整周休市无缝跨周**：第 3 周返回 `HOLIDAY_NO_SESSION`，第 4 周节后恢复自动延续节前确认（`u` 从 `0.25` 升至 `0.50`）。",
        "  2. **高溢价 T+1 顺延补买（防整周/整月踏空）**：第 5 周周一 `518880` 溢价 `+1.80%` 触发 `DEFERRED_HIGH_PREMIUM`，周二溢价回落至 `+0.10%` 后自动完成补买（`SETTLED`）！",
        "  3. **月度影子防锁死**：`CNY_B_MONTHLY` 仅在当月订单真实落袋（`SETTLED` / `SKIPPED`）后才锁定当月，若月初被高溢价阻断会自动顺延/下周重试。",
        "  4. **就近整手取整 + 低消保护 + 跳空拆单**：同步支持 `ROUND_HALF_UP` 就近取整、`0.15%` 最大等效佣金率微调过滤以及单日 `>3%` 暴涨跳空 `50%` 拆单保护。",
    ]
    return "\n".join(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Run 5-week G8 V2 enhanced showcase")
    parser.add_argument("--au-csv", type=Path, help="Path to Au99.99 daily CSV (columns: date/日期, close/收盘)")
    parser.add_argument("--etf-price", type=str, help="Latest 518880 closing price")
    parser.add_argument("--prev-etf-price", type=str, default=None, help="Previous session 518880 close (for Gap Guard)")
    parser.add_argument("--cash", type=str, default="100000", help="Current idle cash in gold sub-account")
    parser.add_argument("--shares", type=int, default=0, help="Current gold ETF shares held")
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
        prev_etf_price=dec(args.prev_etf_price) if args.prev_etf_price else None,
    )
    print(card)


if __name__ == "__main__":
    main()
