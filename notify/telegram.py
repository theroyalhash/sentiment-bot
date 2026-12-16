from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command

TV_INTERVAL = {
    "1m": "1", "5m": "5", "15m": "15", "30m": "30",
    "1h": "60", "2h": "120", "4h": "240", "1d": "D",
}


def tv_link(symbol, period="1h"):
    interval = TV_INTERVAL.get(period, "60")
    return f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}&interval={interval}"


def format_alert(symbol, tf, decision):
    d = decision.detail
    risk = "0.5%" if decision.score >= 4 else "0.25%"
    lines = [
        f"<b>{symbol}</b> · {tf}",
        f"Направление: <b>{decision.direction.upper()}</b> (контр-тренд)",
        f"Score: {decision.score}/4 · режим {decision.regime}",
        f"Global ratio: {_fmt(d['global_ratio'])}",
        f"Z divergence: {_fmt(d['z_divergence'])}",
        f"Funding: {_fmt(d['funding'])}",
        f"OI Δ: {_fmt(d['oi_change'])}",
        f"RSI: {_fmt(d['rsi'])}",
        f"Риск на сделку: {risk}",
        f'<a href="{tv_link(symbol, tf)}">Открыть график на TradingView</a>',
    ]
    return "\n".join(lines)


def _fmt(v):
    return "n/a" if v is None else f"{v:.4f}"


def build_router(settings, storage, watch_state):
    router = Router()

    @router.message(Command("start"))
    async def start(msg):
        await msg.answer("Binance Sentiment Bot запущен. /status /ratio /watch /unwatch /journal")

    @router.message(Command("status"))
    async def status(msg):
        await msg.answer(f"Тикеров в watchlist: {len(watch_state['symbols'])}")

    @router.message(Command("ratio"))
    async def ratio(msg):
        parts = msg.text.split()
        if len(parts) < 2:
            await msg.answer("Использование: /ratio NVDAUSDT")
            return
        symbol = parts[1].upper()
        rows = storage.recent_divergence(symbol, settings.period, 2)
        if not rows:
            await msg.answer(f"Нет данных по {symbol}")
            return
        g, t = rows[-1]
        await msg.answer(f"{symbol}: global={g:.3f} top_position={t:.3f}" if t else f"{symbol}: global={g:.3f}")

    @router.message(Command("watch"))
    async def watch(msg):
        parts = msg.text.split()
        if len(parts) < 2:
            await msg.answer("Использование: /watch NVDAUSDT")
            return
        watch_state["symbols"].add(parts[1].upper())
        await msg.answer(f"Добавлен {parts[1].upper()}")

    @router.message(Command("unwatch"))
    async def unwatch(msg):
        parts = msg.text.split()
        if len(parts) < 2:
            await msg.answer("Использование: /unwatch NVDAUSDT")
            return
        watch_state["symbols"].discard(parts[1].upper())
        await msg.answer(f"Удалён {parts[1].upper()}")

    @router.message(Command("journal"))
    async def journal(msg):
        stats = storage.journal_stats()
        if not stats:
            await msg.answer("Журнал пока пуст.")
            return
        text = "\n".join(f"{h}: n={n}, avg={avg:.4f}" for h, n, avg in stats)
        await msg.answer(text)

    return router
