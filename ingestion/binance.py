import threading
import time

import httpx

RETRY_STATUS = {429, 418}
PERIOD_MS = {"5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
             "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
             "12h": 43_200_000, "1d": 86_400_000}


class RateLimiter:
    """Потокобезопасный ограничитель: не чаще одного запроса за min_interval секунд."""

    def __init__(self, min_interval: float):
        self.min_interval = max(0.0, min_interval)
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.min_interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)


class BinanceClient:
    def __init__(self, base_url: str, data_interval: float = 0.5,
                 funding_interval: float = 1.0, general_interval: float = 0.1):
        self.client = httpx.Client(base_url=base_url, timeout=20.0)
        # /futures/data/*: лимит Binance 1000 запросов за 5 минут на IP, берём запас
        self.data_limiter = RateLimiter(data_interval)
        # /fapi/v1/fundingRate: 500 запросов за 5 минут на IP (при limit <= 200)
        self.funding_limiter = RateLimiter(funding_interval)
        self.general_limiter = RateLimiter(general_interval)

    def _limiter_for(self, path):
        if path.startswith("/futures/data"):
            return self.data_limiter
        if path.startswith("/fapi/v1/fundingRate"):
            return self.funding_limiter
        return self.general_limiter

    def _get(self, path, params, retries=5):
        delay = 1.0
        last = None
        limiter = self._limiter_for(path)
        for _ in range(retries):
            limiter.wait()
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
