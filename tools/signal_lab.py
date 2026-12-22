#!/usr/bin/env python3
"""Лаборатория столпов: какие признаки отличают прибыльные RSI-контртренд сигналы на горизонте 4 и 12 часов.

Вход - тот же, что у бота: RSI(14, простое среднее) >= 70 -> SHORT, <= 30 -> LONG, cooldown 6 ч по направлению.
Для каждого сигнала считаются кандидаты в новые столпы ТОЛЬКО по часовым свечам и funding (история длинная,
ratio/OI не нужны). Доходность - по ходу сделки против экстремума, через 4 и 12 ч после закрытия свечи сигнала,
минус издержки. Стопов и выходов нет.

Результат печатается отдельно для SHORT и LONG, с разбивкой на in-sample (первые 70% времени) и
out-of-sample (последние 30%). Доверяйте только признакам, которые держатся в обеих частях и в обеих сторонах.

Запуск из /opt/sentiment-bot:
  nohup venv/bin/python -u tools/signal_lab.py --days 180 > logs/signal_lab.log 2>&1 &
  tail -f logs/signal_lab.log
"""
import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

HOUR_MS = 3_600_000
HORIZONS = (4, 12)
RSI_PERIOD = 14
ATR_PERIOD = 14

FEATURES = {
    "rsi_extreme": "насколько RSI за порогом (для long: 100-RSI)",
    "breadth": "доля тикеров в экстремуме в ту же сторону в этот час",
    "mkt_move": "24ч-движение BTC в сторону, против которой входим (+ рынок идёт против нас)",
    "rel_strength": "24ч-доходность тикера минус BTC, в сторону, против которой входим",
    "stretch": "растяжение цены от EMA24 в ATR, в сторону входа против",
    "vol_spike": "объём свечи сигнала / средний объём 24 ч",
    "taker_flow": "агрессия рынка за 3 свечи (taker buy share - 0.5) в сторону, против которой входим",
    "funding_aligned": "funding со знаком в сторону толпы (+ толпа платит за позицию, против которой входим)",
    "reversal_candle": "свеча сигнала уже закрылась против экстремума (1/0)",
    "rsi_persist": "RSI был в экстремуме и на предыдущей свече (1/0)",
    "weekend": "суббота/воскресенье UTC (1/0)",
}


def fetch_klines(client, symbol, days, pause):
    end = int(time.time() * 1000)
    cur = end - days * 24 * HOUR_MS
    out = []
    while cur < end:
        batch = client._get("/fapi/v1/klines", {"symbol": symbol, "interval": "1h", "startTime": cur, "limit": 1000})
        if not batch:
            break
        out += [[int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5]), float(x[9])] for x in batch]
        nxt = int(batch[-1][0]) + HOUR_MS
        if nxt <= cur:
            break
        cur = nxt
        time.sleep(pause)
    seen, res = set(), []
    for r in out:
        if r[0] not in seen:
            seen.add(r[0])
            res.append(r)
    return res[:-1]


def fetch_funding(client, symbol, days, pause):
    end = int(time.time() * 1000)
    cur = end - (days + 35) * 24 * HOUR_MS
    out = []
    while cur < end:
        batch = client._get("/fapi/v1/fundingRate", {"symbol": symbol, "startTime": cur, "limit": 1000})
        if not batch:
            break
        out += [[int(x["fundingTime"]), float(x["fundingRate"])] for x in batch]
        nxt = int(batch[-1]["fundingTime"]) + 1
        if nxt <= cur:
            break
        cur = nxt
        time.sleep(pause)
    return out


def load(client, symbol, days, cache_dir, pause, refresh):
    path = os.path.join(cache_dir, symbol + ".json")
    if not refresh and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d["k"], d["f"]
    k = fetch_klines(client, symbol, days, pause)
    try:
        f = fetch_funding(client, symbol, days, pause)
    except Exception:
        f = []
    os.makedirs(cache_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"k": k, "f": f}, fh)
    return k, f


def rsi_series(c):
    n = len(c)
    out = np.full(n, 50.0)
    if n <= RSI_PERIOD:
        return out
    d = np.diff(c)
    g = np.concatenate([[0.0], np.cumsum(np.where(d > 0, d, 0.0))])
    lo = np.concatenate([[0.0], np.cumsum(np.where(d < 0, -d, 0.0))])
    for i in range(RSI_PERIOD, n):
        ag = (g[i] - g[i - RSI_PERIOD]) / RSI_PERIOD
        al = (lo[i] - lo[i - RSI_PERIOD]) / RSI_PERIOD
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr_series(h, l, c):
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    ct = np.concatenate([[0.0], np.cumsum(tr)])
    out = np.full(len(c), np.nan)
    for i in range(ATR_PERIOD, len(c)):
        out[i] = (ct[i + 1] - ct[i + 1 - ATR_PERIOD]) / ATR_PERIOD
    return out


def ema_series(c, span):
    a = 2.0 / (span + 1)
    out = np.empty(len(c))
    out[0] = c[0]
    for i in range(1, len(c)):
        out[i] = a * c[i] + (1 - a) * out[i - 1]
    return out


def build(data, funding, cooldown, btc="BTCUSDT"):
    per, breadth = {}, {}
    for sym, kl in data.items():
        if len(kl) < 60:
            continue
        a = np.asarray(kl, dtype=float)
        ts = a[:, 0].astype(np.int64)
        o, h, l, c, v, tb = a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5], a[:, 6]
        r = rsi_series(c)
        per[sym] = dict(ts=ts, o=o, h=h, l=l, c=c, v=v, tb=tb, r=r, atr=atr_series(h, l, c), ema=ema_series(c, 24))
        for t, x in zip(ts, r):
            b = breadth.setdefault(int(t), [0, 0, 0])
            b[2] += 1
            if x >= 70:
                b[0] += 1
            elif x <= 30:
                b[1] += 1
    btc_close = {}
    if btc in per:
        btc_close = {int(t): x for t, x in zip(per[btc]["ts"], per[btc]["c"])}
    sigs = []
    for sym, d in per.items():
        ts, o, c, v, tb, r, atr, ema = d["ts"], d["o"], d["c"], d["v"], d["tb"], d["r"], d["atr"], d["ema"]
        fts = np.asarray([x[0] for x in funding.get(sym, [])], dtype=np.int64)
        fval = np.asarray([x[1] for x in funding.get(sym, [])], dtype=float)
        last = {}
        for i in range(max(RSI_PERIOD + 2, 30), len(c) - max(HORIZONS)):
            if 30 < r[i] < 70 or not np.isfinite(atr[i]) or atr[i] <= 0:
                continue
            side = "short" if r[i] >= 70 else "long"
            sg = 1.0 if side == "short" else -1.0
            prev = last.get(side)
            if prev is not None and (ts[i] - prev) / HOUR_MS < cooldown:
                continue
            last[side] = ts[i]
            up, dn, tot = breadth[int(ts[i])]
            f = {"rsi_extreme": r[i] if side == "short" else 100 - r[i],
                 "breadth": (up if side == "short" else dn) / max(tot, 1),
                 "stretch": sg * (c[i] - ema[i]) / atr[i],
                 "vol_spike": v[i] / max(v[i - 24:i].mean(), 1e-12),
                 "taker_flow": sg * (tb[i - 2:i + 1].sum() / max(v[i - 2:i + 1].sum(), 1e-12) - 0.5),
                 "reversal_candle": float(c[i] < o[i]) if side == "short" else float(c[i] > o[i]),
                 "rsi_persist": float(r[i - 1] >= 70) if side == "short" else float(r[i - 1] <= 30),
                 "weekend": float(((int(ts[i]) // 86_400_000) + 3) % 7 >= 5)}
            t24 = int(ts[i]) - 24 * HOUR_MS
            b_now, b_old = btc_close.get(int(ts[i])), btc_close.get(t24)
            sym_ret = c[i] / c[i - 24] - 1
            if b_now and b_old:
                m = b_now / b_old - 1
                f["mkt_move"] = sg * m
                f["rel_strength"] = sg * (sym_ret - m)
            if len(fts):
                k = int(np.searchsorted(fts, ts[i], side="right")) - 1
                if k >= 0 and ts[i] - fts[k] < 9 * HOUR_MS:
                    f["funding_aligned"] = sg * fval[k]
            ret = {}
            for hh in HORIZONS:
                ret[hh] = (-1.0 if side == "short" else 1.0) * (c[i + hh] / c[i] - 1)
            sigs.append({"symbol": sym, "ts": int(ts[i]), "side": side, "f": f, "ret": ret})
    sigs.sort(key=lambda x: x["ts"])
    return sigs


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


def stat(sub, cut, cost):
    out = {"n": len(sub)}
    for hh in HORIZONS:
        x = np.asarray([s["ret"][hh] for s in sub]) - cost if sub else np.asarray([])
        ts = np.asarray([s["ts"] for s in sub])
        out["m%d" % hh] = float(x.mean()) if len(x) else float("nan")
        out["is%d" % hh] = float(x[ts < cut].mean()) if (ts < cut).any() else float("nan")
        out["oos%d" % hh] = float(x[ts >= cut].mean()) if (ts >= cut).any() else float("nan")
        out["x%d" % hh] = x
    out["n_is"] = int((np.asarray([s["ts"] for s in sub]) < cut).sum()) if sub else 0
    out["n_oos"] = out["n"] - out["n_is"]
    return out


def buckets(sub, name):
    vals = np.asarray([s["f"].get(name, np.nan) for s in sub], dtype=float)
    ok = np.isfinite(vals)
    if ok.sum() < 150:
        return []
    uniq = np.unique(vals[ok])
    res = []
    if len(uniq) <= 2:
        for u in uniq:
            res.append(("=%d" % u, [s for s, v in zip(sub, vals) if v == u]))
        return res
    q1, q2 = np.quantile(vals[ok], [1 / 3, 2 / 3])
    res.append(("низ <%.3g" % q1, [s for s, v in zip(sub, vals) if np.isfinite(v) and v < q1]))
    res.append(("сред", [s for s, v in zip(sub, vals) if np.isfinite(v) and q1 <= v < q2]))
    res.append(("верх >=%.3g" % q2, [s for s, v in zip(sub, vals) if np.isfinite(v) and v >= q2]))
    return res


def report(data, funding, a):
    cost = a.cost_bps / 10000.0
    sigs = build(data, funding, a.cooldown)
    if not sigs:
        print("Нет сигналов")
        return
    t = np.asarray([s["ts"] for s in sigs])
    cut = int(t.min() + 0.7 * (t.max() - t.min()))
    print("\nТикеров %d, период %.0f суток, сигналов %d (short %d / long %d). Издержки %.2f%%. In-sample до %s."
          % (len(data), (t.max() - t.min()) / 86_400_000, len(sigs), sum(s["side"] == "short" for s in sigs),
             sum(s["side"] == "long" for s in sigs), cost * 100, time.strftime("%Y-%m-%d", time.gmtime(cut / 1000))))
    rows = []
    for side in ("short", "long"):
        sub = [s for s in sigs if s["side"] == side]
        st = stat(sub, cut, cost)
        print("\n=== %s: база (все RSI-экстремумы) n=%d | 4ч net %+.2f%% (IS %+.2f / OOS %+.2f) | 12ч net %+.2f%% (IS %+.2f / OOS %+.2f)"
              % (side.upper(), st["n"], st["m4"] * 100, st["is4"] * 100, st["oos4"] * 100, st["m12"] * 100, st["is12"] * 100, st["oos12"] * 100))
        for name in FEATURES:
            for label, grp in buckets(sub, name):
                if len(grp) < 60:
                    continue
                g = stat(grp, cut, cost)
                days = np.asarray([s["ts"] for s in grp]) // 86_400_000
                lo, hi = day_ci(g["x12"], days)
                rows.append((side, name, label, g, lo, hi))

    def fmt(r):
        side, name, label, g, lo, hi = r
        return "%-5s %-16s %-14s n=%5d | 4ч %+5.2f (IS %+5.2f/OOS %+5.2f) | 12ч %+5.2f [%+5.2f;%+5.2f] (IS %+5.2f/OOS %+5.2f)" % (
            side, name, label, g["n"], g["m4"] * 100, g["is4"] * 100, g["oos4"] * 100,
            g["m12"] * 100, lo * 100, hi * 100, g["is12"] * 100, g["oos12"] * 100)

    for side in ("short", "long"):
        cand = [r for r in rows if r[0] == side and r[3]["n_is"] >= 100 and r[3]["n_oos"] >= 50]
        cand.sort(key=lambda r: -min(r[3]["is12"], r[3]["oos12"]))
        print("\nТоп-10 корзин для %s по худшему из IS/OOS на 12 ч (net, %%):" % side.upper())
        for r in cand[:10]:
            print(fmt(r))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["side", "feature", "bucket", "n", "net4", "is4", "oos4", "net12", "ci_lo", "ci_hi", "is12", "oos12"])
        for side, name, label, g, lo, hi in rows:
            w.writerow([side, name, label, g["n"], g["m4"], g["is4"], g["oos4"], g["m12"], lo, hi, g["is12"], g["oos12"]])
    print("\nПолная таблица: %s. Внимание: корзин много, часть выглядит хорошо случайно; верьте только тем,\n"
          "что держатся в IS и OOS и повторяются у SHORT и LONG." % a.out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--cost-bps", type=float, default=30.0)
    ap.add_argument("--cooldown", type=float, default=6.0)
    ap.add_argument("--pause", type=float, default=0.3)
    ap.add_argument("--cache-dir", default="data/lab_cache")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--out", default="data/signal_lab.csv")
    a = ap.parse_args()
    from config.settings import get_settings
    from ingestion.binance import BinanceClient
    s = get_settings()
    client = BinanceClient(s.binance_base_url, data_interval=1.0, funding_interval=1.0)
    symbols = [x.strip().upper() for x in a.symbols.split(",") if x.strip()] or list(s.symbols)
    if "BTCUSDT" not in symbols:
        symbols.append("BTCUSDT")
    data, funding, t0 = {}, {}, time.time()
    for n, sym in enumerate(symbols, 1):
        try:
            data[sym], funding[sym] = load(client, sym, a.days, a.cache_dir, a.pause, a.refresh)
            print("[%d/%d] %s: свечей %d, funding %d (%.0f c)" % (n, len(symbols), sym, len(data[sym]), len(funding[sym]), time.time() - t0), flush=True)
        except Exception as e:
            print("[%d/%d] %s: ошибка %r" % (n, len(symbols), sym, e), flush=True)
    report(data, funding, a)


if __name__ == "__main__":
    main()
