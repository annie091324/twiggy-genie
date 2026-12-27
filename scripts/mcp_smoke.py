"""Drive the Twiggy MCP server with the official MCP Python SDK client.

    python scripts/mcp_smoke.py http://localhost:8000
"""
import asyncio
import sys

import httpx
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main(base: str) -> None:
    token = httpx.post(f"{base}/api/eval/token", json={"diet": "veg", "allergens": ["peanut"],
                                                       "city": "Bengaluru", "budget": 500}).json()["token"]
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with streamable_http_client(f"{base}/mcp", http_client=http) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                print("tools:", [t.name for t in tools])
                r = await s.call_tool("search_restaurants", {"query": "dosa", "max_price": 300})
                print("search:", r.structured_content["count"], "restaurants")
                r = await s.call_tool("add_to_cart", {"dish_id": "D0002"})
                print("add nonveg for veg user -> isError:", r.is_error, r.content[0].text[:90])
                r = await s.call_tool("add_to_cart", {"dish_id": "D0001"})
                print("add D0001 -> total", r.structured_content["total"])
                r = await s.call_tool("place_order", {"confirmation_id": "made-up"})
                print("place without preview -> isError:", r.is_error)
                p = (await s.call_tool("preview_order", {})).structured_content
                r = await s.call_tool("place_order", {"confirmation_id": p["confirmation_id"]})
                print("place with preview ->", r.structured_content["order_id"], r.structured_content["status"])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"))
