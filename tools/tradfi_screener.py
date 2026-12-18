#!/usr/bin/env python3
"""Сборщик тикеров Binance USDT-M для WATCHLIST (TradFi + крипта).

Берёт TRADIFI_PERPETUAL (акции, индексы/ETF, FX) и PERPETUAL (криптовалюты) контракты Binance
USDT-M, фильтрует по суточному обороту и проверяет, что по тикеру
есть данные, которые нужны боту (global ratio, top position ratio, OI history).
Только публичные запросы, ключи API не нужны. Только стандартная библиотека Python.

Примеры:
  python3 tradfi_screener.py
  python3 tradfi_screener.py --min-volume 25000000 --slippage 25000 --max-slip-bps 5
  python3 tradfi_screener.py --list-types
  python3 tradfi_screener.py --write-env /opt/sentiment-bot/.env --keep NVDAUSDT,SPYUSDT

Еженедельный отчёт в Telegram (для cron), список бота не меняется:
  python3 tools/tradfi_screener.py --avg-days 7 --slippage 25000 --max-slip-bps 5 \
      --env-file .env --telegram --state data/tradfi_state.json --csv data/tradfi_candidates.csv
"""
import argparse
import csv
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://fapi.binance.com"
DEFAULT_TYPES = "EQUITY,HK_EQUITY,KR_EQUITY,TW_EQUITY,CN_EQUITY,INDEX,FX"
DEFAULT_CRYPTO_TYPES = "COIN"
DEFAULT_EXCLUDE = "USDCUSDT"
PAUSE = 0.15
DATA_PAUSE = 0.8  # пауза между запросами /futures/data: общий лимит Binance 1000 за 5 мин на IP, часть занимает бот


def get(path, **params):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": "tradfi-screener/1.0"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (418, 429, 503):
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(1 + attempt)
    raise RuntimeError("запрос не удался: " + url)


def load_universe():
    info = get("/fapi/v1/exchangeInfo")
    syms = info.get("symbols", [])
    out = []
    for s in syms:
        ctype = s.get("contractType")
        if ctype == "TRADIFI_PERPETUAL":
            klass = "tradfi"
        elif ctype == "PERPETUAL":
            klass = "crypto"
        else:
            continue
        if s.get("status") != "TRADING" or s.get("quoteAsset") != "USDT":
            continue
        out.append({
            "symbol": s["symbol"],
            "klass": klass,
            "type": s.get("underlyingType", ""),
            "sub": "/".join(s.get("underlyingSubType") or []),
        })
    return out, syms


def volumes_24h():
    data = get("/fapi/v1/ticker/24hr")
    return {d["symbol"]: float(d.get("quoteVolume", 0) or 0) for d in data}


def avg_volume(symbol, days):
    k = get("/fapi/v1/klines", symbol=symbol, interval="1d", limit=days)
    vals = [float(x[7]) for x in k]
    return sum(vals) / len(vals) if vals else 0.0


def history_counts(symbol, period):
    out = {}
    for key, path in (("glob", "/futures/data/globalLongShortAccountRatio"),
                      ("top", "/futures/data/topLongShortPositionRatio"),
                      ("oi", "/futures/data/openInterestHist")):
        try:
            data = get(path, symbol=symbol, period=period, limit=200)
            out[key] = len(data) if isinstance(data, list) else 0
        except Exception:
            out[key] = 0
        time.sleep(DATA_PAUSE)
    return out


def slippage(symbol, notional):
    d = get("/fapi/v1/depth", symbol=symbol, limit=100)
    bids, asks = d.get("bids", []), d.get("asks", [])
    if not bids or not asks:
        return None
    bid, ask = float(bids[0][0]), float(asks[0][0])
    mid = (bid + ask) / 2

    def walk(levels):
        need, cost, qty = notional, 0.0, 0.0
        for p, q in levels:
            p, q = float(p), float(q)
            take = min(need, p * q)
            cost += take
            qty += take / p
            need -= take
            if need <= 1e-9:
                return cost / qty
        return None

    buy, sell = walk(asks), walk(bids)
    return {
        "spread_bps": (ask - bid) / mid * 1e4,
        "buy_bps": None if buy is None else (buy / mid - 1) * 1e4,
        "sell_bps": None if sell is None else (1 - sell / mid) * 1e4,
    }


def write_env(path, symbols):
    line = "WATCHLIST=" + ",".join(symbols)
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    backup = f"{path}.bak-{int(time.time())}"
    shutil.copy2(path, backup)
    replaced, out = False, []
    for ln in lines:
        if ln.strip().startswith("WATCHLIST="):
            if not replaced:
                out.append(line)
                replaced = True
        else:
            out.append(ln)
    if not replaced:
        out.append(line)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return backup


DEFAULT_BOT_WATCHLIST = "NVDAUSDT,QQQUSDT,SPYUSDT,XAUUSDT,CLUSDT"


def read_env(path):
    env = {}
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def split_message(text, limit=3800):
    parts, cur = [], ""
    for ln in text.split("\n"):
        if len(cur) + len(ln) + 1 > limit and cur:
            parts.append(cur)
            cur = ""
        cur += ln + "\n"
    if cur.strip():
        parts.append(cur)
    return parts


def send_telegram(token, chat_id, text):
    for part in split_message(text):
        data = urllib.parse.urlencode({
            "chat_id": chat_id, "text": part, "disable_web_page_preview": "true"}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        urllib.request.urlopen(req, timeout=20).read()


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def save_state(path, symbols):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ts": int(time.time()), "symbols": symbols}, f)


def build_report(a, rows, ok_syms, prev, bot_watch, ok_rows=(), cut=0):
    reasons = {r["symbol"]: r["reason"] for r in rows if r["reason"]}
    okset, botset = set(ok_syms), set(bot_watch)
    L = [f"Отчёт по тикерам Binance {time.strftime('%Y-%m-%d')}",
         f"Критерии: оборот 24ч не меньше {a.min_volume / 1e6:.0f} млн USDT"
         + (f", средний за {a.avg_days} дн." if a.avg_days > 1 else "")
         + (f", проскальзывание на {a.slippage:.0f} USDT не больше {a.max_slip_bps:g} б.п." if a.slippage and a.max_slip_bps else "")
         + ".",
         f"Подходят: {len(ok_syms)} тикеров (TradFi {sum(1 for r in ok_rows if r['klass'] == 'tradfi')}, "
         f"крипта {sum(1 for r in ok_rows if r['klass'] == 'crypto')})."
         + (f" Ещё {cut} отсечены лимитом --max-symbols (приоритет у TradFi, затем по обороту)." if cut else ""), ""]
    if prev is None:
        L.append("Первый отчёт: сравнения с прошлым запуском нет.")
    else:
        prevset = set(prev.get("symbols", []))
        new, gone = sorted(okset - prevset), sorted(prevset - okset)
        L.append("Новые с прошлого отчёта: " + (", ".join(new) if new else "нет"))
        L.append("Выпали с прошлого отчёта: "
                 + (", ".join(f"{s} ({reasons.get(s, 'нет в списке')})" for s in gone) if gone else "нет"))
    L.append("")
    to_add = sorted(okset - botset)
    to_check = sorted(botset - okset)
    L.append(f"Подходят, но нет в WATCHLIST бота ({len(to_add)}): " + (", ".join(to_add) if to_add else "нет"))
    L.append(f"В WATCHLIST бота, но не проходят критерии ({len(to_check)}): "
             + (", ".join(f"{s} ({reasons.get(s, 'не прошёл отбор или вне выбранного списка')})" for s in to_check) if to_check else "нет"))
    L += ["", "Готовая строка для .env:", "WATCHLIST=" + ",".join(ok_syms),
          "", "Список бота автоматически не менялся."]
    return "\n".join(L)


def fmt(v, d=1):
    return "-" if v is None else f"{v:.{d}f}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Сборщик TradFi-тикеров Binance для WATCHLIST")
    ap.add_argument("--min-volume", type=float, default=25_000_000, help="минимум оборота за 24ч, USDT")
    ap.add_argument("--universe", choices=["tradfi", "crypto", "all"], default="all", help="какие контракты сканировать")
    ap.add_argument("--crypto-types", default=DEFAULT_CRYPTO_TYPES, help="типы базового актива для крипты (underlyingType)")
    ap.add_argument("--exclude", default=DEFAULT_EXCLUDE, help="тикеры, которые не добавлять")
    ap.add_argument("--max-symbols", type=int, default=500, help="максимум тикеров в итоговом списке (TradFi в приоритете, затем самые ликвидные)")
    ap.add_argument("--avg-days", type=int, default=0, help="дополнительно требовать средний дневной оборот за N дней (0 = выключено)")
    ap.add_argument("--types", default=DEFAULT_TYPES, help="типы базового актива через запятую")
    ap.add_argument("--list-types", action="store_true", help="показать найденные типы и подтипы и выйти")
    ap.add_argument("--period", default="1h")
    ap.add_argument("--min-history", type=int, default=168, help="минимум точек истории (как в боте)")
    ap.add_argument("--no-check", action="store_true", help="не проверять наличие ratio/OI данных")
    ap.add_argument("--slippage", type=float, default=0, help="оценить проскальзывание для рыночной заявки на N USDT")
    ap.add_argument("--max-slip-bps", type=float, default=0, help="отсеивать тикеры с проскальзыванием выше N б.п. (нужен --slippage)")
    ap.add_argument("--keep", default="", help="тикеры, которые всегда добавлять в список")
    ap.add_argument("--csv", default="tradfi_candidates.csv")
    ap.add_argument("--write-env", default="", help="путь к .env: заменить строку WATCHLIST (делается копия)")
    ap.add_argument("--env-file", default="", help="путь к .env: взять токен/чат Telegram и текущий WATCHLIST")
    ap.add_argument("--telegram", action="store_true", help="отправить отчёт в Telegram (нужен --env-file)")
    ap.add_argument("--state", default="", help="файл, где хранится прошлый результат для сравнения")
    a = ap.parse_args(argv)

    universe, raw = load_universe()
    if not universe:
        kinds = sorted({s.get("contractType", "?") for s in raw})
        print("TRADIFI_PERPETUAL контракты не найдены. Типы контрактов в exchangeInfo:", kinds)
        return 2

    if a.list_types:
        seen = {}
        for u in universe:
            seen.setdefault((u["klass"], u["type"], u["sub"]), []).append(u["symbol"])
        for (k, t, sub), syms in sorted(seen.items()):
            print(f"{k:7}{t:12} {sub:20} {len(syms):3}  {', '.join(syms[:6])}{' ...' if len(syms) > 6 else ''}")
        return 0

    types = {t.strip().upper() for t in a.types.split(",") if t.strip()}
    ctypes = {t.strip().upper() for t in a.crypto_types.split(",") if t.strip()}
    excluded = {t.strip().upper() for t in a.exclude.split(",") if t.strip()}
    vols = volumes_24h()
    rows = []
    for u in universe:
        if a.universe != "all" and u["klass"] != a.universe:
            continue
        if u["symbol"] in excluded:
            continue
        if u["type"] not in (types if u["klass"] == "tradfi" else ctypes):
            continue
        r = dict(u)
        r["vol24"] = vols.get(u["symbol"], 0.0)
        r["reason"] = ""
        rows.append(r)
    rows.sort(key=lambda x: -x["vol24"])

    for r in rows:
        if r["vol24"] < a.min_volume:
            r["reason"] = "оборот 24ч ниже порога"
            continue
        if a.avg_days > 1:
            r["avg"] = avg_volume(r["symbol"], a.avg_days)
            time.sleep(PAUSE)
            if r["avg"] < a.min_volume:
                r["reason"] = f"средний оборот {a.avg_days}д ниже порога"
                continue
        if not a.no_check:
            h = history_counts(r["symbol"], a.period)
            r.update(h)
            if min(h.values()) == 0:
                r["reason"] = "нет global/top/OI данных (бот пропустит)"
                continue
            if min(h.values()) < a.min_history:
                r["reason"] = f"истории меньше {a.min_history} точек"
                continue
        if a.slippage > 0:
            try:
                sl = slippage(r["symbol"], a.slippage)
            except Exception:
                sl = None
            time.sleep(PAUSE)
            if sl is None:
                r["reason"] = "нет данных стакана"
                continue
            r.update(sl)
            worst = max(x for x in (sl["buy_bps"], sl["sell_bps"]) if x is not None) \
                if (sl["buy_bps"] is not None or sl["sell_bps"] is not None) else None
            if sl["buy_bps"] is None or sl["sell_bps"] is None:
                r["reason"] = f"стакана (100 уровней) не хватает на {a.slippage:.0f} USDT"
                continue
            if a.max_slip_bps and worst > a.max_slip_bps:
                r["reason"] = f"проскальзывание {worst:.1f} б.п. выше порога"
                continue

    ok_all = [r for r in rows if not r["reason"]]
    ok = sorted(ok_all, key=lambda r: (r["klass"] != "tradfi", -r["vol24"]))[:a.max_symbols]
    cut = len(ok_all) - len(ok)
    print(f"{'тикер':14}{'класс':8}{'тип':11}{'оборот 24ч, млн':>16}{'glob/top/oi':>14}{'спред':>7}{'buy':>7}{'sell':>7}  статус")
    for r in rows:
        cnt = "/".join(str(r.get(k, "-")) for k in ("glob", "top", "oi"))
        print(f"{r['symbol']:14}{r['klass']:8}{r['type']:11}{r['vol24'] / 1e6:16.1f}{cnt:>14}"
              f"{fmt(r.get('spread_bps')):>7}{fmt(r.get('buy_bps')):>7}{fmt(r.get('sell_bps')):>7}  "
              f"{'OK' if not r['reason'] else r['reason']}")

    os.makedirs(os.path.dirname(a.csv) or ".", exist_ok=True)
    with open(a.csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "class", "type", "subtype", "vol24_usdt", "glob_pts", "top_pts", "oi_pts",
                    "spread_bps", "buy_bps", "sell_bps", "status"])
        for r in rows:
            w.writerow([r["symbol"], r["klass"], r["type"], r["sub"], round(r["vol24"]), r.get("glob", ""),
                        r.get("top", ""), r.get("oi", ""), fmt(r.get("spread_bps"), 2),
                        fmt(r.get("buy_bps"), 2), fmt(r.get("sell_bps"), 2), r["reason"] or "OK"])

    final = []
    for s in [x.strip().upper() for x in a.keep.split(",") if x.strip()] + [r["symbol"] for r in ok]:
        if s not in final:
            final.append(s)
    n_tf = sum(1 for r in ok if r["klass"] == "tradfi")
    print(f"\nПодходит тикеров: {len(ok_all)} из {len(rows)} (TradFi {n_tf}, крипта {len(ok) - n_tf} в итоговом списке; CSV: {a.csv})")
    if cut:
        print(f"Список ограничен --max-symbols={a.max_symbols}: {cut} не включены (приоритет у TradFi, затем по обороту).")
    print("\nWATCHLIST=" + ",".join(final))
    if a.telegram:
        env = read_env(a.env_file) if a.env_file else {}
        token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")
        if not token or not chat:
            print("Не найдены TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID: укажите --env-file")
            return 1
        bot_watch = [s.strip().upper() for s in env.get("WATCHLIST", DEFAULT_BOT_WATCHLIST).split(",") if s.strip()]
        ok_syms = [r["symbol"] for r in ok]
        prev = load_state(a.state) if a.state else None
        send_telegram(token, chat, build_report(a, rows, ok_syms, prev, bot_watch, ok, cut))
        if a.state:
            save_state(a.state, ok_syms)
        print("Отчёт отправлен в Telegram.")
    if a.write_env:
        b = write_env(a.write_env, final)
        print(f"\nЗаписано в {a.write_env}, резервная копия: {b}. Перезапустите сервис, чтобы список применился.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
