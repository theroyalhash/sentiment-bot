from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, ReplyKeyboardMarkup)

TV_INTERVAL = {
    "1m": "1", "5m": "5", "15m": "15", "30m": "30",
    "1h": "60", "2h": "120", "4h": "240", "1d": "D",
}


def tv_link(symbol, period="1h"):
    interval = TV_INTERVAL.get(period, "60")
    return f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}&interval={interval}"


def main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📊 Статус"), KeyboardButton(text="📒 Журнал")],
            [KeyboardButton(text="📈 Ratio"), KeyboardButton(text="➕ В вотчлист"),
             KeyboardButton(text="➖ Из вотчлиста")],
            [KeyboardButton(text="❓ Помощь")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие или введите /ratio TICKER",
    )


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

    async def _start(msg):
        await msg.answer(
            "Binance Sentiment Bot запущен.\n"
            "Пользуйтесь кнопками ниже или командами в меню /.",
            reply_markup=main_keyboard(),
        )

    async def _help(msg):
        await msg.answer(
            "Доступные действия:\n"
            "📊 /status — статус и список тикеров\n"
            "📈 /ratio TICKER — ratio по тикеру\n"
            "➕ /watch TICKER — добавить тикер\n"
            "➖ /unwatch TICKER — удалить тикер\n"
            "📒 /journal — статистика forward return\n",
            reply_markup=main_keyboard(),
        )

    async def _status(msg):
        symbols = ", ".join(sorted(watch_state["symbols"])) or "пусто"
        await msg.answer(f"Активных тикеров: {len(watch_state['symbols'])}\n{symbols}")

    async def _ratio(msg, symbol=None):
        if symbol is None:
            parts = msg.text.split()
            if len(parts) < 2:
                await msg.answer("Укажите тикер, например: /ratio NVDAUSDT")
                return
            symbol = parts[1]
        symbol = symbol.upper()
        rows = storage.recent_divergence(symbol, settings.period, 2)
        if not rows:
            await msg.answer(f"Нет данных по {symbol}. Проверьте тикер или подождите первый цикл.")
            return
        g, t = rows[-1]
        g_pct = g / (1 + g) * 100 if g else None
        lines = [f"<b>{symbol}</b> · {settings.period}"]
        if g:
            lines.append(f"Global ratio: {g:.3f} ({g_pct:.1f}% long)")
        if t:
            t_pct = t / (1 + t) * 100
            div = t / g if g else None
            lines.append(f"Top position: {t:.3f} ({t_pct:.1f}% long)")
            if div:
                lines.append(f"Divergence top/global: {div:.3f}")
        await msg.answer("\n".join(lines))

    async def _watch(msg, symbol=None):
        if symbol is None:
            parts = msg.text.split()
            if len(parts) < 2:
                await msg.answer("Чтобы добавить тикер: /watch NVDAUSDT")
                return
            symbol = parts[1]
        symbol = symbol.upper()
        watch_state["symbols"].add(symbol)
        await msg.answer(f"✅ {symbol} добавлен в вотчлист (сейчас {len(watch_state['symbols'])} тикеров).")

    async def _unwatch(msg, symbol=None):
        if symbol is None:
            parts = msg.text.split()
            if len(parts) < 2:
                await msg.answer("Чтобы удалить тикер: /unwatch NVDAUSDT")
                return
            symbol = parts[1]
        symbol = symbol.upper()
        if symbol in watch_state["symbols"]:
            watch_state["symbols"].discard(symbol)
            await msg.answer(f"➖ {symbol} удалён из вотчлиста.")
        else:
            await msg.answer(f"{symbol} нет в вотчлисте.")

    async def _journal(msg):
        stats = storage.journal_stats()
        if not stats:
            await msg.answer("Журнал пока пуст. Статистика появится после первых сигналов.")
            return
        lines = ["<b>Forward return по горизонтам</b>"]
        for h, n, avg in stats:
            lines.append(f"{h}: сделок {n}, средний {avg:+.4f}")
        await msg.answer("\n".join(lines))

    @router.message(Command("start"))
    async def c_start(msg):
        await _start(msg)

    @router.message(Command("help"))
    async def c_help(msg):
        await _help(msg)

    @router.message(Command("status"))
    async def c_status(msg):
        await _status(msg)

    @router.message(Command("ratio"))
    async def c_ratio(msg):
        await _ratio(msg)

    @router.message(Command("watch"))
    async def c_watch(msg):
        await _watch(msg)

    @router.message(Command("unwatch"))
    async def c_unwatch(msg):
        await _unwatch(msg)

    @router.message(Command("journal"))
    async def c_journal(msg):
        await _journal(msg)

    @router.message(F.text == "📊 Статус")
    async def b_status(msg):
        await _status(msg)

    @router.message(F.text == "📒 Журнал")
    async def b_journal(msg):
        await _journal(msg)

    @router.message(F.text == "📈 Ratio")
    async def b_ratio(msg):
        await msg.answer("Введите: /ratio NVDAUSDT")

    @router.message(F.text == "➕ В вотчлист")
    async def b_watch(msg):
        await msg.answer("Введите: /watch NVDAUSDT")

    @router.message(F.text == "➖ Из вотчлиста")
    async def b_unwatch(msg):
        await msg.answer("Введите: /unwatch NVDAUSDT")

    @router.message(F.text == "❓ Помощь")
    async def b_help(msg):
        await _help(msg)

    return router
