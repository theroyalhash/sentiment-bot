from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: str = ""
    telegram_chat_id: int = 0

    watchlist: str = "NVDAUSDT,QQQUSDT,SPYUSDT,XAUUSDT,CLUSDT"
    period: str = "1h"

    # Binance отдаёт ratio/OI максимум за 30 дней, поэтому окно по умолчанию 30
    zscore_window_days: int = 30
    zscore_threshold: float = 2.0
    extreme_persist_periods: int = 2
    min_history_points: int = 168

    score_threshold_full: int = 3
    score_threshold_ratio_only: int = 4
    cooldown_hours: int = 6
    news_blackout: bool = True
    forward_return_horizons: str = "4h,12h,24h"

    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    oi_lookback_hours: int = 4
    oi_min_change: float = 0.005
    price_min_change: float = 0.002
    funding_min_abs: float = 0.00005

    binance_base_url: str = "https://fapi.binance.com"
    db_path: str = "data/bot.db"
    log_path: str = "logs/bot.log"
    news_calendar_path: str = "config/news_calendar.json"
    cycle_minutes: int = 15
    watchdog_missed_cycles: int = 3

    # параллельная загрузка данных и защита от лимитов Binance
    fetch_workers: int = 8
    data_request_interval: float = 0.5
    funding_request_interval: float = 1.0
    funnel_log_path: str = "logs/funnel.log"

    @property
    def symbols(self) -> List[str]:
        return [s.strip().upper() for s in self.watchlist.split(",") if s.strip()]

    @property
    def horizons(self) -> List[str]:
        return [h.strip() for h in self.forward_return_horizons.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
