import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import main
from ingestion.binance import RateLimiter
from signals.engine import Analysis


class FakeClient:
    def __init__(self, delay=0.05, fail=()):
        self.delay, self.fail = delay, set(fail)
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def _work(self, symbol):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(self.delay)
        with self.lock:
            self.active -= 1
        if symbol in self.fail:
            raise RuntimeError("boom " + symbol)

    def funding(self, symbol):
        self._work(symbol)
        return 0.0001

    def funding_history(self, symbol, days):
        return [0.0001, 0.0002]

    def klines(self, symbol, interval, limit=100):
        return [(1, 100.0), (2, 101.0)]


class FakeCache:
    def __init__(self, empty=()):
        self.empty = set(empty)

    def refresh(self, client, symbol, period, days):
        if symbol in self.empty:
            return {"global": [], "top_position": [], "oi": []}
        pts = [(1, 1.0), (2, 1.1)]
        return {"global": pts, "top_position": pts, "oi": pts}


class FakeStorage:
    def __init__(self):
        self.metrics = []

    def save_metric(self, symbol, *a, **kw):
        self.metrics.append(symbol)

    def due_journal(self, now):
        return []


class FakeEngine:
    """analyze() отдаёт заранее заданные разборы, decide() сигналов не создаёт."""

    def __init__(self, scripted=None):
        self.seen_keys = None
        self.scripted = scripted or {}

    def analyze(self, symbol, data, now=None):
        self.seen_keys = set(data)
        return self.scripted.get(symbol) or Analysis(symbol, "neutral", rsi=50.0)

    def decide(self, analysis, now=None):
        return None


class FakeWatchdog:
    def __init__(self):
        self.beats = 0
        self.misses = 0

    def beat(self):
        self.beats += 1

    def miss(self):
        self.misses += 1
        return False


def make_ctx(symbols, client, cache, workers=8, engine=None):
    return {
        "settings": SimpleNamespace(period="1h", zscore_window_days=30, cooldown_hours=6,
                                    horizons=["4h"], telegram_chat_id=1),
        "storage": FakeStorage(), "client": client, "cache": cache, "engine": engine or FakeEngine(),
        "bot": None, "watchdog": FakeWatchdog(), "watch_state": {"symbols": set(symbols)},
        "executor": ThreadPoolExecutor(max_workers=workers),
    }


def test_cycle_is_parallel_and_does_not_block_event_loop():
    symbols = [f"T{i}USDT" for i in range(40)]
    client = FakeClient(delay=0.05)
    ctx = make_ctx(symbols, client, FakeCache())
    ticks = []

    async def scenario():
        async def heartbeat():
            while True:
                ticks.append(1)
                await asyncio.sleep(0.01)
        hb = asyncio.ensure_future(heartbeat())
        t0 = time.monotonic()
        await main.run_cycle(ctx)
        dt = time.monotonic() - t0
        hb.cancel()
        return dt

    dt = asyncio.run(scenario())
    assert sorted(ctx["storage"].metrics) == sorted(symbols)
    assert 1 < client.max_active <= 8
    assert dt < 40 * 0.05 * 0.6
    assert len(ticks) > 5
    assert ctx["watchdog"].beats == 1
    assert ctx["engine"].seen_keys == {"global", "top_position", "oi", "funding_hist", "klines"}


def test_symbol_without_data_is_skipped():
    ctx = make_ctx(["AUSDT", "BUSDT"], FakeClient(delay=0), FakeCache(empty=["AUSDT"]))
    f = asyncio.run(main.run_cycle(ctx))
    assert ctx["storage"].metrics == ["BUSDT"]
    assert ctx["watchdog"].beats == 1
    assert f["skipped"] == 1 and f["analyzed"] == 1


def test_single_error_does_not_break_cycle_or_watchdog():
    symbols = [f"T{i}USDT" for i in range(30)]
    ctx = make_ctx(symbols, FakeClient(delay=0, fail=["T3USDT"]), FakeCache())
    asyncio.run(main.run_cycle(ctx))
    assert len(ctx["storage"].metrics) == 29
    assert ctx["watchdog"].beats == 1 and ctx["watchdog"].misses == 0


def test_many_errors_count_as_failed_cycle():
    symbols = [f"T{i}USDT" for i in range(10)]
    ctx = make_ctx(symbols, FakeClient(delay=0, fail=symbols[:5]), FakeCache())
    asyncio.run(main.run_cycle(ctx))
    assert ctx["watchdog"].beats == 0 and ctx["watchdog"].misses == 1


def test_rate_limiter_spaces_requests_across_threads():
    rl = RateLimiter(0.05)
    t0 = time.monotonic()
    threads = [threading.Thread(target=rl.wait) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert time.monotonic() - t0 >= 0.24


def test_funnel_counts_every_stage():
    def setup(sym, direction, ratio=False, funding=False, oi=False, threshold=3):
        pillars = {"price_setup": True, "ratio_extreme": ratio, "funding_alignment": funding,
                   "oi_divergence": oi}
        return Analysis(sym, "setup", direction=direction, rsi=75.0 if direction == "short" else 25.0,
                        pillars=pillars, score=1 + ratio + funding + oi, threshold=threshold)

    scripted = {
        "AUSDT": setup("AUSDT", "short", ratio=True),                      # score 2
        "BUSDT": setup("BUSDT", "long", funding=True, oi=True),            # score 3, порог пройден
        "CUSDT": setup("CUSDT", "short", ratio=True, funding=True, oi=True),  # score 4
        "DUSDT": Analysis("DUSDT", "no_history", direction="short", rsi=80.0),
        "EUSDT": Analysis("EUSDT", "no_klines"),
    }
    symbols = list(scripted) + ["FUSDT"]  # FUSDT: RSI в норме
    ctx = make_ctx(symbols, FakeClient(delay=0), FakeCache(), engine=FakeEngine(scripted))
    f = asyncio.run(main.run_cycle(ctx))
    assert f["analyzed"] == 5 and f["no_klines"] == 1
    assert f["rsi"] == 4 and f["rsi_short"] == 3 and f["rsi_long"] == 1
    assert f["no_history"] == 1
    assert f["ratio"] == 2 and f["funding"] == 2 and f["oi"] == 2
    assert f["score_2"] == 1 and f["score_3"] == 1 and f["score_4"] == 1
    assert f["blackout"] == 2  # BUSDT и CUSDT прошли порог, но decide() вернул None
    line = main.funnel_summary(f, len(symbols), ["AUSDT short rsi=75 score=2 [ratio]"])
    assert "RSI-экстремум 4" in line and "near-miss" in line
