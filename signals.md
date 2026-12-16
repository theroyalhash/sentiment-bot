# Сигнальная логика

## Столпы (score ≥ 3, обязателен price setup)

1. **Price setup** — RSI на 1h: >70 перекупленность (контр: short), <30 перепроданность (контр: long).
2. **Ratio extreme** — `div = top_position_ratio / global_account_ratio`, z-score > 2.0, удерживается ≥ 2 периода.
3. **Funding alignment** — funding того же знака, что и толпа, z-score экстремален.
4. **OI divergence** — OI растёт против направления цены (набор позиций в убыток).

## Нормализация
%long = ratio / (1 + ratio)

## Пороги
- full (есть whale-слой): score ≥ 3
- ratio_only: score ≥ 4

## Защита
- Anti-early-fade: экстремум держится ≥ 2 периодов.
- Cooldown: один алерт на тикер за 6ч, повтор — только при смене направления.
- News-blackout: пауза вокруг FOMC/CPI/NFP.
- Dedup: symbol + direction + regime.
