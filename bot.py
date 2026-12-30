#!/usr/bin/env python3
"""Rishu Download bot for Render. Set BOT_TOKEN env var in Render dashboard."""
import json, os, re, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request, uuid, xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ["BOT_TOKEN"]
BASE = f"https://api.telegram.org/bot{TOKEN}"
URL_RE = re.compile(r"https?://[^\s]+")

def api(method, params=None, timeout=60):
    req = urllib.request.Request(f"{BASE}/{method}",
        data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def send_video(chat_id, path, caption=""):
    b = uuid.uuid4().hex
    data = open(path, "rb").read()
    def field(n, v):
        return f'--{b}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode()
    body = field("chat_id", str(chat_id)) + field("caption", caption[:1000])
    body += field("supports_streaming", "true")
    body += (f'--{b}\r\nContent-Disposition: form-data; name="video"; '
             f'filename="video.mp4"\r\nContent-Type: video/mp4\r\n\r\n').encode()
    body += data + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"{BASE}/sendVideo", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)

def handle(msg):
    chat_id = msg["chat"]["id"]
    text = msg.get("text", "")
    m = URL_RE.search(text)
    if text.startswith("/start") or not m:
        api("sendMessage", {"chat_id": chat_id, "text":
            "👋 Welcome to Rishu Download!\n\nBas video ka link bhejo "
            "(YouTube, Instagram, Facebook, X...) aur main video download karke bhej dunga. 🎬"})
        return
    api("sendMessage", {"chat_id": chat_id, "text": "⏳ Download ho raha hai, thoda ruko..."})
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "v.%(ext)s")
        cmd = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--max-filesize", "49M",
               "-f", "bv*[height<=720][filesize<45M][ext=mp4]+ba[ext=m4a]/bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv*[height<=480][ext=mp4]+ba[ext=m4a]/b[height<=480]/bv*+ba/b",
               "--merge-output-format", "mp4", "-o", out, m.group(0)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        files = [os.path.join(td, f) for f in os.listdir(td) if not f.endswith(".part")]
        if p.returncode != 0 or not files:
            api("sendMessage", {"chat_id": chat_id, "text":
                "❌ Ye link download nahi ho paya. Video bada/private ho sakta hai."})
            return
        try:
            send_video(chat_id, max(files, key=os.path.getsize),
                       caption="✅ Downloaded by @Rishudownloadbot")
        except Exception:
            api("sendMessage", {"chat_id": chat_id, "text": "❌ Video bhejne mein dikkat aayi."})


OWNER_ID = 7756901807
NEWS_QUERIES = ["OTT offer India Netflix Prime Hotstar discount",
                "OTT subscription offer India new plan",
                "JioHotstar Netflix Prime Video offer India"]
seen_news = set()

def fetch_news():
    items = []
    for q in NEWS_QUERIES:
        url = "https://news.google.com/rss/search?q=" + urllib.parse.quote(q) + "&hl=en-IN&gl=IN&ceid=IN:en"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                if title and link and link not in seen_news:
                    items.append((title, link))
        except Exception as e:
            print("news fetch error", e, flush=True)
    return items

def news_loop():
    # first pass: mark existing as seen, send only fresh ones after
    for _, link in fetch_news():
        seen_news.add(link)
    print("news watcher started, seen", len(seen_news), flush=True)
    while True:
        time.sleep(300)
        try:
            for title, link in fetch_news()[:5]:
                seen_news.add(link)
                api("sendMessage", {"chat_id": OWNER_ID, "text":
                    f"🔥 Naya OTT Offer/News!\n\n{title}\n\n{link}"})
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
                    threading.Thread(target=lambda m=msg: _safe(m), daemon=True).start()
        except Exception as e:
            print("poll error", e, flush=True); time.sleep(5)

def _safe(msg):
    try: handle(msg)
    except Exception as e: print("handle error", e, flush=True)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass

if __name__ == "__main__":
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=news_loop, daemon=True).start()
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever()
