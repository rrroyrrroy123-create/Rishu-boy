#!/usr/bin/env python3
"""Rishu agent bot (@Rishuajentbot) — Railway version.

Roy ka personal Gemini agent, DM-only:
- Aam chat: Gemini jawab (history ke saath)
- /image <prompt>: Gemini image
- /post <text>: OTT MARKET channel (@rishudark) par post
- Photo/video bhejo: Gemini use samjha kar batata hai
- OTT MARKET discussion group mein naye member ka force-join verify

Railway notes:
- BOT_TOKEN aur GEMINI_API_KEY sirf environment variables se aate hain.
  Secrets kabhi code/chat mein mat likho — Railway dashboard ke
  Variables mein Roy khud daalega.
- PORT par chhota health HTTP server chalta hai ("/" -> "ok") taaki
  Railway healthcheck pass ho. Env missing ho to health server chalta
  rehta hai aur log mein saaf likha aata hai kaun sa env missing hai;
  polling tabhi shuru hoti hai jab dono env mil jayein (variable
  add karne par Railway khud redeploy kar deta hai).
- /task wala Muse hook Railway par NAHI chalta: local version
  tasks_inbox.jsonl mein likhta tha jise Muse ka hook padhta tha.
  Railway par woh file/hook nahi hai, isliye /task par bot saaf
  batata hai aur task ka jawab Gemini se de deta hai. Muse ko
  asli task dena ho to Muse chat mein bolo.
- Ek hi token par ek hi jagah polling chalni chahiye. Railway wala
  live ho jaye (env daal kar verify ho jaye) to purana local bot
  band kar do, warna Telegram 409 Conflict dega.
"""
import base64
import html
import json
import os
import signal
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PORT = int(os.environ.get("PORT", "8080"))
OFFSET_FILE = os.environ.get("OFFSET_FILE", "/tmp/agent_offset.txt")

OWNER_ID = int(os.environ.get("OWNER_ID", "7756901807"))  # Roy
GROUP_ID = -1005912499493          # OTT MARKET chat (discussion group)
CHANNEL = "@rishudark"             # OTT MARKET channel

# Speed fix (2026-12-30): fast model pehle, har model sirf 1 try,
# chhota timeout — warna jawab 1-2 minute late aata tha.
FAST_MODELS = ["gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-flash-latest"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")


opener = urllib.request.build_opener(NoRedirect())


def tg(method, params=None, timeout=40):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def gemini(model, body, timeout=30, fallbacks=True):
    models = [model] + ([m for m in FAST_MODELS if m != model] if fallbacks else [])
    last = None
    for mdl in models:
        try:
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json",
                         "x-goog-api-key": GEMINI_API_KEY})
            with opener.open(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            last = e
            print(f"gemini {mdl} fail: {type(e).__name__}", flush=True)
    raise last


history = {}
_lock = threading.Lock()


def gemini_text(d):
    parts = (((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    out = "".join(p.get("text", "") for p in parts).strip()
    if not out:
        raise Exception("gemini empty/blocked response")
    return out


def ask(cid, text):
    with _lock:
        h = history.setdefault(cid, [])
        contents = list(h[-8:]) + [{"role": "user", "parts": [{"text": text}]}]
        while contents and contents[0].get("role") != "user":
            contents.pop(0)
    d = gemini(FAST_MODELS[0], {
        "systemInstruction": {"parts": [{"text":
            "Tum Rishu agent ho, Roy ka personal agent. Jo task mile use pura karke do: "
            "jawab, likhna, poster ka text, OTT offer post, shayari, plan - sab ready "
            "karke do. Hindi me dost jaise. /image se image, /post se OTT MARKET channel "
            "post hota hai, ye bata sakte ho."}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 1024, "temperature": 0.7}}, timeout=15)
    out = gemini_text(d)
    with _lock:
        h.extend([{"role": "user", "parts": [{"text": text}]},
                  {"role": "model", "parts": [{"text": out}]}])
        del h[:-8]
    return out


def typing(cid):
    threading.Thread(target=lambda: _typing(cid), daemon=True).start()


def _typing(cid):
    try:
        tg("sendChatAction", {"chat_id": cid, "action": "typing"}, timeout=10)
    except Exception:
        pass


def make_image(prompt):
    d = gemini("gemini-3.1-flash-image-preview",
               {"contents": [{"parts": [{"text": prompt}]}]},
               timeout=90, fallbacks=False)
    for part in (((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []):
        if "inlineData" in part:
            return base64.b64decode(part["inlineData"]["data"])
    raise Exception("no image")


def send_photo(cid, data):
    boundary = "----rishu"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{cid}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; "
            f"filename=\"img.png\"\r\nContent-Type: image/png\r\n\r\n").encode() \
        + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with opener.open(req, timeout=60) as r:
        return json.loads(r.read().decode())


# ---- OTT MARKET discussion group force-join verify ----
pending_verify = {}
_verify_lock = threading.Lock()
NO_PERMS = {"can_send_messages": False, "can_send_audios": False, "can_send_documents": False,
            "can_send_photos": False, "can_send_videos": False, "can_send_video_notes": False,
            "can_send_voice_notes": False, "can_send_polls": False, "can_send_other_messages": False,
            "can_add_web_page_previews": False, "can_change_info": False, "can_invite_users": False,
            "can_pin_messages": False, "can_manage_topics": False}
FULL_PERMS = {"can_send_messages": True, "can_send_audios": True, "can_send_documents": True,
              "can_send_photos": True, "can_send_videos": True, "can_send_video_notes": True,
              "can_send_voice_notes": True, "can_send_polls": True, "can_send_other_messages": True,
              "can_add_web_page_previews": True, "can_change_info": False, "can_invite_users": True,
              "can_pin_messages": False, "can_manage_topics": False}


def verify_keyboard(uid):
    return {"inline_keyboard": [
        [{"text": "📢 OTT MARKET Channel", "url": "https://t.me/rishudark"}],
        [{"text": "📰 Rishu News Bot", "url": "https://t.me/Rishudownloadbot"}],
        [{"text": "🛒 Order Bot", "url": "https://t.me/Ottmarketorderbot"}],
        [{"text": "✅ Verify Karo", "callback_data": f"verify:{uid}"}]]}


def mention(user):
    name = html.escape(user.get("first_name") or "Dost")
    return f'<a href="tg://user?id={user["id"]}">{name}</a>'


def verify_text(user, warn=""):
    return (f"👋 Swagat hai {mention(user)}!\n\n"
            "Group mein message karne se pehle teeno join/start karo:\n"
            "1️⃣ OTT MARKET Channel join karo\n"
            "2️⃣ Rishu News Bot start karo\n"
            "3️⃣ Order Bot start karo\n\n"
            "Phir neeche ✅ Verify Karo dabao, tabhi message kar paoge." + warn)


def handle_new_member(user):
    uid = user.get("id")
    if not uid or uid == OWNER_ID or user.get("is_bot"):
        return
    with _verify_lock:
        if uid in pending_verify:
            return
        pending_verify[uid] = None
    try:
        tg("restrictChatMember", {"chat_id": GROUP_ID, "user_id": uid, "permissions": NO_PERMS})
        r = tg("sendMessage", {"chat_id": GROUP_ID, "text": verify_text(user),
                               "parse_mode": "HTML", "reply_markup": verify_keyboard(uid)})
        pending_verify[uid] = (r.get("result") or {}).get("message_id")
    except Exception as e:
        with _verify_lock:
            pending_verify.pop(uid, None)
        print("verify new member error:", e, flush=True)


def handle_callback(cq):
    data = cq.get("data") or ""
    if not data.startswith("verify:"):
        tg("answerCallbackQuery", {"callback_query_id": cq["id"]})
        return
    try:
        target = int(data.split(":", 1)[1])
    except ValueError:
        tg("answerCallbackQuery", {"callback_query_id": cq["id"]})
        return
    clicker = (cq.get("from") or {}).get("id")
    if clicker != target:
        tg("answerCallbackQuery", {"callback_query_id": cq["id"], "show_alert": True,
           "text": "Ye verify tumhare liye nahi hai. Sirf naya member khud apna verify kar sakta hai."})
        return
    try:
        mem = (tg("getChatMember", {"chat_id": CHANNEL, "user_id": target}).get("result") or {})
        status = mem.get("status")
        joined = status in ("member", "administrator", "creator") or \
            (status == "restricted" and mem.get("is_member"))
    except Exception as e:
        print("getChatMember error:", e, flush=True)
        joined = False
    msg = cq.get("message") or {}
    mid = msg.get("message_id")
    if joined:
        try:
            tg("restrictChatMember", {"chat_id": GROUP_ID, "user_id": target,
                                      "permissions": FULL_PERMS})
        except Exception as e:
            print("unrestrict error:", e, flush=True)
        pending_verify.pop(target, None)
        tg("answerCallbackQuery", {"callback_query_id": cq["id"], "show_alert": True,
           "text": "✅ Verify ho gaya! Ab group mein message kar sakte ho."})
        welcome = f"✅ {mention(cq.get('from') or {'id': target})} verify ho gaya, OTT MARKET group mein swagat hai! 🎉"
        try:
            if mid:
                tg("editMessageText", {"chat_id": GROUP_ID, "message_id": mid,
                                       "text": welcome, "parse_mode": "HTML"})
            else:
                tg("sendMessage", {"chat_id": GROUP_ID, "text": welcome, "parse_mode": "HTML"})
        except Exception as e:
            print("welcome edit error:", e, flush=True)
    else:
        tg("answerCallbackQuery", {"callback_query_id": cq["id"], "show_alert": True,
           "text": "❌ Pehle OTT MARKET Channel join karo, phir Verify dabao."})
        if mid:
            try:
                tg("editMessageText", {"chat_id": GROUP_ID, "message_id": mid, "parse_mode": "HTML",
                   "text": verify_text(cq.get("from") or {"id": target},
                                      "\n\n⚠️ Abhi channel join nahi dikha. Pehle OTT MARKET Channel join karo, phir Verify dabao."),
                   "reply_markup": verify_keyboard(target)})
            except Exception as e:
                print("verify warn edit error:", e, flush=True)


def _is_cmd(text, cmd):
    t = text.lower()
    return t == cmd or t.startswith(cmd + " ") or t.startswith(cmd + "@") or t.startswith(cmd + "\n")


def handle_update(u):
    m = u.get("message")
    cm = u.get("chat_member")
    if cm and (cm.get("chat") or {}).get("id") == GROUP_ID:
        old = (cm.get("old_chat_member") or {}).get("status")
        new = cm.get("new_chat_member") or {}
        if old in ("left", "kicked") and new.get("status") in ("member", "restricted"):
            handle_new_member(new.get("user") or {})
    cq = u.get("callback_query")
    if cq:
        if ((cq.get("message") or {}).get("chat") or {}).get("id") == GROUP_ID:
            handle_callback(cq)
        else:
            tg("answerCallbackQuery", {"callback_query_id": cq["id"]})
        return
    if not m:
        return
    chat = m.get("chat") or {}
    if chat.get("type") != "private":
        if chat.get("id") == GROUP_ID:
            for user in m.get("new_chat_members") or []:
                handle_new_member(user)
            left = m.get("left_chat_member")
            if left:
                with _verify_lock:
                    pending_verify.pop(left.get("id"), None)
        return  # group ke aam messages par bot jawab nahi deta
    # Sirf Roy ka DM: chat aur bhejne wala dono Roy hone chahiye
    if chat.get("id") != OWNER_ID or (m.get("from") or {}).get("id") != OWNER_ID:
        return
    cid = chat["id"]
    if m.get("video") or m.get("photo"):
        typing(cid)
        try:
            media = m.get("video") or m["photo"][-1]
            if (media.get("file_size") or 0) > 15 * 1024 * 1024:
                tg("sendMessage", {"chat_id": cid,
                                   "text": "Ye file bahut badi hai, 15MB se chhoti video/photo bhejo."})
                return
            f = tg("getFile", {"file_id": media["file_id"]})["result"]
            url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{f['file_path']}"
            with opener.open(urllib.request.Request(url), timeout=60) as r:
                data = r.read(16 * 1024 * 1024)
            mime = (media.get("mime_type") or "video/mp4") if m.get("video") else "image/jpeg"
            d = gemini(FAST_MODELS[0], {"contents": [{"parts": [
                {"text": m.get("caption") or "Is video/photo me kya hai, Hindi me achhe se batao."},
                {"inlineData": {"mimeType": mime,
                                "data": base64.b64encode(data).decode()}}]}]}, timeout=30)
            tg("sendMessage", {"chat_id": cid, "text": gemini_text(d)[:4000]})
        except Exception as e:
            print(e, flush=True)
            try:
                tg("sendMessage", {"chat_id": cid, "text": "Video check nahi ho paya, phir bhejo."})
            except Exception:
                pass
    elif m.get("text"):
        typing(cid)
        text = m["text"]
        low = text.lower()
        if _is_cmd(text, "/task") or low.startswith("task:"):
            task = text[5:].strip() if low.startswith("task:") else \
                (text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else "")
            if not task:
                tg("sendMessage", {"chat_id": cid, "text": "/task ke baad apna task likho."})
                return
            # Railway par Muse hook nahi hai — saaf batao, Gemini se jawab do
            try:
                reply = ask(cid, task)
            except Exception as e:
                print(e, flush=True)
                reply = "Abhi jawab nahi de pa raha, thodi der me try karo."
            tg("sendMessage", {"chat_id": cid, "text": (
                "ℹ️ Note: Railway version mein /task Muse tak nahi jata "
                "(woh hook sirf local bot mein tha). Gemini ka jawab:\n\n"
                + reply)[:4000]})
        elif _is_cmd(text, "/image") or low.startswith(("image banao", "photo banao", "poster banao", "/poster")):
            prompt = text.split(None, 1)[1].strip() if _is_cmd(text, "/image") \
                and len(text.split(None, 1)) > 1 else text
            try:
                send_photo(cid, make_image(prompt))
            except Exception as e:
                print(e, flush=True)
                try:
                    tg("sendMessage", {"chat_id": cid, "text": "Image nahi ban payi, phir try karo."})
                except Exception:
                    pass
        elif _is_cmd(text, "/post"):
            post = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
            if not post:
                tg("sendMessage", {"chat_id": cid, "text": "/post ke baad post ka text likho."})
            elif len(post) > 4000:
                tg("sendMessage", {"chat_id": cid, "text": "Post bahut lambi hai (4000 akshar se kam rakho)."})
            else:
                try:
                    tg("sendMessage", {"chat_id": "@rishudark", "text": post})
                    tg("sendMessage", {"chat_id": cid, "text": "OTT MARKET channel par post kar diya ✅"})
                except Exception as e:
                    print(e, flush=True)
                    tg("sendMessage", {"chat_id": cid, "text": "Channel post nahi ho paya, phir try karo."})
        else:
            try:
                reply = ask(cid, text)
            except Exception as e:
                print(e, flush=True)
                reply = "Abhi jawab nahi de pa raha, thodi der me try karo."
            tg("sendMessage", {"chat_id": cid, "text": reply[:4000]})


def _handle_safe(u):
    try:
        handle_update(u)
    except Exception as e:
        print("handle error:", e, flush=True)


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda n, f: (print(f"agent bot band ho raha hai signal={n}", flush=True),
                                         sys.exit(0)))
    sys.excepthook = lambda t, v, tb: (traceback.print_exception(t, v, tb),
                                       print("agent bot crash", flush=True))
    threading.excepthook = lambda a: traceback.print_exception(
        a.exc_type, a.exc_value, a.exc_traceback)

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"health server port {PORT} par chal raha hai", flush=True)

    missing = [n for n, v in (("BOT_TOKEN", BOT_TOKEN), ("GEMINI_API_KEY", GEMINI_API_KEY)) if not v]
    if missing:
        # Health server chalta rahega taaki deploy fail na ho; variable
        # add karte hi Railway redeploy karega aur polling shuru hogi.
        print("ENV MISSING: " + ", ".join(missing) +
              " — Railway Variables mein daalo, tabhi bot chalega", flush=True)
        while True:
            time.sleep(3600)

    me = tg("getMe").get("result") or {}
    print(f"agent bot started @{me.get('username')}", flush=True)
    try:
        off = int(open(OFFSET_FILE).read().strip() or 0)
    except Exception:
        off = 0
    delay = 2
    fails = 0
    while True:
        try:
            r = tg("getUpdates", {"offset": off, "timeout": 25,
                   "allowed_updates": ["message", "callback_query",
                                       "my_chat_member", "chat_member"]})
            delay = 2
            fails = 0
            for u in r.get("result", []):
                off = max(off, u["update_id"] + 1)
                try:
                    with open(OFFSET_FILE, "w") as f:
                        f.write(str(off))
                except Exception:
                    pass
                threading.Thread(target=_handle_safe, args=(u,), daemon=True).start()
        except Exception as e:
            # 409 = dusra poller (local bot abhi chal raha hai); backoff karo
            fails += 1
            print(e, flush=True)
            if fails >= 12:
                print("lagatar 12 poll fail, restart ke liye band ho raha hoon", flush=True)
                sys.exit(1)
            time.sleep(delay)
            delay = min(delay * 2, 30)


if __name__ == "__main__":
    main()
