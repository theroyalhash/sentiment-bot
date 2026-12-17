import json
import time
from dataclasses import dataclass

from features.engine import (PERIOD_SECONDS, aligned_divergence, pct_change,
                             persistent_extreme, rolling_z_last, rsi, zscore_last)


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
            if not ts:
                continue
            window = e.get("window_minutes", 60) * 60
            if abs(now - ts) <= window:
                return True
        return False


class SignalEngine:
    """Направление задаёт ценовой сетап: перекупленность -> SHORT, перепроданность -> LONG.
    Остальные столпы подтверждают, что толпа и деньги стоят по другую сторону."""

    def __init__(self, settings):
        self.s = settings
        self.news = NewsCalendar(settings.news_calendar_path)

    def evaluate(self, symbol, data, now=None):
        s = self.s
        now = now or int(time.time())

        closes = [c for _, c in data["klines"][:-1]]  # последняя свеча не закрыта
        if len(closes) < 20:
            return None
        rsi_value = rsi(closes)
        if rsi_value >= s.rsi_overbought:
            direction = "short"
        elif rsi_value <= s.rsi_oversold:
            direction = "long"
        else:
            return None

        div = aligned_divergence(data["top_position"], data["global"])
        if len(div) < s.min_history_points:
            return None
        div_vals = [d for _, d in div]
        glob_vals = [v for _, v in data["global"]]

        period_s = PERIOD_SECONDS.get(s.period, 3600)
        window = max(2, int(s.zscore_window_days * 86400 / period_s))
        persist = s.extreme_persist_periods

        zs = rolling_z_last(div_vals, window, persist)
        z_div = zs[-1]
        z_glob = zscore_last(glob_vals[-window:])
        crowd_long = z_glob > 0
        crowd_matches = (direction == "short") == crowd_long

        # Киты против толпы: для SHORT дивергенция top/global должна быть экстремально ОТРИЦАТЕЛЬНОЙ
        # (киты менее бычьи, чем толпа), для LONG — экстремально ПОЛОЖИТЕЛЬНОЙ.
        div_side_ok = (z_div < 0) if direction == "short" else (z_div > 0)
        ratio_pillar = bool(
            persistent_extreme(zs, s.zscore_threshold, persist) and div_side_ok and crowd_matches
        )

        fh = data.get("funding_hist") or []
        funding = fh[-1] if fh else 0.0
        funding_z = zscore_last(fh) if len(fh) >= 10 else 0.0
        funding_pillar = bool(
            len(fh) >= 10
            and abs(funding_z) > s.zscore_threshold
            and abs(funding) >= s.funding_min_abs
            and (funding > 0) == (direction == "short")
        )

        lookback = max(1, int(s.oi_lookback_hours * 3600 / period_s))
        oi_vals = [v for _, v in data["oi"]]
        oi_pct = pct_change(oi_vals, lookback)
        price_pct = pct_change(closes, lookback)
        against = price_pct <= -s.price_min_change if direction == "short" else price_pct >= s.price_min_change
        oi_pillar = bool(oi_pct >= s.oi_min_change and against)

        pillars = {
            "price_setup": True,
            "ratio_extreme": ratio_pillar,
            "funding_alignment": funding_pillar,
            "oi_divergence": oi_pillar,
        }
        score = sum(1 for v in pillars.values() if v)

        has_whale = bool(data.get("top_position"))
        threshold = s.score_threshold_full if has_whale else s.score_threshold_ratio_only
        if score < threshold:
            return None
        if s.news_blackout and self.news.blackout(now):
            return None

        regime = "full" if has_whale else "ratio_only"
        detail = {
            "global_ratio": glob_vals[-1],
            "top_position_ratio": data["top_position"][-1][1] if has_whale else None,
            "divergence": div_vals[-1],
            "z_divergence": z_div,
            "z_global": z_glob,
            "funding": funding,
            "funding_z": funding_z,
            "oi_change": oi_pct,
            "price_change": price_pct,
            "rsi": rsi_value,
        }
        return Decision(symbol, direction, regime, score, pillars, detail)


def cooldown_ok(storage, symbol, direction, cooldown_hours, now=None):
    last = storage.last_signal(symbol)
    if not last:
        return True
    last_dir, last_ts = last
    age_h = ((now or time.time()) - last_ts) / 3600
    if age_h < cooldown_hours:
        return last_dir != direction
    return True
