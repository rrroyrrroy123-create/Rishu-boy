#!/usr/bin/env python3
"""RISHU NEWS bot for Render. Set BOT_TOKEN env var (token sirf env se aata hai).

Jo bhi bot par /start bhejega wo subscriber ban jayega aur use OTT offers +
India + world news broadcast hogi. /stop se subscription band. Owner
(OWNER_ID) hamesha default subscriber rehta hai.
"""
import json, os, re, threading, time, urllib.error, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ.get("BOT_TOKEN", "")
BASE = f"https://api.telegram.org/bot{TOKEN}"
OWNER_ID = 7756901807
# Subscriber list bot.py ke saath wali file mein save hoti hai taaki restart par
# na ude. Render free par redeploy/restart par file ud sakti hai - isliye file
# na mile ya kharab ho to khali list (+ owner) se shuru hote hain, crash nahi.
SUBSCRIBERS_FILE = os.environ.get(
    "SUBSCRIBERS_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "subscribers.json"))
NEWS_QUERIES = ["OTT offer India Netflix Prime Hotstar discount",
                "OTT subscription offer India new plan",
                "JioHotstar Netflix Prime Video offer India"]
# Bharat ke bade news channels/sources - Google News Hindi + English
NEWS_FEEDS = [
 "https://news.google.com/rss?hl=hi&gl=IN&ceid=IN:hi",
 "https://news.google.com/rss/search?q=Dainik+Bhaskar+OR+Aaj+Tak+OR+ABP+News+OR+NDTV+India&hl=hi&gl=IN&ceid=IN:hi",
 "https://news.google.com/rss/search?q=India+breaking+news&hl=en-IN&gl=IN&ceid=IN:en",
 # Poori duniya ki khabar
 "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en",
 "https://news.google.com/rss/search?q=world+breaking+news&hl=en-US&gl=US&ceid=US:en",
 "https://news.google.com/rss/search?q=BBC+OR+Reuters+OR+Al+Jazeera+world+news&hl=en-US&gl=US&ceid=US:en",
]
seen = set()

# --- Subscriber system -------------------------------------------------------
_lock = threading.RLock()
subscribers = set()


def load_subscribers():
    """File se subscriber list load karo. File na mile/kharab ho to khali list.
    Owner hamesha list mein rehta hai, chahe file ud gayi ho."""
    loaded = set()
    try:
        with open(SUBSCRIBERS_FILE) as f:
            data = json.load(f)
        if isinstance(data, dict):
            data = data.get("subscribers", [])
        for chat_id in data:
            try:
                loaded.add(int(chat_id))
            except (TypeError, ValueError):
                pass
    except Exception as e:
        print("subscribers load: file nahi mili/kharab hai, khali list se shuru:", e, flush=True)
    loaded.add(OWNER_ID)
    with _lock:
        subscribers.clear()
        subscribers.update(loaded)
    return set(loaded)


def save_subscribers():
    """List file mein save karo (atomic write). Save fail ho to crash nahi -
    in-memory list se kaam chalta rahega."""
    with _lock:
        data = sorted(subscribers)
    try:
        tmp = SUBSCRIBERS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, SUBSCRIBERS_FILE)
    except Exception as e:
        print("subscribers save error:", e, flush=True)


def add_subscriber(chat_id):
    """Subscriber jodo. Naya juda to True, pehle se tha to False."""
    with _lock:
        if chat_id in subscribers:
            return False
        subscribers.add(chat_id)
    save_subscribers()
    return True


def remove_subscriber(chat_id):
    """Subscriber hatao. Owner kabhi nahi hatta (hamesha default subscriber).
    Hata to True, list mein tha hi nahi (ya owner hai) to False."""
    if chat_id == OWNER_ID:
        return False
    with _lock:
        if chat_id not in subscribers:
            return False
        subscribers.discard(chat_id)
    save_subscribers()
    return True


# --- Telegram API ------------------------------------------------------------
def api(method, params=None, timeout=60):
    req = urllib.request.Request(f"{BASE}/{method}",
        data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        # Telegram error body JSON hota hai: error_code, description,
        # aur 429 par parameters.retry_after. Use dict bana kar lautao taaki
        # caller 403 (blocked) / 429 (rate limit) sambhal sake.
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"ok": False, "error_code": e.code, "description": str(e)}


def send_message(chat_id, text, parse_mode=None, sleep=time.sleep, buttons=None):
    """Ek chat ko message bhejo.
    Return: "ok" / "blocked" (403) / "error".
    429 aaye to retry_after wait karke ek baar retry."""
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        params["parse_mode"] = parse_mode
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    for attempt in (1, 2):
        try:
            r = api("sendMessage", params)
        except Exception as e:
            print("send error", chat_id, e, flush=True)
            return "error"
        if r.get("ok"):
            return "ok"
        code = r.get("error_code")
        if code == 429 and attempt == 1:
            wait = (r.get("parameters") or {}).get("retry_after", 1)
            print("rate limit 429, retry_after", wait, flush=True)
            sleep(wait)
            continue
        if code == 403:
            return "blocked"
        print("send failed", chat_id, r.get("description"), flush=True)
        return "error"
    return "error"


def broadcast(text, delay=0.07, sleep=time.sleep):
    """News saare subscribers ko bhejo (owner samet).
    Ek ko fail ho to baaki nahi rukte; blocked (403) wala list se hat jata hai.
    Har message ke beech chhota gap taaki Telegram rate limit na lage.
    Return: (kitno ko gaya, kitne blocked hate)."""
    with _lock:
        targets = sorted(subscribers)
    if OWNER_ID not in targets:
        targets.append(OWNER_ID)
    sent, blocked = 0, 0
    for i, chat_id in enumerate(targets):
        if i:
            sleep(delay)
        result = send_message(chat_id, text, parse_mode="Markdown", sleep=sleep)
        if result == "ok":
            sent += 1
        elif result == "blocked" and remove_subscriber(chat_id):
            blocked += 1
            print("blocked subscriber hataya:", chat_id, flush=True)
    print(f"broadcast: {sent}/{len(targets)} ko gaya, {blocked} blocked hate", flush=True)
    return sent, blocked


# --- Commands ----------------------------------------------------------------
WELCOME = ("🗞️ *RISHU NEWS mein swagat hai!* 👑\n"
           "━━━━━━━━━━━━━━━\n\n"
           "✅ Aap subscribe ho gaye hain. Ab aapko milegi:\n"
           "🔥 OTT offers (Netflix, Prime, Hotstar...)\n"
           "🇮🇳 India ki taaza khabar\n"
           "🌍 Duniya bhar ki khabar\n\n"
           "Har nayi khabar seedha yahin aayegi.\n\n"
           "👇 Hamare saath judiye, sabse saste OTT plans ke liye:\n"
           "Band karne ke liye /stop bhejein.\n\n"
           "━━━━━━━━━━━━━━━\n"
           "👑 *RISHU NEWS* 👑")


JOIN_BUTTONS = [
    [{"text": "🛒 OTT MARKET Channel Join Karo", "url": "https://t.me/rishudark"}],
    [{"text": "🌐 OTT Store — Saste Plans Dekho", "url": "https://ott-market-store.onrender.com"}],
    [{"text": "✈️ Order Bot", "url": "https://t.me/Ottmarketorderbot"}],
]


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    cmd = text.split()[0].split("@")[0].lower() if text else ""
    if cmd == "/start":
        add_subscriber(chat_id)
        send_message(chat_id, WELCOME, parse_mode="Markdown", buttons=JOIN_BUTTONS)
    elif cmd == "/stop":
        if chat_id == OWNER_ID:
            send_message(chat_id, "👑 Aap RISHU NEWS ke owner hain, isliye aapko news hamesha aati rahegi.")
        elif remove_subscriber(chat_id):
            send_message(chat_id, "🛑 Subscription band ho gayi. Ab aapko RISHU NEWS nahi aayegi.\nDobara shuru karne ke liye /start bhejein.")
        else:
            send_message(chat_id, "Aap pehle se subscribed nahi hain. Shuru karne ke liye /start bhejein.")
    elif cmd == "/subscribers":
        # Sirf owner ke liye; baaki logo ko ye command kaam nahi karti.
        if chat_id == OWNER_ID:
            with _lock:
                count = len(subscribers)
            send_message(chat_id, f"👑 RISHU NEWS ke kul subscribers: *{count}*", parse_mode="Markdown")
    else:
        send_message(chat_id,
            "👋 Main RISHU NEWS bot hoon. OTT offers + India + world news paane ke liye /start bhejein. 🔥\nBand karne ke liye /stop bhejein.")


def fetch_news():
    items = []
    urls = ["https://news.google.com/rss/search?q=" + urllib.parse.quote(q) + "&hl=en-IN&gl=IN&ceid=IN:en" for q in NEWS_QUERIES] + NEWS_FEEDS
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                desc = re.sub("<[^>]+>", "", it.findtext("description") or "").strip()
                if title and link and link not in seen:
                    items.append((title, link, desc))
        except Exception as e:
            print("news fetch error", e, flush=True)
    return items

def news_loop():
    for _, link, _ in fetch_news():
        seen.add(link)
    print("news watcher started", len(seen), flush=True)
    while True:
        time.sleep(300)
        try:
            fresh, keys = [], set()
            for title, link, desc in fetch_news():
                key = " ".join(sorted(set(title.lower().split("-")[0].split()))[:6])
                if key in keys: continue
                keys.add(key); seen.add(link); fresh.append((title, desc))
                if len(fresh) >= 5: break
            if fresh:
                lines = ["🗞️ *AAJ KI TAAZA KHABAR*", "━━━━━━━━━━━━━━━"]
                for i,(t,d) in enumerate(fresh,1):
                    head, _, src = t.rpartition(" - ")
                    lines.append(f"\n*{i}. {head or t}*")
                    if src: lines.append(f"_{src}_")
                    if d and d.lower() not in t.lower(): lines.append(d[:300])
                lines += ["\n━━━━━━━━━━━━━━━","👑 *RISHU NEWS* 👑","_@Rishuboylofy_"]
                text = "\n".join(lines)
                broadcast(text)
        except Exception as e:
            print("news loop error", e, flush=True)

def poll():
    offset = 0
    while True:
        try:
            r = api("getUpdates", {"offset": offset, "timeout": 25}, timeout=40)
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                msg = u.get("message")
                if msg:
                    handle_message(msg)
                # Koi bot ko block/remove kare to use list se hata do
                # (broadcast par 403 se bhi hat jata hai, ye turant wala hai).
                mcm = u.get("my_chat_member")
                if mcm and (mcm.get("new_chat_member") or {}).get("status") in ("kicked", "left"):
                    remove_subscriber(mcm["chat"]["id"])
        except Exception as e:
            print("poll error", e, flush=True); time.sleep(5)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"news-only")
    def log_message(self, *a): pass

if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("BOT_TOKEN env var set nahi hai - Render par BOT_TOKEN set karo.")
    load_subscribers()
    print("subscribers loaded:", len(subscribers), flush=True)
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=news_loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever()
