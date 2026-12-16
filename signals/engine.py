import json
import time
from dataclasses import dataclass
from typing import Optional

from features.engine import (aligned_divergence, oi_change, pct_long,
                             persistent_extreme, price_setup, zscore_last)


@dataclass
class Decision:
    symbol: str
    direction: str
    regime: str
    score: int
    pillars: dict
    detail: dict


class NewsCalendar:
    def __init__(self, path):
        self.events = []
        try:
            with open(path) as f:
                self.events = json.load(f).get("events", [])
        except (FileNotFoundError, ValueError):
            self.events = []

    def blackout(self, now):
        for e in self.events:
            ts = e.get("ts", 0)
            window = e.get("window_minutes", 60) * 60
            if abs(now - ts) <= window:
                return True
        return False


class SignalEngine:
    def __init__(self, settings):
        self.s = settings
        self.news = NewsCalendar(settings.news_calendar_path)

    def evaluate(self, symbol, data, history_div, now=None):
        now = now or int(time.time())

        setup = price_setup([c for _, c in data["klines"]])
        if not setup["active"]:
            return None

        div = aligned_divergence(data["top_position"], data["global"])
        div_vals = [d for _, d in div]
        z_div = zscore_last(div_vals)
        persist = self.s.extreme_persist_periods

        crowd_long = (pct_long(div_vals[-1]) or 0.5) > 0.5
        direction = "short" if crowd_long else "long"

        ratio_extreme = (
            abs(z_div) > self.s.zscore_threshold
            and persistent_extreme(
                [zscore_last(div_vals[: i + 1]) for i in range(len(div_vals))][-persist:],
                self.s.zscore_threshold, persist)
            and len(div) >= persist
        )

        funding = data["funding"]
        fund_sign = 1 if funding > 0 else -1
        funding_aligned = (fund_sign > 0) == crowd_long and abs(zscore_last(data["funding_hist"])) > self.s.zscore_threshold

        oi_pct = oi_change(data["oi"])
        price_pct = (data["klines"][-1][1] - data["klines"][-2][1]) / data["klines"][-2][1]
        oi_divergence = (oi_pct > 0 and price_pct < 0) if crowd_long else (oi_pct > 0 and price_pct > 0)

        pillars = {
            "price_setup": True,
            "ratio_extreme": ratio_extreme,
            "funding_alignment": funding_aligned,
            "oi_divergence": oi_divergence,
        }
        score = sum(1 for v in pillars.values() if v)

        has_whale = data.get("top_account") is not None
        threshold = self.s.score_threshold_full if has_whale else self.s.score_threshold_ratio_only
        if score < threshold:
            return None

        if self.s.news_blackout and self.news.blackout(now):
            return None

        regime = "ratio_only" if not has_whale else "full"
        detail = {
            "global_ratio": div_vals[-1] if div_vals else None,
            "z_divergence": z_div,
            "funding": funding,
            "oi_change": oi_pct,
            "price_change": price_pct,
            "rsi": setup["rsi"],
        }
        return Decision(symbol, direction, regime, score, pillars, detail)


def cooldown_ok(storage, symbol, direction, cooldown_hours):
    last = storage.last_signal(symbol)
    if not last:
        return True
    last_dir, last_ts = last
    age_h = (time.time() - last_ts) / 3600
    if age_h < cooldown_hours:
        return last_dir != direction
    return True
