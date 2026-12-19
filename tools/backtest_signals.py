#!/usr/bin/env python3
"""Бэктест сигналов бота на истории Binance (около 30 дней, больше Binance не отдаёт для ratio и OI).

Для каждого тикера скачивает часовые свечи, global ratio, top position ratio, OI и funding,
проигрывает движок сигналов (signals.engine.SignalEngine.analyze) час за часом и сравнивает
варианты правил: сколько сигналов в сутки и какая средняя доходность через 4, 12 и 24 часа.

Запуск из /opt/sentiment-bot (читает .env, ключи Binance не нужны):
  venv/bin/python tools/backtest_signals.py
  venv/bin/python tools/backtest_signals.py --symbols BTCUSDT,ETHUSDT,NVDAUSDT   # быстрая проба

Ограничения: окно z-score в бэктесте растёт от 7 до 30 дней (в боте оно полное 30 дней),
news-blackout не учитывается, доходность считается от закрытия свечи сигнала без комиссий
(колонка net вычитает --cost-bps). Выборка за 30 дней небольшая, доверяйте интервалам, а не средним.
"""
import argparse
import csv
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from config.settings import get_settings  # noqa: E402
from features.engine import aligned_divergence, rsi, zscore_last  # noqa: E402
from ingestion.binance import BinanceClient  # noqa: E402
from journal.tracker import directional_return  # noqa: E402
from signals.engine import SignalEngine  # noqa: E402

HOUR_MS = 3_600_000
HORIZONS = (4, 12, 24)
KLINE_WINDOW = 100  # как в боте: klines(limit=100)


def fetch_symbol(client, symbol, days):
    k = client._get("/fapi/v1/klines", {"symbol": symbol, "interval": "1h", "limit": 1000})
    f = client._get("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 200})
    return {
        "klines": [[int(x[0]), float(x[4])] for x in k],
        "global": [list(p) for p in client.global_history(symbol, "1h", days)],
        "top": [list(p) for p in client.top_position_history(symbol, "1h", days)],
        "oi": [list(p) for p in client.oi_history(symbol, "1h", days)],
        "funding": [[int(x["fundingTime"]), float(x["fundingRate"])] for x in f],
    }


def load_symbol(client, symbol, days, cache_dir, refresh):
    path = os.path.join(cache_dir, symbol + ".json")
    if not refresh and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    raw = fetch_symbol(client, symbol, days)
    os.makedirs(cache_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(raw, fh)
    return raw


def funding_fixed_pillar(fh, direction, s):
    """Funding с исправлениями: знак z совпадает с направлением, отклонение от нормы не шум."""
    if len(fh) < 10:
        return False
    arr = np.asarray(fh, dtype=float)
    f = arr[-1]
    z = zscore_last(fh)
    if abs(f) < s.funding_min_abs or abs(f - arr.mean()) < s.funding_min_abs:
        return False
    if direction == "short":
        return bool(z > s.zscore_threshold and f > 0)
    return bool(z < -s.zscore_threshold and f < 0)


def first_eval_index(raw, s):
    """Индекс первой свечи, где уже есть min_history_points общих точек global и top."""
    g = {p[0] for p in raw["global"]}
    common = sorted(p[0] for p in raw["top"] if p[0] in g)
    if len(common) < s.min_history_points:
        return None
    ts_min = common[s.min_history_points - 1]
    for i, (ts, _) in enumerate(raw["klines"]):
        if ts >= ts_min:
            return i
    return None


def replay(symbol, raw, engine, s):
    """Проигрывает историю. Возвращает (строки с ценовым сетапом, число проверенных свечей)."""
    kl = [tuple(x) for x in raw["klines"]]
    closed = len(kl) - 1  # последняя свеча не закрыта
    start = first_eval_index(raw, s)
    if start is None or closed <= 20:
        return [], 0
    start = max(start, 20)
    glob = [tuple(x) for x in raw["global"]]
    top = [tuple(x) for x in raw["top"]]
    oi = [tuple(x) for x in raw["oi"]]
    fund = raw["funding"]
    fund_n = s.zscore_window_days * 3 + 10
    rows = []
    gi = ti = oii = fi = 0
    for i in range(start, closed):
        open_ts, close_px = kl[i]
        t_close = open_ts + HOUR_MS
        view_k = list(kl[max(0, i - KLINE_WINDOW + 2): i + 1]) + [(t_close, close_px)]
        value = rsi([c for _, c in view_k[:-1]])
        if s.rsi_oversold < value < s.rsi_overbought:
            continue
        while gi < len(glob) and glob[gi][0] <= open_ts:
            gi += 1
        while ti < len(top) and top[ti][0] <= open_ts:
            ti += 1
        while oii < len(oi) and oi[oii][0] <= open_ts:
            oii += 1
        while fi < len(fund) and fund[fi][0] <= t_close:
            fi += 1
        fh = [v for _, v in fund[max(0, fi - fund_n): fi]]
        data = {"klines": view_k, "global": glob[:gi], "top_position": top[:ti],
                "oi": oi[:oii], "funding_hist": fh}
        a = engine.analyze(symbol, data, t_close // 1000)
        if a.status != "setup":
            continue
        row = {
            "symbol": symbol, "ts": t_close // 1000, "direction": a.direction, "rsi": round(a.rsi, 1),
            "ratio": int(a.pillars["ratio_extreme"]), "funding": int(a.pillars["funding_alignment"]),
            "funding_fixed": int(funding_fixed_pillar(fh, a.direction, s)),
            "oi": int(a.pillars["oi_divergence"]),
            "z_div": round(a.detail["z_divergence"], 2), "z_glob": round(a.detail["z_global"], 2),
            "funding_z": round(a.detail["funding_z"], 2),
        }
        for h in HORIZONS:
            j = i + h
            row["ret%d" % h] = (directional_return(a.direction, close_px, kl[j][1])
                                if j < closed else None)
        rows.append(row)
    return rows, closed - start


VARIANTS = [
    ("RSI-экстремум без столпов (база)", lambda r: True),
    ("Сейчас: RSI + 2 из (ratio, funding, OI)", lambda r: r["ratio"] + r["funding"] + r["oi"] >= 2),
    ("Funding исправленный: RSI + 2 из 3", lambda r: r["ratio"] + r["funding_fixed"] + r["oi"] >= 2),
    ("Без funding: RSI + ratio + OI (все 3)", lambda r: r["ratio"] and r["oi"]),
    ("Без funding: RSI + ratio или OI (2 из 3)", lambda r: r["ratio"] or r["oi"]),
    ("Ratio обязателен + (OI или funding исправл.)", lambda r: r["ratio"] and (r["oi"] or r["funding_fixed"])),
]


def apply_cooldown(rows, cooldown_hours):
    """Тот же принцип, что cooldown_ok: повтор раньше cooldown - только при смене направления."""
    out, last = [], {}
    for r in sorted(rows, key=lambda x: (x["symbol"], x["ts"])):
        prev = last.get(r["symbol"])
        if prev and (r["ts"] - prev[1]) / 3600 < cooldown_hours and prev[0] == r["direction"]:
            continue
        last[r["symbol"]] = (r["direction"], r["ts"])
        out.append(r)
    return out


def stats(values, cost):
    vals = [v for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return None
    arr = np.asarray(vals, dtype=float)
    mean = float(arr.mean())
    ci = 1.96 * float(arr.std(ddof=1)) / math.sqrt(n) if n > 1 else float("nan")
    return {"n": n, "mean": mean, "ci": ci, "median": float(np.median(arr)),
            "win": float((arr > 0).mean()), "net": mean - cost}


def evaluate_variants(rows, cooldown_hours, cost):
    result = []
    for name, rule in VARIANTS:
        picked = apply_cooldown([r for r in rows if rule(r)], cooldown_hours)
        entry = {"name": name, "signals": len(picked),
                 "short": sum(1 for r in picked if r["direction"] == "short"),
                 "long": sum(1 for r in picked if r["direction"] == "long")}
        for h in HORIZONS:
            entry[h] = stats([r["ret%d" % h] for r in picked], cost)
        result.append(entry)
    return result


def pct(x):
    return "   -  " if x is None or (isinstance(x, float) and math.isnan(x)) else "%+6.2f" % (x * 100)


def print_report(result, n_symbols, ticker_days, rsi_rows, bars, cost):
    days = ticker_days / max(1, n_symbols)
    print("\nТикеров: %d, период проверки около %.1f суток на тикер, часовых свечей: %d, из них с RSI-экстремумом: %d (%.1f%%)"
          % (n_symbols, days, bars, rsi_rows, 100.0 * rsi_rows / max(1, bars)))
    print("Доходность в %% от цены входа (закрытие свечи сигнала), net = минус %.2f%% круговых издержек.\n" % (cost * 100))
    print("%-48s %6s %8s %6s %6s" % ("Вариант", "сигн.", "в сутки", "short", "long"))
    for r in result:
        print("%-48s %6d %8.1f %6d %6d" % (r["name"], r["signals"], r["signals"] / max(days, 1e-9), r["short"], r["long"]))
    for h in HORIZONS:
        print("\nЧерез %d ч:" % h)
        print("%-48s %5s %7s %15s %7s %6s %7s" % ("Вариант", "n", "среднее", "95% интервал", "медиана", "win%", "net"))
        for r in result:
            st = r[h]
            if not st:
                print("%-48s %5d" % (r["name"], 0))
                continue
            ci = "[%s;%s]" % (pct(st["mean"] - st["ci"]).strip(), pct(st["mean"] + st["ci"]).strip()) \
                if not math.isnan(st["ci"]) else "-"
            print("%-48s %5d %s %15s %s %5.0f%% %s" % (r["name"], st["n"], pct(st["mean"]), ci,
                                                      pct(st["median"]), st["win"] * 100, pct(st["net"])))


def main(argv=None):
    s = get_settings()
    ap = argparse.ArgumentParser(description="Бэктест сигналов sentiment-bot")
    ap.add_argument("--symbols", default="", help="список через запятую (по умолчанию WATCHLIST из .env)")
    ap.add_argument("--days", type=int, default=31, help="сколько дней истории запрашивать")
    ap.add_argument("--cost-bps", type=float, default=30.0, help="круговые издержки для колонки net, б.п.")
    ap.add_argument("--cache-dir", default="data/bt_cache")
    ap.add_argument("--refresh", action="store_true", help="скачать данные заново, игнорируя кэш")
    ap.add_argument("--data-interval", type=float, default=1.0, help="пауза между запросами /futures/data, сек")
    ap.add_argument("--out-dir", default="data")
    a = ap.parse_args(argv)

    symbols = [x.strip().upper() for x in a.symbols.split(",") if x.strip()] or s.symbols
    client = BinanceClient(s.binance_base_url, data_interval=a.data_interval, funding_interval=1.0)
    engine = SignalEngine(s)
    cost = a.cost_bps / 10000.0

    rows, bars, ticker_hours, used = [], 0, 0, 0
    t0 = time.time()
    for n, sym in enumerate(symbols, 1):
        try:
            raw = load_symbol(client, sym, a.days, a.cache_dir, a.refresh)
            sym_rows, n_bars = replay(sym, raw, engine, s)
        except Exception as e:
            print("[%d/%d] %s: ошибка %r" % (n, len(symbols), sym, e), flush=True)
            continue
        if n_bars == 0:
            print("[%d/%d] %s: мало истории, пропущен" % (n, len(symbols), sym), flush=True)
            continue
        used += 1
        rows += sym_rows
        bars += n_bars
        ticker_hours += n_bars
        print("[%d/%d] %s: свечей %d, RSI-экстремумов %d (%.0f c)" % (n, len(symbols), sym, n_bars, len(sym_rows),
                                                                  time.time() - t0), flush=True)

    if not used:
        print("Нет данных для расчёта")
        return 1
    result = evaluate_variants(rows, s.cooldown_hours, cost)
    print_report(result, used, ticker_hours / 24.0, len(rows), bars, cost)

    os.makedirs(a.out_dir, exist_ok=True)
    rows_path = os.path.join(a.out_dir, "backtest_rows.csv")
    fields = ["symbol", "ts", "direction", "rsi", "ratio", "funding", "funding_fixed", "oi",
              "z_div", "z_glob", "funding_z", "ret4", "ret12", "ret24"]
    with open(rows_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in sorted(rows, key=lambda x: (x["symbol"], x["ts"])):
            w.writerow({k: r.get(k) for k in fields})
    sum_path = os.path.join(a.out_dir, "backtest_summary.csv")
    with open(sum_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["variant", "signals", "short", "long", "horizon_h", "n", "mean", "ci95", "median", "win", "net"])
        for r in result:
            for h in HORIZONS:
                st = r[h]
                w.writerow([r["name"], r["signals"], r["short"], r["long"], h] +
                           ([st["n"], st["mean"], st["ci"], st["median"], st["win"], st["net"]] if st else [0] * 6))
    print("\nФайлы: %s (все свечи с RSI-экстремумом и флагами столпов), %s (сводка)" % (rows_path, sum_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
