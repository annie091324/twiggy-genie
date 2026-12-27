"""Group orders: the host opens a group at one restaurant and shares a link; each friend signs
in with their own account and adds dishes, which are checked against *their* diet and
allergens. The host then moves everything into their cart and confirms through the normal
preview_order -> "yes" -> place_order flow, which re-checks every line against the friend
who chose it.
"""
import json
import secrets
import time

from . import config
from .auth import get_profile
from .commerce import MAX_QTY_PER_ITEM, CommerceError, _cart_summary, _dish, _get_restaurant
from .db import tx
from .guardrails import dish_block_reason

GROUP_TTL_SECONDS = 6 * 3600
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O/1/I/L


def _new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def _load(con, code: str):
    g = con.execute("SELECT * FROM group_orders WHERE code=?", ((code or "").strip().upper(),)).fetchone()
    if not g:
        raise CommerceError("GROUP_NOT_FOUND", "No group order with that code.")
    if g["status"] == "OPEN" and g["expires_at"] < time.time():
        raise CommerceError("GROUP_EXPIRED", "This group order has expired. Ask the host to start a new one.")
    return g


def create_group(host_id: str, restaurant_id: str) -> dict:
    with tx() as con:
        rest = _get_restaurant(con, (restaurant_id or "").upper())
        if not rest["is_open"]:
            raise CommerceError("RESTAURANT_CLOSED", f"{rest['name']} is closed and cannot take orders right now.")
        code, now = _new_code(), time.time()
        con.execute("INSERT INTO group_orders (code, host_user_id, restaurant_id, status, created_at, expires_at) "
                    "VALUES (?,?,?,?,?,?)", (code, host_id, rest["id"], "OPEN", now, now + GROUP_TTL_SECONDS))
    return view_group(code, host_id)


def view_group(code: str, user_id: str) -> dict:
    with tx() as con:
        g = _load(con, code)
        rest = _get_restaurant(con, g["restaurant_id"])
        rows = con.execute(
            "SELECT d.*, gi.user_id, gi.qty, u.name AS member_name, u.email AS member_email FROM group_items gi "
            "JOIN dishes d ON d.id=gi.dish_id JOIN users u ON u.id=gi.user_id "
            "WHERE gi.code=? ORDER BY u.name, d.name", (g["code"],)).fetchall()
        members: dict[str, dict] = {}
        for r in rows:
            d = _dish(r)
            p = get_profile(r["user_id"])
            m = members.setdefault(r["user_id"], {
                "user_id": r["user_id"], "name": r["member_name"] or r["member_email"].split("@")[0],
                "is_host": r["user_id"] == g["host_user_id"], "is_you": r["user_id"] == user_id,
                "diet": p.diet, "items": [], "subtotal": 0})
            reason = dish_block_reason(p.diet, p.allergens, d)
            m["items"].append({"dish_id": d["id"], "name": d["name"], "qty": r["qty"], "unit_price": d["price"],
                               "line_total": d["price"] * r["qty"], "veg_type": d["veg_type"],
                               "safe_for_member": reason is None, "blocked_reason": reason})
            m["subtotal"] += d["price"] * r["qty"]
        me = get_profile(user_id)
        menu = con.execute("SELECT * FROM dishes WHERE restaurant_id=? ORDER BY rating DESC, price",
                           (rest["id"],)).fetchall()
        your_menu = []
        for row in menu:
            d = _dish(row)
            reason = dish_block_reason(me.diet, me.allergens, d)
            your_menu.append({"dish_id": d["id"], "name": d["name"], "price": d["price"], "veg_type": d["veg_type"],
                              "spice_level": d["spice_level"], "allergens": d["allergens"],
                              "allowed_for_you": reason is None, "blocked_reason": reason})
    total = sum(m["subtotal"] for m in members.values())
    return {"ok": True, "code": g["code"], "status": g["status"], "is_host": g["host_user_id"] == user_id,
            "restaurant": {"id": rest["id"], "name": rest["name"], "city": rest["city"],
                           "cuisine": rest["cuisine"], "is_open": bool(rest["is_open"])},
            "members": list(members.values()), "total": total,
            "expires_in_seconds": max(0, int(g["expires_at"] - time.time())),
            "share_path": f"/?group={g['code']}", "menu": your_menu}


def set_item(code: str, user_id: str, dish_id: str, qty: int) -> dict:
    qty = int(qty)
    if qty < 0 or qty > MAX_QTY_PER_ITEM:
        raise CommerceError("INVALID_QUANTITY", f"qty must be between 0 and {MAX_QTY_PER_ITEM}")
    profile = get_profile(user_id)
    with tx() as con:
        g = _load(con, code)
        if g["status"] != "OPEN":
            raise CommerceError("GROUP_CLOSED", "This group order is no longer taking items.")
        row = con.execute("SELECT * FROM dishes WHERE id=?", ((dish_id or "").upper(),)).fetchone()
        if not row or row["restaurant_id"] != g["restaurant_id"]:
            raise CommerceError("DISH_NOT_FOUND", "That dish isn't on this group's restaurant menu.")
        d = _dish(row)
        reason = dish_block_reason(profile.diet, profile.allergens, d)
        if reason and qty > 0:
            raise CommerceError("DISH_NOT_ALLOWED", f"Not added: {reason}.", dish_id=d["id"])
        if qty == 0:
            con.execute("DELETE FROM group_items WHERE code=? AND user_id=? AND dish_id=?", (g["code"], user_id, d["id"]))
        else:
            con.execute("INSERT INTO group_items (code, user_id, dish_id, qty) VALUES (?,?,?,?) "
                        "ON CONFLICT(code, user_id, dish_id) DO UPDATE SET qty=excluded.qty",
                        (g["code"], user_id, d["id"], qty))
    return view_group(code, user_id)


def checkout_group(code: str, host_id: str) -> dict:
    """Host only: replace the host's cart with the group's items (each line remembers who chose
    it), close the group, and return the cart. Ordering then needs preview_order and a yes."""
    with tx() as con:
        g = _load(con, code)
        if g["host_user_id"] != host_id:
            raise CommerceError("NOT_GROUP_HOST", "Only the host can check out this group order.")
        if g["status"] != "OPEN":
            raise CommerceError("GROUP_CLOSED", "This group order was already checked out.")
        rest = _get_restaurant(con, g["restaurant_id"])
        if not rest["is_open"]:
            raise CommerceError("RESTAURANT_CLOSED", f"{rest['name']} is closed and cannot take orders right now.")
        rows = con.execute("SELECT user_id, dish_id, qty FROM group_items WHERE code=?", (g["code"],)).fetchall()
        if not rows:
            raise CommerceError("GROUP_EMPTY", "Nobody has added anything to this group yet.")
        lines: dict[str, dict] = {}
        for r in rows:
            line = lines.setdefault(r["dish_id"], {"qty": 0, "users": []})
            line["qty"] += r["qty"]
            line["users"].append(r["user_id"])
        if any(line["qty"] > MAX_QTY_PER_ITEM for line in lines.values()):
            raise CommerceError("INVALID_QUANTITY", f"At most {MAX_QTY_PER_ITEM} of one dish per order.")
        con.execute("DELETE FROM cart_items WHERE user_id=?", (host_id,))
        con.execute("INSERT INTO carts (user_id, restaurant_id, updated_at) VALUES (?,?,?) ON CONFLICT(user_id) "
                    "DO UPDATE SET restaurant_id=excluded.restaurant_id, updated_at=excluded.updated_at",
                    (host_id, rest["id"], time.time()))
        for dish_id, line in lines.items():
            con.execute("INSERT INTO cart_items (user_id, dish_id, qty, for_users) VALUES (?,?,?,?)",
                        (host_id, dish_id, line["qty"], json.dumps(sorted(set(line["users"])))))
        con.execute("UPDATE group_orders SET status='CHECKED_OUT' WHERE code=?", (g["code"],))
        summary = _cart_summary(con, host_id, get_profile(host_id))
    summary["group_code"] = g["code"]
    summary["next_step"] = ("Review the cart, then preview the order and say yes to place it. Orders above "
                            f"₹{config.HIGH_VALUE_THRESHOLD} or your budget need the amount re-confirmed.")
    return summary
