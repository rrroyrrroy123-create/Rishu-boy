#!/usr/bin/env python3
"""Downloader bot (@Otppanalrishubot) — Railway version.

User video/photo ka link bhejta hai, bot download karke media wapas bhejta hai.
YouTube, Instagram (reel/video/photo/carousel), Facebook, X aadi yt-dlp se;
Instagram photo ke liye gallery-dl fallback + sabse bada thumbnail.

Railway notes:
- BOT_TOKEN sirf environment variable se aata hai. Token kabhi code/chat
  mein mat likho — Railway dashboard ke Variables mein khud daalo.
- PORT par chhota health HTTP server chalta hai ("/" -> "ok") taaki
  Railway healthcheck pass ho.
- Offset file zaroori nahi: offset memory mein rehta hai, /tmp mein
  best-effort save hota hai (Railway restart par /tmp saaf ho sakta hai,
  koi dikkat nahi — Telegram confirm hue updates dobara nahi bhejta).
- Ek hi token par ek hi jagah polling chalni chahiye. Railway live ho
  jaye to purana local bot band kar do, warna 409 Conflict aayega.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "8080"))
OFFSET_FILE = os.environ.get("OFFSET_FILE", "/tmp/downloader_offset.txt")

URL_RE = re.compile(r"https?://[^\s]+")
IG_RE = re.compile(r"instagram\.com/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", re.I)
YT_RE = re.compile(r"(?:youtube\.com|youtu\.be|youtube-nocookie\.com)/", re.I)
# Railway jaise datacenter IP par YouTube web client ko "Sign in to
# confirm you're not a bot" (cookies) bolta hai. Embed/TV/VR clients
# aksar bina cookies chal jaate hain, isliye YouTube par ek-ek karke
# ye clients try hote hain (2026-12-30 fix).
YT_CLIENTS = [None, "tv_embedded", "android_vr", "tv", "mweb", "web_embedded"]
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
# ffmpeg ho to best video+audio merge, na ho to single-file mp4 pehle.
VIDEO_FMT = ("bv*[height<=720][filesize<45M][ext=mp4]+ba[ext=m4a]/"
             "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/"
             "bv*[height<=480][ext=mp4]+ba[ext=m4a]/b[height<=480]/bv*+ba/b")
VIDEO_FMT_NO_FFMPEG = ("b[height<=720][filesize<45M][ext=mp4]/"
                       "b[height<=720][ext=mp4]/b[height<=480]/best")
IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp")
VID_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
HAS_FFMPEG = bool(shutil.which("ffmpeg"))
HAS_NODE = bool(shutil.which("node"))


def log(*args):
    """Print, lekin token kabhi log mein na aaye."""
    text = " ".join(str(a) for a in args)
    if BOT_TOKEN:
        text = text.replace(BOT_TOKEN, "***")
    print(text, flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


def api_url(method):
    return f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"


def api(method, params=None, timeout=60):
    req = urllib.request.Request(
        api_url(method),
        data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def send_file(chat_id, path, method, field, filename, ctype, caption=""):
    b = uuid.uuid4().hex
    with open(path, "rb") as fh:
        data = fh.read()

    def fld(n, v):
        return (f'--{b}\r\nContent-Disposition: form-data; name="{n}"'
                f"\r\n\r\n{v}\r\n").encode()

    body = fld("chat_id", str(chat_id)) + fld("caption", caption[:1000])
    if method == "sendVideo":
        body += fld("supports_streaming", "true")
    body += (f'--{b}\r\nContent-Disposition: form-data; name="{field}"; '
             f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
    body += data + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(
        api_url(method), data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def send_video(chat_id, path, caption=""):
    return send_file(chat_id, path, "sendVideo", "video", "video.mp4",
                     "video/mp4", caption)


def to_jpg(path):
    """webp/png ko jpg banao (Telegram sendPhoto ke liye safe).
    Pehle Pillow, phir ffmpeg, dono fail to asli file."""
    if path.lower().endswith((".jpg", ".jpeg")):
        return path
    out = os.path.splitext(path)[0] + ".jpg"
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.convert("RGB").save(out, "JPEG", quality=92)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
    except Exception as e:
        log("Pillow convert error", e)
    if HAS_FFMPEG:
        try:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", path, out],
                           capture_output=True, timeout=60, check=True)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
        except Exception as e:
            log("ffmpeg convert error", e)
    return path


def send_photo(chat_id, path, caption=""):
    path = to_jpg(path)
    return send_file(chat_id, path, "sendPhoto", "photo", "photo.jpg",
                     "image/jpeg", caption)


def media_files(td):
    out = []
    for root, _dirs, names in os.walk(td):
        for f in names:
            if f.lower().endswith(IMG_EXTS + VID_EXTS):
                p = os.path.join(root, f)
                if os.path.getsize(p) > 0:
                    out.append(p)
    return sorted(out)


def send_media(chat_id, files, caption="✅ Downloaded by @Otppanalrishubot"):
    """Files bhej do (video/photo pehchan kar). Kitne bheje, wo return."""
    sent = 0
    for f in files[:10]:
        if os.path.getsize(f) > 49 * 1024 * 1024:
            log(f"skip bada file {f} {os.path.getsize(f)}")
            continue
        try:
            if f.lower().endswith(IMG_EXTS):
                r = send_photo(chat_id, f, caption=caption if sent == 0 else "")
                kind = "photo"
            else:
                r = send_video(chat_id, f, caption=caption if sent == 0 else "")
                kind = "video"
            log(f"{kind} sent chat={chat_id} size={os.path.getsize(f)} "
                f"ok={r.get('ok')}")
            if r.get("ok"):
                sent += 1
        except Exception as e:
            log("send_media error", f, e)
    return sent


def ytdlp_cmd():
    return [sys.executable, "-m", "yt_dlp"]


def ytdlp_video(url, td, ua=None, fmt=None, client=None):
    """Ek yt-dlp video attempt. (files, stderr) return."""
    if fmt is None:
        fmt = VIDEO_FMT if HAS_FFMPEG else VIDEO_FMT_NO_FFMPEG
    out = os.path.join(td, "v.%(ext)s")
    cmd = ytdlp_cmd() + ["--no-playlist", "--max-filesize", "49M",
                         "--socket-timeout", "60", "--retries", "10",
                         "--fragment-retries", "10", "--extractor-retries", "10",
                         "--retry-sleep", "3", "--no-progress", "--no-warnings",
                         "-f", fmt, "-o", out]
    if HAS_NODE:  # YouTube JS challenge ke liye
        cmd += ["--js-runtimes", "node"]
    if HAS_FFMPEG:
        cmd += ["--merge-output-format", "mp4"]
    if ua:
        cmd += ["--user-agent", ua]
    if client:
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    except subprocess.TimeoutExpired:
        log("yt-dlp attempt timeout")
        return [], "timeout"
    log(f"yt-dlp rc={p.returncode} client={client or 'default'} "
        f"ua={'mobile' if ua == MOBILE_UA else 'desktop' if ua else 'default'} "
        f"err={(p.stderr or '')[-300:]}")
    return media_files(td), (p.stderr or "")


def gallery_dl(url, td):
    """gallery-dl fallback (photo/carousel ke liye). Files return."""
    gdir = os.path.join(td, "gdl")
    os.makedirs(gdir, exist_ok=True)
    try:
        p = subprocess.run([sys.executable, "-m", "gallery_dl",
                            "-D", gdir, "--no-mtime", url],
                           capture_output=True, text=True, timeout=240)
        log(f"gallery-dl rc={p.returncode} err={(p.stderr or '')[-300:]}")
    except Exception as e:
        log("gallery-dl error", e)
        return []
    return media_files(gdir)


def instagram_photo(url, td):
    """Photo post: yt-dlp --ignore-no-formats-error se sabse bada
    thumbnail (asli photo) nikalo, download karo. Files return."""
    cmd = ytdlp_cmd() + ["--no-playlist", "--socket-timeout", "60",
                         "--retries", "10", "--extractor-retries", "10",
                         "--retry-sleep", "3", "--ignore-no-formats-error",
                         "--dump-single-json", "--no-progress",
                         "--no-warnings", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
        info = json.loads(p.stdout)
    except Exception as e:
        log("photo info error", e)
        return []
    entries = info.get("entries") or [info]
    files = []
    for i, e in enumerate(entries[:10]):
        if not isinstance(e, dict):
            continue
        thumbs = [t for t in (e.get("thumbnails") or []) if t.get("url")]
        if thumbs:
            best = max(thumbs,
                       key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
            img_url = best["url"]
        else:
            img_url = e.get("thumbnail")
        if not img_url:
            continue
        ext = ".webp" if ".webp" in img_url else ".jpg"
        path = os.path.join(td, f"photo{i}{ext}")
        for attempt in range(3):
            try:
                req = urllib.request.Request(img_url,
                                             headers={"User-Agent": DESKTOP_UA})
                data = urllib.request.urlopen(req, timeout=60).read()
                if len(data) > 1000:
                    with open(path, "wb") as fh:
                        fh.write(data)
                    files.append(to_jpg(path))
                    break
            except Exception as ex:
                log(f"photo download try{attempt} error", ex)
                time.sleep(3 * (attempt + 1))
    log(f"instagram_photo files={files}")
    return files

# ---- Quality / MP3 buttons (2026-12-30 Roy ki maang) ----
PENDING = {}  # token -> url (callback_data 64 byte limit, isliye token)
QUALITIES = [360, 480, 720, 1080]

def quality_fmt(q):
    return (f"bv*[height<={q}][filesize<45M][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={q}][ext=mp4]+ba[ext=m4a]/b[height<={q}][ext=mp4]/"
            f"bv*[height<={q}]+ba/b[height<={q}]/bv*+ba/b")

def probe_heights(url):
    """Available heights pata karo. Fail ho to None (sab buttons dikhenge)."""
    clients = [None, "tv_embedded", "mweb"] if YT_RE.search(url) else [None]
    for client in clients:
        cmd = ytdlp_cmd() + ["--no-playlist", "--socket-timeout", "30",
                           "--retries", "3", "--extractor-retries", "3",
                           "--dump-single-json", "--no-progress", "--no-warnings"]
        if HAS_NODE:
            cmd += ["--js-runtimes", "node"]
        if client:
            cmd += ["--extractor-args", f"youtube:player_client={client}"]
        cmd.append(url)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            info = json.loads(p.stdout)
            if not isinstance(info, dict):
                continue
        except Exception as e:
            log("probe fail", client, type(e).__name__)
            continue
        heights = set()
        for e in (info.get("entries") or [info]):
            if isinstance(e, dict):
                for f in e.get("formats") or []:
                    if f.get("height"):
                        heights.add(int(f["height"]))
                if e.get("height"):
                    heights.add(int(e["height"]))
        if heights:
            log(f"probe heights={sorted(heights)} client={client}")
            return heights
    return None

def send_audio(chat_id, path, caption="🎵 MP3 downloaded by @Otppanalrishubot"):
    return send_file(chat_id, path, "sendAudio", "audio", "audio.mp3",
                     "audio/mpeg", caption)

def ytdlp_audio(url, td, client=None):
    """MP3 audio attempt. (files, stderr) return."""
    out = os.path.join(td, "a.%(ext)s")
    cmd = ytdlp_cmd() + ["--no-playlist", "--max-filesize", "49M",
                       "--socket-timeout", "60", "--retries", "10",
                       "--fragment-retries", "10", "--extractor-retries", "10",
                       "--retry-sleep", "3", "--no-progress", "--no-warnings",
                       "-f", "ba[ext=m4a]/ba/best", "-x", "--audio-format", "mp3",
                       "--audio-quality", "192K", "-o", out]
    if HAS_NODE:
        cmd += ["--js-runtimes", "node"]
    if client:
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    except subprocess.TimeoutExpired:
        return [], "timeout"
    log(f"yt-dlp mp3 rc={p.returncode} client={client or 'default'} "
        f"err={(p.stderr or '')[-200:]}")
    files = [os.path.join(td, f) for f in os.listdir(td)
             if f.lower().endswith(".mp3") and os.path.getsize(os.path.join(td, f)) > 0]
    return files, (p.stderr or "")

def download_and_send(chat_id, url, quality):
    """quality: 360/480/720/1080 ya 'mp3'. Download karke bhej do."""
    ig = IG_RE.search(url)
    log(f"download start chat={chat_id} quality={quality} url={url}")
    api("sendMessage", {"chat_id": chat_id,
                        "text": f"⏳ {'MP3' if quality == 'mp3' else str(quality) + 'p'} "
                                "download ho raha hai, thoda ruko..."})
    with tempfile.TemporaryDirectory() as td:
        if quality == "mp3":
            clients = YT_CLIENTS if YT_RE.search(url) else [None]
            for client in clients:
                files, err = ytdlp_audio(url, td, client=client)
                for f in files:
                    if os.path.getsize(f) <= 49 * 1024 * 1024:
                        try:
                            r = send_audio(chat_id, f)
                            log(f"mp3 sent chat={chat_id} size={os.path.getsize(f)} ok={r.get('ok')}")
                            if r.get("ok"):
                                return
                        except Exception as e:
                            log("send_audio error", e)
            api("sendMessage", {"chat_id": chat_id, "text":
                "❌ MP3 download nahi ho paya. Dobara try karo."})
            return
        fmt = quality_fmt(int(quality))
        if ig:
            attempts = [(None, fmt, None),
                        (MOBILE_UA, "b[ext=mp4]/bv*+ba/b", None),
                        (DESKTOP_UA, "best[ext=mp4]/best", None)]
        elif YT_RE.search(url):
            attempts = [(None, fmt, c) for c in YT_CLIENTS]
        else:
            attempts = [(None, fmt, None)]
        for ua, f2, client in attempts:
            files, err = ytdlp_video(url, td, ua=ua, fmt=f2, client=client)
            if files and send_media(chat_id, files,
                                    caption=f"✅ {quality}p downloaded by @Otppanalrishubot"):
                return
            if "no video in this post" in err.lower():
                break
        if ig:
            files = gallery_dl(url, td)
            if files and send_media(chat_id, files):
                return
            files = instagram_photo(url, td)
            if files and send_media(chat_id, files,
                                    caption="📸 Photo downloaded by @Otppanalrishubot"):
                return
        api("sendMessage", {"chat_id": chat_id, "text":
            "❌ Ye link download nahi ho paya. Chhoti quality try karo, "
            "ya link dobara bhejo. (Video 49MB se bada/private ho sakta hai.)"})

def handle_callback(cq):
    data = cq.get("data") or ""
    chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id")
    try:
        api("answerCallbackQuery", {"callback_query_id": cq["id"]})
    except Exception:
        pass
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "dl" or not chat_id:
        return
    url = PENDING.get(parts[1])
    if not url:
        api("sendMessage", {"chat_id": chat_id, "text":
            "Ye button purana ho gaya hai. Link dobara bhejo."})
        return
    quality = "mp3" if parts[2] == "mp3" else int(parts[2])
    download_and_send(chat_id, url, quality)


def handle(msg):
    chat_id = msg["chat"]["id"]
    text = msg.get("text", "") or ""
    m = URL_RE.search(text)
    if text.startswith("/start") or not m:
        api("sendMessage", {"chat_id": chat_id, "text":
            "👋 Welcome! Main downloader bot hoon.\n\n"
            "Bas video/photo ka link bhejo (YouTube, Instagram, Facebook, X...) "
            "aur main download karke yahin bhej dunga. 🎬📸"})
        return
    url = m.group(0).rstrip(").,")
    ig = IG_RE.search(url)
    if ig:  # query (?stkn=...) hata kar saaf link
        kind = "reel" if "/reel" in url else "p"
        url = f"https://www.instagram.com/{kind}/{ig.group(1)}/"
    heights = probe_heights(url)
    if ig and not heights:
        download_and_send(chat_id, url, 720)  # photo post ho sakta hai
        return
    avail = [q for q in QUALITIES if not heights or max(heights) >= q - 60] or [360]
    token = uuid.uuid4().hex[:10]
    PENDING[token] = url
    if len(PENDING) > 200:
        PENDING.pop(next(iter(PENDING)))
    rows, row = [], []
    for q in avail:
        row.append({"text": f"🎬 {q}p", "callback_data": f"dl:{token}:{q}"})
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([{"text": "🎵 MP3 Audio", "callback_data": f"dl:{token}:mp3"}])
    api("sendMessage", {"chat_id": chat_id,
                        "text": "Quality chuno 👇 (badi quality = badi file, "
                                "Telegram limit 49MB hai)",
                        "reply_markup": {"inline_keyboard": rows}})


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()

    def log_message(self, *args):
        pass  # healthcheck logs se bharna nahi hai


def start_health_server():
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    except Exception as e:
        log(f"health server start nahi hua port={PORT}: {e}")
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"health server port {PORT} par chal raha hai")


def load_offset():
    try:
        return int(open(OFFSET_FILE).read().strip() or 0)
    except Exception:
        return 0


def save_offset(offset):
    try:
        with open(OFFSET_FILE, "w") as fh:
            fh.write(str(offset))
    except Exception:
        pass  # offset file ke bina bhi bot chalta hai


def _safe(fn, arg):
    try:
        fn(arg)
    except Exception as e:
        log("handle error", e)


# ---- bgutil PO Token provider (GitHub: Brainicism/bgutil-ytdlp-pot-provider) ----
# YouTube datacenter IP par bot-check deta hai; PO token se traffic
# legitimate lagta hai. Server background mein banta/chalta hai (port 4416,
# sirf localhost), yt-dlp plugin (requirements mein) khud use kar leta hai.
BGUTIL_DIR = "/tmp/bgutil-ytdlp-pot-provider"
BGUTIL_VERSION = "2.0.2"

def ensure_new_node():
    """System node (22.10) bgutil ke jsdom ke liye purana hai (ESM require
    error). Naya Node 22 LTS tarball /tmp mein download karke use karo."""
    dest = "/tmp/node22"
    node = os.path.join(dest, "bin", "node")
    if os.path.exists(node):
        return node
    try:
        import tarfile
        url = "https://nodejs.org/dist/v22.14.0/node-v22.14.0-linux-x64.tar.xz"
        log("naya Node download ho raha hai...")
        data = urllib.request.urlopen(url, timeout=180).read()
        with open("/tmp/node.tar.xz", "wb") as fh:
            fh.write(data)
        os.makedirs(dest, exist_ok=True)
        with tarfile.open("/tmp/node.tar.xz") as tf:
            for member in tf.getmembers():
                parts = member.name.split("/", 1)
                if len(parts) == 2 and parts[1]:
                    member.name = parts[1]
                    tf.extract(member, dest)
        os.chmod(node, 0o755)
        log("naya Node ready:", node)
        return node
    except Exception as e:
        log("Node download fail, system node use hoga:", type(e).__name__, e)
        return "node"


def start_bgutil():
    def run():
        try:
            server = os.path.join(BGUTIL_DIR, "server")
            if not os.path.exists(os.path.join(server, "build", "main.js")):
                log("bgutil provider setup shuru (clone + npm ci + tsc)...")
                subprocess.run(["git", "clone", "--single-branch", "--branch",
                                BGUTIL_VERSION, "--depth", "1",
                                "https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git",
                                BGUTIL_DIR], capture_output=True, text=True, timeout=300)
                r = subprocess.run(["npm", "ci"], cwd=server, capture_output=True,
                                   text=True, timeout=900)
                log("bgutil npm ci rc=", r.returncode,
                    (r.stderr or "")[-300:] if r.returncode else "")
                r = subprocess.run(["npx", "tsc"], cwd=server, capture_output=True,
                                   text=True, timeout=300)
                log("bgutil tsc rc=", r.returncode,
                    (r.stderr or r.stdout or "")[-300:] if r.returncode else "")
            if os.path.exists(os.path.join(server, "build", "main.js")):
                node = ensure_new_node()
                log("bgutil PO token server port 4416 par shuru, node=", node)
                r = subprocess.run([node, "build/main.js", "--port", "4416"],
                                   cwd=server, capture_output=True, text=True)
                log("bgutil server band ho gaya rc=", r.returncode,
                    "err=", (r.stderr or r.stdout or "")[-500:])
            else:
                log("bgutil setup fail, bina PO token ke chalega")
        except Exception as e:
            log("bgutil error", type(e).__name__, e)
    threading.Thread(target=run, daemon=True).start()


def main():
    if not BOT_TOKEN:
        log("ERROR: BOT_TOKEN environment variable nahi mila. "
            "Railway -> service -> Variables mein BOT_TOKEN daalo.")
        sys.exit(1)
    start_health_server()
    start_bgutil()
    offset = load_offset()
    log(f"downloader bot started, offset={offset} "
        f"ffmpeg={HAS_FFMPEG} node={HAS_NODE}")
    while True:
        try:
            r = api("getUpdates",
                    {"offset": offset, "timeout": 25,
                     "allowed_updates": ["message", "edited_message", "callback_query"]},
                    timeout=40)
            for u in r.get("result", []):
                cq = u.get("callback_query")
                if cq:
                    threading.Thread(target=_safe, args=(handle_callback, cq),
                                     daemon=True).start()
                msg = u.get("message") or u.get("edited_message")
                if msg:
                    log(f"update {u['update_id']} "
                        f"chat={msg.get('chat', {}).get('id')} "
                        f"text={(msg.get('text') or '')[:80]!r}")
                    threading.Thread(target=_safe, args=(handle, msg),
                                     daemon=True).start()
                # Offset handle ke BAAD: restart beech mein ho to update
                # dobara milega, khoyega nahi (at-least-once).
                offset = u["update_id"] + 1
                save_offset(offset)
        except urllib.error.HTTPError as e:
            if e.code == 409:
                log("409 Conflict: yehi token kahin aur bhi polling kar raha "
                    "hai (purana local bot?). Ek hi jagah chalao.")
                time.sleep(10)
            elif e.code in (401, 404):
                log(f"Telegram auth error {e.code}: BOT_TOKEN galat lagta hai. "
                    "Railway Variables check karo.")
                time.sleep(30)
            else:
                log(f"poll HTTP error {e.code}")
                time.sleep(5)
        except Exception as e:
            log("poll error", type(e).__name__, e)
            time.sleep(5)


if __name__ == "__main__":
    main()
