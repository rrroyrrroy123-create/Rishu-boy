# 📰 Rishu News Bot

A Telegram bot that delivers the latest **OTT offers**, **Indian news**, and **world news** — in a clean newspaper format, without clutter or links.

![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram-Bot-2CA5E0?logo=telegram&logoColor=white)
![Render](https://img.shields.io/badge/Deployed%20on-Render-46E3B7?logo=render&logoColor=white)

## ✨ Features

- 🎬 **OTT offers** — Netflix, Prime Video, Hotstar and more, for India
- 🇮🇳 **Indian news** — Hindi and English headlines
- 🌍 **World news** — global breaking stories
- 🗞️ **Newspaper format** — bold headlines, source and a short summary
- 🔁 **No duplicates** — the same story is never sent twice
- ⏱️ **Auto updates** — checks for fresh news every 5 minutes

## 🤖 Bots in this repo

| File | Bot | Purpose |
| --- | --- | --- |
| `bot.py` | Rishu News | OTT + Indian + world news updates |
| `agent_bot.py` | Rishu Agent | Personal AI assistant on Telegram |

## 🚀 Deployment

Deployed on [Render](https://render.com) using `render.yaml`.

Environment variables required:

| Variable | Description |
| --- | --- |
| `BOT_TOKEN` | Telegram bot token from [@BotFather](https://t.me/BotFather) |
| `GEMINI_KEY` | Google Gemini API key (agent bot only) |

## 🛠️ Tech Stack

- **Python** — core language
- **Telegram Bot API** — messaging
- **Google News RSS** — news source
- **Render** — cloud hosting

---

Made with ❤️ by **Roy**
