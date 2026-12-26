#!/usr/bin/env python3
"""Лаборатория ratio-сигнала БЕЗ RSI: встаём на сторону китов против толпы.

Идея: экстремальное расхождение top position ratio и global ratio (z-score по скользящему окну, устойчивое
несколько периодов) задаёт направление. z_div < 0 и толпа в лонгах -> SHORT; z_div > 0 и толпа в шортах -> LONG
(та же логика ratio-столпа бота, но без ценового сетапа RSI). Проверяются:
  - доза-эффект: пороги z = 1.0 / 1.5 / 2.0 / 2.5 / 3.0 (если эффект настоящий, он растёт с порогом);
  - комбинации с OI и funding (определения столпов - как в signals/engine.py);
  - вариант без условия «толпа», чтобы понять, нужно ли оно.
Доходность в сторону сделки от закрытия свечи сигнала через 4, 12, 24, 48 ч, минус издержки; cooldown как в боте.
Данные - кэш бэктеста data/bt_cache (около 23-30 суток: больше Binance не отдаёт для ratio и OI), поэтому
результат - ГРУБЫЙ ОТСЕВ: выборка короткая, режим один, интервалы широкие. Противоположная сторона даёт gross
с обратным знаком (net = gross - издержки).

Запуск из /opt/sentiment-bot:
  venv/bin/python tools/ratio_lab.py
"""
import argparse
import csv
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

HOUR_MS = 3_600_000
HOR = (4, 12, 24, 48)
THRS = (1.0, 1.5, 2.0, 2.5, 3.0)


def z_roll(x, window):
    """z-score каждой точки по хвосту окна window (как rolling_z_last/zscore_last в боте, ddof=0)."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    out = np.zeros(n)
    if n < 2:
        return out
    c = x - x.mean()
    cs = np.concatenate([[0.0], np.cumsum(c)])
    cs2 = np.concatenate([[0.0], np.cumsum(c * c)])
    for j in range(1, n):
        s = max(0, j + 1 - window)
        m = j + 1 - s
        if m < 2:
            continue
        mean = (cs[j + 1] - cs[s]) / m
        var = (cs2[j + 1] - cs2[s]) / m - mean * mean
        if var <= 1e-18:
            continue
        out[j] = (c[j] - mean) / math.sqrt(var)
    return out


def zlast(vals):
    arr = np.asarray(vals, dtype=float)
    if len(arr) < 2:
        return 0.0
    sd = arr.std(ddof=0)
    return 0.0 if sd == 0 else float((arr[-1] - arr.mean()) / sd)


def build_rows(symbol, raw, s):
    kl = raw["klines"]
    closed = len(kl) - 1
    if closed <= 40:
        return [], 0, None, None
    k_ts = np.asarray([x[0] for x in kl], dtype=np.int64)
    c = np.asarray([x[1] for x in kl], dtype=float)
    g = raw["global"]
    top = raw["top"]
    oi = raw["oi"]
    fund = raw["funding"]
    g_ts = np.asarray([p[0] for p in g], dtype=np.int64)
    g_val = np.asarray([p[1] for p in g], dtype=float)
    oi_ts = np.asarray([p[0] for p in oi], dtype=np.int64)
    oi_val = np.asarray([p[1] for p in oi], dtype=float)
    f_ts = np.asarray([p[0] for p in fund], dtype=np.int64)
    f_val = np.asarray([p[1] for p in fund], dtype=float)
    gmap = {int(t): v for t, v in g}
    dts, dval = [], []
    for t, tp in top:
        gv = gmap.get(int(t))
        if gv:
            dts.append(int(t))
            dval.append(tp / gv)
    if len(dts) < s.min_history_points or len(g_ts) < 10:
        return [], 0, None, None
    dts = np.asarray(dts, dtype=np.int64)
    window = max(2, int(s.zscore_window_days * 86400 / 3600))
    zd = z_roll(dval, window)
    zg = z_roll(g_val, window)
    persist = s.extreme_persist_periods
    lookback = max(1, int(s.oi_lookback_hours * 3600 / 3600))
    fund_n = s.zscore_window_days * 3 + 10
    rows, bars = [], 0
    first_ts = last_ts = None
    for i in range(20, closed):
        open_ts = int(k_ts[i])
        k = int(np.searchsorted(dts, open_ts, side="right"))
        if k < s.min_history_points or k < persist:
            continue
        bars += 1
        t_close = open_ts + HOUR_MS
        first_ts = t_close if first_ts is None else first_ts
        last_ts = t_close
        zs = zd[k - persist:k]
        signs = np.sign(zs)
        if np.any(signs == 0) or np.any(signs != signs[0]):
            continue
        zp = float(np.min(np.abs(zs)))
        if zp <= min(THRS):
            continue
        side = "short" if zs[-1] < 0 else "long"
        gi = int(np.searchsorted(g_ts, open_ts, side="right"))
        crowd_long = zg[gi - 1] > 0
        crowd_ok = (side == "short") == crowd_long
        oii = int(np.searchsorted(oi_ts, open_ts, side="right"))
        oi_flag = False
        if oii > lookback and oi_val[oii - 1 - lookback] != 0:
            oi_pct = oi_val[oii - 1] / oi_val[oii - 1 - lookback] - 1
            price_pct = c[i] / c[i - lookback] - 1
            against = price_pct <= -s.price_min_change if side == "short" else price_pct >= s.price_min_change
            oi_flag = bool(oi_pct >= s.oi_min_change and against)
        fi = int(np.searchsorted(f_ts, t_close, side="right"))
        fh = f_val[max(0, fi - fund_n):fi]
        fund_flag = False
        if len(fh) >= 10:
            fz = zlast(fh)
            f_now = fh[-1]
            fund_flag = bool(abs(fz) > s.zscore_threshold and abs(f_now) >= s.funding_min_abs
                             and (f_now > 0) == (side == "short"))
        sg = -1.0 if side == "short" else 1.0
        ret = {h: (sg * (c[i + h] / c[i] - 1) if i + h < closed else None) for h in HOR}
        rows.append({"symbol": symbol, "ts": t_close // 1000, "side": side, "zp": zp, "crowd": crowd_ok,
                     "oi": oi_flag, "fund": fund_flag, "ret": ret})
    return rows, bars, first_ts, last_ts


def apply_cooldown(rows, hours):
    out, last = [], {}
    for r in sorted(rows, key=lambda x: (x["symbol"], x["ts"])):
        prev = last.get(r["symbol"])
        if prev and (r["ts"] - prev[1]) / 3600 < hours and prev[0] == r["side"]:
            continue
        last[r["symbol"]] = (r["side"], r["ts"])
        out.append(r)
    return out


def day_ci(vals, days, n=1500, seed=11):
    vals = np.asarray(vals)
    days = np.asarray(days)
    u = np.unique(days)
    if len(vals) < 10 or len(u) < 5:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    groups = [vals[days == d] for d in u]
    means = [np.concatenate([groups[j] for j in rng.integers(0, len(u), len(u))]).mean() for _ in range(n)]
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def describe(name, rows, cost, cut, span_days):
    picked = rows
    if not picked:
        return "%-36s n=0" % name, None
    info = {"name": name, "n": len(picked), "short": sum(r["side"] == "short" for r in picked)}
    parts = ["%-36s n=%4d (%4.1f/д, S%d/L%d)" % (name, len(picked), len(picked) / max(span_days, 1e-9),
                                                 info["short"], len(picked) - info["short"])]
    ts = np.asarray([r["ts"] for r in picked])
    for h in HOR:
        idx = [j for j, r in enumerate(picked) if r["ret"][h] is not None]
        if not idx:
            parts.append("%dч  -" % h)
            continue
        x = np.asarray([picked[j]["ret"][h] for j in idx]) - cost
        info["m%d" % h] = float(x.mean())
        if h == 12:
            t = ts[idx]
            lo, hi = day_ci(x, t // 86400)
            isv = x[t < cut].mean() * 100 if (t < cut).any() else float("nan")
            oos = x[t >= cut].mean() * 100 if (t >= cut).any() else float("nan")
            parts.append("12ч %+5.2f [%+5.2f;%+5.2f] IS %+5.2f/OOS %+5.2f win %2.0f%%" % (
                x.mean() * 100, lo * 100, hi * 100, isv, oos, (x > 0).mean() * 100))
        else:
            parts.append("%dч %+5.2f" % (h, x.mean() * 100))
    return " | ".join(parts), info


def report(all_rows, bars, t0, t1, a, s):
    cost = a.cost_bps / 10000.0
    span_days = (t1 - t0) / 86_400_000
    cut = (t0 + 0.7 * (t1 - t0)) / 1000
    print("\nТикеров с данными: %d, проверенных тикер-часов: %d, период около %.1f суток, издержки %.2f%%, IS до %s"
          % (a.n_symbols, bars, span_days, cost * 100, time.strftime("%Y-%m-%d", time.gmtime(cut))))
    out_lines = []

    def emit(title, name, rows):
        line, _ = describe(name, apply_cooldown(rows, s.cooldown_hours), cost, cut, span_days)
        print(line)
        out_lines.append([title, name, line])

    print("\n=== Доза-эффект: ratio без RSI (z_div устойчив %d периода, толпа на другой стороне), net %%" % s.extreme_persist_periods)
    for thr in THRS:
        emit("dose", "z > %.1f" % thr, [r for r in all_rows if r["zp"] > thr and r["crowd"]])
    for thr in (2.0, 2.5):
        print("\n=== Комбинации при z > %.1f" % thr)
        base = [r for r in all_rows if r["zp"] > thr]
        emit("combo%.1f" % thr, "ratio (толпа)", [r for r in base if r["crowd"]])
        emit("combo%.1f" % thr, "ratio + OI", [r for r in base if r["crowd"] and r["oi"]])
        emit("combo%.1f" % thr, "ratio + funding", [r for r in base if r["crowd"] and r["fund"]])
        emit("combo%.1f" % thr, "ratio + OI + funding", [r for r in base if r["crowd"] and r["oi"] and r["fund"]])
        emit("combo%.1f" % thr, "ratio + (OI или funding)", [r for r in base if r["crowd"] and (r["oi"] or r["fund"])])
        emit("combo%.1f" % thr, "без условия «толпа»", base)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["table", "variant", "summary"])
        w.writerows(out_lines)
    print("\nПодробности: %s. Это грубый отсев на короткой истории: решения принимайте по накопленным данным бота." % a.out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--days", type=int, default=31)
    ap.add_argument("--cost-bps", type=float, default=30.0)
    ap.add_argument("--cache-dir", default="data/bt_cache")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--data-interval", type=float, default=1.0)
    ap.add_argument("--out", default="data/ratio_lab.csv")
    a = ap.parse_args()
    from backtest_signals import load_symbol
    from config.settings import get_settings
    from ingestion.binance import BinanceClient
    s = get_settings()
    client = BinanceClient(s.binance_base_url, data_interval=a.data_interval, funding_interval=1.0)
    symbols = [x.strip().upper() for x in a.symbols.split(",") if x.strip()] or list(s.symbols)
    all_rows, bars, t0, t1, used = [], 0, None, None, 0
    for n, sym in enumerate(symbols, 1):
        try:
            raw = load_symbol(client, sym, a.days, a.cache_dir, a.refresh)
            rows, nb, f0, f1 = build_rows(sym, raw, s)
        except Exception as e:
            print("[%d/%d] %s: ошибка %r" % (n, len(symbols), sym, e), flush=True)
            continue
        if not nb:
            continue
        used += 1
        bars += nb
        all_rows += rows
        t0 = f0 if t0 is None else min(t0, f0)
        t1 = f1 if t1 is None else max(t1, f1)
    a.n_symbols = used
    if not used:
        print("Нет данных")
        return 1
    print("Загружено тикеров: %d, строк с ratio-экстремумом (z > %.1f): %d" % (used, min(THRS), len(all_rows)))
    report(all_rows, bars, t0, t1, a, s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
