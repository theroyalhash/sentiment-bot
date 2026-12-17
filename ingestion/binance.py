import time

import httpx

RETRY_STATUS = {429, 418}
PERIOD_MS = {"5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
             "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
             "12h": 43_200_000, "1d": 86_400_000}


class BinanceClient:
    def __init__(self, base_url: str):
        self.client = httpx.Client(base_url=base_url, timeout=20.0)

    def _get(self, path, params, retries=5):
        delay = 1.0
        last = None
        for _ in range(retries):
            try:
                r = self.client.get(path, params=params)
            except httpx.HTTPError as e:
                last = e
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            if r.status_code in RETRY_STATUS:
                ra = r.headers.get("Retry-After")
                time.sleep(float(ra) if ra else delay)
                delay = min(delay * 2, 60)
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Binance request failed: {last}")

    def _stat(self, path, field, symbol, period, limit, end_time=None):
        params = {"symbol": symbol, "period": period, "limit": limit}
        if end_time is not None:
            params["endTime"] = end_time
        data = self._get(path, params)
        rows = [(int(d["timestamp"]), float(d[field])) for d in data]
        rows.sort(key=lambda x: x[0])
        return rows

    def stat_history(self, path, field, symbol, period, days, max_pages=6):
        """Пагинация назад: Binance отдаёт максимум 500 строк и 30 дней истории."""
        step = PERIOD_MS.get(period, 3_600_000)
        cutoff = int(time.time() * 1000) - days * 86_400_000
        rows, end = [], None
        for _ in range(max_pages):
            chunk = self._stat(path, field, symbol, period, 500, end)
            if not chunk:
                break
            rows = chunk + rows
            if chunk[0][0] <= cutoff or len(chunk) < 500:
                break
            end = chunk[0][0] - step
        seen = {}
        for ts, v in rows:
            seen[ts] = v
        return sorted((ts, v) for ts, v in seen.items() if ts >= cutoff)

    def global_ratio(self, symbol, period, limit=10):
        return self._stat("/futures/data/globalLongShortAccountRatio", "longShortRatio", symbol, period, limit)

    def top_account_ratio(self, symbol, period, limit=10):
        return self._stat("/futures/data/topLongShortAccountRatio", "longShortRatio", symbol, period, limit)

    def top_position_ratio(self, symbol, period, limit=10):
        return self._stat("/futures/data/topLongShortPositionRatio", "longShortRatio", symbol, period, limit)

    def open_interest(self, symbol, period, limit=10):
        return self._stat("/futures/data/openInterestHist", "sumOpenInterest", symbol, period, limit)

    def global_history(self, symbol, period, days):
        return self.stat_history("/futures/data/globalLongShortAccountRatio", "longShortRatio", symbol, period, days)

    def top_position_history(self, symbol, period, days):
        return self.stat_history("/futures/data/topLongShortPositionRatio", "longShortRatio", symbol, period, days)

    def oi_history(self, symbol, period, days):
        return self.stat_history("/futures/data/openInterestHist", "sumOpenInterest", symbol, period, days)

    def funding(self, symbol):
        data = self._get("/fapi/v1/premiumIndex", {"symbol": symbol})
        return float(data["lastFundingRate"])

    def funding_history(self, symbol, days):
        limit = min(1000, days * 3 + 10)
        data = self._get("/fapi/v1/fundingRate", {"symbol": symbol, "limit": limit})
        return [float(d["fundingRate"]) for d in data]

    def klines(self, symbol, interval, limit=100):
        data = self._get("/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit})
        return [(int(d[0]), float(d[4])) for d in data]
