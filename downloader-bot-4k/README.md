# Downloader Bot 4K

Telegram bot: YouTube/Instagram link bhejo, quality chuno (4K/1080p/720p/MP3), file Telegram par milegi (2 GB tak).

## Chalane ke liye Environment variables
- `API_ID` — my.telegram.org se
- `API_HASH` — my.telegram.org se
- `BOT_TOKEN` — BotFather se

Teeno hosting ke Environment/Variables me dalo, phir restart/redeploy karo.
Health check: `/healthz` ya `/` — env na ho to "ok waiting-for-env", bot chal jaye to "ok bot-ready".
ffmpeg Docker image me hai.
