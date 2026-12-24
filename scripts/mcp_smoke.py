"""Smoke-test a deployed (or local) Twiggy MCP server with the official MCP client.

Usage: python scripts/mcp_smoke.py [BASE_URL]   (default http://127.0.0.1:8000)
"""
import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")


async def main():
    async with httpx.AsyncClient(trust_env=False, timeout=30) as h:
        token = (await h.post(f"{BASE}/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})).json()["token"]
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=30) as http:
        async with streamable_http_client(f"{BASE}/mcp", http_client=http) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = await s.list_tools()
                print("tools:", [t.name for t in tools.tools])
                print("has output schemas:", all(t.outputSchema for t in tools.tools))
                res = await s.call_tool("search_restaurants", {"query": "paneer", "max_price": 300, "min_spice": 2})
                sc = res.structuredContent
                print("search hidden_unsafe:", sc["hidden_unsafe_dishes"], "restaurants:", len(sc["restaurants"]))
                dish = sc["restaurants"][0]["matching_dishes"][0]
                print("first dish:", dish["name"], dish["price"], dish["diet"], dish["spice_level"], dish["eta_minutes"])
                print(json.dumps((await s.call_tool("add_to_cart", {"dish_id": dish["dish_id"], "quantity": 1})).structuredContent["message"]))
                bad = await s.call_tool("place_order", {"confirmation_id": "cnf_fake"})
                print("place without preview -> isError:", bad.isError, bad.content[0].text)
                pv = (await s.call_tool("preview_order", {})).structuredContent
                print("preview:", pv["confirmation_id"][:10], pv["cart"]["total"], pv["warnings"])
                order = await s.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})
                print("place ->", order.isError, order.structuredContent and order.structuredContent["status"])
                again = await s.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})
                print("reuse ->", again.isError, again.content[0].text)
                oid = order.structuredContent["order_id"]
                await asyncio.sleep(3)
                print("track ->", (await s.call_tool("track_order", {"order_id": oid})).structuredContent["status"])

asyncio.run(main())
