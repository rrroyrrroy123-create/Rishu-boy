#!/usr/bin/env python3
"""Rishu OSINT - public information lookup service with a prepaid wallet.

Safe public tools only (DNS, WHOIS/RDAP, IP, SSL, headers, IFSC, PIN,
username, MAC vendor, BIN, GSTIN format, country, GitHub profile, email MX).
No personal-data tools. Admin can connect extra APIs from /admin; keys stay
server-side, masked in the panel, never sent to the browser.
Data lives in Postgres when DATABASE_URL is set (permanent), else data.json.
DATABASE_URL can point at Railway Postgres or Supabase Postgres: paste the
Supabase connection string into the Railway Variables and it switches over.
Wallet: welcome bonus on signup, per-lookup price set by admin, automatic
refund when a lookup fails or finds no result, full lookup history.
UPI top-up is manual / admin-approved (no payment gateway yet).
"""
import base64, gzip, hashlib, hmac, html, ipaddress, json, os, re, secrets, socket, ssl, struct, threading, time
import urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, unquote

PORT = int(os.environ.get("PORT", "10000"))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
# Admin login ka dusra step: Telegram OTP. OTP khud yahan banta hai, bhejna
# ott-relay service karti hai (@panalrishubot se Roy ke private DM mein —
# kisi channel mein kabhi nahi). Dono taraf ek hi secret: yahan
# OTP_RELAY_SECRET, relay par OSINT_OTP_RELAY_SECRET.
# Secret set na ho to OTP step band rehta hai aur purana password-only
# login chalta hai, taaki setup adhoora ho to admin lock na ho jaye.
OTP_RELAY_SECRET = os.environ.get("OTP_RELAY_SECRET", "").strip()
OTP_RELAY_URL = (os.environ.get("OTP_RELAY_URL") or
                 "https://ott-relay.onrender.com").strip().rstrip("/")
OTP_TTL = 300          # 5 minute
OTP_MAX_TRIES = 3      # itni galat try par challenge khatam
_admin_challenges = {}  # cid -> {hash, exp, tries, approved, otp_ok}
_admin_login_hits = {}  # ip -> [timestamps] password/OTP rate limit ke liye
_user_auth_hits = {}    # ip -> [timestamps] user login/signup rate limit
# SECRET_KEY env na ho to har restart par naya random secret: repo mein
# likha koi default secret nahi, warna koi bhi admin cookie bana sakta tha.
SECRET = os.environ.get("SECRET_KEY", "").strip() or secrets.token_hex(32)
# Encrypted daily backup: key sirf Railway env mein (BACKUP_KEY), code/chat
# mein kabhi nahi. File ott-relay ke through @panalrishubot se Roy ke
# private DM mein jati hai (channel/group mein kabhi nahi). Key set na ho
# to backup band rehta hai, website normal chalti hai.
BACKUP_KEY = os.environ.get("BACKUP_KEY", "").strip()
SITE_URL = (os.environ.get("SITE_URL") or
            "https://rishu-osint-production-8a61757e.up.railway.app").strip().rstrip("/")
# Google se login (OAuth). Client ID/Secret Roy apne Google account se
# banakar admin panel mein dalta hai (settings mein save hote hain, secret
# kabhi browser ko nahi jata) ya Railway env GOOGLE_CLIENT_ID /
# GOOGLE_CLIENT_SECRET mein. Dono na hon to button "setup pending" bolta
# hai aur email-password login normal chalta rehta hai.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
# Gmail OTP login (OTT MARKET store wala hi system): provider + API key
# Roy admin panel ke "Email OTP" section mein dalta hai (key DB mein
# encrypted, masked dikhti hai, chat/report mein kabhi nahi) ya Railway
# env EMAIL_PROVIDER / EMAIL_API_KEY / EMAIL_FROM mein. Key set na ho to
# OTP button "being set up" bolta hai aur email-password login chalta hai.
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "").strip().lower()
EMAIL_API_KEY = os.environ.get("EMAIL_API_KEY", "").strip()
EMAIL_FROM = os.environ.get("EMAIL_FROM", "").strip()
EMAIL_FROM_NAME = os.environ.get("EMAIL_FROM_NAME", "").strip()
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = os.environ.get("SMTP_PORT", "").strip()
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_SECURE = os.environ.get("SMTP_SECURE", "").strip() == "1"
# Sirf local test ke liye: live par DATABASE_URL hota hai, isliye wahan
# mock kabhi chalu nahi ho sakta aur asal OTP email hi jayega.
EMAIL_OTP_MOCK = (os.environ.get("EMAIL_OTP_MOCK", "").strip() == "1"
                  and not os.environ.get("DATABASE_URL", "").strip())
BACKUP_HOUR_IST = 3  # roz subah 3 baje IST (service late uthe to catch-up)
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
LOCK = threading.Lock()
DATABASE_URL = os.environ.get("DATABASE_URL", "")

CATEGORIES = [
    {"slug": "domain-network", "name": "Domain & Network", "icon": "🌐",
     "desc": "DNS, WHOIS, SSL and website header checks for any domain."},
    {"slug": "ip-connectivity", "name": "IP & Connectivity", "icon": "📡",
     "desc": "IP location, reverse DNS and MAC vendor information."},
    {"slug": "banking-codes", "name": "Banking & Codes", "icon": "🏦",
     "desc": "IFSC branch details and public card BIN information."},
    {"slug": "location-postal", "name": "Location & Postal", "icon": "📍",
     "desc": "Indian PIN codes and public country information."},
    {"slug": "public-profiles", "name": "Public Profiles", "icon": "👤",
     "desc": "Public username and GitHub profile checks."},
    {"slug": "business-verification", "name": "Business & Verification", "icon": "✅",
     "desc": "GSTIN format validation and email domain checks."},
]
CAT_BY_NAME = {c["name"]: c for c in CATEGORIES}
CAT_BY_SLUG = {c["slug"]: c for c in CATEGORIES}

# price = default per-lookup price in paise (admin can change it in /admin)
BUILTIN_TOOLS = [
    {"slug": "dns-lookup", "name": "DNS Lookup", "cat": "Domain & Network", "icon": "🌐", "price": 100,
     "desc": "A, AAAA, MX, NS, TXT and CNAME records of any domain.", "input": "Domain (example.com)"},
    {"slug": "whois", "name": "Domain WHOIS", "cat": "Domain & Network", "icon": "🗂️", "price": 200,
     "desc": "Registrar, creation and expiry dates from public RDAP data.", "input": "Domain (example.com)"},
    {"slug": "ssl-check", "name": "SSL Certificate Check", "cat": "Domain & Network", "icon": "🔒", "price": 100,
     "desc": "Certificate issuer and expiry date of a website.", "input": "Domain (example.com)"},
    {"slug": "http-headers", "name": "HTTP Headers", "cat": "Domain & Network", "icon": "🧾", "price": 100,
     "desc": "Response headers and status of a public website.", "input": "Website (https://example.com)"},
    {"slug": "ip-info", "name": "IP Information", "cat": "IP & Connectivity", "icon": "📍", "price": 100,
     "desc": "Country, city, ISP and ASN for a public IP address.", "input": "IP address (8.8.8.8)"},
    {"slug": "reverse-dns", "name": "Reverse DNS (PTR)", "cat": "IP & Connectivity", "icon": "↩️", "price": 100,
     "desc": "Hostname that a public IP address points back to.", "input": "IP address (8.8.8.8)"},
    {"slug": "mac-vendor", "name": "MAC Vendor Lookup", "cat": "IP & Connectivity", "icon": "🔌", "price": 100,
     "desc": "Manufacturer of a network device from its MAC address.", "input": "MAC address (AA:BB:CC:DD:EE:FF)"},
    {"slug": "ifsc-lookup", "name": "IFSC Lookup", "cat": "Banking & Codes", "icon": "🏦", "price": 100,
     "desc": "Bank, branch and address for an IFSC code.", "input": "IFSC code (SBIN0001234)"},
    {"slug": "bin-lookup", "name": "Card BIN Lookup", "cat": "Banking & Codes", "icon": "💳", "price": 200,
     "desc": "Card type, brand and issuing bank from the first 6-8 digits only.", "input": "First 6-8 digits of card"},
    {"slug": "pin-lookup", "name": "PIN Code Lookup", "cat": "Location & Postal", "icon": "✉️", "price": 100,
     "desc": "Post offices and district for an Indian PIN code.", "input": "PIN code (110001)"},
    {"slug": "country-info", "name": "Country Information", "cat": "Location & Postal", "icon": "🗺️", "price": 100,
     "desc": "Capital, currency, language, region and calling code of a country.", "input": "Country name (India)"},
    {"slug": "username-check", "name": "Username Check", "cat": "Public Profiles", "icon": "👤", "price": 200,
     "desc": "Check if a username exists on GitHub, GitLab, Dev.to and npm.", "input": "Username"},
    {"slug": "github-profile", "name": "GitHub Profile", "cat": "Public Profiles", "icon": "🐙", "price": 100,
     "desc": "Public GitHub profile: repos, followers and account age.", "input": "GitHub username"},
    {"slug": "gstin-check", "name": "GSTIN Validator", "cat": "Business & Verification", "icon": "🧾", "price": 200,
     "desc": "Check GSTIN format, state code and checksum validity.", "input": "GSTIN (22AAAAA0000A1Z5)"},
    {"slug": "email-check", "name": "Email Domain Check", "cat": "Business & Verification", "icon": "📧", "price": 100,
     "desc": "Email format plus MX records of its domain (can it receive mail?).", "input": "Email address"},
]

SEED = {
    "users": [], "apis": [], "tool_off": [], "lookups": 0, "backup_meta": {},
    "tool_prices": {}, "transactions": [], "history": [], "topup_requests": [],
    "admin_logins": [], "admin_sessions": [],
    "settings": {"site_name": "Rishu OSINT",
                 "tagline": "Public information lookups, one simple wallet.",
                 "support": "@rishudark", "telegram": "https://t.me/rishudark",
                 "instagram": "", "upi_id": "", "welcome_bonus": "10",
                 "google_client_id": "", "google_client_secret": "",
                 "email_provider": "", "email_api_key_enc": "",
                 "email_from": "", "email_from_name": "",
                 "smtp_host": "", "smtp_port": "587", "smtp_user": "",
                 "smtp_pass_enc": "", "smtp_secure": ""},
}

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

def fmt_money(paise):
    paise = int(paise or 0)
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    return f"{sign}₹{paise // 100}" if paise % 100 == 0 else f"{sign}₹{paise / 100:.2f}"

def parse_rupees(v, default=None):
    try:
        return int(round(float(str(v).replace("₹", "").strip()) * 100))
    except Exception:
        return default

def welcome_bonus_paise(d):
    return max(0, parse_rupees(d["settings"].get("welcome_bonus", "10"), 1000) or 0)

def normalize(d):
    """Fill in new fields without touching existing users/admin data."""
    changed = False
    for k, v in SEED.items():
        if k not in d:
            d[k] = json.loads(json.dumps(v)); changed = True
    for k, v in SEED["settings"].items():
        if k not in d["settings"]:
            d["settings"][k] = v; changed = True
    bonus = welcome_bonus_paise(d)
    for u in d["users"]:
        if "wallet_paise" not in u:  # existing account: give the welcome bonus once
            u["wallet_paise"] = bonus
            u["bonus_given"] = True
            d["transactions"].append({"id": secrets.token_hex(4), "user": u["id"], "amount": bonus,
                                      "type": "bonus", "note": "Welcome bonus", "time": now_iso()})
            changed = True
        u.setdefault("plan", "free")
    return changed

def _conn_url():
    """DATABASE_URL works as-is for Railway Postgres and Supabase Postgres.
    Supabase needs SSL, so add sslmode=require if the pasted string lacks it."""
    url = DATABASE_URL
    if ("supabase.co" in url or "supabase.com" in url) and "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url

def _db():
    import psycopg2
    conn = psycopg2.connect(_conn_url(), connect_timeout=8)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS app_state (id INT PRIMARY KEY, data JSONB)")
    conn.commit()
    return conn

def load():
    if DATABASE_URL:
        conn = _db()  # errors propagate: never fall back to seed and wipe real data
        with conn.cursor() as cur:
            cur.execute("SELECT data FROM app_state WHERE id=1")
            row = cur.fetchone()
        conn.close()
        d = row[0] if row else json.loads(json.dumps(SEED))
        if normalize(d):
            save(d)
        return d
    try:
        with open(DATA_FILE) as f:
            d = json.load(f)
    except Exception:
        d = json.loads(json.dumps(SEED))
    if normalize(d):
        save(d)
    return d

def save(d):
    if DATABASE_URL:
        conn = _db()
        with conn.cursor() as cur:
            cur.execute("INSERT INTO app_state(id,data) VALUES(1,%s::jsonb) "
                        "ON CONFLICT(id) DO UPDATE SET data=EXCLUDED.data", (json.dumps(d),))
        conn.commit(); conn.close(); return
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, DATA_FILE)

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt, hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 60000).hex()

def sign(val):
    return hmac.new(SECRET.encode(), val.encode(), hashlib.sha256).hexdigest()[:32]

def make_cookie(user, role, days=7):
    exp = str(int(time.time()) + days * 86400)
    base = f"{role}:{quote(user)}:{exp}"
    return base + ":" + sign(base)

def parse_cookie(raw, role):
    if not raw:
        return None
    for part in raw.split(";"):
        part = part.strip()
        if part.startswith(role + "_session="):
            val = part.split("=", 1)[1]
            bits = val.rsplit(":", 1)
            if len(bits) == 2 and hmac.compare_digest(bits[1], sign(bits[0])):
                parts = bits[0].split(":", 2)
                if len(parts) == 3 and parts[0] == role:
                    try:
                        if int(parts[2]) > time.time():
                            return unquote(parts[1])
                    except ValueError:
                        pass
    return None

def esc(s):
    return html.escape(str(s if s is not None else ""))

def norm_path(path):
    """'/admin/' ya '/Admin' type karne par Not Found na aaye: aakhir ka
    slash hatao aur admin wale raste chhote aksharon mein milao."""
    path = (path or "/").rstrip("/") or "/"
    if path.lower().startswith("/admin"):
        path = path.lower()
    return path

# ---------------- admin Telegram OTP ----------------
def _otp_hash(cid, otp):
    return hmac.new(SECRET.encode(), f"{cid}:{otp}".encode(),
                    hashlib.sha256).hexdigest()

def _rate_ok(store, ip, limit, window=600):
    """Ek IP se `window` second mein `limit` se zyada try nahi."""
    now = time.time()
    hits = [t for t in store.get(ip, []) if now - t < window]
    if len(hits) >= limit:
        store[ip] = hits
        return False
    hits.append(now)
    store[ip] = hits
    if len(store) > 1000:  # memory bounded rakho
        for k in [k for k, v in store.items()
                  if not v or now - v[-1] >= window]:
            store.pop(k, None)
    return True

def _admin_rate_ok(ip, limit=10, window=600):
    return _rate_ok(_admin_login_hits, ip, limit, window)

def _send_admin_otp(otp, cid):
    """Relay ko OTP do; wo @panalrishubot se Roy ke DM mein bhejega.
    Relay Render free par so sakta hai, isliye lamba timeout. OTP/secret
    kabhi log nahi hota. True = bhej diya."""
    req = urllib.request.Request(
        OTP_RELAY_URL + "/osint/admin-otp",
        data=json.dumps({"otp": otp, "cid": cid}).encode(),
        headers={"Content-Type": "application/json",
                 "x-osint-otp-secret": OTP_RELAY_SECRET},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=65) as r:
            return json.loads(r.read().decode()).get("ok") is True
    except Exception as e:
        print("admin otp relay failed:", type(e).__name__, flush=True)
        return False

def _new_admin_challenge():
    """OTP banao, hash rakho, relay se bhejo. Bhej paya to cid, warna None."""
    now = time.time()
    for cid in [c for c, v in _admin_challenges.items() if v["exp"] < now]:
        _admin_challenges.pop(cid, None)
    otp = f"{secrets.randbelow(1000000):06d}"
    cid = secrets.token_urlsafe(24)
    # Login tabhi pura hoga jab sahi OTP AUR Telegram par Roy ka
    # "Haan, main hu" button dono ho jayein (order koi bhi ho)
    _admin_challenges[cid] = {"hash": _otp_hash(cid, otp),
                              "exp": now + OTP_TTL, "tries": 0,
                              "approved": False, "otp_ok": False}
    if not _send_admin_otp(otp, cid):
        _admin_challenges.pop(cid, None)
        return None
    return cid


def record_admin_login(method, ip):
    """Admin login ka record rakho (date/time IST + tareeka + IP), taaki
    admin panel mein dikhe kab login hua. Password/OTP kabhi record nahi
    hota. Record fail ho jaye to login nahi rukta."""
    try:
        entry = {"time_ist": datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST"),
                 "time": now_iso(), "method": method, "ip": str(ip or "")[:64]}
        with LOCK:
            d = load()
            d.setdefault("admin_logins", []).append(entry)
            d["admin_logins"] = d["admin_logins"][-100:]
            save(d)
        print("admin login success method=%s time=%s"
              % (method, entry["time_ist"]), flush=True)
    except Exception as e:
        print("admin login record failed:", type(e).__name__, flush=True)

# ---------------- admin device sessions ----------------
# Har admin login ka server-side session record: id, token ka hash,
# login time IST, IP, device/browser naam. Cookie mein sirf
# "<id>.<token>" jata hai; record delete = us device ka panel turant
# band. Purana stateless cookie (bina record wala) ab nahi chalega —
# ajnabi purana session zinda nahi rahega, dobara login karna hoga.
# Record DB mein save hota hai taaki restart/redeploy par bhi list aur
# logout kaam karein. Token khud kabhi save/log nahi hota, sirf hash.
ADMIN_SESSION_DAYS = 7
_admin_sessions = None  # id -> {hash, exp, created_ist, created, ip, device}

def device_name(ua):
    s = str(ua or "")
    browser = ("Edge" if "Edg/" in s else "Opera" if "OPR/" in s or "Opera" in s
               else "Brave" if "Brave" in s else "Firefox" if "Firefox/" in s
               else "Chrome" if "Chrome/" in s else "Safari" if "Safari/" in s
               else "Browser")
    os_name = ("Android phone" if "Android" in s else "iPhone" if "iPhone" in s
               else "iPad" if "iPad" in s else "Windows PC" if "Windows" in s
               else "Mac" if "Macintosh" in s or "Mac OS" in s
               else "Linux" if "Linux" in s else "Device")
    return f"{os_name} · {browser}"

def _sessions():
    """Registry load karo (pehli baar DB se), expired saaf karo."""
    global _admin_sessions
    if _admin_sessions is None:
        _admin_sessions = {}
        try:
            for s in (load().get("admin_sessions") or []):
                if isinstance(s, dict) and s.get("id") and s.get("hash"):
                    _admin_sessions[str(s["id"])] = {
                        "hash": str(s["hash"]), "exp": float(s.get("exp") or 0),
                        "created": float(s.get("created") or 0),
                        "created_ist": str(s.get("created_ist") or ""),
                        "ip": str(s.get("ip") or "")[:64],
                        "device": str(s.get("device") or "Device")[:60]}
        except Exception as e:
            print("admin sessions load failed:", type(e).__name__, flush=True)
    now = time.time()
    for sid in [k for k, v in _admin_sessions.items() if v["exp"] < now]:
        _admin_sessions.pop(sid, None)
    return _admin_sessions

def _persist_sessions(d=None):
    """Registry DB mein save karo. d diya ho to usi mein likho (caller
    LOCK ke andar hai aur save karega), warna khud load/save karo."""
    rows = [{"id": sid, **v} for sid, v in _sessions().items()]
    if d is not None:
        d["admin_sessions"] = rows
        return
    try:
        with LOCK:
            dd = load()
            dd["admin_sessions"] = rows
            save(dd)
    except Exception as e:
        print("admin sessions save failed:", type(e).__name__, flush=True)

def create_admin_session(ip, ua):
    sid = secrets.token_hex(8)
    token = secrets.token_hex(32)
    now = time.time()
    _sessions()[sid] = {
        "hash": hashlib.sha256(token.encode()).hexdigest(),
        "exp": now + ADMIN_SESSION_DAYS * 86400, "created": now,
        "created_ist": datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "ip": str(ip or "")[:64], "device": device_name(ua)}
    _persist_sessions()
    return f"{sid}.{token}"

def admin_session_id(raw_cookie):
    """Cookie sahi + record zinda ho to session id, warna None."""
    for part in str(raw_cookie or "").split(";"):
        part = part.strip()
        if part.startswith("admin_session="):
            val = part.split("=", 1)[1].strip()
            sid, dot, token = val.partition(".")
            rec = _sessions().get(sid) if dot else None
            if rec and hmac.compare_digest(
                    hashlib.sha256(token.encode()).hexdigest(), rec["hash"]):
                return sid
            return None
    return None

def list_admin_sessions(current_sid):
    rows = [{"id": sid, "device": v["device"], "ip": v["ip"],
             "created_ist": v["created_ist"], "created": v["created"],
             "current": sid == current_sid}
            for sid, v in _sessions().items()]
    return sorted(rows, key=lambda r: (not r["current"], -r["created"]))

def revoke_admin_session(sid):
    gone = _sessions().pop(str(sid or ""), None) is not None
    if gone:
        _persist_sessions()
    return gone

def revoke_all_admin_sessions():
    n = len(_sessions())
    _sessions().clear()
    _persist_sessions()
    return n

# ---------------- wallet top-up bill (order bot) + decision ----------------
# User top-up submit kare to OTT MARKET jaisa bill ott-relay ke through
# @Ottmarketorderbot se Roy ke private DM mein jata hai, Approve/Reject
# button ke saath. Button dabne par relay secret ke saath yahan
# /relay/topup-decide chala kar decision wapas bhejta hai. Admin panel
# wala approve bhi wahi decide_topup() use karta hai, isliye dono jagah
# se ek saath approve ho jaye tab bhi wallet sirf ek baar credit hota hai
# (status pending -> approved/rejected sirf ek baar, LOCK ke andar).
_relay_decide_hits = {}  # ip -> [timestamps]

def decide_topup(d, req_id, decision, via="admin panel"):
    """LOCK ke andar chalao, caller save() karega.
    Wapas (req ya None, already_decided_bool, balance_paise ya None)."""
    req = next((r for r in d["topup_requests"] if r["id"] == req_id), None)
    if not req:
        return None, False, None
    target = find_user(d, req["user"])
    balance = target["wallet_paise"] if target else None
    if req["status"] != "pending":
        return req, True, balance
    req["status"] = decision
    req["decided_time"] = now_iso()
    req["decided_via"] = via
    if decision == "approved" and target:
        target["wallet_paise"] += req["amount"]
        balance = target["wallet_paise"]
        d["transactions"].append(
            {"id": secrets.token_hex(4), "user": req["user"],
             "amount": req["amount"], "type": "topup",
             "note": f"UPI top-up approved (UTR {req['utr']})",
             "time": now_iso()})
    return req, False, balance

def _send_topup_bill(req_id):
    """Relay ko bill bhejo; relay @Ottmarketorderbot se Roy ke DM mein
    Approve/Reject button ke saath bhejega. Relay Render free par so
    sakta hai, isliye lamba timeout. Secret/UTR log nahi hota.
    True = bill gaya (ya pehle ja chuka tha, relay dedupe karta hai)."""
    if not OTP_RELAY_SECRET:
        return False
    with LOCK:
        d = load()
        req = next((r for r in d["topup_requests"] if r["id"] == req_id), None)
        if not req or req.get("bill_sent"):
            return bool(req and req.get("bill_sent"))
        me = find_user(d, req["user"]) or {}
        payload = {"id": req["id"], "user_id": req["user"],
                   "name": me.get("name", ""), "amount_paise": req["amount"],
                   "utr": req["utr"], "note": req.get("note", ""),
                   "time_ist": req.get("time_ist") or req.get("time", "")}
    request = urllib.request.Request(
        OTP_RELAY_URL + "/osint/topup-bill",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "x-osint-otp-secret": OTP_RELAY_SECRET},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=65) as r:
            ok = json.loads(r.read().decode()).get("ok") is True
    except Exception as e:
        print("topup bill relay failed:", type(e).__name__, flush=True)
        return False
    if ok:
        with LOCK:
            d = load()
            req = next((r for r in d["topup_requests"]
                        if r["id"] == req_id), None)
            if req and not req.get("bill_sent"):
                req["bill_sent"] = True
                save(d)
        print("topup bill sent id=%s" % req_id, flush=True)
    return ok

def _notify_topup_bill_async(req_id):
    threading.Thread(target=_send_topup_bill, args=(req_id,),
                     daemon=True).start()

def _retry_pending_topup_bills():
    """Bill na gaya ho (relay so raha tha) to scheduler dobara bhejta hai.
    Sirf naye request (bill_sent field wale) — purane pending par achanak
    bill nahi jayega. Relay top-up id se dedupe karta hai, duplicate nahi."""
    if not OTP_RELAY_SECRET:
        return
    with LOCK:
        d = load()
        ids = [r["id"] for r in d["topup_requests"]
               if r["status"] == "pending" and r.get("bill_sent") is False][:3]
    for req_id in ids:
        _send_topup_bill(req_id)


# ---------------- encrypted backup (private storage channel) ----------------
IST = timezone(timedelta(hours=5, minutes=30))
_backup_last_attempt = 0.0

def _chacha20(key, nonce, data):
    """ChaCha20 stream cipher (RFC 8439), stdlib only. key 32B, nonce 12B."""
    def rot(v, c):
        return ((v << c) | (v >> (32 - c))) & 0xFFFFFFFF
    def qr(x, a, b, c, d):
        x[a] = (x[a] + x[b]) & 0xFFFFFFFF; x[d] = rot(x[d] ^ x[a], 16)
        x[c] = (x[c] + x[d]) & 0xFFFFFFFF; x[b] = rot(x[b] ^ x[c], 12)
        x[a] = (x[a] + x[b]) & 0xFFFFFFFF; x[d] = rot(x[d] ^ x[a], 8)
        x[c] = (x[c] + x[d]) & 0xFFFFFFFF; x[b] = rot(x[b] ^ x[c], 7)
    consts = [0x61707865, 0x3320646E, 0x79622D32, 0x6B206574]
    kw = list(struct.unpack("<8I", key))
    nw = list(struct.unpack("<3I", nonce))
    out = bytearray()
    for counter in range((len(data) + 63) // 64):
        state = consts + kw + [counter] + nw
        x = state[:]
        for _ in range(10):
            qr(x, 0, 4, 8, 12); qr(x, 1, 5, 9, 13)
            qr(x, 2, 6, 10, 14); qr(x, 3, 7, 11, 15)
            qr(x, 0, 5, 10, 15); qr(x, 1, 6, 11, 12)
            qr(x, 2, 7, 8, 13); qr(x, 3, 4, 9, 14)
        block = struct.pack("<16I", *[((x[i] + state[i]) & 0xFFFFFFFF)
                                      for i in range(16)])
        chunk = data[counter * 64:(counter + 1) * 64]
        out += bytes(a ^ b for a, b in zip(chunk, block))
    return bytes(out)

def _backup_keys():
    return (hashlib.sha256(b"rishu-osint-backup-enc:" + BACKUP_KEY.encode()).digest(),
            hashlib.sha256(b"rishu-osint-backup-mac:" + BACKUP_KEY.encode()).digest())

def encrypt_backup(payload):
    """payload dict -> encrypted envelope bytes (pehchan ke liye website
    URL + date bahar saaf, asal data andar encrypted; API keys bhi sirf
    encrypted hisse mein hain, plain kabhi nahi)."""
    enc_key, mac_key = _backup_keys()
    nonce = secrets.token_bytes(12)
    plain = gzip.compress(json.dumps(payload).encode())
    cipher = _chacha20(enc_key, nonce, plain)
    mac = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    envelope = {"app": "Rishu OSINT", "website": SITE_URL,
                "created_ist": payload.get("created_ist", ""),
                "counts": payload.get("counts", {}),
                "alg": "chacha20+hmac-sha256 (key: BACKUP_KEY env)",
                "nonce": base64.b64encode(nonce).decode(),
                "mac": base64.b64encode(mac).decode(),
                "data": base64.b64encode(cipher).decode()}
    return json.dumps(envelope, indent=1).encode()

def decrypt_backup(raw):
    """Envelope bytes -> payload dict. Galat key/file par ValueError."""
    if not BACKUP_KEY:
        raise ValueError("BACKUP_KEY is not set.")
    try:
        env = json.loads(raw.decode())
        nonce = base64.b64decode(env["nonce"], validate=True)
        mac = base64.b64decode(env["mac"], validate=True)
        cipher = base64.b64decode(env["data"], validate=True)
    except Exception:
        raise ValueError("This does not look like a valid Rishu OSINT backup file.")
    enc_key, mac_key = _backup_keys()
    expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if len(nonce) != 12 or not hmac.compare_digest(mac, expected):
        raise ValueError("Backup verification failed (wrong key or the file was changed).")
    try:
        return json.loads(gzip.decompress(_chacha20(enc_key, nonce, cipher)))
    except Exception:
        raise ValueError("The backup could not be opened.")

def send_backup(reason):
    """Poora data (users, wallet, lookups/history, settings, connected
    APIs) encrypted karke relay ko do; relay @panalrishubot se Roy ke
    private storage channel mein file bhej kar pin karta hai (purana DM
    pin fallback hai). Wapas (ok, message)."""
    if not BACKUP_KEY:
        return False, "Backup is off: BACKUP_KEY is not set."
    if not OTP_RELAY_SECRET:
        return False, "Backup is off: OTP_RELAY_SECRET is not set."
    ist_now = datetime.now(IST)
    with LOCK:
        d = json.loads(json.dumps(load()))
    d["admin_sessions"] = []  # session record backup mein kabhi nahi
    payload = {"app": "Rishu OSINT", "website": SITE_URL,
               "created_ist": ist_now.strftime("%Y-%m-%d %H:%M IST"),
               "reason": reason,
               "counts": {"users": len(d.get("users", [])),
                          "apis": len(d.get("apis", [])),
                          "history": len(d.get("history", [])),
                          "transactions": len(d.get("transactions", []))},
               "data": d}
    filename = "rishu-osint-backup-%s-IST.enc.json" % ist_now.strftime("%Y%m%d-%H%M")
    content = encrypt_backup(payload)
    req = urllib.request.Request(
        OTP_RELAY_URL + "/osint/backup",
        data=json.dumps({"filename": filename, "counts": payload["counts"],
                         "content_b64": base64.b64encode(content).decode()}).encode(),
        headers={"Content-Type": "application/json",
                 "x-osint-otp-secret": OTP_RELAY_SECRET},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=150) as r:
            result = json.loads(r.read().decode())
    except Exception as e:
        print("backup send failed:", type(e).__name__, flush=True)
        return False, "The backup could not be sent on Telegram. Please try again in a little while."
    if result.get("ok") is not True:
        return False, "The backup could not be sent on Telegram. Please try again in a little while."
    destination = result.get("destination") or "dm"
    with LOCK:
        d = load()
        meta = dict(d.get("backup_meta") or {})
        meta.update({"last_backup_ist": payload["created_ist"],
                     "last_backup_date": ist_now.strftime("%Y-%m-%d"),
                     "last_reason": reason,
                     "message_id": result.get("message_id"),
                     "destination": destination})
        if destination == "channel":
            meta["storage_channel"] = True
            meta["storage_channel_index_v2"] = True
        d["backup_meta"] = meta
        save(d)
    print("backup sent reason=%s destination=%s bytes=%d"
          % (reason, destination, len(content)), flush=True)
    where = ("your private storage channel" if destination == "channel"
             else "Telegram")
    return True, ("Encrypted backup sent to %s (%s). "
                  "File: %s" % (where, payload["created_ist"], filename))


def _is_empty_db(d):
    return (not d.get("users") and not d.get("apis")
            and not d.get("lookups"))

_auto_restore_last_attempt = 0.0

def auto_restore_if_empty():
    """Database khali/naya ho (koi user/API nahi) to latest pinned
    encrypted backup relay se secret ke saath lekar khud restore kar do —
    Roy/Muse ko kuch nahi karna. Data ho to kuch nahi chhuta.
    Wapas True = restore ho gaya ya zaroorat nahi thi."""
    global _auto_restore_last_attempt
    if not (BACKUP_KEY and OTP_RELAY_SECRET):
        return True
    with LOCK:
        d = load()
    if not _is_empty_db(d):
        return True
    if time.time() - _auto_restore_last_attempt < 1800:
        return False
    _auto_restore_last_attempt = time.time()
    print("empty database: auto-restore try kar raha hu", flush=True)
    req = urllib.request.Request(
        OTP_RELAY_URL + "/osint/backup/latest",
        headers={"x-osint-otp-secret": OTP_RELAY_SECRET})
    try:
        with urllib.request.urlopen(req, timeout=150) as r:
            result = json.loads(r.read().decode())
        raw = base64.b64decode(result["content_b64"], validate=True)
        payload = decrypt_backup(raw)
        new_data = payload["data"]
        if _is_empty_db(new_data) or not isinstance(new_data.get("users"), list):
            raise ValueError("backup is also empty")
    except Exception as e:
        print("auto-restore nahi hua:", type(e).__name__, flush=True)
        return False
    with LOCK:
        if not _is_empty_db(load()):  # beech mein data aa gaya ho to chhodo
            return True
        normalize(new_data)
        new_data["admin_sessions"] = []  # purana session restore se na jage
        new_data["backup_meta"] = {
            "last_backup_ist": payload.get("created_ist", ""),
            "auto_restored_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
            "restored_from": payload.get("created_ist", ""),
            "storage_channel": result.get("source") == "channel"}
        save(new_data)
    print("auto-restore ho gaya, backup date=%s users=%d" % (
        payload.get("created_ist", "?"), len(new_data.get("users", []))),
        flush=True)
    return True

def _backup_scheduler():
    """Roz subah 3 baje IST ke baad ek backup. Service us time band ho ya
    redeploy ho to uthte hi catch-up backup bhejta hai (din mein ek hi
    auto backup; fail ho to 30 minute baad dobara try)."""
    global _backup_last_attempt
    while True:
        try:
            if BACKUP_KEY and OTP_RELAY_SECRET:
                # Pehle khali DB ka auto-restore, fir hi daily backup —
                # aur khali DB ka backup kabhi auto nahi jayega, taaki
                # achha pinned backup usse dab na jaye.
                auto_restore_if_empty()
                _retry_pending_topup_bills()
                ist_now = datetime.now(IST)
                with LOCK:
                    current = load()
                    meta = current.get("backup_meta") or {}
                if _is_empty_db(current):
                    time.sleep(60)
                    continue
                # Storage channel shift: channel par pehla backup turant
                # jaye (3 baje ka wait nahi). Channel par pahunchte hi
                # backup_meta.storage_channel_index_v2 set ho jata hai, fir ye
                # dobara nahi chalta. Fail ho to 30 minute baad try.
                if (not meta.get("storage_channel_index_v2")
                        and time.time() - _backup_last_attempt >= 1800):
                    _backup_last_attempt = time.time()
                    ok, _msg = send_backup("storage-shift")
                    print("storage-shift backup ok=%s" % ok, flush=True)
                elif ist_now.hour >= BACKUP_HOUR_IST:
                    if (meta.get("last_backup_date") != ist_now.strftime("%Y-%m-%d")
                            and time.time() - _backup_last_attempt >= 1800):
                        _backup_last_attempt = time.time()
                        ok, _msg = send_backup("daily")
                        print("daily backup ok=%s" % ok, flush=True)
        except Exception as e:
            print("backup scheduler error:", type(e).__name__, flush=True)
        time.sleep(60)

def _host_is_public(host):
    """Host public internet par hai? Literal private IP, localhost aur
    private IP par resolve hone wale domain (SSRF) sab block."""
    host = (host or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        # 198.18.0.0/15 fake-IP DNS proxy range hai (kuch network par
        # har domain wahi resolve hota hai aur proxy asal site par le
        # jata hai) — use chhodo. 100.64.0.0/10 (CGNAT / Railway
        # private networking) is_global=False hai par is_private bhi
        # False, isliye alag se block. Baaki sirf global IP chalega.
        if ip.version == 4 and ip in ipaddress.ip_network("198.18.0.0/15"):
            continue
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            return False
        if not ip.is_global or ip.is_multicast:
            return False
    return True

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect sirf public host par, warna ruk jao (SSRF band)."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if parsed.scheme not in ("http", "https") or not _host_is_public(parsed.hostname):
            raise ValueError("This website redirects to a private address. Lookup stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

_SAFE_OPENER = urllib.request.build_opener(_SafeRedirect)

def fetch_json(url, headers=None, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "RishuOSINT/1.0",
                                               "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def clean_domain(v):
    v = v.strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0].split(":")[0]
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", v):
        raise ValueError("Please enter a valid domain, like example.com")
    return v

def rows(pairs):
    return [{"field": k, "value": str(v)} for k, v in pairs if v not in (None, "", [])]

# ---------------- tool runners (safe public data only) ----------------
def run_dns(v):
    d = clean_domain(v); out = []
    for t in ["A", "AAAA", "MX", "NS", "TXT", "CNAME"]:
        try:
            j = fetch_json(f"https://dns.google/resolve?name={quote(d)}&type={t}")
            for a in j.get("Answer", []):
                out.append({"field": t, "value": a.get("data", "")})
        except Exception:
            pass
    if not out:
        raise ValueError("No DNS records found for this domain.")
    return out

def run_whois(v):
    d = clean_domain(v)
    tld = d.rsplit(".", 1)[1]
    urls = [f"https://rdap.verisign.com/{tld}/v1/domain/{quote(d)}"] if tld in ("com", "net") else []
    urls.append(f"https://rdap.org/domain/{quote(d)}")
    j = None
    for url in urls:
        try:
            j = fetch_json(url); break
        except Exception:
            continue
    if not j:
        raise ValueError("WHOIS data not available for this domain.")
    pairs = [("Domain", j.get("ldhName")), ("Status", ", ".join(j.get("status", [])))]
    for e in j.get("events", []):
        pairs.append((e.get("eventAction", "event").title(), e.get("eventDate", "")[:10]))
    for ent in j.get("entities", []):
        if "registrar" in ent.get("roles", []):
            for item in ent.get("vcardArray", [[], []])[1]:
                if item[0] == "fn":
                    pairs.append(("Registrar", item[3]))
    pairs.append(("Name servers", ", ".join(n.get("ldhName", "") for n in j.get("nameservers", []))))
    return rows(pairs)

def run_ip(v):
    v = v.strip()
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        raise ValueError("Please enter a valid IP address, like 8.8.8.8")
    if not ip.is_global:
        raise ValueError("Please enter a public IP address.")
    j = fetch_json(f"https://ipwho.is/{quote(v)}")
    if not j.get("success", True):
        raise ValueError(j.get("message", "IP not found."))
    conn = j.get("connection", {})
    return rows([("IP", j.get("ip")), ("Type", j.get("type")), ("Country", j.get("country")),
                 ("Region", j.get("region")), ("City", j.get("city")), ("PIN", j.get("postal")),
                 ("Latitude", j.get("latitude")), ("Longitude", j.get("longitude")),
                 ("ISP", conn.get("isp")), ("Organisation", conn.get("org")), ("ASN", conn.get("asn"))])

def run_reverse_dns(v):
    v = v.strip()
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        raise ValueError("Please enter a valid IP address, like 8.8.8.8")
    if not ip.is_global:
        raise ValueError("Please enter a public IP address.")
    ptr = ip.reverse_pointer
    try:
        j = fetch_json(f"https://dns.google/resolve?name={quote(ptr)}&type=PTR")
        hosts = [a.get("data", "").rstrip(".") for a in j.get("Answer", [])]
    except Exception:
        hosts = []
    if not hosts:
        raise ValueError("No reverse DNS (PTR) record found for this IP.")
    return rows([("IP", v), ("Hostname", hosts[0]), ("All PTR records", ", ".join(hosts))])

def run_mac(v):
    mac = v.strip().upper().replace("-", ":").replace(".", ":")
    if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        raise ValueError("Please enter a valid MAC address, like AA:BB:CC:DD:EE:FF")
    req = urllib.request.Request(f"https://api.macvendors.com/{quote(mac)}",
                                 headers={"User-Agent": "RishuOSINT/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            vendor = r.read().decode("utf-8", "replace").strip()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError("Vendor not found for this MAC address.")
        raise
    if not vendor:
        raise ValueError("Vendor not found for this MAC address.")
    return rows([("MAC address", mac), ("Vendor / manufacturer", vendor), ("OUI prefix", mac[:8])])

def run_ssl(v):
    d = clean_domain(v)
    for _try in range(2):  # crt.sh kabhi-kabhi 502 deta hai, ek retry
        try:
            certs = fetch_json(f"https://crt.sh/?q={quote(d)}&output=json", timeout=15)
            exact = [c for c in certs if d in (c.get("name_value", "").split("\n"))]
            pick = max(exact or certs, key=lambda c: c.get("not_after", ""))
            return rows([("Domain", d), ("Issued to", pick.get("common_name")),
                         ("Issuer", pick.get("issuer_name")), ("Valid from", pick.get("not_before")),
                         ("Valid till", pick.get("not_after")), ("Certificate ID", pick.get("id"))])
        except Exception:
            continue
    if not _host_is_public(d):
        raise ValueError("SSL data not available for this domain.")
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((d, 443), timeout=10) as sock:
            with ctx.wrap_socket(sock, server_hostname=d) as ss:
                cert = ss.getpeercert()
    except Exception:
        raise ValueError("SSL certificate could not be checked for this domain.")
    def flat(x):
        return ", ".join(f"{k}={val}" for part in x for k, val in part)
    return rows([("Domain", d), ("Issued to", flat(cert.get("subject", []))),
                 ("Issuer", flat(cert.get("issuer", []))), ("Valid from", cert.get("notBefore")),
                 ("Valid till", cert.get("notAfter")), ("Serial", cert.get("serialNumber"))])

def run_headers(v):
    v = v.strip()
    if not v.startswith(("http://", "https://")):
        v = "https://" + v
    parsed = urlparse(v)
    host = parsed.hostname or ""
    clean_domain(host)
    if parsed.port not in (None, 80, 443) or not _host_is_public(host):
        raise ValueError("Please enter a public website address.")
    v = f"{parsed.scheme}://{host}{parsed.path or '/'}" + \
        (f"?{parsed.query}" if parsed.query else "")
    req = urllib.request.Request(v, method="HEAD", headers={"User-Agent": "RishuOSINT/1.0"})
    try:
        with _SAFE_OPENER.open(req, timeout=12) as r:
            return rows([("URL", r.geturl()), ("Status", r.status)] + list(r.headers.items()))
    except urllib.error.HTTPError as e:
        return rows([("URL", v), ("Status", e.code)] + list(e.headers.items()))

def run_ifsc(v):
    code = v.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", code):
        raise ValueError("Please enter a valid IFSC code.")
    j = fetch_json(f"https://ifsc.razorpay.com/{code}")
    return rows([(k.title(), val) for k, val in j.items()])

def run_bin(v):
    digits = re.sub(r"[\s-]", "", v.strip())
    if not re.fullmatch(r"[0-9]{6,8}", digits):
        raise ValueError("Enter only the first 6-8 digits of the card. Never enter the full card number.")
    try:
        j = fetch_json(f"https://lookup.binlist.net/{digits}",
                       headers={"Accept-Version": "3"}, timeout=12)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError("No information found for this BIN.")
        raise ValueError("BIN service is busy right now. Your money was refunded, please try again.")
    bank = j.get("bank", {}) or {}
    country = j.get("country", {}) or {}
    if not any([j.get("scheme"), j.get("type"), j.get("brand"),
                bank.get("name"), country.get("name")]):
        raise ValueError("No information found for this BIN.")
    return rows([("BIN", digits), ("Scheme / brand", j.get("scheme")), ("Type", j.get("type")),
                 ("Category", j.get("brand")), ("Prepaid", j.get("prepaid")),
                 ("Bank", bank.get("name")), ("Bank city", bank.get("city")),
                 ("Country", country.get("name")), ("Currency", country.get("currency"))])

def run_pin(v):
    pin = v.strip()
    if not re.fullmatch(r"[1-9][0-9]{5}", pin):
        raise ValueError("Please enter a valid 6-digit PIN code.")
    try:
        j = fetch_json(f"https://api.postalpincode.in/pincode/{pin}")
        offices = (j[0].get("PostOffice") or []) if j else []
    except Exception:
        offices = []
    if not offices:
        try:
            z = fetch_json(f"https://api.zippopotam.us/in/{pin}")
        except Exception:
            raise ValueError("No post office found for this PIN code.")
        return rows([("PIN code", z.get("post code")), ("Country", z.get("country"))] +
                    [(pl.get("place name"), f"{pl.get('state','')} ({pl.get('latitude','')}, {pl.get('longitude','')})")
                     for pl in z.get("places", [])])
    return [{"field": o.get("Name", ""),
             "value": f"{o.get('District','')}, {o.get('State','')} ({o.get('BranchType','')})"}
            for o in offices[:30]]

def run_country(v):
    name = v.strip()
    if not re.fullmatch(r"[A-Za-z .'-]{2,60}", name):
        raise ValueError("Please enter a country name, like India.")
    try:
        j = fetch_json(f"https://countries.dev/name/{quote(name)}")
    except urllib.error.HTTPError:
        raise ValueError("Country not found. Check the spelling.")
    if not isinstance(j, list) or not j:
        raise ValueError("Country not found. Check the spelling.")
    c = next((x for x in j if (x.get("name") or "").lower() == name.lower()), j[0])
    currencies = ", ".join(f"{cur.get('code','')} ({cur.get('name','')})"
                           for cur in (c.get("currencies") or []))
    languages = ", ".join(lang.get("name", "") for lang in (c.get("languages") or []))
    calling = ", ".join("+" + str(x).lstrip("+") for x in (c.get("callingCodes") or []))
    return rows([("Country", c.get("name")), ("Capital", c.get("capital")),
                 ("Region", c.get("region")), ("Sub-region", c.get("subregion")),
                 ("Population", c.get("population")), ("Currency", currencies),
                 ("Languages", languages), ("Calling code", calling),
                 ("Country code", c.get("alpha2Code")),
                 ("Timezones", ", ".join((c.get("timezones") or [])[:4]))])

def run_username(v):
    u = v.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,39}", u):
        raise ValueError("Please enter a valid username.")
    sites = [("GitHub", f"https://github.com/{u}"), ("GitLab", f"https://gitlab.com/{u}"),
             ("Dev.to", f"https://dev.to/{u}"), ("npm", f"https://www.npmjs.com/~{u}")]
    out = []
    for name, url in sites:
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                out.append({"field": name, "value": f"Exists — {url}" if r.status == 200 else f"HTTP {r.status}"})
        except urllib.error.HTTPError as e:
            out.append({"field": name, "value": "Not found" if e.code == 404 else f"HTTP {e.code}"})
        except Exception:
            out.append({"field": name, "value": "Could not check"})
    if all(x["value"] == "Could not check" for x in out):
        raise ValueError("Username check could not be completed right now.")
    return out

def run_github(v):
    u = v.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", u):
        raise ValueError("Please enter a valid GitHub username.")
    try:
        j = fetch_json(f"https://api.github.com/users/{quote(u)}",
                       headers={"Accept": "application/vnd.github+json"})
        return rows([("Username", j.get("login")), ("Name", j.get("name")), ("Type", j.get("type")),
                     ("Public repos", j.get("public_repos")), ("Followers", j.get("followers")),
                     ("Following", j.get("following")), ("Location", j.get("location")),
                     ("Company", j.get("company")), ("Blog / website", j.get("blog")),
                     ("Account created", (j.get("created_at") or "")[:10]),
                     ("Profile", j.get("html_url"))])
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError("GitHub user not found.")
    except Exception:
        pass
    # API rate-limited: fall back to the public profile page
    req = urllib.request.Request(f"https://github.com/{quote(u)}",
                                 headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            page_html = r.read(400000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError("GitHub user not found.")
        raise ValueError("GitHub service is busy right now. Your money was refunded, please try again.")
    title = re.search(r"<title>([^<]*)</title>", page_html)
    desc = re.search(r'property="og:description" content="([^"]*)"', page_html)
    name = ""
    if title:
        m = re.match(r"[^\(]*\(([^)]*)\)", html.unescape(title.group(1)))
        name = m.group(1) if m else ""
    repos = ""
    if desc:
        m = re.search(r"has ([0-9,]+) repositories", html.unescape(desc.group(1)))
        repos = m.group(1) if m else ""
    return rows([("Username", u), ("Name", name), ("Public repos", repos),
                 ("Profile", f"https://github.com/{u}")])

GST_STATES = {"01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
              "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
              "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
              "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
              "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
              "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
              "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka",
              "30": "Goa", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
              "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh"}

def run_gstin(v):
    g = v.strip().upper().replace(" ", "")
    if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", g):
        raise ValueError("GSTIN format is not valid. It should look like 22AAAAA0000A1Z5.")
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    for i, ch in enumerate(g[:14]):
        prod = chars.index(ch) * (1 if i % 2 == 0 else 2)
        total += prod // 36 + prod % 36
    check = chars[(36 - total % 36) % 36]
    valid = check == g[14]
    return rows([("GSTIN", g), ("Format", "Valid format"),
                 ("Checksum", "Valid ✓" if valid else "Invalid ✗ — check the last character"),
                 ("State code", g[:2]), ("State", GST_STATES.get(g[:2], "Unknown state code")),
                 ("PAN part", g[2:12]), ("Entity code", g[12]),
                 ("Note", "Format + checksum check only. For official status use the GST portal.")])

def run_email(v):
    e = v.strip().lower()
    if not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", e):
        raise ValueError("Please enter a valid email address.")
    domain = e.split("@")[1]
    mx = []
    try:
        j = fetch_json(f"https://dns.google/resolve?name={quote(domain)}&type=MX")
        mx = [a.get("data", "") for a in j.get("Answer", [])]
    except Exception:
        pass
    return rows([("Email", e), ("Format", "Valid format"), ("Domain", domain),
                 ("MX records", ", ".join(mx) if mx else "None found"),
                 ("Can receive mail", "Yes (MX found)" if mx else "Probably not (no MX record)")])

RUNNERS = {"dns-lookup": run_dns, "whois": run_whois, "ip-info": run_ip, "ssl-check": run_ssl,
           "http-headers": run_headers, "ifsc-lookup": run_ifsc, "pin-lookup": run_pin,
           "username-check": run_username, "reverse-dns": run_reverse_dns, "mac-vendor": run_mac,
           "bin-lookup": run_bin, "country-info": run_country, "github-profile": run_github,
           "gstin-check": run_gstin, "email-check": run_email}

def is_private_host(host):
    if host in ("localhost",) or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False

def run_custom_api(api, value):
    """Call an admin-connected API. Key stays server-side."""
    url = api["url"].replace("{input}", quote(value.strip(), safe=""))
    parsed = urlparse(url)
    if (parsed.scheme != "https" or not parsed.hostname
            or parsed.port not in (None, 443)
            or is_private_host(parsed.hostname)
            or not _host_is_public(parsed.hostname)):
        raise ValueError("This API is not configured safely. Please contact support.")
    headers = {}
    key = api.get("key", "")
    if key:
        mode = api.get("auth", "header")
        if mode == "bearer":
            headers["Authorization"] = "Bearer " + key
        elif mode == "query":
            sep = "&" if "?" in url else "?"
            url = url + sep + quote(api.get("key_name") or "api_key") + "=" + quote(key)
        else:
            headers[api.get("key_name") or "X-API-Key"] = key
    req = urllib.request.Request(url, headers={"User-Agent": "RishuOSINT/1.0",
                                               "Accept": "application/json", **headers})
    with _SAFE_OPENER.open(req, timeout=15) as r:
        body = r.read(200000).decode("utf-8", "replace")
    if key and key in body:  # API key galti se response mein echo ho to hatao
        body = body.replace(key, "••••")
    try:
        data = json.loads(body)
    except Exception:
        return [{"field": "Response", "value": body[:2000]}], body[:5000]
    flat = []
    def walk(prefix, obj, depth=0):
        if depth > 3 or len(flat) > 60:
            return
        if isinstance(obj, dict):
            for k, val in obj.items():
                walk(f"{prefix}{k}.", val, depth + 1) if isinstance(val, (dict, list)) \
                    else flat.append({"field": (prefix + k), "value": str(val)})
        elif isinstance(obj, list):
            for i, val in enumerate(obj[:20]):
                walk(f"{prefix}{i}.", val, depth + 1) if isinstance(val, (dict, list)) \
                    else flat.append({"field": f"{prefix}{i}", "value": str(val)})
        else:
            flat.append({"field": prefix.rstrip("."), "value": str(obj)})
    walk("", data)
    return flat or [{"field": "Response", "value": body[:2000]}], json.dumps(data, indent=2)[:8000]

def tool_price(d, tool):
    if tool["slug"] in d["tool_prices"]:
        return max(0, int(d["tool_prices"][tool["slug"]]))
    return max(0, int(tool.get("price", 100)))

def all_tools(d, include_off=False):
    tools = []
    for t in BUILTIN_TOOLS:
        x = dict(t)
        x["price_paise"] = tool_price(d, x)
        x["cat_slug"] = CAT_BY_NAME[x["cat"]]["slug"]
        x["off"] = x["slug"] in d["tool_off"]
        tools.append(x)
    for api in d["apis"]:
        cat = api.get("cat") if api.get("cat") in CAT_BY_NAME else "Business & Verification"
        x = {"slug": "api-" + api["id"], "name": api["name"], "cat": cat,
             "cat_slug": CAT_BY_NAME[cat]["slug"], "icon": "🔌",
             "desc": api.get("desc", "Connected API tool."),
             "input": api.get("input_label", "Input"), "plan": api.get("plan", "free"),
             "price": int(api.get("price_paise", 200)), "off": not api.get("enabled", True)}
        x["price_paise"] = tool_price(d, x)
        tools.append(x)
    return tools if include_off else [t for t in tools if not t["off"]]

def find_user(d, uid):
    return next((x for x in d["users"] if x["id"] == uid), None)

# ---------------- Google login (OAuth 2.0) ----------------
def google_creds(d):
    """Env pehle, phir admin panel wali settings. Dono khali = setup pending."""
    cid = GOOGLE_CLIENT_ID or str(d["settings"].get("google_client_id", "")).strip()
    sec = GOOGLE_CLIENT_SECRET or str(d["settings"].get("google_client_secret", "")).strip()
    return cid, sec

def google_redirect_uri():
    # Google par yehi exact URI register hota hai, isliye hamesha SITE_URL se
    return SITE_URL + "/auth/google/callback"

def google_login_user(d, profile):
    """Google profile se user dhundo/banao. Returns (uid, is_new, bonus_paise).
    - Pehle google_sub se, phir email se purana account link hota hai
      (wallet/bonus bilkul nahi badalta, bonus dobara nahi milta).
    - Bilkul naya user bane to welcome bonus (₹10) milta hai.
    Caller ko LOCK ke andar load/save karna hai."""
    sub = str(profile.get("sub", "")).strip()
    email = str(profile.get("email", "")).strip().lower()
    name = (str(profile.get("name", "")).strip()[:60]
            or email.split("@")[0][:60] or "User")
    me = next((x for x in d["users"] if sub and x.get("google_sub") == sub), None)
    if me is None and email:
        me = find_user(d, email)
    if me is not None:
        if sub and me.get("google_sub") != sub:
            me["google_sub"] = sub
        me["auth"] = "google+password" if me.get("hash") else "google"
        if not me.get("name"):
            me["name"] = name
        return me["id"], False, 0
    # Naya account: id = Google email. Password random hai (kisi ko pata
    # nahi), isliye password-login is account par kaam nahi karega.
    salt, h = hash_pw(secrets.token_urlsafe(32))
    bonus = welcome_bonus_paise(d)
    d["users"].append({"id": email, "name": name, "salt": salt, "hash": h,
                       "plan": "free", "wallet_paise": bonus,
                       "bonus_given": True, "auth": "google",
                       "google_sub": sub})
    d["transactions"].append({"id": secrets.token_hex(4), "user": email,
                              "amount": bonus, "type": "bonus",
                              "note": "Welcome bonus (Google sign up)",
                              "time": now_iso()})
    return email, True, bonus

GOOGLE_G_SVG = ('<svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">'
  '<path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.6-.4-3.9z"/>'
  '<path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/>'
  '<path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z"/>'
  '<path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C36.9 39.2 44 34 44 24c0-1.3-.1-2.6-.4-3.9z"/></svg>')

def google_button_html(signup, bonus):
    label = (f"Sign up with Google &amp; get {bonus} bonus" if signup
             else "Continue with Google")
    return (f'<a class="gbtn" href="/auth/google">{GOOGLE_G_SVG}'
            f'<span>{label}</span></a>'
            '<div class="divider"><span>or use email &amp; password</span></div>')

# ---------------- Gmail OTP login (OTT MARKET store wala standard) ----------------
# Sirf asli Gmail chalega: temp/disposable mail block, ek Gmail = ek
# account (dots/+tag wale roop bhi wahi account), OTP 5 minute, server
# par sirf HMAC hash, galat try limit, resend gap, rate limit, honeypot.
DISPOSABLE_DOMAINS = {
    'tempmail.com', 'temp-mail.org', 'temp-mail.io', '10minutemail.com',
    '10minutemail.net', 'guerrillamail.com', 'guerrillamail.net',
    'guerrillamail.org', 'sharklasers.com', 'mailinator.com',
    'mailinator.net', 'yopmail.com', 'yopmail.net', 'throwawaymail.com',
    'fakeinbox.com', 'getnada.com', 'nada.email', 'maildrop.cc',
    'dispostable.com', 'mintemail.com', 'mytemp.email', 'tempmailo.com',
    'tempinbox.com', 'burnermail.io', 'mailnesia.com', 'trashmail.com',
    'trashmail.net', 'wegwerfmail.de', 'emailondeck.com', 'moakt.com',
    'mohmal.com', 'anonbox.net', 'spamgourmet.com', 'mailcatch.com',
    'inboxbear.com', 'fakemail.net', 'generator.email',
    'tempmailaddress.com', 'disposablemail.com', 'mailtemp.net',
    'tmpmail.org', 'tmpmail.net', 'tmail.ws', 'luxusmail.org',
    'mailforspam.com', 'spambox.us', 'tempmail.plus', 'fexpost.com',
    'mailbox.in.ua', 'dropmail.me', 'harakirimail.com', 'inboxkitten.com',
    'getairmail.com'}
EMAIL_OTP_TTL = 300        # 5 minute
EMAIL_OTP_MAX_TRIES = 5    # itni galat try par OTP band
EMAIL_OTP_RESEND_GAP = 60  # dobara OTP mangne se pehle 1 minute
_email_otp_challenges = {}  # canonical email -> {hash, exp, tries, last_sent, name}
_email_otp_req_hits = {}    # "ip:.." / "email:.." -> [timestamps]
_email_otp_verify_hits = {}  # ip -> [timestamps]

def normalize_email(raw):
    email = str(raw or "").strip().lower()[:120]
    if not re.fullmatch(r"[a-z0-9][a-z0-9._%+-]*@[a-z0-9.-]+\.[a-z]{2,}", email):
        return None
    return email

def canonical_email(email):
    """Gmail ki pehchan: dots aur +tag hata kar ek hi account, taaki ek
    hi Gmail se kai account (aur kai welcome bonus) na ban sakein."""
    local, _, domain = str(email or "").partition("@")
    if domain in ("gmail.com", "googlemail.com"):
        return local.split("+")[0].replace(".", "") + "@gmail.com"
    return str(email or "")

def email_login_check(raw):
    """Wapas (email, canonical, error). Error khali = Gmail theek hai."""
    email = normalize_email(raw)
    if not email:
        return None, None, "Please enter a correct email address."
    domain = email.split("@")[1]
    if domain in DISPOSABLE_DOMAINS:
        return None, None, ("Temporary email addresses are not allowed. "
                            "Please use your real Gmail address.")
    if domain not in ("gmail.com", "googlemail.com"):
        return None, None, ("Only Gmail addresses can sign in with OTP. "
                            "Please use your Gmail address "
                            "(like yourname@gmail.com).")
    canon = canonical_email(email)
    if len(canon.split("@")[0]) < 1:
        return None, None, "Please enter a correct Gmail address."
    return email, canon, ""

def find_user_by_email(d, email):
    """Account dhundo email ke canonical roop se (dots/+tag = wahi user,
    wallet/bonus dobara nahi banta)."""
    canon = canonical_email(str(email or "").strip().lower())
    if "@" not in canon:
        return None
    return next((x for x in d["users"]
                 if "@" in str(x.get("id", ""))
                 and canonical_email(x["id"]) == canon), None)

def _settings_secret_base():
    # Admin panel wali keys isi se encrypt hoti hain. SECRET_KEY env ho
    # to wahi, warna BACKUP_KEY (dono Railway env mein pakke rehte hain,
    # redeploy par nahi badalte). Dono na hon to is process ka SECRET —
    # restart par key dobara dalni padegi, crash kabhi nahi hoga.
    return (os.environ.get("SECRET_KEY", "").strip() or BACKUP_KEY
            or SECRET)

def encrypt_secret(plain):
    """Admin panel ki key DB mein encrypted save hoti hai, plain kabhi
    nahi (ChaCha20 + HMAC, backup wala hi tareeka)."""
    if not plain:
        return ""
    base = _settings_secret_base().encode()
    enc_key = hashlib.sha256(b"rishu-osint-settings-enc:" + base).digest()
    mac_key = hashlib.sha256(b"rishu-osint-settings-mac:" + base).digest()
    nonce = secrets.token_bytes(12)
    cipher = _chacha20(enc_key, nonce, str(plain).encode())
    mac = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
    return ".".join(["v1", b64(nonce), b64(mac), b64(cipher)])

def decrypt_secret(stored):
    if not stored or not isinstance(stored, str):
        return ""
    parts = stored.split(".")
    if len(parts) != 4 or parts[0] != "v1":
        return ""
    try:
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        nonce, mac, cipher = pad(parts[1]), pad(parts[2]), pad(parts[3])
        base = _settings_secret_base().encode()
        enc_key = hashlib.sha256(b"rishu-osint-settings-enc:" + base).digest()
        mac_key = hashlib.sha256(b"rishu-osint-settings-mac:" + base).digest()
        expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
        if len(nonce) != 12 or not hmac.compare_digest(mac, expected):
            return ""  # secret badal gaya ho to key dobara dalni padegi
        return _chacha20(enc_key, nonce, cipher).decode()
    except Exception:
        return ""

def mask_secret(plain):
    return ("••••" + str(plain)[-4:]) if plain else ""

def email_settings(d):
    """Email OTP setup ka asal roop: admin panel wali value pehle, khali
    ho to env fallback (EMAIL_PROVIDER / EMAIL_API_KEY / EMAIL_FROM)."""
    s = d["settings"]
    try:
        port = int(str(s.get("smtp_port", "")).strip() or SMTP_PORT or 587)
    except ValueError:
        port = 587
    return {
        "provider": (str(s.get("email_provider", "")).strip().lower()
                     or EMAIL_PROVIDER),
        "api_key": decrypt_secret(s.get("email_api_key_enc", "")) or EMAIL_API_KEY,
        "from": str(s.get("email_from", "")).strip() or EMAIL_FROM,
        "from_name": (str(s.get("email_from_name", "")).strip()
                      or EMAIL_FROM_NAME
                      or str(s.get("site_name", "Rishu OSINT"))),
        "smtp_host": str(s.get("smtp_host", "")).strip() or SMTP_HOST,
        "smtp_port": min(65535, max(1, port)),
        "smtp_user": str(s.get("smtp_user", "")).strip() or SMTP_USER,
        "smtp_pass": decrypt_secret(s.get("smtp_pass_enc", "")) or SMTP_PASS,
        "smtp_secure": str(s.get("smtp_secure", "")).strip() == "1" or SMTP_SECURE,
    }

def email_otp_ready(d):
    if EMAIL_OTP_MOCK:
        return True
    s = email_settings(d)
    if not normalize_email(s["from"]):
        return False
    if s["provider"] in ("brevo", "resend", "sendgrid"):
        return bool(s["api_key"])
    if s["provider"] == "smtp":
        return bool(s["smtp_host"] and s["smtp_user"] and s["smtp_pass"])
    return False

def _email_otp_hash(canon, otp):
    return hmac.new(SECRET.encode(), f"email-otp:{canon}:{otp}".encode(),
                    hashlib.sha256).hexdigest()

def _rate_peek(store, key, limit, window):
    now = time.time()
    hits = [t for t in store.get(key, []) if now - t < window]
    store[key] = hits
    return len(hits) < limit

def _rate_hit(store, key, window):
    now = time.time()
    hits = [t for t in store.get(key, []) if now - t < window]
    hits.append(now)
    store[key] = hits
    if len(store) > 1000:  # memory bounded rakho
        for k in [k for k, v in store.items()
                  if not v or now - v[-1] >= window]:
            store.pop(k, None)

def _send_otp_email(d, to_email, otp):
    """OTP email bhejo: Brevo / Resend / SendGrid API key se, ya SMTP.
    Key kabhi log nahi hoti. True = bhej diya."""
    if EMAIL_OTP_MOCK:
        return True  # sirf local test, asal email nahi jata
    s = email_settings(d)
    site = str(d["settings"].get("site_name", "Rishu OSINT"))
    subject = f"{otp} is your {site} sign-in code"
    text = (f"Hello,\n\nYour {site} sign-in code is: {otp}\n\n"
            "This code will expire in 5 minutes. If you did not ask for "
            "this code, please ignore this email and do not share the "
            f"code with anyone.\n\n- {site}")
    try:
        if s["provider"] == "smtp":
            import smtplib
            from email.message import EmailMessage
            msg = EmailMessage()
            msg["From"] = f"{s['from_name']} <{s['from']}>"
            msg["To"] = to_email
            msg["Subject"] = subject
            msg.set_content(text)
            if s["smtp_secure"] or s["smtp_port"] == 465:
                server = smtplib.SMTP_SSL(s["smtp_host"], s["smtp_port"],
                                          timeout=12)
            else:
                server = smtplib.SMTP(s["smtp_host"], s["smtp_port"],
                                      timeout=12)
                server.starttls()
            with server:
                server.login(s["smtp_user"], s["smtp_pass"])
                server.send_message(msg)
            return True
        if s["provider"] == "brevo":
            url = "https://api.brevo.com/v3/smtp/email"
            headers = {"Content-Type": "application/json",
                       "api-key": s["api_key"]}
            body = {"sender": {"name": s["from_name"], "email": s["from"]},
                    "to": [{"email": to_email}], "subject": subject,
                    "textContent": text}
        elif s["provider"] == "resend":
            url = "https://api.resend.com/emails"
            headers = {"Content-Type": "application/json",
                       "Authorization": "Bearer " + s["api_key"]}
            body = {"from": f"{s['from_name']} <{s['from']}>",
                    "to": [to_email], "subject": subject, "text": text}
        elif s["provider"] == "sendgrid":
            url = "https://api.sendgrid.com/v3/mail/send"
            headers = {"Content-Type": "application/json",
                       "Authorization": "Bearer " + s["api_key"]}
            body = {"personalizations": [{"to": [{"email": to_email}]}],
                    "from": {"email": s["from"], "name": s["from_name"]},
                    "subject": subject,
                    "content": [{"type": "text/plain", "value": text}]}
        else:
            return False
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=12) as r:
            return 200 <= r.status < 300
    except Exception as e:
        print("otp email send failed:", type(e).__name__, flush=True)
        return False

def email_otp_login_user(d, email, name=""):
    """OTP verify ke baad user dhundo/banao. Returns (uid, is_new, bonus).
    Purana user (dots/+tag wala roop bhi) usi account/wallet mein login
    hota hai, bonus dobara nahi. Naya user = account + welcome bonus
    (sirf ek baar). Caller ko LOCK ke andar load/save karna hai."""
    canon = canonical_email(email)
    me = find_user_by_email(d, email)
    if me is not None:
        if not me.get("name") and name:
            me["name"] = name[:60]
        if "google" not in str(me.get("auth", "")):
            me["auth"] = "email-otp+password" if me.get("hash") else "email-otp"
        return me["id"], False, 0
    # Naya account: id = canonical Gmail. Password random hai (kisi ko
    # pata nahi), password-login is account par kaam nahi karega.
    salt, h = hash_pw(secrets.token_urlsafe(32))
    bonus = welcome_bonus_paise(d)
    d["users"].append({"id": canon,
                       "name": (name or canon.split("@")[0])[:60],
                       "salt": salt, "hash": h, "plan": "free",
                       "wallet_paise": bonus, "bonus_given": True,
                       "auth": "email-otp"})
    d["transactions"].append({"id": secrets.token_hex(4), "user": canon,
                              "amount": bonus, "type": "bonus",
                              "note": "Welcome bonus (Gmail OTP sign up)",
                              "time": now_iso()})
    return canon, True, bonus

def email_otp_form_html(d, signup, bonus):
    """Login/signup page par Gmail OTP wala hissa. Key set na ho to
    button saaf bolta hai email sign-in is being set up."""
    ready = email_otp_ready(d)
    form_ts = int(time.time() * 1000)
    note = ("" if ready else
            '<p class="banner banner-blue">📧 Email sign-in is being set '
            'up. Please sign in with email and password for now.</p>')
    label = (f"Sign up with Gmail OTP &amp; get {bonus} bonus" if signup
             else "Send OTP to my Gmail") if ready else \
        "Email sign-in is being set up"
    return f"""{note}
<form method="post" action="/auth/email-otp/request">
<input type="hidden" name="next" value="{'signup' if signup else 'login'}">
<input type="hidden" name="form_ts" value="{form_ts}">
<label style="display:none">Website<input name="website" tabindex="-1" autocomplete="off"></label>
{'<label>Your name<input name="name"></label>' if signup else ''}
<label>Your Gmail address<input name="email" type="email" required
placeholder="yourname@gmail.com" autocomplete="email"></label>
<label style="display:flex;gap:8px;align-items:center;font-weight:400">
<input type="checkbox" name="remember" value="1" checked style="width:auto;margin:0">
Remember me — agli baar automatic login (90 din)</label>
<button class="btn" style="width:100%">📧 {label}</button>
<p class="small">We will send a 6-digit OTP to your Gmail. Only Gmail
addresses work — temporary email is not allowed. The OTP is valid for
5 minutes.</p></form>
<div class="divider"><span>or</span></div>"""

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:system-ui,'Segoe UI',Roboto,Arial,sans-serif;background:#eef3fa;color:#14213d}
a{color:#0b5ed7;text-decoration:none}h1,h2,h3{color:#0a1f44}
header{position:sticky;top:0;z-index:20;background:#071633;color:#fff;box-shadow:0 2px 14px rgba(7,22,51,.25)}
.hwrap{max-width:1160px;margin:auto;padding:13px 18px;display:flex;align-items:center;gap:18px}
.logo{font-weight:800;font-size:21px;color:#fff;display:flex;align-items:center;gap:9px}
.logo-badge{background:#1473ff;color:#fff;width:36px;height:36px;border-radius:10px;display:grid;place-items:center;font-size:18px}
.logo span{color:#6db3ff}nav.main{margin-left:auto;display:flex;gap:20px;align-items:center}
nav.main a{color:#dbe7fb;font-weight:600;font-size:15px}nav.main a:hover{color:#fff}
.btn{background:#1473ff;color:#fff!important;border:0;padding:11px 20px;border-radius:11px;font-weight:700;cursor:pointer;display:inline-block;font-size:15px}
.btn:hover{background:#0b5ed7}.btn2{background:#fff;color:#0a1f44!important;border:1.5px solid #c9d8f2}
.btn-ghost{background:transparent;color:#dbe7fb!important;border:1.5px solid #33507f}
.wallet-pill{background:#0d2b22;color:#4ade80;border:1px solid #166534;padding:7px 13px;border-radius:99px;font-weight:800;font-size:14px}
.burger{background:transparent;border:0;color:#fff;font-size:26px;cursor:pointer;padding:4px 8px;margin-left:auto;display:none}
.drawer{position:fixed;top:0;right:-300px;width:280px;height:100%;background:#071633;color:#fff;z-index:40;transition:right .25s;padding:22px;box-shadow:-6px 0 24px rgba(0,0,0,.35)}
.drawer.open{right:0}.drawer a{display:block;color:#dbe7fb;padding:12px 4px;font-weight:600;border-bottom:1px solid #16305e}
.drawer .btn{margin-top:14px;text-align:center}.drawer .close{float:right;background:none;border:0;color:#fff;font-size:24px;cursor:pointer}
.overlay{position:fixed;inset:0;background:rgba(4,12,30,.55);z-index:35;display:none}.overlay.open{display:block}
.hero{background:linear-gradient(160deg,#071633 0%,#0a2a5e 70%,#0d3a7d 100%);color:#fff;text-align:center;padding:64px 18px 56px}
.hero h1{color:#fff;font-size:44px;margin:16px auto 12px;max-width:820px;line-height:1.15}
.hero p{color:#bcd2f5;font-size:18px;max-width:680px;margin:0 auto 26px}
.badge{display:inline-block;background:rgba(20,115,255,.18);border:1px solid #2f6fd6;color:#9cc6ff;padding:7px 16px;border-radius:99px;font-weight:700;font-size:14px}
.hero .btn{padding:14px 28px;font-size:16px;margin:4px}.hero .btn2{background:transparent;color:#fff!important;border-color:#4a74b8}
.chips{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:34px}
.chip{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.22);color:#e6efff;padding:9px 16px;border-radius:99px;font-weight:700;font-size:14px}
main{max-width:1160px;margin:auto;padding:36px 18px 64px}
.sec-head{text-align:center;margin:26px 0 8px}.sec-head h2{font-size:30px;margin:6px 0}.sec-head p{color:#5a6b8c}
.kicker{color:#1473ff;font-weight:800;text-transform:uppercase;letter-spacing:1.6px;font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(255px,1fr));gap:18px;margin-top:22px}
.card{background:#fff;border:1px solid #dde7f5;border-radius:18px;padding:22px;box-shadow:0 3px 14px rgba(10,31,68,.06)}
.card h3{margin:10px 0 6px;font-size:18px}.card p{color:#5a6b8c;line-height:1.5}
.tile{width:52px;height:52px;border-radius:14px;background:#e3eeff;display:grid;place-items:center;font-size:26px}
.price-pill{display:inline-block;background:#e6f7ec;color:#14804a;font-weight:800;padding:4px 12px;border-radius:99px;font-size:14px}
.tool-top{display:flex;justify-content:space-between;align-items:flex-start}
.cat{color:#1473ff;font-size:12px;font-weight:800;text-transform:uppercase;letter-spacing:1px}
.cat-card{cursor:pointer}.cat-card:hover{border-color:#1473ff}.cat-card .count{color:#14804a;font-weight:800}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px;margin-top:22px}
.step-num{width:44px;height:44px;border-radius:50%;background:#1473ff;color:#fff;font-weight:800;font-size:19px;display:grid;place-items:center}
.banner{background:#e6f7ec;border:1.5px solid #86d8a8;border-radius:16px;padding:18px 22px;margin-top:22px;color:#0d5c34;font-weight:600}
.banner-blue{background:#e3eeff;border-color:#9cc6ff;color:#0a3a7d}
details.faq{background:#fff;border:1px solid #dde7f5;border-radius:14px;padding:16px 20px;margin-top:12px}
details.faq summary{font-weight:700;color:#0a1f44;cursor:pointer}details.faq p{color:#5a6b8c;line-height:1.6}
input,select,textarea{width:100%;padding:12px;border-radius:11px;border:1.5px solid #c9d8f2;background:#fff;color:#14213d;margin:6px 0 14px;font-size:15px}
label{font-size:14px;font-weight:600;color:#33456b}
.box{max-width:460px;margin:34px auto;background:#fff;border:1px solid #dde7f5;border-radius:18px;padding:28px;box-shadow:0 6px 24px rgba(10,31,68,.08)}
table{width:100%;border-collapse:collapse;margin-top:14px;background:#fff;border-radius:14px;overflow:hidden}
td,th{border-bottom:1px solid #e4ecf8;padding:10px 12px;text-align:left;word-break:break-word;font-size:14px}
th{background:#f2f7ff;color:#0a1f44}
pre{background:#071633;color:#cfe3ff;border-radius:14px;padding:16px;overflow:auto;max-height:420px}
.err{background:#fdecec;border:1.5px solid #f3b3b3;color:#8c1d1d;padding:13px 16px;border-radius:12px}
.ok{background:#e6f7ec;border:1.5px solid #86d8a8;color:#0d5c34;padding:13px 16px;border-radius:12px}
.small{font-size:13px;color:#5a6b8c}.search{max-width:540px;margin:16px auto;display:block}
.balance{font-size:42px;font-weight:800;color:#0a1f44}
.gbtn{display:flex;align-items:center;justify-content:center;gap:11px;width:100%;padding:13px 18px;background:#fff;color:#14213d!important;border:1.5px solid #c9d8f2;border-radius:11px;font-weight:700;font-size:15px;box-shadow:0 2px 8px rgba(10,31,68,.07)}
.gbtn:hover{border-color:#1473ff;background:#f4f8ff}
.divider{display:flex;align-items:center;gap:12px;margin:18px 0 4px;color:#5a6b8c;font-size:13px;font-weight:600}
.divider::before,.divider::after{content:"";flex:1;border-top:1.5px solid #dde7f5}
.pill-ok{background:#e6f7ec;color:#14804a;padding:3px 11px;border-radius:99px;font-weight:800;font-size:13px}
.pill-refund{background:#fff4e0;color:#9a6200;padding:3px 11px;border-radius:99px;font-weight:800;font-size:13px}
.pill-pend{background:#e3eeff;color:#0b5ed7;padding:3px 11px;border-radius:99px;font-weight:800;font-size:13px}
footer{background:#071633;color:#bcd2f5;margin-top:20px}
.fwrap{max-width:1160px;margin:auto;padding:44px 18px 26px;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:28px}
footer h4{color:#fff;margin:0 0 12px}footer a{display:block;color:#bcd2f5;padding:5px 0}footer a:hover{color:#fff}
.fbottom{border-top:1px solid #16305e;text-align:center;padding:16px;font-size:13px;color:#7f97bd}
@media(max-width:820px){nav.main{display:none}.burger{display:block}.hero h1{font-size:32px}}
"""

def page(title, body, d=None, user=None, hero=""):
    # Public header/footer/drawer mein Admin ka koi link/button nahi hai
    # (Roy ki marzi) — admin panel sirf seedha /admin likhne se khulta hai.
    s = (d or SEED)["settings"]
    me = find_user(d, user) if (d and user) else None
    balance = fmt_money(me["wallet_paise"]) if me else ""
    if user:
        nav = (f'<a href="/">Home</a><a href="/services">Categories</a><a href="/#how">How It Works</a>'
               f'<a href="/history">History</a><a class="wallet-pill" href="/wallet">👛 {balance}</a>'
               f'<a href="/logout">Sign Out</a>')
        drawer_links = (f'<a href="/">Home</a><a href="/services">Services Directory</a>'
                        f'<a href="/history">Lookup History</a><a href="/wallet">Wallet ({balance})</a>'
                        f'<a href="/logout">Sign Out</a>')
    else:
        nav = ('<a href="/">Home</a><a href="/services">Categories</a><a href="/#how">How It Works</a>'
               '<a href="/login">Sign In</a><a class="btn" href="/signup">Get Started</a>')
        drawer_links = ('<a href="/">Home</a><a href="/services">Services Directory</a>'
                        '<a href="/history">Lookup History</a><a href="/wallet">Wallet</a>'
                        '<a href="/login">Sign In</a><a class="btn" href="/signup">Get Started</a>')
    social = ""
    if s.get("telegram"):
        social += f'<a href="{esc(s["telegram"])}" target="_blank" rel="noopener">Telegram</a>'
    if s.get("instagram"):
        social += f'<a href="{esc(s["instagram"])}" target="_blank" rel="noopener">Instagram</a>'
    name_parts = s["site_name"].split()
    logo_name = esc(name_parts[0]) + (" <span>" + esc(" ".join(name_parts[1:])) + "</span>" if len(name_parts) > 1 else "")
    cat_links = "".join(f'<a href="/category/{c["slug"]}">{c["icon"]} {esc(c["name"])}</a>' for c in CATEGORIES)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · {esc(s['site_name'])}</title>
<meta name="description" content="{esc(s['site_name'])} — public information lookups with a simple prepaid wallet.">
<style>{CSS}</style></head><body>
<header><div class="hwrap"><a class="logo" href="/"><span class="logo-badge">🔎</span>{logo_name}</a>
<nav class="main">{nav}</nav>
<button class="burger" onclick="toggleDrawer()" aria-label="Menu">☰</button></div></header>
<div class="overlay" id="ov" onclick="toggleDrawer()"></div>
<aside class="drawer" id="drawer"><button class="close" onclick="toggleDrawer()">✕</button>
<div class="logo"><span class="logo-badge">🔎</span>{logo_name}</div>{drawer_links}{social}</aside>
{hero}
<main>{body}</main>
<footer><div class="fwrap">
<div><div class="logo"><span class="logo-badge">🔎</span>{logo_name}</div>
<p class="small" style="color:#8fa8cc">Public information lookups with a simple prepaid wallet. Pay per lookup, automatic refund if there is no result.</p></div>
<div><h4>Quick Links</h4><a href="/">Home</a><a href="/services">Services Directory</a>
<a href="/#how">How It Works</a><a href="/wallet">Wallet</a><a href="/history">Lookup History</a></div>
<div><h4>Categories</h4>{cat_links}</div>
<div><h4>Legal &amp; Support</h4><a href="/terms">Terms of Use</a><a href="/privacy">Privacy Policy</a>
<a href="/refund">Refund Policy</a>{social}<a href="/login">Sign In</a><a href="/signup">Create Account</a></div>
</div><div class="fbottom">© {esc(s['site_name'])} — Use only for lawful research on public data. Support: {esc(s['support'])}</div></footer>
<script>function toggleDrawer(){{document.getElementById('drawer').classList.toggle('open');
document.getElementById('ov').classList.toggle('open')}}</script>
</body></html>"""

def tool_card(t, user):
    action = (f'<a class="btn" href="/app/tool/{esc(t["slug"])}">Run Lookup</a>' if user
              else '<a class="btn" href="/login">Sign In to Run</a>')
    return f"""<div class="card tool-card" data-name="{esc((t['name']+' '+t['cat']+' '+t['desc']).lower())}">
<div class="tool-top"><div class="tile">{t['icon']}</div><span class="price-pill">{fmt_money(t['price_paise'])} / lookup</span></div>
<div class="cat" style="margin-top:10px">{esc(t['cat'])}</div><h3>{esc(t['name'])}</h3>
<p>{esc(t['desc'])}</p>{action}</div>"""

def category_cards(tools):
    out = ""
    for c in CATEGORIES:
        n = sum(1 for t in tools if t["cat_slug"] == c["slug"])
        out += f"""<a class="card cat-card" href="/category/{c['slug']}" style="display:block;color:inherit">
<div class="tile">{c['icon']}</div><h3>{esc(c['name'])}</h3><p>{esc(c['desc'])}</p>
<span class="count">{n} tool{'s' if n != 1 else ''} →</span></a>"""
    return out

def home_body(d, user):
    tools = all_tools(d)
    bonus = fmt_money(welcome_bonus_paise(d))
    hero = f"""<section class="hero"><span class="badge">⚡ Instant public-data reports · Auto-refund on no result</span>
<h1>{esc(d['settings']['tagline'])}</h1>
<p>Domain, IP, banking-code, postal and public-profile lookups in one place.
Pay only per lookup from your wallet — if a lookup finds nothing, your money comes back automatically.</p>
<p><a class="btn" href="/signup">Register &amp; Get {bonus} Bonus</a>
<a class="btn btn2" href="/services">View Services</a></p>
<div class="chips"><span class="chip">👥 {len(d['users'])} registered users</span>
<span class="chip">🧰 {len(tools)} lookup modules</span>
<span class="chip">🗂️ {len(CATEGORIES)} categories</span>
<span class="chip">⚡ Instant reports</span>
<span class="chip">↩️ Auto-refund on no result</span>
<span class="chip">🎁 {bonus} welcome bonus</span></div></section>"""
    faqs = [
        ("How does billing work?",
         "Every tool shows its price before you run it. When you run a lookup, that amount is deducted from your wallet balance. There is no subscription and no hidden charge."),
        ("What if a lookup finds no result?",
         "You get an automatic refund. If the lookup fails, the input is invalid, or no result is found, the full amount is returned to your wallet instantly and shown in your lookup history as refunded."),
        ("How do I add money to my wallet?",
         "Top-up is manual right now: pay by UPI using the details on the Wallet page, then submit the amount and your UPI reference (UTR) number there. Our team verifies the payment and credits your wallet. There is no automatic payment gateway yet, so credit can take some time."),
        ("What is the welcome bonus?",
         f"Every new account gets {bonus} free wallet credit on signup, so you can try the tools before adding any money."),
        ("Where can I see my past lookups and charges?",
         "Open Lookup History after signing in. It shows every lookup, what it cost, and whether it was refunded. The Wallet page shows all credits and debits."),
        ("What kind of data do these tools use?",
         "Only public data — DNS records, public registries, bank branch codes, postal data and public profiles. Please use the service only for lawful research."),
    ]
    faq_html = "".join(f'<details class="faq"><summary>{esc(q)}</summary><p>{esc(a)}</p></details>' for q, a in faqs)
    body = f"""<div class="sec-head"><div class="kicker">Service Directory</div>
<h2>Choose a category</h2><p>Pick a category to see its tools and per-lookup prices.</p></div>
<div class="grid">{category_cards(tools)}</div>
<div class="sec-head" id="how"><div class="kicker">How It Works</div><h2>Simple prepaid wallet</h2></div>
<div class="steps">
<div class="card"><div class="step-num">1</div><h3>Register &amp; get {bonus} credit</h3>
<p>Create a free account and {bonus} welcome bonus is added to your wallet instantly. Try the tools right away.</p></div>
<div class="card"><div class="step-num">2</div><h3>Top up your wallet</h3>
<p>Add money by UPI and submit your payment reference on the Wallet page. Our team verifies it and credits your balance (manual approval, no payment gateway yet).</p></div>
<div class="card"><div class="step-num">3</div><h3>Run lookups, get clean reports</h3>
<p>Each lookup deducts its shown price and gives a structured result table with raw data. Your full history stays saved in your account.</p></div>
</div>
<div class="banner">↩️ <b>Auto-refund promise:</b> if a lookup fails or finds no result, the full amount is
refunded to your wallet automatically — you only pay for results you actually get.</div>
<div class="sec-head"><div class="kicker">FAQ</div><h2>Billing &amp; refund questions</h2></div>
{faq_html}"""
    return body, hero

LEGAL = {
    "terms": ("Terms of Use", [
        "This service provides lookups of public information only, such as DNS records, public registries, bank branch codes, postal data and public profiles.",
        "You agree to use the service only for lawful purposes and only on data you are allowed to research. Misuse can lead to account closure.",
        "Lookups are charged per use from your prepaid wallet at the price shown before you run them. Prices can change; the price shown at the time of the lookup applies.",
        "Results come from public sources and are provided as-is. We do not guarantee that third-party data is complete or up to date."]),
    "privacy": ("Privacy Policy", [
        "We store your account ID, name, hashed password, wallet balance, lookup history and wallet transactions so the service can work. If you sign in with Google, we receive your Google name and verified email to create or link your account; we never see your Google password. If you sign in with a Gmail OTP, we send a one-time code to your Gmail address to verify it is yours; the code itself is stored only as a secure hash and expires in 5 minutes.",
        "Passwords are stored only as secure hashes. API keys used by connected tools stay on the server and are never shown to users.",
        "We do not sell your data. Lookup inputs are saved in your own history so you can see past charges and refunds.",
        "For any privacy question, contact support from the footer links."]),
    "refund": ("Refund Policy", [
        "If a lookup fails, the input is invalid, or no result is found, the full lookup amount is refunded to your wallet automatically and instantly.",
        "Successful lookups that return a result are not refundable.",
        "Wallet top-ups are verified manually by our team. If a payment cannot be verified, contact support with your UPI reference number.",
        "Welcome bonus credit is for using lookups on this site and cannot be withdrawn as cash."]),
}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_html(self, body, code=200, headers=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200, cookie=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header("Location", to)
        for c in ([cookie] if isinstance(cookie, str) else (cookie or [])):
            if c:
                self.send_header("Set-Cookie", c)
        self.end_headers()

    def form(self):
        try:
            n = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            n = 0
        if n < 0 or n > 1024 * 1024:
            return {}
        raw = self.rfile.read(n).decode("utf-8", "replace")
        if "application/json" in self.headers.get("Content-Type", ""):
            try:
                return json.loads(raw or "{}")
            except Exception:
                return {}
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _secure_attr(self):
        return "; Secure" if self.headers.get(
            "X-Forwarded-Proto", "").split(",")[0].strip() == "https" else ""

    def admin_session_cookie(self):
        # Naya device session record banta hai (time IST, IP, device naam)
        val = create_admin_session(self.client_ip(),
                                   self.headers.get("User-Agent", ""))
        return (f"admin_session={val}; Path=/; "
                f"HttpOnly; SameSite=Lax; Max-Age=604800{self._secure_attr()}")

    def user_session_cookie(self, uid, remember):
        """Remember me: 90 din ki secure cookie, dobara aane par automatic
        login. Bina remember ke 1 din. Logout par cookie khatm ho jati hai."""
        days = 90 if remember else 1
        secure = self._secure_attr()
        return (f"user_session={make_cookie(uid, 'user', days)}; Path=/; "
                f"HttpOnly; SameSite=Lax; Max-Age={days * 86400}{secure}")

    def user(self):
        return parse_cookie(self.headers.get("Cookie", ""), "user")

    def admin_sid(self):
        return admin_session_id(self.headers.get("Cookie", ""))

    def admin(self):
        # Sirf wahi cookie chalega jiska server-side record zinda hai;
        # purana bina-record wala cookie ab login nahi dega.
        return ADMIN_USER if self.admin_sid() else None

    def client_ip(self):
        # Railway proxy ke peeche asal IP X-Forwarded-For mein aata hai
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or self.client_address[0]

    def do_GET(self):
        try:
            self.handle_get()
        except Exception as e:
            print("GET error:", e, flush=True)
            try:
                self.send_html("<h1>Something went wrong</h1><p>Please try again in a moment.</p>", 503)
            except Exception:
                pass

    def do_POST(self):
        try:
            self.handle_post()
        except Exception as e:
            print("POST error:", e, flush=True)
            try:
                self.send_json({"ok": False, "error": "Something went wrong. Please try again."}, 503)
            except Exception:
                pass

    def handle_get(self):
        u = urlparse(self.path)
        path = norm_path(u.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        with LOCK:
            d = load()
        user = self.user()
        if user and not find_user(d, user):
            user = None
        if path == "/healthz":
            return self.send_json({"ok": True, "site": d["settings"]["site_name"],
                                   "tools": len(all_tools(d))})
        if path == "/":
            body, hero = home_body(d, user)
            return self.send_html(page("Home", body, d, user, hero))
        if path in ("/services", "/app"):
            if path == "/app" and not user:
                return self.redirect("/login")
            tools = all_tools(d)
            me = find_user(d, user) if user else None
            bal = f'<p>Wallet balance: <span class="price-pill">👛 {fmt_money(me["wallet_paise"])}</span> <a href="/wallet">Add money</a></p>' if me else ""
            body = f"""<div class="sec-head"><div class="kicker">Service Directory</div>
<h2>All lookup services</h2><p>Choose a category, or search every tool below. Prices are per lookup.</p>{bal}</div>
<div class="grid">{category_cards(tools)}</div>
<input class="search" id="q" placeholder="Search tools..." oninput="filterTools()">
<div class="grid" id="tools">{''.join(tool_card(t, user) for t in tools)}</div>
<script>function filterTools(){{let q=document.getElementById('q').value.toLowerCase();
document.querySelectorAll('.tool-card').forEach(c=>c.style.display=c.dataset.name.includes(q)?'':'none')}}</script>"""
            return self.send_html(page("Services", body, d, user))
        if path.startswith("/category/"):
            cat = CAT_BY_SLUG.get(path.rsplit("/", 1)[1])
            if not cat:
                return self.send_html(page("Not found", "<h1>Category not found</h1>", d, user), 404)
            tools = [t for t in all_tools(d) if t["cat_slug"] == cat["slug"]]
            cards = "".join(tool_card(t, user) for t in tools) or \
                '<div class="card"><p>No tools in this category right now.</p></div>'
            body = f"""<p><a href="/services">← Back to all categories</a></p>
<div class="tile">{cat['icon']}</div><h1>{esc(cat['name'])}</h1><p class="small">{esc(cat['desc'])}</p>
<div class="grid">{cards}</div>"""
            return self.send_html(page(cat["name"], body, d, user))
        if path in ("/login", "/signup"):
            signup = path == "/signup"
            bonus = fmt_money(welcome_bonus_paise(d))
            body = f"""<div class="box"><h2>{'Create your account' if signup else 'Welcome back'}</h2>
{f'<p class="banner">🎁 Sign up and get <b>{bonus} welcome bonus</b> in your wallet, free.</p>' if signup else ''}
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
{f'<p class="ok">{esc(q["msg"])}</p>' if q.get("msg") else ''}
{email_otp_form_html(d, signup, bonus)}
{google_button_html(signup, bonus)}
<form method="post" action="{path}">
{'<label>Your name<input name="name" required></label>' if signup else ''}
<label>Email or mobile<input name="id" required></label>
<label>Password<input type="password" name="password" required minlength="6"></label>
<label style="display:flex;gap:8px;align-items:center;font-weight:400">
<input type="checkbox" name="remember" value="1" checked style="width:auto;margin:0">
Remember me — agli baar automatic login (90 din)</label>
<button class="btn" style="width:100%">{'Sign up & get ' + bonus + ' bonus' if signup else 'Sign In'}</button></form>
<p class="small">{'Already have an account? <a href="/login">Sign In</a>' if signup else 'New here? <a href="/signup">Create account & get ' + bonus + ' bonus</a>'}</p></div>"""
            return self.send_html(page("Sign Up" if signup else "Sign In", body, d, user))
        if path == "/auth/google":
            cid, sec = google_creds(d)
            if not (cid and sec):
                return self.redirect("/login?err=" + quote(
                    "Google login is being set up. Please sign in with "
                    "email and password for now."))
            if not _rate_ok(_user_auth_hits, self.client_ip(), 30):
                return self.redirect("/login?err=" + quote(
                    "Too many tries. Please wait 10 minutes and try again."))
            nonce = secrets.token_urlsafe(24)
            exp = str(int(time.time()) + 600)
            state = f"{nonce}:{exp}:{sign(nonce + ':' + exp)}"
            params = "&".join([
                "client_id=" + quote(cid, safe=""),
                "redirect_uri=" + quote(google_redirect_uri(), safe=""),
                "response_type=code",
                "scope=" + quote("openid email profile", safe=""),
                "state=" + quote(state, safe=""),
                "prompt=select_account"])
            cookie = (f"google_state={state}; Path=/auth; HttpOnly; "
                      f"SameSite=Lax; Max-Age=600{self._secure_attr()}")
            return self.redirect(
                "https://accounts.google.com/o/oauth2/v2/auth?" + params,
                cookie)
        if path == "/auth/google/callback":
            clear = "google_state=; Path=/auth; Max-Age=0; HttpOnly; SameSite=Lax"
            def fail(msg):
                return self.redirect("/login?err=" + quote(msg), clear)
            if q.get("error") or not q.get("code"):
                return fail("Google sign in was cancelled. Please try again, "
                            "or use email and password.")
            state = q.get("state", "")
            cookie_state = ""
            for part in self.headers.get("Cookie", "").split(";"):
                part = part.strip()
                if part.startswith("google_state="):
                    cookie_state = part.split("=", 1)[1]
            bits = state.rsplit(":", 2)
            if (not cookie_state or not hmac.compare_digest(cookie_state, state)
                    or len(bits) != 3
                    or not hmac.compare_digest(
                        bits[2], sign(bits[0] + ":" + bits[1]))
                    or int(bits[1]) < time.time()):
                return fail("Google sign in expired. Please try again.")
            if not _rate_ok(_user_auth_hits, self.client_ip(), 30):
                return fail("Too many tries. Please wait 10 minutes and try again.")
            cid, sec = google_creds(d)
            if not (cid and sec):
                return fail("Google login is being set up. Please sign in "
                            "with email and password for now.")
            try:
                token_body = "&".join([
                    "code=" + quote(q["code"], safe=""),
                    "client_id=" + quote(cid, safe=""),
                    "client_secret=" + quote(sec, safe=""),
                    "redirect_uri=" + quote(google_redirect_uri(), safe=""),
                    "grant_type=authorization_code"]).encode()
                req = urllib.request.Request(
                    "https://oauth2.googleapis.com/token", data=token_body,
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    tok = json.loads(r.read().decode())
                req = urllib.request.Request(
                    "https://openidconnect.googleapis.com/v1/userinfo",
                    headers={"Authorization": "Bearer " + tok["access_token"]})
                with urllib.request.urlopen(req, timeout=15) as r:
                    profile = json.loads(r.read().decode())
            except Exception as e:
                print("google oauth failed:", type(e).__name__, flush=True)
                return fail("Google sign in failed. Please try again, or "
                            "use email and password.")
            email = str(profile.get("email", "")).strip().lower()
            verified = profile.get("email_verified")
            if (not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", email)
                    or verified not in (True, "true")):
                return fail("Your Google email is not verified, so we could "
                            "not sign you in. Please use email and password.")
            with LOCK:
                d = load()
                uid, is_new, bonus = google_login_user(d, profile)
                save(d)
            dest = ("/wallet?msg=" + quote(
                        f"Welcome! {fmt_money(bonus)} bonus added to your wallet.")
                    if is_new else "/services")
            return self.redirect(
                dest, [self.user_session_cookie(uid, True), clear])
        if path == "/auth/email-otp":
            email, _canon, err = email_login_check(q.get("email", ""))
            if err:
                return self.redirect("/login?err=" + quote(err))
            remember = "1" if q.get("remember") == "1" else ""
            name = str(q.get("name", ""))[:60]
            body = f"""<div class="box"><h2>Enter Gmail OTP</h2>
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
{f'<p class="ok">{esc(q["msg"])}</p>' if q.get("msg") else ''}
<p class="small">A 6-digit OTP has been sent to <b>{esc(email)}</b>.
It will expire in 5 minutes. Please also check the Spam / Promotions folder.</p>
<form method="post" action="/auth/email-otp/verify">
<input type="hidden" name="email" value="{esc(email)}">
<input type="hidden" name="name" value="{esc(name)}">
<input type="hidden" name="remember" value="{remember}">
<label>OTP<input name="otp" inputmode="numeric" autocomplete="one-time-code"
pattern="[0-9]{{6}}" maxlength="6" required autofocus
placeholder="6-digit OTP"></label>
<button class="btn" style="width:100%">Verify &amp; Sign In</button></form>
<form method="post" action="/auth/email-otp/request" style="margin-top:14px">
<input type="hidden" name="next" value="verify">
<input type="hidden" name="form_ts" value="{int(time.time() * 1000) - 5000}">
<input type="hidden" name="email" value="{esc(email)}">
<input type="hidden" name="name" value="{esc(name)}">
<input type="hidden" name="remember" value="{remember}">
<label style="display:none">Website<input name="website" tabindex="-1" autocomplete="off"></label>
<button class="btn btn2" style="width:100%">Resend OTP</button></form>
<p class="small">Wrong Gmail? <a href="/login">Go back to Sign In</a></p></div>"""
            return self.send_html(page("Gmail OTP", body, d, user))
        if path == "/logout":
            return self.redirect("/", "user_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        if path == "/wallet":
            if not user:
                return self.redirect("/login")
            me = find_user(d, user)
            s = d["settings"]
            upi = (f'Pay to UPI ID: <b>{esc(s["upi_id"])}</b>' if s.get("upi_id")
                   else f'Ask support ({esc(s["support"])}) for the UPI ID to pay to.')
            txs = [t for t in reversed(d["transactions"]) if t["user"] == user][:50]
            tx_rows = "".join(
                f"<tr><td>{esc(t['time'])}</td><td>{esc(t['note'])}</td>"
                f"<td>{'+' if t['amount'] >= 0 else ''}{fmt_money(t['amount'])}</td></tr>"
                for t in txs) or '<tr><td colspan="3">No transactions yet</td></tr>'
            reqs = [r for r in reversed(d["topup_requests"]) if r["user"] == user][:20]
            req_rows = "".join(
                f"<tr><td>{esc(r['time'])}</td><td>{fmt_money(r['amount'])}</td><td>{esc(r['utr'])}</td>"
                f"<td><span class=\"{'pill-ok' if r['status']=='approved' else 'pill-refund' if r['status']=='rejected' else 'pill-pend'}\">"
                f"{esc(r['status'].title())}</span></td></tr>"
                for r in reqs) or '<tr><td colspan="4">No top-up requests yet</td></tr>'
            body = f"""<h1>👛 My Wallet</h1>
{f'<p class="ok">{esc(q["msg"])}</p>' if q.get("msg") else ''}
<div class="card"><div class="small">Current balance</div>
<div class="balance">{fmt_money(me['wallet_paise'])}</div>
<p class="small">Lookups deduct from this balance. Failed or no-result lookups are refunded automatically.</p></div>
<h2>Add money (UPI, manual approval)</h2>
<div class="banner banner-blue">ℹ️ Top-up is <b>manual approval</b> right now — there is no automatic
payment gateway yet. {upi} After paying, submit the amount and your UPI reference (UTR) number below.
Our team verifies the payment and credits your wallet.</div>
<form method="post" action="/wallet/topup" class="card" style="margin-top:18px">
<label>Amount paid (₹)<input name="amount" type="number" min="1" step="1" required placeholder="100"></label>
<label>UPI reference / UTR number<input name="utr" required placeholder="12-digit UTR from your UPI app"></label>
<label>Note (optional)<input name="note" placeholder="Your UPI name / app"></label>
<button class="btn">Submit top-up request</button></form>
<h2>My top-up requests</h2>
<table><tr><th>Time</th><th>Amount</th><th>UTR</th><th>Status</th></tr>{req_rows}</table>
<h2>Wallet transactions</h2>
<table><tr><th>Time</th><th>Details</th><th>Amount</th></tr>{tx_rows}</table>"""
            return self.send_html(page("Wallet", body, d, user))
        if path == "/history":
            if not user:
                return self.redirect("/login")
            hist = [h for h in reversed(d["history"]) if h["user"] == user][:100]
            def status_pill(h):
                if h["status"] == "refunded":
                    return '<span class="pill-refund">↩️ Refunded</span>'
                return '<span class="pill-ok">✓ Success</span>'
            rows_html = "".join(
                f"<tr><td>{esc(h['time'])}</td><td><b>{esc(h['tool_name'])}</b><br>"
                f"<span class='small'>{esc(h['input'])}</span></td>"
                f"<td>{fmt_money(h['price']) if h['status'] != 'refunded' else fmt_money(0)}</td>"
                f"<td>{status_pill(h)}</td></tr>"
                for h in hist) or '<tr><td colspan="4">No lookups yet. <a href="/services">Browse services</a></td></tr>'
            body = f"""<h1>🕘 Lookup History</h1>
<p class="small">Every lookup, its charge, and automatic refunds for failed or no-result lookups.</p>
<table><tr><th>Time</th><th>Lookup</th><th>Charged</th><th>Status</th></tr>{rows_html}</table>"""
            return self.send_html(page("Lookup History", body, d, user))
        if path.startswith("/app/tool/"):
            if not user:
                return self.redirect("/login")
            slug = path.rsplit("/", 1)[1]
            tool = next((t for t in all_tools(d) if t["slug"] == slug), None)
            if not tool:
                return self.send_html(page("Not found", "<h1>Tool not found</h1>", d, user), 404)
            me = find_user(d, user)
            body = f"""<p><a href="/category/{tool['cat_slug']}">← Back to {esc(tool['cat'])}</a></p>
<div class="card"><div class="tool-top"><div class="tile">{tool['icon']}</div>
<span class="price-pill">{fmt_money(tool['price_paise'])} / lookup</span></div>
<div class="cat" style="margin-top:10px">{esc(tool['cat'])}</div>
<h1 style="margin:6px 0">{esc(tool['name'])}</h1><p class="small">{esc(tool['desc'])}</p>
<p>Wallet balance: <b id="bal">{fmt_money(me['wallet_paise'])}</b> · <a href="/wallet">Add money</a></p>
<label>{esc(tool['input'])}<input id="val" placeholder="{esc(tool['input'])}"></label>
<button class="btn" id="runbtn" onclick="run()">Run Lookup · {fmt_money(tool['price_paise'])}</button>
<span id="msg" class="small"></span>
<p class="small">↩️ If this lookup fails or finds no result, {fmt_money(tool['price_paise'])} is refunded to your wallet automatically.</p>
<div id="out"></div></div>
<script>
function escH(s){{return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;')}}
async function run(){{let v=document.getElementById('val').value.trim();let m=document.getElementById('msg');
let o=document.getElementById('out');let b=document.getElementById('runbtn');
if(!v){{m.textContent='Please enter a value.';return}}
b.disabled=true;m.textContent='Searching...';o.innerHTML='';
try{{let r=await fetch('/api/run',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify({{slug:'{esc(slug)}',value:v}})}});let j=await r.json();m.textContent='';
if(j.balance!==undefined)document.getElementById('bal').textContent=j.balance;
if(!j.ok){{o.innerHTML='<p class="err">'+escH(j.error)+'</p>';return}}
let h='<p class="ok">✓ Result found. Charged '+j.charged+'. Balance: '+j.balance+'</p>';
h+='<table><tr><th>Field</th><th>Value</th></tr>';
j.rows.forEach(x=>{{h+='<tr><td>'+x.field+'</td><td>'+x.value+'</td></tr>'}});h+='</table>';
if(j.raw)h+='<h3>Raw data</h3><pre>'+escH(j.raw)+'</pre>';o.innerHTML=h;
}}catch(e){{m.textContent='Something went wrong. Try again.'}}b.disabled=false}}
document.getElementById('val').addEventListener('keydown',e=>{{if(e.key==='Enter')run()}});
</script>"""
            return self.send_html(page(tool["name"], body, d, user))
        if path[1:] in LEGAL:
            title, paras = LEGAL[path[1:]]
            body = f"<h1>{title}</h1>" + "".join(f'<p style="line-height:1.7;color:#33456b">{esc(p)}</p>' for p in paras)
            return self.send_html(page(title, body, d, user))
        if path == "/admin":
            if not self.admin():
                body = f"""<div class="box"><h2>Admin login</h2>
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
<form method="post" action="/admin/login"><label>Admin ID<input name="id" required></label>
<label>Password<input type="password" name="password" required></label>
<button class="btn" style="width:100%">Login</button></form></div>"""
                return self.send_html(page("Admin", body, d, None))
            return self.send_html(page("Admin panel", self.admin_body(d, q), d, None))
        if path == "/admin/otp":
            cid = q.get("cid", "")
            ch = _admin_challenges.get(cid)
            if not ch or ch["exp"] < time.time():
                _admin_challenges.pop(cid, None)
                return self.redirect("/admin?err=" + quote(
                    "The OTP has expired. Please log in again."))
            body = f"""<div class="box"><h2>Enter Telegram OTP</h2>
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
<p class="small">A 6-digit OTP has been sent to your Telegram.
Enter it here and also tap "✅ Haan, main hu" on Telegram — login
needs both. It will expire in 5 minutes.</p>
<form method="post" action="/admin/login/otp">
<input type="hidden" name="cid" value="{esc(cid)}">
<label>OTP<input name="otp" inputmode="numeric" autocomplete="one-time-code"
pattern="[0-9]{{6}}" maxlength="6" required autofocus></label>
<button class="btn" style="width:100%">Verify &amp; Login</button></form>
<p class="small">Did not receive the OTP? <a href="/admin">Log in again to get a new OTP.</a></p></div>"""
            return self.send_html(page("Admin OTP", body, d, None))
        if path == "/admin/otp/wait":
            cid = q.get("cid", "")
            ch = _admin_challenges.get(cid)
            if not ch or ch["exp"] < time.time() or not ch.get("otp_ok"):
                _admin_challenges.pop(cid, None)
                return self.redirect("/admin?err=" + quote(
                    "This login was stopped or has expired. Please log in again."))
            body = f"""<div class="box"><h2>Confirm on Telegram</h2>
<p class="small">✅ OTP is correct. Now tap <b>"✅ Haan, main hu"</b>
on Telegram to finish login. Waiting…</p>
<p class="small" id="waitErr"></p></div>
<script>
var cid = {json.dumps(cid)};
var tries = 0;
function poll() {{
  tries++;
  fetch("/admin/login/otp/status?cid=" + encodeURIComponent(cid))
    .then(function(r) {{ return r.json().then(function(d) {{
      if (d.ok && d.done) {{ location.href = "/admin"; return; }}
      if (!d.ok) {{
        document.getElementById("waitErr").textContent =
          "This login was stopped or has expired. Redirecting…";
        setTimeout(function() {{ location.href = "/admin"; }}, 1500);
        return;
      }}
      if (tries < 150) setTimeout(poll, 2000);
    }}); }})
    .catch(function() {{ if (tries < 150) setTimeout(poll, 2000); }});
}}
setTimeout(poll, 1500);
</script>"""
            return self.send_html(page("Admin confirm", body, d, None))
        if path == "/admin/login/otp/status":
            cid = q.get("cid", "")
            ch = _admin_challenges.get(cid)
            if not ch or ch["exp"] < time.time():
                _admin_challenges.pop(cid, None)
                return self.send_json({"ok": False, "error": "expired"}, 401)
            if not ch.get("otp_ok"):
                return self.send_json({"ok": False, "error": "otp first"}, 401)
            if not ch.get("approved"):
                return self.send_json({"ok": True, "waiting": True})
            _admin_challenges.pop(cid, None)
            record_admin_login("password + Telegram OTP + confirm",
                               self.client_ip())
            return self.send_json({"ok": True, "done": True},
                                  cookie=self.admin_session_cookie())
        if path == "/admin/logout":
            revoke_admin_session(self.admin_sid())
            return self.redirect("/admin?err=" + quote(
                "You are logged out. Please log in again to open the admin panel."),
                "admin_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        return self.send_html(page("Not found", "<h1>Page not found</h1><p><a href='/'>Go home</a></p>", d, user), 404)

    def admin_body(self, d, q):
        pending = [r for r in reversed(d["topup_requests"]) if r["status"] == "pending"]
        topups = "".join(f"""<tr><td>{esc(r['time'])}</td><td>{esc(r['user'])}</td>
<td>{fmt_money(r['amount'])}</td><td>{esc(r['utr'])}<br><span class="small">{esc(r.get('note',''))}</span></td>
<td><form method="post" action="/admin/topup-decide" style="display:inline">
<input type="hidden" name="id" value="{r['id']}"><button class="btn" name="decision" value="approved">Approve &amp; credit</button></form>
<form method="post" action="/admin/topup-decide" style="display:inline">
<input type="hidden" name="id" value="{r['id']}"><button class="btn btn2" name="decision" value="rejected">Reject</button></form></td></tr>"""
                         for r in pending) or '<tr><td colspan="5">No pending top-up requests</td></tr>'
        users = "".join(f"""<tr><td>{esc(x['name'])}</td><td>{esc(x['id'])}</td>
<td><b>{fmt_money(x.get('wallet_paise', 0))}</b></td>
<td><form method="post" action="/admin/wallet-adjust" style="display:flex;gap:6px">
<input type="hidden" name="id" value="{esc(x['id'])}">
<input name="amount" placeholder="+100 / -50" style="margin:0;width:110px" required>
<input name="note" placeholder="Reason" style="margin:0;width:130px">
<button class="btn btn2">Adjust</button></form></td></tr>"""
                        for x in d["users"]) or '<tr><td colspan="4">No users yet</td></tr>'
        tool_rows = ""
        for t in all_tools(d, include_off=True):
            tool_rows += f"""<tr><td>{t['icon']} <b>{esc(t['name'])}</b><br><span class="small">{esc(t['cat'])}</span></td>
<td><input name="price_{esc(t['slug'])}" value="{t['price_paise'] / 100:g}" style="margin:0;width:90px"></td>
<td>{'Off' if t['off'] else 'On'}</td>
<td><button class="btn btn2" formaction="/admin/tool-toggle" name="slug" value="{esc(t['slug'])}" formmethod="post">
{'Turn on' if t['off'] else 'Turn off'}</button></td></tr>"""
        apis = ""
        for a in d["apis"]:
            masked = ("••••" + a["key"][-4:]) if a.get("key") else "no key"
            apis += f"""<tr><td><b>{esc(a['name'])}</b><br><span class="small">{esc(a['url'])}</span></td>
<td>{esc(a.get('cat',''))}</td><td>{masked}</td><td>{'On' if a.get('enabled', True) else 'Off'}</td>
<td><form method="post" action="/admin/api-toggle" style="display:inline"><input type="hidden" name="id" value="{a['id']}">
<button class="btn btn2">{'Off' if a.get('enabled', True) else 'On'}</button></form>
<form method="post" action="/admin/api-delete" style="display:inline"><input type="hidden" name="id" value="{a['id']}">
<button class="btn btn2">Delete</button></form></td></tr>"""
        if not apis:
            apis = '<tr><td colspan="5">No APIs connected yet. Add one below.</td></tr>'
        cat_options = "".join(f'<option>{esc(c["name"])}</option>' for c in CATEGORIES)
        hist = "".join(f"<tr><td>{esc(h['time'])}</td><td>{esc(h['user'])}</td><td>{esc(h['tool_name'])}</td>"
                       f"<td>{esc(h['input'])}</td><td>{fmt_money(h['price'])}</td><td>{esc(h['status'])}</td></tr>"
                       for h in reversed(d["history"][-30:])) or '<tr><td colspan="6">No lookups yet</td></tr>'
        s = d["settings"]
        total_wallet = sum(x.get("wallet_paise", 0) for x in d["users"])
        admin_login_rows = "".join(
            f"<tr><td>{esc(x.get('time_ist') or x.get('time',''))}</td>"
            f"<td>{esc(x.get('method',''))}</td><td>{esc(x.get('ip',''))}</td></tr>"
            for x in reversed((d.get("admin_logins") or [])[-20:])) or \
            '<tr><td colspan="3">No admin login has been recorded yet.</td></tr>'
        device_rows = "".join(
            f"<tr><td><b>{esc(x['device'])}</b>"
            f"{' · <b>This device</b>' if x['current'] else ''}</td>"
            f"<td>{esc(x['created_ist'])}</td><td>{esc(x['ip'])}</td>"
            f'<td><form method="post" action="/admin/device-logout" '
            f'style="display:inline"><input type="hidden" name="id" '
            f'value="{esc(x["id"])}"><button class="btn btn2">Logout</button>'
            f"</form></td></tr>"
            for x in list_admin_sessions(self.admin_sid())) or \
            '<tr><td colspan="4">No device is logged in.</td></tr>'
        es = email_settings(d)
        email_ready = email_otp_ready(d)
        provider_options = "".join(
            f'<option value="{p}"{" selected" if es["provider"] == p else ""}>'
            f'{label}</option>'
            for p, label in [("", "Select provider"), ("brevo", "Brevo"),
                             ("resend", "Resend"),
                             ("sendgrid", "SendGrid"), ("smtp", "SMTP")])
        return f"""<h1>Admin panel</h1>
<p class="small">{len(d['users'])} users · wallet total {fmt_money(total_wallet)} ·
{len(pending)} pending top-ups · {d['lookups']} successful lookups ·
{len(d['apis'])} connected APIs · <a href="/admin/logout">Logout</a></p>
{f'<p class="ok">{esc(q["msg"])}</p>' if q.get("msg") else ''}
<h2>📱 Logged in devices</h2>
<p class="small">These devices are logged in to the admin panel right now. Tap Logout next to any device to close its admin panel at once.</p>
<form method="post" action="/admin/devices-logout-all" onsubmit="return confirm('Log out ALL devices, including this one? Every device will have to log in again.')">
<button class="btn btn2">Logout all devices</button></form>
<table><tr><th>Device</th><th>Logged in (IST)</th><th>IP</th><th></th></tr>{device_rows}</table>
<h2>💰 Pending UPI top-up requests</h2>
<p class="small">Check the UTR in your UPI app/bank first, then approve to credit the user's wallet.</p>
<table><tr><th>Time</th><th>User</th><th>Amount</th><th>UTR / note</th><th>Decision</th></tr>{topups}</table>
<h2>👥 Users &amp; wallets</h2>
<p class="small">Adjust wallet: enter +100 to add ₹100 or -50 to remove ₹50, with a reason.</p>
<table><tr><th>Name</th><th>ID</th><th>Wallet</th><th>Add / remove money</th></tr>{users}</table>
<h2>🧰 Tool prices &amp; on/off</h2>
<form method="post" action="/admin/tool-prices">
<table><tr><th>Tool</th><th>Price (₹ / lookup)</th><th>Status</th><th></th></tr>{tool_rows}</table>
<p><button class="btn">Save all prices</button></p></form>
<h2>🔌 Connect an API (new tool)</h2>
<p class="small">Paste the API URL with <b>{{input}}</b> where the user's value goes,
for example <code>https://api.example.com/lookup?domain={{input}}</code>.
The key is stored on the server only, masked here, and never shown to users.</p>
<form method="post" action="/admin/api-add"><div class="grid">
<label>Tool name<input name="name" required placeholder="My Lookup Tool"></label>
<label>Category<select name="cat">{cat_options}</select></label>
<label>Input label<input name="input_label" value="Input" placeholder="Domain / code / number"></label>
<label>Price (₹ / lookup)<input name="price" value="2"></label></div>
<label>API URL (use {{input}})<input name="url" required placeholder="https://api.example.com/lookup?q={{input}}"></label>
<label>Description<input name="desc" placeholder="What this tool shows"></label>
<div class="grid"><label>Key type<select name="auth"><option value="header">Header</option>
<option value="bearer">Bearer token</option><option value="query">Query parameter</option><option value="none">No key</option></select></label>
<label>Key name<input name="key_name" value="X-API-Key"></label>
<label>API key<input name="key" placeholder="Paste key (masked after save)"></label></div>
<button class="btn">Connect API</button></form>
<h2>Connected APIs</h2><table><tr><th>Tool / URL</th><th>Category</th><th>Key</th><th>Status</th><th></th></tr>{apis}</table>
<h2>🕘 Recent lookups</h2>
<table><tr><th>Time</th><th>User</th><th>Tool</th><th>Input</th><th>Price</th><th>Status</th></tr>{hist}</table>
<h2>⚙️ Site settings</h2><form method="post" action="/admin/settings">
<label>Site name<input name="site_name" value="{esc(s['site_name'])}"></label>
<label>Tagline (hero heading)<input name="tagline" value="{esc(s['tagline'])}"></label>
<div class="grid"><label>Welcome bonus (₹)<input name="welcome_bonus" value="{esc(s.get('welcome_bonus','10'))}"></label>
<label>Your UPI ID (for top-ups)<input name="upi_id" value="{esc(s.get('upi_id',''))}" placeholder="yourname@upi"></label>
<label>Support<input name="support" value="{esc(s['support'])}"></label>
<label>Telegram link<input name="telegram" value="{esc(s.get('telegram',''))}"></label>
<label>Instagram link<input name="instagram" value="{esc(s.get('instagram',''))}"></label></div>
<button class="btn">Save settings</button></form>
<h2>🛡️ Admin login record</h2>
<p class="small">Every successful admin login is recorded here with the date and time (IST).</p>
<table><tr><th>Date / Time (IST)</th><th>Method</th><th>IP</th></tr>{admin_login_rows}</table>
<h2>🔵 Google login</h2>
<div class="card">
<p class="small">Status: <b>{'ON — users can sign in with Google' if all(google_creds(d)) else 'OFF — setup pending, email &amp; password login is working'}</b></p>
<p class="small">One-time setup (free): open
<a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener">Google Cloud Console → Credentials</a>,
create a project if asked, then <b>Create Credentials → OAuth client ID → Web application</b>.
Add this exact <b>Authorized redirect URI</b>:<br>
<code>{esc(google_redirect_uri())}</code><br>
Then paste the <b>Client ID</b> and <b>Client secret</b> below and save.
Google login starts working at once — no redeploy needed. Never share the secret in chat.</p>
<form method="post" action="/admin/google-settings">
<label>Google Client ID<input name="google_client_id" value="{esc(s.get('google_client_id',''))}" placeholder="1234567890-abc.apps.googleusercontent.com"></label>
<label>Google Client secret<input type="password" name="google_client_secret" placeholder="{'Saved (hidden) — leave empty to keep it' if s.get('google_client_secret') else 'Paste client secret'}"></label>
<button class="btn">Save Google login settings</button></form>
</div>
<h2>📧 Email OTP (Gmail sign-in)</h2>
<div class="card">
<p class="small">Status: <b>{'Ready — users can sign in with a Gmail OTP' if email_ready else 'Not set — email sign-in is being set up, email &amp; password login is working'}</b></p>
<p class="small">Users enter their Gmail on the Sign In / Sign Up page and
get a 6-digit OTP on that Gmail. Only Gmail addresses work — temporary
email is blocked, and one Gmail means one account. To turn it on, pick
the provider (for example <b>Brevo</b>), paste the <b>API key</b>, fill
the <b>sender email</b> (it must be a verified sender in that provider)
and save. Gmail OTP starts working at once — no redeploy needed.
The key is stored encrypted and shown only masked here.
Never share the key in chat.</p>
<form method="post" action="/admin/email-settings">
<div class="grid">
<label>Email provider<select name="email_provider">{provider_options}</select></label>
<label>Sender email<input name="email_from" value="{esc(es['from'])}" placeholder="yourname@gmail.com"></label>
<label>Sender name<input name="email_from_name" value="{esc(es['from_name'])}" placeholder="Rishu OSINT"></label></div>
<label>API key<input type="password" name="email_api_key" placeholder="{'Saved (' + mask_secret(es['api_key']) + ') — leave empty to keep it' if es['api_key'] else 'Paste API key (masked after save)'}"></label>
<p class="small">SMTP only (leave empty for Brevo / Resend / SendGrid):</p>
<div class="grid">
<label>SMTP host<input name="smtp_host" value="{esc(es['smtp_host'])}" placeholder="smtp.example.com"></label>
<label>SMTP port<input name="smtp_port" value="{es['smtp_port']}"></label>
<label>SMTP user<input name="smtp_user" value="{esc(es['smtp_user'])}"></label></div>
<label>SMTP password<input type="password" name="smtp_pass" placeholder="{'Saved (' + mask_secret(es['smtp_pass']) + ') — leave empty to keep it' if es['smtp_pass'] else 'Paste SMTP password'}"></label>
<label style="display:flex;gap:8px;align-items:center;font-weight:400">
<input type="checkbox" name="smtp_secure" value="1" {'checked' if es['smtp_secure'] else ''} style="width:auto;margin:0">
SMTP uses direct SSL (port 465)</label>
<button class="btn">Save Email OTP settings</button></form>
</div>
<h2>🔐 Backup &amp; Restore</h2>
<div class="card">
<p class="small">Every day at <b>3:00 AM IST</b>, all data (users, wallets, lookups,
settings and connected APIs) is sent as an <b>encrypted</b> file to your
private Telegram storage channel — never to any public channel or group.
The file name clearly shows the website and date so it is easy to identify.
The latest backup also stays <b>pinned</b> there: if the database ever
becomes empty or new, the website will <b>auto-restore</b> it by itself.
You do not need to do anything.</p>
<p class="small">Last backup: <b>{esc((d.get('backup_meta') or {}).get('last_backup_ist') or 'none yet')}</b>
· Backup system: <b>{'ON' if BACKUP_KEY and OTP_RELAY_SECRET else 'OFF (env missing)'}</b></p>
<form method="post" action="/admin/backup-now">
<button class="btn">📤 Backup now (send to storage channel)</button></form>
<h3>Restore</h3>
<p class="small">Download the backup file from Telegram, upload it here and
type <b>RESTORE</b> in the box. Before restoring, a backup of the current
data will also be sent to your storage channel. Please note: restoring brings
back the old data, and any newer users or wallet changes after that
backup will be removed.</p>
<form method="post" action="/admin/backup-restore" enctype="multipart/form-data">
<label>Backup file (.enc.json)<input type="file" name="backup_file" required></label>
<label>Type RESTORE to confirm<input name="confirm" required placeholder="RESTORE"></label>
<button class="btn btn2">Restore backup</button></form>
</div>"""


    def _handle_restore(self):
        """Admin-only restore: encrypted backup file upload -> verify +
        decrypt (BACKUP_KEY env) -> data replace. Pehle current data ka
        backup storage channel mein jata hai taaki galti ho to wapas aa sake."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 20 * 1024 * 1024:
            return self.redirect("/admin?msg=" + quote("The backup file size is not valid."))
        raw = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        boundary = ctype.split("boundary=", 1)[-1].strip().strip('"')
        fields = {}
        if boundary:
            for part in raw.split(("--" + boundary).encode()):
                head, sep, body = part.partition(b"\r\n\r\n")
                if not sep:
                    continue
                m = re.search(rb'name="([^"]+)"', head)
                if m:
                    fields[m.group(1).decode()] = body.rstrip(b"\r\n-")
        if fields.get("confirm", b"").decode(errors="ignore").strip() != "RESTORE":
            return self.redirect("/admin?msg=" + quote(
                "Restore not done: you must type RESTORE to confirm."))
        try:
            payload = decrypt_backup(fields.get("backup_file", b""))
            new_data = payload["data"]
            if not (isinstance(new_data, dict)
                    and isinstance(new_data.get("users"), list)
                    and isinstance(new_data.get("settings"), dict)):
                raise ValueError("The data inside the backup is not valid.")
        except Exception as e:
            return self.redirect("/admin?msg=" + quote(
                "Restore not done: %s" % (str(e) or "the file is invalid.")))
        ok, _pre = send_backup("pre-restore")
        with LOCK:
            normalize(new_data)
            new_data["backup_meta"] = {
                "last_restore_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
                "restored_from": payload.get("created_ist", "")}
            # Backup ke purane session record wapas nahi aayenge; sirf
            # abhi zinda devices hi rahenge, taaki restore ke baad bhi
            # ye device logged in rahe aur koi purana session na jage.
            new_data["admin_sessions"] = [
                {"id": sid, **v} for sid, v in _sessions().items()]
            save(new_data)
        note = "" if ok else " (Note: the pre-restore backup could not be sent.)"
        return self.redirect("/admin?msg=" + quote(
            "Restore complete. Backup date: %s. Users: %d.%s" % (
                payload.get("created_ist", "?"),
                len(new_data.get("users", [])), note)))

    def handle_post(self):
        path = norm_path(urlparse(self.path).path)
        if path in ("/admin/backup-now", "/admin/backup-restore"):
            if not self.admin():
                return self.redirect("/admin")
            if path == "/admin/backup-now":
                self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
                _ok, msg = send_backup("manual")
                return self.redirect("/admin?msg=" + quote(msg))
            return self._handle_restore()
        f = self.form()
        if path == "/api/run":
            user = self.user()
            if not user:
                return self.send_json({"ok": False, "error": "Please sign in first."}, 401)
            slug, value = str(f.get("slug", "")), str(f.get("value", ""))[:300]
            # 1) check tool + balance, deduct first (atomic under lock)
            with LOCK:
                d = load()
                me = find_user(d, user)
                if not me:
                    return self.send_json({"ok": False, "error": "Please sign in first."}, 401)
                tool = next((t for t in all_tools(d) if t["slug"] == slug), None)
                if not tool:
                    return self.send_json({"ok": False, "error": "Tool not found or turned off."}, 404)
                price = tool["price_paise"]
                if me["wallet_paise"] < price:
                    return self.send_json({"ok": False, "balance": fmt_money(me["wallet_paise"]),
                        "error": f"Wallet balance is low. This lookup costs {fmt_money(price)} and your "
                                 f"balance is {fmt_money(me['wallet_paise'])}. Please add money from the Wallet page."})
                me["wallet_paise"] -= price
                d["transactions"].append({"id": secrets.token_hex(4), "user": user, "amount": -price,
                                          "type": "lookup", "note": f"Lookup: {tool['name']}",
                                          "time": now_iso()})
                save(d)
                api = next((a for a in d["apis"] if "api-" + a["id"] == slug), None)
            # 2) run the lookup
            try:
                if slug in RUNNERS:
                    result = RUNNERS[slug](value)
                    if not result:
                        raise ValueError("No result found for this input.")
                    rows_out, raw = result, json.dumps(result, indent=2)
                elif api is not None:
                    rows_out, raw = run_custom_api(api, value)
                    if not rows_out:
                        raise ValueError("No result found for this input.")
                else:
                    raise ValueError("Tool not found.")
            except Exception as e:
                # 3) fail / no result -> automatic full refund + history
                msg = str(e) if isinstance(e, ValueError) else "Lookup failed. Check the value and try again."
                with LOCK:
                    d = load()
                    me = find_user(d, user)
                    if me:
                        me["wallet_paise"] += price
                    d["transactions"].append({"id": secrets.token_hex(4), "user": user, "amount": price,
                                              "type": "refund",
                                              "note": f"Auto-refund (no result): {tool['name']}",
                                              "time": now_iso()})
                    d["history"].append({"id": secrets.token_hex(4), "user": user, "tool": slug,
                                         "tool_name": tool["name"], "input": value[:120],
                                         "price": price, "status": "refunded", "time": now_iso()})
                    d["history"] = d["history"][-2000:]
                    d["transactions"] = d["transactions"][-5000:]
                    save(d)
                    balance = me["wallet_paise"] if me else 0
                return self.send_json({"ok": False, "refunded": True, "balance": fmt_money(balance),
                                       "error": f"{msg} ↩️ {fmt_money(price)} refunded to your wallet. "
                                                f"Balance: {fmt_money(balance)}"})
            # 4) success -> history
            with LOCK:
                d = load()
                d["lookups"] += 1
                d["history"].append({"id": secrets.token_hex(4), "user": user, "tool": slug,
                                     "tool_name": tool["name"], "input": value[:120],
                                     "price": price, "status": "success", "time": now_iso()})
                d["history"] = d["history"][-2000:]
                d["transactions"] = d["transactions"][-5000:]
                save(d)
                _me = find_user(d, user)
                balance = _me["wallet_paise"] if _me else 0
            safe = [{"field": esc(r["field"]), "value": esc(r["value"])} for r in rows_out]
            return self.send_json({"ok": True, "rows": safe, "raw": raw,
                                   "charged": fmt_money(price), "balance": fmt_money(balance)})
        if path == "/auth/email-otp/request":
            nxt = str(f.get("next", "login"))
            back = "/signup" if nxt == "signup" else "/login"
            email_raw = str(f.get("email", ""))
            name = str(f.get("name", "")).strip()[:60]
            remember = "1" if f.get("remember") == "1" else ""
            def otp_fail(msg):
                if nxt == "verify":
                    return self.redirect(
                        "/auth/email-otp?email=" + quote(email_raw)
                        + "&remember=" + remember + "&name=" + quote(name)
                        + "&err=" + quote(msg))
                return self.redirect(back + "?err=" + quote(msg))
            # Bot protection: honeypot bhara ho ya form palak jhapakte
            # bhar diya gaya ho (2 second se kam) to OTP mat bhejo
            try:
                form_ms = time.time() * 1000 - int(f.get("form_ts") or 0)
            except (TypeError, ValueError):
                form_ms = -1
            if str(f.get("website", "")).strip() or 0 <= form_ms < 2000:
                return otp_fail("Your request could not be completed. "
                                "Please refresh the page and try again.")
            email, canon, err = email_login_check(email_raw)
            if err:
                return otp_fail(err)
            with LOCK:
                d = load()
            if not email_otp_ready(d):
                return otp_fail("Email sign-in is being set up. Please "
                                "sign in with email and password for now.")
            ip_key = "ip:" + self.client_ip()
            email_key = "email:" + canon
            if (not _rate_peek(_email_otp_req_hits, ip_key, 10, 3600)
                    or not _rate_peek(_email_otp_req_hits, email_key, 5, 3600)):
                return otp_fail("Too many OTP requests. Please try again "
                                "after one hour.")
            now = time.time()
            for c in [c for c, v in _email_otp_challenges.items()
                      if v["exp"] < now]:
                _email_otp_challenges.pop(c, None)
            existing = _email_otp_challenges.get(canon)
            if existing and now - existing["last_sent"] < EMAIL_OTP_RESEND_GAP:
                return otp_fail("OTP already sent. Please wait 1 minute "
                                "before asking for a new OTP.")
            otp = f"{secrets.randbelow(1000000):06d}"
            _email_otp_challenges[canon] = {
                "hash": _email_otp_hash(canon, otp),
                "exp": now + EMAIL_OTP_TTL, "tries": 0,
                "last_sent": now, "name": name}
            if not _send_otp_email(d, email, otp):
                _email_otp_challenges.pop(canon, None)
                return otp_fail("We could not send the OTP email right "
                                "now. Please try again after some time.")
            _rate_hit(_email_otp_req_hits, ip_key, 3600)
            _rate_hit(_email_otp_req_hits, email_key, 3600)
            return self.redirect(
                "/auth/email-otp?email=" + quote(email)
                + "&remember=" + remember + "&name=" + quote(name)
                + "&msg=" + quote("OTP sent to your Gmail. It is valid "
                                  "for 5 minutes."))
        if path == "/auth/email-otp/verify":
            email, canon, err = email_login_check(f.get("email", ""))
            name = str(f.get("name", "")).strip()[:60]
            remember = f.get("remember") == "1"
            if err:
                return self.redirect("/login?err=" + quote(err))
            def verify_fail(msg):
                return self.redirect(
                    "/auth/email-otp?email=" + quote(email)
                    + "&remember=" + ("1" if remember else "")
                    + "&name=" + quote(name) + "&err=" + quote(msg))
            ip = self.client_ip()
            if not _rate_peek(_email_otp_verify_hits, ip, 20, 900):
                return verify_fail("Too many wrong OTP tries. Please try "
                                   "again after 15 minutes.")
            ch = _email_otp_challenges.get(canon)
            if not ch or ch["exp"] < time.time():
                _email_otp_challenges.pop(canon, None)
                return verify_fail("The OTP has expired. Please ask for "
                                   "a new OTP.")
            otp = re.sub(r"\s", "", str(f.get("otp", "")))
            if not (re.fullmatch(r"\d{6}", otp)
                    and hmac.compare_digest(_email_otp_hash(canon, otp),
                                            ch["hash"])):
                _rate_hit(_email_otp_verify_hits, ip, 900)
                ch["tries"] += 1
                if ch["tries"] >= EMAIL_OTP_MAX_TRIES:
                    _email_otp_challenges.pop(canon, None)
                    return verify_fail("Too many wrong OTP tries. This OTP "
                                       "is now closed. Please ask for a "
                                       "new OTP.")
                time.sleep(0.4)
                return verify_fail(
                    f"Wrong OTP. Tries left: "
                    f"{EMAIL_OTP_MAX_TRIES - ch['tries']}.")
            _email_otp_challenges.pop(canon, None)  # OTP ek hi baar chalega
            with LOCK:
                d = load()
                uid, is_new, bonus = email_otp_login_user(
                    d, email, ch.get("name") or name)
                save(d)
            dest = ("/wallet?msg=" + quote(
                        f"Welcome! {fmt_money(bonus)} bonus added to your wallet.")
                    if is_new else "/services")
            return self.redirect(dest, self.user_session_cookie(uid, remember))
        if path == "/signup":
            if not _rate_ok(_user_auth_hits, self.client_ip(), 10):
                return self.redirect("/signup?err=" + quote(
                    "Too many tries. Please wait 10 minutes and try again."))
            uid = str(f.get("id", "")).strip().lower()
            pw = str(f.get("password", ""))
            name = str(f.get("name", "")).strip()[:60]
            if (not re.fullmatch(r"[a-z0-9._%+@-]{3,80}", uid)
                    or not 6 <= len(pw) <= 200 or not name):
                return self.redirect("/signup?err=" + quote("Fill all fields. Password must be 6+ characters."))
            with LOCK:
                d = load()
                if find_user(d, uid) or find_user_by_email(d, uid):
                    return self.redirect("/signup?err=" + quote("Account already exists. Please sign in."))
                salt, h = hash_pw(pw)
                bonus = welcome_bonus_paise(d)
                d["users"].append({"id": uid, "name": name, "salt": salt, "hash": h,
                                   "plan": "free", "wallet_paise": bonus, "bonus_given": True})
                d["transactions"].append({"id": secrets.token_hex(4), "user": uid, "amount": bonus,
                                          "type": "bonus", "note": "Welcome bonus", "time": now_iso()})
                save(d)
            return self.redirect("/wallet?msg=" + quote(f"Welcome! {fmt_money(bonus)} bonus added to your wallet."),
                                 self.user_session_cookie(uid, f.get("remember") == "1"))
        if path == "/login":
            if not _rate_ok(_user_auth_hits, self.client_ip(), 30):
                return self.redirect("/login?err=" + quote(
                    "Too many tries. Please wait 10 minutes and try again."))
            uid = str(f.get("id", "")).strip().lower()
            pw = str(f.get("password", ""))[:200]
            with LOCK:
                d = load()
            me = find_user(d, uid) or find_user_by_email(d, uid)
            if (not me or not me.get("salt") or not me.get("hash")
                    or not hmac.compare_digest(hash_pw(pw, me["salt"])[1], me["hash"])):
                return self.redirect("/login?err=" + quote("Wrong ID or password."))
            return self.redirect("/services",
                                 self.user_session_cookie(me["id"], f.get("remember") == "1"))
        if path == "/wallet/topup":
            user = self.user()
            if not user:
                return self.redirect("/login")
            amount = parse_rupees(f.get("amount", ""))
            utr = str(f.get("utr", "")).strip()[:40]
            if not amount or amount <= 0 or amount > 10000000 or len(utr) < 6:
                return self.redirect("/wallet?msg=" + quote("Enter a valid amount and your UPI reference (UTR) number."))
            with LOCK:
                d = load()
                if any(r["utr"] == utr and r["status"] in ("pending", "approved")
                       for r in d["topup_requests"]):
                    return self.redirect("/wallet?msg=" + quote("This UTR is already submitted. Please wait for approval."))
                req_id = secrets.token_hex(6)
                d["topup_requests"].append(
                    {"id": req_id, "user": user, "amount": amount,
                     "utr": utr, "note": str(f.get("note", ""))[:120],
                     "status": "pending", "time": now_iso(), "bill_sent": False,
                     "time_ist": datetime.now(IST).strftime(
                         "%d %b %Y, %I:%M %p IST")})
                save(d)
            # Bill turant order bot par Roy ko (background mein, taaki
            # relay so raha ho to user ka page na atke; fail ho to
            # scheduler har minute dobara bhejega)
            _notify_topup_bill_async(req_id)
            return self.redirect("/wallet?msg=" + quote(
                f"Top-up request of {fmt_money(amount)} submitted. Our team will verify your UPI payment and credit your wallet."))
        if path == "/relay/admin-otp-decide":
            # Roy ne Telegram par "Haan, main hu" / "Main nahi hu" dabaya.
            # Sirf sahi relay secret par chalta hai. Reject par challenge
            # turant khatam (OTP bekar); approve par sirf nishan — session
            # tabhi banta hai jab sahi OTP bhi dala gaya ho.
            if not OTP_RELAY_SECRET:
                return self.send_json({"ok": False, "error": "not configured"}, 503)
            if not _rate_ok(_relay_decide_hits, self.client_ip(), 30):
                return self.send_json({"ok": False, "error": "too many tries"}, 429)
            if not hmac.compare_digest(
                    str(self.headers.get("x-osint-otp-secret", "")),
                    OTP_RELAY_SECRET):
                return self.send_json({"ok": False, "error": "unauthorized"}, 401)
            decision = str(f.get("decision", ""))
            if decision not in ("approved", "rejected"):
                return self.send_json({"ok": False, "error": "bad decision"}, 400)
            cid = str(f.get("cid", ""))
            ch = _admin_challenges.get(cid)
            if not ch or ch["exp"] < time.time():
                _admin_challenges.pop(cid, None)
                return self.send_json({"ok": False, "error": "challenge expired"})
            if decision == "rejected":
                _admin_challenges.pop(cid, None)
                print("admin login blocked by roy", flush=True)
                return self.send_json({"ok": True, "status": "rejected"})
            ch["approved"] = True
            print("admin login confirmed by roy otp_ok=%s"
                  % bool(ch.get("otp_ok")), flush=True)
            return self.send_json({"ok": True, "status": "approved",
                                   "otpVerified": bool(ch.get("otp_ok"))})
        if path == "/relay/topup-decide":
            # Order bot ke Approve/Reject button ka decision relay yahan
            # bhejta hai. Sirf sahi relay secret par chalta hai; customer
            # ko Roy ka username isse kabhi nahi dikhta (jawab sirf relay
            # ko jata hai, jo Roy ke DM mein bill update karta hai).
            if not OTP_RELAY_SECRET:
                return self.send_json({"ok": False, "error": "not configured"}, 503)
            if not _rate_ok(_relay_decide_hits, self.client_ip(), 30):
                return self.send_json({"ok": False, "error": "too many tries"}, 429)
            if not hmac.compare_digest(
                    str(self.headers.get("x-osint-otp-secret", "")),
                    OTP_RELAY_SECRET):
                return self.send_json({"ok": False, "error": "unauthorized"}, 401)
            decision = str(f.get("decision", ""))
            if decision not in ("approved", "rejected"):
                return self.send_json({"ok": False, "error": "bad decision"}, 400)
            with LOCK:
                d = load()
                req, already, balance = decide_topup(
                    d, str(f.get("id", "")), decision, via="order bot")
                if req and not already:
                    save(d)
            if not req:
                return self.send_json({"ok": False, "error": "request not found"}, 404)
            return self.send_json({
                "ok": True, "status": req["status"], "already": already,
                "amount": fmt_money(req["amount"]), "user": req["user"],
                "utr": req["utr"],
                "balance": fmt_money(balance) if balance is not None else None})
        if path == "/admin/login":
            if not _admin_rate_ok(self.client_ip()):
                return self.redirect("/admin?err=" + quote(
                    "Too many login attempts. Please wait 10 minutes and try again."))
            if not (ADMIN_PASSWORD and
                    hmac.compare_digest(str(f.get("id", "")), ADMIN_USER) and
                    hmac.compare_digest(str(f.get("password", "")), ADMIN_PASSWORD)):
                # Galat password par OTP bilkul nahi jata
                return self.redirect("/admin?err=" + quote("Wrong admin ID or password."))
            if not OTP_RELAY_SECRET:
                # OTP setup abhi nahi hua: purana password-only login,
                # taaki admin lock na ho. Secret set hote hi OTP lazmi hai.
                record_admin_login("password only (OTP not set up)",
                                   self.client_ip())
                return self.redirect("/admin",
                                     self.admin_session_cookie())
            cid = _new_admin_challenge()
            if not cid:
                return self.redirect("/admin?err=" + quote(
                    "The OTP could not be sent on Telegram. Please try logging in again after a minute."))
            return self.redirect("/admin/otp?cid=" + quote(cid))
        if path == "/admin/login/otp":
            cid = str(f.get("cid", ""))
            ch = _admin_challenges.get(cid)
            if not ch or ch["exp"] < time.time():
                _admin_challenges.pop(cid, None)
                return self.redirect("/admin?err=" + quote(
                    "The OTP has expired. Please log in again."))
            otp = re.sub(r"\s", "", str(f.get("otp", "")))
            if hmac.compare_digest(_otp_hash(cid, otp), ch["hash"]):
                ch["otp_ok"] = True
                if not ch.get("approved"):
                    # OTP sahi, lekin Roy ka "Haan, main hu" baaki hai
                    return self.redirect("/admin/otp/wait?cid=" + quote(cid))
                _admin_challenges.pop(cid, None)
                record_admin_login("password + Telegram OTP + confirm",
                                   self.client_ip())
                return self.redirect("/admin",
                                     self.admin_session_cookie())
            ch["tries"] += 1
            if ch["tries"] >= OTP_MAX_TRIES:
                _admin_challenges.pop(cid, None)
                return self.redirect("/admin?err=" + quote(
                    "Wrong OTP 3 times. Please log in again to get a new OTP."))
            return self.redirect("/admin/otp?cid=" + quote(cid) + "&err=" +
                                 quote("Wrong OTP. Please try again."))
        if path in ("/admin/device-logout", "/admin/devices-logout-all"):
            sid = self.admin_sid()
            if not sid:
                return self.redirect("/admin")
            clear = "admin_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
            if path == "/admin/devices-logout-all":
                revoke_all_admin_sessions()
                return self.redirect("/admin?err=" + quote(
                    "All devices are logged out, including this one. "
                    "Please log in again."), clear)
            target = str(f.get("id", ""))
            if not revoke_admin_session(target):
                return self.redirect("/admin?msg=" + quote(
                    "That device is already logged out."))
            if target == sid:
                return self.redirect("/admin?err=" + quote(
                    "This device is logged out. Please log in again."), clear)
            return self.redirect("/admin?msg=" + quote(
                "That device is logged out. Its admin panel is closed."))
        if path.startswith("/admin/"):
            if not self.admin():
                return self.redirect("/admin")
            with LOCK:
                d = load()
                if path == "/admin/api-add":
                    url = str(f.get("url", "")).strip()
                    if not url.startswith("https://") or "{input}" not in url:
                        return self.redirect("/admin?msg=" + quote("API URL must start with https:// and contain {input}"))
                    cat = f.get("cat") if f.get("cat") in CAT_BY_NAME else "Business & Verification"
                    auth = f.get("auth") if f.get("auth") in (
                        "header", "bearer", "query", "none") else "header"
                    key_name = str(f.get("key_name", "X-API-Key")).strip()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", key_name):
                        key_name = "X-API-Key"
                    d["apis"].append({"id": secrets.token_hex(4),
                                      "name": str(f.get("name", "API Tool"))[:60], "cat": cat,
                                      "desc": str(f.get("desc", ""))[:160],
                                      "input_label": str(f.get("input_label", "Input"))[:60],
                                      "price_paise": max(0, parse_rupees(
                                          f.get("price", "2"), 200) or 0),
                                      "url": url[:500], "auth": auth,
                                      "key_name": key_name,
                                      "key": str(f.get("key", "")).strip()[:500],
                                      "enabled": True})
                    msg = "API connected. It is now a tool in the directory."
                elif path == "/admin/api-toggle":
                    for a in d["apis"]:
                        if a["id"] == f.get("id"):
                            a["enabled"] = not a.get("enabled", True)
                    msg = "API updated."
                elif path == "/admin/api-delete":
                    d["apis"] = [a for a in d["apis"] if a["id"] != f.get("id")]
                    msg = "API deleted."
                elif path == "/admin/tool-toggle":
                    slug = str(f.get("slug", ""))
                    if slug.startswith("api-"):
                        for a in d["apis"]:
                            if a["id"] == slug[4:]:
                                a["enabled"] = not a.get("enabled", True)
                    else:
                        d["tool_off"] = [x for x in d["tool_off"] if x != slug] \
                            if slug in d["tool_off"] else d["tool_off"] + [slug]
                    msg = "Tool updated."
                elif path == "/admin/tool-prices":
                    for t in all_tools(d, include_off=True):
                        v = parse_rupees(f.get("price_" + t["slug"], ""))
                        if v is not None and v >= 0:
                            d["tool_prices"][t["slug"]] = v
                    msg = "Tool prices saved."
                elif path == "/admin/wallet-adjust":
                    amount = parse_rupees(str(f.get("amount", "")).replace("+", ""))
                    target = find_user(d, str(f.get("id", "")))
                    if target is None or amount is None or amount == 0:
                        msg = "Enter a valid amount like +100 or -50."
                    elif target["wallet_paise"] + amount < 0:
                        msg = "That would make the wallet negative. Not done."
                    else:
                        target["wallet_paise"] += amount
                        d["transactions"].append(
                            {"id": secrets.token_hex(4), "user": target["id"], "amount": amount,
                             "type": "admin", "note": "Admin adjustment: " +
                             (str(f.get("note", "")).strip()[:80] or "wallet top-up"),
                             "time": now_iso()})
                        msg = f"Wallet updated. {target['id']} balance is now {fmt_money(target['wallet_paise'])}."
                elif path == "/admin/topup-decide":
                    decision = ("approved" if f.get("decision") == "approved"
                                else "rejected")
                    req, already, _bal = decide_topup(
                        d, str(f.get("id", "")), decision, via="admin panel")
                    if not req or already:
                        msg = "Request not found or already decided."
                    elif decision == "approved":
                        msg = f"Top-up approved. {fmt_money(req['amount'])} credited to {req['user']}."
                    else:
                        msg = "Top-up request rejected."
                elif path == "/admin/google-settings":
                    d["settings"]["google_client_id"] = \
                        str(f.get("google_client_id", "")).strip()[:200]
                    new_sec = str(f.get("google_client_secret", "")).strip()
                    if new_sec:  # khali chhoda = purana secret waisa hi rahe
                        d["settings"]["google_client_secret"] = new_sec[:200]
                    msg = ("Google login is ON. Users can now sign in with Google."
                           if all(google_creds(d)) else
                           "Google settings saved. Add both Client ID and "
                           "Client secret to turn Google login on.")
                elif path == "/admin/email-settings":
                    provider = str(f.get("email_provider", "")).strip().lower()
                    sender = str(f.get("email_from", "")).strip().lower()[:120]
                    if provider not in ("", "brevo", "resend", "sendgrid", "smtp"):
                        msg = "Please select a valid email provider."
                    elif sender and not normalize_email(sender):
                        msg = "Please enter a correct sender email address."
                    else:
                        d["settings"]["email_provider"] = provider
                        d["settings"]["email_from"] = sender
                        d["settings"]["email_from_name"] = \
                            str(f.get("email_from_name", "")).strip()[:60]
                        new_key = str(f.get("email_api_key", "")).strip()
                        if new_key:  # khali chhoda = purani key waisi hi rahe
                            d["settings"]["email_api_key_enc"] = \
                                encrypt_secret(new_key[:500])
                        d["settings"]["smtp_host"] = \
                            str(f.get("smtp_host", "")).strip()[:120]
                        try:
                            smtp_port = int(str(f.get("smtp_port", "")).strip())
                        except ValueError:
                            smtp_port = 587
                        d["settings"]["smtp_port"] = \
                            str(min(65535, max(1, smtp_port)))
                        d["settings"]["smtp_user"] = \
                            str(f.get("smtp_user", "")).strip()[:120]
                        new_pass = str(f.get("smtp_pass", ""))
                        if new_pass.strip():
                            d["settings"]["smtp_pass_enc"] = \
                                encrypt_secret(new_pass[:500])
                        d["settings"]["smtp_secure"] = \
                            "1" if f.get("smtp_secure") == "1" else ""
                        msg = ("Email OTP is Ready. Users can now sign in "
                               "with a Gmail OTP."
                               if email_otp_ready(d) else
                               "Email OTP settings saved. Status: Not set — "
                               "add the provider, API key and sender email "
                               "to turn Gmail OTP on.")
                elif path == "/admin/settings":
                    for k in SEED["settings"]:
                        if k.startswith(("google_", "email_", "smtp_")):
                            continue
                        if k in f:
                            d["settings"][k] = str(f[k])[:200]
                    msg = "Settings saved."
                else:
                    msg = "Unknown action."
                save(d)
            return self.redirect("/admin?msg=" + quote(msg))
        return self.send_html("Not found", 404)

if __name__ == "__main__":
    print(f"Rishu OSINT running on port {PORT}", flush=True)
    threading.Thread(target=_backup_scheduler, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
