"""WhatsApp Business Cloud API (Meta's official API): verify incoming
webhooks and send text replies."""
from __future__ import annotations

import hashlib
import hmac
import os

import requests

GRAPH = "https://graph.facebook.com/v23.0"
MAX_LEN = 4000  # WhatsApp caps a text body at 4096 chars


def signature_ok(body: bytes, header: str | None) -> bool:
    """Meta signs every webhook POST with the app secret (X-Hub-Signature-256).
    Anything unsigned or mis-signed is not from Meta and is dropped."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(os.environ["WHATSAPP_APP_SECRET"].encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def send_text(to: str, text: str) -> None:
    text = text.strip() or "(no reply)"
    chunks = [text[i:i + MAX_LEN] for i in range(0, len(text), MAX_LEN)]
    for chunk in chunks:
        r = requests.post(
            f"{GRAPH}/{os.environ['WHATSAPP_PHONE_NUMBER_ID']}/messages",
            headers={"Authorization": f"Bearer {os.environ['WHATSAPP_TOKEN']}"},
            json={"messaging_product": "whatsapp", "to": to.lstrip("+"), "type": "text",
                  "text": {"body": chunk, "preview_url": False}},
            timeout=30,
        )
        r.raise_for_status()


def mark_read(message_id: str) -> None:
    """Blue ticks, so the sender knows Jarvis saw it while it thinks."""
    try:
        requests.post(
            f"{GRAPH}/{os.environ['WHATSAPP_PHONE_NUMBER_ID']}/messages",
            headers={"Authorization": f"Bearer {os.environ['WHATSAPP_TOKEN']}"},
            json={"messaging_product": "whatsapp", "status": "read", "message_id": message_id},
            timeout=15,
        )
    except requests.RequestException:
        pass
