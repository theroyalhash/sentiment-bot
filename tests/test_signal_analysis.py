from types import SimpleNamespace

from signals.engine import Analysis, SignalEngine

HOUR = 3600


def make_settings(**kw):
    base = dict(rsi_overbought=70.0, rsi_oversold=30.0, min_history_points=168, period="1h",
                zscore_window_days=30, zscore_threshold=2.0, extreme_persist_periods=2,
                funding_min_abs=0.00005, oi_lookback_hours=4, oi_min_change=0.005,
                price_min_change=0.002, score_threshold_full=3, score_threshold_ratio_only=4,
                news_blackout=False, news_calendar_path="/nonexistent/calendar.json")
    base.update(kw)
    return SimpleNamespace(**base)


def short_setup_data(n=200):
    ts = [1_700_000_000 + i * HOUR for i in range(n)]
    noise = [0.01 * ((i * 7) % 5 - 2) / 2 for i in range(n)]
    glob = [1.0 + noise[i] for i in range(n)]
    glob[-2:] = [1.3, 1.3]                      # толпа лонгов, z_global > 0
    top = [glob[i] * (1.0 + 0.5 * noise[i]) for i in range(n)]
    top[-2:] = [glob[-2] * 0.7, glob[-1] * 0.7]  # киты заметно менее бычьи: z дивергенции сильно отрицательный
    oi = [1000.0] * n
    oi[-5:] = [1000.0, 1002.0, 1005.0, 1008.0, 1010.0]  # OI вырос больше 0,5% за 4 часа
    closes = [100.0 + i for i in range(40)] + [138.6, 138.2, 137.8, 137.4]  # RSI высокий, последние 4ч вниз
    klines = [(i, c) for i, c in enumerate(closes)] + [(len(closes), closes[-1])]  # последняя свеча не закрыта
    funding = [0.0001 + 0.000002 * ((i * 3) % 5) for i in range(99)] + [0.0004]
    return {"klines": klines, "global": list(zip(ts, glob)), "top_position": list(zip(ts, top)),
            "oi": list(zip(ts, oi)), "funding_hist": funding}


def test_analyze_reports_all_pillars_and_decide_gives_signal():
    eng = SignalEngine(make_settings())
    a = eng.analyze("TESTUSDT", short_setup_data())
    assert a.status == "setup" and a.direction == "short"
    assert all(a.pillars.values()) and a.score == 4
    d = eng.decide(a)
    assert d is not None and d.direction == "short" and d.regime == "full" and d.score == 4


def test_evaluate_matches_analyze_plus_decide():
    eng = SignalEngine(make_settings())
    data = short_setup_data()
    d1 = eng.evaluate("TESTUSDT", data)
    d2 = eng.decide(eng.analyze("TESTUSDT", data))
    assert d1 == d2


def test_decide_respects_threshold():
    eng = SignalEngine(make_settings(score_threshold_full=5))
    a = eng.analyze("TESTUSDT", short_setup_data())
    assert a.score == 4 and a.threshold == 5
    assert eng.decide(a) is None


def test_neutral_rsi_and_short_history_statuses():
    eng = SignalEngine(make_settings())
    data = short_setup_data()
    flat = [(i, 100.0 + (i % 2)) for i in range(45)]
    assert eng.analyze("X", dict(data, klines=flat)).status == "neutral"
    assert eng.analyze("X", dict(data, klines=data["klines"][:10])).status == "no_klines"
    short = dict(data, **{"global": data["global"][-50:], "top_position": data["top_position"][-50:]})
    a = eng.analyze("X", short)
    assert a.status == "no_history" and a.direction == "short"


def test_blackout_blocks_decision_but_not_analysis(tmp_path):
    cal = tmp_path / "cal.json"
    cal.write_text('{"events": [{"ts": 1700000000, "window_minutes": 100000}]}')
    eng = SignalEngine(make_settings(news_blackout=True, news_calendar_path=str(cal)))
    a = eng.analyze("TESTUSDT", short_setup_data())
    assert a.score == 4
    assert eng.decide(a, now=1700000100) is None
