import time
from typing import List, Tuple

import httpx

RETRY_STATUS = {429, 418}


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

    def global_ratio(self, symbol, period, limit):
        data = self._get("/futures/data/globalLongShortAccountRatio",
                         {"symbol": symbol, "period": period, "limit": limit})
        return [(int(d["timestamp"]), float(d["longShortRatio"])) for d in data]

    def top_account_ratio(self, symbol, period, limit):
        data = self._get("/futures/data/topLongShortAccountRatio",
                         {"symbol": symbol, "period": period, "limit": limit})
        return [(int(d["timestamp"]), float(d["longShortRatio"])) for d in data]

    def top_position_ratio(self, symbol, period, limit):
        data = self._get("/futures/data/topLongShortPositionRatio",
                         {"symbol": symbol, "period": period, "limit": limit})
        return [(int(d["timestamp"]), float(d["longShortRatio"])) for d in data]

    def open_interest(self, symbol, period, limit):
        data = self._get("/futures/data/openInterestHist",
                         {"symbol": symbol, "period": period, "limit": limit})
        return [(int(d["timestamp"]), float(d["sumOpenInterest"])) for d in data]

    def funding(self, symbol):
        data = self._get("/fapi/v1/premiumIndex", {"symbol": symbol})
        return float(data["lastFundingRate"])

    def klines(self, symbol, interval, limit=200):
        data = self._get("/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit})
        return [(int(d[0]), float(d[4])) for d in data]
