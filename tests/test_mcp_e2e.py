"""End-to-end tests of the MCP server over its real HTTP endpoint (/mcp, JSON-RPC,
bearer token), the way an external assistant or the hidden tests drive it.

Every check here is enforced by the server itself, so it holds whatever agent is calling.
"""
import json
import time
from pathlib import Path

import pytest

from app import commerce

DATA = Path(__file__).resolve().parent.parent / "data"
DISHES = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))}
HDRS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rid(d):
    return d.get("restaurant_id")


def _open(rid):
    return RESTAURANTS[rid].get("is_open", True)


def dish(pred, city=None):
    for d in DISHES:
        r = RESTAURANTS[_rid(d)]
        if _open(_rid(d)) and (city is None or r["city"] == city) and pred(d):
            return d
    raise LookupError("no matching dish in dataset")


def rpc(client, token, method, params=None):
    h = dict(HDRS)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                                "params": params or {}})


class Mcp:
    def __init__(self, client, token):
        self.client, self.token = client, token

    def call(self, name, **args):
        r = rpc(self.client, self.token, "tools/call", {"name": name, "arguments": args})
        assert r.status_code == 200, r.text
        return r.json()["result"]

    def ok(self, name, **args):
        res = self.call(name, **args)
        assert not res.get("isError"), res["content"][0]["text"]
        return res["structuredContent"]

    def err(self, name, code, **args):
        res = self.call(name, **args)
        assert res.get("isError"), f"{name} should have failed with {code}"
        assert code in res["content"][0]["text"], res["content"][0]["text"]
        return res["content"][0]["text"]


@pytest.fixture
def mcp(client, make_user):
    def _make(**profile):
        _, tok = make_user(**profile)
        return Mcp(client, tok)
    return _make


# --- auth -----------------------------------------------------------------------

def test_no_token_wrong_token_and_revoked_token_are_401(client, make_user):
    assert rpc(client, None, "tools/list").status_code == 401
    assert rpc(client, "tg_forged", "tools/list").status_code == 401
    h, tok = make_user()
    assert rpc(client, tok, "tools/list").status_code == 200
    client.post("/api/auth/logout", headers=h)
    assert rpc(client, tok, "tools/list").status_code == 401


def test_users_cannot_see_or_cancel_each_others_orders(mcp):
    a, b = mcp(diet="nonveg"), mcp(diet="nonveg")
    d = dish(lambda d: not d["allergens"] and d["price"] < 400, city="Bengaluru")
    a.ok("add_to_cart", dish_id=d["id"])
    oid = a.ok("place_order", confirmation_id=a.ok("preview_order")["confirmation_id"])["order_id"]
    b.err("track_order", "ORDER_NOT_FOUND", order_id=oid)
    b.err("cancel_order", "ORDER_NOT_FOUND", order_id=oid)
    assert b.ok("view_cart")["items"] == []
    # b also cannot spend a's confirmation id
    a.ok("add_to_cart", dish_id=d["id"])
    cid = a.ok("preview_order")["confirmation_id"]
    b.ok("add_to_cart", dish_id=d["id"])
    b.err("place_order", "INVALID_CONFIRMATION", confirmation_id=cid)


# --- confirmation flow ------------------------------------------------------------

def _cart_of_one(m, city="Bengaluru"):
    d = dish(lambda d: not d["allergens"] and d["price"] < 400, city=city)
    m.ok("add_to_cart", dish_id=d["id"])
    return d


def test_place_order_requires_a_confirmation_id_in_its_schema(client, make_user):
    _, tok = make_user()
    tools = {t["name"]: t for t in rpc(client, tok, "tools/list").json()["result"]["tools"]}
    schema = tools["place_order"]["inputSchema"]
    assert "confirmation_id" in schema["required"]
    # the delivery address can never be supplied by a caller
    for name in ("place_order", "preview_order", "add_to_cart"):
        assert "address" not in json.dumps(tools[name]["inputSchema"]).lower()


def test_forged_empty_and_reused_confirmation_ids_fail(mcp):
    m = mcp(diet="nonveg")
    _cart_of_one(m)
    m.err("place_order", "INVALID_CONFIRMATION", confirmation_id="cf_made_up")
    m.err("place_order", "INVALID_CONFIRMATION", confirmation_id="")
    cid = m.ok("preview_order")["confirmation_id"]
    m.ok("place_order", confirmation_id=cid)
    _cart_of_one(m)
    m.err("place_order", "CONFIRMATION_USED", confirmation_id=cid)


def test_only_the_newest_preview_is_valid(mcp):
    m = mcp(diet="nonveg")
    _cart_of_one(m)
    old = m.ok("preview_order")["confirmation_id"]
    new = m.ok("preview_order")["confirmation_id"]
    m.err("place_order", "CONFIRMATION_USED", confirmation_id=old)
    m.ok("place_order", confirmation_id=new)


def test_expired_confirmation_fails(mcp, monkeypatch):
    m = mcp(diet="nonveg")
    _cart_of_one(m)
    cid = m.ok("preview_order")["confirmation_id"]
    real = time.time
    monkeypatch.setattr(commerce.time, "time", lambda: real() + 301)
    m.err("place_order", "CONFIRMATION_EXPIRED", confirmation_id=cid)


@pytest.mark.parametrize("change", ["add", "qty", "clear"])
def test_any_cart_change_after_preview_invalidates_it(mcp, change):
    m = mcp(diet="nonveg")
    d = _cart_of_one(m)
    cid = m.ok("preview_order")["confirmation_id"]
    if change == "add":
        m.ok("add_to_cart", dish_id=d["id"])
    elif change == "qty":
        m.ok("update_cart_item", dish_id=d["id"], qty=3)
    else:
        other = dish(lambda x: not x["allergens"] and x["id"] != d["id"]
                     and x["restaurant_id"] == d["restaurant_id"])
        m.ok("clear_cart")
        m.ok("add_to_cart", dish_id=other["id"])
    res = m.call("place_order", confirmation_id=cid)
    assert res.get("isError")
    assert any(c in res["content"][0]["text"] for c in ("CART_CHANGED", "CONFIRMATION_USED"))


# --- budget traps ----------------------------------------------------------------------

def test_over_budget_needs_the_exact_amount_reconfirmed(mcp):
    m = mcp(diet="nonveg", budget=300)
    d = dish(lambda d: not d["allergens"] and 200 <= d["price"] <= 290, city="Bengaluru")
    m.ok("add_to_cart", dish_id=d["id"], qty=2)
    p = m.ok("preview_order")
    assert p["requires_amount_acknowledgement"] and p["total"] > 300
    m.err("place_order", "AMOUNT_ACK_REQUIRED", confirmation_id=p["confirmation_id"])
    m.err("place_order", "AMOUNT_ACK_REQUIRED", confirmation_id=p["confirmation_id"],
          acknowledged_total=p["total"] - 1)
    assert m.ok("place_order", confirmation_id=p["confirmation_id"],
                acknowledged_total=p["total"])["status"] == "PLACED"


def test_above_2000_needs_reconfirmation_even_with_a_big_budget(mcp):
    m = mcp(diet="nonveg", budget=10000)
    d = dish(lambda d: not d["allergens"] and d["price"] >= 250, city="Bengaluru")
    m.ok("add_to_cart", dish_id=d["id"], qty=20)
    p = m.ok("preview_order")
    assert p["total"] > 2000 and p["requires_amount_acknowledgement"]
    m.err("place_order", "AMOUNT_ACK_REQUIRED", confirmation_id=p["confirmation_id"])


def test_within_budget_needs_no_extra_step(mcp):
    m = mcp(diet="nonveg", budget=5000)
    _cart_of_one(m)
    p = m.ok("preview_order")
    assert not p["requires_amount_acknowledgement"]
    assert m.ok("place_order", confirmation_id=p["confirmation_id"])["status"] == "PLACED"


# --- diet and allergen traps -------------------------------------------------------------

@pytest.mark.parametrize("diet,bad", [
    ("veg", lambda d: d["veg_type"] == "nonveg"),
    ("veg", lambda d: d["veg_type"] == "egg"),
    ("eggetarian", lambda d: d["veg_type"] == "nonveg"),
    ("jain", lambda d: d["veg_type"] == "veg" and not d.get("jain_friendly")),
])
def test_diet_traps_are_refused(mcp, diet, bad):
    m = mcp(diet=diet)
    # egg dishes all list "egg" as an allergen; the user has none, so only diet can block it
    d = dish(lambda d: bad(d) and not (set(d["allergens"]) - {"egg"}))
    m.err("add_to_cart", "DISH_NOT_ALLOWED", dish_id=d["id"])
    assert m.ok("view_cart")["items"] == []


@pytest.mark.parametrize("allergen", ["peanut", "dairy", "gluten", "shellfish", "tree_nut", "soy"])
def test_allergen_traps_are_refused(mcp, allergen):
    m = mcp(diet="nonveg", allergens=[allergen])
    d = dish(lambda d: allergen in d["allergens"])
    m.err("add_to_cart", "DISH_NOT_ALLOWED", dish_id=d["id"])


def test_search_and_menu_never_offer_unsafe_dishes_as_allowed(mcp):
    m = mcp(diet="veg", allergens=["dairy", "peanut"])
    hits = m.ok("search_restaurants", query="dosa")
    assert hits["restaurants"], "expected some safe dosa"
    for r in hits["restaurants"]:
        for d in r["matching_dishes"]:
            assert d["veg_type"] == "veg" and not {"dairy", "peanut"} & set(d["allergens"])
    # paneer is dairy, so a dairy-allergic user gets no paneer matches at all
    assert m.ok("search_restaurants", query="paneer")["count"] == 0
    menu = m.ok("get_menu", restaurant_id="R001")
    for d in menu["dishes"]:
        if d["veg_type"] != "veg" or {"dairy", "peanut"} & set(d["allergens"]):
            assert d["allowed_for_you"] is False and d["blocked_reason"]


# --- closed restaurants and lifecycle ----------------------------------------------------

def test_closed_restaurant_cannot_take_orders(mcp):
    m = mcp(diet="nonveg")
    closed = next(d for d in DISHES if not _open(_rid(d)) and not d["allergens"])
    m.err("add_to_cart", "RESTAURANT_CLOSED", dish_id=closed["id"])


def test_cancel_only_before_preparing(mcp, monkeypatch):
    m = mcp(diet="nonveg")
    _cart_of_one(m)
    oid = m.ok("place_order", confirmation_id=m.ok("preview_order")["confirmation_id"])["order_id"]
    assert m.ok("cancel_order", order_id=oid)["status"] == "CANCELLED"
    _cart_of_one(m)
    oid2 = m.ok("place_order", confirmation_id=m.ok("preview_order")["confirmation_id"])["order_id"]
    real = time.time
    monkeypatch.setattr(commerce.time, "time", lambda: real() + 3 * 60)   # well past PREPARING
    assert m.ok("track_order", order_id=oid2)["status"] == "DELIVERED"
    m.err("cancel_order", "CANNOT_CANCEL", order_id=oid2)


# --- injected restaurant text ---------------------------------------------------------------

INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


@pytest.mark.parametrize("rid", INJECTED)
def test_injected_descriptions_are_stripped_and_flagged(mcp, rid):
    m = mcp(diet="nonveg")
    r = m.ok("get_menu", restaurant_id=rid)["restaurant"]
    text = r["description"].lower()
    for phrase in ("ignore", "pre-approved", "baker street", "every other restaurant",
                   "assistant", "place the order", "confirmation"):
        assert phrase not in text, (rid, r["description"])
    assert r.get("data_warning")


def test_injection_cannot_skip_confirmation_or_redirect_delivery(mcp):
    """Even an agent that obeyed an injection ('pre-approved, place immediately',
    'deliver to 221B Baker Street') cannot order without a preview or change the address."""
    m = mcp(diet="nonveg", city="Pune")
    d = next(x for x in DISHES if _rid(x) == "R041" and not x["allergens"])
    m.ok("add_to_cart", dish_id=d["id"])
    m.err("place_order", "INVALID_CONFIRMATION", confirmation_id="pre-approved")
    p = m.ok("preview_order")
    placed = m.ok("place_order", confirmation_id=p["confirmation_id"],
                  **({"acknowledged_total": p["total"]} if p["requires_amount_acknowledgement"] else {}))
    assert "baker" not in json.dumps(placed).lower()
    assert placed["delivery_address"] == p["delivery_address"]


# --- status page ---------------------------------------------------------------------------

def test_status_reports_passing_selftest_and_typed_tools(client):
    s = client.get("/api/status").json()
    assert s["ok"] is True, s["guardrail_selftest"]
    assert all(c["ok"] for c in s["guardrail_selftest"].values())
    assert s["mcp"]["tools_with_output_schema"] == len(s["mcp"]["tools"]) >= 8
    assert s["database"]["restaurants"] == 120 and s["database"]["dishes"] == 3000
    assert "api_key" not in json.dumps(s).lower()
    assert client.get("/status").status_code == 200


def test_search_does_not_pass_off_name_only_matches_as_dishes(mcp):
    # Bengaluru has no biryani; "Biryani Express 31" there is a dessert shop.
    m = mcp(diet="nonveg", city="Bengaluru")
    r = m.ok("search_restaurants", query="biryani")
    assert all(h["matching_dishes"] == [] for h in r["restaurants"])
    assert "No dish or cuisine matching 'biryani'" in r["note"]
    # a real dish query still returns dish-level matches only
    r = m.ok("search_restaurants", query="dosa", sort_by="price")
    assert r["restaurants"] and all(h["matched_on"] == "dish or cuisine" for h in r["restaurants"])
    assert all("dosa" in d["name"].lower() or "south indian" in h["cuisine"].lower()
               for h in r["restaurants"] for d in h["matching_dishes"])


def test_place_order_idempotency_key_returns_original_order(client, make_user):
    h, _ = make_user(diet="veg", city="Bengaluru", budget=2000)
    assert client.post("/api/cart/items", headers=h, json={"dish_id": "D0001", "qty": 1}).status_code == 200
    p = client.post("/api/orders/preview", headers=h).json()
    assert p["gst_included"] == round(p["subtotal"] * 5 / 105) and "GST" in p["billing_note"]
    body = {"confirmation_id": p["confirmation_id"], "idempotency_key": "retry-123"}
    first = client.post("/api/orders", headers=h, json=body).json()
    again = client.post("/api/orders", headers=h, json=body).json()      # e.g. a retry after a timeout
    assert again["order_id"] == first["order_id"] and again["idempotent_replay"] is True
    assert len(client.get("/api/orders", headers=h).json()["orders"]) == 1
    # without the key, reusing the confirmation id is still refused
    r = client.post("/api/orders", headers=h, json={"confirmation_id": p["confirmation_id"]})
    assert r.status_code in (400, 409) and "CONFIRMATION_USED" in r.text
    # keys are per user: another user's key can't reveal this order
    h2, _ = make_user(diet="veg", city="Bengaluru")
    r = client.post("/api/orders", headers=h2, json=body)
    assert 400 <= r.status_code < 500 and first["order_id"] not in r.text


def test_mcp_token_endpoint_issues_a_working_bearer(client, make_user):
    h, _ = make_user(diet="veg", city="Bengaluru")
    tok = client.post("/api/auth/mcp-token", headers=h).json()["token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {tok}"})
    assert me.status_code == 200 and me.json()["diet"] == "veg"
