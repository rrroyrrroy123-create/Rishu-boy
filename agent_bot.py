#!/usr/bin/env python3
"""Rishu agent bot with Gemini replies. Env: BOT_TOKEN, GEMINI_KEY"""
import base64, json, os, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
TOKEN=os.environ["BOT_TOKEN"]; GEMINI=os.environ["GEMINI_KEY"]
BASE=f"https://api.telegram.org/bot{TOKEN}"
history={}
def api(m,p=None,t=60):
    req=urllib.request.Request(f"{BASE}/{m}",data=json.dumps(p or {}).encode(),headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=t) as r: return json.load(r)
def ask(chat,text):
    h=history.setdefault(chat,[])
    h.append({"role":"user","parts":[{"text":text}]})
    body={"systemInstruction":{"parts":[{"text":"Tum Rishu agent ho, Roy ke Telegram bot. Hindi me dost jaise, saaf aur achhe se jawab do. OTT, offers aur general sawalon me madad karo."}]},
          "contents":h[-10:]}
    req=urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent",
        data=json.dumps(body).encode(),headers={"Content-Type":"application/json","x-goog-api-key":GEMINI})
    with urllib.request.urlopen(req,timeout=60) as r: d=json.load(r)
    out=d["candidates"][0]["content"]["parts"][0]["text"]
    h.append({"role":"model","parts":[{"text":out}]})
    return out
def make_image(prompt):
    body={"contents":[{"parts":[{"text":prompt}]}]}
    req=urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash-preview-image-generation:generateContent",
        data=json.dumps(body).encode(),headers={"Content-Type":"application/json","x-goog-api-key":GEMINI})
    with urllib.request.urlopen(req,timeout=120) as r: d=json.load(r)
    for part in d["candidates"][0]["content"]["parts"]:
        if "inlineData" in part: return base64.b64decode(part["inlineData"]["data"])
    raise Exception("no image")
def send_photo(cid,data):
    boundary="----rishu"
    body=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{cid}\r\n"
          f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"img.png\"\r\nContent-Type: image/png\r\n\r\n").encode()+data+f"\r\n--{boundary}--\r\n".encode()
    req=urllib.request.Request(f"{BASE}/sendPhoto",data=body,headers={"Content-Type":f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req,timeout=60) as r: return json.load(r)
def poll():
    off=0
    while True:
        try:
            r=api("getUpdates",{"offset":off,"timeout":25},40)
            for u in r.get("result",[]):
                off=u["update_id"]+1; m=u.get("message")
                if m and m.get("text"):
                    cid=m["chat"]["id"]
                    api("sendChatAction",{"chat_id":cid,"action":"typing"})
                    if m["text"].lower().startswith(("/image","image banao","photo banao","poster banao")):
                        try: send_photo(cid,make_image(m["text"])); continue
                        except Exception as e: api("sendMessage",{"chat_id":cid,"text":"Image nahi ban payi, phir try karo."}); continue
                    try: reply=ask(cid,m["text"])
                    except Exception as e: reply="Abhi jawab nahi de pa raha, thodi der me try karo."
                    api("sendMessage",{"chat_id":cid,"text":reply[:4000]})
        except Exception as e:
            print(e,flush=True); time.sleep(5)
class H(BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b"agent-live")
    def log_message(self,*a): pass
if __name__=="__main__":
    threading.Thread(target=poll,daemon=True).start()
    HTTPServer(("0.0.0.0",int(os.environ.get("PORT",10000))),H).serve_forever()
