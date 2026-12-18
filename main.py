import asyncio
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config.settings import get_settings
from health.monitor import Watchdog
from ingestion.binance import BinanceClient
from ingestion.cache import SeriesCache
from journal.tracker import directional_return, horizons_to_seconds
from notify.telegram import build_router, format_alert, tv_link
from signals.engine import SignalEngine, cooldown_ok
from storage.db import Storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")


def fetch_symbol_data(client, cache, symbol, period, days):
    """Сетевая часть цикла по одному тикеру. Выполняется в потоке, БД здесь не трогаем."""
    series = cache.refresh(client, symbol, period, days)
    glob, top_pos, oi = series["global"], series["top_position"], series["oi"]
    if not glob or not top_pos or not oi:
        return None
    funding = client.funding(symbol)
    funding_hist = client.funding_history(symbol, days) or [funding]
    klines = client.klines(symbol, period, 100)
    return {"glob": glob, "top_pos": top_pos, "oi": oi, "funding": funding,
            "funding_hist": funding_hist, "klines": klines}


async def _fetch(ctx, symbol):
    s = ctx["settings"]
    loop = asyncio.get_running_loop()
    try:
        data = await loop.run_in_executor(ctx.get("executor"), fetch_symbol_data, ctx["client"],
                                          ctx["cache"], symbol, s.period, s.zscore_window_days)
        return symbol, data, None
    except Exception as e:
        return symbol, None, e


async def run_cycle(ctx):
    s = ctx["settings"]
    storage: Storage = ctx["storage"]
    client: BinanceClient = ctx["client"]
    engine: SignalEngine = ctx["engine"]
    bot: Bot = ctx["bot"]
    watchdog: Watchdog = ctx["watchdog"]

    started = time.monotonic()
    now = int(time.time())
    symbols = list(ctx["watch_state"]["symbols"])
    errors = skipped = alerts = 0

    tasks = [asyncio.ensure_future(_fetch(ctx, sym)) for sym in symbols]
    for fut in asyncio.as_completed(tasks):
        symbol, d, err = await fut
        if err is not None:
            errors += 1
            log.error("cycle error %s: %r", symbol, err)
            continue
        if d is None:
            skipped += 1
            log.info("skip %s: нет global/top/OI данных", symbol)
            continue
        try:
            glob, top_pos, oi = d["glob"], d["top_pos"], d["oi"]
            funding, funding_hist, klines = d["funding"], d["funding_hist"], d["klines"]

            storage.save_metric(symbol, glob[-1][0], s.period,
                                global_ratio=glob[-1][1],
                                top_position_ratio=top_pos[-1][1],
                                funding=funding, open_interest=oi[-1][1],
                                price=klines[-1][1])

            data = {"global": glob, "top_position": top_pos, "oi": oi,
                    "funding_hist": funding_hist, "klines": klines}
            decision = engine.evaluate(symbol, data, now)
            if decision and cooldown_ok(storage, symbol, decision.direction, s.cooldown_hours, now):
                sid = storage.save_signal(symbol, decision.direction, decision.regime,
                                          now, decision.score,
                                          {"detail": decision.detail, "pillars": decision.pillars},
                                          bucket_seconds=s.cooldown_hours * 3600)
                if sid:
                    entry = klines[-1][1]
                    for h in s.horizons:
                        storage.add_journal(sid, symbol, decision.direction, h,
                                            entry, now + horizons_to_seconds([h])[h])
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="Открыть график", url=tv_link(symbol, s.period))
                    ]])
                    await bot.send_message(s.telegram_chat_id,
                                           format_alert(symbol, s.period, decision),
                                           reply_markup=kb)
                    alerts += 1
        except Exception as e:
            errors += 1
            log.exception("cycle error %s: %s", symbol, e)

    # при сотнях тикеров единичные сбои (новый листинг, таймаут) не считаем сбоем цикла
    ok = errors <= max(2, len(symbols) // 10)
    if ok:
        watchdog.beat()
    elif watchdog.miss():
        try:
            await bot.send_message(s.telegram_chat_id, "⚠️ Watchdog: несколько циклов с ошибками")
        except Exception:
            pass

    for row in storage.due_journal(now):
        rid, symbol, direction, horizon, entry = row
        try:
            kl = await asyncio.get_running_loop().run_in_executor(
                ctx.get("executor"), client.klines, symbol, s.period, 2)
            exit_price = kl[-1][1]
            storage.resolve_journal(rid, exit_price,
                                    directional_return(direction, entry, exit_price))
        except Exception:
            log.warning("journal resolve failed %s", symbol)

    log.info("cycle done: %d тикеров, %d пропущено, %d ошибок, %d алертов, %.0f сек",
             len(symbols), skipped, errors, alerts, time.monotonic() - started)


async def main():
    s = get_settings()
    storage = Storage(s.db_path)
    client = BinanceClient(s.binance_base_url, data_interval=s.data_request_interval,
                           funding_interval=s.funding_request_interval)
    engine = SignalEngine(s)
    watchdog = Watchdog(s.watchdog_missed_cycles)
    bot = Bot(s.telegram_bot_token, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    watch_state = {"symbols": set(s.symbols)}
    dp.include_router(build_router(s, storage, watch_state))

    await bot.set_my_commands([
        BotCommand(command="start", description="Запуск и меню"),
        BotCommand(command="status", description="Статус и список тикеров"),
        BotCommand(command="ratio", description="Ratio по тикеру"),
        BotCommand(command="watch", description="Добавить тикер"),
        BotCommand(command="unwatch", description="Удалить тикер"),
        BotCommand(command="journal", description="Статистика журнала"),
        BotCommand(command="help", description="Помощь"),
    ])

    ctx = {"settings": s, "storage": storage, "client": client,
           "engine": engine, "bot": bot, "watchdog": watchdog,
           "watch_state": watch_state, "cache": SeriesCache(),
           "executor": ThreadPoolExecutor(max_workers=s.fetch_workers, thread_name_prefix="fetch")}

    scheduler = AsyncIOScheduler()
    scheduler.add_job(run_cycle, "interval", minutes=s.cycle_minutes, args=[ctx],
                      max_instances=1, coalesce=True)
    scheduler.start()

    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
