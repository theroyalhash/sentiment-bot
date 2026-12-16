# Binance Sentiment Bot

Мониторинг long/short позиционирования TradFi-перпетуалов Binance Futures.
Alert-only v1. Сигнал строится на ценовом сетапе и подтверждается столпами позиционирования.

## Установка
```
python3.11 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # заполнить токен и chat_id
python main.py
```

## systemd
Скопировать deploy/sentiment-bot.service в /etc/systemd/system/, затем:
```
sudo systemctl daemon-reload
sudo systemctl enable --now sentiment-bot
```

## Тесты
```
pytest -q
```
