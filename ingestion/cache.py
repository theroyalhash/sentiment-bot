import time

from ingestion.binance import PERIOD_MS


class SeriesCache:
    """Держит 30-дневную историю в памяти: полная загрузка один раз, дальше только свежие точки."""

    def __init__(self):
        self.store = {}

    def refresh(self, client, symbol, period, days):
        cutoff = int(time.time() * 1000) - days * 86_400_000
        entry = self.store.get(symbol)
        if entry is None:
            entry = {
                "global": dict(client.global_history(symbol, period, days)),
                "top_position": dict(client.top_position_history(symbol, period, days)),
                "oi": dict(client.oi_history(symbol, period, days)),
            }
            self.store[symbol] = entry
        else:
            entry["global"].update(dict(client.global_ratio(symbol, period, 10)))
            entry["top_position"].update(dict(client.top_position_ratio(symbol, period, 10)))
            entry["oi"].update(dict(client.open_interest(symbol, period, 10)))
        out = {}
        for key, d in entry.items():
            for ts in [t for t in d if t < cutoff]:
                del d[ts]
            out[key] = sorted(d.items())
        return out
