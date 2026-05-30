#!/usr/bin/env python3
"""
ClawEx · 资金费率套利回测引擎 (Funding Rate Arbitrage Backtester)

策略：现货买入 + 永续合约做空（delta-neutral）
  - delta 中性：价格涨跌被对冲，不赚价差
  - 收益来源：永续合约每 8h 的资金费率结算
      funding > 0 → 多头付空头 → 我们做空 → 收钱 ✓
      funding < 0 → 空头付多头 → 我们做空 → 付钱 ✗
  - 成本：现货 + 合约的开/平仓手续费（一次性，摊薄到持有期）

数据：Binance 公开端点（无需 API key）
  - 历史资金费率: /fapi/v1/fundingRate
依赖：纯 Python 标准库（urllib + json），零第三方包。

用法:
  python3 funding_arb_backtest.py                 # 默认 BTC + ETH
  python3 funding_arb_backtest.py SOLUSDT BNBUSDT # 自定义标的
"""

import json
import sys
import urllib.request
from datetime import datetime, timezone

# ── 费率假设（标注为假设，可调）─────────────────────────────
# Binance VIP0 标准 taker 费率（保守，未计 BNB 抵扣 / maker 优惠）
SPOT_TAKER = 0.0010      # 现货 0.10%
PERP_TAKER = 0.0005      # U 本位合约 0.05%
# 一次完整套利往返成本 = 现货(买+卖) + 合约(开+平)
ROUNDTRIP_FEE = SPOT_TAKER * 2 + PERP_TAKER * 2   # = 0.30%

FUNDING_INTERVAL_HOURS = 8        # Binance 每 8h 结算一次
PERIODS_PER_YEAR = 365 * 24 / FUNDING_INTERVAL_HOURS  # = 1095

BASE = "https://fapi.binance.com"


def http_get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "clawex-backtest/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def fetch_funding(symbol, limit=1000):
    """拉历史资金费率，返回 [(datetime, rate_float), ...] 升序。limit max 1000."""
    url = f"{BASE}/fapi/v1/fundingRate?symbol={symbol}&limit={limit}"
    raw = http_get_json(url)
    rows = []
    for item in raw:
        t = datetime.fromtimestamp(item["fundingTime"] / 1000, tz=timezone.utc)
        rows.append((t, float(item["fundingRate"])))
    rows.sort(key=lambda x: x[0])
    return rows


def backtest(symbol):
    rows = fetch_funding(symbol)
    if not rows:
        return None

    rates = [r for _, r in rows]
    n = len(rates)
    start, end = rows[0][0], rows[-1][0]
    days = (end - start).total_seconds() / 86400 or 1

    # 累计 funding 收益（按名义 1 单位，做空方向收取 +funding）
    gross = sum(rates)                      # 总毛收益率（相对名义）
    net = gross - ROUNDTRIP_FEE             # 扣一次往返手续费

    # 年化（用实际持有天数线性年化）
    apr_gross = gross / days * 365
    apr_net = net / days * 365

    # 风险刻画
    pos_periods = sum(1 for r in rates if r > 0)
    pos_ratio = pos_periods / n
    worst = min(rates)
    best = max(rates)
    avg = gross / n

    # 简单年化 Sharpe（基于每期收益序列）
    # 从数据推断真实结算频率，不依赖硬编码 8h —— Binance 对高流动性合约已改高频结算
    periods_per_year = n / days * 365
    interval_hours = 24 / (periods_per_year / 365)
    mean = avg
    var = sum((r - mean) ** 2 for r in rates) / n
    std = var ** 0.5
    sharpe = (mean / std * (periods_per_year ** 0.5)) if std > 0 else float("nan")

    # 最大回撤（资金费率累计净值曲线，仅 funding 维度）
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in rates:
        equity += r
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)

    return {
        "symbol": symbol,
        "n": n,
        "start": start.strftime("%Y-%m-%d"),
        "end": end.strftime("%Y-%m-%d"),
        "days": days,
        "gross": gross,
        "net": net,
        "apr_gross": apr_gross,
        "apr_net": apr_net,
        "pos_ratio": pos_ratio,
        "avg_period": avg,
        "best": best,
        "worst": worst,
        "sharpe": sharpe,
        "max_dd": max_dd,
        "interval_hours": interval_hours,
    }


def fmt_pct(x):
    return f"{x*100:+.2f}%"


def print_report(results):
    print("\n" + "=" * 72)
    print("  ClawEx · 资金费率套利回测报告 (Funding Rate Arbitrage)")
    print("  策略: 现货多 + 永续空 (delta-neutral) · 数据源: Binance fapi (实时)")
    print(f"  费率假设: 现货 taker {SPOT_TAKER*100:.2f}% · 合约 taker {PERP_TAKER*100:.2f}%")
    print(f"           一次往返总成本 {ROUNDTRIP_FEE*100:.2f}%")
    print("=" * 72)
    header = f"{'标的':<10}{'区间':<24}{'期数':>6}{'毛年化':>10}{'净年化':>10}{'正费率%':>9}{'Sharpe':>8}{'最大回撤':>10}"
    print(header)
    print("-" * 72)
    for r in results:
        if not r:
            continue
        rng = f"{r['start']}~{r['end']}"
        print(
            f"{r['symbol']:<10}{rng:<24}{r['n']:>6}"
            f"{fmt_pct(r['apr_gross']):>10}{fmt_pct(r['apr_net']):>10}"
            f"{r['pos_ratio']*100:>8.1f}%{r['sharpe']:>8.2f}{fmt_pct(r['max_dd']):>10}"
        )
    print("-" * 72)
    print("\n逐标的明细:")
    for r in results:
        if not r:
            continue
        print(f"\n  ── {r['symbol']} ──")
        print(f"     数据区间        : {r['start']} → {r['end']}  ({r['days']:.0f} 天 / {r['n']} 个结算周期)")
        print(f"     实际结算频率    : 每 {r['interval_hours']:.1f}h 一次 (从数据推断)")
        print(f"     累计毛收益      : {fmt_pct(r['gross'])}")
        print(f"     扣手续费净收益  : {fmt_pct(r['net'])}  (单次往返 -{ROUNDTRIP_FEE*100:.2f}%)")
        print(f"     毛年化 APR      : {fmt_pct(r['apr_gross'])}")
        print(f"     净年化 APR      : {fmt_pct(r['apr_net'])}  ← 真实可参考")
        print(f"     单期平均费率    : {fmt_pct(r['avg_period'])}  (每 8h)")
        print(f"     正费率周期占比  : {r['pos_ratio']*100:.1f}%")
        print(f"     最佳/最差单期   : {fmt_pct(r['best'])} / {fmt_pct(r['worst'])}")
        print(f"     年化 Sharpe     : {r['sharpe']:.2f}")
        print(f"     资金费率最大回撤: {fmt_pct(r['max_dd'])}")

    print("\n" + "=" * 72)
    print("  ⚠️  免责声明：")
    print("  - delta-neutral 假设价格风险完全对冲，未计基差波动 / 滑点 / 强平风险")
    print("  - 资金费率为负的周期会侵蚀收益；上表 net 已扣手续费但未扣借贷成本")
    print("  - 历史资金费率不代表未来；高 APR 往往出现在高波动/高风险币种")
    print("=" * 72 + "\n")


if __name__ == "__main__":
    symbols = sys.argv[1:] or ["BTCUSDT", "ETHUSDT"]
    print(f"\n拉取 Binance 历史资金费率: {', '.join(symbols)} ...")
    results = []
    for s in symbols:
        try:
            results.append(backtest(s))
            print(f"  ✓ {s}")
        except Exception as e:
            print(f"  ✗ {s}: {e}")
            results.append(None)
    print_report(results)
