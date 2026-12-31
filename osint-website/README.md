# Rishu OSINT

Public information lookup service with a prepaid wallet. Python stdlib only
(+ psycopg2 when `DATABASE_URL` is set).

## Structure

- Dark navy header / hero / footer, pale background, white rounded cards,
  blue buttons, green price pills, stats chips, hamburger drawer
  (Home, Services Directory, Lookup History, Wallet, Sign In, Get Started,
  Telegram/Instagram links)
- Hero: Register & Get ₹10 Bonus + View Services, stats chips
- Service Directory: 6 category cards → tool cards with per-lookup price pill,
  back button, "Sign In to Run" for guests
- How It Works (3 steps) + auto-refund banner, FAQ accordion (billing/refund),
  footer with quick links, categories, legal and support

## Wallet model

- ₹10 welcome bonus on signup (existing accounts get it once on upgrade)
- Per-lookup price per tool, set by admin in `/admin`; balance is deducted
  when a lookup runs
- Automatic full refund if the lookup fails or finds no result
- Lookup history + wallet transactions for every user
- UPI top-up is **manual / admin-approved** (no payment gateway yet): user
  pays to the admin's UPI ID, submits amount + UTR on the Wallet page, admin
  verifies and approves/rejects in `/admin`
- Top-up submit hote hi OTT MARKET jaisa bill ott-relay ke through
  @Ottmarketorderbot se Roy ke private DM mein jata hai (website naam
  Rishu OSINT, user naam/email, amount, UTR, IST time) Approve/Reject
  button ke saath. Button dabne par relay secret ke saath
  `POST /relay/topup-decide` chalta hai aur wallet credit hota hai.
  Admin panel wala approve bhi chalta hai; dono ek hi pending-check use
  karte hain, isliye double-approve/double-credit nahi hota. Bill na
  jaye to scheduler har minute dobara bhejta hai (relay id se dedupe).
- Admin can add/remove wallet money for any user with a reason

## Tools (safe public data only)

6 categories, 15 tools: DNS, WHOIS (RDAP), SSL, HTTP headers, IP info,
reverse DNS, MAC vendor, IFSC, card BIN (first 6–8 digits only), PIN code,
country info, username check, GitHub profile, GSTIN format/checksum
validator, email domain/MX check. No personal-data tools.

## Admin (`/admin`)

Separate login (env `ADMIN_USER` / `ADMIN_PASSWORD`) + Telegram OTP second
step: password sahi hone par 6-digit OTP (5 minute valid, 3 galat try par
khatam) ott-relay service ke through @panalrishubot se Roy ke private DM
mein jata hai ("🔎 Rishu OSINT — Admin Login OTP: …"), kisi channel mein
nahi. Iske liye yahan env `OTP_RELAY_SECRET` (relay par wahi value
`OSINT_OTP_RELAY_SECRET` naam se) set hona chahiye; optional
`OTP_RELAY_URL` (default `https://ott-relay.onrender.com`). Secret set na
ho to purana password-only login chalta hai taaki admin lock na ho.
Galat password par OTP nahi jata; login try rate-limited hain.
Panel mein: pending top-up
approvals, users + wallet adjust, tool price and on/off, recent lookups,
site settings (name, tagline, welcome bonus, UPI ID, support, Telegram,
Instagram), and **Connect an API** — add an API URL with `{input}`, a price
and its key; it becomes a new tool. Keys stay server-side and are masked.

## Run

```bash
ADMIN_USER=admin ADMIN_PASSWORD='your-password' SECRET_KEY='random' PORT=10000 python3 app.py
```

Data is stored in Postgres when `DATABASE_URL` is set (permanent, survives
redeploys), otherwise in `data.json` next to `app.py`. Existing users and
admin login are preserved across upgrades; new fields are added in place.

## Database: Railway Postgres now, Supabase-ready

The site reads a single `DATABASE_URL` env var and works with any Postgres:

- **Now:** Railway Postgres (`osint-postgres` service) — permanent, live.
- **Switch to Supabase anytime:** create a free project at supabase.com,
  copy its Postgres connection string (Project Settings → Database →
  Connection string, "Transaction pooler" URI), and paste it as
  `DATABASE_URL` in the Railway `rishu-osint` service Variables. Redeploy
  happens automatically; the `app_state` table is created on first use and
  SSL (`sslmode=require`) is added automatically if missing. Never paste
  the connection string in chat — only in Railway Variables.
- Note: switching starts with an empty database on Supabase (new signups,
  ₹10 bonus). Existing Railway data does not copy itself over.

## Encrypted backup + Remember me

- Roz subah **3:00 AM IST** (service late uthe to catch-up, din mein ek
  auto backup) poora data — users, wallet, lookups/history, settings,
  connected APIs — **encrypted** file (`rishu-osint-backup-YYYYMMDD-HHMM-IST.enc.json`)
  bankar ott-relay ke through @panalrishubot se Roy ke **private storage
  channel** mein jata hai, kisi public channel/group mein nahi. Caption/file par website URL aur
  date saaf likha hota hai. API keys sirf encrypted hisse mein hain.
- Encryption: ChaCha20 + HMAC-SHA256, key sirf Railway env `BACKUP_KEY`
  mein hai (code/chat mein kabhi nahi). Relay ko bhejne ke liye wahi
  `OTP_RELAY_SECRET` chalta hai jo admin OTP ke liye hai.
- Admin panel → **Backup & Restore**: "Backup now" button kabhi bhi, aur
  restore ke liye Telegram se file download karke upload + `RESTORE`
  likho. Restore se pehle current data ka backup bhi storage channel mein jata hai.
- **Remember me**: login/signup par checkbox (default on) — 90 din ki
  HttpOnly secure cookie, dobara aane par automatic login. Bina remember
  ke 1 din. Logout par cookie khatm. Admin session hamesha 7 din + OTP.
- **Auto-restore**: latest achha backup Roy ke private storage channel
  mein pin rehta hai (Railway ke bahar; purana DM pin fallback hai).
  Database khali/naya mile (koi user/API nahi) to
  website khud relay se secret ke saath pinned encrypted backup lekar
  restore kar leti hai — kisi ko kuch nahi karna. Khali DB ka auto backup
  kabhi nahi jata, taaki achha pinned backup dab na jaye.

## Google login

- Login/signup pages show **Continue with Google** on top; email + password
  stays below as backup and keeps working for old accounts.
- New Google sign-up gets the same ₹10 welcome bonus. If the Google email
  matches an existing account, that account is linked (wallet and password
  unchanged, no second bonus).
- One-time setup by Roy (free, his own Google account): Google Cloud
  Console → Credentials → Create Credentials → OAuth client ID → Web
  application, with Authorized redirect URI
  `https://rishu-osint-production-8a61757e.up.railway.app/auth/google/callback`.
  Paste the Client ID + Client secret in `/admin` → **Google login**
  (secret stored server-side, masked, never shown again), or set Railway
  env `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`. It works immediately,
  no redeploy. Until then the button says Google login is being set up.

## Gmail OTP login (same system as the OTT MARKET store)

- Login/signup pages show **Gmail OTP** first: the user enters a Gmail
  address, a 6-digit OTP is emailed to that Gmail, and sign-in happens
  only after the correct OTP. New user = account + ₹10 welcome bonus
  (once). Existing user with the same Gmail (dots/+tag variants count as
  the same account) logs into the same wallet — no double bonus.
  Email + password stays as backup; Google button is unchanged.
  Remember-me (90-day cookie) works with OTP login too.
- Fake/temp mail is blocked: only `@gmail.com` / `@googlemail.com`, a
  disposable-domain blocklist, OTP expires in 5 minutes, only its HMAC
  hash is stored, 5 wrong tries close the OTP, 60-second resend gap,
  per-IP/per-email rate limits, and a honeypot + fast-form bot check.
- One-time setup by Roy: `/admin` → **📧 Email OTP (Gmail sign-in)** —
  pick the provider (Brevo / Resend / SendGrid / SMTP), paste the API
  key, fill the sender email (a verified sender in that provider) and
  sender name, then Save. The key is stored encrypted in the DB and
  shown only masked; it must never be shared in chat. Env fallback:
  `EMAIL_PROVIDER`, `EMAIL_API_KEY`, `EMAIL_FROM` (plus `SMTP_*`).
  Status shows **Ready** / **Not set**; saving turns OTP on immediately,
  no redeploy. Until the key is set, the OTP button says email sign-in
  is being set up and email + password login keeps working.
