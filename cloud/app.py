"""Cloud Jarvis: a 24/7 WhatsApp assistant.

POST /webhook  - Meta's WhatsApp Cloud API delivers messages here (signed).
GET  /webhook  - Meta's one-time verification handshake.
/mac/*         - Mac Jarvis (scripts/whatsapp_bridge.py) pushes memory and
                 pulls queued tasks, authenticated with SYNC_TOKEN.

Only the owner's number and FRIEND_NUMBERS get replies; every other
sender is ignored. Friends get the no-tools chat brain.
"""
from __future__ import annotations

import hmac
import logging
import os
import time

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse

import agent
import store
import whatsapp

log = logging.getLogger("jarvis-cloud")
logging.basicConfig(level=logging.INFO)

OWNER_NUMBER = os.environ["OWNER_WHATSAPP"].lstrip("+")
FRIENDS = agent.parse_friends(os.environ.get("FRIEND_NUMBERS", ""))
RATE_LIMITS = {"owner": 60, "friend": 10}  # replies per sender per hour
MAX_MESSAGE_AGE_SECONDS = 10 * 60          # don't answer stale redeliveries

app = FastAPI()
_recent: dict[str, list[float]] = {}


def _rate_limited(number: str, kind: str) -> bool:
    now = time.time()
    times = [t for t in _recent.get(number, []) if now - t < 3600]
    limited = len(times) >= RATE_LIMITS[kind]
    if not limited:
        times.append(now)
    _recent[number] = times
    return limited


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/webhook")
def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
            q.get("hub.verify_token", ""), os.environ["WHATSAPP_VERIFY_TOKEN"]):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


@app.post("/webhook")
async def incoming(request: Request, background: BackgroundTasks,
                   x_hub_signature_256: str | None = Header(default=None)):
    body = await request.body()
    if not whatsapp.signature_ok(body, x_hub_signature_256):
        raise HTTPException(401)
    data = await request.json()
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []) or []:
                background.add_task(_handle, msg)
    return {"ok": True}  # answer Meta fast; the reply is sent in the background


def _handle(msg: dict) -> None:
    number = msg.get("from", "")
    if number == OWNER_NUMBER:
        kind = "owner"
    elif number in FRIENDS:
        kind = "friend"
    else:
        return  # strangers get nothing
    if not store.first_time_seen(msg.get("id", "")):
        return
    if time.time() - int(msg.get("timestamp", "0")) > MAX_MESSAGE_AGE_SECONDS:
        return
    whatsapp.mark_read(msg["id"])
    if msg.get("type") != "text":
        if kind == "owner":
            whatsapp.send_text(number, "I can only read text messages for now.")
        return
    text = msg["text"]["body"].strip()
    if not text or _rate_limited(number, kind):
        return
    try:
        if kind == "owner":
            reply = agent.owner_reply(number, text)
        else:
            reply = agent.friend_reply(number, FRIENDS[number], text)
    except Exception:
        log.exception("reply failed")
        if kind == "owner":
            whatsapp.send_text(number, "Something went wrong on my end - try again in a minute.")
        return
    whatsapp.send_text(number, reply)
    store.record(number, text, reply)


# ---------- Mac Jarvis sync ----------

def _check_sync(authorization: str | None) -> None:
    expected = f"Bearer {os.environ['SYNC_TOKEN']}"
    if not authorization or not hmac.compare_digest(authorization, expected):
        raise HTTPException(401)
    store.put("mac_last_seen", time.time())


@app.post("/mac/memory")
async def mac_memory(request: Request, authorization: str | None = Header(default=None)):
    _check_sync(authorization)
    facts = (await request.json()).get("facts", [])
    store.put("memory", [{"topic": f["topic"], "fact": f["fact"]} for f in facts])
    return {"ok": True, "facts": len(facts)}


@app.get("/mac/tasks")
def mac_tasks(authorization: str | None = Header(default=None)):
    _check_sync(authorization)
    return {"tasks": store.queued_tasks()}


@app.post("/mac/tasks/{task_id}/done")
async def mac_task_done(task_id: str, request: Request, authorization: str | None = Header(default=None)):
    _check_sync(authorization)
    result = (await request.json()).get("result", "")
    if not store.finish_task(task_id, result):
        raise HTTPException(404)
    return {"ok": True}
