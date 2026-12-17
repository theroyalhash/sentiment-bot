# Сигнальная логика (v1.1)

## Откуда данные
Binance Futures, публичные эндпоинты. Ratio и OI Binance хранит только 30 дней (до 500 строк за запрос), поэтому окно z-score по умолчанию 30 дней; бот подтягивает их с пагинацией при старте и дальше добавляет свежие точки.

## Направление
Определяет ценовой сетап (RSI 14 по закрытым свечам 1h):
- RSI >= 70 (перекупленность) -> SHORT
- RSI <= 30 (перепроданность) -> LONG
- иначе сигнала нет

## Столпы (нужен score >= 3, price setup обязателен)
1. **Price setup** - см. выше.
2. **Ratio extreme** - divergence = top_position_ratio / global_ratio; |z| > 2.0 в каждом из последних 2 периодов с одним знаком (z по скользящему окну 30 дней). Дополнительно толпа должна стоять на стороне движения: z-score global ratio > 0 для SHORT, < 0 для LONG.
3. **Funding alignment** - funding того же знака, что ожидаемое направление толпы (SHORT: funding > 0, LONG: funding < 0), |funding| >= FUNDING_MIN_ABS и |z| по истории funding > 2.0.
4. **OI divergence** - за OI_LOOKBACK_HOURS OI вырос не меньше OI_MIN_CHANGE, а цена двигалась против толпы не меньше PRICE_MIN_CHANGE (SHORT: цена вниз, LONG: цена вверх).

## Защита
- Минимум MIN_HISTORY_POINTS (168 = 7 дней) истории, иначе сигнала нет.
- Незакрытая свеча не используется.
- Cooldown: один алерт на тикер за COOLDOWN_HOURS; повтор раньше - только при смене направления.
- Dedup: ключ symbol + direction + regime + временной бакет (длина = cooldown).
- News-blackout по календарю config/news_calendar.json (события с ts=0 игнорируются).
- Тикеры без top-trader данных пропускаются.
