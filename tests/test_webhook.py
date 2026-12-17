from fastapi.testclient import TestClient

from app.main import create_app


def payload(msg_id, sender, text=None, image_caption=None):
    msg = {"id": msg_id, "from": sender, "timestamp": "0"}
    if text is not None:
        msg |= {"type": "text", "text": {"body": text}}
    else:
        msg |= {"type": "image", "image": {"id": "media-1", "caption": image_caption or ""}}
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "0", "changes": [{"field": "messages", "value": {"messages": [msg]}}]}]}


def client(make_agent, scripts):
    return TestClient(create_app(make_agent(scripts)))


def test_verification_handshake(make_agent):
    c = client(make_agent, {})
    ok = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "change-me", "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "wrong"}).status_code == 403


def test_text_message_is_answered_once_even_if_redelivered(make_agent):
    c = client(make_agent, {"555": [[{"say": "Hi! How can I help?"}]]})
    first = c.post("/webhook", json=payload("wamid.1", "555", text="hi")).json()
    retry = c.post("/webhook", json=payload("wamid.1", "555", text="hi")).json()
    assert first["replies"] == {"555": ["Hi! How can I help?"]}
    assert retry["replies"] == {}  # duplicate delivery ignored


def test_image_goes_to_review_queue(make_agent, store):
    c = client(make_agent, {"555": [[{"say": "Thanks, the team will check it."}]]})
    c.post("/webhook", json=payload("wamid.2", "555", image_caption="receipt"))
    assert store.reviews("555") == [("image", "receipt")]


def test_staff_endpoint_requires_token_and_valid_state(make_agent):
    c = client(make_agent, {"555": [[{"say": "hi"}]]})
    c.post("/webhook", json=payload("wamid.3", "555", text="hi"))
    assert c.post("/staff/payments/555/verify").status_code == 401
    assert c.post("/staff/payments/555/verify", headers={"x-staff-token": "change-me"}).status_code == 409
