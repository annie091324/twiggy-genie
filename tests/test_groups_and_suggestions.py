"""Group orders (bonus) and weather-aware suggestions."""
from datetime import datetime

from app import weather

REST = "R001"  # Bengaluru, open: has veg (D0001) and non-veg (D0002) dishes


def _new(client, make_user, **profile):
    h, _ = make_user(**profile)
    return h


def test_group_order_end_to_end(client, make_user):
    host = _new(client, make_user, diet="veg", city="Bengaluru", budget=2000)
    friend = _new(client, make_user, diet="nonveg", city="Bengaluru")
    g = client.post("/api/groups", headers=host, json={"restaurant_id": REST}).json()
    code = g["code"]
    assert len(code) == 8 and g["is_host"] and g["share_path"].endswith(code)

    # each member adds with their own account; the friend may pick non-veg, the veg host may not
    assert client.put(f"/api/groups/{code}/items", headers=host, json={"dish_id": "D0001", "qty": 1}).status_code == 200
    assert client.put(f"/api/groups/{code}/items", headers=host, json={"dish_id": "D0002", "qty": 1}).status_code == 400
    v = client.put(f"/api/groups/{code}/items", headers=friend, json={"dish_id": "D0002", "qty": 2}).json()
    assert not v["is_host"] and len(v["members"]) == 2 and {i["name"] for m in v["members"] for i in m["items"]} == {d["name"] for d in v["menu"] if d["dish_id"] in ("D0001", "D0002")} and v["total"] == 343 + 2 * 286
    friend_view = client.get(f"/api/groups/{code}", headers=friend).json()
    assert any(not d["allowed_for_you"] for d in client.get(f"/api/groups/{code}", headers=host).json()["menu"])
    assert all(d["allowed_for_you"] for d in friend_view["menu"] if d["dish_id"] == "D0002")

    # only the host checks out; the friend's non-veg line is checked against the friend, not the host
    assert client.post(f"/api/groups/{code}/checkout", headers=friend).status_code == 403
    cart = client.post(f"/api/groups/{code}/checkout", headers=host).json()
    assert cart["total"] == 343 + 2 * 286 and not [w for w in cart["warnings"] if w.startswith("BLOCKED")]

    # ordering still needs the normal preview and confirmation
    p = client.post("/api/orders/preview", headers=host).json()
    o = client.post("/api/orders", headers=host, json={"confirmation_id": p["confirmation_id"]}).json()
    assert o["status"] == "PLACED" and o["total"] == 343 + 2 * 286

    # the group is closed after checkout
    assert client.put(f"/api/groups/{code}/items", headers=friend, json={"dish_id": "D0001", "qty": 1}).status_code == 400


def test_group_respects_each_members_allergens_and_restaurant(client, make_user):
    host = _new(client, make_user, diet="nonveg", city="Bengaluru")
    friend = _new(client, make_user, diet="veg", allergens=["peanut"], city="Bengaluru")
    code = client.post("/api/groups", headers=host, json={"restaurant_id": "R007"}).json()["code"]
    menu = client.get(f"/api/groups/{code}", headers=friend).json()["menu"]
    peanut = next(d for d in menu if "peanut" in d["allergens"])
    assert peanut["allowed_for_you"] is False
    r = client.put(f"/api/groups/{code}/items", headers=friend, json={"dish_id": peanut["dish_id"], "qty": 1})
    assert r.status_code == 400 and "DISH_NOT_ALLOWED" in r.text
    # a dish from another restaurant can't be slipped in
    r = client.put(f"/api/groups/{code}/items", headers=friend, json={"dish_id": "D0001", "qty": 1})
    assert r.status_code == 404
    assert client.get("/api/groups/NOPE1234", headers=friend).status_code == 404


def test_closed_restaurant_cannot_host_a_group(client, make_user):
    host = _new(client, make_user, diet="nonveg", city="Bengaluru")
    r = client.post("/api/groups", headers=host, json={"restaurant_id": "R013"})
    assert r.status_code == 400 and "RESTAURANT_CLOSED" in r.text


def test_suggestions_by_time_and_weather(monkeypatch):
    monkeypatch.setattr(weather, "current_weather", lambda city: {"temp_c": 24, "condition": "rain", "source": "test"})
    s = weather.suggestions("Mumbai", datetime(2026, 7, 1, 17, 30, tzinfo=weather.IST))
    assert s["period"] == "evening snack" and "raining" in s["headline"] and s["chips"][0] == "something hot and spicy"
    monkeypatch.setattr(weather, "current_weather", lambda city: None)   # offline: time of day only
    s = weather.suggestions("Delhi", datetime(2026, 7, 1, 8, 0, tzinfo=weather.IST))
    assert s["period"] == "breakfast" and s["weather"] is None and "idli sambar" in s["chips"]


def test_suggestions_endpoint(client, make_user, monkeypatch):
    monkeypatch.setenv("WEATHER", "off")
    h = _new(client, make_user, city="Chennai")
    s = client.get("/api/suggestions", headers=h).json()
    assert "Chennai" in s["headline"] and len(s["chips"]) >= 3
