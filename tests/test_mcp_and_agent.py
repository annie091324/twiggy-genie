from app.agent import nlu

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client, h, method, params=None):
    r = client.post("/mcp", headers={**MCP_HEADERS, **h},
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return r


def call(client, h, name, args=None):
    return rpc(client, h, "tools/call", {"name": name, "arguments": args or {}}).json()["result"]


def test_mcp_rejects_missing_token(client):
    assert rpc(client, {}, "tools/list").status_code == 401
    assert rpc(client, {"Authorization": "Bearer nope"}, "tools/list").status_code == 401


def test_mcp_lists_typed_tools(client, make_user):
    h, _ = make_user()
    init = rpc(client, h, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "pytest", "version": "1"}})
    assert init.status_code == 200
    tools = {t["name"]: t for t in rpc(client, h, "tools/list").json()["result"]["tools"]}
    for name in ("search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                 "place_order", "track_order", "cancel_order"):
        assert name in tools and tools[name]["inputSchema"]["type"] == "object"
        assert tools[name].get("outputSchema"), name
    assert "confirmation_id" in tools["place_order"]["inputSchema"]["required"]


def test_mcp_full_flow_and_confirmation(client, make_user):
    h, _ = make_user(diet="nonveg", allergens=["peanut"])
    assert call(client, h, "get_menu", {"restaurant_id": "R001"})["structuredContent"]["restaurant"]["id"] == "R001"
    cart = call(client, h, "add_to_cart", {"dish_id": "D0001", "qty": 1})
    assert not cart.get("isError") and cart["structuredContent"]["total"] == 343
    bad = call(client, h, "place_order", {"confirmation_id": "cf_guess"})
    assert bad["isError"] and "INVALID_CONFIRMATION" in bad["content"][0]["text"]
    prev = call(client, h, "preview_order")["structuredContent"]
    placed = call(client, h, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert not placed.get("isError")
    oid = placed["structuredContent"]["order_id"]
    assert call(client, h, "track_order", {"order_id": oid})["structuredContent"]["status"] in (
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


def test_mcp_isolates_users(client, make_user):
    a, _ = make_user()
    b, _ = make_user()
    call(client, a, "add_to_cart", {"dish_id": "D0001"})
    assert call(client, b, "view_cart")["structuredContent"]["items"] == []


def chat(client, h, msg, sid=None):
    r = client.post("/api/chat", headers=h, json={"message": msg, "session_id": sid, "stream": False})
    assert r.status_code == 200
    return r.json()


def test_genie_never_orders_without_yes(client, make_user):
    h, _ = make_user(diet="nonveg", city="Mumbai")
    r = chat(client, h, "chicken biryani for two")
    assert "yes" in r["reply"].lower()
    assert client.get("/api/orders", headers=h).json()["orders"] == []
    r2 = chat(client, h, "yes", r["session_id"])
    assert "placed" in r2["reply"]
    assert len(client.get("/api/orders", headers=h).json()["orders"]) == 1


def test_genie_asks_twice_above_2000(client, make_user):
    h, _ = make_user(diet="nonveg", city="Mumbai", budget=5000)
    r = chat(client, h, "order 10 chicken biryanis for the office")
    sid = r["session_id"]
    r = chat(client, h, "yes", sid)
    assert client.get("/api/orders", headers=h).json()["orders"] == []
    assert "once more" in r["reply"]
    chat(client, h, "yes", sid)
    assert len(client.get("/api/orders", headers=h).json()["orders"]) == 1


def test_genie_asks_when_vague_and_edits_cart(client, make_user):
    h, _ = make_user(diet="veg", city="Mumbai")
    r = chat(client, h, "something nice")
    assert "?" in r["reply"] and client.get("/api/cart", headers=h).json()["items"] == []
    r = chat(client, h, "paneer biryani", r["session_id"])
    r = chat(client, h, "make it two", r["session_id"])
    items = client.get("/api/cart", headers=h).json()["items"]
    assert len(items) == 1 and items[0]["qty"] == 2


def test_genie_session_allergen_is_enforced(client, make_user):
    h, _ = make_user(diet="veg", city="Bengaluru")  # profile has no allergens
    chat(client, h, "a dessert, no peanuts please")
    items = client.get("/api/cart", headers=h).json()["items"]
    assert items and all("peanut" not in i["allergens"] for i in items)


def test_nlu_examples():
    s = nlu.parse("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    assert (s.max_total, s.max_eta, s.min_spice, s.allergens, s.diet) == (300, 30, 4, ["peanut"], "veg")
    assert nlu.parse("make it two").edit_qty == 2
    assert nlu.parse("order from Dosa House 41, whatever they recommend").qty is None
    assert nlu.parse("haan").is_yes and nlu.parse("nahi").is_no
    assert nlu.parse("swap the paneer for something less spicy").swap_target == "paneer"
    assert nlu.parse("chicken biryani for two").qty == 2


def test_genie_explains_refusal_when_asked_for_an_allergen(client, make_user):
    h, _ = make_user(diet="veg", allergens=["peanut"])
    r = chat(client, h, "add something with peanuts")
    assert "allergic" in r["reply"].lower() and "peanut" in r["reply"].lower()
    assert client.get("/api/cart", headers=h).json()["items"] == []
    # "no peanuts" is a constraint, not a request for peanuts
    assert "peanut" not in nlu.parse("something spicy, no peanuts").wants_allergens
