"""FastAPI app: a WhatsApp Cloud API-shaped webhook plus one staff endpoint.

Sending replies back through the Graph API is out of scope here: replies are
returned in the HTTP response and logged, which is enough to drive the agent
locally (see README). Inbound message IDs are de-duplicated because WhatsApp
retries webhooks, and answering a retry twice is a classic production bug.

Run:  uvicorn app.main:app --reload
"""

import hashlib
import hmac
import logging
import os

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.agent import Agent
from app.catalog import Catalog
from app.llm import LLM, ScriptedLLM, make_llm
from app.scripts import load_cases, script_for
from app.store import Store

log = logging.getLogger("agent")


def default_llm() -> LLM:
    llm = make_llm()
    if isinstance(llm, ScriptedLLM):
        # Offline demo: each eval case is replayable by messaging from its phone number.
        for case in load_cases():
            llm.add_script(case["customer"], script_for(case))
    return llm


def create_app(agent: Agent | None = None) -> FastAPI:
    agent = agent or Agent(Store(os.environ.get("DATABASE_PATH", "agent.db")), Catalog.load(), default_llm())
    app = FastAPI(title="WhatsApp sales agent")
    verify_token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "change-me")
    app_secret = os.environ.get("WHATSAPP_APP_SECRET", "")
    staff_token = os.environ.get("STAFF_TOKEN", "change-me")

    @app.get("/webhook", response_class=PlainTextResponse)
    def verify(
        mode: str = Query("", alias="hub.mode"),
        token: str = Query("", alias="hub.verify_token"),
        challenge: str = Query("", alias="hub.challenge"),
    ):
        if mode == "subscribe" and hmac.compare_digest(token, verify_token):
            return challenge
        raise HTTPException(403, "verification failed")

    @app.post("/webhook")
    async def receive(request: Request, x_hub_signature_256: str = Header("")):
        body = await request.body()
        if app_secret:
            expected = "sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, x_hub_signature_256):
                raise HTTPException(401, "bad signature")
        payload = await request.json()

        replies: dict[str, list[str]] = {}
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                for msg in change.get("value", {}).get("messages", []):
                    if not agent.store.mark_inbound_processed(msg["id"]):
                        log.info("duplicate delivery of %s ignored", msg["id"])
                        continue
                    sender = msg["from"]
                    if msg.get("type") == "text":
                        result = agent.handle_text(sender, msg["text"]["body"])
                    elif msg.get("type") == "image":
                        result = agent.handle_image(sender, msg.get("image", {}).get("caption", ""))
                    else:
                        continue  # audio, stickers, etc.: out of scope
                    for reply in result.replies:
                        log.info("-> %s: %s", sender, reply)  # a real deployment sends via the Graph API here
                    replies.setdefault(sender, []).extend(result.replies)
        # Always 200 for well-formed payloads so WhatsApp does not retry.
        return {"status": "ok", "replies": replies}

    @app.post("/staff/payments/{conversation_id}/verify")
    def verify_payment(conversation_id: str, x_staff_token: str = Header("")):
        if not hmac.compare_digest(x_staff_token, staff_token):
            raise HTTPException(401, "staff token required")
        try:
            result = agent.verify_payment(conversation_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"state": result.state.value, "replies": result.replies}

    return app


app = create_app()
