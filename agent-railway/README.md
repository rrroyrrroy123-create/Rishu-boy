# Rishu Agent Bot (@Rishuajentbot) — Railway

Roy ka personal Gemini agent bot, DM-only (sirf Roy ko jawab deta hai):

- Aam chat → Gemini jawab
- `/image <prompt>` → Gemini image
- `/post <text>` → OTT MARKET channel (@rishudark) par post
- Photo/video bhejo → Gemini samjha kar batata hai
- OTT MARKET discussion group mein naye member ka force-join verify

## Railway par live karne ke steps (Roy)

Service pehle se bani hui hai (project `rishu-agent-bot`, service
`agent-bot`, root directory `agent-railway`). Roy ko sirf env daalne hain:

1. Railway kholo → project **rishu-agent-bot** → service **agent-bot**
   → **Variables** tab.
2. Do variable khud daalo (chat/code mein kabhi mat likho):
   - `BOT_TOKEN` = @Rishuajentbot ka token (BotFather se milega)
   - `GEMINI_API_KEY` = Gemini API key (Google AI Studio se)
3. Variable add karte hi Railway khud redeploy karega. Logs mein
   `agent bot started @Rishuajentbot` dikhna chahiye.
4. Telegram par bot ko message bhej kar test karo.

⚠️ **Ek token, ek hi bot:** Railway wala live hote hi purana local bot
band karna hoga, warna Telegram `409 Conflict` dega aur jawab atakenge.
Env daalne ke turant baad Muse ko batao taaki local copy band ho jaye.

## /task note

Local version mein `/task` Muse ke hook tak jata tha
(`tasks_inbox.jsonl`). Railway par woh hook nahi chalta, isliye yahan
`/task` par bot saaf note ke saath Gemini ka jawab deta hai. Muse ko
asli task dena ho to Muse chat mein bolo.

## Files

- `bot.py` — poora bot (polling + PORT par health server `/` → `ok`,
  sirf Python stdlib, koi dependency nahi)
- `railway.json` / `Procfile` — start command `python bot.py`, healthcheck
