#!/usr/bin/env python3
"""OTT news bot for Render. Set BOT_TOKEN env var."""
import json, os, re, threading, time, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ["BOT_TOKEN"]
BASE = f"https://api.telegram.org/bot{TOKEN}"
OWNER_ID = 7756901807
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

def api(method, params=None, timeout=60):
    req = urllib.request.Request(f"{BASE}/{method}",
        data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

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
                api("sendMessage", {"chat_id": OWNER_ID, "text": text, "parse_mode": "Markdown", "disable_web_page_preview": True})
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
                    api("sendMessage", {"chat_id": msg["chat"]["id"], "text":
                        "👋 Main OTT news bot hoon. Naya OTT offer aate hi main owner ko bhej deta hoon. 🔥"})
        except Exception as e:
            print("poll error", e, flush=True); time.sleep(5)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"news-only")
    def log_message(self, *a): pass

if __name__ == "__main__":
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=news_loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever()
