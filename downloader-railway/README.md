# Downloader Bot (@Otppanalrishubot) — Railway

Telegram downloader bot: user video/photo ka link bhejta hai, bot
yt-dlp (YouTube, Instagram reel/video, Facebook, X...) aur gallery-dl
fallback (Instagram photo/carousel) se download karke media wapas bhejta hai.

## Railway par deploy (Roy ke steps)

1. Railway app/website kholo → **New Project** → **Deploy from GitHub repo**
   → repo `rrroyrrroy123-create/Rishu-boy` chuno.
2. Service ban jaye to **Settings → Root Directory** mein
   `downloader-railway` likho (bahut zaroori — warna poora repo build hoga).
3. **Variables** tab mein ek variable khud daalo:
   - `BOT_TOKEN` = @Otppanalrishubot ka token (BotFather se milega).
     Token kahin chat/code mein mat likho, sirf yahin daalo.
4. Deploy hone do. Logs mein `downloader bot started` aur
   `health server port ... par chal raha hai` dikhna chahiye.
5. Bot ko Telegram par `/start` bhej kar test karo, phir ek
   YouTube/Instagram link bhej kar download check karo.

⚠️ **Ek token, ek hi bot:** Railway wala bot live ho jaye to purana
local bot band karna hoga. Dono ek saath chale to Telegram
`409 Conflict` dega aur replies atakengi.

## Files

- `bot.py` — poora bot (polling + PORT par health server `/` → `ok`)
- `requirements.txt` — yt-dlp, gallery-dl, Pillow
- `nixpacks.toml` — Python ke saath ffmpeg + Node.js (YouTube ke liye)
- `railway.json` / `Procfile` — start command `python bot.py`, healthcheck

Offset file zaroori nahi hai; bot bina uske bhi chalta hai
(`/tmp` mein best-effort save hota hai).
