import asyncio
import logging
import sys
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config.settings import get_settings
from features.engine import zscore_last
from health.monitor import Watchdog
from ingestion.binance import BinanceClient
from journal.tracker import directional_return, horizons_to_seconds
from notify.telegram import build_router, format_alert, tv_link
from signals.engine import SignalEngine, cooldown_ok
from storage.db import Storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")


async def run_cycle(ctx):
    s = ctx["settings"]
    storage: Storage = ctx["storage"]
    client: BinanceClient = ctx["client"]
    engine: SignalEngine = ctx["engine"]
    bot: Bot = ctx["bot"]
    watchdog: Watchdog = ctx["watchdog"]

    ok = True
    now = int(time.time())
    for symbol in list(ctx["watch_state"]["symbols"]):
        try:
            limit = 200
            glob = client.global_ratio(symbol, s.period, limit)
            top_acc = client.top_account_ratio(symbol, s.period, limit)
            top_pos = client.top_position_ratio(symbol, s.period, limit)
            oi = client.open_interest(symbol, s.period, limit)
            funding = client.funding(symbol)
            klines = client.klines(symbol, s.period, limit)

            if not glob or not top_pos:
                continue

            data = {
                "global": glob, "top_account": top_acc or None,
                "top_position": top_pos, "oi": oi,
                "funding": funding, "klines": klines,
                "funding_hist": [funding],
            }
            storage.save_metric(symbol, glob[-1][0], s.period,
                                global_ratio=glob[-1][1],
                                top_account_ratio=top_acc[-1][1] if top_acc else None,
                                top_position_ratio=top_pos[-1][1],
                                funding=funding, open_interest=oi[-1][1],
                                price=klines[-1][1])

            decision = engine.evaluate(symbol, data, None)
            if decision and cooldown_ok(storage, symbol, decision.direction, s.cooldown_hours):
                sid = storage.save_signal(symbol, decision.direction, decision.regime,
                                          now, decision.score,
                                          {"detail": decision.detail, "pillars": decision.pillars})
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
        except Exception as e:
            ok = False
            log.exception("cycle error %s: %s", symbol, e)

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
            exit_price = client.klines(symbol, s.period, 2)[-1][1]
            storage.resolve_journal(rid, exit_price,
                                    directional_return(direction, entry, exit_price))
        except Exception:
            log.warning("journal resolve failed %s", symbol)


async def main():
    s = get_settings()
    storage = Storage(s.db_path)
    client = BinanceClient(s.binance_base_url)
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
           "watch_state": watch_state}

    scheduler = AsyncIOScheduler()
    scheduler.add_job(run_cycle, "interval", minutes=s.cycle_minutes, args=[ctx])
    scheduler.start()

    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
