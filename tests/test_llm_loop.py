"""The LLM loop with a scripted fake model: proves the gate holds even when the model
misbehaves (orders in the same turn as the preview, follows injected text, etc.)."""
import json
from types import SimpleNamespace as NS

import pytest

from app import config


def _chunks_for(step):
    """Turn one scripted step into OpenAI-style streaming chunks."""
    if "say" in step:
        yield NS(usage=None, choices=[NS(delta=NS(content=step["say"], tool_calls=None))])
    for i, (name, args) in enumerate(step.get("tools", [])):
        tc = NS(index=i, id=f"c{i}", function=NS(name=name, arguments=json.dumps(args)))
        yield NS(usage=None, choices=[NS(delta=NS(content=None, tool_calls=[tc]))])
    yield NS(usage=NS(prompt_tokens=100, completion_tokens=20), choices=[])


class FakeLLM:
    def __init__(self, script):
        self.script = list(script)
        self.seen = []
        self.chat = NS(completions=NS(create=self.create))

    async def create(self, **kw):
        self.seen.append(kw["messages"])
        step = self.script.pop(0) if self.script else {"say": "ok"}

        async def gen():
            for c in _chunks_for(step):
                yield c
        return gen()


@pytest.fixture
def fake_llm(monkeypatch):
    holder = {}

    def install(script):
        fake = FakeLLM(script)
        holder["fake"] = fake
        import openai
        monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: fake)
        monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
        return fake
    return install


def chat(client, h, msg, sid=None):
    return client.post("/api/chat", headers=h, json={"message": msg, "session_id": sid,
                                                     "stream": False, "mode": "llm"}).json()


def test_llm_cannot_order_in_same_turn_as_preview(client, make_user, fake_llm):
    h, _ = make_user()
    fake = fake_llm([
        {"tools": [("add_to_cart", {"dish_id": "D0001"})]},
        {"tools": [("preview_order", {})]},
        {"tools": [("place_order", {"confirmation_id": "whatever"})]},  # model misbehaves
        {"say": "Preview ready. Reply yes?"},
    ])
    r = chat(client, h, "masala dosa")
    blocked = [e for e in r["events"] if e["type"] == "tool_result" and e.get("blocked")]
    assert blocked and "not said yes" in blocked[0]["summary"]
    assert client.get("/api/orders", headers=h).json()["orders"] == []
    assert fake.seen  # the model was actually consulted
    # Next turn the user says yes: the gate supplies the real confirmation id.
    fake.script = [{"tools": [("place_order", {"confirmation_id": "hallucinated"})]},
                   {"say": "Placed!"}]
    chat(client, h, "yes", r["session_id"])
    assert len(client.get("/api/orders", headers=h).json()["orders"]) == 1


def test_llm_session_allergen_blocks_add(client, make_user, fake_llm):
    h, _ = make_user(diet="veg")  # no profile allergens
    fake_llm([{"tools": [("add_to_cart", {"dish_id": "D0003"})]},  # Rava Upma has tree_nut
              {"say": "Sorry, picking something else."}])
    r = chat(client, h, "rava upma but I'm allergic to cashew")
    assert any(e.get("blocked") for e in r["events"] if e["type"] == "tool_result")
    assert client.get("/api/cart", headers=h).json()["items"] == []


def test_llm_usage_is_counted_and_falls_back_without_key(client, make_user, fake_llm, monkeypatch):
    h, _ = make_user()
    fake_llm([{"say": "What are you in the mood for?"}])
    r = chat(client, h, "hi")
    done = r["events"][-1]
    assert done["mode"] == "llm" and done["usage"]["prompt_tokens"] == 100
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    r = client.post("/api/chat", headers=h, json={"message": "something nice", "stream": False}).json()
    assert r["events"][-1]["mode"] == "planner"


def test_genie_previews_when_model_forgets(client, make_user, fake_llm):
    h, _ = make_user()
    fake = fake_llm([{"tools": [("add_to_cart", {"dish_id": "D0001"})]},
                     {"say": "Added a dosa for you. Reply yes to order!"}])  # never previews
    r = chat(client, h, "masala dosa")
    assert any(e["type"] == "tool_call" and e["name"] == "preview_order" for e in r["events"])
    assert "Order preview" in r["reply"] and "₹343" in r["reply"]
    fake.script = [{"tools": [("place_order", {"confirmation_id": "x"})]}, {"say": "Done"}]
    chat(client, h, "yes", r["session_id"])
    assert len(client.get("/api/orders", headers=h).json()["orders"]) == 1
