#!/usr/bin/env python3
"""Stub tests for Render relay. Koi asal Telegram/store call nahi hota:
telegram_call, fetch_pending aur ack_pending nakli (stub) hain.
Chalao: python3 test_relay.py
"""
import json
import os
import sys
import tempfile
import urllib.request

os.environ.setdefault("STORE_URL", "https://example.invalid")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name)


# ---- Nakli Telegram ----
sent = []          # (bot, chat_id, text, buttons)
_next_mid = [100]


def fake_telegram_call(bot, method, params):
    if method == "sendMessage":
        _next_mid[0] += 1
        sent.append((bot, params.get("chat_id"), params.get("text", ""),
                     params.get("reply_markup")))
        return {"ok": True, "result": {"message_id": _next_mid[0],
                                       "chat": {"id": params.get("chat_id")}}}
    if method == "getUpdates":
        return {"ok": True, "result": []}
    raise AssertionError(method)


relay.telegram_call = fake_telegram_call

acks = []
relay.ack_pending = lambda secret, path, ids, timeout=30: acks.append((path, list(ids)))

tmp = tempfile.mkdtemp()
state_path = os.path.join(tmp, "relay-state.json")

# ---- 1. Env validation (fail-closed, value kabhi nahi) ----
for name in relay.REQUIRED_ENV:
    os.environ.pop(name, None)
check("missing_env sab naam deta hai",
      set(relay.missing_env()) == set(relay.REQUIRED_ENV))
check("main bina env ke band (return 1)", relay.main() == 1)
os.environ.update({
    "OTP_BOT_TOKEN": "111:FAKE-OTP", "ORDER_BOT_TOKEN": "222:FAKE-ORDER",
    "ADMIN_OTP_RELAY_SECRET": "fake-secret", "STORE_URL": "https://example.invalid/",
})
check("env set hone par missing khali", relay.missing_env() == [])
check("store_url trailing slash hatata hai",
      relay.store_url() == "https://example.invalid")
check("token bot ke hisaab se", relay.bot_token(relay.OTP_BOT) == "111:FAKE-OTP"
      and relay.bot_token(relay.ORDER_BOT) == "222:FAKE-ORDER")

# ---- 2. telegram_call asal URL/env token use karta hai (urlopen stub) ----
real_telegram_call = relay.__dict__["telegram_call"]
# upar stub laga hai; asal function module se dobara lo
import importlib
spec = importlib.util.spec_from_file_location(
    "relay_real", os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.py"))
relay_real = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay_real)
captured = {}


class FakeResp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps({"ok": True, "result": {"message_id": 1}}).encode()


def fake_urlopen(req, timeout=30):
    captured["url"] = req.full_url
    captured["body"] = json.loads(req.data.decode())
    return FakeResp()


_real_urlopen = urllib.request.urlopen
relay_real.urllib.request.urlopen = fake_urlopen
relay_real.telegram_call(relay_real.ORDER_BOT, "sendMessage",
                         {"chat_id": 5, "text": "hi"})
urllib.request.urlopen = _real_urlopen
check("telegram_call order bot token wala URL",
      captured["url"] == "https://api.telegram.org/bot222:FAKE-ORDER/sendMessage")
check("telegram_call JSON body", captured["body"] == {"chat_id": 5, "text": "hi"})
os.environ.pop("OTP_BOT_TOKEN")
try:
    relay_real.telegram_call(relay_real.OTP_BOT, "sendMessage", {})
    check("token missing par error", False)
except RuntimeError as err:
    check("token missing par error, value leak nahi",
          "OTP_BOT_TOKEN" in str(err) and "FAKE" not in str(err))
os.environ["OTP_BOT_TOKEN"] = "111:FAKE-OTP"

# ---- 3. OTP delivery + ack + dedupe ----
state = relay.empty_state()
relay.fetch_pending = lambda secret, path, timeout: {
    "pending": [{"challengeId": "ch1", "otp": "123456"}]}
sent.clear(); acks.clear()
relay.poll_otp_once("fake-secret", state, state_path)
check("OTP Roy ko OTP bot se gaya",
      len(sent) == 1 and sent[0][0] == relay.OTP_BOT
      and sent[0][1] == relay.ROY_CHAT_ID and "123456" in sent[0][2])
_kb = (sent[0][3] or {}).get("inline_keyboard") or [[]]
check("OTP ke saath Haan/Nahi button gaye",
      [b["text"] for b in _kb[0]] == ["✅ Haan, main hu", "❌ Main nahi hu"]
      and _kb[0][0]["callback_data"].startswith("adm:y:")
      and _kb[0][1]["callback_data"].startswith("adm:n:"))
check("OTP ack gaya", acks == [("/api/admin/otp/ack", ["ch1"])])
sent.clear(); acks.clear()
relay.poll_otp_once("fake-secret", state, state_path)  # wahi entry dobara
check("OTP duplicate nahi gaya, sirf ack",
      sent == [] and acks == [("/api/admin/otp/ack", ["ch1"])])

# ---- 4. Order bill + WhatsApp button + mapping + ack ----
bill = {"id": "n1", "orderId": "OMTEST123456", "contact": "+919876543210",
        "telegramId": "@testcustomer",
        "text": "🧾 Naya Order\nOrder ID: OMTEST123456\nContact: +919876543210\nTelegram ID: @testcustomer"}
relay.fetch_pending = lambda secret, path, timeout: {"pending": [bill]}
sent.clear(); acks.clear()
relay.poll_notify_once("fake-secret", state, state_path)
check("bill Roy ko order bot se gaya",
      len(sent) == 1 and sent[0][0] == relay.ORDER_BOT
      and sent[0][1] == relay.ROY_CHAT_ID)
markup = sent[0][3] or {}
btn_url = markup["inline_keyboard"][0][0]["url"]
check("WhatsApp button wa.me par", btn_url.startswith("https://wa.me/919876543210?text="))
check("bill ack gaya", acks == [("/api/admin/notify/ack", ["n1"])])
bill_mid = [k for k, v in state["bills"].items()
            if v["orderId"] == "OMTEST123456"][0]
check("bill mapping save hui", bill_mid.isdigit())
check("bill mapping me telegram_id save",
      state["bills"][bill_mid].get("telegram_id") == "@testcustomer"
      and state["orders"]["OMTEST123456"].get("telegram_id") == "@testcustomer")
check("parse_bill_meta text se telegram id (purana server)",
      relay.parse_bill_meta({"text": "Order ID: OMOLD12345\nContact: +919876543210\nTelegram ID: @oldcustomer"})
      == ("OMOLD12345", "+919876543210", "@oldcustomer"))
check("admin /orders format me Telegram ID line",
      "Telegram ID: @testcustomer" in relay._format_orders([{
          "id": "OMTEST123456", "status": "Pending", "name": "Test",
          "contact": "+919876543210", "telegramId": "@testcustomer",
          "items": [{"name": "Prime", "qty": 1}], "total": 99,
          "payment": "UPI", "createdAt": "2026-12-31T00:00:00Z"}]))
sent.clear(); acks.clear()
relay.poll_notify_once("fake-secret", state, state_path)
check("bill duplicate nahi gaya, sirf ack",
      sent == [] and acks == [("/api/admin/notify/ack", ["n1"])])

# ---- 5. Anonymous relay chat ----
def send_fn(chat_id, text, reply_to=None):
    _next_mid[0] += 1
    sent.append(("order", chat_id, text, None))
    return {"message_id": _next_mid[0], "chat_id": chat_id}


# Customer /start se judta hai
sent.clear()
relay.handle_update({"message": {
    "message_id": 1, "chat": {"id": 555, "type": "private"},
    "from": {"id": 555}, "text": "/start order_OMTEST123456"}}, state, send_fn)
check("customer jud gaya",
      state["orders"]["OMTEST123456"]["customer_chat_id"] == 555)
check("customer ko welcome, Roy ki pehchan nahi",
      any(c == 555 and "Dhanyavaad! Aapka order mil gaya hai, delivery aur chat yahi hogi." in t
          for _, c, t, _ in sent)
      and all("7756901807" not in t for _, _, t, _ in sent))
# Dusra chat hijack nahi kar sakta
sent.clear()
relay.handle_update({"message": {
    "message_id": 2, "chat": {"id": 999, "type": "private"},
    "from": {"id": 999}, "text": "/start order_OMTEST123456"}}, state, send_fn)
check("hijack roka gaya",
      state["orders"]["OMTEST123456"]["customer_chat_id"] == 555)
# Roy bill par reply kare -> sirf customer ko
sent.clear()
relay.handle_update({"message": {
    "message_id": 3, "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "Delivery ho gayi",
    "reply_to_message": {"message_id": int(bill_mid)}}}, state, send_fn)
check("Roy ka jawab sirf customer ko",
      any(c == 555 and "Delivery ho gayi" in t for _, c, t, _ in sent))
# Ajnabi reply se customer ko kuch nahi
sent.clear()
relay.handle_update({"message": {
    "message_id": 4, "chat": {"id": 999, "type": "private"},
    "from": {"id": 999}, "text": "spam",
    "reply_to_message": {"message_id": int(bill_mid)}}}, state, send_fn)
check("ajnabi se customer ko kuch nahi",
      all(c != 555 for _, c, _, _ in sent))
# Customer message Roy ko forward, pehchan bina
sent.clear()
relay.handle_update({"message": {
    "message_id": 5, "chat": {"id": 555, "type": "private"},
    "from": {"id": 555, "username": "secretuser"}, "text": "Kab milega?"}},
    state, send_fn)
check("customer message Roy ko, naam/username ke saath sirf Roy ko",
      any(c == relay.ROY_CHAT_ID and "Kab milega?" in t and "@secretuser" in t
          for _, c, t, _ in sent)
      and all("secretuser" not in t for _, c, t, _ in sent if c != relay.ROY_CHAT_ID))


# ---- 5b. Bill se pehle /start + bina order /start: Roy ko turant notice ----
sent.clear()
relay.handle_update({"message": {
    "message_id": 10, "chat": {"id": 777, "type": "private"},
    "from": {"id": 777, "first_name": "Test", "username": "pendingcust"},
    "text": "/start order_OMPENDING999"}}, state, send_fn, now=100000.0)
check("pending customer ko welcome",
      any(c == 777 and "Dhanyavaad! Aapka order mil gaya hai" in t
          for _, c, t, _ in sent))
roy_notice = [t for _, c, t, _ in sent if c == relay.ROY_CHAT_ID]
check("pending par Roy ko turant notice naam/username ke saath",
      any("Customer jud gaya hai" in t and "OMPENDING999" in t
          and "@pendingcust" in t for t in roy_notice))
notice_mid = [k for k, v in state["forwards"].items()
              if v["orderId"] == "OMPENDING999"][-1]
sent.clear()
relay.handle_update({"message": {
    "message_id": 11, "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "Order mil gaya, delivery jald hogi",
    "reply_to_message": {"message_id": int(notice_mid)}}}, state, send_fn)
check("Roy pending notice par reply kare to customer ko gaya",
      any(c == 777 and "delivery jald hogi" in t for _, c, t, _ in sent))
sent.clear()
relay.handle_update({"message": {
    "message_id": 12, "chat": {"id": 777, "type": "private"},
    "from": {"id": 777, "username": "pendingcust"},
    "text": "Payment kar diya"}}, state, send_fn, now=100010.0)
check("pending customer ka message Roy ko relay",
      any(c == relay.ROY_CHAT_ID and "Payment kar diya" in t
          for _, c, t, _ in sent))

# Bina order ID ke /start
sent.clear()
relay.handle_update({"message": {
    "message_id": 13, "chat": {"id": 888, "type": "private"},
    "from": {"id": 888, "first_name": "Naya", "username": "nayacust"},
    "text": "/start"}}, state, send_fn, now=200000.0)
check("bina order welcome",
      any(c == 888 and "Dhanyavaad!" in t for _, c, t, _ in sent))
check("bina order Roy ko notice",
      any(c == relay.ROY_CHAT_ID and "Customer jud gaya hai" in t
          and "@nayacust" in t for _, c, t, _ in sent))
chat_notice_mid = [k for k, v in state["forwards"].items()
                   if v["orderId"] == "CHAT-888"][-1]
sent.clear()
relay.handle_update({"message": {
    "message_id": 14, "chat": {"id": 888, "type": "private"},
    "from": {"id": 888, "username": "nayacust"},
    "text": "Netflix ka price kya hai?"}}, state, send_fn, now=200010.0)
check("bina order customer message Roy ko relay",
      any(c == relay.ROY_CHAT_ID and "Netflix ka price" in t
          for _, c, t, _ in sent))
sent.clear()
relay.handle_update({"message": {
    "message_id": 15, "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "Price website par hai",
    "reply_to_message": {"message_id": int(chat_notice_mid)}}}, state, send_fn)
check("Roy bina-order notice par reply kare to customer ko, pehchan bina",
      any(c == 888 and "Price website par hai" in t for _, c, t, _ in sent)
      and all(str(relay.ROY_CHAT_ID) not in t for _, c, t, _ in sent if c == 888))

# ---- 6. Admin bot: Roy-only gate ----
admin_sent = []
api_calls = []


def admin_send(chat_id, text, reply_to=None, reply_markup=None):
    admin_sent.append((chat_id, text, reply_markup))
    return {"message_id": 1, "chat_id": chat_id}


def admin_api(method, path, body=None):
    api_calls.append((method, path, body))
    return {"products": [], "orders": []}


relay.handle_admin_update({"message": {
    "chat": {"id": 999, "type": "private"}, "from": {"id": 999},
    "text": "/stock"}}, admin_send, admin_api)
check("ajnabi admin command par chup", admin_sent == [] and api_calls == [])
relay.handle_admin_update({"message": {
    "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "/help"}}, admin_send, admin_api)
check("Roy ko /help mila",
      len(admin_sent) == 1 and "Admin Bot" in admin_sent[0][1])
admin_sent.clear()
relay.handle_admin_update({"message": {
    "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "/stock"}}, admin_send, admin_api)
check("Roy /stock chala", api_calls and api_calls[-1][1] == "/api/admin/relay/products")

# ---- 6b. Admin bot button menu (reply keyboard) ----
def roy_admin(text):
    admin_sent.clear(); api_calls.clear()
    relay.handle_admin_update({"message": {
        "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
        "from": {"id": relay.ROY_CHAT_ID}, "text": text}}, admin_send, admin_api)


expected_keyboard = {
    "keyboard": [
        [{"text": "📦 Stock"}, {"text": "🧾 Orders"}],
        [{"text": "📅 Aaj"}, {"text": "🖥️ Server"}],
        [{"text": "⏳ Pending"}, {"text": "❓ Help"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}
for cmd in ("/start", "/help", "/menu"):
    roy_admin(cmd)
    check("%s par button menu keyboard" % cmd,
          len(admin_sent) == 1 and admin_sent[0][2] == expected_keyboard)
check("help mein /menu likha hai", "/menu" in relay.ADMIN_HELP)
# Ajnabi ko menu/button par bhi kuch nahi (keyboard bhi nahi)
admin_sent.clear(); api_calls.clear()
for text in ("/menu", "📦 Stock"):
    relay.handle_admin_update({"message": {
        "chat": {"id": 999, "type": "private"}, "from": {"id": 999},
        "text": text}}, admin_send, admin_api)
check("ajnabi ko menu/keyboard nahi", admin_sent == [] and api_calls == [])
# Button label = uska command
for label, path in (("📦 Stock", "/api/admin/relay/products"),
                    ("🧾 Orders", "/api/admin/relay/orders?limit=10"),
                    ("📅 Aaj", "/api/admin/relay/overview"),
                    ("🖥️ Server", "/api/admin/relay/server")):
    roy_admin(label)
    check("button %s -> %s" % (label, path),
          len(admin_sent) == 1 and api_calls and api_calls[-1][1] == path)
roy_admin("⏳ Pending")  # /pending bina order id ke: pending list (khali stub)
check("button ⏳ Pending -> pending list",
      len(admin_sent) == 1 and "Koi pending order nahi" in admin_sent[0][1]
      and api_calls and api_calls[-1][1] == "/api/admin/relay/orders?limit=50")
# Pending list sirf Pending status wale dikhaye, baaki nahi
def pending_api(method, path, body=None):
    api_calls.append((method, path, body))
    if path.startswith("/api/admin/relay/orders"):
        return {"orders": [
            {"id": "OMPENDING1", "status": "Pending", "name": "A",
             "contact": "@a", "items": [{"name": "Netflix", "qty": 1}],
             "total": 149, "payment": "UPI", "createdAt": ""},
            {"id": "OMPAID2222", "status": "Paid", "name": "B",
             "contact": "@b", "items": [{"name": "Prime", "qty": 1}],
             "total": 99, "payment": "UPI", "createdAt": ""},
        ]}
    return {"order": {"id": "OMPENDING1"}, "previousStatus": "Paid"}
admin_sent.clear(); api_calls.clear()
relay.handle_admin_update({"message": {
    "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "/pending"}},
    admin_send, pending_api)
check("/pending list mein sirf pending order",
      len(admin_sent) == 1 and "OMPENDING1" in admin_sent[0][1]
      and "OMPAID2222" not in admin_sent[0][1]
      and "Pending Orders — 1" in admin_sent[0][1])
# /pending OMxxxx ab bhi status badalta hai
admin_sent.clear(); api_calls.clear()
relay.handle_admin_update({"message": {
    "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
    "from": {"id": relay.ROY_CHAT_ID}, "text": "/pending OMPENDING1"}},
    admin_send, pending_api)
check("/pending OMxxxx status badalta hai",
      api_calls and api_calls[-1][1] == "/api/admin/relay/order-status"
      and api_calls[-1][2] == {"orderId": "OMPENDING1", "status": "Pending"})
roy_admin("❓ Help")
check("button ❓ Help -> help + keyboard",
      len(admin_sent) == 1 and "Admin Bot" in admin_sent[0][1]
      and admin_sent[0][2] == expected_keyboard)
# send_telegram reply_markup seedha payload mein jata hai
sent.clear()
relay.send_telegram(relay.OTP_BOT, "menu", reply_markup=expected_keyboard)
check("send_telegram reply_markup payload", sent[-1][3] == expected_keyboard)

# ---- 6c. Admin API error par Roy ko jawab jaye, chuppi/NameError nahi ----
# Regression: AdminApiError ek baar poll_notify_once ke andar indent ho gaya
# tha, to store API error (jaise 401 wrong secret) par NameError aata tha aur
# Stock/Orders/Aaj/Server button par koi jawab nahi jata tha. Success wale
# stub tests ye pakad nahi paye, isliye error path yahan test hota hai.
import io
check("AdminApiError module level par hai",
      isinstance(getattr(relay, "AdminApiError", None), type))


def urlopen_401(req, timeout=70):
    raise urllib.error.HTTPError(
        req.full_url, 401, "Unauthorized", {},
        io.BytesIO(b'{"error": "Wrong relay secret."}'))


_real_urlopen2 = urllib.request.urlopen
urllib.request.urlopen = urlopen_401
try:
    relay.admin_api("fake-secret", "GET", "/api/admin/relay/products")
    check("admin_api 401 par AdminApiError", False)
except relay.AdminApiError as err:
    check("admin_api 401 par AdminApiError, server message ke saath",
          "Wrong relay secret" in str(err))
except BaseException as err:  # NameError yahan aaya to bug wapas aa gaya
    check("admin_api 401 par AdminApiError (mila %s)" % type(err).__name__, False)
finally:
    urllib.request.urlopen = _real_urlopen2

# fetch_pending 4xx par turant retry na kare (rate limit bachegi)
fetch_calls = [0]


def urlopen_401_count(req, timeout=70):
    fetch_calls[0] += 1
    return urlopen_401(req, timeout)


urllib.request.urlopen = urlopen_401_count
try:
    relay_real.fetch_pending("fake-secret", "/api/admin/otp/pending", timeout=5)
    check("fetch_pending 401 raise kare", False)
except urllib.error.HTTPError as err:
    check("fetch_pending 401 raise kare, retry nahi",
          err.code == 401 and fetch_calls[0] == 1)
finally:
    urllib.request.urlopen = _real_urlopen2


def failing_api_admin_error(method, path, body=None):
    raise relay.AdminApiError("Wrong relay secret.")


def failing_api_generic(method, path, body=None):
    raise ConnectionError("boom")


for text in ("📦 Stock", "🧾 Orders", "📅 Aaj", "🖥️ Server", "⏳ Pending",
             "/stock", "/orders", "/aaj", "/server", "/pending"):
    for api_fn, needle in ((failing_api_admin_error, "Wrong relay secret"),
                           (failing_api_generic, "Server se baat nahi ho payi")):
        admin_sent.clear()
        relay._admin_rate_hits = []  # rate limit test ka hissa nahi hai
        try:
            relay.handle_admin_update({"message": {
                "chat": {"id": relay.ROY_CHAT_ID, "type": "private"},
                "from": {"id": relay.ROY_CHAT_ID}, "text": text}},
                admin_send, api_fn)
            ok = len(admin_sent) == 1 and needle in admin_sent[0][1]
        except BaseException:
            ok = False
        check("API error par %s ka jawab jaye (%s)" % (text, needle[:12]), ok)

# ---- 7. State atomic save/load ----
relay.save_state(state, state_path)
check("state file bani, tmp nahi bacha",
      os.path.exists(state_path) and not os.path.exists(state_path + ".tmp"))
loaded = relay.load_state(state_path)
check("state load: order + dedupe yaad",
      "OMTEST123456" in loaded["orders"] and "n1" in loaded["sent_notifications"])
check("state file permission 600",
      oct(os.stat(state_path).st_mode)[-3:] == "600")

# ---- 8. Health server ----
server = relay.start_health_server(port=0)
port = server.server_address[1]
with urllib.request.urlopen("http://127.0.0.1:%d/healthz" % port, timeout=5) as resp:
    check("healthz ok", resp.status == 200 and resp.read() == b"ok")
try:
    urllib.request.urlopen("http://127.0.0.1:%d/secret" % port, timeout=5)
    check("health server dusra path 404", False)
except urllib.error.HTTPError as err:
    check("health server dusra path 404", err.code == 404)
server.shutdown()

# ---- 9. Rishu OSINT admin OTP endpoint ----
os.environ.pop("OSINT_OTP_RELAY_SECRET", None)
code, _ = relay.handle_osint_otp("kuch-bhi", b'{"otp":"123456"}',
                                 send_fn=lambda t: None)
check("osint otp: secret set na ho to 503 (band)", code == 503)
os.environ["OSINT_OTP_RELAY_SECRET"] = "test-osint-secret"
relay._osint_otp_hits = []
osint_sent = []
code, _ = relay.handle_osint_otp("galat", b'{"otp":"123456"}',
                                 send_fn=osint_sent.append)
check("osint otp: galat secret 401, kuch nahi gaya",
      code == 401 and not osint_sent)
code, _ = relay.handle_osint_otp("test-osint-secret", b'{"otp":"abc"}',
                                 send_fn=osint_sent.append)
check("osint otp: 6-digit na ho to 400", code == 400 and not osint_sent)
code, obj = relay.handle_osint_otp(
    "test-osint-secret",
    b'{"otp":"123456","chat_id":-100999,"text":"spam"}',
    send_fn=osint_sent.append)
check("osint otp: sahi secret par fixed format gaya",
      code == 200 and obj.get("ok") is True and len(osint_sent) == 1 and
      "Rishu OSINT — Admin Login OTP: 123456" in osint_sent[0] and
      "Haan, main hu" in osint_sent[0] and "Main nahi hu" in osint_sent[0])
for _ in range(4):
    relay.handle_osint_otp("test-osint-secret", b'{"otp":"123456"}',
                           send_fn=osint_sent.append)
code, _ = relay.handle_osint_otp("test-osint-secret", b'{"otp":"123456"}',
                                 send_fn=osint_sent.append)
check("osint otp: rate limit (5/10min) par 429", code == 429)
os.environ.pop("OSINT_OTP_RELAY_SECRET", None)
relay._osint_otp_hits = []


# ---- 10. Rishu OSINT encrypted backup endpoint ----
import base64 as _b64
os.environ["OSINT_OTP_RELAY_SECRET"] = "test-osint-secret"
relay._osint_backup_hits = []
backup_sent = []
def _fake_doc(fn, content, caption):
    backup_sent.append((fn, content, caption))
    return {"message_id": 4242}
_body = json.dumps({"filename": "rishu-osint-backup-20261231-0300-IST.enc.json",
                    "content_b64": _b64.b64encode(b"encrypted-bytes").decode(),
                    "chat_id": -100999, "caption": "spam"}).encode()
code, _ = relay.handle_osint_backup("galat", _body, send_fn=_fake_doc)
check("osint backup: galat secret 401, kuch nahi gaya",
      code == 401 and not backup_sent)
code, obj = relay.handle_osint_backup("test-osint-secret", _body,
                                      send_fn=_fake_doc)
check("osint backup: sahi secret par file gayi, caption fixed (URL+date)",
      code == 200 and obj.get("message_id") == 4242 and len(backup_sent) == 1
      and backup_sent[0][1] == b"encrypted-bytes"
      and "rishu-osint-production-8a61757e.up.railway.app" in backup_sent[0][2]
      and "2026-12-31 03:00" in backup_sent[0][2]
      and "spam" not in backup_sent[0][2])
_bad = json.dumps({"filename": "../../etc/passwd",
                   "content_b64": _b64.b64encode(b"x").decode()}).encode()
code, _ = relay.handle_osint_backup("test-osint-secret", _bad,
                                    send_fn=_fake_doc)
check("osint backup: galat filename 400", code == 400 and len(backup_sent) == 1)
os.environ.pop("OSINT_OTP_RELAY_SECRET", None)
relay._osint_backup_hits = []


# ---- 11. Auto-restore: pin + latest ----
os.environ["OSINT_OTP_RELAY_SECRET"] = "test-osint-secret"
relay._osint_backup_hits = []; relay._osint_latest_hits = []
pins = []
_body2 = json.dumps({"filename": "rishu-osint-backup-20261231-0300-IST.enc.json",
                     "counts": {"users": 4},
                     "content_b64": _b64.b64encode(b"enc-data").decode()}).encode()
code, obj = relay.handle_osint_backup("test-osint-secret", _body2,
                                      send_fn=_fake_doc, pin_fn=pins.append)
check("auto-restore: achha backup pin hua", code == 200 and obj.get("pinned") is True and pins == [4242])
_body3 = json.dumps({"filename": "rishu-osint-backup-20261231-0400-IST.enc.json",
                     "counts": {"users": 0},
                     "content_b64": _b64.b64encode(b"empty").decode()}).encode()
code, obj = relay.handle_osint_backup("test-osint-secret", _body3,
                                      send_fn=_fake_doc, pin_fn=pins.append)
check("auto-restore: khali backup pin nahi hua (achha backup safe)",
      code == 200 and obj.get("pinned") is False and pins == [4242])
code, _ = relay.handle_osint_backup_latest(
    "galat", fetch_fn=lambda: ("rishu-osint-backup-20261231-0300-IST.enc.json", b"enc-data"))
check("auto-restore latest: galat secret 401", code == 401)
code, obj = relay.handle_osint_backup_latest(
    "test-osint-secret",
    fetch_fn=lambda: ("rishu-osint-backup-20261231-0300-IST.enc.json", b"enc-data"))
check("auto-restore latest: sahi secret par pinned file mili",
      code == 200 and _b64.b64decode(obj["content_b64"]) == b"enc-data")
code, _ = relay.handle_osint_backup_latest("test-osint-secret",
                                           fetch_fn=lambda: None)
check("auto-restore latest: pin na ho to 404", code == 404)
os.environ.pop("OSINT_OTP_RELAY_SECRET", None)
relay._osint_backup_hits = []; relay._osint_latest_hits = []


# ---- 11. Rishu OSINT top-up bill + Approve/Reject button ----
os.environ["OSINT_OTP_RELAY_SECRET"] = "test-osint-secret"
relay._osint_topup_hits = []
_topup_state = relay.empty_state()
_topup_path = os.path.join(tmp, "topup-state.json")
bills = []
def _fake_bill(text, buttons):
    bills.append((text, buttons))
    return {"message_id": 777}
_topup_body = json.dumps({
    "id": "abc123def456", "user_id": "test@example.com", "name": "Test User",
    "amount_paise": 5000, "utr": "123456789012", "note": "",
    "time_ist": "31 Dec 2026, 11:00 AM IST"}).encode()
code, _ = relay.handle_osint_topup_bill(
    "galat", _topup_body, send_fn=_fake_bill,
    state=_topup_state, save_path=_topup_path)
check("osint topup bill: galat secret 401, kuch nahi gaya",
      code == 401 and not bills)
code, obj = relay.handle_osint_topup_bill(
    "test-osint-secret", _topup_body, send_fn=_fake_bill,
    state=_topup_state, save_path=_topup_path)
check("osint topup bill: bill gaya, Rishu OSINT + amount + UTR saaf",
      code == 200 and len(bills) == 1
      and "Rishu OSINT" in bills[0][0] and "₹50" in bills[0][0]
      and "123456789012" in bills[0][0]
      and "test@example.com" in bills[0][0])
check("osint topup bill: Approve/Reject button sahi callback ke saath",
      bills[0][1][0][0]["callback_data"] == "osint_topup:approved:abc123def456"
      and bills[0][1][0][1]["callback_data"] == "osint_topup:rejected:abc123def456")
code, obj = relay.handle_osint_topup_bill(
    "test-osint-secret", _topup_body, send_fn=_fake_bill,
    state=_topup_state, save_path=_topup_path)
check("osint topup bill: dobara bhejne par duplicate nahi",
      code == 200 and obj.get("duplicate") is True and len(bills) == 1)
code, _ = relay.handle_osint_topup_bill(
    "test-osint-secret", b'{"id":"x","amount_paise":-5}',
    send_fn=_fake_bill, state=_topup_state, save_path=_topup_path)
check("osint topup bill: kharab payload 400", code == 400 and len(bills) == 1)

def _callback(chat_id, from_id, data="osint_topup:approved:abc123def456"):
    return {"callback_query": {"id": "cb1", "data": data,
            "from": {"id": from_id},
            "message": {"message_id": 777, "chat": {"id": chat_id},
                        "text": bills[0][0]}}}
_decides = []
_answers = []
_edits = []
def _fake_decide(tid, decision):
    _decides.append((tid, decision))
    return {"ok": True, "status": decision, "already": False,
            "amount": "₹50", "user": "test@example.com", "balance": "₹60"}
ok = relay.handle_osint_topup_callback(
    _callback(999, 999), decide_fn=_fake_decide,
    answer_fn=lambda cid, t: _answers.append(t),
    edit_fn=lambda mid, t: _edits.append(t))
check("osint topup button: ajnabi ka button ignore, decision nahi gaya",
      ok is False and not _decides)
ok = relay.handle_osint_topup_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID), decide_fn=_fake_decide,
    answer_fn=lambda cid, t: _answers.append(t),
    edit_fn=lambda mid, t: _edits.append(t))
check("osint topup button: Roy approve -> decision gaya, bill update hua",
      ok is True and _decides == [("abc123def456", "approved")]
      and _edits and "Approved" in _edits[0] and "₹60" in _edits[0])
ok = relay.handle_osint_topup_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID),
    decide_fn=lambda tid, d: {"ok": True, "status": "approved",
                              "already": True, "amount": "₹50",
                              "user": "test@example.com", "balance": "₹60"},
    answer_fn=lambda cid, t: _answers.append(t),
    edit_fn=lambda mid, t: _edits.append(t))
check("osint topup button: double approve par dobara credit wala note",
      ok is True and "dobara credit nahi" in _edits[-1])
def _boom(tid, d):
    raise OSError("network")
ok = relay.handle_osint_topup_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID,
              "osint_topup:rejected:abc123def456"),
    decide_fn=_boom, answer_fn=lambda cid, t: _answers.append(t),
    edit_fn=lambda mid, t: _edits.append(t))
check("osint topup button: server down ho to button bache, dobara dabao",
      ok is False and "dobara dabao" in _answers[-1])
os.environ.pop("OSINT_OTP_RELAY_SECRET", None)
relay._osint_topup_hits = []

# ---- OTT MARKET UPI bill Approve/Reject button ----
_store_decides = []
_store_edits = []
def _fake_store_decide(order_id, decision):
    _store_decides.append((order_id, decision))
    return {"ok": True, "status": decision, "amount": 135,
            "customer": "buyer@gmail.com"}
ok = relay.handle_store_pay_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID,
              "store_pay:approved:OMABC123DEF456"),
    decide_fn=_fake_store_decide,
    answer_fn=lambda cid, t: None,
    edit_fn=lambda mid, t: _store_edits.append(t))
check("store pay button: Roy approve -> decision gaya, bill PAID note",
      ok is True and _store_decides == [("OMABC123DEF456", "approved")]
      and _store_edits and "PAID" in _store_edits[0])
ok = relay.handle_store_pay_callback(
    _callback(999, 999, "store_pay:approved:OMABC123DEF456"),
    decide_fn=_fake_store_decide,
    answer_fn=lambda cid, t: None,
    edit_fn=lambda mid, t: _store_edits.append(t))
check("store pay button: ajnabi ka button ignore",
      ok is True and len(_store_decides) == 1)
ok = relay.handle_store_pay_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID,
              "osint_topup:approved:abc123def456"),
    decide_fn=_fake_store_decide,
    answer_fn=lambda cid, t: None,
    edit_fn=lambda mid, t: _store_edits.append(t))
check("store pay button: OSINT callback hamara nahi (False)",
      ok is False)
ok = relay.handle_store_pay_callback(
    _callback(relay.ROY_CHAT_ID, relay.ROY_CHAT_ID,
              "store_pay:approved:OMABC123DEF456"),
    decide_fn=lambda oid, d: {"ok": True, "status": "approved",
                              "already": True, "amount": 135,
                              "customer": "buyer@gmail.com"},
    answer_fn=lambda cid, t: None,
    edit_fn=lambda mid, t: _store_edits.append(t))
check("store pay button: double approve par pehle-hi note",
      ok is True and "pehle hi" in _store_edits[-1])

# ---- OTT MARKET store encrypted backup + auto-restore latest ----
os.environ["ADMIN_OTP_RELAY_SECRET"] = "fake-secret"
relay._store_backup_hits = []; relay._store_latest_hits = []
_store_docs = []
def _fake_store_doc(fn, content, caption):
    _store_docs.append((fn, content, caption))
    return {"message_id": 5555}
_store_body = json.dumps({
    "filename": "ott-market-backup-20261231-1830-IST.enc.json",
    "content_b64": _b64.b64encode(b"store-encrypted").decode(),
    "counts": {"products": 9, "orders": 3, "customers": 2, "promos": 2},
    "meaningful": True, "chat_id": -100999, "caption": "spam"}).encode()
code, _ = relay.handle_store_backup("galat", _store_body,
                                    send_fn=_fake_store_doc,
                                    pinned_fn=lambda: (None, ""))
check("store backup: galat secret 401, kuch nahi gaya",
      code == 401 and not _store_docs)
_store_pins = []; _store_deletes = []
code, obj = relay.handle_store_backup(
    "fake-secret", _store_body, send_fn=_fake_store_doc,
    pin_fn=_store_pins.append, delete_fn=_store_deletes.append,
    pinned_fn=lambda: (4444, "ott-market-backup-20261231-1700-IST.enc.json"))
check("store backup: file gayi, pin hua, purana backup delete, caption fixed",
      code == 200 and obj.get("pinned") is True and _store_pins == [5555]
      and _store_deletes == [4444] and len(_store_docs) == 1
      and "Orders: 3" in _store_docs[0][2]
      and "pin mat hatana" in _store_docs[0][2]
      and "spam" not in _store_docs[0][2])
_seed_body = json.dumps({
    "filename": "ott-market-backup-20261231-1900-IST.enc.json",
    "content_b64": _b64.b64encode(b"seed").decode(),
    "counts": {"products": 9, "orders": 0, "customers": 0, "promos": 1},
    "meaningful": False}).encode()
code, _ = relay.handle_store_backup("fake-secret", _seed_body,
                                    send_fn=_fake_store_doc,
                                    pinned_fn=lambda: (5555, "x"))
check("store backup: seed/khali backup reject, achha pin safe",
      code == 400 and len(_store_docs) == 1)
code, _ = relay.handle_store_backup_latest(
    "galat", fetch_fn=lambda: ("ott-market-backup-20261231-1830-IST.enc.json",
                               b"store-encrypted"))
check("store backup latest: galat secret 401", code == 401)
code, obj = relay.handle_store_backup_latest(
    "fake-secret",
    fetch_fn=lambda: ("ott-market-backup-20261231-1830-IST.enc.json",
                      b"store-encrypted"))
check("store backup latest: sahi secret par pinned file mili",
      code == 200 and _b64.b64decode(obj["content_b64"]) == b"store-encrypted")
code, _ = relay.handle_store_backup_latest("fake-secret",
                                           fetch_fn=lambda: None)
check("store backup latest: pin na ho to 404", code == 404)
relay._store_backup_hits = []; relay._store_latest_hits = []


# ---- Storage channel backup: pin + index + purana delete + DM fallback ----
os.environ["STORAGE_CHANNEL_ID"] = "-1005911173453"
os.environ["ADMIN_OTP_RELAY_SECRET"] = "fake-secret"
os.environ["OSINT_OTP_RELAY_SECRET"] = "test-osint-secret"
relay._store_backup_hits = []; relay._store_latest_hits = []
relay._osint_backup_hits = []; relay._osint_latest_hits = []
_chan = {"msgs": {4: {"message_id": 4, "text": "storage test"}},
         "pins": [4], "next": 100, "files": {}, "dm_calls": []}
def _chan_call(bot, method, params):
    chat_id = params.get("chat_id")
    if method == "getFile":
        return {"ok": True, "result": {
            "file_path": "documents/" + params["file_id"]}}
    if chat_id != -1005911173453:
        _chan["dm_calls"].append((bot, method, chat_id))
        raise AssertionError("channel mode mein DM call: %s" % method)
    if method == "getChat":
        # Asal channel: pinned_message = sabse bade id wala pinned
        _live_pins = [m for m in _chan["pins"] if m in _chan["msgs"]]
        top = max(_live_pins) if _live_pins else None
        return {"ok": True, "result": {"id": chat_id,
                "pinned_message": _chan["msgs"].get(top, {})}}
    if method == "sendMessage":
        _chan["next"] += 1
        mid = _chan["next"]
        _chan["msgs"][mid] = {"message_id": mid, "text": params["text"]}
        return {"ok": True, "result": dict(_chan["msgs"][mid])}
    if method == "editMessageText":
        _chan["msgs"][params["message_id"]]["text"] = params["text"]
        return {"ok": True, "result": True}
    if method == "pinChatMessage":
        if params["message_id"] in _chan["pins"]:
            _chan["pins"].remove(params["message_id"])
        _chan["pins"].append(params["message_id"])
        return {"ok": True, "result": True}
    if method == "unpinChatMessage":
        if params["message_id"] in _chan["pins"]:
            _chan["pins"].remove(params["message_id"])
        return {"ok": True, "result": True}
    if method == "deleteMessage":
        _chan["msgs"].pop(params["message_id"], None)
        if params["message_id"] in _chan["pins"]:
            _chan["pins"].remove(params["message_id"])
        return {"ok": True, "result": True}
    if method == "getFile":
        return {"ok": True, "result": {
            "file_path": "documents/" + params["file_id"]}}
    raise AssertionError(method)
def _chan_doc(bot, fn, content, caption, chat_id=relay.ROY_CHAT_ID):
    assert chat_id == -1005911173453, chat_id
    _chan["next"] += 1
    mid = _chan["next"]
    file_id = "fid-%d" % mid
    _chan["files"][file_id] = content
    _chan["msgs"][mid] = {"message_id": mid, "caption": caption,
        "document": {"file_id": file_id, "file_name": fn}}
    return dict(_chan["msgs"][mid])
class _FakeResp:
    def __init__(self, data): self._data = data
    def read(self, n=-1): return self._data
    def __enter__(self): return self
    def __exit__(self, *a): return False
def _chan_urlopen(req, timeout=0):
    file_id = req.full_url.rsplit("/", 1)[-1]
    return _FakeResp(_chan["files"][file_id])
_old_call, _old_doc = relay.telegram_call, relay.send_document
_old_urlopen = relay.urllib.request.urlopen
relay.telegram_call = _chan_call
relay.send_document = _chan_doc
relay.urllib.request.urlopen = _chan_urlopen
os.environ["OTP_BOT_TOKEN"] = "x"; os.environ["ORDER_BOT_TOKEN"] = "y"
try:
    code, obj = relay.handle_store_backup("fake-secret", _store_body)
    _index_id = max(m for m in _chan["pins"] if m in _chan["msgs"])
    _entries = relay._parse_storage_index(
        _chan["msgs"][_index_id].get("text"))
    check("storage channel: store backup channel gaya, pin+index top par, DM chhua nahi",
          code == 200 and obj.get("destination") == "channel"
          and obj.get("pinned") is True and not _chan["dm_calls"]
          and _entries and "store" in _entries
          and _entries["store"]["message_id"] == obj["message_id"])
    _store_mid1 = obj["message_id"]
    code, obj = relay.handle_osint_backup("test-osint-secret", _body2)
    _entries = relay._parse_storage_index(
        _chan["msgs"][max(m for m in _chan["pins"] if m in _chan["msgs"])].get("text"))
    check("storage channel: OSINT backup bhi channel, index mein dono entry",
          code == 200 and obj.get("destination") == "channel"
          and set(_entries) == {"store", "osint"})
    _store_body2 = json.dumps({
        "filename": "ott-market-backup-20261231-1930-IST.enc.json",
        "content_b64": _b64.b64encode(b"store-v2").decode(),
        "counts": {"products": 9, "orders": 4, "customers": 2, "promos": 2},
        "meaningful": True}).encode()
    code, obj = relay.handle_store_backup("fake-secret", _store_body2)
    _entries = relay._parse_storage_index(
        _chan["msgs"][max(m for m in _chan["pins"] if m in _chan["msgs"])].get("text"))
    check("storage channel: naya store backup pin, purana delete, OSINT entry safe",
          code == 200 and _store_mid1 not in _chan["msgs"]
          and _entries["store"]["message_id"] == obj["message_id"]
          and "osint" in _entries)
    code, obj = relay.handle_store_backup_latest("fake-secret")
    check("storage channel restore: store latest index se mila (source=channel)",
          code == 200 and obj.get("source") == "channel"
          and _b64.b64decode(obj["content_b64"]) == b"store-v2")
    code, obj = relay.handle_osint_backup_latest("test-osint-secret")
    check("storage channel restore: OSINT latest index se mila (source=channel)",
          code == 200 and obj.get("source") == "channel"
          and _b64.b64decode(obj["content_b64"]) == b"enc-data")
    # Index kho jaye to: pinned backup doc se store, warna DM fallback
    _idx = max(m for m in _chan["pins"] if m in _chan["msgs"])
    _chan["msgs"].pop(_idx); _chan["pins"].remove(_idx)
    relay._store_latest_hits = []
    code, obj = relay.handle_store_backup_latest("fake-secret")
    check("storage channel restore: index na ho to pinned backup doc se mila",
          code == 200 and obj.get("source") == "channel"
          and _b64.b64decode(obj["content_b64"]) == b"store-v2")
    _old_dm = relay._fetch_pinned_backup
    relay._fetch_pinned_backup = lambda: (
        "rishu-osint-backup-20261231-0300-IST.enc.json", b"dm-osint")
    relay._osint_latest_hits = []
    code, obj = relay.handle_osint_backup_latest("test-osint-secret")
    relay._fetch_pinned_backup = _old_dm
    check("storage channel restore: channel na mile to DM pin fallback",
          code == 200 and obj.get("source") == "dm"
          and _b64.b64decode(obj["content_b64"]) == b"dm-osint")
    _msgs_before = len(_chan["msgs"])
    _empty_docs = []
    code, obj = relay.handle_osint_backup(
        "test-osint-secret", _body3,
        send_fn=lambda fn, c, cap: _empty_docs.append(fn)
        or {"message_id": 9999},
        pin_fn=lambda mid: None)
    check("storage channel: khali OSINT backup channel nahi gaya (DM, pin nahi)",
          code == 200 and obj.get("destination") == "dm"
          and obj.get("pinned") is False
          and len(_chan["msgs"]) == _msgs_before and _empty_docs)
finally:
    relay.telegram_call = _old_call
    relay.send_document = _old_doc
    relay.urllib.request.urlopen = _old_urlopen
    os.environ.pop("STORAGE_CHANNEL_ID", None)
    os.environ.pop("OTP_BOT_TOKEN", None)
    os.environ.pop("ORDER_BOT_TOKEN", None)
    relay._store_backup_hits = []; relay._store_latest_hits = []
    relay._osint_backup_hits = []; relay._osint_latest_hits = []

# ---- Channel event logging (private storage channel ID) ----
import contextlib as _ctx
import io as _io
check("channel: dono bots ke allowed_updates mein my_chat_member+channel_post",
      {"my_chat_member", "channel_post"} <= set(relay.ADMIN_ALLOWED_UPDATES)
      and {"my_chat_member", "channel_post"} <= set(relay.ORDER_ALLOWED_UPDATES)
      and "message" in relay.ADMIN_ALLOWED_UPDATES
      and {"message", "callback_query"} <= set(relay.ORDER_ALLOWED_UPDATES))
_buf = _io.StringIO()
with _ctx.redirect_stdout(_buf):
    _handled = relay.log_channel_event(relay.OTP_BOT, {
        "update_id": 1,
        "my_chat_member": {
            "chat": {"id": -1001234567890, "type": "channel",
                     "title": "Private Storage"},
            "old_chat_member": {"status": "left"},
            "new_chat_member": {"status": "administrator",
                                "can_post_messages": True,
                                "can_edit_messages": False}}})
_log = _buf.getvalue()
check("channel: my_chat_member log mein ID/naam/status/rights",
      _handled is True and "-1001234567890" in _log
      and "Private Storage" in _log and "@panalrishubot" in _log
      and "new_status=administrator" in _log
      and "can_post_messages=True" in _log)
_buf = _io.StringIO()
with _ctx.redirect_stdout(_buf):
    _handled = relay.log_channel_event(relay.ORDER_BOT, {
        "update_id": 2,
        "channel_post": {"message_id": 7, "text": "SECRET-TEXT-123",
                         "chat": {"id": -1001234567890, "type": "channel",
                                  "title": "Private Storage"}}})
_log = _buf.getvalue()
check("channel: channel_post log mein ID/naam, post ka text kabhi nahi",
      _handled is True and "-1001234567890" in _log
      and "@Ottmarketorderbot" in _log and "SECRET-TEXT-123" not in _log)
check("channel: aam message channel event nahi hai",
      relay.log_channel_event(relay.OTP_BOT,
                              {"message": {"text": "hi"}}) is False)

# Poll loops: channel event par offset aage badhe, koi message na jaye,
# aur getUpdates ko naye allowed_updates milein
_poll_calls = []
_poll_updates = [
    {"update_id": 10, "my_chat_member": {
        "chat": {"id": -1001234567890, "type": "channel", "title": "PS"},
        "old_chat_member": {"status": "left"},
        "new_chat_member": {"status": "administrator",
                            "can_post_messages": True}}},
    {"update_id": 11, "channel_post": {
        "message_id": 8, "text": "SECRET-TEXT-123",
        "chat": {"id": -1001234567890, "type": "channel", "title": "PS"}}}]


def _fake_poll_call(bot, method, params, timeout=30):
    _poll_calls.append((bot, method, params))
    return {"ok": True, "result": list(_poll_updates)}


_orig_call = relay.telegram_call
relay.telegram_call = _fake_poll_call
try:
    _st = relay.empty_state(); _st["admin_offset"] = 10
    _sent_before = len(sent)
    with _ctx.redirect_stdout(_io.StringIO()):
        relay.poll_admin_updates_once(
            _st, "fake-secret", save_path=state_path,
            send_fn=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("channel event par message gaya")),
            api_fn=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("channel event par api call gaya")))
    check("channel: admin poll offset aage, allowed_updates sahi, kuch bheja nahi",
          _st["admin_offset"] == 12 and len(sent) == _sent_before
          and _poll_calls[-1][2]["allowed_updates"]
          == relay.ADMIN_ALLOWED_UPDATES)
    _st2 = relay.empty_state(); _st2["offset"] = 10
    with _ctx.redirect_stdout(_io.StringIO()):
        relay.poll_bot_updates_once(_st2, save_path=state_path)
    check("channel: order poll offset aage, allowed_updates sahi, kuch bheja nahi",
          _st2["offset"] == 12 and len(sent) == _sent_before
          and _poll_calls[-1][2]["allowed_updates"]
          == relay.ORDER_ALLOWED_UPDATES)
finally:
    relay.telegram_call = _orig_call


# ---- 11. Admin login confirm button (Haan / Nahi) ----
_decisions = []
_answers = []
_edits = []
_tok = _kb[0][0]["callback_data"].split(":")[2]
def _cb(data, from_id=relay.ROY_CHAT_ID, chat_id=relay.ROY_CHAT_ID):
    return {"callback_query": {"id": "cb1", "data": data,
            "from": {"id": from_id},
            "message": {"message_id": 555, "text": "OTP wala message",
                        "chat": {"id": chat_id, "type": "private"}}}}
def _decide(platform, cid, decision):
    _decisions.append((platform, cid, decision))
    return {"ok": True, "status": decision, "otpVerified": False}
# Ajnabi dabaye to kuch nahi hota
relay.handle_admin_confirm_callback(
    _cb("adm:n:" + _tok, from_id=999, chat_id=999), state, state_path,
    decide_fn=_decide, answer_fn=lambda c, t: _answers.append(t),
    edit_fn=lambda m, t: _edits.append(t))
check("confirm: ajnabi ka button kuch nahi karta",
      _decisions == [] and _answers == [] and _edits == []
      and _tok in state["admin_confirm"])
# Roy "Main nahi hu" dabaye -> rejected decision + login roka gaya message
relay.handle_admin_confirm_callback(
    _cb("adm:n:" + _tok), state, state_path,
    decide_fn=_decide, answer_fn=lambda c, t: _answers.append(t),
    edit_fn=lambda m, t: _edits.append(t))
check("confirm: Nahi dabane par rejected gaya",
      _decisions == [("store", "ch1", "rejected")])
check("confirm: Roy ko login roka gaya bataya, OTP message edit hua",
      _edits and "login roka gaya" in _edits[0] and "123456" not in _edits[0])
check("confirm: token ek hi baar chalta hai", _tok not in state["admin_confirm"])
# Haan wala rasta (osint)
_btns = relay._admin_confirm_buttons(state, "osint", "cid-osint-1")
_tok2 = _btns[0][0]["callback_data"].split(":")[2]
relay.handle_admin_confirm_callback(
    _cb("adm:y:" + _tok2), state, state_path,
    decide_fn=_decide, answer_fn=lambda c, t: _answers.append(t),
    edit_fn=lambda m, t: _edits.append(t))
check("confirm: Haan dabane par approved gaya",
      _decisions[-1] == ("osint", "cid-osint-1", "approved")
      and "confirm kar diya" in _edits[-1])
# Expire token par decision nahi jata
_btns = relay._admin_confirm_buttons(state, "store", "ch-exp")
_tok3 = _btns[0][0]["callback_data"].split(":")[2]
state["admin_confirm"][_tok3]["exp"] = 0
_before = len(_decisions)
relay.handle_admin_confirm_callback(
    _cb("adm:y:" + _tok3), state, state_path,
    decide_fn=_decide, answer_fn=lambda c, t: _answers.append(t),
    edit_fn=lambda m, t: _edits.append(t))
check("confirm: expire token par decision nahi gaya",
      len(_decisions) == _before)

print("\n%d pass, %d fail" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
