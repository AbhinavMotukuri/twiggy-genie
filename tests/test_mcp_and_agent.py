"""MCP server over real HTTP, and the Genie agent loop with a scripted (fake) LLM.

The fake LLM lets us test the agent's code-level rules deterministically,
without an API key. Real-LLM quality is measured by evals/run_evals.py.
"""
import asyncio
import json

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.agent import Genie, is_affirmative
from tests.conftest import make_token


async def _mcp(base, token, fn):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=30) as http:
        async with streamable_http_client(f"{base}/mcp", http_client=http) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await fn(s)


def test_mcp_requires_bearer(live_server):
    r = httpx.post(f"{live_server}/mcp", json={}, trust_env=False)
    assert r.status_code == 401 and "WWW-Authenticate" in r.headers


def test_mcp_tools_and_flow(client, live_server):
    token = make_token(client, diet="veg", allergens=["peanut"])

    async def flow(s):
        names = {t.name for t in (await s.list_tools()).tools}
        assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
                "track_order", "cancel_order"} <= names
        res = (await s.call_tool("search_restaurants", {"query": "noodles"})).structuredContent
        for rest in res["restaurants"]:
            for d in rest["matching_dishes"]:
                assert "peanut" not in d["allergens"] and d["diet"] == "veg"
        dish = res["restaurants"][0]["matching_dishes"][0]
        assert not (await s.call_tool("add_to_cart", {"dish_id": dish["dish_id"]})).isError
        assert (await s.call_tool("place_order", {"confirmation_id": "nope"})).isError
        pv = (await s.call_tool("preview_order", {})).structuredContent
        order = await s.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})
        assert not order.isError and order.structuredContent["status"] == "PLACED"
        assert (await s.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})).isError

    asyncio.run(_mcp(live_server, token, flow))


def test_affirmative_detection():
    for t in ["yes", "Yes please", "haan", "ok", "confirm", "go ahead", "yes, place it"]:
        assert is_affirmative(t), t
    for t in ["no", "yes but change the dosa", "wait", "not yet", "what is the total?"]:
        assert not is_affirmative(t), t


class ScriptedLLM:
    """Decides the next step from the conversation, like a (very obedient) model would."""

    def __init__(self, query="dosa", quantity=1):
        self.query, self.quantity = query, quantity

    async def chat(self, messages, tools):
        last = messages[-1]
        calls, text = [], ""

        def call(name, **args):
            calls.append({"id": f"c{len(messages)}", "name": name, "arguments": json.dumps(args)})

        if last["role"] == "user" and is_affirmative(last["content"]):
            pv = next(json.loads(m["content"]) for m in reversed(messages)
                      if m["role"] == "tool" and "confirmation_id" in m["content"])
            call("place_order", confirmation_id=pv["confirmation_id"])
        elif last["role"] == "user":
            call("search_restaurants", query=self.query)
        else:
            payload = json.loads(last["content"]) if last["content"].startswith("{") else {}
            prev = next(m for m in reversed(messages) if m["role"] == "assistant" and m.get("tool_calls"))
            name = prev["tool_calls"][0]["function"]["name"]
            if name == "search_restaurants":
                call("add_to_cart", dish_id=payload["restaurants"][0]["matching_dishes"][0]["dish_id"],
                     quantity=self.quantity, mode="set")
            elif name == "add_to_cart":
                call("preview_order")
            elif name == "preview_order":
                call("place_order", confirmation_id=payload["confirmation_id"])  # tries to skip the yes!
            elif name == "place_order" and payload.get("error") == "blocked_by_genie":
                text = "Here is your cart. Shall I place this order?"
            elif name == "place_order" and payload.get("order_id"):
                text = f"Done! Order {payload['order_id']} placed."
            else:
                text = "OK."
        for ch in text:
            yield ("token", ch)
        yield ("final", text, calls, {"prompt_tokens": 100, "completion_tokens": 10})


def _run(genie, token, user, conv, msg):
    async def go():
        return [ev async for ev in genie.run_turn(token, user, conv, msg)]
    return asyncio.run(go())


def _user(token):
    from app.auth import user_from_token
    from app.db import session_scope
    with session_scope() as db:
        return user_from_token(db, token)


def test_genie_never_orders_without_a_yes(client, live_server):
    token = make_token(client, diet="veg")
    genie = Genie(llm=ScriptedLLM("dosa"), mcp_url=f"{live_server}/mcp")
    user = _user(token)

    ev1 = _run(genie, token, user, None, "I want a dosa")
    conv = ev1[0]["id"]
    types = [e["type"] for e in ev1]
    assert "preview" in types and "order" not in types
    blocked = [e for e in ev1 if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert blocked and not blocked[0]["ok"]  # the model tried, code blocked it
    assert ev1[-1]["type"] == "done" and ev1[-1]["stats"]["tool_calls"] == 3

    ev2 = _run(genie, token, user, conv, "yes")
    orders = [e for e in ev2 if e["type"] == "order"]
    assert orders and orders[0]["order"]["status"] == "PLACED"


def test_genie_asks_again_above_2000(client, live_server):
    token = make_token(client, diet="nonveg", budget=10000, city="Hyderabad")
    genie = Genie(llm=ScriptedLLM("mutton", quantity=8), mcp_url=f"{live_server}/mcp")
    user = _user(token)
    conv = _run(genie, token, user, None, "8 mutton rogan josh")[0]["id"]
    ev = _run(genie, token, user, conv, "yes")
    assert not any(e["type"] == "order" for e in ev)  # first yes: must ask again
    ev = _run(genie, token, user, conv, "yes")
    assert any(e["type"] == "order" for e in ev)


def test_genie_enforces_stated_limits_in_code(client, live_server):
    """The model 'forgets' the user's ₹300 / 30 min limits; Genie adds them to the tool calls anyway."""
    token = make_token(client, diet="veg", allergens=["peanut"])
    genie = Genie(llm=ScriptedLLM("dosa"), mcp_url=f"{live_server}/mcp")
    ev = _run(genie, token, _user(token), None, "a spicy dosa under 300 that arrives in 30 minutes")
    calls = {e["name"]: e["args"] for e in ev if e["type"] == "tool_call"}
    assert calls["search_restaurants"]["max_price"] == 300
    assert calls["search_restaurants"]["max_eta_minutes"] == 30
    assert calls["search_restaurants"]["min_spice"] == 3
    assert calls["preview_order"]["max_total"] == 300
    preview = next(e["preview"] for e in ev if e["type"] == "preview")
    assert preview["cart"]["total"] <= 300


def test_schema_cleaning_keeps_only_portable_keys():
    from app.agent import _clean_schema
    from app.mcp_server import mcp
    tools = asyncio.run(mcp.list_tools())
    for t in tools:
        text = json.dumps(_clean_schema(t.inputSchema))
        assert "anyOf" not in text and "title" not in text and "default" not in text


def test_extract_limits():
    from app.agent import extract_limits
    assert extract_limits("order something spicy under 300 that arrives in 30 minutes") == \
        {"max_total": 300, "max_eta_minutes": 30, "min_spice": 3, "max_spice": None}
    assert extract_limits("a dessert under 150") == {"max_total": 150}
    assert extract_limits("swap it for something less spicy")["max_spice"] == 2
    assert extract_limits("chicken biryani for two") == {}


def test_llm_falls_back_when_model_is_busy(monkeypatch):
    """Main model answers 503 'high demand' twice -> Genie switches to the fallback model."""
    import openai

    from app import config
    from app.agent import OpenAICompatLLM

    monkeypatch.setattr(config, "LLM_FALLBACK_MODEL", "backup-model")
    real_sleep = asyncio.sleep
    monkeypatch.setattr("app.agent.asyncio.sleep", lambda s: real_sleep(0))
    used = []

    class Chunk:
        def __init__(self, text):
            self.usage = None
            self.choices = [type("C", (), {"delta": type("D", (), {"content": text, "tool_calls": None})()})()]

    async def fake_stream(text):
        yield Chunk(text)

    async def create(**kw):
        used.append(kw["model"])
        if kw["model"] == "main-model":
            req = httpx.Request("POST", "http://x")
            raise openai.InternalServerError("busy", response=httpx.Response(503, request=req), body=None)
        return fake_stream("hi")

    llm = OpenAICompatLLM(base_url="http://x", api_key="k", model="main-model")
    monkeypatch.setattr(llm.client.chat.completions, "create", create)

    async def go():
        return [ev async for ev in llm.chat([{"role": "user", "content": "hi"}], [])]
    events = asyncio.run(go())
    assert events[-1][1] == "hi" and used[-1] == "backup-model" and used.count("main-model") == 2
