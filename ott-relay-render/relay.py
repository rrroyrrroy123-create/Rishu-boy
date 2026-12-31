#!/usr/bin/env python3
"""Poll OTT MARKET store for pending admin OTPs and order notifications,
and send them to Roy's DM (never to any channel). Also runs the anonymous
relay chat on the order bot (@Ottmarketorderbot):

- OTPs go via @panalrishubot (OTP_BOT_TOKEN env, direct Bot API).
- Order bills go via @Ottmarketorderbot (ORDER_BOT_TOKEN env, direct Bot API).
- Relay chat: Roy bill message par reply kare to jawab bot ki taraf se
  sirf usi customer ko jata hai (Roy ka personal username kabhi nahi dikhta).
  Customer website ke button se /start order_<ORDERID> bhej kar bot se judta
  hai; uske message Roy ko bot par hi aate hain, aur Roy un par reply kare
  to jawab wapas usi customer ko jata hai.
  Mapping + getUpdates offset relay-state.json (STATE_FILE) mein rehta hai,
  taaki restart par purane message dobara na jayein.

Admin bot: OTP bot (@panalrishubot) hi admin bot hai. Roy wahan command bheje
(/aaj, /orders, /stock, /server, /price, /paid, /addproduct, /deleteproduct...) to
poller relay secret se server ke /api/admin/relay/* endpoints chala kar jawab
wahi bhejta hai. Sirf Roy (chat id 7756901807) ke command chalte hain, baaki
sab chup-chaap ignore — koi jawab nahi, taaki bot ka pata na chale. Admin bot
ka getUpdates offset state file mein alag (admin_offset) rehta hai; pehli
baar purane update ignore hote hain, restart par command dobara nahi chalta.

Ack/dedupe (bill kho jaane wala bug fix): server fetch par queue khali nahi
karta. Poller bill/OTP bhej kar ack karta hai, tabhi server entry hatata hai.
Response raste mein toot jaye to entry agli poll mein dobara milti hai.
Duplicate rokne ke liye bheji gayi notification id / OTP challenge id
state file mein yaad rehti hai — dobara aaye to bhejo mat, sirf ack karo.
Bhejna fail ho to ack nahi hota, agli poll mein phir try hoga.
"""
import base64
import hmac
import json
import secrets
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

# Render version: saare secret sirf environment variables se aate hain.
# Code/GitHub mein kabhi koi token ya secret mat likho.
#   OTP_BOT_TOKEN            -> @panalrishubot (Rishu Admin / OTP bot)
#   ORDER_BOT_TOKEN          -> @Ottmarketorderbot (order bill / relay chat)
#   ADMIN_OTP_RELAY_SECRET   -> store server par set wahi relay secret
#   STORE_URL                -> https://ott-market-store.onrender.com
# Optional: OSINT_OTP_RELAY_SECRET -> Rishu OSINT website ka admin OTP
#   bhejne ke liye alag secret (website par OTP_RELAY_SECRET naam se wahi
#   value). Set na ho to /osint/admin-otp band rehta hai, relay chalta hai.
#   Wahi secret OSINT wallet top-up bill (/osint/topup-bill, order bot se
#   Roy ke DM mein Approve/Reject button ke saath) aur button ke decision
#   ko website par wapas bhejne (/relay/topup-decide) mein bhi chalta hai.
# Optional: OSINT_URL -> Rishu OSINT website ka URL (decision wapas bhejne
#   ke liye; set na ho to neeche wala default Railway URL chalega).
# Optional: ROY_CHAT_ID, STATE_FILE, POLL_SECONDS, PORT (Render khud deta hai)
# Optional: STORAGE_CHANNEL_ID -> Roy ka PRIVATE Telegram storage channel
#   (dono bot wahan admin, post+pin rights). Set ho to store + OSINT
#   encrypted backup DM ki jagah wahan jate hain, latest pin rehta hai aur
#   purana channel backup delete ho jata hai. DM wala purana pin fallback
#   ke roop mein chhua nahi jata. Set na ho to purana DM wala tareeka.
OTP_BOT = "otp"
ORDER_BOT = "order"
_TOKEN_ENV = {OTP_BOT: "OTP_BOT_TOKEN", ORDER_BOT: "ORDER_BOT_TOKEN"}
_BOT_USERNAME = {OTP_BOT: "@panalrishubot", ORDER_BOT: "@Ottmarketorderbot"}
# my_chat_member/channel_post: Roy ke private storage channel ki ID pata
# karne ke liye (bot admin bane ya channel mein post aaye to log mein
# channel ID/naam/status dikhe). Message ka text kabhi log nahi hota.
ADMIN_ALLOWED_UPDATES = ["message", "callback_query",
                         "my_chat_member", "channel_post"]
ORDER_ALLOWED_UPDATES = ["message", "callback_query",
                         "my_chat_member", "channel_post"]
_MEMBER_RIGHTS = ("can_post_messages", "can_edit_messages",
                  "can_delete_messages", "can_invite_users",
                  "can_restrict_members", "can_pin_messages",
                  "can_promote_members", "can_manage_chat",
                  "can_manage_video_chats", "can_change_info",
                  "is_anonymous")


def _safe_log_text(value, limit=120):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def log_channel_event(bot, update):
    """my_chat_member/channel_post update ko log karo (channel ID, naam,
    bot ka status/rights). True wapas = ye channel event tha, aage koi
    command/relay handle nahi karna. Post ka text/caption/file kabhi
    log nahi hota — private storage channel mein secret ho sakta hai."""
    if not isinstance(update, dict):
        return False
    bot_name = _BOT_USERNAME.get(bot, str(bot))
    member = update.get("my_chat_member")
    if isinstance(member, dict):
        chat = member.get("chat") or {}
        old = member.get("old_chat_member") or {}
        new = member.get("new_chat_member") or {}
        rights = ",".join("%s=%s" % (key, bool(new[key]))
                           for key in _MEMBER_RIGHTS if key in new)
        print("channel event bot=%s type=my_chat_member chat_id=%s "
              "chat_type=%s title=%r username=%s old_status=%s "
              "new_status=%s rights=%s" % (
                  bot_name, chat.get("id"), _safe_log_text(chat.get("type")),
                  _safe_log_text(chat.get("title")),
                  _safe_log_text(chat.get("username")),
                  _safe_log_text(old.get("status")),
                  _safe_log_text(new.get("status")), rights or "-"),
              flush=True)
        return True
    post = update.get("channel_post")
    if isinstance(post, dict):
        chat = post.get("chat") or {}
        print("channel event bot=%s type=channel_post chat_id=%s "
              "chat_type=%s title=%r username=%s message_id=%s "
              "has_text=%s has_document=%s has_photo=%s" % (
                  bot_name, chat.get("id"), _safe_log_text(chat.get("type")),
                  _safe_log_text(chat.get("title")),
                  _safe_log_text(chat.get("username")),
                  post.get("message_id"), bool(post.get("text")),
                  bool(post.get("document")), bool(post.get("photo"))),
              flush=True)
        return True
    return False
REQUIRED_ENV = ("OTP_BOT_TOKEN", "ORDER_BOT_TOKEN",
                "ADMIN_OTP_RELAY_SECRET", "STORE_URL")


def store_url():
    return (os.environ.get("STORE_URL") or "").strip().rstrip("/")


def relay_secret():
    return (os.environ.get("ADMIN_OTP_RELAY_SECRET") or "").strip()


def bot_token(bot):
    env_name = _TOKEN_ENV.get(bot)
    return (os.environ.get(env_name) or "").strip() if env_name else ""


def missing_env():
    return [name for name in REQUIRED_ENV
            if not (os.environ.get(name) or "").strip()]


try:
    ROY_CHAT_ID = int(os.environ.get("ROY_CHAT_ID") or 7756901807)
except ValueError:
    ROY_CHAT_ID = 7756901807
BILL_MAP_FILE = (os.environ.get("STATE_FILE") or "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "relay-state.json")
# Mapping bounded rakho: itni se zyada purani entries apne aap saaf ho jayengi
MAX_BILLS = 500
MAX_FORWARDS = 500
MAX_ORDERS = 500
MAX_PENDING_LINKS = 200
PENDING_LINK_TTL = 7 * 24 * 3600  # bill na aaye to pending link itne din baad saaf
# Dedupe yaad-dasht bounded: server queue max 100 hai, isliye 500 id kaafi hain
MAX_SENT_NOTIFICATIONS = 500
MAX_SENT_OTPS = 200
SENT_OTP_TTL = 3600  # OTP 5 min mein expire hota hai, dedupe 1 ghante baad saaf
# Ek customer ek minute mein itne se zyada message Roy ko forward nahi kar sakta
CUSTOMER_RATE_MAX = 20
CUSTOMER_RATE_WINDOW = 60
# Admin bot: ek minute mein itne se zyada command nahi chalenge (spam rokne ke liye)
ADMIN_RATE_MAX = 30
ADMIN_RATE_WINDOW = 60
# /deleteproduct ka confirmation itne second ke andar /yes se pakka karna hoga
ADMIN_DELETE_CONFIRM_TTL = 120
ADMIN_CATEGORIES = ("OTT", "Music", "Software", "Other")

START_ORDER_RE = re.compile(r"^/start(?:@\w+)?\s+order_([A-Za-z0-9_-]{4,32})\s*$")
# OTT MARKET UPI bill ke Approve/Reject button ka callback
_STORE_PAY_CALLBACK_RE = re.compile(
    r"^store_pay:(approved|rejected):([A-Za-z0-9_-]{4,32})$")
USERNAME_RE = re.compile(r"^@[A-Za-z][A-Za-z0-9_]{4,31}$")

_rate_hits = {}   # chat_id -> [timestamps] (sirf memory mein, spam rokne ke liye)
_rate_warned = {}  # chat_id -> last warning time
_start_notice_at = {}  # (chat_id, order_id) -> last "customer jud gaya" notice time
_admin_rate_hits = []  # admin command timestamps (sirf memory mein)
_admin_rate_warned_at = 0
_pending_delete = None  # {"id", "name", "expires"} — sirf memory mein, restart par saaf
# Speed fix (2026-12-30): har kaam alag thread mein chalta hai (OTP, bill,
# admin bot, order bot) taaki ek slow kaam dusre ko na roke. Shared state
# (relay-state.json wala dict) sirf is lock ke andar badla/save hota hai.
_state_lock = threading.RLock()


def telegram_call(bot, method, params, timeout=30):
    """Seedha Telegram Bot API call (urllib). bot = OTP_BOT ya ORDER_BOT.
    Token sirf env se aata hai; token/URL kabhi log ya error mein nahi jata."""
    token = bot_token(bot)
    if not token:
        raise RuntimeError("bot token env missing: %s" % _TOKEN_ENV.get(bot, bot))
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (token, method),
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        description = ""
        try:
            description = json.loads(err.read().decode()).get("description", "")
        except Exception:
            pass
        raise RuntimeError("telegram api error: %s" % str(description)[:200])
    if not data.get("ok"):
        raise RuntimeError("telegram api error: %s" % str(data.get("description", ""))[:200])
    return data


def send_telegram(bot, text, chat_id=ROY_CHAT_ID, reply_to=None, buttons=None,
                  reply_markup=None):
    """Message bhejo, Telegram ka result dict (message_id ke saath) wapas do.
    reply_to wala message mil na paye (delete ho gaya ho) to bina reply ke
    dobara bhejo, taaki message kho na jaye.
    buttons = inline keyboard ke rows (shorthand); reply_markup = poora
    markup dict seedha (jaise neeche wala reply keyboard menu). Dono diye
    jayein to reply_markup chalega."""
    params = {"chat_id": chat_id, "text": text}
    if reply_to:
        params["reply_to_message_id"] = reply_to
    if reply_markup:
        params["reply_markup"] = reply_markup
    elif buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    try:
        return telegram_call(bot, "sendMessage", params).get("result") or {}
    except Exception:
        if not reply_to:
            raise
        params.pop("reply_to_message_id", None)
        return telegram_call(bot, "sendMessage", params).get("result") or {}


def send_document(bot, filename, content, caption, chat_id=ROY_CHAT_ID):
    """File (document) bhejo — Roy ke private DM ya private storage
    channel ke liye hi istemal hota hai, public jagah kabhi nahi.
    Multipart body haath se banta hai (stdlib only). Token/content log nahi hota."""
    token = bot_token(bot)
    if not token:
        raise RuntimeError("bot token env missing: %s" % _TOKEN_ENV.get(bot, bot))
    boundary = "----rishu" + secrets.token_hex(16)
    parts = []
    for name, value in (("chat_id", str(chat_id)), ("caption", caption)):
        parts.append(("--" + boundary + "\r\nContent-Disposition: form-data; "
                      'name="%s"\r\n\r\n%s\r\n' % (name, value)).encode())
    parts.append(("--" + boundary + "\r\nContent-Disposition: form-data; "
                  'name="document"; filename="%s"\r\n'
                  "Content-Type: application/octet-stream\r\n\r\n"
                  % filename).encode())
    parts.append(content)
    parts.append(("\r\n--" + boundary + "--\r\n").encode())
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendDocument" % token,
        data=b"".join(parts),
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        description = ""
        try:
            description = json.loads(err.read().decode()).get("description", "")
        except Exception:
            pass
        raise RuntimeError("telegram api error: %s" % str(description)[:200])
    if not data.get("ok"):
        raise RuntimeError("telegram api error: %s" % str(data.get("description", ""))[:200])
    return data.get("result") or {}


def fetch_pending(secret, path, timeout):
    req = urllib.request.Request(
        store_url() + path,
        headers={"x-otp-relay-secret": secret},
    )
    last = None
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            last = e
            # 4xx (galat secret 401, rate limit 429...) dobara try karne se
            # theek nahi hoga; turant 3 retry store ki rate limit aur
            # kha jayegi aur asli wajah chhup jayegi. Agli poll try karegi.
            if 400 <= e.code < 500:
                break
        except Exception as e:
            last = e
    raise last


def ack_pending(secret, path, ids, timeout=30):
    """Bhej di gayi entries ka ack server ko bhejo, tabhi wo queue se hategi.
    Galti par raise — caller log karke chhod dega, dedupe duplicate rokega
    aur agli poll mein ack dobara try hoga."""
    if not ids:
        return None
    req = urllib.request.Request(
        store_url() + path,
        data=json.dumps({"ids": list(ids)}).encode(),
        headers={"x-otp-relay-secret": secret,
                 "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _ack_quietly(secret, path, ids, label):
    """Ack try karo; fail ho to sirf log (id/secret kabhi log mein nahi).
    Entry server par rahegi, agli poll mein dedupe se duplicate nahi jayega
    aur ack phir try hoga."""
    if not ids:
        return
    try:
        ack_pending(secret, path, ids)
    except Exception as err:
        print("%s ack failed count=%d err=%s" % (label, len(ids), type(err).__name__),
              flush=True)


# ---------- Relay state (relay-state.json) ----------

def empty_state():
    return {"version": 1, "offset": None, "admin_offset": None, "bills": {},
            "forwards": {}, "orders": {}, "customers": {}, "pending_links": {},
            "sent_notifications": {}, "sent_otps": {},
            "sent_osint_topups": {}, "admin_confirm": {}}


def load_state(path=BILL_MAP_FILE):
    try:
        with open(path) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return empty_state()
    if not isinstance(state, dict):
        return empty_state()
    base = empty_state()
    for key in base:
        if key in state:
            base[key] = state[key]
    for key in ("bills", "forwards", "orders", "customers", "pending_links",
                "sent_notifications", "sent_otps", "sent_osint_topups"):
        if not isinstance(base[key], dict):
            base[key] = {}
    if not isinstance(base.get("admin_offset"), int):
        base["admin_offset"] = None
    # customers index orders se dobara bana lo agar kuch missing ho
    for order_id, order in base["orders"].items():
        chat_id = isinstance(order, dict) and order.get("customer_chat_id")
        if chat_id and str(chat_id) not in base["customers"]:
            base["customers"][str(chat_id)] = order_id
    return base


def _prune_bucket(bucket, limit):
    if len(bucket) <= limit:
        return bucket
    items = sorted(bucket.items(),
                   key=lambda kv: (kv[1].get("updated_at") or kv[1].get("created_at") or 0)
                   if isinstance(kv[1], dict) else 0)
    return dict(items[-limit:])


def prune_state(state):
    state["bills"] = _prune_bucket(state.get("bills", {}), MAX_BILLS)
    state["forwards"] = _prune_bucket(state.get("forwards", {}), MAX_FORWARDS)
    state["orders"] = _prune_bucket(state.get("orders", {}), MAX_ORDERS)
    # Pending link (customer bill se pehle jud gaya tha) purana ho to saaf karo
    cutoff = time.time() - PENDING_LINK_TTL
    state["pending_links"] = _prune_bucket({
        oid: p for oid, p in state.get("pending_links", {}).items()
        if isinstance(p, dict) and p.get("created_at", 0) >= cutoff
    }, MAX_PENDING_LINKS)
    # Dedupe yaad-dasht bounded rakho (purani id saaf, nayi rehti hain)
    state["sent_notifications"] = _prune_bucket(
        state.get("sent_notifications", {}), MAX_SENT_NOTIFICATIONS)
    otp_cutoff = time.time() - SENT_OTP_TTL
    state["sent_osint_topups"] = _prune_bucket(
        state.get("sent_osint_topups", {}), MAX_SENT_NOTIFICATIONS)
    state["sent_otps"] = _prune_bucket({
        cid: e for cid, e in state.get("sent_otps", {}).items()
        if isinstance(e, dict) and e.get("created_at", 0) >= otp_cutoff
    }, MAX_SENT_OTPS)
    # Jo order saaf ho gaya, uske customer index ki entry bhi hatao
    state["customers"] = {
        chat_id: order_id for chat_id, order_id in state.get("customers", {}).items()
        if order_id in state["orders"] or order_id in state["pending_links"]
    }
    return state


def save_state(state, path=BILL_MAP_FILE):
    with _state_lock:
        prune_state(state)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.chmod(tmp, 0o600)  # file mein customer contact/chat_id hota hai
        os.replace(tmp, path)  # atomic write, aadhi file kabhi save nahi hogi


def record_bill(state, message_id, order_id, contact, telegram_id=""):
    """Bill bhejne ke baad uski mapping rakho: bill_message_id -> order/customer.
    Customer bill se pehle hi button daba kar pending mein ho to use abhi
    jod do aur uska chat_id wapas do (caller confirmation bhejega)."""
    if not message_id or not order_id:
        return None
    now = time.time()
    order = state["orders"].setdefault(order_id, {
        "contact": contact or "", "telegram_id": telegram_id or "",
        "customer_chat_id": None,
        "bill_message_ids": [], "created_at": now,
    })
    if contact:
        order["contact"] = contact
    if telegram_id:
        order["telegram_id"] = telegram_id
    order["updated_at"] = now
    if message_id not in order["bill_message_ids"]:
        order["bill_message_ids"] = (order["bill_message_ids"] + [message_id])[-20:]
    state["bills"][str(message_id)] = {
        "orderId": order_id,
        "contact": contact or order.get("contact", ""),
        "telegram_id": telegram_id or order.get("telegram_id", ""),
        "customer_chat_id": order.get("customer_chat_id"),
        "created_at": now,
    }
    pending = state.get("pending_links", {}).pop(order_id, None)
    linked_chat_id = None
    if pending and pending.get("chat_id") and not order.get("customer_chat_id"):
        link_customer(state, order_id, pending["chat_id"])
        linked_chat_id = pending["chat_id"]
    prune_state(state)
    return linked_chat_id


def link_customer(state, order_id, chat_id):
    now = time.time()
    order = state["orders"].setdefault(order_id, {
        "contact": "", "customer_chat_id": None,
        "bill_message_ids": [], "created_at": now,
    })
    order["customer_chat_id"] = chat_id
    order["updated_at"] = now
    # Customer ka sabse naya order hi uske aane wale message ke liye chalega
    state["customers"][str(chat_id)] = order_id
    for bill in state["bills"].values():
        if bill.get("orderId") == order_id:
            bill["customer_chat_id"] = chat_id


def record_forward(state, message_id, order_id, customer_chat_id):
    """Roy ko bheje gaye forwarded/notice message ki mapping, taaki Roy
    us par reply kare to jawab usi customer ko jaye."""
    if not message_id or not order_id:
        return
    state["forwards"][str(message_id)] = {
        "orderId": order_id,
        "customer_chat_id": customer_chat_id,
        "created_at": time.time(),
    }
    prune_state(state)


def parse_bill_meta(item):
    """Queue entry se orderId/contact/telegram_id. Naya server seedha deta
    hai; purana server ho to bill text se nikaal lo (backward compatible)."""
    order_id = item.get("orderId") or ""
    contact = item.get("contact") or ""
    telegram_id = item.get("telegramId") or ""
    text = item.get("text", "")
    if not order_id:
        match = re.search(r"Order ID:\s*([A-Za-z0-9_-]{4,32})", text)
        order_id = match.group(1) if match else ""
    if not contact:
        match = re.search(r"Contact:\s*(\S+)", text)
        contact = match.group(1) if match else ""
    if not telegram_id:
        match = re.search(r"Telegram ID:\s*(@[A-Za-z][A-Za-z0-9_]{4,31})", text)
        telegram_id = match.group(1) if match else ""
    if not USERNAME_RE.match(telegram_id or ""):
        telegram_id = contact if USERNAME_RE.match(contact or "") else ""
    return order_id, contact, telegram_id



# ---------- Admin login confirm button (Haan, main hu / Main nahi hu) ----------
# OTP message ke saath do button jate hain. Callback mein sirf chhota
# random token hota hai; asal challenge id relay state mein rehti hai.
# Button dabne par decision secret ke saath website ko jata hai — login
# tabhi pura hota hai jab sahi OTP AUR "Haan, main hu" dono ho jayein.
# "Main nahi hu" dabte hi website challenge khatam kar deti hai (OTP
# bekar). Button na dabaye to OTP 5 minute mein expire, login nahi.
_ADMIN_CONFIRM_RE = re.compile(r"^adm:(y|n):([A-Za-z0-9_-]{8,32})$")
_ADMIN_CONFIRM_LABEL = {"store": "OTT MARKET", "osint": "Rishu OSINT"}


def _admin_confirm_buttons(state, platform, challenge_id):
    """Token bana kar state mein rakho, inline button rows wapas do.
    Caller state save karega. Purane/expire token saaf ho jate hain."""
    now = time.time()
    bucket = state.setdefault("admin_confirm", {})
    for tok in [t for t, v in bucket.items()
                if not isinstance(v, dict) or v.get("exp", 0) < now]:
        bucket.pop(tok, None)
    # Ek platform ka sirf sabse naya login confirm ho sakta hai
    for tok in [t for t, v in bucket.items() if v.get("platform") == platform]:
        bucket.pop(tok, None)
    token = secrets.token_urlsafe(12)
    bucket[token] = {"platform": platform, "cid": challenge_id,
                     "exp": now + 300}
    return [[{"text": "✅ Haan, main hu", "callback_data": "adm:y:" + token},
             {"text": "❌ Main nahi hu", "callback_data": "adm:n:" + token}]]


def admin_confirm_decide(platform, challenge_id, decision):
    """Decision website ko secret ke saath bhejo, parsed JSON lo."""
    if platform == "store":
        return admin_api(relay_secret(), "POST", "/api/admin/otp/decide",
                         {"challengeId": challenge_id, "decision": decision})
    req = urllib.request.Request(
        osint_url() + "/relay/admin-otp-decide",
        data=json.dumps({"cid": challenge_id, "decision": decision}).encode(),
        headers={"Content-Type": "application/json",
                 "x-osint-otp-secret": osint_otp_secret()},
        method="POST")
    with urllib.request.urlopen(req, timeout=65) as resp:
        return json.loads(resp.read().decode())


def handle_admin_confirm_callback(update, state, save_path=BILL_MAP_FILE,
                                  decide_fn=None, answer_fn=None,
                                  edit_fn=None, send_fn=None):
    """Admin OTP button handler. Sirf Roy ke private DM mein chalta hai;
    koi aur dabaye to kuch nahi hota. Hamara callback na ho to False."""
    callback = update.get("callback_query") or {}
    match = _ADMIN_CONFIRM_RE.match(str(callback.get("data") or ""))
    if not match:
        return False
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    if (chat.get("id") != ROY_CHAT_ID
            or (callback.get("from") or {}).get("id") != ROY_CHAT_ID
            or chat.get("type") not in (None, "private")):
        return True  # ajnabi: chup raho, kuch mat karo
    decision = "approved" if match.group(1) == "y" else "rejected"
    token = match.group(2)
    with _state_lock:
        entry = (state.get("admin_confirm") or {}).get(token)
    callback_id = callback.get("id")
    message_id = message.get("message_id")

    def answer(text):
        if not callback_id:
            return
        try:
            (answer_fn or (lambda cid, t: telegram_call(
                OTP_BOT, "answerCallbackQuery",
                {"callback_query_id": cid, "text": t})))(callback_id, text)
        except Exception:
            pass

    if not entry or entry.get("exp", 0) < time.time():
        answer("Ye login koshish expire ho gayi hai")
        return True
    platform = entry.get("platform")
    label = _ADMIN_CONFIRM_LABEL.get(platform, "Admin")
    try:
        result = (decide_fn or admin_confirm_decide)(
            platform, entry.get("cid", ""), decision)
    except Exception as err:
        # Website se baat nahi hui: button rehne do, Roy dobara daba sake.
        # Reject fail ho to bhi login nahi hoga kyunki Haan nahi mila.
        print("admin confirm decide failed err=%s" % type(err).__name__,
              flush=True)
        answer("Server se baat nahi hui, dobara dabao")
        return True
    with _state_lock:
        (state.get("admin_confirm") or {}).pop(token, None)
        try:
            save_state(state, save_path)
        except Exception:
            pass
    if not result.get("ok"):
        note = ("⚠️ %s — ye login koshish website par nahi mili "
                "(expire ho gayi hogi). Login nahi hua." % label)
        answer("Login koshish expire ho gayi")
    elif decision == "rejected":
        note = ("❌ %s — login roka gaya. Tumne \"Main nahi hu\" dabaya, "
                "isliye ye login koshish khatam kar di gayi aur OTP bekar "
                "ho gaya. Agar ye tum nahi the to password badal do." % label)
        answer("Login rok diya gaya")
    elif result.get("otpVerified"):
        note = ("✅ %s — tumne confirm kar diya aur OTP bhi sahi dala gaya "
                "tha. Login pura ho raha hai." % label)
        answer("Confirm ho gaya, login pura")
    else:
        note = ("✅ %s — tumne confirm kar diya. Ab website par OTP dalo, "
                "tabhi login pura hoga." % label)
        answer("Confirm ho gaya, ab OTP dalo")
    # Message edit karke OTP + button hata do; edit fail ho to alag
    # message bhejo taaki Roy ko pata chale (khaas kar reject par).
    edited = False
    if message_id:
        try:
            (edit_fn or (lambda mid, t: telegram_call(
                OTP_BOT, "editMessageText",
                {"chat_id": ROY_CHAT_ID, "message_id": mid, "text": t,
                 "reply_markup": {"inline_keyboard": []}})))(message_id, note)
            edited = True
        except Exception as err:
            print("admin confirm edit failed err=%s" % type(err).__name__,
                  flush=True)
    if not edited:
        try:
            (send_fn or (lambda t: send_telegram(OTP_BOT, t)))(note)
        except Exception:
            pass
    print("admin confirm platform=%s decision=%s" % (platform, decision),
          flush=True)
    return True


# ---------- OTP + order bill polling (purana behaviour) ----------

def poll_otp_once(secret, state=None, save_path=BILL_MAP_FILE):
    if state is None:
        state = load_state(save_path)
    state.setdefault("sent_otps", {})
    data = fetch_pending(secret, "/api/admin/otp/pending", timeout=70)
    # Fetch lock ke bahar hua; state badalna/bhejna lock ke andar,
    # taaki dusre thread ka state beech mein na badle
    with _state_lock:
        ack_ids = []
        for item in data.get("pending", []):
            challenge_id = item.get("challengeId") or ""
            if challenge_id and challenge_id in state["sent_otps"]:
                # Ye OTP pehle bhej chuke hain, ack server tak nahi pahuncha hoga.
                # Dobara mat bhejo, sirf ack karo.
                ack_ids.append(challenge_id)
                continue
            if not item.get("otp"):
                continue  # kharab entry, expiry par server khud saaf kar dega
            text = (
                "🔐 OTT MARKET Admin Login OTP\n\n"
                f"OTP: {item['otp']}\n\n"
                "Login tabhi hoga jab tum OTP dalo AUR neeche "
                "\"✅ Haan, main hu\" dabao.\n"
                "Ye OTP 5 minute mein expire ho jayega. "
                "Agar ye login tumne nahi kiya, to \"❌ Main nahi hu\" "
                "dabao — login turant ruk jayega."
            )
            buttons = (_admin_confirm_buttons(state, "store", challenge_id)
                       if challenge_id else None)
            try:
                send_telegram(OTP_BOT, text, buttons=buttons)
            except Exception as err:
                # Ack mat karo — server par OTP rahega, agli poll mein dobara try.
                # OTP khud log mein kabhi nahi.
                print("otp send failed err=%s" % type(err).__name__, flush=True)
                continue
            print("otp sent", flush=True)
            if challenge_id:
                # Dedupe pehle disk par pakka karo, phir ack — beech mein restart
                # ho jaye to bhi duplicate OTP nahi jayega
                state["sent_otps"][challenge_id] = {"created_at": time.time()}
                save_state(state, save_path)
                ack_ids.append(challenge_id)
        _ack_quietly(secret, "/api/admin/otp/ack", ack_ids, "otp")
        return state

def poll_notify_once(secret, state=None, save_path=BILL_MAP_FILE):
    if state is None:
        state = load_state(save_path)
    state.setdefault("sent_notifications", {})
    data = fetch_pending(secret, "/api/admin/notify/pending", timeout=30)
    # Fetch lock ke bahar hua; state badalna/bhejna lock ke andar,
    # taaki dusre thread ka state beech mein na badle
    with _state_lock:
        helper = ORDER_BOT
        changed = False
        ack_ids = []
        for item in data.get("pending", []):
            notif_id = item.get("id") or ""
            if notif_id and notif_id in state["sent_notifications"]:
                # Ye bill pehle bhej chuke hain, ack server tak nahi pahuncha hoga.
                # Dobara mat bhejo, sirf ack karo.
                ack_ids.append(notif_id)
                continue
            text = item.get("text", "")
            if not text:
                # Kharab entry baar-baar na aaye, isliye ack karke queue saaf karo
                if notif_id:
                    ack_ids.append(notif_id)
                continue
            # Bhejne mein chhoti gadbad ho to kuch baar dobara try karo. Phir bhi
            # fail ho to ack nahi hoga aur agli poll mein bill dobara milega.
            # Customer ka phone number ho to bill ke neeche WhatsApp button:
            # Roy dabayega to uska WhatsApp khulega, message likha milega.
            buttons = None
            _oid, _contact, _telegram_id = parse_bill_meta(item)
            # UPI payment bill ke Approve/Reject button server bhejta hai.
            # Sirf apne jaane-pehchane callback wale button hi lagao, taaki
            # queue mein kuch aur aa jaye to woh Roy ke DM mein na jaye.
            _rows = []
            for _row in item.get("buttons") or []:
                if not isinstance(_row, list):
                    continue
                _clean_row = []
                for _btn in _row:
                    if not isinstance(_btn, dict):
                        continue
                    _cb = str(_btn.get("callback_data") or "")
                    if _STORE_PAY_CALLBACK_RE.match(_cb):
                        _clean_row.append({
                            "text": str(_btn.get("text") or "")[:40],
                            "callback_data": _cb})
                if _clean_row:
                    _rows.append(_clean_row)
            if _rows:
                buttons = _rows
            _digits = "".join(ch for ch in str(_contact or "") if ch.isdigit())
            if len(_digits) == 10:
                _digits = "91" + _digits
            if len(_digits) == 12 and _digits.startswith("91"):
                import urllib.parse as _up
                _msg = _up.quote(
                    "Namaste! OTT MARKET se aapke order %s ke baare mein baat karni thi."
                    % (_oid or ""))
                _wa_row = [{"text": "💬 WhatsApp par Customer ko Message Karo",
                            "url": "https://wa.me/%s?text=%s" % (_digits, _msg)}]
                buttons = (buttons or []) + [_wa_row]
            result = None
            last_err = None
            for attempt in range(3):
                try:
                    result = send_telegram(helper, text, buttons=buttons)
                    last_err = None
                    break
                except Exception as err:
                    last_err = err
                    if attempt < 2:
                        time.sleep(2)
            if last_err is not None:
                # Ack mat karo — bill server queue mein rahega, agli poll mein
                # dobara milega. Bill ka text log mein mat dalo (customer contact
                # hota hai), sirf id.
                print("notify send failed id=%s err=%s" % (item.get("id"), type(last_err).__name__), flush=True)
            else:
                print("notify sent id=%s" % item.get("id"), flush=True)
                # Relay mapping: is bill par Roy reply kare to jawab isi
                # order ke customer ko jayega
                order_id, contact, telegram_id = parse_bill_meta(item)
                message_id = (result or {}).get("message_id")
                linked_chat_id = None
                if message_id and order_id:
                    linked_chat_id = record_bill(state, message_id, order_id, contact, telegram_id)
                if notif_id:
                    # Dedupe + mapping pehle disk par pakka karo, phir ack —
                    # beech mein restart ho jaye to bhi duplicate bill nahi jayega
                    state["sent_notifications"][notif_id] = {
                        "created_at": time.time(), "orderId": order_id or ""}
                    save_state(state, save_path)
                    changed = False
                    ack_ids.append(notif_id)
                elif message_id and order_id:
                    changed = True
                if linked_chat_id:
                    # Customer bill se pehle jud gaya tha, ab pakka jud gaya
                    try:
                        send_telegram(
                            helper, _welcome_text(order_id),
                            chat_id=linked_chat_id)
                        notice = send_telegram(
                            helper,
                            f"✅ Customer jud gaya hai (Order ID: {order_id}).\n"
                            "Is message ya bill par reply karke chat karo — jawab bot ki taraf se jayega.",
                            reply_to=message_id)
                        record_forward(state, notice.get("message_id"),
                                       order_id, linked_chat_id)
                        changed = True
                    except Exception as err:
                        print("pending link confirm failed err=%s" % type(err).__name__, flush=True)
        if changed:
            save_state(state, save_path)
        # Ack sabse aakhir mein: dedupe disk par pakka ho chuka hai, ack fail ho
        # to agli poll mein entry dobara milegi lekin duplicate bill nahi jayega
        _ack_quietly(secret, "/api/admin/notify/ack", ack_ids, "notify")
        return state


# ---------- Telegram admin bot (@panalrishubot) ----------
# Roy is bot par command bhej kar poori dukaan chala sakta hai, admin panel
# khole bina. Poller relay secret se server ke /api/admin/relay/* endpoints
# chalata hai (admin password poller ke paas hai hi nahi).
# Suraksha: sirf Roy (chat id 7756901807, private chat) ke command chalte hain.
# Ajnabi/group ko koi jawab nahi milta, taaki bot ka pata hi na chale.
# Secret/contact log mein kabhi nahi jata.
# NOTE: ye class module level par hi rehni chahiye. Ek baar ye galti se
# poll_notify_once ke andar indent ho gayi thi (return ke baad, dead code),
# to admin_api/handle_admin_update mein AdminApiError naam hi nahi mila:
# store API error dete hi NameError aata tha aur Roy ko koi jawab nahi jata tha.

class AdminApiError(Exception):
    """Server ne error diya; message Roy ko dikhane layak Hindi mein hai."""

def admin_api(secret, method, path, body=None, timeout=70):
    """Relay-secret se server ka admin endpoint chalao, parsed JSON wapas do.
    Render so raha ho to pehli request slow ho sakti hai, isliye lamba timeout."""
    req = urllib.request.Request(
        store_url() + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"x-otp-relay-secret": secret,
                 "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        message = ""
        try:
            message = json.loads(err.read().decode()).get("error", "")
        except Exception:
            pass
        raise AdminApiError(message or "Server ne error diya (%s)." % err.code)


# Neeche wala button menu (reply keyboard) — sirf Roy ko /start, /help ya
# /menu par milta hai. Button dabane par Telegram wahi label text bhejta
# hai, isliye label ko uske command se jod kar rakha hai.
ADMIN_MENU_BUTTONS = {
    "📦 Stock": "/stock",
    "🧾 Orders": "/orders",
    "📅 Aaj": "/aaj",
    "🖥️ Server": "/server",
    "⏳ Pending": "/pending",
    "❓ Help": "/help",
}
ADMIN_MENU_KEYBOARD = {
    "keyboard": [
        [{"text": "📦 Stock"}, {"text": "🧾 Orders"}],
        [{"text": "📅 Aaj"}, {"text": "🖥️ Server"}],
        [{"text": "⏳ Pending"}, {"text": "❓ Help"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

ADMIN_HELP = (
    "🛠️ OTT MARKET Admin Bot\n"
    "━━━━━━━━━━━━━━\n"
    "📊 Dekho:\n"
    "/menu — neeche wala button menu dikhao\n"
    "/aaj — aaj ka overview (orders, kamai, kam stock)\n"
    "/orders — taaza 10 orders\n"
    "/pending — pending orders ki list\n"
    "/stock — saare products ka price + stock\n"
    "/server — server load, RAM aur aaj ka traffic\n"
    "\n"
    "✏️ Product badlo:\n"
    "/price netflix 129 — price badlo\n"
    "/setstock netflix 10 — stock set karo\n"
    "/mrp netflix 649 — MRP badlo\n"
    "/naam netflix Netflix Premium — naam badlo\n"
    "/plan netflix 3 Month — plan badlo\n"
    "/category netflix OTT — category badlo (OTT, Music, Software, Other)\n"
    "/editproduct netflix price 129 — upar wala koi bhi badlav ek command se\n"
    "\n"
    "➕➖ Product jodo/hatao:\n"
    "/addproduct Netflix | 1 Month | 149 | 649 | OTT | 5\n"
    "   (naam | plan | price | MRP | category | stock)\n"
    "/deleteproduct netflix — product hatao (pehle pakka poochhega)\n"
    "\n"
    "🧾 Order status:\n"
    "/paid OMxxxx — payment mil gaya\n"
    "/confirm OMxxxx — order confirm\n"
    "/done OMxxxx — delivery ho gayi\n"
    "/cancel OMxxxx — order cancel (stock wapas)\n"
    "/pending OMxxxx — order wapas pending karo\n"
    "\n"
    "💡 Product ka id ya naam ka hissa chalega, jaise /price net 129. "
    "Ek se zyada product match ho to bot list dikha kar poochhega."
)

_STATUS_EMOJI = {
    "Pending": "⏳", "Paid": "💰", "Confirmed": "✅",
    "Delivered": "📦", "Cancelled": "❌",
}
_ORDER_COMMANDS = {
    "/paid": "Paid", "/confirm": "Confirmed", "/done": "Delivered",
    "/cancel": "Cancelled", "/pending": "Pending",
}
_EDIT_FIELDS = {
    "price": "price", "stock": "stock", "mrp": "mrp",
    "naam": "name", "name": "name", "plan": "plan", "category": "category",
}


def _admin_rate_ok(now):
    global _admin_rate_hits
    _admin_rate_hits = [t for t in _admin_rate_hits if now - t < ADMIN_RATE_WINDOW]
    if len(_admin_rate_hits) >= ADMIN_RATE_MAX:
        return False
    _admin_rate_hits.append(now)
    return True


def _money(amount):
    try:
        return "₹{:,}".format(int(amount))
    except (TypeError, ValueError):
        return "₹%s" % amount


def _format_order_time(created_at):
    if not created_at:
        return ""
    try:
        dt = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        return dt.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d %b, %I:%M %p")
    except ValueError:
        return str(created_at)[:16]


def _parse_amount(token):
    """'₹1,299' / '1299' jaisa amount poora number mein, galat ho to None."""
    cleaned = str(token).replace("₹", "").replace(",", "").strip()
    if not re.fullmatch(r"\d{1,7}", cleaned):
        return None
    return int(cleaned)


def _resolve_product(products, query):
    """Query se ek product pakdo. Wapas (product, matches): product mile to
    matches khali; ek se zyada match ho to product None aur matches list;
    kuch na mile to dono khali. Exact id/naam hamesha pehle jeetega."""
    q = query.strip().lower()
    if not q:
        return None, []
    for prod in products:
        if prod.get("id", "").lower() == q or prod.get("name", "").lower() == q:
            return prod, []
    matches = [prod for prod in products
               if q in prod.get("id", "").lower() or q in prod.get("name", "").lower()]
    if len(matches) == 1:
        return matches[0], []
    return None, matches


def _product_not_found_text(query, matches, products):
    if matches:
        lines = ["🤔 \"%s\" se %d product match hue. Id likh kar dobara bhejo:" % (query, len(matches))]
        for prod in matches:
            lines.append("• %s — %s (%s)" % (prod["id"], prod["name"], _money(prod["price"])))
        return "\n".join(lines)
    lines = ["❌ \"%s\" naam ka product nahi mila. Ye products hain:" % query]
    for prod in products:
        lines.append("• %s — %s" % (prod["id"], prod["name"]))
    return "\n".join(lines)


def _format_overview(data):
    today = data.get("today") or {}
    lines = [
        "📊 OTT MARKET — Aaj ka Overview",
        "━━━━━━━━━━━━━━",
        "🧾 Aaj ke orders: %s (paid: %s)" % (today.get("orders", 0), today.get("paidOrders", 0)),
        "💰 Aaj ki kamai (paid): %s" % _money(today.get("paidTotal", 0)),
        "━━━━━━━━━━━━━━",
        "🧾 Kul orders: %s" % data.get("totalOrders", 0),
        "⏳ Pending: %s" % data.get("pendingCount", 0),
        "💰 Paid kul: %s orders, kamai %s" % (data.get("paidCount", 0), _money(data.get("paidTotal", 0))),
        "📦 Delivered: %s   ❌ Cancelled: %s" % (data.get("deliveredCount", 0), data.get("cancelledCount", 0)),
    ]
    traffic = data.get("traffic") or {}
    if traffic:
        lines.append("👥 Aaj ka traffic: %s visitors, %s page khule "
                     "(pichhle ghante %s requests) — /server par poori jaankari" % (
                         traffic.get("todayVisitors", 0),
                         traffic.get("todayPageViews", 0),
                         traffic.get("lastHourRequests", 0)))
    low = data.get("lowStock") or []
    if low:
        lines.append("━━━━━━━━━━━━━━")
        lines.append("⚠️ Kam stock wale:")
        for prod in low:
            if prod.get("stock", 0) <= 0:
                lines.append("🚫 %s — OUT OF STOCK" % prod["name"])
            else:
                lines.append("• %s — sirf %s bache" % (prod["name"], prod["stock"]))
    else:
        lines.append("✅ Stock sab products mein theek hai.")
    return "\n".join(lines)


def _format_uptime(seconds):
    try:
        seconds = max(0, int(seconds))
    except (TypeError, ValueError):
        return "pata nahi"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if days:
        parts.append("%d din" % days)
    if hours:
        parts.append("%d ghante" % hours)
    if minutes:
        parts.append("%d minute" % minutes)
    if secs or not parts:
        parts.append("%d second" % secs)
    return " ".join(parts)


def _load_label(load1, cores):
    """Load average ko aasan shabd mein: per-core load ke hisaab se."""
    try:
        per_core = float(load1) / max(1, int(cores or 1))
    except (TypeError, ValueError):
        return "pata nahi"
    if per_core < 0.7:
        return "halka hai, server aaram se chal raha hai ✅"
    if per_core < 1.5:
        return "medium hai, server kaam kar raha hai lekin theek hai"
    return "bhaari hai, server par zyada load hai ⚠️"


def _format_server(data):
    mem = data.get("memory") or {}
    cpu = data.get("cpu") or {}
    traffic = data.get("traffic") or {}
    system = traffic.get("systemChecks") or {}
    lines = [
        "🖥️ OTT MARKET — Server ki Haalat",
        "━━━━━━━━━━━━━━",
        "⏱️ Server chalu hai: %s se" % _format_uptime(data.get("uptimeSeconds")),
        "⚙️ Load: %s (5 min: %s, 15 min: %s) — %s" % (
            cpu.get("loadAvg1m", "?"), cpu.get("loadAvg5m", "?"),
            cpu.get("loadAvg15m", "?"),
            _load_label(cpu.get("loadAvg1m"), cpu.get("cores"))),
        "🧠 RAM use: %s MB (heap %s/%s MB)" % (
            mem.get("rssMB", "?"), mem.get("heapUsedMB", "?"),
            mem.get("heapTotalMB", "?")),
        "━━━━━━━━━━━━━━",
        "👥 Aaj ke visitors: %s" % traffic.get("todayVisitors", 0),
        "📄 Aaj page khule: %s (kul requests aaj: %s)" % (
            traffic.get("todayPageViews", 0), traffic.get("todayRequests", 0)),
        "🕐 Pichhle 1 ghante: %s requests, %s page khule" % (
            traffic.get("lastHourRequests", 0), traffic.get("lastHourPageViews", 0)),
        "🧾 Aaj ke orders: %s" % data.get("todayOrders", 0),
        "━━━━━━━━━━━━━━",
        "📈 Server start se kul: %s requests, %s page khule" % (
            traffic.get("totalRequests", 0), traffic.get("totalPageViews", 0)),
        "🔧 System check (poller/health, visitor mein nahi gine): "
        "aaj %s, pichhle ghante %s" % (system.get("today", 0), system.get("lastHour", 0)),
    ]
    if data.get("nodeVersion"):
        lines.append("Node %s" % data["nodeVersion"])
    lines.append("ℹ️ Traffic ginati server restart par zero se shuru hoti hai.")
    return "\n".join(lines)


def _format_orders(orders, title=None, empty=None):
    if not orders:
        return empty or "🧾 Abhi tak koi order nahi aaya."
    lines = [title or "🧾 Taaza %d Orders" % len(orders), "━━━━━━━━━━━━━━"]
    for order in orders:
        emoji = _STATUS_EMOJI.get(order.get("status"), "🧾")
        items = ", ".join("%s ×%s" % (i.get("name", ""), i.get("qty", 1))
                          for i in order.get("items", []))
        lines.append("%s %s — %s" % (emoji, order.get("id", ""), order.get("status", "")))
        lines.append("   %s (%s)" % (order.get("name", ""), order.get("contact", "")))
        if order.get("telegramId"):
            lines.append("   Telegram ID: %s" % order.get("telegramId"))
        lines.append("   %s — %s" % (items, _money(order.get("total", 0))))
        when = _format_order_time(order.get("createdAt"))
        payment = order.get("payment") or ""
        lines.append("   %s%s" % (payment, (" • " + when + " IST") if when else ""))
    lines.append("━━━━━━━━━━━━━━")
    lines.append("Status badlo: /paid OMxxxx, /done OMxxxx, /cancel OMxxxx")
    return "\n".join(lines)


def _format_stock(products):
    if not products:
        return "📦 Abhi koi product nahi hai. /addproduct se pehla product jodo."
    in_stock = [p for p in products if p.get("stock", 0) > 0]
    out_stock = [p for p in products if p.get("stock", 0) <= 0]
    lines = ["📦 Products — Price + Stock", "━━━━━━━━━━━━━━"]
    for prod in in_stock:
        warn = " ⚠️ kam hai" if prod["stock"] <= 3 else ""
        lines.append("• %s (%s) — %s, stock %s%s" % (
            prod["name"], prod.get("plan") or prod["id"], _money(prod["price"]),
            prod["stock"], warn))
        lines.append("   id: %s" % prod["id"])
    if out_stock:
        lines.append("━━━━━━━━━━━━━━")
        lines.append("🚫 Out of stock:")
        for prod in out_stock:
            lines.append("• %s — %s (id: %s)" % (prod["name"], _money(prod["price"]), prod["id"]))
    return "\n".join(lines)


def _edit_product(api_fn, query, field, raw_value):
    """Ek product ka ek field badlo, confirmation text wapas do."""
    products = api_fn("GET", "/api/admin/relay/products").get("products", [])
    prod, matches = _resolve_product(products, query)
    if not prod:
        return _product_not_found_text(query, matches, products)
    if field in ("price", "stock", "mrp"):
        value = _parse_amount(raw_value)
        if value is None:
            return "❌ %s poora number hona chahiye. Jaise: /price %s 129" % (field, prod["id"])
        if field == "price" and value < 1:
            return "❌ Price kam se kam ₹1 hona chahiye."
    elif field == "category":
        value = next((c for c in ADMIN_CATEGORIES if c.lower() == raw_value.strip().lower()), None)
        if not value:
            return "❌ Category inme se ek honi chahiye: %s." % ", ".join(ADMIN_CATEGORIES)
    else:  # name / plan
        value = raw_value.strip()
        if not value:
            return "❌ Naya %s khali nahi ho sakta." % ("naam" if field == "name" else "plan")
    result = api_fn("POST", "/api/admin/relay/product", {"id": prod["id"], field: value})
    previous = result.get("previous") or {}
    updated = result.get("product") or {}
    label = {"price": "Price", "stock": "Stock", "mrp": "MRP", "name": "Naam",
             "plan": "Plan", "category": "Category"}[field]
    old = _money(previous.get(field)) if field in ("price", "mrp") else previous.get(field)
    new = _money(updated.get(field)) if field in ("price", "mrp") else updated.get(field)
    return "✅ %s ka %s badal gaya: %s → %s" % (updated.get("name", prod["name"]), label, old, new)


def _add_product(api_fn, arg):
    """Ek line format: naam | plan | price | MRP | category | stock
    Plan ke baad wale hisse chhod bhi sakte ho (MRP 0, category Other, stock 0)."""
    parts = [part.strip() for part in arg.split("|")]
    if len(parts) < 3 or not parts[0]:
        return ("➕ Naya product aise jodo:\n"
                "/addproduct Netflix | 1 Month | 149 | 649 | OTT | 5\n"
                "(naam | plan | price | MRP | category | stock)\n"
                "Category: OTT, Music, Software ya Other.")
    name, plan = parts[0], parts[1]
    price = _parse_amount(parts[2])
    if price is None or price < 1:
        return "❌ Price sahi poora number dalo, jaise 149."
    mrp = _parse_amount(parts[3]) if len(parts) > 3 and parts[3] else 0
    if mrp is None:
        return "❌ MRP sahi poora number dalo, ya khali chhod do."
    category = "Other"
    if len(parts) > 4 and parts[4]:
        category = next((c for c in ADMIN_CATEGORIES if c.lower() == parts[4].lower()), None)
        if not category:
            return "❌ Category inme se ek honi chahiye: %s." % ", ".join(ADMIN_CATEGORIES)
    stock = _parse_amount(parts[5]) if len(parts) > 5 and parts[5] else 0
    if stock is None:
        return "❌ Stock poora number dalo, jaise 5."
    result = api_fn("POST", "/api/admin/relay/product-create", {
        "name": name, "plan": plan, "price": price, "mrp": mrp,
        "category": category, "stock": stock,
    })
    prod = result.get("product") or {}
    return ("✅ Naya product jud gaya!\n"
            "• %s (%s) — %s%s\n"
            "• Category: %s, Stock: %s\n"
            "• id: %s\n"
            "Logo abhi khali hai, website par letter wala icon chalega. "
            "Logo lagana ho to admin panel se lag jayega." % (
                prod.get("name", name), prod.get("plan", plan), _money(prod.get("price", price)),
                (" (MRP %s)" % _money(prod["mrp"])) if prod.get("mrp") else "",
                prod.get("category", category), prod.get("stock", stock), prod.get("id", "")))


def handle_admin_update(update, send_fn, api_fn, now=None):
    """OTP bot par aaya ek update handle karo. Sirf Roy ke private command
    chalte hain; ajnabi/group ko bilkul jawab nahi jata.
    send_fn(chat_id, text, reply_to=None, reply_markup=None),
    api_fn(method, path, body=None)."""
    global _pending_delete, _admin_rate_warned_at
    now = time.time() if now is None else now
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    from_id = (msg.get("from") or {}).get("id")
    if chat_id != ROY_CHAT_ID or from_id != ROY_CHAT_ID:
        return  # ajnabi: chup-chaap ignore, bot ka pata na chale
    if chat.get("type") not in (None, "private"):
        return  # group mein admin command kabhi nahi
    text = (msg.get("text") or "").strip()
    if not text:
        return
    if not _admin_rate_ok(now):
        if now - _admin_rate_warned_at >= ADMIN_RATE_WINDOW:
            _admin_rate_warned_at = now
            send_fn(ROY_CHAT_ID, "⏳ Bahut saare command ho gaye. Ek minute ruk kar bhejo.", None)
        return

    # Button menu ka label aaya ho to use uske command jaisa hi chalao
    # (rate limit upar lag chuka hai, button tap bhi command hi gina jayega)
    text = ADMIN_MENU_BUTTONS.get(text, text)

    # Command aur uska argument alag karo; /help@botname wala roop bhi chalega
    parts = text.split(None, 1)
    command = parts[0].lower().split("@")[0]
    arg = parts[1].strip() if len(parts) > 1 else ""

    try:
        if command in ("/start", "/help", "/menu"):
            send_fn(ROY_CHAT_ID, ADMIN_HELP, None,
                    reply_markup=ADMIN_MENU_KEYBOARD)

        elif command == "/aaj":
            data = api_fn("GET", "/api/admin/relay/overview")
            send_fn(ROY_CHAT_ID, _format_overview(data), None)

        elif command == "/server":
            data = api_fn("GET", "/api/admin/relay/server")
            send_fn(ROY_CHAT_ID, _format_server(data), None)

        elif command == "/orders":
            limit = _parse_amount(arg) if arg else 10
            limit = max(1, min(50, limit or 10))
            data = api_fn("GET", "/api/admin/relay/orders?limit=%d" % limit)
            send_fn(ROY_CHAT_ID, _format_orders(data.get("orders", [])), None)

        elif command in ("/stock", "/products"):
            data = api_fn("GET", "/api/admin/relay/products")
            send_fn(ROY_CHAT_ID, _format_stock(data.get("products", [])), None)

        elif command in ("/price", "/setstock", "/mrp"):
            field = {"/price": "price", "/setstock": "stock", "/mrp": "mrp"}[command]
            tokens = arg.rsplit(None, 1)
            if len(tokens) < 2:
                example = {"price": "/price netflix 129", "stock": "/setstock netflix 10",
                           "mrp": "/mrp netflix 649"}[field]
                send_fn(ROY_CHAT_ID, "ℹ️ Aise bhejo: %s" % example, None)
            else:
                send_fn(ROY_CHAT_ID, _edit_product(api_fn, tokens[0], field, tokens[1]), None)

        elif command in ("/naam", "/plan", "/category"):
            field = {"/naam": "name", "/plan": "plan", "/category": "category"}[command]
            tokens = arg.split(None, 1)
            if len(tokens) < 2:
                example = {"name": "/naam netflix Netflix Premium", "plan": "/plan netflix 3 Month",
                           "category": "/category netflix OTT"}[field]
                send_fn(ROY_CHAT_ID, "ℹ️ Aise bhejo: %s (pehle product id, phir nayi value)" % example, None)
            else:
                send_fn(ROY_CHAT_ID, _edit_product(api_fn, tokens[0], field, tokens[1]), None)

        elif command == "/editproduct":
            tokens = arg.split()
            field_at = next((i for i, tok in enumerate(tokens)
                             if i >= 1 and tok.lower() in _EDIT_FIELDS), None)
            if field_at is None or field_at == len(tokens) - 1:
                send_fn(ROY_CHAT_ID,
                        "ℹ️ Aise bhejo: /editproduct netflix price 129\n"
                        "Badal sakte ho: price, stock, mrp, naam, plan, category.", None)
            else:
                query = " ".join(tokens[:field_at])
                field = _EDIT_FIELDS[tokens[field_at].lower()]
                value = " ".join(tokens[field_at + 1:])
                send_fn(ROY_CHAT_ID, _edit_product(api_fn, query, field, value), None)

        elif command == "/addproduct":
            send_fn(ROY_CHAT_ID, _add_product(api_fn, arg), None)

        elif command == "/deleteproduct":
            if not arg:
                send_fn(ROY_CHAT_ID, "ℹ️ Aise bhejo: /deleteproduct netflix", None)
            else:
                products = api_fn("GET", "/api/admin/relay/products").get("products", [])
                prod, matches = _resolve_product(products, arg)
                if not prod:
                    send_fn(ROY_CHAT_ID, _product_not_found_text(arg, matches, products), None)
                else:
                    _pending_delete = {"id": prod["id"], "name": prod["name"],
                                       "expires": now + ADMIN_DELETE_CONFIRM_TTL}
                    send_fn(ROY_CHAT_ID,
                            "⚠️ Pakka delete karna hai?\n"
                            "• %s (%s) — %s, stock %s\n"
                            "Delete karne ke liye /yes bhejo, rokne ke liye /no. "
                            "2 minute mein jawab na aaya to delete nahi hoga." % (
                                prod["name"], prod.get("plan") or prod["id"],
                                _money(prod["price"]), prod.get("stock", 0)), None)

        elif command == "/yes":
            pending = _pending_delete
            _pending_delete = None
            if not pending or pending["expires"] < now:
                send_fn(ROY_CHAT_ID, "ℹ️ Delete karne ke liye kuch pending nahi hai. "
                                     "Pehle /deleteproduct bhejo.", None)
            else:
                result = api_fn("POST", "/api/admin/relay/product-delete", {"id": pending["id"]})
                prod = result.get("product") or {}
                send_fn(ROY_CHAT_ID, "🗑️ Product delete ho gaya: %s (id: %s)." % (
                    prod.get("name", pending["name"]), pending["id"]), None)

        elif command == "/no":
            if _pending_delete:
                name = _pending_delete["name"]
                _pending_delete = None
                send_fn(ROY_CHAT_ID, "✅ Theek hai, %s delete nahi kiya." % name, None)
            else:
                send_fn(ROY_CHAT_ID, "ℹ️ Kuch pending nahi hai.", None)

        elif command == "/pending" and not arg:
            # Button tap / bina order id: pending orders ki list dikhao.
            # Order id ke saath /pending OMxxxx neeche status badalta hai.
            data = api_fn("GET", "/api/admin/relay/orders?limit=50")
            all_orders = data.get("orders", [])
            pending_orders = [o for o in all_orders
                              if o.get("status") == "Pending"]
            text_out = _format_orders(
                pending_orders,
                title="⏳ Pending Orders — %d" % len(pending_orders),
                empty="✅ Koi pending order nahi hai. Sab clear hai!")
            if len(all_orders) >= 50:
                text_out += "\nℹ️ Ye taaza 50 orders mein se pending wale hain."
            send_fn(ROY_CHAT_ID, text_out, None)

        elif command in _ORDER_COMMANDS:
            order_id = arg.split()[0].upper() if arg.split() else ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,32}", order_id):
                send_fn(ROY_CHAT_ID, "ℹ️ Aise bhejo: %s OMxxxx (order id ke saath)" % command, None)
            else:
                status = _ORDER_COMMANDS[command]
                result = api_fn("POST", "/api/admin/relay/order-status",
                                {"orderId": order_id, "status": status})
                order = result.get("order") or {}
                previous = result.get("previousStatus", "")
                note = ""
                if status == "Cancelled" and previous != "Cancelled":
                    note = "\nStock wapas jud gaya hai."
                elif previous == "Cancelled" and status != "Cancelled":
                    note = "\nStock dobara ghat gaya hai."
                send_fn(ROY_CHAT_ID, "%s Order %s: %s → %s%s" % (
                    _STATUS_EMOJI.get(status, "🧾"), order.get("id", order_id),
                    previous, status, note), None)

        else:
            # Galat command ya aise hi likha message — help dikha do
            send_fn(ROY_CHAT_ID, "🤔 Ye command samajh nahi aaya.\n\n" + ADMIN_HELP, None)
    except AdminApiError as err:
        send_fn(ROY_CHAT_ID, "⚠️ %s" % err, None)
    except Exception as err:
        # Network/server ki gadbad: secret ya command ka text log mein kabhi nahi
        print("admin command failed err=%s" % type(err).__name__, flush=True)
        send_fn(ROY_CHAT_ID,
                "⚠️ Server se baat nahi ho payi. Server so raha hoga — "
                "ek minute baad dobara try karo.", None)


def poll_admin_updates_once(state, secret, save_path=BILL_MAP_FILE,
                            helper=OTP_BOT, api_fn=None, send_fn=None,
                            long_poll=0):
    """OTP bot (@panalrishubot) ke naye message poll karke admin command chalao.
    Offset state file mein alag (admin_offset) save hota hai: pehli baar
    purane update ignore, restart par command dobara nahi chalega."""
    state.setdefault("admin_offset", None)
    if send_fn is None:
        def send_fn(chat_id, text, reply_to=None, reply_markup=None):
            result = send_telegram(helper, text, chat_id=chat_id,
                                   reply_to=reply_to, reply_markup=reply_markup)
            return {"message_id": result.get("message_id"),
                    "chat_id": (result.get("chat") or {}).get("id")}
    if api_fn is None:
        def api_fn(method, path, body=None):
            return admin_api(secret, method, path, body)

    if state["admin_offset"] is None:
        # Pehli baar: purane pending command ignore karo, warna admin bot
        # chalu hote hi purani baat par price/stock badal sakta hai
        data = telegram_call(helper, "getUpdates", {
            "offset": -1, "timeout": 0, "limit": 1,
            "allowed_updates": ADMIN_ALLOWED_UPDATES,
        })
        results = data.get("result") or []
        state["admin_offset"] = (results[-1]["update_id"] + 1) if results else 0
        save_state(state, save_path)
        print("admin bot updates initialized offset=%s" % state["admin_offset"], flush=True)
        return True

    # Long-poll: Telegram message aate hi turant jawab deta hai, isliye
    # command ka reply bina poll-delay ke jata hai. Ye wait lock ke bahar
    # hai, OTP/bill thread isse nahi rukte.
    offset = state["admin_offset"]
    data = telegram_call(helper, "getUpdates", {
        "offset": offset, "timeout": long_poll, "limit": 100,
        "allowed_updates": ADMIN_ALLOWED_UPDATES,
    }, timeout=long_poll + 15)
    for update in sorted(data.get("result") or [], key=lambda u: u.get("update_id", 0)):
        update_id = update.get("update_id")
        if not isinstance(update_id, int) or update_id < offset:
            continue
        try:
            if log_channel_event(helper, update):
                pass  # channel ID/status log ho gaya, command nahi chalega
            elif update.get("callback_query"):
                # Admin OTP ke Haan/Nahi button (sirf Roy ke DM mein)
                handle_admin_confirm_callback(update, state, save_path)
            else:
                # Admin command state dict nahi chhoota (sirf offset), isliye
                # server call lock ke bahar chalti hai aur OTP nahi rukta
                handle_admin_update(update, send_fn, api_fn)
        except Exception as err:
            # Ek kharab update par atke mat raho; command dobara chalane se
            # price/stock phir badal sakta hai, isliye offset aage badhao.
            # Text log mein kabhi nahi.
            print("admin update handle error id=%s err=%s" % (update_id, type(err).__name__), flush=True)
        offset = update_id + 1
        with _state_lock:
            state["admin_offset"] = offset
            save_state(state, save_path)  # har update ke baad offset pakka save
    return True


# ---------- Anonymous relay chat ----------

def _result_message_id(result):
    if isinstance(result, dict):
        return result.get("message_id")
    return result  # stub/test seedha message_id de sakta hai


def _result_chat_id(result):
    if isinstance(result, dict):
        chat = result.get("chat") or {}
        return chat.get("id") or result.get("chat_id")
    return None


def _rate_ok(chat_id, now):
    hits = [t for t in _rate_hits.get(chat_id, []) if now - t < CUSTOMER_RATE_WINDOW]
    if len(hits) >= CUSTOMER_RATE_MAX:
        _rate_hits[chat_id] = hits
        return False
    hits.append(now)
    _rate_hits[chat_id] = hits
    return True


def _send_to_roy(state, send_fn, text, order_id=None, customer_chat_id=None, reply_to=None):
    result = send_fn(ROY_CHAT_ID, text, reply_to)
    message_id = _result_message_id(result)
    if message_id and order_id:
        record_forward(state, message_id, order_id, customer_chat_id)
    return message_id


def _customer_label(msg):
    """Roy ke notice ke liye customer ka naam/username (sirf Roy ko jata hai,
    customer ko Roy ki pehchan kabhi nahi jati)."""
    frm = msg.get("from") or {}
    name = " ".join(str(frm.get(k) or "").strip()
                    for k in ("first_name", "last_name")).strip()
    name = "".join(ch for ch in name if ch.isprintable())[:60].strip()
    username = str(frm.get("username") or "").strip()
    if username and USERNAME_RE.match("@" + username):
        return ("%s (@%s)" % (name, username)) if name else "@" + username
    return name or "Customer"


def _welcome_text(order_id):
    if order_id.startswith("CHAT-"):
        return ("Dhanyavaad! Aap jud gaye hain, delivery aur chat yahi hogi.\n"
                "Yahi message karo, OTT MARKET team yahin jawab degi.")
    return ("Dhanyavaad! Aapka order mil gaya hai, delivery aur chat yahi hogi.\n"
            "Order ID: %s\n"
            "Yahi message karo, OTT MARKET team yahin jawab degi." % order_id)


def _notify_roy_joined(state, send_fn, msg, order_id, chat_id, now,
                       reply_to=None, force=False):
    """Customer judte hi Roy ko turant reply-able notice. Ek hi customer ke
    baar-baar /start par 60 second mein ek hi notice (spam rokne ke liye)."""
    key = (chat_id, order_id)
    if not force and now - _start_notice_at.get(key, 0) < 60:
        return
    _start_notice_at[key] = now
    order_line = ("Order ID: %s" % order_id if not order_id.startswith("CHAT-")
                  else "Bina order ID ke chat shuru ki hai")
    _send_to_roy(state, send_fn,
                 "✅ Customer jud gaya hai\n"
                 "%s\n"
                 "Customer: %s\n"
                 "Is message par reply karke chat karo — jawab bot ki taraf "
                 "se jayega, tumhara profile/username customer ko nahi dikhega."
                 % (order_line, _customer_label(msg)),
                 order_id, chat_id, reply_to)


def _relay_customer_message(state, send_fn, msg, chat_id, order_id, body, now):
    """Jude hue customer ka message Roy ko relay karo (rate-limit ke saath)."""
    if not _rate_ok(chat_id, now):
        if now - _rate_warned.get(chat_id, 0) >= CUSTOMER_RATE_WINDOW:
            _rate_warned[chat_id] = now
            send_fn(chat_id, "⏳ Bahut saare message ho gaye. Thodi der ruk kar bhejo.", None)
        return
    if not body:
        send_fn(chat_id, "ℹ️ Yahan sirf text message bhejo, photo/file nahi chalega.", None)
        _send_to_roy(state, send_fn,
                     "📎 Customer ne photo/file bheja hai (%s), "
                     "jo bot relay nahi kar sakta. Customer ko text mein likhne ko bol diya hai.\n"
                     "Jawab dene ke liye is message par reply karo."
                     % ("Order ID: " + order_id if not order_id.startswith("CHAT-")
                        else "bina order chat"),
                     order_id, chat_id, None)
        return
    _send_to_roy(state, send_fn,
                 "💬 Customer message\n%s\nCustomer: %s\n"
                 "━━━━━━━━━━━━━━\n%s\n━━━━━━━━━━━━━━\n"
                 "Jawab dene ke liye is message par reply karo."
                 % (("Order ID: " + order_id) if not order_id.startswith("CHAT-")
                    else "Bina order ID wali chat",
                    _customer_label(msg), body),
                 order_id, chat_id, None)


def handle_update(update, state, send_fn, now=None):
    """Ek Telegram update handle karo. send_fn(chat_id, text, reply_to=None)
    message_id (ya result dict) wapas deta hai, galti par raise karta hai.

    Suraksha ke niyam:
    - Customer ko message sirf Roy (chat id 7756901807) ke reply par jata hai.
    - Roy ke alawa kisi ke reply/command par customer ko kuch nahi jata.
    - Customer ka naam/username sirf Roy ko jata hai (taaki Roy pehchan
      sake); Roy ki pehchan customer ko kabhi nahi jati.
    """
    now = time.time() if now is None else now
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    from_id = (msg.get("from") or {}).get("id")
    if not chat_id or chat.get("type") not in (None, "private"):
        return  # group/channel message ignore — data wahan kabhi nahi jayega
    text = msg.get("text") or ""
    body = (text or msg.get("caption") or "").strip()

    # ----- Roy -----
    if chat_id == ROY_CHAT_ID and from_id == ROY_CHAT_ID:
        if text.startswith("/start"):
            send_fn(ROY_CHAT_ID,
                    "👋 OTT MARKET Order Bot\n\n"
                    "Customer se baat karne ke liye uske bill message par reply karo. "
                    "Jawab bot ki taraf se jayega, tumhara personal username customer ko nahi dikhega.\n"
                    "Customer jawab dega to wo bhi yahin aayega — us par reply karne se baat aage badhegi.",
                    None)
            return
        reply = msg.get("reply_to_message") or {}
        reply_id = reply.get("message_id")
        if not reply_id:
            if body:
                send_fn(ROY_CHAT_ID,
                        "ℹ️ Customer ko bhejne ke liye uske bill message (ya customer ke forwarded message) par reply karo.",
                        None)
            return
        entry = state["bills"].get(str(reply_id)) or state["forwards"].get(str(reply_id))
        if not entry:
            send_fn(ROY_CHAT_ID,
                    "⚠️ Ye message kisi order se juda nahi hai, isliye kuch nahi bheja. "
                    "Customer ke bill message par reply karo.",
                    msg.get("message_id"))
            return
        order_id = entry.get("orderId")
        order = state["orders"].get(order_id) or {}
        customer_chat_id = entry.get("customer_chat_id") or order.get("customer_chat_id")
        contact = entry.get("contact") or order.get("contact") or ""
        telegram_id = entry.get("telegram_id") or order.get("telegram_id") or ""
        if not body:
            _send_to_roy(state, send_fn,
                         "⚠️ Sirf text message bhej sakte ho. Photo/file relay nahi hota — text likh kar reply karo.",
                         order_id, customer_chat_id, msg.get("message_id"))
            return
        if customer_chat_id:
            target = customer_chat_id
        elif USERNAME_RE.match(telegram_id or "") or USERNAME_RE.match(contact or ""):
            # Customer abhi bot se juda nahi hai; uski Telegram ID (ya
            # username wala contact) par bot se try karo. Jawab bot ki taraf
            # se jayega, Roy ka personal username customer ko nahi dikhega.
            # (Telegram aksar tabhi deta hai jab customer ne bot start kiya ho)
            target = telegram_id if USERNAME_RE.match(telegram_id or "") else contact
        else:
            _send_to_roy(state, send_fn,
                         f"📵 Is customer ka Telegram bot se juda nahi hai (Order ID: {order_id}, Contact: {contact or 'nahi diya'}, Telegram ID: {telegram_id or 'nahi diya'}).\n"
                         "WhatsApp par baat karni hogi. Ya customer ko bolo ki website ke order wale "
                         "\"Start Order Bot\" button se bot start kare, phir yahin se baat hogi.",
                         order_id, None, msg.get("message_id"))
            return
        try:
            header = ("💬 OTT MARKET" if str(order_id).startswith("CHAT-")
                      else f"💬 OTT MARKET — Order {order_id}")
            result = send_fn(target, f"{header}\n\n{body}", None)
        except Exception:
            if isinstance(target, str):
                note = (f"⚠️ Customer ko bhej nahi paya (Order ID: {order_id}). "
                        "Customer ne abhi bot start nahi kiya hoga — use website ke "
                        "\"Start Order Bot\" button se bot start karne ko bolo, "
                        "phir bill par reply karke bhejo.")
            else:
                note = (f"⚠️ Customer ko bhej nahi paya (Order ID: {order_id}). "
                        "Ho sakta hai customer ne bot block kar diya ho.")
            _send_to_roy(state, send_fn, note, order_id, customer_chat_id,
                         msg.get("message_id"))
            return
        # Username par bhejna kaam kar gaya to asli chat_id yaad rakh lo,
        # aage ke message seedha usi chat par jayenge
        sent_chat_id = _result_chat_id(result)
        if isinstance(target, str) and isinstance(sent_chat_id, int):
            link_customer(state, order_id, sent_chat_id)
            customer_chat_id = sent_chat_id
        _send_to_roy(state, send_fn,
                     f"✅ Customer ko bhej diya (Order ID: {order_id}).",
                     order_id, customer_chat_id, msg.get("message_id"))
        return

    # ----- Customer /start order_<ORDERID> (website button se) -----
    match = START_ORDER_RE.match(text.strip())
    if match:
        order_id = match.group(1).upper()
        order = state["orders"].get(order_id)
        if not order:
            # Bill abhi Roy tak nahi pahuncha hoga (poller har 10 second mein
            # aata hai) — customer ko pending mein rakho, bill aate hi
            # record_bill use apne aap jod dega. Pehle wala pending hi
            # chalega, dusra chat uski jagah nahi le sakta.
            pending = state.setdefault("pending_links", {}).get(order_id)
            if pending and pending.get("chat_id") not in (None, chat_id):
                send_fn(chat_id,
                        "⚠️ Ye order pehle se kisi aur Telegram chat se juda hai, isliye yahan nahi jod sakte. "
                        "Agar ye tumhara order hai to website par diye contact se team ko batao.",
                        None)
                return
            state["pending_links"][order_id] = {"chat_id": chat_id, "created_at": now}
            state["customers"][str(chat_id)] = order_id
            prune_state(state)
            send_fn(chat_id, _welcome_text(order_id), None)
            # Bill abhi na aaya ho tab bhi Roy ko turant khabar — is notice
            # par reply karke Roy abhi se customer se chat kar sakta hai
            _notify_roy_joined(state, send_fn, msg, order_id, chat_id, now)
            return
        existing = order.get("customer_chat_id")
        if existing and existing != chat_id:
            # Order pehle se kisi aur chat se juda hai — hijack rokne ke liye
            # purana customer hi rakho, Roy ko bata do
            send_fn(chat_id,
                    "⚠️ Ye order pehle se kisi aur Telegram chat se juda hai, isliye yahan nahi jod sakte. "
                    "Agar ye tumhara order hai to website par diye contact se team ko batao.",
                    None)
            _send_to_roy(state, send_fn,
                         f"⚠️ Kisi aur ne Order {order_id} se judne ki koshish ki. "
                         "Purana juda customer hi rakha hai, kuch badla nahi.",
                         order_id, existing, None)
            return
        link_customer(state, order_id, chat_id)
        send_fn(chat_id, _welcome_text(order_id), None)
        bill_ids = order.get("bill_message_ids") or []
        _notify_roy_joined(state, send_fn, msg, order_id, chat_id, now,
                           reply_to=bill_ids[-1] if bill_ids else None)
        return

    # ----- Juda hua customer -----
    linked_order_id = state["customers"].get(str(chat_id))
    if linked_order_id and linked_order_id in state["orders"]:
        if text.startswith("/start"):
            send_fn(chat_id, _welcome_text(linked_order_id), None)
            _notify_roy_joined(state, send_fn, msg, linked_order_id,
                               chat_id, now)
            return
        _relay_customer_message(state, send_fn, msg, chat_id,
                                linked_order_id, body, now)
        return

    # ----- Pending customer (bill abhi nahi aaya, chat phir bhi chalegi) -----
    pending_order_id = state["customers"].get(str(chat_id))
    if pending_order_id and (state.get("pending_links", {}).get(pending_order_id) or {}).get("chat_id") == chat_id:
        if text.startswith("/start"):
            send_fn(chat_id, _welcome_text(pending_order_id), None)
            _notify_roy_joined(state, send_fn, msg, pending_order_id,
                               chat_id, now)
            return
        _relay_customer_message(state, send_fn, msg, chat_id,
                                pending_order_id, body, now)
        return

    # ----- Bina order ID wala customer -----
    # /start (ya seedha message) aate hi chat session banao, Roy ko turant
    # batao, aur message relay karo. Roy notice/message par reply karega to
    # jawab bot se jayega — Roy ka profile/username kabhi nahi dikhega.
    chat_order_id = "CHAT-%s" % chat_id
    is_new = chat_order_id not in state["orders"]
    link_customer(state, chat_order_id, chat_id)
    if text.startswith("/start"):
        send_fn(chat_id, _welcome_text(chat_order_id), None)
        _notify_roy_joined(state, send_fn, msg, chat_order_id, chat_id, now)
        return
    if is_new:
        _notify_roy_joined(state, send_fn, msg, chat_order_id, chat_id, now)
    _relay_customer_message(state, send_fn, msg, chat_id, chat_order_id,
                            body, now)

def poll_bot_updates_once(state, save_path=BILL_MAP_FILE, helper=None, long_poll=0):
    """Order bot ke naye message (getUpdates) ek baar poll karke handle karo.
    Offset state file mein save hota hai, restart par purane message
    dobara handle nahi honge."""
    if helper is None:
        helper = ORDER_BOT

    def send_fn(chat_id, text, reply_to=None):
        result = send_telegram(helper, text, chat_id=chat_id, reply_to=reply_to)
        return {"message_id": result.get("message_id"),
                "chat_id": (result.get("chat") or {}).get("id")}

    if state.get("offset") is None:
        # Pehli baar: purane pending update ignore karo, warna relay chalu
        # hote hi purane reply/message achanak customer ko ja sakte hain
        data = telegram_call(helper, "getUpdates", {
            "offset": -1, "timeout": 0, "limit": 1,
            "allowed_updates": ORDER_ALLOWED_UPDATES,
        })
        results = data.get("result") or []
        state["offset"] = (results[-1]["update_id"] + 1) if results else 0
        save_state(state, save_path)
        print("bot updates initialized offset=%s" % state["offset"], flush=True)
        return True

    # Long-poll (admin bot jaisa): customer/Roy ka message aate hi turant
    # handle hota hai, wait lock ke bahar hai
    offset = state["offset"]
    data = telegram_call(helper, "getUpdates", {
        "offset": offset, "timeout": long_poll, "limit": 100,
        "allowed_updates": ORDER_ALLOWED_UPDATES,
    }, timeout=long_poll + 15)
    for update in sorted(data.get("result") or [], key=lambda u: u.get("update_id", 0)):
        update_id = update.get("update_id")
        if not isinstance(update_id, int) or update_id < offset:
            continue
        if update.get("my_chat_member") or update.get("channel_post"):
            # Channel ID/status sirf log hota hai, relay chat nahi chalega
            log_channel_event(helper, update)
            offset = update_id + 1
            with _state_lock:
                state["offset"] = offset
                save_state(state, save_path)
            continue
        if update.get("callback_query"):
            # Approve/Reject button (OSINT top-up ya OTT MARKET UPI bill):
            # website call slow ho sakti hai, isliye state lock ke bahar
            try:
                if not handle_store_pay_callback(update):
                    handle_osint_topup_callback(update)
            except Exception as err:
                print("callback error id=%s err=%s"
                      % (update_id, type(err).__name__), flush=True)
            offset = update_id + 1
            with _state_lock:
                state["offset"] = offset
                save_state(state, save_path)
            continue
        # handle_update state badalta hai, isliye lock ke andar
        with _state_lock:
            try:
                handle_update(update, state, send_fn)
            except Exception as err:
                # Ek kharab update par atke mat raho, warna wahi baar-baar chalega
                # aur duplicate message ja sakta hai. Text log mein kabhi nahi.
                print("bot update handle error id=%s err=%s" % (update_id, type(err).__name__), flush=True)
            offset = update_id + 1
            state["offset"] = offset
            save_state(state, save_path)  # har update ke baad offset pakka save
    return True


# ---------- Rishu OSINT admin OTP (inbound, secret-protected) ----------
# OSINT website (Railway) admin password sahi hone par yahan sirf 6-digit
# OTP bhejti hai; hum use @panalrishubot se Roy ke private DM mein bhejte
# hain — kisi channel/group mein kabhi nahi. Caller chat_id ya message
# text nahi chun sakta: destination aur format yahin fixed hai, taaki
# secret leak ho jaye tab bhi isse generic spam nahi bheja ja sake.
OSINT_OTP_MAX = 5            # 10 minute mein zyada se zyada itne OTP
OSINT_OTP_WINDOW = 600
_osint_otp_hits = []         # timestamps, sirf memory mein


def osint_otp_secret():
    return (os.environ.get("OSINT_OTP_RELAY_SECRET") or "").strip()


def handle_osint_otp(header_secret, raw_body, send_fn=None, now=None):
    """POST /osint/admin-otp ka core. Wapas (http_code, dict).
    OTP/secret kabhi log ya response mein nahi jata."""
    global _osint_otp_hits
    now = time.time() if now is None else now
    expected = osint_otp_secret()
    if not expected:
        return 503, {"ok": False, "error": "otp relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    try:
        payload = json.loads(raw_body or b"{}")
        otp = str(payload.get("otp", ""))
        cid = str(payload.get("cid", ""))
    except Exception:
        otp, cid = "", ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", cid):
        cid = ""  # cid na ho to button nahi lagega, login OTP se bhi nahi hoga
    if not re.fullmatch(r"[0-9]{6}", otp):
        return 400, {"ok": False, "error": "otp must be 6 digits"}
    with _state_lock:
        _osint_otp_hits = [t for t in _osint_otp_hits if now - t < OSINT_OTP_WINDOW]
        if len(_osint_otp_hits) >= OSINT_OTP_MAX:
            return 429, {"ok": False, "error": "too many otp requests, wait a bit"}
        _osint_otp_hits.append(now)
    text = ("🔎 Rishu OSINT — Admin Login OTP: %s (5 minute valid).\n\n"
            "Login tabhi hoga jab tum OTP dalo AUR neeche "
            "\"✅ Haan, main hu\" dabao. "
            "Agar ye login tumne nahi kiya, to \"❌ Main nahi hu\" dabao "
            "— login turant ruk jayega." % otp)
    state = _shared_state if _shared_state is not None else load_state()
    buttons = None
    if cid:
        with _state_lock:
            buttons = _admin_confirm_buttons(state, "osint", cid)
            try:
                save_state(state)
            except Exception:
                pass
    try:
        if send_fn is not None:
            try:
                send_fn(text, buttons)
            except TypeError:
                send_fn(text)
        else:
            send_telegram(OTP_BOT, text, buttons=buttons)
    except Exception as err:
        print("osint otp send failed err=%s" % type(err).__name__, flush=True)
        return 502, {"ok": False, "error": "telegram send failed"}
    print("osint otp sent", flush=True)
    return 200, {"ok": True}



# ---------- Private storage channel backups (store + OSINT) ----------
# Channel mein ek samay par "sabse upar wala" pin ek hi hota hai aur
# getChat pinned_message wahi deta hai, isliye dono backup alag-alag pin
# karke restore nahi dhoondha ja sakta. Hal: har backup file channel mein
# pin hoti hai, uske baad ek chhota naya INDEX message (admin bot ka)
# pin hota hai jisme dono latest backup ke message_id +
# file_id likhe hote hain. Restore pehle index se channel wala backup
# leta hai, na mile to purane DM pin par gir jata hai (fallback).
# Index hamesha OTP_BOT se padha/likha jata hai kyunki wahi uska malik
# hai; file download usi bot se hota hai jisne file bheji thi (file_id
# bot-specific hota hai). Channel ID sirf env se aata hai, code mein nahi.
STORAGE_INDEX_MARKER = "RISHU_STORAGE_INDEX_V1"
_backup_lock = threading.Lock()   # index read-modify-write ek-ek karke
_BACKUP_NAME_RE = re.compile(
    r"^rishu-osint-backup-\d{8}-\d{4}-IST\.enc\.json$")
_STORE_BACKUP_NAME_RE = re.compile(
    r"^ott-market-backup-\d{8}-\d{4}-IST\.enc\.json$")
_BACKUP_KIND_LABEL = {"store": "OTT MARKET store", "osint": "Rishu OSINT"}


def storage_channel_id():
    """STORAGE_CHANNEL_ID env se private channel ID, warna 0 (DM mode)."""
    try:
        channel_id = int((os.environ.get("STORAGE_CHANNEL_ID") or "").strip())
    except ValueError:
        return 0
    return channel_id if channel_id < 0 else 0


def _storage_index_text(entries):
    lines = ["\U0001F510 Rishu Storage \u2014 Latest Encrypted Backups",
             "Ye message PIN hai \u2014 pin mat hatana, edit/delete mat karna.",
             "Auto-restore isi index se latest backup dhoondhta hai.", ""]
    for kind in ("store", "osint"):
        entry = entries.get(kind) or {}
        if entry.get("filename"):
            lines.append("%s: %s" % (_BACKUP_KIND_LABEL[kind],
                                     entry["filename"]))
        else:
            lines.append("%s: abhi channel backup nahi aaya"
                         % _BACKUP_KIND_LABEL[kind])
    lines += ["", "Neeche wali line system ke liye hai, chhedo mat:",
              STORAGE_INDEX_MARKER + " " + json.dumps(
                  entries, sort_keys=True, separators=(",", ":"))]
    return "\n".join(lines)


def _parse_storage_index(text):
    """Index message ke text se entries dict, warna None."""
    for line in str(text or "").splitlines():
        line = line.strip()
        if line.startswith(STORAGE_INDEX_MARKER + " "):
            try:
                entries = json.loads(line[len(STORAGE_INDEX_MARKER) + 1:])
            except Exception:
                return None
            if not isinstance(entries, dict):
                return None
            clean = {}
            for kind in ("store", "osint"):
                entry = entries.get(kind)
                if isinstance(entry, dict) and entry.get("file_id") \
                        and entry.get("filename"):
                    clean[kind] = {
                        "message_id": entry.get("message_id"),
                        "file_id": str(entry["file_id"]),
                        "filename": str(entry["filename"])}
            return clean
    return None


def _channel_pinned(channel_id):
    chat = telegram_call(OTP_BOT, "getChat",
                         {"chat_id": channel_id}).get("result") or {}
    return chat.get("pinned_message") or {}


def _read_storage_index(channel_id):
    """(index_message_id, entries). Index na mile to (None, {})."""
    pinned = _channel_pinned(channel_id)
    entries = _parse_storage_index(pinned.get("text"))
    if entries is None:
        return None, {}
    return pinned.get("message_id"), entries


def _write_storage_index(channel_id, index_message_id, entries):
    """Naya index message bhej kar pin karo, purana index delete karo.
    Live test mein dekha: channel mein getChat pinned_message sabse bade
    message_id wala pinned message deta hai — purane index ko edit karke
    dobara pin karne se wo naye backup ke upar nahi aata. Isliye index
    har baar naya message banta hai (backup se bada id), tabhi wo top
    pin banta hai aur restore use dhoondh pata hai."""
    result = send_telegram(OTP_BOT, _storage_index_text(entries),
                           chat_id=channel_id)
    new_index_id = (result or {}).get("message_id")
    if not new_index_id:
        raise RuntimeError("storage index send failed")
    telegram_call(OTP_BOT, "pinChatMessage", {
        "chat_id": channel_id, "message_id": new_index_id,
        "disable_notification": True})
    if index_message_id and index_message_id != new_index_id:
        try:
            telegram_call(OTP_BOT, "deleteMessage", {
                "chat_id": channel_id, "message_id": index_message_id})
        except Exception as err:
            print("storage index old delete failed err=%s"
                  % type(err).__name__, flush=True)
    return new_index_id


def _download_backup_file(bot, file_id, filename, name_re, max_bytes):
    """file_id se encrypted backup download karo. (filename, bytes)/None."""
    if not file_id or not name_re.match(str(filename or "")):
        return None
    info = telegram_call(bot, "getFile",
                         {"file_id": file_id}).get("result") or {}
    file_path = str(info.get("file_path", ""))
    if not file_path or ".." in file_path:
        return None
    token = bot_token(bot)
    req = urllib.request.Request(
        "https://api.telegram.org/file/bot%s/%s" % (token, file_path))
    with urllib.request.urlopen(req, timeout=120) as resp:
        content = resp.read(max_bytes + 1)
    if not content or len(content) > max_bytes:
        return None
    return str(filename), content


def _fetch_channel_backup(kind, bot, name_re, max_bytes):
    """Storage channel ke pinned index se latest backup, warna None.
    Index kho gaya ho lekin pinned message khud is kind ka backup ho to
    wahi le lo. Galti par exception upar jata hai, caller DM fallback
    leta hai."""
    channel_id = storage_channel_id()
    if not channel_id:
        return None
    pinned = _channel_pinned(channel_id)
    entries = _parse_storage_index(pinned.get("text"))
    if entries and kind in entries:
        entry = entries[kind]
        return _download_backup_file(bot, entry["file_id"],
                                     entry["filename"], name_re, max_bytes)
    doc = pinned.get("document") or {}
    return _download_backup_file(bot, doc.get("file_id"),
                                 doc.get("file_name"), name_re, max_bytes)


def _send_backup_to_channel(kind, bot, filename, content, caption):
    """Backup private storage channel mein bhejo, pin karo, index update
    karo, purana channel backup delete karo. DM pin chhua nahi jata.
    Wapas dict: message_id, pinned, destination. Send fail ho to
    exception; pin/index fail ho to pinned=False (caller dobara try
    karega, purana index/achha backup safe rahega)."""
    channel_id = storage_channel_id()
    with _backup_lock:
        try:
            index_message_id, entries = _read_storage_index(channel_id)
        except Exception as err:
            print("%s backup index read failed err=%s"
                  % (kind, type(err).__name__), flush=True)
            index_message_id, entries = None, {}
        old_entry = entries.get(kind) or {}
        result = send_document(bot, filename, content, caption,
                               chat_id=channel_id)
        message_id = (result or {}).get("message_id")
        file_id = ((result or {}).get("document") or {}).get("file_id")
        print("%s backup sent to storage channel bytes=%d"
              % (kind, len(content)), flush=True)
        if not message_id or not file_id:
            return {"message_id": message_id, "pinned": False,
                    "destination": "channel-noindex"}
        try:
            telegram_call(bot, "pinChatMessage", {
                "chat_id": channel_id, "message_id": message_id,
                "disable_notification": True})
            entries[kind] = {"message_id": message_id, "file_id": file_id,
                             "filename": filename}
            _write_storage_index(channel_id, index_message_id, entries)
        except Exception as err:
            print("%s backup channel pin/index failed err=%s"
                  % (kind, type(err).__name__), flush=True)
            return {"message_id": message_id, "pinned": False,
                    "destination": "channel-noindex"}
        old_message_id = old_entry.get("message_id")
        if old_message_id and old_message_id != message_id:
            try:
                telegram_call(bot, "deleteMessage", {
                    "chat_id": channel_id, "message_id": old_message_id})
            except Exception as err:
                print("%s backup old channel delete failed err=%s"
                      % (kind, type(err).__name__), flush=True)
        return {"message_id": message_id, "pinned": True,
                "destination": "channel"}


# ---------- Rishu OSINT encrypted backup (inbound, secret-protected) ----------
# Website roz (aur admin "Backup now" par) encrypted backup file yahan
# bhejti hai; hum use @panalrishubot se Roy ke private storage channel
# (STORAGE_CHANNEL_ID) mein bhej kar pin + index update karte hain.
# Channel set na ho, ya khali DB ka backup ho, to purana DM wala tareeka.
# Caller
# chat_id/caption nahi chun sakta: destination aur caption yahin fixed
# hain, filename bhi sakht pattern se bandha hai. File ka content yahan
# decrypt nahi hota (key sirf website ke env mein hai) aur log nahi hota.
OSINT_BACKUP_MAX = 10            # ek ghante mein zyada se zyada itne backup
OSINT_BACKUP_WINDOW = 3600
OSINT_BACKUP_MAX_BYTES = 15 * 1024 * 1024
_osint_backup_hits = []          # timestamps, sirf memory mein


def handle_osint_backup(header_secret, raw_body, send_fn=None, now=None,
                        pin_fn=None, channel_fn=None):
    """POST /osint/backup ka core. Wapas (http_code, dict)."""
    global _osint_backup_hits
    now = time.time() if now is None else now
    expected = osint_otp_secret()
    if not expected:
        return 503, {"ok": False, "error": "backup relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    try:
        payload = json.loads(raw_body or b"{}")
        filename = str(payload.get("filename", ""))
        content = base64.b64decode(str(payload.get("content_b64", "")),
                                   validate=True)
        counts = payload.get("counts") or {}
        users_count = counts.get("users") if isinstance(counts, dict) else None
    except Exception:
        return 400, {"ok": False, "error": "bad backup payload"}
    if not _BACKUP_NAME_RE.match(filename):
        return 400, {"ok": False, "error": "bad backup filename"}
    if not content or len(content) > OSINT_BACKUP_MAX_BYTES:
        return 400, {"ok": False, "error": "backup size not allowed"}
    with _state_lock:
        _osint_backup_hits = [t for t in _osint_backup_hits
                              if now - t < OSINT_BACKUP_WINDOW]
        if len(_osint_backup_hits) >= OSINT_BACKUP_MAX:
            return 429, {"ok": False, "error": "too many backups, wait a bit"}
        _osint_backup_hits.append(now)
    stamp = filename[len("rishu-osint-backup-"):-len(".enc.json")]
    caption = ("🔐 Rishu OSINT — Encrypted Database Backup\n"
               "🌐 Website: https://rishu-osint-production-8a61757e.up.railway.app\n"
               "🗓️ Date (IST): %s-%s-%s %s:%s\n"
               "Users, wallet, lookups, settings aur connected APIs ismein "
               "encrypted hain. Restore: website ke Admin panel → Backup & "
               "Restore → ye file upload karo." % (
                   stamp[0:4], stamp[4:6], stamp[6:8], stamp[9:11], stamp[11:13]))
    if storage_channel_id() and users_count != 0 \
            and (channel_fn is not None or send_fn is None):
        # Storage channel mode: pin + index wahi hoga, DM pin fallback
        # ke roop mein chhua nahi jayega.
        try:
            sent = (channel_fn or (lambda fn, c, cap:
                    _send_backup_to_channel("osint", OTP_BOT, fn, c, cap)))(
                        filename, content,
                        caption + "\n\U0001F4CC Private storage channel "
                        "mein hai \u2014 pin mat hatana.")
        except Exception as err:
            print("osint backup channel send failed err=%s"
                  % type(err).__name__, flush=True)
            return 502, {"ok": False, "error": "telegram send failed"}
        return 200, {"ok": True, "message_id": sent.get("message_id"),
                     "pinned": sent.get("pinned") is True,
                     "destination": sent.get("destination", "channel")}
    try:
        result = (send_fn or (lambda fn, c, cap: send_document(
            OTP_BOT, fn, c, cap)))(filename, content, caption)
    except Exception as err:
        print("osint backup send failed err=%s" % type(err).__name__, flush=True)
        return 502, {"ok": False, "error": "telegram send failed"}
    print("osint backup sent bytes=%d" % len(content), flush=True)
    # Auto-restore ke liye latest achha backup Roy ke DM mein PIN kar do:
    # pin Telegram par rehta hai (Railway/Render dono ke bahar), isliye
    # database khali ho jaye to website relay se secret ke saath pinned
    # file wapas le sakti hai. Khali DB wala backup (users=0) pin nahi
    # hota, taaki achha backup usse dab na jaye. Pin fail ho to bhi
    # backup gaya hua hai, sirf auto-restore purane pin par rahega.
    message_id = (result or {}).get("message_id")
    pinned = False
    if message_id and users_count != 0:
        try:
            (pin_fn or (lambda mid: telegram_call(OTP_BOT, "pinChatMessage", {
                "chat_id": ROY_CHAT_ID, "message_id": mid,
                "disable_notification": True})))(message_id)
            pinned = True
        except Exception as err:
            print("osint backup pin failed err=%s" % type(err).__name__,
                  flush=True)
    return 200, {"ok": True, "message_id": message_id, "pinned": pinned,
                 "destination": "dm"}


OSINT_LATEST_MAX = 10            # ek ghante mein itni baar latest manga ja sakta hai
_osint_latest_hits = []


def _fetch_pinned_backup():
    """Roy ke DM mein pinned backup file Telegram se wapas lao.
    Wapas (filename, content_bytes) ya None. Token/content log nahi hota."""
    chat = telegram_call(OTP_BOT, "getChat",
                         {"chat_id": ROY_CHAT_ID}).get("result") or {}
    doc = ((chat.get("pinned_message") or {}).get("document") or {})
    filename = str(doc.get("file_name", ""))
    file_id = doc.get("file_id")
    if not file_id or not _BACKUP_NAME_RE.match(filename):
        return None
    info = telegram_call(OTP_BOT, "getFile",
                         {"file_id": file_id}).get("result") or {}
    file_path = str(info.get("file_path", ""))
    if not file_path or ".." in file_path:
        return None
    token = bot_token(OTP_BOT)
    req = urllib.request.Request(
        "https://api.telegram.org/file/bot%s/%s" % (token, file_path))
    with urllib.request.urlopen(req, timeout=120) as resp:
        content = resp.read(OSINT_BACKUP_MAX_BYTES + 1)
    if not content or len(content) > OSINT_BACKUP_MAX_BYTES:
        return None
    return filename, content


def _fetch_osint_backup_latest():
    """Pehle storage channel index, na mile to purana DM pin (fallback).
    Wapas (filename, content, source) ya None."""
    try:
        found = _fetch_channel_backup("osint", OTP_BOT, _BACKUP_NAME_RE,
                                      OSINT_BACKUP_MAX_BYTES)
    except Exception as err:
        print("osint backup channel fetch failed err=%s, DM fallback"
              % type(err).__name__, flush=True)
        found = None
    if found:
        return found[0], found[1], "channel"
    found = _fetch_pinned_backup()
    if found:
        return found[0], found[1], "dm"
    return None


def handle_osint_backup_latest(header_secret, fetch_fn=None, now=None):
    """GET /osint/backup/latest ka core: sirf sahi secret par pinned
    encrypted backup wapas. Website DB khali hone par auto-restore ke
    liye ye mangti hai; decrypt website par hi hota hai (key yahan nahi)."""
    global _osint_latest_hits
    now = time.time() if now is None else now
    expected = osint_otp_secret()
    if not expected:
        return 503, {"ok": False, "error": "backup relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    with _state_lock:
        _osint_latest_hits = [t for t in _osint_latest_hits
                              if now - t < OSINT_BACKUP_WINDOW]
        if len(_osint_latest_hits) >= OSINT_LATEST_MAX:
            return 429, {"ok": False, "error": "too many requests, wait a bit"}
        _osint_latest_hits.append(now)
    try:
        found = (fetch_fn or _fetch_osint_backup_latest)()
    except Exception as err:
        print("osint backup latest failed err=%s" % type(err).__name__,
              flush=True)
        return 502, {"ok": False, "error": "telegram fetch failed"}
    if not found:
        return 404, {"ok": False, "error": "no pinned backup yet"}
    filename, content = found[0], found[1]
    source = found[2] if len(found) > 2 else "dm"
    print("osint backup latest served source=%s bytes=%d"
          % (source, len(content)), flush=True)
    return 200, {"ok": True, "filename": filename, "source": source,
                 "content_b64": base64.b64encode(content).decode()}


# ---------- OTT MARKET store encrypted backup (inbound, secret-protected) ----------
# Store har badlav ke baad encrypted db backup yahan bhejta hai; hum use
# order bot (@Ottmarketorderbot) se Roy ke private storage channel
# (STORAGE_CHANNEL_ID) mein bhej kar PIN + index update karte hain,
# purana channel backup delete ho jata hai. Channel set na ho to purana
# order-bot DM pin wala tareeka. DM wala purana pin fallback ke roop
# mein chhua nahi jata. Content yahan decrypt nahi hota (key store env
# SESSION_SECRET se banti hai) aur log nahi hota. Caller chat_id/caption
# nahi chun sakta: destination/caption fixed, filename pattern bandha hai.
STORE_BACKUP_MAX = 120           # ek ghante mein zyada se zyada itne backup
STORE_BACKUP_WINDOW = 3600
STORE_BACKUP_MAX_BYTES = 15 * 1024 * 1024
_store_backup_hits = []          # timestamps, sirf memory mein


def _pinned_store_backup():
    """Order-bot DM ka pinned store backup: (message_id, filename) ya
    (None, ''). Pinned message kuch aur ho to khali wapas."""
    chat = telegram_call(ORDER_BOT, "getChat",
                         {"chat_id": ROY_CHAT_ID}).get("result") or {}
    pinned = chat.get("pinned_message") or {}
    doc = pinned.get("document") or {}
    filename = str(doc.get("file_name", ""))
    if not _STORE_BACKUP_NAME_RE.match(filename):
        return None, ""
    return pinned.get("message_id"), filename


def handle_store_backup(header_secret, raw_body, send_fn=None, now=None,
                        pin_fn=None, delete_fn=None, pinned_fn=None,
                        channel_fn=None):
    """POST /store/backup ka core. Wapas (http_code, dict)."""
    global _store_backup_hits
    now = time.time() if now is None else now
    expected = relay_secret()
    if not expected:
        return 503, {"ok": False, "error": "backup relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    try:
        payload = json.loads(raw_body or b"{}")
        filename = str(payload.get("filename", ""))
        content = base64.b64decode(str(payload.get("content_b64", "")),
                                   validate=True)
        counts = payload.get("counts") or {}
        if not isinstance(counts, dict):
            counts = {}
        meaningful = payload.get("meaningful") is True
    except Exception:
        return 400, {"ok": False, "error": "bad backup payload"}
    if not _STORE_BACKUP_NAME_RE.match(filename):
        return 400, {"ok": False, "error": "bad backup filename"}
    if not content or len(content) > STORE_BACKUP_MAX_BYTES:
        return 400, {"ok": False, "error": "backup size not allowed"}
    if not meaningful:
        # Seed/khali db ka backup pin nahi hoga — achha backup safe rahe.
        return 400, {"ok": False, "error": "empty backup not accepted"}
    with _state_lock:
        _store_backup_hits = [t for t in _store_backup_hits
                              if now - t < STORE_BACKUP_WINDOW]
        if len(_store_backup_hits) >= STORE_BACKUP_MAX:
            return 429, {"ok": False, "error": "too many backups, wait a bit"}
        _store_backup_hits.append(now)
    stamp = filename[len("ott-market-backup-"):-len(".enc.json")]
    def _count(key):
        try:
            return max(0, int(counts.get(key) or 0))
        except Exception:
            return 0
    caption = ("🔐 OTT MARKET — Encrypted Store Backup\n"
               "🗓️ Date (IST): %s-%s-%s %s:%s\n"
               "📦 Products: %d · Orders: %d · Customers: %d · Promos: %d\n"
               "Settings, orders, customers aur stock ismein encrypted "
               "hain. Ye file PIN hai — pin mat hatana. Website update/"
               "redeploy ho to data isi se apne aap wapas aa jata hai."
               % (stamp[0:4], stamp[4:6], stamp[6:8], stamp[9:11],
                  stamp[11:13], _count("products"), _count("orders"),
                  _count("customers"), _count("promos")))
    if storage_channel_id() and (channel_fn is not None or send_fn is None):
        # Storage channel mode: pin + index + purana channel backup
        # delete wahi hoga; DM pin fallback chhua nahi jayega.
        try:
            sent = (channel_fn or (lambda fn, c, cap:
                    _send_backup_to_channel("store", ORDER_BOT, fn, c, cap)))(
                        filename, content, caption)
        except Exception as err:
            print("store backup channel send failed err=%s"
                  % type(err).__name__, flush=True)
            return 502, {"ok": False, "error": "telegram send failed"}
        return 200, {"ok": True, "message_id": sent.get("message_id"),
                     "pinned": sent.get("pinned") is True,
                     "destination": sent.get("destination", "channel")}
    # Purana pinned backup yaad rakho: naya pin lagte hi use delete kar
    # denge taaki DM mein backup files ka dher na lage.
    old_message_id = None
    try:
        old_message_id, _ = (pinned_fn or _pinned_store_backup)()
    except Exception as err:
        print("store backup pinned check failed err=%s" % type(err).__name__,
              flush=True)
    try:
        result = (send_fn or (lambda fn, c, cap: send_document(
            ORDER_BOT, fn, c, cap)))(filename, content, caption)
    except Exception as err:
        print("store backup send failed err=%s" % type(err).__name__,
              flush=True)
        return 502, {"ok": False, "error": "telegram send failed"}
    print("store backup sent bytes=%d" % len(content), flush=True)
    message_id = (result or {}).get("message_id")
    pinned = False
    if message_id:
        try:
            (pin_fn or (lambda mid: telegram_call(ORDER_BOT, "pinChatMessage", {
                "chat_id": ROY_CHAT_ID, "message_id": mid,
                "disable_notification": True})))(message_id)
            pinned = True
        except Exception as err:
            print("store backup pin failed err=%s" % type(err).__name__,
                  flush=True)
    if pinned and old_message_id and old_message_id != message_id:
        try:
            (delete_fn or (lambda mid: telegram_call(ORDER_BOT, "deleteMessage", {
                "chat_id": ROY_CHAT_ID, "message_id": mid})))(old_message_id)
        except Exception as err:
            print("store backup old delete failed err=%s"
                  % type(err).__name__, flush=True)
    return 200, {"ok": True, "message_id": message_id, "pinned": pinned,
                 "destination": "dm"}


STORE_LATEST_MAX = 20            # ek ghante mein itni baar latest manga ja sakta hai
_store_latest_hits = []


def _fetch_pinned_store_backup():
    """Roy ke order-bot DM mein pinned store backup Telegram se wapas lao.
    Wapas (filename, content_bytes) ya None. Token/content log nahi hota."""
    chat = telegram_call(ORDER_BOT, "getChat",
                         {"chat_id": ROY_CHAT_ID}).get("result") or {}
    doc = ((chat.get("pinned_message") or {}).get("document") or {})
    filename = str(doc.get("file_name", ""))
    file_id = doc.get("file_id")
    if not file_id or not _STORE_BACKUP_NAME_RE.match(filename):
        return None
    info = telegram_call(ORDER_BOT, "getFile",
                         {"file_id": file_id}).get("result") or {}
    file_path = str(info.get("file_path", ""))
    if not file_path or ".." in file_path:
        return None
    token = bot_token(ORDER_BOT)
    req = urllib.request.Request(
        "https://api.telegram.org/file/bot%s/%s" % (token, file_path))
    with urllib.request.urlopen(req, timeout=120) as resp:
        content = resp.read(STORE_BACKUP_MAX_BYTES + 1)
    if not content or len(content) > STORE_BACKUP_MAX_BYTES:
        return None
    return filename, content


def _fetch_store_backup_latest():
    """Pehle storage channel index, na mile to purana DM pin (fallback).
    Wapas (filename, content, source) ya None."""
    try:
        found = _fetch_channel_backup("store", ORDER_BOT,
                                      _STORE_BACKUP_NAME_RE,
                                      STORE_BACKUP_MAX_BYTES)
    except Exception as err:
        print("store backup channel fetch failed err=%s, DM fallback"
              % type(err).__name__, flush=True)
        found = None
    if found:
        return found[0], found[1], "channel"
    found = _fetch_pinned_store_backup()
    if found:
        return found[0], found[1], "dm"
    return None


def handle_store_backup_latest(header_secret, fetch_fn=None, now=None):
    """GET /store/backup/latest ka core: sirf sahi relay secret par pinned
    encrypted backup wapas. Store redeploy ke baad seed db mile to isi se
    auto-restore karta hai; decrypt store par hi hota hai (key yahan nahi)."""
    global _store_latest_hits
    now = time.time() if now is None else now
    expected = relay_secret()
    if not expected:
        return 503, {"ok": False, "error": "backup relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    with _state_lock:
        _store_latest_hits = [t for t in _store_latest_hits
                              if now - t < STORE_BACKUP_WINDOW]
        if len(_store_latest_hits) >= STORE_LATEST_MAX:
            return 429, {"ok": False, "error": "too many requests, wait a bit"}
        _store_latest_hits.append(now)
    try:
        found = (fetch_fn or _fetch_store_backup_latest)()
    except Exception as err:
        print("store backup latest failed err=%s" % type(err).__name__,
              flush=True)
        return 502, {"ok": False, "error": "telegram fetch failed"}
    if not found:
        return 404, {"ok": False, "error": "no pinned backup yet"}
    filename, content = found[0], found[1]
    source = found[2] if len(found) > 2 else "dm"
    print("store backup latest served source=%s bytes=%d"
          % (source, len(content)), flush=True)
    return 200, {"ok": True, "filename": filename, "source": source,
                 "content_b64": base64.b64encode(content).decode()}


# ---------- OTT MARKET UPI payment bill Approve/Reject (order bot) ----------
# Customer website par UPI scanner se pay karke UTR submit kare to store
# bill Approve/Reject button ke saath bhejta hai. Button dabne par decision
# relay secret se store ko wapas jata hai; store pending check ke saath ek
# hi baar PAID mark karta hai, double-approve nahi hota.
def store_pay_decide(order_id, decision):
    return admin_api(relay_secret(), "POST",
                     "/api/admin/relay/payment-decide",
                     {"orderId": order_id, "decision": decision})


def handle_store_pay_callback(update, decide_fn=None, answer_fn=None,
                              edit_fn=None):
    """UPI bill button handler. Sirf Roy (private chat) ka button chalta
    hai. Callback hamara na ho to False, taaki OSINT handler try ho sake."""
    callback = update.get("callback_query") or {}
    match = _STORE_PAY_CALLBACK_RE.match(str(callback.get("data") or ""))
    if not match:
        return False
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    from_id = (callback.get("from") or {}).get("id")
    if chat_id != ROY_CHAT_ID or from_id != ROY_CHAT_ID:
        return True  # hamara callback hai, lekin ajnabi ka hai — chup raho
    decision, order_id = match.group(1), match.group(2)
    callback_id = callback.get("id")
    message_id = message.get("message_id")

    def answer(text):
        if not callback_id:
            return
        try:
            (answer_fn or (lambda cid, t: telegram_call(
                ORDER_BOT, "answerCallbackQuery",
                {"callback_query_id": cid, "text": t})))(callback_id, text)
        except Exception:
            pass

    try:
        result = (decide_fn or store_pay_decide)(order_id, decision)
    except AdminApiError as err:
        # Order na mile ya payment pending na ho to saaf batao, button hatao
        answer(str(err)[:120] or "Server ne mana kiya")
        note = "⚠️ %s" % (str(err)[:160] or "Payment decide nahi hua.")
        result = None
    except Exception as err:
        print("store pay decide failed err=%s" % type(err).__name__,
              flush=True)
        answer("Server se baat nahi hui, dobara dabao")
        return True  # button rehte hain, Roy dobara daba sakta hai
    if result is not None:
        if result.get("already"):
            note = ("ℹ️ Ye payment pehle hi %s ho chuka hai — dobara kuch "
                    "nahi badla." % ("approve" if result.get("status") == "approved" else "reject"))
            answer("Pehle hi decide ho chuka hai")
        elif result.get("status") == "approved":
            note = ("✅ Approved — order %s PAID mark ho gaya (₹%s, %s). "
                    "Customer ke account mein record update ho gaya, ab "
                    "delivery karo." % (order_id, result.get("amount", ""),
                                        result.get("customer", "")))
            answer("Approved, order PAID ho gaya")
        else:
            note = ("❌ Rejected — order %s ka payment reject kar diya. "
                    "Customer ko sahi UTR ke saath dobara submit karna hoga."
                    % order_id)
            answer("Rejected")
    if message_id:
        new_text = ((message.get("text") or "🧾 UPI Payment Bill — OTT MARKET")
                    + "\n━━━━━━━━━━━━━━\n" + note)
        try:
            (edit_fn or (lambda mid, t: telegram_call(
                ORDER_BOT, "editMessageText",
                {"chat_id": ROY_CHAT_ID, "message_id": mid, "text": t,
                 "reply_markup": {"inline_keyboard": []}})))(message_id, new_text)
        except Exception as err:
            print("store pay bill edit failed err=%s" % type(err).__name__,
                  flush=True)
            try:
                send_telegram(ORDER_BOT, note, reply_to=message_id)
            except Exception:
                pass
    print("store pay decided order=%s status=%s" % (order_id, decision),
          flush=True)
    return True


# ---------- Rishu OSINT wallet top-up bill (order bot) ----------
# Website par user UPI top-up (amount + UTR) submit kare to website yahan
# structured data bhejti hai; hum OTT MARKET bill jaisa message
# @Ottmarketorderbot se sirf Roy ke private DM mein Approve/Reject button
# ke saath bhejte hain — kisi channel/group/customer ko kabhi nahi, aur
# Roy ka personal username customer ko isse kabhi nahi dikhta. Caller
# chat_id/text nahi chun sakta: destination aur format yahin fixed hai.
# Button dabne par decision secret ke saath website ko wapas jata hai;
# website pending check ke saath ek hi baar credit karti hai, isliye
# admin panel + button dono se approve ho jaye tab bhi double credit nahi.
OSINT_TOPUP_MAX = 30             # ek ghante mein zyada se zyada itne bill
OSINT_TOPUP_WINDOW = 3600
_osint_topup_hits = []           # timestamps, sirf memory mein
_TOPUP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")
_TOPUP_CALLBACK_RE = re.compile(
    r"^osint_topup:(approved|rejected):([A-Za-z0-9_-]{4,32})$")
_shared_state = None             # main() poll threads wala state yahan deta hai


def osint_url():
    return ((os.environ.get("OSINT_URL") or
             "https://rishu-osint-production-8a61757e.up.railway.app")
            .strip().rstrip("/"))


def _clean_field(value, limit):
    """Bill ki ek line mein jane wala field: newline hatao taaki koi
    nakli bill line na bana sake, lambai bandho."""
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _fmt_rupees(paise):
    paise = int(paise)
    return "₹%d" % (paise // 100) if paise % 100 == 0 else "₹%.2f" % (paise / 100)


def format_osint_topup_bill(payload):
    """Payload sahi ho to (topup_id, bill_text), warna None."""
    if not isinstance(payload, dict):
        return None
    topup_id = str(payload.get("id", ""))
    amount = payload.get("amount_paise")
    utr = _clean_field(payload.get("utr"), 40)
    user_id = _clean_field(payload.get("user_id"), 80)
    if (not _TOPUP_ID_RE.match(topup_id)
            or not isinstance(amount, int) or isinstance(amount, bool)
            or not 1 <= amount <= 10000000
            or len(utr) < 6 or not user_id):
        return None
    lines = [
        "🧾 Rishu OSINT — Wallet Top-up Bill",
        "━━━━━━━━━━━━━━",
        "Website: Rishu OSINT",
        "Top-up ID: %s" % topup_id,
        "Naam: %s" % (_clean_field(payload.get("name"), 60) or "-"),
        "User ID / Email: %s" % user_id,
        "━━━━━━━━━━━━━━",
        "Amount: %s" % _fmt_rupees(amount),
        "UTR: %s" % utr,
    ]
    note = _clean_field(payload.get("note"), 120)
    if note:
        lines.append("Note: %s" % note)
    lines += [
        "Payment: UPI (UTR submit hua hai, verify karo)",
        "Time: %s" % (_clean_field(payload.get("time_ist"), 40) or "-"),
        "━━━━━━━━━━━━━━",
        "UPI app/bank mein UTR check karke neeche Approve ya Reject dabao. "
        "Approve par user ke wallet mein paisa turant jud jayega.",
    ]
    return topup_id, "\n".join(lines)


def handle_osint_topup_bill(header_secret, raw_body, send_fn=None, now=None,
                            state=None, save_path=BILL_MAP_FILE):
    """POST /osint/topup-bill ka core. Wapas (http_code, dict).
    Bill sirf Roy ke DM mein order bot se jata hai; top-up id se dedupe,
    taaki website dobara bheje to duplicate bill na jaye."""
    global _osint_topup_hits
    now = time.time() if now is None else now
    expected = osint_otp_secret()
    if not expected:
        return 503, {"ok": False, "error": "topup bill relay not configured"}
    if not hmac.compare_digest(str(header_secret or ""), expected):
        return 401, {"ok": False, "error": "unauthorized"}
    try:
        payload = json.loads(raw_body or b"{}")
    except Exception:
        payload = None
    formatted = format_osint_topup_bill(payload)
    if not formatted:
        return 400, {"ok": False, "error": "bad topup payload"}
    topup_id, text = formatted
    if state is None:
        state = _shared_state if _shared_state is not None else load_state(save_path)
    buttons = [[
        {"text": "✅ Approve", "callback_data": "osint_topup:approved:" + topup_id},
        {"text": "❌ Reject", "callback_data": "osint_topup:rejected:" + topup_id},
    ]]
    with _state_lock:
        state.setdefault("sent_osint_topups", {})
        if topup_id in state["sent_osint_topups"]:
            return 200, {"ok": True, "duplicate": True}
        _osint_topup_hits = [t for t in _osint_topup_hits
                             if now - t < OSINT_TOPUP_WINDOW]
        if len(_osint_topup_hits) >= OSINT_TOPUP_MAX:
            return 429, {"ok": False, "error": "too many topup bills, wait a bit"}
        _osint_topup_hits.append(now)
        try:
            result = (send_fn or (lambda t, b: send_telegram(
                ORDER_BOT, t, buttons=b)))(text, buttons)
        except Exception as err:
            print("osint topup bill send failed err=%s" % type(err).__name__,
                  flush=True)
            return 502, {"ok": False, "error": "telegram send failed"}
        # Dedupe pehle disk par pakka karo, phir website ko ok bolo
        state["sent_osint_topups"][topup_id] = {
            "created_at": now,
            "message_id": (result or {}).get("message_id")
            if isinstance(result, dict) else None}
        save_state(state, save_path)
    print("osint topup bill sent id=%s" % topup_id, flush=True)
    return 200, {"ok": True}


def osint_topup_decide(topup_id, decision):
    """Decision website ko secret ke saath wapas bhejo, parsed JSON lo.
    Website pending check se ek hi baar credit karti hai (idempotent)."""
    req = urllib.request.Request(
        osint_url() + "/relay/topup-decide",
        data=json.dumps({"id": topup_id, "decision": decision}).encode(),
        headers={"Content-Type": "application/json",
                 "x-osint-otp-secret": osint_otp_secret()},
        method="POST")
    with urllib.request.urlopen(req, timeout=65) as resp:
        return json.loads(resp.read().decode())


def handle_osint_topup_callback(update, decide_fn=None, answer_fn=None,
                               edit_fn=None):
    """Order bot par Approve/Reject button dabne ka handler.
    Sirf Roy (private chat) ka button chalta hai; baaki sab ignore.
    Decision ke baad bill message update ho jata hai aur button hat
    jate hain. Website se baat na ho to button rehte hain, dobara dabao."""
    callback = update.get("callback_query") or {}
    match = _TOPUP_CALLBACK_RE.match(str(callback.get("data") or ""))
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    from_id = (callback.get("from") or {}).get("id")
    if not match or chat_id != ROY_CHAT_ID or from_id != ROY_CHAT_ID:
        return False
    decision, topup_id = match.group(1), match.group(2)
    callback_id = callback.get("id")
    message_id = message.get("message_id")

    def answer(text):
        if not callback_id:
            return
        try:
            (answer_fn or (lambda cid, t: telegram_call(
                ORDER_BOT, "answerCallbackQuery",
                {"callback_query_id": cid, "text": t})))(callback_id, text)
        except Exception:
            pass

    try:
        result = (decide_fn or osint_topup_decide)(topup_id, decision)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            answer("Request nahi mili")
            result = {"ok": False, "not_found": True}
        else:
            print("osint topup decide failed HTTPError %s" % err.code, flush=True)
            answer("Server se baat nahi hui, dobara dabao")
            return False
    except Exception as err:
        print("osint topup decide failed err=%s" % type(err).__name__, flush=True)
        answer("Server se baat nahi hui, dobara dabao")
        return False
    if not result.get("ok"):
        if result.get("not_found"):
            note = "⚠️ Ye top-up request website par nahi mili. Kuch credit nahi hua."
        else:
            answer("Server ne mana kiya, dobara dabao")
            return False
    elif result.get("already"):
        if result.get("status") == "approved":
            note = ("ℹ️ Ye top-up pehle hi approve ho chuka hai — "
                    "dobara credit nahi hua.")
        else:
            note = ("ℹ️ Ye top-up pehle hi reject ho chuka hai — "
                    "koi credit nahi hua.")
        answer("Pehle hi decide ho chuka hai")
    elif result.get("status") == "approved":
        note = ("✅ Approved — %s wallet mein jud gaya (%s). Naya balance: %s"
                % (result.get("amount", ""), result.get("user", ""),
                   result.get("balance") or "-"))
        answer("Approved, wallet credit ho gaya")
    else:
        note = ("❌ Rejected — %s ka top-up reject kar diya (%s). "
                "Koi credit nahi hua."
                % (result.get("amount", ""), result.get("user", "")))
        answer("Rejected")
    if message_id:
        new_text = ((message.get("text") or "🧾 Rishu OSINT — Wallet Top-up Bill")
                    + "\n━━━━━━━━━━━━━━\n" + note)
        try:
            (edit_fn or (lambda mid, t: telegram_call(
                ORDER_BOT, "editMessageText",
                {"chat_id": ROY_CHAT_ID, "message_id": mid, "text": t,
                 "reply_markup": {"inline_keyboard": []}})))(message_id, new_text)
        except Exception as err:
            # Edit fail ho to alag message bhej do, taaki Roy ko pata chale
            print("osint topup bill edit failed err=%s" % type(err).__name__,
                  flush=True)
            try:
                send_telegram(ORDER_BOT, note, reply_to=message_id)
            except Exception:
                pass
    print("osint topup decided id=%s status=%s already=%s"
          % (topup_id, result.get("status"), bool(result.get("already"))),
          flush=True)
    return True


class _HealthHandler(BaseHTTPRequestHandler):
    """Render health check / cron-job.org ping ke liye chhota sa jawab.
    Koi secret, state ya customer data kabhi nahi dikhata.
    POST routes: /osint/admin-otp, /osint/backup, /osint/topup-bill aur
    /store/backup. GET: /osint/backup/latest, /store/backup/latest."""

    def _reply(self, code, body, ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        route = self.path.split("?")[0]
        if route in ("/", "/healthz"):
            self._reply(200, b"ok")
        elif route == "/osint/backup/latest":
            code, obj = handle_osint_backup_latest(
                self.headers.get("x-osint-otp-secret"))
            self._reply(code, json.dumps(obj).encode(), "application/json")
        elif route == "/store/backup/latest":
            code, obj = handle_store_backup_latest(
                self.headers.get("x-otp-relay-secret"))
            self._reply(code, json.dumps(obj).encode(), "application/json")
        else:
            self._reply(404, b"")

    def do_POST(self):
        route = self.path.split("?")[0]
        if route not in ("/osint/admin-otp", "/osint/backup",
                         "/osint/topup-bill", "/store/backup"):
            return self._reply(404, b"")
        limit = (22 * 1024 * 1024
                 if route in ("/osint/backup", "/store/backup") else 8192)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > limit:
            return self._reply(413, b'{"ok": false, "error": "too large"}',
                               "application/json")
        raw = self.rfile.read(length) if length > 0 else b""
        handler = {"/osint/admin-otp": handle_osint_otp,
                   "/osint/backup": handle_osint_backup,
                   "/osint/topup-bill": handle_osint_topup_bill,
                   "/store/backup": handle_store_backup}[route]
        secret_header = ("x-otp-relay-secret" if route == "/store/backup"
                         else "x-osint-otp-secret")
        code, obj = handler(self.headers.get(secret_header), raw)
        self._reply(code, json.dumps(obj).encode(), "application/json")

    def log_message(self, *args):
        pass  # ping ke log se log bharna nahi hai


def start_health_server(port=None):
    if port is None:
        try:
            port = int(os.environ.get("PORT") or 10000)
        except ValueError:
            port = 10000
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print("health server listening port=%d" % port, flush=True)
    return server


def _run_loop(name, fn, interval):
    """Ek kaam apne thread mein baar-baar chalao. interval = do chakkar ke
    beech kam se kam samay (second); long-poll wale kaam ke liye 0, kyunki
    wait Telegram khud karata hai. Galti par 2 second ruk kar phir try,
    taaki server down ho to hammer na ho."""
    while True:
        started = time.time()
        failed = False
        try:
            fn()
        except RuntimeError as err:
            failed = True
            print("%s poll error:" % name, str(err)[:200], flush=True)
        except urllib.error.HTTPError as err:
            # Sirf status code log karo (401 = secret mismatch, 429 = rate
            # limit) — URL/secret kabhi nahi. Bina code ke wajah pata nahi chalti.
            failed = True
            print("%s poll error: HTTPError %s" % (name, err.code), flush=True)
        except Exception as err:
            failed = True
            print("%s poll error:" % name, type(err).__name__, flush=True)
        if failed:
            time.sleep(2)
        elif interval:
            time.sleep(max(0.1, interval - (time.time() - started)))


def main():
    missing = missing_env()
    if missing:
        # Sirf naam batao, value kabhi nahi. Render dashboard mein ye env
        # vars set kiye bina relay chalu nahi hoga (fail-closed).
        print("missing required env vars: %s" % ", ".join(missing), flush=True)
        return 1
    secret = relay_secret()
    try:
        poll_seconds = max(1, int(os.environ.get("POLL_SECONDS") or 2))
    except ValueError:
        poll_seconds = 2
    global _shared_state
    state = load_state()
    _shared_state = state  # top-up bill dedupe bhi isi state mein rahe
    start_health_server()
    print("ott relay started (fast threaded mode)", flush=True)
    # Speed fix: pehle sab kaam ek hi line mein hota tha — ek slow server
    # call OTP, bill aur admin command sab ko rokti thi. Ab har kaam alag
    # thread mein hai: OTP har poll_seconds mein, bill har 2 second mein,
    # admin/order bot long-poll par (message aate hi turant).
    jobs = [
        ("otp", lambda: poll_otp_once(secret, state), poll_seconds),
        ("notify", lambda: poll_notify_once(secret, state), max(2, poll_seconds)),
        ("admin bot", lambda: poll_admin_updates_once(state, secret, long_poll=25), 0),
        ("bot updates", lambda: poll_bot_updates_once(state, long_poll=25), 0),
    ]
    for name, fn, interval in jobs:
        threading.Thread(target=_run_loop, args=(name, fn, interval),
                         name=name, daemon=True).start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
