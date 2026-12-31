#!/usr/bin/env python3
"""Rishu OSINT - public information tools workspace. Stdlib only.
Safe public tools only (DNS, WHOIS/RDAP, IP, SSL, IFSC, PIN, username).
Admin can connect extra APIs later from the admin panel; API keys stay
server-side and are never sent to the browser.
Data lives in Postgres when DATABASE_URL is set (permanent), else data.json.
"""
import hashlib, hmac, html, ipaddress, json, os, re, secrets, socket, ssl, threading, time
import urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, unquote

PORT = int(os.environ.get("PORT", "10000"))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET = os.environ.get("SECRET_KEY", "rishu-osint-change-me")
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
LOCK = threading.Lock()

BUILTIN_TOOLS = [
    {"slug": "dns-lookup", "name": "DNS Lookup", "cat": "Domain & Network", "icon": "🌐",
     "desc": "A, AAAA, MX, NS, TXT and CNAME records of any domain.", "input": "Domain (example.com)", "plan": "free"},
    {"slug": "whois", "name": "Domain WHOIS", "cat": "Domain & Network", "icon": "🗂️",
     "desc": "Registrar, creation and expiry dates from public RDAP data.", "input": "Domain (example.com)", "plan": "free"},
    {"slug": "ip-info", "name": "IP Information", "cat": "Domain & Network", "icon": "📍",
     "desc": "Country, city, ISP and ASN for a public IP address.", "input": "IP address (8.8.8.8)", "plan": "free"},
    {"slug": "ssl-check", "name": "SSL Certificate Check", "cat": "Domain & Network", "icon": "🔒",
     "desc": "Certificate issuer and expiry date of a website.", "input": "Domain (example.com)", "plan": "free"},
    {"slug": "http-headers", "name": "HTTP Headers", "cat": "Domain & Network", "icon": "🧾",
     "desc": "Response headers and status of a public website.", "input": "Website (https://example.com)", "plan": "free"},
    {"slug": "ifsc-lookup", "name": "IFSC Lookup", "cat": "Banking & Codes", "icon": "🏦",
     "desc": "Bank, branch and address for an IFSC code.", "input": "IFSC code (SBIN0001234)", "plan": "free"},
    {"slug": "pin-lookup", "name": "PIN Code Lookup", "cat": "Banking & Codes", "icon": "✉️",
     "desc": "Post offices and district for an Indian PIN code.", "input": "PIN code (110001)", "plan": "free"},
    {"slug": "username-check", "name": "Username Check", "cat": "Public Profiles", "icon": "👤",
     "desc": "Check if a username exists on GitHub, GitLab and more.", "input": "Username", "plan": "free"},
]

SEED = {
    "users": [], "apis": [], "tool_off": [], "lookups": 0,
    "settings": {"site_name": "Rishu OSINT", "tagline": "Public information, organised in one workspace.",
                 "pro_price": "₹199", "pro_period": "/ month", "support": "@rishudark"},
}

DATABASE_URL = os.environ.get("DATABASE_URL", "")
def _db():
    import psycopg2
    conn = psycopg2.connect(DATABASE_URL, connect_timeout=8)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE IF NOT EXISTS app_state (id INT PRIMARY KEY, data JSONB)")
    conn.commit()
    return conn

def load():
    if DATABASE_URL:
        try:
            conn = _db()
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM app_state WHERE id=1")
                row = cur.fetchone()
            conn.close()
            d = row[0] if row else json.loads(json.dumps(SEED))
            for k, v in SEED.items(): d.setdefault(k, json.loads(json.dumps(v)))
            return d
        except Exception as e:
            print("DB load failed, using seed:", e, flush=True)
            return json.loads(json.dumps(SEED))
    try:
        with open(DATA_FILE) as f: d = json.load(f)
        for k, v in SEED.items(): d.setdefault(k, json.loads(json.dumps(v)))
        return d
    except Exception:
        return json.loads(json.dumps(SEED))

def save(d):
    if DATABASE_URL:
        try:
            conn = _db()
            with conn.cursor() as cur:
                cur.execute("INSERT INTO app_state(id,data) VALUES(1,%s::jsonb) "
                            "ON CONFLICT(id) DO UPDATE SET data=EXCLUDED.data", (json.dumps(d),))
            conn.commit(); conn.close(); return
        except Exception as e:
            print("DB save failed:", e, flush=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f)
    os.replace(tmp, DATA_FILE)

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt, hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 60000).hex()

def sign(val):
    return hmac.new(SECRET.encode(), val.encode(), hashlib.sha256).hexdigest()[:32]

def make_cookie(user, role):
    exp = str(int(time.time()) + 7 * 86400)
    base = f"{role}:{quote(user)}:{exp}"
    return base + ":" + sign(base)

def parse_cookie(raw, role):
    if not raw: return None
    for part in raw.split(";"):
        part = part.strip()
        if part.startswith(role + "_session="):
            val = part.split("=", 1)[1]
            bits = val.rsplit(":", 1)
            if len(bits) == 2 and hmac.compare_digest(bits[1], sign(bits[0])):
                r, user, exp = bits[0].split(":", 2)
                if r == role and int(exp) > time.time():
                    return unquote(user)
    return None

def esc(s): return html.escape(str(s if s is not None else ""))

def fetch_json(url, headers=None, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "RishuOSINT/1.0", "Accept": "application/json", **(headers or {})})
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
    if not out: raise ValueError("No DNS records found for this domain.")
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
    if not j: raise ValueError("WHOIS data not available for this domain.")
    pairs = [("Domain", j.get("ldhName")), ("Status", ", ".join(j.get("status", [])))]
    for e in j.get("events", []):
        pairs.append((e.get("eventAction", "event").title(), e.get("eventDate", "")[:10]))
    for ent in j.get("entities", []):
        if "registrar" in ent.get("roles", []):
            for item in ent.get("vcardArray", [[], []])[1]:
                if item[0] == "fn": pairs.append(("Registrar", item[3]))
    pairs.append(("Name servers", ", ".join(n.get("ldhName", "") for n in j.get("nameservers", []))))
    return rows(pairs)

def run_ip(v):
    v = v.strip()
    ipaddress.ip_address(v)  # validate
    j = fetch_json(f"https://ipwho.is/{quote(v)}")
    if not j.get("success", True): raise ValueError(j.get("message", "IP not found."))
    conn = j.get("connection", {})
    return rows([("IP", j.get("ip")), ("Type", j.get("type")), ("Country", j.get("country")),
                 ("Region", j.get("region")), ("City", j.get("city")), ("PIN", j.get("postal")),
                 ("Latitude", j.get("latitude")), ("Longitude", j.get("longitude")),
                 ("ISP", conn.get("isp")), ("Organisation", conn.get("org")), ("ASN", conn.get("asn"))])

def run_ssl(v):
    d = clean_domain(v)
    try:
        certs = fetch_json(f"https://crt.sh/?q={quote(d)}&output=json", timeout=15)
        exact = [c for c in certs if d in (c.get("name_value", "").split("\n"))]
        pick = max(exact or certs, key=lambda c: c.get("not_after", ""))
        return rows([("Domain", d), ("Issued to", pick.get("common_name")),
                     ("Issuer", pick.get("issuer_name")), ("Valid from", pick.get("not_before")),
                     ("Valid till", pick.get("not_after")), ("Certificate ID", pick.get("id"))])
    except Exception:
        pass
    ctx = ssl.create_default_context()
    with socket.create_connection((d, 443), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=d) as ss:
            cert = ss.getpeercert()
    def flat(x): return ", ".join(f"{k}={val}" for part in x for k, val in part)
    return rows([("Domain", d), ("Issued to", flat(cert.get("subject", []))),
                 ("Issuer", flat(cert.get("issuer", []))), ("Valid from", cert.get("notBefore")),
                 ("Valid till", cert.get("notAfter")), ("Serial", cert.get("serialNumber"))])

def run_headers(v):
    v = v.strip()
    if not v.startswith(("http://", "https://")): v = "https://" + v
    host = urlparse(v).hostname or ""
    clean_domain(host)
    req = urllib.request.Request(v, method="HEAD", headers={"User-Agent": "RishuOSINT/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return rows([("URL", r.geturl()), ("Status", r.status)] + list(r.headers.items()))
    except urllib.error.HTTPError as e:
        return rows([("URL", v), ("Status", e.code)] + list(e.headers.items()))

def run_ifsc(v):
    code = v.strip().upper()
    if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", code): raise ValueError("Please enter a valid IFSC code.")
    j = fetch_json(f"https://ifsc.razorpay.com/{code}")
    return rows([(k.title(), val) for k, val in j.items()])

def run_pin(v):
    pin = v.strip()
    if not re.fullmatch(r"[1-9][0-9]{5}", pin): raise ValueError("Please enter a valid 6-digit PIN code.")
    try:
        j = fetch_json(f"https://api.postalpincode.in/pincode/{pin}")
        offices = (j[0].get("PostOffice") or []) if j else []
    except Exception:
        offices = []
    if not offices:
        z = fetch_json(f"https://api.zippopotam.us/in/{pin}")
        return rows([("PIN code", z.get("post code")), ("Country", z.get("country"))] +
                    [(pl.get("place name"), f"{pl.get('state','')} ({pl.get('latitude','')}, {pl.get('longitude','')})")
                     for pl in z.get("places", [])])
    if not offices: raise ValueError("No post office found for this PIN code.")
    return [{"field": o.get("Name", ""), "value": f"{o.get('District','')}, {o.get('State','')} ({o.get('BranchType','')})"}
            for o in offices[:30]]

def run_username(v):
    u = v.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,39}", u): raise ValueError("Please enter a valid username.")
    sites = [("GitHub", f"https://github.com/{u}"), ("GitLab", f"https://gitlab.com/{u}"),
             ("Dev.to", f"https://dev.to/{u}"), ("Telegram", f"https://t.me/{u}")]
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
    return out

RUNNERS = {"dns-lookup": run_dns, "whois": run_whois, "ip-info": run_ip, "ssl-check": run_ssl,
           "http-headers": run_headers, "ifsc-lookup": run_ifsc, "pin-lookup": run_pin,
           "username-check": run_username}

def is_private_host(host):
    if host in ("localhost",) or host.endswith(".local"): return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False

def run_custom_api(api, value):
    """Call an admin-connected API. Key stays server-side."""
    url = api["url"].replace("{input}", quote(value.strip(), safe=""))
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or is_private_host(parsed.hostname):
        raise ValueError("This API is not configured safely. Ask the admin to check it.")
    headers = {}
    key = api.get("key", "")
    if key:
        mode = api.get("auth", "header")
        if mode == "bearer": headers["Authorization"] = "Bearer " + key
        elif mode == "query":
            sep = "&" if "?" in url else "?"
            url = url + sep + quote(api.get("key_name") or "api_key") + "=" + quote(key)
        else: headers[api.get("key_name") or "X-API-Key"] = key
    req = urllib.request.Request(url, headers={"User-Agent": "RishuOSINT/1.0", "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read(200000).decode("utf-8", "replace")
    try:
        data = json.loads(body)
    except Exception:
        return [{"field": "Response", "value": body[:2000]}], body[:5000]
    flat = []
    def walk(prefix, obj, depth=0):
        if depth > 3 or len(flat) > 60: return
        if isinstance(obj, dict):
            for k, val in obj.items(): walk(f"{prefix}{k}.", val, depth + 1) if isinstance(val, (dict, list)) else flat.append({"field": (prefix + k), "value": str(val)})
        elif isinstance(obj, list):
            for i, val in enumerate(obj[:20]): walk(f"{prefix}{i}.", val, depth + 1) if isinstance(val, (dict, list)) else flat.append({"field": f"{prefix}{i}", "value": str(val)})
        else:
            flat.append({"field": prefix.rstrip("."), "value": str(obj)})
    walk("", data)
    return flat or [{"field": "Response", "value": body[:2000]}], json.dumps(data, indent=2)[:8000]

def all_tools(d):
    tools = [dict(t) for t in BUILTIN_TOOLS]
    for api in d["apis"]:
        if api.get("enabled", True):
            tools.append({"slug": "api-" + api["id"], "name": api["name"], "cat": api.get("cat", "Connected APIs"),
                          "icon": "🔌", "desc": api.get("desc", "Connected API tool."),
                          "input": api.get("input_label", "Input"), "plan": api.get("plan", "free")})
    return [t for t in tools if t["slug"] not in d["tool_off"]]

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:system-ui,Segoe UI,Roboto,sans-serif;background:#0b1020;color:#e8ecf8}
a{color:#5eead4;text-decoration:none}header{position:sticky;top:0;background:rgba(11,16,32,.92);backdrop-filter:blur(8px);
border-bottom:1px solid #223;padding:14px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;z-index:5}
.logo{font-weight:800;font-size:20px;color:#fff}.logo span{color:#f5c542}nav{margin-left:auto;display:flex;gap:14px;flex-wrap:wrap}
.btn{background:#f5c542;color:#111;border:0;padding:10px 18px;border-radius:10px;font-weight:700;cursor:pointer;display:inline-block}
.btn2{background:#1b2440;color:#e8ecf8;border:1px solid #334}main{max-width:1080px;margin:auto;padding:28px 18px 60px}
.hero{text-align:center;padding:44px 10px}.hero h1{font-size:42px;margin:8px 0}.hero p{color:#aab4d4;font-size:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px;margin-top:20px}
.card{background:#121a33;border:1px solid #22305a;border-radius:16px;padding:20px}.card h3{margin:8px 0}
.card p{color:#aab4d4}.icon{font-size:30px}.cat{color:#5eead4;font-size:12px;text-transform:uppercase;letter-spacing:1px}
input,select,textarea{width:100%;padding:12px;border-radius:10px;border:1px solid #334;background:#0e1530;color:#fff;margin:6px 0 14px}
label{font-size:14px;color:#c6cee8}.box{max-width:440px;margin:30px auto;background:#121a33;border:1px solid #22305a;border-radius:16px;padding:26px}
table{width:100%;border-collapse:collapse;margin-top:16px}td,th{border-bottom:1px solid #22305a;padding:9px;text-align:left;word-break:break-word}
pre{background:#070b18;border:1px solid #22305a;border-radius:12px;padding:14px;overflow:auto;max-height:420px}
.err{background:#3a1220;border:1px solid #7f1d3a;padding:12px;border-radius:10px}.ok{background:#0d2b22;border:1px solid #14532d;padding:12px;border-radius:10px}
.price{font-size:36px;font-weight:800}footer{text-align:center;color:#7c87a8;padding:30px;border-top:1px solid #223}
.search{max-width:520px;margin:10px auto}.small{font-size:13px;color:#93a0c4}h2{margin-top:38px}
"""

def page(title, body, user=None, settings=None):
    s = settings or SEED["settings"]
    nav = '<a href="/#tools">Tools</a><a href="/#plans">Plans</a>'
    if user:
        nav += f'<a href="/app">Workspace</a><span class="small">{esc(user)}</span><a href="/logout">Logout</a>'
    else:
        nav += '<a href="/login">Login</a><a class="btn" href="/signup">Start free</a>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · {esc(s['site_name'])}</title>
<style>{CSS}</style></head><body>
<header><a class="logo" href="/">🔎 {esc(s['site_name'].split()[0])} <span>{esc(' '.join(s['site_name'].split()[1:]) or 'OSINT')}</span></a><nav>{nav}</nav></header>
<main>{body}</main><footer>{esc(s['site_name'])} — public information tools. Support: {esc(s['support'])}<br>
<span class="small">Use only for lawful research on public data.</span></footer></body></html>"""

def tool_cards(tools):
    return "".join(f"""<div class="card tool-card" data-name="{esc((t['name']+' '+t['cat']).lower())}">
<div class="icon">{t['icon']}</div><div class="cat">{esc(t['cat'])}</div><h3>{esc(t['name'])}</h3>
<p>{esc(t['desc'])}</p><a class="btn btn2" href="/app/tool/{esc(t['slug'])}">Open tool</a></div>""" for t in tools)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_html(self, body, code=200, headers=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)
    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def redirect(self, to, cookie=None):
        self.send_response(303); self.send_header("Location", to)
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers()
    def form(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n).decode()
        if "application/json" in self.headers.get("Content-Type", ""):
            try: return json.loads(raw or "{}")
            except Exception: return {}
        return {k: v[0] for k, v in parse_qs(raw).items()}
    def user(self): return parse_cookie(self.headers.get("Cookie", ""), "user")
    def admin(self): return parse_cookie(self.headers.get("Cookie", ""), "admin")

    def do_GET(self):
        u = urlparse(self.path); path = u.path; q = {k: v[0] for k, v in parse_qs(u.query).items()}
        with LOCK: d = load()
        s = d["settings"]; user = self.user()
        if path == "/healthz": return self.send_json({"ok": True, "site": s["site_name"]})
        if path == "/":
            tools = all_tools(d)
            cats = sorted(set(t["cat"] for t in tools))
            body = f"""<section class="hero"><div class="cat">{len(tools)} public tools · {len(cats)} categories</div>
<h1>{esc(s['tagline'])}</h1><p>Domain, network, banking-code and public-profile lookups —
clean result tables and raw JSON, in one simple workspace.</p>
<p><a class="btn" href="/signup">Create free account</a> <a class="btn btn2" href="/login">Login</a></p></section>
<h2 id="tools">Tools</h2><div class="grid">{tool_cards(tools)}</div>
<h2 id="plans">Plans</h2><div class="grid">
<div class="card"><h3>Free</h3><div class="price">₹0</div><p>All public tools, result tables and JSON view.</p>
<a class="btn btn2" href="/signup">Start free</a></div>
<div class="card"><h3>Pro</h3><div class="price">{esc(s['pro_price'])}<span class="small">{esc(s['pro_period'])}</span></div>
<p>Pro tools and connected APIs as they are added. Contact {esc(s['support'])} to upgrade.</p>
<a class="btn" href="/signup">Join now</a></div></div>"""
            return self.send_html(page("Home", body, user, s))
        if path in ("/login", "/signup"):
            signup = path == "/signup"
            body = f"""<div class="box"><h2>{'Create account' if signup else 'Welcome back'}</h2>
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
<form method="post" action="{path}">
{'<label>Your name<input name="name" required></label>' if signup else ''}
<label>Email or mobile<input name="id" required></label>
<label>Password<input type="password" name="password" required minlength="6"></label>
<button class="btn" style="width:100%">{'Sign up' if signup else 'Login'}</button></form>
<p class="small">{'Already have an account? <a href="/login">Login</a>' if signup else 'New here? <a href="/signup">Create account</a>'}</p></div>"""
            return self.send_html(page("Signup" if signup else "Login", body, user, s))
        if path == "/logout":
            return self.redirect("/", "user_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        if path == "/app":
            if not user: return self.redirect("/login")
            me = next((x for x in d["users"] if x["id"] == user), {})
            body = f"""<h1>Workspace</h1><p class="small">Plan: <b>{esc(me.get('plan','free').title())}</b> ·
Total lookups on site: {d['lookups']}</p>
<input class="search" id="q" placeholder="Search tools..." oninput="filterTools()">
<div class="grid" id="tools">{tool_cards(all_tools(d))}</div>
<script>function filterTools(){{let q=document.getElementById('q').value.toLowerCase();
document.querySelectorAll('.tool-card').forEach(c=>c.style.display=c.dataset.name.includes(q)?'':'none')}}</script>"""
            return self.send_html(page("Workspace", body, user, s))
        if path.startswith("/app/tool/"):
            if not user: return self.redirect("/login")
            slug = path.rsplit("/", 1)[1]
            tool = next((t for t in all_tools(d) if t["slug"] == slug), None)
            if not tool: return self.send_html(page("Not found", "<h1>Tool not found</h1>", user, s), 404)
            body = f"""<p><a href="/app">← All tools</a></p><div class="icon">{tool['icon']}</div>
<div class="cat">{esc(tool['cat'])}</div><h1>{esc(tool['name'])}</h1><p>{esc(tool['desc'])}</p>
<label>{esc(tool['input'])}<input id="val" placeholder="{esc(tool['input'])}"></label>
<button class="btn" onclick="run()">Search</button> <span id="msg" class="small"></span>
<div id="out"></div>
<script>
async function run(){{let v=document.getElementById('val').value.trim();let m=document.getElementById('msg');
let o=document.getElementById('out');if(!v){{m.textContent='Please enter a value.';return}}
m.textContent='Searching...';o.innerHTML='';
try{{let r=await fetch('/api/run',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify({{slug:'{esc(slug)}',value:v}})}});let j=await r.json();m.textContent='';
if(!j.ok){{o.innerHTML='<p class="err">'+j.error+'</p>';return}}
let h='<table><tr><th>Field</th><th>Value</th></tr>';
j.rows.forEach(x=>{{h+='<tr><td>'+x.field+'</td><td>'+x.value+'</td></tr>'}});h+='</table>';
if(j.raw)h+='<h3>Raw JSON</h3><pre>'+j.raw.replace(/</g,'&lt;')+'</pre>';o.innerHTML=h;
}}catch(e){{m.textContent='Something went wrong. Try again.'}}}}
document.getElementById('val').addEventListener('keydown',e=>{{if(e.key==='Enter')run()}});
</script>"""
            return self.send_html(page(tool["name"], body, user, s))
        if path == "/admin":
            if not self.admin():
                body = f"""<div class="box"><h2>Admin login</h2>
{f'<p class="err">{esc(q["err"])}</p>' if q.get("err") else ''}
<form method="post" action="/admin/login"><label>Admin ID<input name="id" required></label>
<label>Password<input type="password" name="password" required></label>
<button class="btn" style="width:100%">Login</button></form></div>"""
                return self.send_html(page("Admin", body, None, s))
            return self.send_html(page("Admin panel", self.admin_body(d, q), None, s))
        if path == "/admin/logout":
            return self.redirect("/admin", "admin_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        return self.send_html(page("Not found", "<h1>Page not found</h1>", user, s), 404)

    def admin_body(self, d, q):
        users = "".join(f"""<tr><td>{esc(x['name'])}</td><td>{esc(x['id'])}</td><td>{esc(x['plan'])}</td>
<td><form method="post" action="/admin/user-plan"><input type="hidden" name="id" value="{esc(x['id'])}">
<select name="plan"><option {'selected' if x['plan']=='free' else ''}>free</option>
<option {'selected' if x['plan']=='pro' else ''}>pro</option></select>
<button class="btn btn2">Save</button></form></td></tr>""" for x in d["users"]) or '<tr><td colspan="4">No users yet</td></tr>'
        tools = ""
        for t in BUILTIN_TOOLS:
            off = t["slug"] in d["tool_off"]
            tools += f"""<tr><td>{t['icon']} {esc(t['name'])}</td><td>{'Off' if off else 'On'}</td>
<td><form method="post" action="/admin/tool-toggle"><input type="hidden" name="slug" value="{t['slug']}">
<button class="btn btn2">{'Turn on' if off else 'Turn off'}</button></form></td></tr>"""
        apis = ""
        for a in d["apis"]:
            masked = ("••••" + a["key"][-4:]) if a.get("key") else "no key"
            apis += f"""<tr><td><b>{esc(a['name'])}</b><br><span class="small">{esc(a['url'])}</span></td>
<td>{esc(a.get('cat',''))}</td><td>{masked}</td><td>{'On' if a.get('enabled',True) else 'Off'}</td>
<td><form method="post" action="/admin/api-toggle" style="display:inline"><input type="hidden" name="id" value="{a['id']}">
<button class="btn btn2">{'Off' if a.get('enabled',True) else 'On'}</button></form>
<form method="post" action="/admin/api-delete" style="display:inline"><input type="hidden" name="id" value="{a['id']}">
<button class="btn btn2">Delete</button></form></td></tr>"""
        if not apis: apis = '<tr><td colspan="5">No APIs connected yet. Add one below.</td></tr>'
        s = d["settings"]
        return f"""<h1>Admin panel</h1><p class="small">{len(d['users'])} users · {len(d['apis'])} connected APIs ·
{d['lookups']} lookups · <a href="/admin/logout">Logout</a></p>
{f'<p class="ok">{esc(q["msg"])}</p>' if q.get("msg") else ''}
<h2>🔌 Connect an API (new tool)</h2>
<p class="small">Paste the API URL with <b>{{input}}</b> where the user's value goes,
for example <code>https://api.example.com/lookup?domain={{input}}</code>.
The key is stored on the server only and never shown to users.</p>
<form method="post" action="/admin/api-add"><div class="grid">
<label>Tool name<input name="name" required placeholder="My Lookup Tool"></label>
<label>Category<input name="cat" value="Connected APIs"></label>
<label>Input label<input name="input_label" value="Input" placeholder="Domain / code / number"></label>
<label>Plan<select name="plan"><option>free</option><option>pro</option></select></label></div>
<label>API URL (use {{input}})<input name="url" required placeholder="https://api.example.com/lookup?q={{input}}"></label>
<label>Description<input name="desc" placeholder="What this tool shows"></label>
<div class="grid"><label>Key type<select name="auth"><option value="header">Header</option>
<option value="bearer">Bearer token</option><option value="query">Query parameter</option><option value="none">No key</option></select></label>
<label>Key name<input name="key_name" value="X-API-Key"></label>
<label>API key<input name="key" placeholder="Paste key (hidden after save)"></label></div>
<button class="btn">Connect API</button></form>
<h2>Connected APIs</h2><table><tr><th>Tool / URL</th><th>Category</th><th>Key</th><th>Status</th><th></th></tr>{apis}</table>
<h2>Built-in tools</h2><table><tr><th>Tool</th><th>Status</th><th></th></tr>{tools}</table>
<h2>Users</h2><table><tr><th>Name</th><th>ID</th><th>Plan</th><th>Change</th></tr>{users}</table>
<h2>Site settings</h2><form method="post" action="/admin/settings">
<label>Site name<input name="site_name" value="{esc(s['site_name'])}"></label>
<label>Tagline<input name="tagline" value="{esc(s['tagline'])}"></label>
<div class="grid"><label>Pro price<input name="pro_price" value="{esc(s['pro_price'])}"></label>
<label>Pro period<input name="pro_period" value="{esc(s['pro_period'])}"></label>
<label>Support<input name="support" value="{esc(s['support'])}"></label></div>
<button class="btn">Save settings</button></form>"""

    def do_POST(self):
        path = urlparse(self.path).path
        f = self.form()
        if path == "/api/run":
            user = self.user()
            if not user: return self.send_json({"ok": False, "error": "Please login first."}, 401)
            slug, value = str(f.get("slug", "")), str(f.get("value", ""))[:300]
            with LOCK: d = load()
            if slug in d["tool_off"]:
                return self.send_json({"ok": False, "error": "This tool is off right now."})
            try:
                if slug in RUNNERS:
                    result = RUNNERS[slug](value)
                    rows_out, raw = result, json.dumps(result, indent=2)
                elif slug.startswith("api-"):
                    api = next((a for a in d["apis"] if a["id"] == slug[4:] and a.get("enabled", True)), None)
                    if not api: return self.send_json({"ok": False, "error": "Tool not found."}, 404)
                    me = next((x for x in d["users"] if x["id"] == user), {})
                    if api.get("plan") == "pro" and me.get("plan") != "pro":
                        return self.send_json({"ok": False, "error": "This is a Pro tool. Please upgrade your plan."})
                    rows_out, raw = run_custom_api(api, value)
                else:
                    return self.send_json({"ok": False, "error": "Tool not found."}, 404)
            except ValueError as e:
                return self.send_json({"ok": False, "error": str(e)})
            except Exception:
                return self.send_json({"ok": False, "error": "Lookup failed. Check the value and try again."})
            with LOCK:
                d = load(); d["lookups"] += 1; save(d)
            safe = [{"field": esc(r["field"]), "value": esc(r["value"])} for r in rows_out]
            return self.send_json({"ok": True, "rows": safe, "raw": raw})
        if path == "/signup":
            uid = str(f.get("id", "")).strip().lower(); pw = str(f.get("password", ""))
            name = str(f.get("name", "")).strip()[:60]
            if not uid or len(pw) < 6 or not name:
                return self.redirect("/signup?err=" + quote("Fill all fields. Password must be 6+ characters."))
            with LOCK:
                d = load()
                if any(x["id"] == uid for x in d["users"]):
                    return self.redirect("/signup?err=" + quote("Account already exists. Please login."))
                salt, h = hash_pw(pw)
                d["users"].append({"id": uid, "name": name, "salt": salt, "hash": h, "plan": "free"})
                save(d)
            return self.redirect("/app", f"user_session={make_cookie(uid,'user')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
        if path == "/login":
            uid = str(f.get("id", "")).strip().lower(); pw = str(f.get("password", ""))
            with LOCK: d = load()
            me = next((x for x in d["users"] if x["id"] == uid), None)
            if not me or not hmac.compare_digest(hash_pw(pw, me["salt"])[1], me["hash"]):
                return self.redirect("/login?err=" + quote("Wrong ID or password."))
            return self.redirect("/app", f"user_session={make_cookie(uid,'user')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
        if path == "/admin/login":
            if ADMIN_PASSWORD and str(f.get("id", "")) == ADMIN_USER and hmac.compare_digest(str(f.get("password", "")), ADMIN_PASSWORD):
                return self.redirect("/admin", f"admin_session={make_cookie(ADMIN_USER,'admin')}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800")
            return self.redirect("/admin?err=" + quote("Wrong admin ID or password."))
        if path.startswith("/admin/"):
            if not self.admin(): return self.redirect("/admin")
            with LOCK:
                d = load()
                if path == "/admin/api-add":
                    url = str(f.get("url", "")).strip()
                    if not url.startswith("https://") or "{input}" not in url:
                        return self.redirect("/admin?msg=" + quote("API URL must start with https:// and contain {input}"))
                    d["apis"].append({"id": secrets.token_hex(4), "name": str(f.get("name", "API Tool"))[:60],
                        "cat": str(f.get("cat", "Connected APIs"))[:40], "desc": str(f.get("desc", ""))[:160],
                        "input_label": str(f.get("input_label", "Input"))[:60], "plan": f.get("plan", "free"),
                        "url": url[:500], "auth": f.get("auth", "header"),
                        "key_name": str(f.get("key_name", "X-API-Key"))[:60],
                        "key": str(f.get("key", ""))[:500], "enabled": True})
                    msg = "API connected. It is now a tool in the workspace."
                elif path == "/admin/api-toggle":
                    for a in d["apis"]:
                        if a["id"] == f.get("id"): a["enabled"] = not a.get("enabled", True)
                    msg = "API updated."
                elif path == "/admin/api-delete":
                    d["apis"] = [a for a in d["apis"] if a["id"] != f.get("id")]; msg = "API deleted."
                elif path == "/admin/tool-toggle":
                    slug = f.get("slug")
                    d["tool_off"] = [x for x in d["tool_off"] if x != slug] if slug in d["tool_off"] else d["tool_off"] + [slug]
                    msg = "Tool updated."
                elif path == "/admin/user-plan":
                    for x in d["users"]:
                        if x["id"] == f.get("id"): x["plan"] = f.get("plan", "free")
                    msg = "User plan updated."
                elif path == "/admin/settings":
                    for k in SEED["settings"]:
                        if f.get(k): d["settings"][k] = str(f[k])[:120]
                    msg = "Settings saved."
                else:
                    msg = "Unknown action."
                save(d)
            return self.redirect("/admin?msg=" + quote(msg))
        return self.send_html("Not found", 404)

if __name__ == "__main__":
    print(f"Rishu OSINT running on port {PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
