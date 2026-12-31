# OTT MARKET Relay — Render version

Ye wahi OTP / order-bill / admin-bot relay hai jo pehle Muse ke system par
`otp_relay.py` ke roop mein chalta tha, ab Render par host karne ke liye
standalone banaya gaya hai. Kaam bilkul wahi hai:

- **Admin OTP** — website admin login ka OTP Rishu Admin bot (@panalrishubot)
  par Roy ko jata hai. Bina OTP login nahi hota.
- **Order bills** — naya order aate hi poora bill order bot
  (@Ottmarketorderbot) par Roy ko, phone contact ho to WhatsApp button ke saath.
- **Anonymous relay chat** — Roy bill par reply kare to jawab bot se sirf usi
  customer ko; Roy ka personal username customer ko kabhi nahi dikhta.
- **Admin bot commands** — /aaj, /orders, /stock, /server, /price,
  /setstock, /addproduct, /deleteproduct, /paid, /done, /cancel waghera.
  Sirf Roy ke command chalte hain, ajnabi ko koi jawab nahi milta.
- **Ack/dedupe** — bill/OTP tabhi server queue se hatta hai jab bot bhej kar
  ack kare; connection toote to dobara milega, duplicate nahi jayega.

## Suraksha (secure tareeka)

- **Koi token/secret code ya GitHub mein nahi hai.** Saare secret sirf Render
  ke environment variables se aate hain.
- Env var missing ho to relay chalu hi nahi hota (fail-closed), aur log mein
  sirf env var ka **naam** aata hai, value kabhi nahi.
- Token, OTP, bill ka text aur customer contact log mein kabhi nahi jata.
- Health page (`/healthz`) sirf `ok` bolta hai — koi jaankari nahi deta.
- State file (`relay-state.json`) permission 600 ke saath atomic write hoti hai.

## Render par lagane ke steps

1. Is folder ko GitHub repo mein daalo (jaise `Rishu-boy` repo mein
   `ott-relay-render/` folder), phir Render par **New → Web Service** banao:
   - Runtime: Python, Plan: Free
   - Root Directory: `ott-relay-render` (agar repo ke andar folder hai)
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python relay.py`
   - Health Check Path: `/healthz`
   - Ya repo root mein `render.yaml` rakh kar Blueprint se banao.
2. Render service ke **Environment** page par ye env vars set karo
   (value kabhi chat/GitHub mein mat likho):

   | Env var | Kya daalna hai |
   |---|---|
   | `OTP_BOT_TOKEN` | @panalrishubot ka bot token (BotFather se) |
   | `ORDER_BOT_TOKEN` | @Ottmarketorderbot ka bot token (BotFather se) |
   | `ADMIN_OTP_RELAY_SECRET` | Store website par pehle se set wahi relay secret |
   | `STORE_URL` | `https://ott-market-store.onrender.com` |

   Optional: `ROY_CHAT_ID` (default Roy ka id), `POLL_SECONDS` (default 10),
   `STATE_FILE` (default `relay-state.json`),
   `OSINT_OTP_RELAY_SECRET` (Rishu OSINT website ke admin OTP ke liye alag
   secret; website par wahi value `OTP_RELAY_SECRET` naam se. Set ho to
   `POST /osint/admin-otp` sirf 6-digit OTP lekar @panalrishubot se Roy ke
   private DM mein "🔎 Rishu OSINT — Admin Login OTP: …" bhejta hai — kisi
   channel mein kabhi nahi. Set na ho to ye route band rehta hai.
   Wahi secret `POST /osint/backup` par bhi chalta hai: website encrypted
   backup file bhejti hai, relay use @panalrishubot se Roy ke **private
   storage channel** (`STORAGE_CHANNEL_ID` env; dono bot wahan admin,
   post+pin rights) mein bhej kar PIN karta hai aur channel ke pinned
   index message mein latest backup likh deta hai — caption fixed hai
   (website URL + date), caller chat_id/caption nahi chun sakta, filename
   pattern bandha hai. Channel set na ho to purana DM wala tareeka;
   purana DM pin fallback ke roop mein chhua nahi jata. `GET
   /osint/backup/latest` pehle channel index se, na mile to DM pin se
   file wapas deta hai.
   Wahi secret `POST /osint/topup-bill` par bhi chalta hai: Rishu OSINT
   website wallet top-up (user, amount, UTR) bhejti hai, relay OTT MARKET
   jaisa bill @Ottmarketorderbot se sirf Roy ke DM mein Approve/Reject
   button ke saath bhejta hai (top-up id se dedupe). Roy button dabaye to
   Store backup: `ADMIN_OTP_RELAY_SECRET` se `POST /store/backup` par
   store encrypted db backup bhejta hai; relay use @Ottmarketorderbot se
   usi private storage channel mein bhej kar PIN + index update karta
   hai, purana channel backup message delete ho jata hai (DM pin
   fallback chhua nahi jata). `GET /store/backup/latest` (wahi secret)
   pehle channel index se, na mile to DM pin se file wapas deta hai
   taaki store redeploy ke baad auto-restore kar sake. Seed/khali
   backup reject hota hai. Channel private rakho, dono bot admin rakho,
   pinned index/backup ka pin mat hatao.
   decision secret ke saath website ke `POST /relay/topup-decide` par
   wapas jata hai aur bill message update ho jata hai; sirf Roy ka button
   chalta hai. Optional `OSINT_URL` (default Railway wala OSINT URL).)
3. Deploy karo. Log mein `ott relay started` aana chahiye.
4. **Sleep rokne ke liye:** cron-job.org par is service ke URL
   (`https://<service>.onrender.com/healthz`) par har 5 minute ka ping lagao,
   jaise website aur news bot par laga hai.
5. Test karo: admin panel login karke OTP dekho, ek test order karke bill
   dekho, admin bot par `/help` bhejo.
6. **Sab theek chal jaye tabhi** Muse ke system wala purana local relay band
   karo. Dono ek saath chalenge to Telegram `getUpdates` par takraav hoga
   (409 conflict) aur command/message atak sakte hain. Ek samay par sirf
   **ek** relay chalana hai.

## Dhyaan dene wali baatein

- Render free par file system asthaayi hai: redeploy/restart par
  `relay-state.json` reset ho sakti hai. Usse purane bill par reply aur
  customer mapping bhool sakta hai, aur pehli baar purane Telegram update
  ignore honge (ye jaan-bujh kar hai, taaki purane command dobara na chalein).
  Naye order/OTP par koi asar nahi padta.
- Dono bot par **webhook kabhi set mat karna** — relay `getUpdates` polling
  use karta hai, webhook hoga to polling band ho jayegi.
- Store website par `TELEGRAM_BOT_TOKEN` + `ADMIN_TELEGRAM_CHAT_ID` dono set
  karne se website direct mode mein chali jayegi aur ye relay kaam nahi
  karega. Payment bot lagate samay pehle Muse se poochh lena.

## Test

```
python3 test_relay.py
```

30 stub test hain — koi asal Telegram ya store call nahi hota.
