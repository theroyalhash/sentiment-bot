import tempfile
from types import SimpleNamespace

import numpy as np

from features.engine import rolling_z_last
from signals.engine import SignalEngine, cooldown_ok
from storage.db import Storage

N = 720
HOUR = 3600


def settings(**kw):
    base = dict(
        period="1h", zscore_window_days=30, zscore_threshold=2.0, extreme_persist_periods=2,
        min_history_points=168, score_threshold_full=3, score_threshold_ratio_only=4,
        cooldown_hours=6, news_blackout=True, rsi_overbought=70.0, rsi_oversold=30.0,
        oi_lookback_hours=4, oi_min_change=0.005, price_min_change=0.002,
        funding_min_abs=0.00005, news_calendar_path="/nonexistent.json",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def make_data(side="short", rsi_zone=True, funding=None, oi_jump=0.01, spike_last_candle=False,
              whales="against_crowd"):
    """side=short: толпа перегрета в лонг, цена перекуплена, затем откат на 4h.
    side=long: зеркально.
    whales=against_crowd: киты менее бычьи (для short) / менее медвежьи (для long), чем толпа.
    whales=with_crowd: киты ещё более на стороне толпы (дивергенция смотрит в другую сторону)."""
    rs = np.random.RandomState(1)
    ts = [1_700_000_000_000 + i * HOUR * 1000 for i in range(N)]
    sign = 1 if side == "short" else -1

    g = 2.0 + rs.normal(0, 0.01, N)
    g[-3:] = 2.0 + sign * 0.15
    top = g * (1.0 + rs.normal(0, 0.003, N))
    whale_sign = -sign if whales == "against_crowd" else sign
    top[-3:] = g[-3:] * (1 + whale_sign * 0.25)

    oi = 1000 + rs.normal(0, 0.5, N)
    oi[-1] = oi[-5] * (1 + oi_jump)

    fh = list(0.0001 + rs.normal(0, 1e-6, 90))
    fh[-1] = (sign * 0.0004) if funding is None else funding

    closes = [100.0]
    for _ in range(40):
        closes.append(closes[-1] * (1 + sign * 0.004))
    for _ in range(4):
        closes.append(closes[-1] * (1 - sign * 0.0015))
    closes.append(closes[-1])
    if spike_last_candle:
        closes[-1] = closes[-2] * (1 - sign * 0.2)
    kl = [(ts[-len(closes) + i], c) for i, c in enumerate(closes)]

    return {"global": list(zip(ts, g)), "top_position": list(zip(ts, top)),
            "oi": list(zip(ts, oi)), "funding_hist": fh, "klines": kl}


def test_short_signal_all_pillars():
    d = SignalEngine(settings()).evaluate("NVDAUSDT", make_data("short"), now=1)
    assert d is not None
    assert d.direction == "short"
    assert d.score == 4
    assert all(d.pillars.values())
    assert d.detail["z_divergence"] < -2


def test_long_signal_mirror():
    d = SignalEngine(settings()).evaluate("NVDAUSDT", make_data("long"), now=1)
    assert d is not None and d.direction == "long" and d.score == 4
    assert d.detail["z_divergence"] > 2


def test_overbought_rsi_never_gives_long():
    data = make_data("short")
    d = SignalEngine(settings()).evaluate("NVDAUSDT", data, now=1)
    assert d.detail["rsi"] > 70
    assert d.direction == "short"


def test_overbought_with_crowd_short_has_no_ratio_pillar():
    data = make_data("long")
    closes = [100.0 * (1.004 ** i) for i in range(41)]
    closes += [closes[-1] * (0.9985 ** i) for i in range(1, 5)] + [closes[-1]]
    data["klines"] = [(data["klines"][-len(closes) + i][0], c) for i, c in enumerate(closes)]
    d = SignalEngine(settings(score_threshold_full=1)).evaluate("NVDAUSDT", data, now=1)
    assert d is not None and d.direction == "short"
    assert d.pillars["ratio_extreme"] is False


def test_short_with_bullish_whales_has_no_ratio_pillar():
    data = make_data("short", whales="with_crowd")
    d = SignalEngine(settings()).evaluate("SPYUSDT", data, now=1)
    assert d is not None and d.direction == "short"
    assert d.detail["z_divergence"] > 2
    assert d.pillars["ratio_extreme"] is False
    assert d.score == 3


def test_long_with_bearish_whales_has_no_ratio_pillar():
    data = make_data("long", whales="with_crowd")
    d = SignalEngine(settings()).evaluate("SPYUSDT", data, now=1)
    assert d is not None and d.direction == "long"
    assert d.detail["z_divergence"] < -2
    assert d.pillars["ratio_extreme"] is False
    assert d.score == 3


def test_bullish_whales_block_signal_when_other_pillar_fails():
    data = make_data("short", whales="with_crowd", oi_jump=0.0002)
    assert SignalEngine(settings()).evaluate("SPYUSDT", data, now=1) is None


def test_neutral_rsi_no_signal():
    data = make_data("short")
    data["klines"] = [(t, 100.0 + (i % 2)) for i, (t, _) in enumerate(data["klines"])]
    assert SignalEngine(settings()).evaluate("X", data, now=1) is None


def test_tiny_funding_not_counted():
    d = SignalEngine(settings()).evaluate("X", make_data("short", funding=0.00001), now=1)
    assert d is not None and d.pillars["funding_alignment"] is False and d.score == 3


def test_tiny_oi_change_not_counted():
    d = SignalEngine(settings()).evaluate("X", make_data("short", oi_jump=0.0002), now=1)
    assert d is not None and d.pillars["oi_divergence"] is False and d.score == 3


def test_threshold_blocks_when_two_pillars_fail():
    data = make_data("short", funding=0.00001, oi_jump=0.0002)
    assert SignalEngine(settings()).evaluate("X", data, now=1) is None


def test_unclosed_last_candle_ignored():
    a = SignalEngine(settings()).evaluate("X", make_data("short"), now=1)
    b = SignalEngine(settings()).evaluate("X", make_data("short", spike_last_candle=True), now=1)
    assert a.detail["rsi"] == b.detail["rsi"]


def test_short_history_gives_no_signal():
    data = make_data("short")
    data["global"], data["top_position"] = data["global"][-50:], data["top_position"][-50:]
    assert SignalEngine(settings()).evaluate("X", data, now=1) is None


def test_news_blackout(tmp_path):
    import json
    p = tmp_path / "cal.json"
    p.write_text(json.dumps({"events": [{"ts": 1000, "window_minutes": 60}]}))
    eng = SignalEngine(settings(news_calendar_path=str(p)))
    assert eng.evaluate("X", make_data("short"), now=1500) is None
    assert eng.evaluate("X", make_data("short"), now=1000 + 7200) is not None


def test_rolling_z_uses_window():
    vals = [0.0] * 100 + [1.0] * 100 + [1.01]
    short = rolling_z_last(vals, 50, 1)[0]
    long_ = rolling_z_last(vals, 200, 1)[0]
    assert short != long_


def test_dedup_does_not_block_next_day():
    with tempfile.TemporaryDirectory() as tmp:
        st = Storage(f"{tmp}/t.db")
        t0 = 1_800_000_000
        a = st.save_signal("NVDAUSDT", "short", "full", t0, 3, {})
        b = st.save_signal("NVDAUSDT", "short", "full", t0 + 60, 3, {})
        c = st.save_signal("NVDAUSDT", "short", "full", t0 + 86400, 3, {})
        assert a and b is None and c


def test_cooldown_and_direction_flip():
    with tempfile.TemporaryDirectory() as tmp:
        st = Storage(f"{tmp}/t.db")
        t0 = 1_800_000_000
        st.save_signal("NVDAUSDT", "short", "full", t0, 3, {})
        assert not cooldown_ok(st, "NVDAUSDT", "short", 6, now=t0 + 3600)
        assert cooldown_ok(st, "NVDAUSDT", "long", 6, now=t0 + 3600)
        assert cooldown_ok(st, "NVDAUSDT", "short", 6, now=t0 + 7 * 3600)
