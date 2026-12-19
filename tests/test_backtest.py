import importlib.util
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("backtest_signals", os.path.join(ROOT, "tools", "backtest_signals.py"))
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)


def make_settings(**kw):
    base = dict(rsi_overbought=70.0, rsi_oversold=30.0, min_history_points=168, period="1h",
                zscore_window_days=30, zscore_threshold=2.0, extreme_persist_periods=2,
                funding_min_abs=0.00005, oi_lookback_hours=4, oi_min_change=0.005,
                price_min_change=0.002, score_threshold_full=3, score_threshold_ratio_only=4,
                news_blackout=False, news_calendar_path="/nonexistent/calendar.json")
    base.update(kw)
    return SimpleNamespace(**base)


def row(symbol, ts, direction="short", ratio=0, funding=0, funding_fixed=0, oi=0, ret=None):
    r = {"symbol": symbol, "ts": ts, "direction": direction, "ratio": ratio, "funding": funding,
         "funding_fixed": funding_fixed, "oi": oi}
    for h in bt.HORIZONS:
        r["ret%d" % h] = ret
    return r


def test_cooldown_blocks_same_direction_but_not_flip():
    rows = [row("A", 0), row("A", 3600), row("A", 7200, direction="long"), row("A", 7 * 3600), row("B", 3600)]
    picked = bt.apply_cooldown(rows, 6)
    assert [(r["symbol"], r["ts"]) for r in picked] == [("A", 0), ("A", 7200), ("A", 7 * 3600), ("B", 3600)]


def test_variants_count_signals_by_rule():
    rows = [row("A", 0, ratio=1, oi=1), row("B", 0, ratio=1), row("C", 0, oi=1, funding=1),
            row("D", 0, funding=1), row("E", 0)]
    res = {r["name"]: r["signals"] for r in bt.evaluate_variants(rows, 6, 0.0)}
    assert res["RSI-экстремум без столпов (база)"] == 5
    assert res["Сейчас: RSI + 2 из (ratio, funding, OI)"] == 2          # A и C
    assert res["Без funding: RSI + ratio + OI (все 3)"] == 1             # только A
    assert res["Без funding: RSI + ratio или OI (2 из 3)"] == 3          # A, B, C


def test_stats_mean_ci_and_net():
    st = bt.stats([0.01, 0.03, None, -0.01], 0.002)
    assert st["n"] == 3
    assert st["mean"] == pytest.approx(0.01)
    assert st["net"] == pytest.approx(0.008)
    assert st["win"] == pytest.approx(2 / 3)
    assert bt.stats([None, None], 0.0) is None


def test_funding_fixed_requires_sign_and_real_deviation():
    s = SimpleNamespace(funding_min_abs=0.00005, zscore_threshold=2.0)
    base = [0.0001] * 99
    assert bt.funding_fixed_pillar(base + [0.0004], "short", s) is True
    assert bt.funding_fixed_pillar(base + [0.000101], "short", s) is False   # шум вокруг базы
    assert bt.funding_fixed_pillar([0.0006] * 50 + [0.0001] * 49 + [0.0001], "short", s) is False  # z отрицательный
    assert bt.funding_fixed_pillar([0.0001] * 99 + [-0.0004], "long", s) is True


def test_replay_produces_rows_with_forward_returns():
    from signals.engine import SignalEngine
    n = 400
    t0 = 1_700_000_000_000
    step = bt.HOUR_MS
    closes = []
    px = 100.0
    for i in range(n):
        px *= 1.01 if (i // 30) % 2 == 0 else 0.99       # волны роста и падения: RSI уходит в экстремумы
        closes.append(px)
    raw = {
        "klines": [[t0 + i * step, closes[i]] for i in range(n)],
        "global": [[t0 + i * step, 1.0 + 0.01 * ((i * 7) % 5)] for i in range(n)],
        "top": [[t0 + i * step, 1.0 + 0.01 * ((i * 3) % 5)] for i in range(n)],
        "oi": [[t0 + i * step, 1000.0 + i] for i in range(n)],
        "funding": [[t0 + i * 8 * step, 0.0001] for i in range(n // 8)],
    }
    s = make_settings()
    rows, bars = bt.replay("TESTUSDT", raw, SignalEngine(s), s)
    assert bars > 100 and len(rows) > 10
    assert all(r["direction"] in ("long", "short") for r in rows)
    last = rows[-1]
    assert last["ret24"] is None or isinstance(last["ret24"], float)
    early = [r for r in rows if r["ret4"] is not None]
    assert early
    short_rows = [r for r in early if r["direction"] == "short"]
    assert short_rows
