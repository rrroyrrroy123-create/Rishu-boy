import os
import re
import json
import time
import logging
import threading
import queue as _queue
import secrets
import string
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.parse
import urllib.request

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
    members={k:v for k,v in room["members"].items() if now-v["t"]<90}
    room["members"]=members
    if room["host"] not in members and members:
        room["host"]=next(iter(members))
    pos=room.get("pos",0)
    if room.get("playing") and room.get("started_at") and now>room["started_at"]:
        pos=pos+(now-room["started_at"])
    extra=0
    names=[v.get("name","Guest") for v in members.values()][:20]
    return {"code":room["code"],"name":room.get("name") or "DJ Boy Room","host":room["host"],"members":len(members)+extra,
      "names":names,
      "video_id":room.get("video_id",""),"title":room.get("title",""),
      "playing":bool(room.get("playing")),"pos":round(pos,3),"server_now":round(now,3),
      "effective_at":round(room.get("started_at") or 0,3) if room.get("playing") else 0,
      "queue":room.get("queue",[]),"ai":bool(room.get("ai",True)),
      "mood":room.get("mood",""),"seq":room.get("seq",0)}

def _room_get(code: str):
    code=re.sub(r"[^A-Z0-9]","",(code or "").upper())[:8]
    room=_RETRO_ROOMS.get(code)
    if room and time.time()-room.get("updated",0)>6*3600:
        _RETRO_ROOMS.pop(code,None); room=None
    return room

def _room_broadcast(room: dict, typ: str = "room"):
    """SSE: host play/pause/seek sab phone me turant (polling ka wait nahi)."""
    subs = room.get("_subs") or []
    if not subs:
        return
    if typ == "sync":
        pub = _room_public(room)
        payload = {"type": "sync", "room": {k: pub[k] for k in
                   ("code","video_id","playing","pos","server_now","effective_at","seq")}}
    else:
        payload = {"type": "room", "room": _room_public(room)}
    dead = []
    for q in list(subs):
        try:
            q.put_nowait(payload)
        except Exception:
            dead.append(q)
    for q in dead:
        try: subs.remove(q)
        except Exception: pass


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


def _live_for_room(code: str = "", viewer_id: str = "") -> int:
    return _retro_live_count(viewer_id)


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


def _djboy_icon_png(size):
    """DJ Boy icon server khud banata hai (koi binary file repo me nahi chahiye)."""
    import struct, zlib
    rows = []
    c = size / 2
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            if d < size * 0.07:
                rgb = (20, 13, 5)
            elif d < size * 0.17:
                rgb = (245, 197, 66)
            elif d < size * 0.40:
                rgb = (13, 13, 13)
            elif d < size * 0.44:
                rgb = (245, 197, 66)
            else:
                rgb = (20, 13, 5)
            row += bytes(rgb)
        rows.append(bytes(row))
    raw = b"".join(rows)
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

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
        if path == "/manifest.webmanifest":
            return self._json({
                "name": "DJ Boy", "short_name": "DJ Boy",
                "description": "DJ Boy — non-stop gaane, room aur live chat",
                "start_url": "/djboy", "scope": "/", "display": "standalone",
                "background_color": "#140d05", "theme_color": "#140d05",
                "icons": [
                    {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                    {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                ],
            })
        if path == "/sw.js":
            body = (b"self.addEventListener('install',e=>self.skipWaiting());"
                    b"self.addEventListener('activate',e=>e.waitUntil(clients.claim()));"
                    b"self.addEventListener('fetch',e=>{"
                    b"if(e.request.method!=='GET'||e.request.url.includes('/api/'))return;"
                    b"e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)));});")
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/icon-192.png", "/icon-512.png"):
            body = _djboy_icon_png(512 if "512" in path else 192)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/retro/live":
            return self._json({"live": _live_for_room((qs.get("room") or [""])[0], (qs.get("id") or [""])[0])})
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
                    return self._json({"messages": msgs, "live": _live_for_room(room["code"]),
                                       "room": room["code"], "room_name": room.get("name") or "DJ Boy Room"})
                msgs = [m for m in _RETRO_CHAT if m["id"] > since][-50:]
            return self._json({"messages": msgs, "live": _retro_live_count()})
        if path == "/api/retro/time":
            # Clock sync: phone apni ghadi server se milaye, position exact mile
            return self._json({"server_now": round(time.time(), 3)})
        if path == "/api/retro/room/events":
            return self._room_events(qs)
        if path == "/api/retro/room":
            with _RETRO_LOCK:
                room=_room_get((qs.get("code") or [""])[0])
                if not room: return self._json({"ok":False,"error":"Room nahi mila"},404)
                vid=(qs.get("id") or [""])[0][:64]
                if vid: room["members"][vid]={"t":time.time(),"name":re.sub(r"[<>]","",(qs.get("name") or ["Guest"])[0])[:24] or "Guest"}
                return self._json({"ok":True,"room":_room_public(room),"live":_live_for_room(room["code"],vid)})
        if path == "/api/retro/search":
            q = (qs.get("q") or [""])[0]
            return self._json({"query": q, "results": _youtube_search(q)})
        body = b"ok bot-ready" if BOT_READY else b"ok waiting-for-env"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _room_events(self, qs):
        code = (qs.get("code") or [""])[0]
        vid = (qs.get("id") or [""])[0][:64]
        name = re.sub(r"[<>]", "", (qs.get("name") or ["Guest"])[0])[:24] or "Guest"
        q = _queue.Queue(maxsize=50)
        with _RETRO_LOCK:
            room = _room_get(code)
            if not room:
                return self._json({"ok": False, "error": "Room nahi mila"}, 404)
            if vid:
                room["members"][vid] = {"t": time.time(), "name": name}
            room.setdefault("_subs", []).append(q)
            first = {"type": "room", "room": _room_public(room)}
            _room_broadcast(room)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            def send(obj):
                self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode())
                self.wfile.flush()
            send(first)
            while True:
                try:
                    send(q.get(timeout=10))
                except _queue.Empty:
                    # heartbeat: connection zinda + member presence fresh
                    with _RETRO_LOCK:
                        r2 = _room_get(code)
                        if not r2:
                            break
                        if vid and vid in r2["members"]:
                            r2["members"][vid]["t"] = time.time()
                    self.wfile.write(b": ping\n\n"); self.wfile.flush()
        except Exception:
            pass
        finally:
            with _RETRO_LOCK:
                r2 = _RETRO_ROOMS.get(re.sub(r"[^A-Z0-9]", "", code.upper())[:8])
                if r2 and q in (r2.get("_subs") or []):
                    r2["_subs"].remove(q)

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
                      "queue":[],"ai":True,"mood":"","seq":1,"updated":now,"chat":[],"chat_seq":0,"_subs":[]}
                    _RETRO_ROOMS[code]=room
                    return self._json({"ok":True,"room":_room_public(room)})
                room=_room_get(str(data.get("code") or ""))
                if not room: return self._json({"ok":False,"error":"Room nahi mila, code check karo"},404)
                room["members"][vid]={"t":now,"name":name}; room["updated"]=now
                if action=="join":
                    _room_broadcast(room)
                    return self._json({"ok":True,"room":_room_public(room)})
                if action=="leave":
                    was_host=(vid==room["host"])
                    room["members"].pop(vid,None)
                    if was_host and room["members"]:
                        room["host"]=next(iter(room["members"]))
                    _room_broadcast(room)
                    return self._json({"ok":True,"room":_room_public(room)})
                # Sirf host control kare; host gayab ho to _room_public naya host bana deta hai
                _room_public(room)
                if vid!=room["host"]:
                    return self._json({"ok":False,"error":"Sirf room banane wala gaana badal sakta hai","room":_room_public(room)},403)
                def _pos(v,fallback=0):
                    try: return max(0.0,min(86400.0,float(v)))
                    except Exception: return fallback
                if action=="rename":
                    rname=re.sub(r"[<>]","",str(data.get("room_name") or ""))[:40].strip()
                    if not rname:
                        return self._json({"ok":False,"error":"Room ka naam likho","room":_room_public(room)},400)
                    room["name"]=rname
                elif action=="play":
                    room["video_id"]=re.sub(r"[^\w-]","",str(data.get("video_id") or ""))[:20]
                    room["title"]=str(data.get("title") or "")[:140]
                    # Scheduled start: 1.4s baad sab ek saath; host chalta rehta hai,
                    # isliye pos us pal ki position hai (host pos + delay)
                    room["playing"]=True; room["pos"]=_pos(data.get("pos"),0)+1.4; room["started_at"]=now+1.4
                    if isinstance(data.get("queue"),list): room["queue"]=data["queue"][:20]
                    if data.get("mood") is not None: room["mood"]=str(data.get("mood"))[:120]
                    room["seq"]+=1
                elif action=="pause":
                    if data.get("video_id"): room["video_id"]=re.sub(r"[^\w-]","",str(data.get("video_id")))[:20]
                    if data.get("title"): room["title"]=str(data.get("title"))[:140]
                    room["pos"]=_pos(data.get("pos"),room.get("pos",0)) if data.get("pos") is not None else room.get("pos",0)
                    room["playing"]=False; room["started_at"]=0; room["seq"]+=1
                elif action=="resume":
                    if data.get("video_id"): room["video_id"]=re.sub(r"[^\w-]","",str(data.get("video_id")))[:20]
                    if data.get("title"): room["title"]=str(data.get("title"))[:140]
                    room["pos"]=(_pos(data.get("pos"),room.get("pos",0)) if data.get("pos") is not None else room.get("pos",0))+0.9
                    room["playing"]=True; room["started_at"]=now+0.9; room["seq"]+=1
                elif action=="seek":
                    room["playing"]=bool(data.get("playing",True))
                    room["pos"]=_pos(data.get("pos"),0)+(0.7 if room["playing"] else 0)
                    room["started_at"]=now+0.7 if room["playing"] else 0; room["seq"]+=1
                elif action=="sync":
                    # Host heartbeat: sahi position yaad rakho, seq NA badhao
                    # taaki member join/drift par kisi ka gaana reload na ho.
                    vid2=re.sub(r"[^\w-]","",str(data.get("video_id") or ""))[:20]
                    if room.get("playing") and (not vid2 or vid2==room.get("video_id")):
                        room["pos"]=_pos(data.get("pos"),room.get("pos",0)); room["started_at"]=now
                        _room_broadcast(room, "sync")
                elif action=="ai":
                    room["ai"]=bool(data.get("ai",True))
                    if data.get("mood") is not None: room["mood"]=str(data.get("mood"))[:120]
                _room_broadcast(room)
                return self._json({"ok":True,"room":_room_public(room)})
        if path == "/api/retro/ai":
            query, reply, mode = _gemini_song_query(str(data.get("prompt") or ""))
            return self._json({"query": query, "reply": reply, "ai": mode,
                                "results": _youtube_search(query)})
        return self._json({"ok": False}, 404)

    def log_message(self, *args):
        pass

# --- Telegram backup + restore (bot sirf backup ke liye, reply kabhi nahi) ---
# Downloader band hai: koi polling nahi, isliye @rishu77bot kisi ko jawab
# nahi dega. Sirf BOT_TOKEN se private storage channel me snapshot jata hai
# aur restart par pinned snapshot se chat/room wapas aa jata hai, taaki
# chat text delete na ho. Admin/OTP bot isme use/public nahi hota.

def _tg_api(method: str, params: dict, timeout=20):
    body = json.dumps(params).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", data=body, method="POST",
        headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def _retro_restore():
    """Restart par pinned backup se chat/rooms wapas lao (sirf khaali state par)."""
    global _RETRO_CHAT_SEQ
    chat_id = os.getenv("RETRO_BACKUP_CHAT_ID", "").strip()
    if not chat_id or not BOT_TOKEN:
        return
    try:
        chat = _tg_api("getChat", {"chat_id": chat_id}).get("result") or {}
        doc = (chat.get("pinned_message") or {}).get("document") or {}
        if not doc.get("file_id"):
            logger.info("retro restore: pinned backup nahi mila")
            return
        info = _tg_api("getFile", {"file_id": doc["file_id"]}).get("result") or {}
        path = info.get("file_path")
        if not path:
            return
        raw = urllib.request.urlopen(
            f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}", timeout=30).read()
        snap = json.loads(raw.decode("utf-8"))
        msgs = [m for m in snap.get("chat", []) if isinstance(m, dict) and m.get("text")][-100:]
        rooms = snap.get("rooms") or {}
        with _RETRO_LOCK:
            if _RETRO_CHAT or _RETRO_ROOMS:
                return  # live data hai, purana backup overwrite nahi karega
            _RETRO_CHAT.extend(msgs)
            _RETRO_CHAT_SEQ = max([int(m.get("id") or 0) for m in msgs], default=0)
            for code, r in list(rooms.items())[:200]:
                if not isinstance(r, dict):
                    continue
                r = dict(r)
                r["code"] = code
                r["members"] = {}; r["_subs"] = []
                r["host"] = ""
                r["playing"] = False
                r["started_at"] = 0
                r.setdefault("chat", [])
                r.setdefault("chat_seq", max([int(m.get("id") or 0) for m in r["chat"]], default=0))
                r["updated"] = time.time()
                _RETRO_ROOMS[code] = r
        logger.info("retro restore ho gaya: %d chat, %d room", len(msgs), len(_RETRO_ROOMS))
    except Exception as e:
        logger.warning("retro restore fail: %s", e)


def _retro_backup_loop():
    chat_id = os.getenv("RETRO_BACKUP_CHAT_ID", "").strip()
    if not chat_id or not BOT_TOKEN:
        return
    last = ""
    time.sleep(45)
    while True:
        try:
            with _RETRO_LOCK:
                rooms = {c: {k: v for k, v in r.items() if k != "members" and not k.startswith("_")}
                         for c, r in _RETRO_ROOMS.items()}
                snap = {"t": int(time.time()), "chat": _RETRO_CHAT[-100:], "rooms": rooms}
            # Khaali data achhe backup ko kabhi overwrite nahi karega
            has_data = bool(snap["chat"]) or any(r.get("chat") for r in rooms.values())
            blob = json.dumps(snap, ensure_ascii=False)
            # t har baar badalta hai, isliye compare bina t ke karo
            key = json.dumps({"chat": snap["chat"], "rooms": rooms}, ensure_ascii=False, sort_keys=True)
            if has_data and key != last:
                boundary = "----djboy" + secrets.token_hex(8)
                payload = (
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\nDJ Boy data backup\r\n"
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"djboy-backup.json\"\r\n"
                    f"Content-Type: application/json\r\n\r\n{blob}\r\n--{boundary}--\r\n"
                ).encode()
                req = urllib.request.Request(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument", data=payload, method="POST",
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
                res = json.loads(urllib.request.urlopen(req, timeout=30).read())
                msg_id = (res.get("result") or {}).get("message_id")
                if msg_id:
                    _tg_api("pinChatMessage", {"chat_id": chat_id, "message_id": msg_id,
                                               "disable_notification": True})
                last = key
                logger.info("DJ Boy backup Telegram storage me gaya aur pin ho gaya")
        except Exception as e:
            logger.warning("DJ Boy backup fail: %s", e)
        time.sleep(60)


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    # Pehle restore, phir website: restart par chat text delete nahi hoga
    _retro_restore()
    BOT_READY = bool(BOT_TOKEN)
    threading.Thread(target=_retro_backup_loop, daemon=True).start()
    logger.info("DJ Boy website chal rahi hai (downloader band, bot sirf backup)")
    start_health_server()
