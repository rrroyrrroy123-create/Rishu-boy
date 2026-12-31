#!/usr/bin/env python3
"""Apna Class - Class 9-12 padhai website. Stdlib only.
Student login ke baad hi video/live/test/notes dikhte hain.
Admin video (YouTube unlisted), live class, test, notes add kar sakta hai.
Data data.json mein rehta hai (Render free tier par redeploy/restart par reset ho sakta hai).
"""
import hashlib, hmac, html, json, os, re, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, unquote

PORT = int(os.environ.get("PORT", "10000"))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET = os.environ.get("SESSION_SECRET", "apna-class-dev-secret-change-me")
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
LOCK = threading.Lock()
CLASSES = ["9", "10", "11", "12"]
SUBJECTS = ["Maths", "Science", "English", "Hindi", "Social Science", "Physics", "Chemistry", "Biology", "Other"]

SEED = {
    "students": [], "videos": [], "lives": [], "notes": [], "attempts": [], "comments": [],
    "tests": [
        {"id": "t1", "title": "Class 10 Maths - Sample Test", "cls": "10", "subject": "Maths", "questions": [
            {"q": "2 + 2 x 3 = ?", "options": ["8", "12", "6", "10"], "answer": 0},
            {"q": "x^2 = 49, x = ?", "options": ["5", "6", "7", "8"], "answer": 2},
            {"q": "Triangle ke teeno angle ka sum?", "options": ["90 degree", "180 degree", "270 degree", "360 degree"], "answer": 1}]},
        {"id": "t2", "title": "Class 9 Science - Sample Test", "cls": "9", "subject": "Science", "questions": [
            {"q": "Paani ka formula?", "options": ["CO2", "H2O", "O2", "NaCl"], "answer": 1},
            {"q": "Suraj se Dharti tak roshni ko kitna time lagta hai?", "options": ["8 minute", "1 ghanta", "1 din", "8 second"], "answer": 0}]},
    ],
    "notes_seed": [
        {"id": "n1", "title": "Welcome to Apna Class", "cls": "9", "subject": "Other",
         "body": "Yahan tumhe class-wise video, live class, test aur notes milenge. Admin jald hi naye notes add karega.", "link": ""}],
}

def load():
    try:
        with open(DATA_FILE) as f: d = json.load(f)
        for k, v in SEED.items(): d.setdefault(k, v)
        return d
    except Exception:
        return json.loads(json.dumps(SEED))

def save(d):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f)
    os.replace(tmp, DATA_FILE)

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 60000).hex()
    return salt, h

def sign(val):
    return hmac.new(SECRET.encode(), val.encode(), hashlib.sha256).hexdigest()[:32]

def make_cookie(user, role):
    exp = str(int(time.time()) + 7 * 86400)
    base = f"{role}:{quote(user)}:{exp}"
    return base + ":" + sign(base)

def read_cookie(raw):
    try:
        role, user, exp, sig = raw.rsplit(":", 3)
        base = f"{role}:{user}:{exp}"
        if hmac.compare_digest(sig, sign(base)) and int(exp) > time.time():
            return role, unquote(user)
    except Exception:
        pass
    return None, None

def yt_id(url):
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|live/|embed/|shorts/))([A-Za-z0-9_-]{6,20})", url or "")
    return m.group(1) if m else (url.strip() if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", (url or "").strip()) else "")

def esc(x): return html.escape(str(x or ""), quote=True)

BAD_WORDS = ["gali", "bc", "mc", "bhosdi", "madarchod", "behenchod", "chutiya", "randi", "harami", "kutta", "sala", "fuck", "shit", "bitch"]
def clean_comment(text):
    t = " ".join((text or "").split())[:300]
    low = t.lower()
    for w in BAD_WORDS:
        if re.search(r"\b" + re.escape(w) + r"\b", low):
            return ""
    if len(re.findall(r"https?://", low)) > 1:
        return ""
    return t

CSS = """*{box-sizing:border-box}body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f4f6fb;color:#16213a}
header{background:linear-gradient(135deg,#1a237e,#283593);color:#fff;padding:16px}header h1{margin:0;font-size:26px}
header p{margin:4px 0 0;opacity:.9}.wrap{max-width:900px;margin:auto;padding:14px}
.card{background:#fff;border-radius:14px;padding:16px;margin:12px 0;box-shadow:0 2px 10px rgba(0,0,0,.07)}
input,select,textarea{width:100%;padding:11px;margin:6px 0;border:1px solid #ccd;border-radius:9px;font-size:16px}
button,.btn{display:inline-block;background:#283593;color:#fff;border:0;padding:11px 18px;border-radius:9px;font-size:16px;cursor:pointer;text-decoration:none}
.btn2{background:#e8eaf6;color:#283593}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.cls{background:#fff;border-radius:14px;padding:20px;text-align:center;font-size:20px;font-weight:700;color:#283593;text-decoration:none;box-shadow:0 2px 10px rgba(0,0,0,.07)}
.tag{display:inline-block;background:#e8eaf6;border-radius:20px;padding:2px 10px;font-size:13px;margin-right:6px}
.err{background:#ffebee;color:#b71c1c;padding:10px;border-radius:9px}.ok{background:#e8f5e9;color:#1b5e20;padding:10px;border-radius:9px}
iframe{width:100%;aspect-ratio:16/9;border:0;border-radius:12px}nav a{color:#fff;margin-right:14px}small{color:#667}"""

def page(title, body, user=None):
    nav = ""
    if user:
        nav = '<nav><a href="/">Home</a><a href="/live">Live Class</a><a href="/tests">Tests</a><a href="/notes">Notes</a><a href="/logout">Logout</a></nav>'
    return f"""<!doctype html><html lang="hi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} - Apna Class</title>
<style>{CSS}</style></head><body><header><h1>📚 Apna Class</h1><p>Class 9 • 10 • 11 • 12 — Video, Live Class, Test, Notes</p>{nav}</header>
<div class="wrap">{body}</div></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_html(self, body, code=200, cookie=None):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; frame-src https://www.youtube-nocookie.com https://www.youtube.com; img-src 'self' data:")
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers(); self.wfile.write(b)
    def redirect(self, to, cookie=None):
        self.send_response(303); self.send_header("Location", to)
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers()
    def form(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(n, 200000)).decode(errors="ignore")
        return {k: v[0] for k, v in parse_qs(raw).items()}
    def auth(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            part = part.strip()
            if part.startswith("session="):
                return read_cookie(part[8:])
        return None, None

    def do_GET(self):
        p = urlparse(self.path); path = p.path; q = {k: v[0] for k, v in parse_qs(p.query).items()}
        role, user = self.auth()
        if path == "/healthz":
            return self.send_html("ok")
        if path == "/logout":
            return self.redirect("/", "session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        if path == "/login":
            err = '<p class="err">Galat ID ya password.</p>' if q.get("e") else ""
            return self.send_html(page("Login", f"""{err}<div class="card"><h2>Student Login</h2>
            <form method="post" action="/login"><input name="id" placeholder="Mobile number ya Email" required>
            <input name="password" type="password" placeholder="Password" required><button>Login</button></form>
            <p>Naye ho? <a href="/signup">Signup karo</a></p><p><small>Admin? <a href="/admin-login">Admin login</a></small></p></div>"""))
        if path == "/signup":
            err = '<p class="err">Ye ID pehle se hai, ya details galat hain.</p>' if q.get("e") else ""
            opts = "".join(f'<option value="{c}">Class {c}</option>' for c in CLASSES)
            return self.send_html(page("Signup", f"""{err}<div class="card"><h2>Student Signup</h2>
            <form method="post" action="/signup"><input name="name" placeholder="Apna naam" required>
            <input name="id" placeholder="Mobile number ya Email" required>
            <select name="cls">{opts}</select>
            <input name="password" type="password" placeholder="Password (kam se kam 6 letter)" required minlength="6">
            <button>Signup</button></form><p>Pehle se account hai? <a href="/login">Login</a></p></div>"""))
        if path == "/admin-login":
            err = '<p class="err">Galat admin password.</p>' if q.get("e") else ""
            return self.send_html(page("Admin", f"""{err}<div class="card"><h2>Admin Login</h2>
            <form method="post" action="/admin-login"><input name="user" placeholder="Admin ID" required>
            <input name="password" type="password" placeholder="Admin password" required><button>Login</button></form></div>"""))
        # sab kuch login ke baad
        if not role:
            return self.redirect("/login")
        d = load()
        if path == "/":
            cards = "".join(f'<a class="cls" href="/class/{c}">Class {c}</a>' for c in CLASSES)
            recent = "".join(self.video_card(v, d, user, role) for v in d["videos"][-3:][::-1]) or "<p>Abhi koi video nahi hai. Admin jald add karega.</p>"
            admin_link = '<p><a class="btn" href="/admin">Admin Panel</a></p>' if role == "admin" else ""
            return self.send_html(page("Home", f"""<div class="card"><h2>Namaste, {esc(user)} 👋</h2>
            <p>Apni class chuno aur padhai shuru karo.</p>{admin_link}<div class="grid">{cards}</div></div>
            <div class="card"><h3>Naye Videos</h3>{recent}</div>""", user))
        if path.startswith("/class/"):
            cls = path.split("/")[2]
            if cls not in CLASSES: return self.redirect("/")
            vids = [v for v in d["videos"] if v["cls"] == cls]
            body = "".join(self.video_card(v, d, user, role) for v in vids[::-1]) or "<p>Is class ke video abhi nahi aaye hain.</p>"
            return self.send_html(page(f"Class {cls}", f'<div class="card"><h2>Class {cls} Videos</h2>{body}</div>', user))
        if path == "/live":
            items = ""
            for l in d["lives"][::-1]:
                yid = yt_id(l["link"])
                join = f'<iframe src="https://www.youtube-nocookie.com/embed/{esc(yid)}" allowfullscreen></iframe>' if yid else f'<a class="btn" href="{esc(l["link"])}" target="_blank" rel="noopener">Live Join Karo</a>'
                items += f'<div class="card"><span class="tag">🔴 LIVE</span><span class="tag">Class {esc(l["cls"])}</span><h3>{esc(l["title"])}</h3><p>{esc(l.get("when",""))}</p>{join}{self.comments_html(d, l["id"], user, role)}</div>'
            return self.send_html(page("Live", items or '<div class="card"><h2>Live Class</h2><p>Abhi koi live class nahi hai. Time par yahan dikhegi.</p></div>', user))
        if path == "/tests":
            items = "".join(f'<div class="card"><span class="tag">Class {esc(t["cls"])}</span><span class="tag">{esc(t["subject"])}</span><h3>{esc(t["title"])}</h3><p>{len(t["questions"])} sawal</p><a class="btn" href="/test/{esc(t["id"])}">Test Do</a></div>' for t in d["tests"][::-1])
            mine = [a for a in d["attempts"] if a["user"] == user][-5:][::-1]
            hist = "".join(f'<p>{esc(a["title"])} — <b>{a["score"]}/{a["total"]}</b></p>' for a in mine)
            return self.send_html(page("Tests", (items or "<div class='card'>Abhi koi test nahi.</div>") + (f'<div class="card"><h3>Mere Results</h3>{hist}</div>' if hist else ""), user))
        if path.startswith("/test/"):
            t = next((x for x in d["tests"] if x["id"] == path.split("/")[2]), None)
            if not t: return self.redirect("/tests")
            qs = ""
            for i, qq in enumerate(t["questions"]):
                opts = "".join(f'<label style="display:block;margin:6px 0"><input type="radio" name="q{i}" value="{j}" style="width:auto" required> {esc(o)}</label>' for j, o in enumerate(qq["options"]))
                qs += f'<div class="card"><b>{i+1}. {esc(qq["q"])}</b>{opts}</div>'
            return self.send_html(page(t["title"], f'<h2>{esc(t["title"])}</h2><form method="post" action="/test/{esc(t["id"])}">{qs}<button>Submit Karo</button></form>', user))
        if path == "/notes":
            all_notes = d.get("notes_seed", []) + d["notes"]
            items = ""
            for n in all_notes[::-1]:
                link = f'<p><a class="btn btn2" href="{esc(n["link"])}" target="_blank" rel="noopener">Notes Kholo</a></p>' if n.get("link") else ""
                items += f'<div class="card"><span class="tag">Class {esc(n["cls"])}</span><span class="tag">{esc(n["subject"])}</span><h3>{esc(n["title"])}</h3><p>{esc(n.get("body",""))}</p>{link}</div>'
            return self.send_html(page("Notes", items or '<div class="card">Abhi notes nahi hain.</div>', user))
        if path == "/admin":
            if role != "admin": return self.redirect("/")
            return self.send_html(page("Admin Panel", self.admin_html(d, q), user))
        return self.send_html(page("404", '<div class="card">Page nahi mila. <a href="/">Home</a></div>', user), 404)

    def comments_html(self, d, item_id, user, role):
        cs = [c for c in d.get("comments", []) if c["item"] == item_id][-50:]
        rows = ""
        for c in cs:
            when = time.strftime("%d %b %I:%M %p", time.localtime(c.get("at", 0)))
            dele = ""
            if role == "admin":
                dele = f'<form method="post" action="/admin/delete-comment" style="display:inline"><input type="hidden" name="id" value="{esc(c["id"])}"><button class="btn2">Delete</button></form>'
            rows += f'<p style="margin:8px 0"><b>{esc(c["name"])}</b> <small>{when}</small> {dele}<br>{esc(c["text"])}</p>'
        return f"""<div style="background:#f4f6fb;border-radius:12px;padding:12px;margin-top:10px">
        <b>💬 Class Chat ({len(cs)})</b>{rows or '<p><small>Abhi koi message nahi. Pehla message tum karo!</small></p>'}
        <form method="post" action="/comment"><input type="hidden" name="item" value="{esc(item_id)}">
        <input name="text" placeholder="Apna sawal ya message likho..." maxlength="300" required>
        <button>Bhejo</button></form><small>Gali/spam wala message nahi jayega.</small></div>"""

    def video_card(self, v, d=None, user=None, role=None):
        yid = yt_id(v["link"])
        player = f'<iframe src="https://www.youtube-nocookie.com/embed/{esc(yid)}" allowfullscreen loading="lazy"></iframe>' if yid else ""
        chat = self.comments_html(d, v["id"], user, role) if d is not None else ""
        return f'<div style="margin:14px 0"><span class="tag">Class {esc(v["cls"])}</span><span class="tag">{esc(v["subject"])}</span><h3>{esc(v["title"])}</h3>{player}{chat}</div>'

    def admin_html(self, d, q):
        msg = '<p class="ok">Ho gaya ✅</p>' if q.get("ok") else ""
        cls_opts = "".join(f'<option value="{c}">Class {c}</option>' for c in CLASSES)
        sub_opts = "".join(f"<option>{s}</option>" for s in SUBJECTS)
        def lst(key, label):
            rows = "".join(f'<p>{esc(x["title"])} (Class {esc(x["cls"])}) <form method="post" action="/admin/delete" style="display:inline"><input type="hidden" name="kind" value="{key}"><input type="hidden" name="id" value="{esc(x["id"])}"><button class="btn2">Delete</button></form></p>' for x in d[key])
            return f"<h4>{label}</h4>{rows or '<p><small>Kuch nahi hai.</small></p>'}"
        students = "".join(f'<p>{esc(s["name"])} — {esc(s["id"])} — Class {esc(s["cls"])}</p>' for s in d["students"]) or "<p><small>Abhi koi student nahi.</small></p>"
        live_rec = "".join(
            f'<p>{esc(l["title"])} <form method="post" action="/admin/live-to-video" style="display:inline">'
            f'<input type="hidden" name="id" value="{esc(l["id"])}">'
            f'<select name="subject" style="width:auto">{sub_opts}</select>'
            f'<button class="btn2">Recording Video Mein Daalo</button></form></p>' for l in d["lives"])
        return f"""{msg}<div class="card"><h2>Admin Panel</h2><p>Yahan se video, live class, test, notes add karo.</p></div>
        <div class="card"><h3>🎬 Video Add Karo</h3><p><small>YouTube par video <b>Unlisted</b> upload karke uska link yahan dalo. Sirf login wale students dekhenge.</small></p>
        <form method="post" action="/admin/video"><input name="title" placeholder="Video ka naam" required>
        <select name="cls">{cls_opts}</select><select name="subject">{sub_opts}</select>
        <input name="link" placeholder="YouTube link" required><button>Video Add</button></form>{lst("videos","Videos")}</div>
        <div class="card"><h3>🔴 Live Class Add Karo</h3>
        <form method="post" action="/admin/live"><input name="title" placeholder="Live class ka naam" required>
        <select name="cls">{cls_opts}</select><input name="when" placeholder="Time, jaise: Aaj shaam 7 baje">
        <input name="link" placeholder="YouTube Live link" required><button>Live Add</button></form>{lst("lives","Live Classes")}<p><small>Live khatm ho jaye to recording ko Video section mein bhejo:</small></p>{live_rec}</div>
        <div class="card"><h3>📝 Test Add Karo</h3><p><small>Har line mein ek sawal is format mein:<br>
        Sawal | Option1 | Option2 | Option3 | Option4 | Sahi option number (1-4)<br>
        Example: 2+2=? | 3 | 4 | 5 | 6 | 2</small></p>
        <form method="post" action="/admin/test"><input name="title" placeholder="Test ka naam" required>
        <select name="cls">{cls_opts}</select><select name="subject">{sub_opts}</select>
        <textarea name="questions" rows="6" placeholder="Sawal | A | B | C | D | 2" required></textarea>
        <button>Test Add</button></form>{lst("tests","Tests")}</div>
        <div class="card"><h3>📒 Notes Add Karo</h3>
        <form method="post" action="/admin/notes"><input name="title" placeholder="Notes ka naam" required>
        <select name="cls">{cls_opts}</select><select name="subject">{sub_opts}</select>
        <textarea name="body" rows="4" placeholder="Notes yahan likho (optional)"></textarea>
        <input name="link" placeholder="PDF/Drive link (optional)"><button>Notes Add</button></form>{lst("notes","Notes")}</div>
        <div class="card"><h3>👨‍🎓 Students ({len(d["students"])})</h3>{students}</div>"""

    def do_POST(self):
        path = urlparse(self.path).path
        f = self.form(); role, user = self.auth()
        with LOCK:
            d = load()
            if path == "/signup":
                sid = (f.get("id") or "").strip().lower(); name = (f.get("name") or "").strip()
                cls = f.get("cls") if f.get("cls") in CLASSES else "9"; pw = f.get("password") or ""
                if not name or len(sid) < 5 or len(pw) < 6 or any(s["id"] == sid for s in d["students"]):
                    return self.redirect("/signup?e=1")
                salt, h = hash_pw(pw)
                d["students"].append({"name": name[:60], "id": sid, "cls": cls, "salt": salt, "hash": h})
                save(d)
                return self.redirect("/", f"session={make_cookie(name[:60], 'student')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
            if path == "/login":
                sid = (f.get("id") or "").strip().lower(); pw = f.get("password") or ""
                s = next((x for x in d["students"] if x["id"] == sid), None)
                if s and hmac.compare_digest(hash_pw(pw, s["salt"])[1], s["hash"]):
                    return self.redirect("/", f"session={make_cookie(s['name'], 'student')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
                return self.redirect("/login?e=1")
            if path == "/admin-login":
                if ADMIN_PASSWORD and f.get("user") == ADMIN_USER and hmac.compare_digest(f.get("password") or "", ADMIN_PASSWORD):
                    return self.redirect("/admin", f"session={make_cookie('Admin', 'admin')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
                return self.redirect("/admin-login?e=1")
            if not role:
                return self.redirect("/login")
            if path.startswith("/test/"):
                t = next((x for x in d["tests"] if x["id"] == path.split("/")[2]), None)
                if not t: return self.redirect("/tests")
                score = 0; detail = ""
                for i, qq in enumerate(t["questions"]):
                    picked = f.get(f"q{i}")
                    ok = picked is not None and int(picked) == qq["answer"]
                    score += ok
                    detail += f'<p>{"✅" if ok else "❌"} {esc(qq["q"])}<br><small>Sahi jawab: {esc(qq["options"][qq["answer"]])}</small></p>'
                d["attempts"].append({"user": user, "title": t["title"], "score": score, "total": len(t["questions"]), "at": int(time.time())})
                save(d)
                return self.send_html(page("Result", f'<div class="card"><h2>Result: {score}/{len(t["questions"])} 🎉</h2>{detail}<a class="btn" href="/tests">Saare Tests</a></div>', user))
            if path == "/comment":
                text = clean_comment(f.get("text", ""))
                item = (f.get("item") or "")[:40]
                valid = any(x["id"] == item for x in d["videos"] + d["lives"])
                if text and valid:
                    d.setdefault("comments", []).append({"id": secrets.token_hex(4), "item": item,
                        "name": user, "text": text, "at": int(time.time())})
                    save(d)
                return self.redirect(self.headers.get("Referer") or "/")
            if role != "admin":
                return self.redirect("/")
            if path == "/admin/delete-comment":
                d["comments"] = [c for c in d.get("comments", []) if c["id"] != f.get("id")]
                save(d); return self.redirect(self.headers.get("Referer") or "/admin")
            if path == "/admin/live-to-video":
                live = next((x for x in d["lives"] if x["id"] == f.get("id")), None)
                if live:
                    d["videos"].append({"id": secrets.token_hex(4), "title": live["title"] + " (Recording)",
                        "cls": live["cls"], "subject": f.get("subject", "Other"), "link": live["link"]})
                    d["lives"] = [x for x in d["lives"] if x["id"] != live["id"]]
                    save(d)
                return self.redirect("/admin?ok=1")
            nid = secrets.token_hex(4)
            if path == "/admin/video" and yt_id(f.get("link", "")):
                d["videos"].append({"id": nid, "title": f["title"][:120], "cls": f.get("cls", "9"), "subject": f.get("subject", "Other"), "link": f["link"].strip()})
            elif path == "/admin/live" and (f.get("link") or "").startswith("http"):
                d["lives"].append({"id": nid, "title": f["title"][:120], "cls": f.get("cls", "9"), "when": (f.get("when") or "")[:80], "link": f["link"].strip()})
            elif path == "/admin/notes":
                link = (f.get("link") or "").strip()
                d["notes"].append({"id": nid, "title": f["title"][:120], "cls": f.get("cls", "9"), "subject": f.get("subject", "Other"),
                                   "body": (f.get("body") or "")[:4000], "link": link if link.startswith("http") else ""})
            elif path == "/admin/test":
                questions = []
                for line in (f.get("questions") or "").splitlines():
                    parts = [x.strip() for x in line.split("|")]
                    if len(parts) == 6 and parts[5].isdigit() and 1 <= int(parts[5]) <= 4:
                        questions.append({"q": parts[0], "options": parts[1:5], "answer": int(parts[5]) - 1})
                if not questions: return self.redirect("/admin")
                d["tests"].append({"id": nid, "title": f["title"][:120], "cls": f.get("cls", "9"), "subject": f.get("subject", "Other"), "questions": questions})
            elif path == "/admin/delete" and f.get("kind") in ("videos", "lives", "tests", "notes"):
                d[f["kind"]] = [x for x in d[f["kind"]] if x["id"] != f.get("id")]
            else:
                return self.redirect("/admin")
            save(d)
            return self.redirect("/admin?ok=1")

if __name__ == "__main__":
    print(f"Apna Class running on port {PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
