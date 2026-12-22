#!/usr/bin/env python3
"""Лаборатория трендовых сигналов: пробой канала в сторону тренда, горизонты 12/24/48/72 часа.

Вход: закрытие часовой свечи за пределами максимума/минимума предыдущих N часов (N = 24, 48, 72).
Пробой вверх -> LONG, пробой вниз -> SHORT. Cooldown 24 ч по направлению. Доходность считается
В СТОРОНУ сделки через 12, 24, 48, 72 ч после закрытия свечи, минус издержки. Стопов и выходов нет.

Кандидаты в фильтры (всё со знаком в сторону сделки, плюс = поддерживает тренд):
  breadth (доля тикеров с пробоем в ту же сторону), ema_trend (цена против EMA200 в ATR), rsi_level (RSI как
  фильтр режима, а не триггер), breakout_atr (насколько далеко за каналом), stretch (от EMA24), vol_spike,
  taker_flow, funding_aligned (+ толпа платит за эту сторону), mkt_move (BTC за 24 ч), rel_strength, weekend.
Результат отдельно для LONG и SHORT, in-sample (первые 70% времени) и out-of-sample (последние 30%).
Кэш общий с signal_lab.py (data/lab_cache), повторная загрузка не нужна.

Запуск из /opt/sentiment-bot:
  nohup venv/bin/python -u tools/trend_lab.py > logs/trend_lab.log 2>&1 &
  tail -f logs/trend_lab.log
"""
import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from numpy.lib.stride_tricks import sliding_window_view  # noqa: E402

from signal_lab import (HOUR_MS, atr_series, buckets, day_ci, ema_series, load, rsi_series)  # noqa: E402

HORIZONS = (12, 24, 48, 72)
CHANNELS = (24, 48, 72)
FEATURES = ("breadth", "ema_trend", "rsi_level", "breakout_atr", "stretch", "vol_spike", "taker_flow",
            "funding_aligned", "mkt_move", "rel_strength", "weekend")


def channel_levels(h, l, n):
    size = len(h)
    ph = np.full(size, np.nan)
    pl = np.full(size, np.nan)
    if size > n:
        ph[n:] = sliding_window_view(h, n).max(axis=1)[:size - n]
        pl[n:] = sliding_window_view(l, n).min(axis=1)[:size - n]
    return ph, pl


def build(data, funding, channel, cooldown, btc="BTCUSDT"):
    per, breadth = {}, {}
    for sym, kl in data.items():
        if len(kl) < 260:
            continue
        a = np.asarray(kl, dtype=float)
        ts = a[:, 0].astype(np.int64)
        o, h, l, c, v, tb = a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5], a[:, 6]
        ph, pl = channel_levels(h, l, channel)
        up, dn = c > ph, c < pl
        per[sym] = dict(ts=ts, h=h, l=l, c=c, v=v, tb=tb, r=rsi_series(c), atr=atr_series(h, l, c),
                        e24=ema_series(c, 24), e200=ema_series(c, 200), ph=ph, pl=pl, up=up, dn=dn)
        for t, u, d in zip(ts, up, dn):
            b = breadth.setdefault(int(t), [0, 0, 0])
            b[2] += 1
            b[0] += int(u)
            b[1] += int(d)
    btc_close = {int(t): x for t, x in zip(per[btc]["ts"], per[btc]["c"])} if btc in per else {}
    sigs = []
    for sym, d in per.items():
        ts, c, v, tb, r, atr = d["ts"], d["c"], d["v"], d["tb"], d["r"], d["atr"]
        fts = np.asarray([x[0] for x in funding.get(sym, [])], dtype=np.int64)
        fval = np.asarray([x[1] for x in funding.get(sym, [])], dtype=float)
        last = {}
        for i in range(max(210, channel + 1), len(c) - max(HORIZONS)):
            if not (d["up"][i] or d["dn"][i]) or not np.isfinite(atr[i]) or atr[i] <= 0:
                continue
            side = "long" if d["up"][i] else "short"
            sg = 1.0 if side == "long" else -1.0
            prev = last.get(side)
            if prev is not None and (ts[i] - prev) / HOUR_MS < cooldown:
                continue
            last[side] = ts[i]
            u, dn_, tot = breadth[int(ts[i])]
            ref = d["ph"][i] if side == "long" else d["pl"][i]
            f = {"breadth": (u if side == "long" else dn_) / max(tot, 1),
                 "ema_trend": sg * (c[i] - d["e200"][i]) / atr[i],
                 "rsi_level": r[i] if side == "long" else 100 - r[i],
                 "breakout_atr": sg * (c[i] - ref) / atr[i],
                 "stretch": sg * (c[i] - d["e24"][i]) / atr[i],
                 "vol_spike": v[i] / max(v[i - 24:i].mean(), 1e-12),
                 "taker_flow": sg * (tb[i - 2:i + 1].sum() / max(v[i - 2:i + 1].sum(), 1e-12) - 0.5),
                 "weekend": float(((int(ts[i]) // 86_400_000) + 3) % 7 >= 5)}
            b_now, b_old = btc_close.get(int(ts[i])), btc_close.get(int(ts[i]) - 24 * HOUR_MS)
            if b_now and b_old:
                m = b_now / b_old - 1
                f["mkt_move"] = sg * m
                f["rel_strength"] = sg * (c[i] / c[i - 24] - 1 - m)
            if len(fts):
                k = int(np.searchsorted(fts, ts[i], side="right")) - 1
                if k >= 0 and ts[i] - fts[k] < 9 * HOUR_MS:
                    f["funding_aligned"] = sg * fval[k]
            ret = {hh: sg * (c[i + hh] / c[i] - 1) for hh in HORIZONS}
            sigs.append({"symbol": sym, "ts": int(ts[i]), "side": side, "f": f, "ret": ret})
    sigs.sort(key=lambda x: x["ts"])
    return sigs


def stat(sub, cut, cost):
    out = {"n": len(sub)}
    ts = np.asarray([s["ts"] for s in sub])
    for hh in HORIZONS:
        x = np.asarray([s["ret"][hh] for s in sub]) - cost
        out["m%d" % hh] = float(x.mean()) if len(x) else float("nan")
        out["is%d" % hh] = float(x[ts < cut].mean()) if (ts < cut).any() else float("nan")
        out["oos%d" % hh] = float(x[ts >= cut].mean()) if (ts >= cut).any() else float("nan")
        out["x%d" % hh] = x
    out["n_is"] = int((ts < cut).sum())
    out["n_oos"] = out["n"] - out["n_is"]
    return out


def report(data, funding, a):
    cost = a.cost_bps / 10000.0
    rank = a.rank_horizon
    all_rows = []
    cut = None
    for ch in CHANNELS:
        sigs = build(data, funding, ch, a.cooldown)
        if not sigs:
            continue
        t = np.asarray([s["ts"] for s in sigs])
        cut = int(t.min() + 0.7 * (t.max() - t.min())) if cut is None else cut
        print("\n##### Пробой канала %d ч: сигналов %d (long %d / short %d), издержки %.2f%%, IS до %s"
              % (ch, len(sigs), sum(s["side"] == "long" for s in sigs), sum(s["side"] == "short" for s in sigs),
                 cost * 100, time.strftime("%Y-%m-%d", time.gmtime(cut / 1000))))
        for side in ("long", "short"):
            sub = [s for s in sigs if s["side"] == side]
            if len(sub) < 200:
                continue
            b = stat(sub, cut, cost)
            print("\n=== %s, база n=%d | net: 12ч %+.2f | 24ч %+.2f (IS %+.2f/OOS %+.2f) | 48ч %+.2f (IS %+.2f/OOS %+.2f) | 72ч %+.2f"
                  % (side.upper(), b["n"], b["m12"] * 100, b["m24"] * 100, b["is24"] * 100, b["oos24"] * 100,
                     b["m48"] * 100, b["is48"] * 100, b["oos48"] * 100, b["m72"] * 100))
            rows = []
            for name in FEATURES:
                for label, grp in buckets(sub, name):
                    if len(grp) < 60:
                        continue
                    g = stat(grp, cut, cost)
                    days = np.asarray([s["ts"] for s in grp]) // 86_400_000
                    lo, hi = day_ci(g["x%d" % rank], days)
                    rows.append((ch, side, name, label, g, lo, hi))
                    all_rows.append(rows[-1])
            cand = [r for r in rows if r[4]["n_is"] >= 100 and r[4]["n_oos"] >= 50]
            cand.sort(key=lambda r: -min(r[4]["is%d" % rank], r[4]["oos%d" % rank]))
            print("Топ-6 корзин по худшему из IS/OOS на %d ч (net, %%):" % rank)
            for ch_, sd, name, label, g, lo, hi in cand[:6]:
                print("  %-16s %-14s n=%5d | 12ч %+5.2f | 24ч %+5.2f | 48ч %+5.2f | 72ч %+5.2f | %dч [%+5.2f;%+5.2f] IS %+5.2f/OOS %+5.2f"
                      % (name, label, g["n"], g["m12"] * 100, g["m24"] * 100, g["m48"] * 100, g["m72"] * 100,
                         rank, lo * 100, hi * 100, g["is%d" % rank] * 100, g["oos%d" % rank] * 100))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["channel_h", "side", "feature", "bucket", "n"] + ["net%d" % h for h in HORIZONS] +
                   ["ci_lo", "ci_hi", "is_rank", "oos_rank"])
        for ch, side, name, label, g, lo, hi in all_rows:
            w.writerow([ch, side, name, label, g["n"]] + [g["m%d" % h] for h in HORIZONS] +
                       [lo, hi, g["is%d" % rank], g["oos%d" % rank]])
    print("\nПолная таблица: %s. Корзин много, часть выглядит хорошо случайно: верьте только тем, что держатся\n"
          "в IS и OOS, у обеих сторон и при разных длинах канала." % a.out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--cost-bps", type=float, default=30.0)
    ap.add_argument("--cooldown", type=float, default=24.0)
    ap.add_argument("--rank-horizon", type=int, default=48, choices=HORIZONS)
    ap.add_argument("--pause", type=float, default=0.3)
    ap.add_argument("--cache-dir", default="data/lab_cache")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--out", default="data/trend_lab.csv")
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
        except Exception as e:
            print("[%d/%d] %s: ошибка %r" % (n, len(symbols), sym, e), flush=True)
    print("Загружено тикеров: %d (%.0f c)" % (len(data), time.time() - t0), flush=True)
    report(data, funding, a)


if __name__ == "__main__":
    main()
