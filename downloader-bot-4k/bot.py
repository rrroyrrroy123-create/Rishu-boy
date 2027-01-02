import os
import re
import json
import base64
import time
import asyncio
import logging
import tempfile
import threading
import secrets
import string
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.parse
import urllib.request
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
import yt_dlp

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent / "config.json"
config = {}
if CONFIG_PATH.exists():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)

# Private bot: sirf Roy ko reply, baki sab bina jawab ignore
OWNER_ID = 7756901807

API_ID = config.get("api_id") or os.getenv("API_ID")
API_HASH = config.get("api_hash") or os.getenv("API_HASH")
BOT_TOKEN = config.get("bot_token") or os.getenv("BOT_TOKEN")

# --- Health + DJ Boy server (free hosting ke liye) ---
BOT_READY = False

# Retro FM: live viewers + chat + song search + AI (sab memory me, free hosting)
_RETRO_LOCK = threading.RLock()
_RETRO_VIEWERS: dict[str, float] = {}
_RETRO_CHAT: list[dict] = []
_RETRO_CHAT_SEQ = 0
_RETRO_CHAT_RATE: dict[str, float] = {}
_RETRO_SEARCH_CACHE: dict[str, tuple[float, list]] = {}
# Custom Room: ek host gaana chalaye, sabke phone me wahi gaana sync play ho
_RETRO_ROOMS: dict[str, dict] = {}

def _room_public(room: dict) -> dict:
    now=time.time()
    members={k:v for k,v in room["members"].items() if now-v["t"]<25}
    room["members"]=members
    if room["host"] not in members and members:
        room["host"]=next(iter(members))
    pos=room.get("pos",0)
    if room.get("playing") and room.get("started_at"):
        pos=pos+(now-room["started_at"])
    return {"code":room["code"],"name":room.get("name") or "DJ Boy Room","host":room["host"],"members":len(members),
      "names":[v.get("name","Guest") for v in members.values()][:20],
      "video_id":room.get("video_id",""),"title":room.get("title",""),
      "playing":bool(room.get("playing")),"pos":round(pos,1),
      "queue":room.get("queue",[]),"ai":bool(room.get("ai",True)),
      "mood":room.get("mood",""),"seq":room.get("seq",0)}

def _room_get(code: str):
    code=re.sub(r"[^A-Z0-9]","",(code or "").upper())[:8]
    room=_RETRO_ROOMS.get(code)
    if room and time.time()-room.get("updated",0)>6*3600:
        _RETRO_ROOMS.pop(code,None); return None
    return room


_MOOD_QUERIES = [
    (("sad", "dard", "udaas", "rona", "broken"), "sad old bollywood songs hindi kishore kumar"),
    (("romantic", "love", "pyaar", "pyar"), "90s romantic bollywood hits songs"),
    (("punjabi", "party", "dance", "bhangra"), "latest punjabi party songs"),
    (("lofi", "lo-fi", "chill", "relax", "neend", "sleep"), "bollywood lofi mashup chill songs"),
    (("salon", "retro", "purane", "old", "golden"), "retro hindi old songs audio salon"),
    (("bhajan", "devotional", "aarti"), "hindi bhajan devotional songs"),
    (("workout", "gym", "energy"), "bollywood workout energy songs"),
]


def _retro_live_count(viewer_id: str = "") -> int:
    now = time.time()
    with _RETRO_LOCK:
        if viewer_id:
            _RETRO_VIEWERS[viewer_id[:64]] = now
        stale = [k for k, v in _RETRO_VIEWERS.items() if now - v > 35]
        for k in stale:
            _RETRO_VIEWERS.pop(k, None)
        if len(_RETRO_VIEWERS) > 5000:
            _RETRO_VIEWERS.clear()
        return max(1, len(_RETRO_VIEWERS))


def _youtube_search(query: str, limit: int = 8) -> list[dict]:
    """Bina API key YouTube search: pehle results page, fail ho to yt-dlp."""
    query = (query or "").strip()[:120]
    if not query:
        return []
    now = time.time()
    with _RETRO_LOCK:
        hit = _RETRO_SEARCH_CACHE.get(query.lower())
        if hit and now - hit[0] < 600:
            return hit[1]
    results: list[dict] = []
    try:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        })
        page = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
        seen = set()
        for vid, title in re.findall(
            r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"',
            page,
        ):
            if vid in seen:
                continue
            seen.add(vid)
            try:
                title = json.loads(f'"{title}"')
            except Exception:
                pass
            results.append({"id": vid, "title": title[:120]})
            if len(results) >= limit:
                break
    except Exception as e:
        logger.warning("retro search page fail: %s", e)
    if not results:
        try:
            opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
            for e in (info or {}).get("entries", []) or []:
                if e and e.get("id"):
                    results.append({"id": e["id"], "title": (e.get("title") or "Song")[:120]})
        except Exception as e:
            logger.warning("retro ytsearch fail: %s", e)
    if results:
        with _RETRO_LOCK:
            if len(_RETRO_SEARCH_CACHE) > 200:
                _RETRO_SEARCH_CACHE.clear()
            _RETRO_SEARCH_CACHE[query.lower()] = (now, results)
    return results


def _gemini_song_query(prompt: str) -> tuple[str, str, str]:
    """Gemini chhota model (env GEMINI_API_KEY). Key na ho to mood fallback.
    Roy baad me dusra API env me dalega — code ready hai, key code me kabhi nahi."""
    prompt = (prompt or "").strip()[:200]
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    if key and prompt:
        model = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")
        body = json.dumps({"contents": [{"parts": [{"text":
            "User music mood/choice: " + prompt + "\n"
            "Sirf JSON do, kuch aur nahi: "
            '{"query":"best YouTube search query for songs of this type","reply":"ek chhoti Hindi line"}'
        }]}]}).encode()
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=body, method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=20).read())
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            m = re.search(r"\{.*\}", text, re.S)
            obj = json.loads(m.group(0)) if m else {}
            q = str(obj.get("query") or "").strip()[:120]
            if q:
                return q, str(obj.get("reply") or "AI ne tumhare type ke gaane dhund diye 🎶")[:200], "gemini"
        except Exception as e:
            logger.warning("retro gemini fail: %s", e)
    low = prompt.lower()
    for words, q in _MOOD_QUERIES:
        if any(w in low for w in words):
            return q, "Tumhare mood ke hisaab se gaane dhund diye 🎶", "smart"
    return (prompt + " songs") if prompt else "old bollywood songs", "Tumhari choice ke gaane dhund diye 🎶", "smart"


class HealthHandler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception:
            return {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)
        if path in ("/", "/retro", "/djboy"):
            retro = Path(__file__).parent / "retro.html"
            if retro.exists():
                body = retro.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if path == "/api/retro/live":
            return self._json({"live": _retro_live_count((qs.get("id") or [""])[0])})
        if path == "/api/retro/chat":
            try:
                since = int((qs.get("since") or ["0"])[0])
            except Exception:
                since = 0
            room_code = (qs.get("room") or [""])[0]
            with _RETRO_LOCK:
                if room_code:
                    room = _room_get(room_code)
                    if not room:
                        return self._json({"ok": False, "error": "Room nahi mila"}, 404)
                    msgs = [m for m in room.get("chat", []) if m["id"] > since][-50:]
                    return self._json({"messages": msgs, "live": _retro_live_count(),
                                       "room": room["code"], "room_name": room.get("name") or "DJ Boy Room"})
                msgs = [m for m in _RETRO_CHAT if m["id"] > since][-50:]
            return self._json({"messages": msgs, "live": _retro_live_count()})
        if path == "/api/retro/room":
            with _RETRO_LOCK:
                room=_room_get((qs.get("code") or [""])[0])
                if not room: return self._json({"ok":False,"error":"Room nahi mila"},404)
                vid=(qs.get("id") or [""])[0][:64]
                if vid: room["members"][vid]={"t":time.time(),"name":re.sub(r"[<>]","",(qs.get("name") or ["Guest"])[0])[:24] or "Guest"}
                return self._json({"ok":True,"room":_room_public(room),"live":_retro_live_count(vid)})
        if path == "/api/retro/search":
            q = (qs.get("q") or [""])[0]
            return self._json({"query": q, "results": _youtube_search(q)})
        body = b"ok bot-ready" if BOT_READY else b"ok waiting-for-env"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global _RETRO_CHAT_SEQ
        path = urllib.parse.urlparse(self.path).path.rstrip("/") or "/"
        data = self._body()
        if path == "/api/retro/chat":
            name = re.sub(r"[<>]", "", str(data.get("name") or "Guest"))[:24].strip() or "Guest"
            text = re.sub(r"[<>]", "", str(data.get("text") or ""))[:240].strip()
            vid = str(data.get("id") or self.client_address[0])[:64]
            if not text:
                return self._json({"ok": False}, 400)
            now = time.time()
            room_code = str(data.get("room") or "")
            with _RETRO_LOCK:
                if now - _RETRO_CHAT_RATE.get(vid, 0) < 1.5:
                    return self._json({"ok": False, "error": "slow"}, 429)
                _RETRO_CHAT_RATE[vid] = now
                if len(_RETRO_CHAT_RATE) > 5000:
                    _RETRO_CHAT_RATE.clear()
                msg = {"id": 0, "name": name, "text": text, "t": int(now)}
                if room_code:
                    room = _room_get(room_code)
                    if not room:
                        return self._json({"ok": False, "error": "Room nahi mila"}, 404)
                    if vid not in room["members"]:
                        return self._json({"ok": False, "error": "Pehle room join karo"}, 403)
                    room["chat_seq"] = room.get("chat_seq", 0) + 1
                    msg["id"] = room["chat_seq"]
                    room.setdefault("chat", []).append(msg)
                    del room["chat"][:-100]
                    room["updated"] = now
                else:
                    _RETRO_CHAT_SEQ += 1
                    msg["id"] = _RETRO_CHAT_SEQ
                    _RETRO_CHAT.append(msg)
                    del _RETRO_CHAT[:-100]
            return self._json({"ok": True, "live": _retro_live_count(vid)})
        if path == "/api/retro/room":
            action=str(data.get("action") or "")
            vid=str(data.get("id") or self.client_address[0])[:64]
            name=re.sub(r"[<>]","",str(data.get("name") or "Guest"))[:24].strip() or "Guest"
            now=time.time()
            with _RETRO_LOCK:
                if action=="create":
                    if len(_RETRO_ROOMS)>200: _RETRO_ROOMS.clear()
                    code="".join(secrets.choice(string.ascii_uppercase+string.digits) for _ in range(5))
                    while code in _RETRO_ROOMS: code="".join(secrets.choice(string.ascii_uppercase+string.digits) for _ in range(5))
                    rname=re.sub(r"[<>]","",str(data.get("room_name") or ""))[:40].strip() or (name+" ka DJ Boy Room")
                    room={"code":code,"name":rname,"host":vid,"members":{vid:{"t":now,"name":name}},
                      "video_id":"","title":"","playing":False,"pos":0,"started_at":0,
                      "queue":[],"ai":True,"mood":"","seq":1,"updated":now,"chat":[],"chat_seq":0}
                    _RETRO_ROOMS[code]=room
                    return self._json({"ok":True,"room":_room_public(room)})
                room=_room_get(str(data.get("code") or ""))
                if not room: return self._json({"ok":False,"error":"Room nahi mila, code check karo"},404)
                room["members"][vid]={"t":now,"name":name}; room["updated"]=now
                if action=="join":
                    return self._json({"ok":True,"room":_room_public(room)})
                if action=="leave":
                    room["members"].pop(vid,None)
                    return self._json({"ok":True,"room":_room_public(room)})
                # Sirf host control kare; host gayab ho to _room_public naya host bana deta hai
                _room_public(room)
                if vid!=room["host"]:
                    return self._json({"ok":False,"error":"Sirf room banane wala gaana badal sakta hai","room":_room_public(room)},403)
                if action=="rename":
                    rname=re.sub(r"[<>]","",str(data.get("room_name") or ""))[:40].strip()
                    if not rname:
                        return self._json({"ok":False,"error":"Room ka naam likho","room":_room_public(room)},400)
                    room["name"]=rname; room["seq"]+=1
                elif action=="play":
                    room["video_id"]=re.sub(r"[^\w-]","",str(data.get("video_id") or ""))[:20]
                    room["title"]=str(data.get("title") or "")[:140]
                    room["playing"]=True; room["pos"]=float(data.get("pos") or 0); room["started_at"]=now
                    if isinstance(data.get("queue"),list): room["queue"]=data["queue"][:20]
                    if data.get("mood") is not None: room["mood"]=str(data.get("mood"))[:120]
                    room["seq"]+=1
                elif action=="pause":
                    room["pos"]=float(data.get("pos") or room.get("pos",0)); room["playing"]=False; room["started_at"]=0; room["seq"]+=1
                elif action=="resume":
                    room["pos"]=float(data.get("pos") or room.get("pos",0)); room["playing"]=True; room["started_at"]=now; room["seq"]+=1
                elif action=="ai":
                    room["ai"]=bool(data.get("ai",True))
                    if data.get("mood") is not None: room["mood"]=str(data.get("mood"))[:120]
                    room["seq"]+=1
                return self._json({"ok":True,"room":_room_public(room)})
        if path == "/api/retro/ai":
            query, reply, mode = _gemini_song_query(str(data.get("prompt") or ""))
            return self._json({"query": query, "reply": reply, "ai": mode,
                                "results": _youtube_search(query)})
        return self._json({"ok": False}, 404)

    def log_message(self, *args):
        pass


def _retro_backup_loop():
    """Data zyada ho jaye to Telegram storage channel me snapshot backup.
    Sirf tab chalega jab DockHosting env me RETRO_BACKUP_CHAT_ID set ho aur
    is bot ko us private channel me admin kiya gaya ho. Admin/OTP bot
    (@panalrishubot) isme bilkul use/public nahi hota."""
    chat_id = os.getenv("RETRO_BACKUP_CHAT_ID", "").strip()
    if not chat_id or not BOT_TOKEN:
        return
    last = ""
    while True:
        time.sleep(600)
        try:
            with _RETRO_LOCK:
                snap = {"t": int(time.time()), "chat": _RETRO_CHAT[-100:],
                        "rooms": {c: {k: v for k, v in r.items() if k != "members"}
                                  for c, r in _RETRO_ROOMS.items()}}
            blob = json.dumps(snap, ensure_ascii=False)
            if blob == last or len(blob) < 200:
                continue
            boundary = "----retro" + secrets.token_hex(8)
            payload = (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\nDJ Boy data backup\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"retro-backup.json\"\r\n"
                f"Content-Type: application/json\r\n\r\n{blob}\r\n--{boundary}--\r\n"
            ).encode()
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument", data=payload, method="POST",
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
            urllib.request.urlopen(req, timeout=30).read()
            last = blob
            logger.info("retro backup Telegram storage me gaya")
        except Exception as e:
            logger.warning("retro backup fail: %s", e)


threading.Thread(target=_retro_backup_loop, daemon=True).start()


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()


threading.Thread(target=start_health_server, daemon=True).start()

if not API_ID or not API_HASH or not BOT_TOKEN:
    # Crash mat karo: hosting par env dalne ke baad restart se bot chalega.
    logger.warning(
        "ENV MISSING: API_ID, API_HASH, BOT_TOKEN hosting ke Environment me dalo, phir restart karo."
    )
    threading.Event().wait()

client = TelegramClient("bot_session", int(API_ID), API_HASH)

# Store pending URLs by message ID so callback buttons know which URL to download
PENDING_URLS: dict[tuple[int,int], str] = {}
# Per-user cookies (sirf memory me, disk par nahi). Download ke baad delete.
USER_COOKIES: dict[int, bytes] = {}
MAX_COOKIES_BYTES = 1024 * 1024
MAX_FILE_SIZE_MB = int(config.get("max_file_size_mb", 2000))  # Telegram MTProto bot limit is 2 GB


def _valid_netscape_cookies(data: bytes) -> bool:
    """Netscape cookies.txt format check. Content kabhi log nahi hota."""
    try:
        text = data.decode("utf-8")
    except Exception:
        return False
    good = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        # domain, flag, path, secure, expiry, name, value
        if len(parts) != 7 or "." not in parts[0] or not parts[5]:
            return False
        if parts[1] not in ("TRUE", "FALSE") or parts[3] not in ("TRUE", "FALSE"):
            return False
        if not parts[4].isdigit():
            return False
        good += 1
    return good > 0


def _cookies_file(output_dir: str, user_cookies: bytes | None = None):
    if user_cookies:
        path = os.path.join(output_dir, "cookies.txt")
        with open(path, "wb") as f:
            f.write(user_cookies)
        os.chmod(path, 0o600)
        return path
    raw = os.getenv("COOKIES_TXT") or ""
    b64 = os.getenv("COOKIES_B64") or os.getenv("YT_COOKIES_BASE64") or ""
    if b64 and not raw:
        try:
            raw = base64.b64decode(b64).decode("utf-8", "ignore")
        except Exception:
            raw = ""
    if not raw.strip():
        return None
    path = os.path.join(output_dir, "cookies.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(raw)
    return path


def _base_opts(url, quality, output_dir, user_cookies=None):
    is_audio = quality == "audio"
    if is_audio:
        fmt = "bestaudio[ext=m4a]/bestaudio/best"
    else:
        h = int(quality)
        fmt = (f"bv*[height<={h}]+ba/b[height<={h}]/"
               f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best")
    opts = {
        "format": fmt,
        "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "geo_bypass": True,
        "http_headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"},
        "js_runtimes": {"node": {}, "deno": {}},
    }
    # Browser impersonation (curl-cffi): bina cookies android_vr client
    # ke formats milne ke chance badh jate hain
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts["impersonate"] = ImpersonateTarget("chrome")
    except Exception:
        pass
    if is_audio:
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
    else:
        opts["merge_output_format"] = "mp4"
    ck = _cookies_file(output_dir, user_cookies)
    if ck:
        opts["cookiefile"] = ck
    ffmpeg_path = os.getenv("FFMPEG_PATH")
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path
    return opts


def download_media_sync(url: str, quality: str, output_dir: str, user_cookies: bytes | None = None) -> tuple[str, str, bool]:
    """Retry alag YouTube player clients se; Instagram/generic fallback format se."""
    is_audio = quality == "audio"
    is_yt = bool(re.search(r"(youtube\.com|youtu\.be)", url, re.I))
    # android_vr pehle: impersonation ke saath bina cookies formats mile (test 2027-01-01)
    # phir mweb/tv/web_safari: in par PO-token flow trigger hota hai (bgutil docs)
    clients = ["android_vr", "mweb", "tv", "web_safari", "web_creator", "tv_embedded", "web"] if is_yt else [None]
    po = os.getenv("YT_PO_TOKEN") or ""
    last_err = None
    for i, client_name in enumerate(clients):
        attempt_dir = os.path.join(output_dir, f"try{i}")
        os.makedirs(attempt_dir, exist_ok=True)
        opts = _base_opts(url, quality, attempt_dir, user_cookies)
        if client_name:
            yt_args = {"player_client": [client_name]}
            if po:
                yt_args["po_token"] = [po]
            opts["extractor_args"] = {"youtube": yt_args}
            # bgutil PO-token script (Docker me /opt/bgutil/server) — bina cookies try
            bgutil_home = os.getenv("BGUTIL_SERVER_HOME", "/opt/bgutil/server")
            if os.path.isdir(bgutil_home):
                opts["extractor_args"]["youtubepot-bgutilscript"] = {
                    "server_home": [bgutil_home]
                }
        if i == len(clients) - 1 and not is_audio:
            opts["format"] = "best/bv*+ba"  # last fallback: jo mile wahi
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info.get("_type") == "playlist" and info.get("entries"):
                    info = next(e for e in info["entries"] if e)
                filename = ydl.prepare_filename(info)
                base, _ = os.path.splitext(filename)
                for cand in ([f"{base}.mp3"] if is_audio else [f"{base}.mp4", f"{base}.mkv", f"{base}.webm"]):
                    if os.path.exists(cand):
                        filename = cand
                        break
                if not os.path.exists(filename):
                    files = [os.path.join(attempt_dir, f) for f in os.listdir(attempt_dir) if f != "cookies.txt"]
                    if not files:
                        raise RuntimeError("downloaded file not found")
                    filename = max(files, key=os.path.getsize)
                return filename, info.get("title", "Media"), is_audio
        except Exception as e:
            last_err = e
            logger.warning("Attempt %s (%s) fail: %s", i + 1, client_name, e)
            continue
    raise last_err or RuntimeError("download failed")


def friendly_error(e: Exception) -> str:
    m = str(e).lower()
    if "sign in to confirm" in m or "not a bot" in m:
        return "❌ YouTube ne server ko bot samajh kar roka hai. Apni cookies.txt file yahan bhejo, phir link bhej kar download karo. Cookies download ke baad delete ho jayegi."
    if "no video formats" in m:
        return "❌ Is link me video nahi mila. Ye photo/carousel post ho sakta hai, ya login chahiye. Public reel/video ka link bhejo."
    if "private" in m or "login" in m:
        return "❌ Ye private/login wala content hai, public link bhejo."
    if "unavailable" in m or "removed" in m:
        return "❌ Video available nahi hai (delete/region block ho sakta hai)."
    return "❌ Download nahi ho paya. Link public aur sahi hai check karke phir try karo, ya dusri quality chuno."


def quality_buttons():
    return [
        [Button.inline("🎬 4K / Best (2160p)", data=b"q:2160"),
         Button.inline("📺 1080p (Full HD)", data=b"q:1080")],
        [Button.inline("📱 720p (HD)", data=b"q:720"),
         Button.inline("🎵 Audio (MP3)", data=b"q:audio")],
    ]


@client.on(events.NewMessage(pattern=r"^/start$"))
async def start_handler(event: events.NewMessage.Event) -> None:
    if event.sender_id != OWNER_ID:
        return
    await event.respond(
        "नमस्ते! मुझे **YouTube, Instagram** या किसी भी सपोर्टेड प्लेटफॉर्म का लिंक भेजें।\n\n"
        "आप **4K (2160p), 1080p, 720p** या **MP3 ऑडियो** में **2 GB तक** की फाइल डाउनलोड कर सकते हैं।\n\n"
        "अगर YouTube login मांगे तो अपनी **cookies.txt** फाइल यहाँ भेजें, फिर लिंक भेजें। "
        "Cookies सिर्फ आपके download में लगेगी और download के बाद delete हो जाएगी।"
    )


@client.on(events.NewMessage(pattern=r"^/cookies$"))
async def cookies_help(event: events.NewMessage.Event) -> None:
    if event.sender_id != OWNER_ID:
        return
    await event.respond(
        "अपनी **cookies.txt** (Netscape format) फाइल यहाँ document के रूप में भेजें, फिर वीडियो लिंक भेजकर quality चुनें।\n"
        "Cookies सिर्फ आपके download में इस्तेमाल होगी, किसी और को नहीं दी जाएगी, और download के बाद delete हो जाएगी।\n"
        "⚠️ Cookies password जैसी होती है — अपनी cookies किसी और को कभी न भेजें।"
    )


@client.on(events.NewMessage(func=lambda e: bool(e.document)))
async def cookies_document(event: events.NewMessage.Event) -> None:
    if event.sender_id != OWNER_ID:
        return
    name = ""
    for attr in event.document.attributes:
        name = getattr(attr, "file_name", "") or name
    if not name.lower().endswith(".txt"):
        await event.respond("❌ सिर्फ **cookies.txt** फाइल भेजें।")
        return
    if event.document.size > MAX_COOKIES_BYTES:
        await event.respond("❌ फाइल बहुत बड़ी है, सही cookies.txt भेजें।")
        return
    data = await event.download_media(file=bytes)
    if not data or not _valid_netscape_cookies(data):
        await event.respond("❌ ये सही Netscape cookies.txt नहीं है। Cookie Editor से Export → Netscape करके भेजें।")
        return
    USER_COOKIES[event.sender_id] = data
    await event.respond(
        "✅ Cookies मिल गईं। अब वीडियो लिंक भेजें और quality चुनें।\n"
        "Download के बाद आपकी cookies delete कर दी जाएंगी।"
    )


@client.on(events.NewMessage)
async def url_handler(event: events.NewMessage.Event) -> None:
    if event.sender_id != OWNER_ID:
        return
    if event.document:
        return
    if not event.raw_text or event.raw_text.startswith("/"):
        return
    m = re.search(r"https?://\S+", event.raw_text)
    if not m:
        await event.respond("कृपया एक सही वीडियो लिंक (URL) भेजें।")
        return
    url = m.group(0).rstrip(").,]")
    # Link milte hi turant quality buttons (metadata check ka wait nahi)
    msg = await event.respond("✅ Link mil gaya! Quality chunein:", buttons=quality_buttons())
    if len(PENDING_URLS) > 500:
        PENDING_URLS.clear()
    PENDING_URLS[(event.chat_id, msg.id)] = url


@client.on(events.CallbackQuery(pattern=rb"^q:(.+)$"))
async def quality_callback(event: events.CallbackQuery.Event) -> None:
    if event.sender_id != OWNER_ID:
        return
    quality = event.pattern_match.group(1).decode("utf-8")
    msg_id = event.message_id
    url = PENDING_URLS.get((event.chat_id, msg_id))

    if not url:
        await event.answer("यह लिंक एक्सपायर हो गया है, कृपया दोबारा भेजें।", alert=True)
        return

    await event.answer()
    label = "MP3 Audio" if quality == "audio" else f"{quality}p"
    await event.edit(f"⏳ **{label}** में डाउनलोड हो रहा है, कृपया प्रतीक्षा करें...")

    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            user_cookies = USER_COOKIES.get(event.sender_id)
            try:
                file_path, title, is_audio = await asyncio.to_thread(
                    download_media_sync, url, quality, tmp_dir, user_cookies
                )
            finally:
                # Download ke baad user ki cookies memory se delete
                USER_COOKIES.pop(event.sender_id, None)

            if not os.path.exists(file_path):
                await event.edit("❌ फाइल डाउनलोड नहीं हो सकी।")
                return

            file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
            if file_size_mb > MAX_FILE_SIZE_MB:
                await event.edit(
                    f"❌ फाइल का साइज {file_size_mb:.1f} MB है, जो Telegram की 2 GB (2000 MB) लिमिट से बड़ा है।"
                )
                return

            await event.edit(f"⬆️ अपलोड हो रहा है ({file_size_mb:.1f} MB)...")

            last_update = 0.0

            async def progress_callback(current: int, total: int) -> None:
                nonlocal last_update
                now = time.monotonic()
                if now - last_update >= 5 and total > 0:
                    last_update = now
                    pct = (current / total) * 100
                    try:
                        await event.edit(
                            f"⬆️ अपलोड हो रहा है: **{pct:.0f}%** ({file_size_mb:.1f} MB)"
                        )
                    except Exception:
                        pass

            await client.send_file(
                event.chat_id,
                file=file_path,
                caption=title[:1024],
                supports_streaming=not is_audio,
                progress_callback=progress_callback,
            )

            PENDING_URLS.pop((event.chat_id, msg_id), None)
            await event.delete()

        except Exception as e:
            logger.error("Error processing %s: %s", url, e)
            await event.edit(friendly_error(e) + "\n\nPhir try karne ke liye quality chunein:", buttons=quality_buttons())


def main() -> None:
    global BOT_READY
    logger.info("Starting Telethon 4K Video Bot...")
    client.start(bot_token=BOT_TOKEN)
    BOT_READY = True
    client.run_until_disconnected()


if __name__ == "__main__":
    main()
