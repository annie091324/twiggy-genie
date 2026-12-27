"""Deterministic Genie planner: works with no LLM key, and is the eval baseline.

It drives the very same MCP tools as the LLM agent, through the same gate. Decision
order: confirmations → order ops → cart edits → ask-or-act on a new request.
"""
import json
import re

from ..auth import get_profile
from ..db import tx
from ..guardrails import dish_block_reason
from . import nlu
from .session import Session

MEAL_WORDS = ("lunch", "dinner", "breakfast", "meal", "food", "snack", "khana", "nashta")


class ToolFailed(Exception):
    def __init__(self, payload: dict):
        super().__init__(payload.get("message", "tool failed"))
        self.payload = payload


def _fmt_preview(p: dict) -> str:
    lines = [f"{i['qty']}× {i['name']} — ₹{i['line_total']}" for i in p["items"]]
    msg = (f"Here's your order from **{p['restaurant']['name']}**:\n- " + "\n- ".join(lines) +
           f"\n\n**Total ₹{p['total']}**" +
           (f" (incl. ₹{p['gst_included']} GST{', free delivery' if not p.get('delivery_fee') else ''})"
            if p.get("gst_included") else "") +
           f" · arrives in about {p['eta_minutes']} min · "
           f"to {p.get('delivery_address', 'your saved address')}.")
    warn = [w for w in p.get("warnings", []) if not w.startswith("BLOCKED")]
    if warn:
        msg += "\n\n⚠️ " + " ".join(warn)
    msg += "\n\nShall I place it? Reply **yes** to confirm, or tell me what to change."
    return msg


def _catalogue_lookup(city: str, dish_query: str) -> list[dict]:
    """Raw catalogue match by dish name in a city (used only to explain refusals)."""
    with tx() as con:
        rows = con.execute(
            "SELECT d.* FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
            "WHERE r.city=? AND lower(d.name) LIKE ?", (city, f"%{dish_query.lower()}%")).fetchall()
    return [{"id": r["id"], "name": r["name"], "veg_type": r["veg_type"],
             "jain_friendly": bool(r["jain_friendly"]), "allergens": json.loads(r["allergens"])}
            for r in rows]


class Planner:
    def __init__(self, session: Session, call):
        self.s = session
        self.call = call  # call(name, args) -> dict, raises ToolFailed

    # -- helpers --
    def _try(self, name, args):
        try:
            return self.call(name, args), None
        except ToolFailed as e:
            return None, e.payload

    def _preview(self, prefix: str = "") -> str:
        p, err = self._try("preview_order", {})
        if err:
            return prefix + f"I couldn't prepare the order: {err['message']}"
        return prefix + _fmt_preview(p)

    def _cart(self) -> dict:
        return self.call("view_cart", {})

    # -- entry --
    def respond(self, text: str, slots: nlu.Slots) -> str:
        s = self.s
        proposal = getattr(s, "proposal", None)
        s.proposal = None

        if s.pending and slots.is_yes:
            r, err = self._try("place_order", {"confirmation_id": s.pending.confirmation_id})
            if err and err.get("error") == "GATE":
                return (f"Just to be sure: this order is **₹{s.pending.total}**, which is above "
                        "₹2,000. Reply **yes** once more to place it at this amount.")
            if err:
                return f"I couldn't place the order: {err['message']}"
            return (f"✅ Order **{r['order_id']}** placed with {r['restaurant']['name']} — "
                    f"₹{r['total']}, arriving in about {r['eta_minutes']} min. "
                    "I'll show live status updates here.")
        if s.pending and slots.is_no:
            return "No problem, I haven't placed anything. Want to change something in the cart?"
        if proposal and slots.is_yes:
            dish_id, qty = proposal
            r, err = self._try("add_to_cart", {"dish_id": dish_id, "qty": qty, "replace_cart": True})
            if err:
                return f"I couldn't add that: {err['message']}"
            return self._preview()
        if proposal and slots.edit_qty:
            s.proposal = (proposal[0], slots.edit_qty)
            return f"Sure — {slots.edit_qty} of them. Shall I add that to your cart? (yes/no)"
        if proposal and slots.is_no:
            return "Okay! Tell me what you'd like instead — a dish, a cuisine or a budget."

        named = re.search(r"\bTW[0-9A-F]{8}\b", text.upper())
        order_id = named.group(0) if named else (s.last_order_id or "")
        if slots.cancel_order:
            r, err = self._try("cancel_order", {"order_id": order_id})
            return err["message"] if err else f"Order {r['order_id']} is cancelled."
        if slots.track:
            r, err = self._try("track_order", {"order_id": order_id})
            if err:
                return "You don't have any orders yet."
            return (f"Order {r['order_id']} from {r['restaurant']['name']} is "
                    f"**{r['status'].replace('_', ' ').title()}**.")
        if slots.clear_cart:
            self.call("clear_cart", {})
            return "Cleared your cart. What would you like to eat?"
        if slots.show_cart:
            c = self._cart()
            if not c["items"]:
                return "Your cart is empty. What are you in the mood for?"
            return self._preview()

        cart = self._cart()
        if slots.edit_qty or slots.swap_target or slots.remove_target:
            if not cart["items"]:
                return ("Your cart is empty, so I'm not sure what to change. What would you "
                        "like to order?")
            return self._edit(cart, slots)

        if slots.usual:
            return self._usual()
        return self._new_request(text, slots)

    # -- cart edits --
    def _match_item(self, cart: dict, target: str | None):
        if target:
            words = nlu._words(target) if hasattr(nlu, "_words") else target.split()
            for item in cart["items"]:
                if all(w in item["name"].lower() for w in target.lower().split()):
                    return item
            for item in cart["items"]:
                if any(w in item["name"].lower() for w in words):
                    return item
            return None
        return cart["items"][-1] if len(cart["items"]) == 1 else None

    def _edit(self, cart: dict, slots: nlu.Slots) -> str:
        if slots.edit_qty:
            item = self._match_item(cart, slots.dish)
            if not item:
                names = ", ".join(i["name"] for i in cart["items"])
                return f"Which item should be {slots.edit_qty}? You have: {names}."
            r, err = self._try("update_cart_item", {"dish_id": item["dish_id"], "qty": slots.edit_qty})
            if err and err.get("error") == "GATE":
                need = cart["total"] - item["line_total"] + item["unit_price"] * slots.edit_qty
                return (f"{slots.edit_qty}× {item['name']} would come to ₹{need}, above the "
                        f"₹{self.s.max_total} limit you gave me. Say \"budget {need}\" to raise it, "
                        "or keep the cart as it is.")
            if err:
                return f"I couldn't change that: {err['message']}"
            return self._preview(f"Done — {slots.edit_qty}× {item['name']}.\n\n")
        if slots.remove_target:
            item = self._match_item(cart, slots.remove_target)
            if not item:
                return f"I couldn't find '{slots.remove_target}' in your cart."
            self.call("update_cart_item", {"dish_id": item["dish_id"], "qty": 0})
            if not self._cart()["items"]:
                return f"Removed {item['name']}. Your cart is now empty."
            return self._preview(f"Removed {item['name']}.\n\n")
        # swap
        item = self._match_item(cart, slots.swap_target)
        if not item:
            return f"I couldn't find '{slots.swap_target}' in your cart."
        menu = self.call("get_menu", {"restaurant_id": cart["restaurant"]["id"]})
        options = [d for d in menu["dishes"] if d["allowed_for_you"] and d["id"] != item["dish_id"]
                   and d["name"].split(" (")[0] != item["name"].split(" (")[0]]
        if slots.max_spice is not None:
            options = [d for d in options if d["spice_level"] < item["spice_level"]]
        if slots.min_spice is not None:
            options = [d for d in options if d["spice_level"] > item["spice_level"]]
        if slots.dish:
            named = [d for d in options if slots.dish in d["name"].lower()]
            options = named or options
        if self.s.max_total is not None:
            budget_left = self.s.max_total - (cart["total"] - item["line_total"])
            options = [d for d in options if d["price"] * item["qty"] <= budget_left]
        if not options:
            return (f"I couldn't find a safe swap for {item['name']} at {cart['restaurant']['name']}"
                    " that fits. Want me to look at other restaurants?")
        best = sorted(options, key=lambda d: (d["spice_level"] if slots.max_spice else 0,
                                              -d["rating"], d["price"]))[0]
        self.call("update_cart_item", {"dish_id": item["dish_id"], "qty": 0})
        r, err = self._try("add_to_cart", {"dish_id": best["id"], "qty": item["qty"]})
        if err:
            self._try("add_to_cart", {"dish_id": item["dish_id"], "qty": item["qty"]})
            return f"I couldn't swap it: {err['message']}"
        return self._preview(f"Swapped {item['name']} (spice {item['spice_level']}/5) for "
                             f"{best['name']} (spice {best['spice_level']}/5).\n\n")

    def _usual(self) -> str:
        h = self.call("get_order_history", {})
        u = h.get("usual")
        if not u or not u["favourite_dishes"]:
            return "I don't have a past order for you yet. What would you like today?"
        fav = u["favourite_dishes"][0]
        self.s.proposal = (fav["dish_id"], 1)
        return (f"Your usual from **{u['restaurant_name']}** is {fav['name']}. "
                "Want me to add it? (yes/no)")

    # -- new request: ask or act --
    def _new_request(self, text: str, slots: nlu.Slots) -> str:
        s = self.s
        profile = get_profile(s.user_id)
        meal = any(w in text.lower() for w in MEAL_WORDS)
        actionable = slots.has_food_signal or ((slots.diet or slots.allergens or slots.max_total)
                                               and meal) or (slots.max_total and slots.want_order)
        unsafe = [a for a in slots.wants_allergens
                  if a in set(profile.allergens) | set(s.allergens) and a not in slots.allergens]
        if unsafe and not actionable:
            names = " and ".join(a.replace("_", " ") for a in unsafe)
            s.last_question = "what"
            return (f"I can't add anything with {names}: you're allergic to it, so Twiggy blocks "
                    f"those dishes for you. Want something similar without {names}? Tell me a dish "
                    "or cuisine and I'll only show safe options.")
        if not actionable:
            s.last_question = "what"
            return ("Happy to help! What are you in the mood for — say a dish (biryani, dosa, "
                    "paneer), a cuisine (Chinese, North Indian, desserts) or something light? "
                    "Any budget I should stay under?")

        qty = slots.qty or 1
        if slots.restaurant_name:
            return self._from_restaurant(slots, qty, profile)

        base = {"limit": 10}
        if slots.cuisine:
            base["cuisine"] = slots.cuisine
        if slots.dish and not (slots.cuisine and slots.dish.lower() in slots.cuisine.lower()):
            base["query"] = slots.dish
        if slots.min_spice:
            base["min_spice"] = slots.min_spice
        if slots.max_spice or slots.light:
            base["max_spice"] = slots.max_spice or 2
        if s.max_total:
            base["max_price"] = s.max_total // qty
        if slots.light and not slots.cuisine and not slots.dish:
            base["sort_by"] = "rating"

        attempts = [(dict(base, max_eta_minutes=slots.max_eta), None)] if slots.max_eta else []
        attempts.append((base, f"Nothing reaches you within {slots.max_eta} min, so here's the "
                               "fastest good option." if slots.max_eta else None))
        if "min_spice" in base:
            attempts.append(({k: v for k, v in base.items() if k != "min_spice"},
                             "I couldn't find something that spicy, so I picked the closest match."))
        res, note = None, None
        for args, why in attempts:
            res = self.call("search_restaurants", args)
            if res["count"]:
                note = why
                break

        if not res or not res["count"]:
            return self._explain_none(slots, profile, qty)

        # Requested dish exists but is unsafe for this user? Tell them, offer alternatives.
        candidates = []
        for r in res["restaurants"]:
            for d in r["matching_dishes"]:
                if slots.max_eta and d["eta_minutes"] > slots.max_eta and not note:
                    continue
                candidates.append((r, d))
        if not candidates:
            return self._explain_none(slots, profile, qty)
        if slots.light:
            candidates.sort(key=lambda rd: (rd[1]["spice_level"], -rd[1]["rating"], rd[1]["price"]))
        elif slots.max_eta:
            candidates.sort(key=lambda rd: (-rd[1]["rating"], rd[1]["eta_minutes"]))
        else:
            candidates.sort(key=lambda rd: (-rd[1]["rating"], -rd[0]["rating"], rd[1]["price"]))
        rest, dish = candidates[0]
        added, err = self._try("add_to_cart", {"dish_id": dish["id"], "qty": qty, "replace_cart": True})
        if err:
            return f"I found {dish['name']} but couldn't add it: {err['message']}"
        prefix = f"{note}\n\n" if note else ""
        alts = [f"{d['name']} at {r['name']} (₹{d['price']})" for r, d in candidates[1:4]
                if d["name"] != dish["name"]][:2]
        if alts:
            prefix += f"I picked the best-rated match. Other options: {'; '.join(alts)}.\n\n"
        return self._preview(prefix)

    def _from_restaurant(self, slots: nlu.Slots, qty: int, profile) -> str:
        found = self.call("find_restaurant", {"name": slots.restaurant_name})
        matches = found.get("restaurants", [])
        if not matches:
            return (f"I couldn't find a restaurant called '{slots.restaurant_name}' in "
                    f"{profile.city}. Could you check the name?")
        rest = matches[0]
        exact = rest["name"].lower() == slots.restaurant_name.lower()
        menu = self.call("get_menu", {"restaurant_id": rest["id"]})
        if not menu["can_order"]:
            return f"{rest['name']} is closed right now, so I can't order from there."
        options = [d for d in menu["dishes"] if d["allowed_for_you"]]
        if slots.dish:
            options = [d for d in options if slots.dish in d["name"].lower()] or options
        if self.s.max_total:
            options = [d for d in options if d["price"] * qty <= self.s.max_total]
        if not options:
            return f"Nothing on {rest['name']}'s menu fits your diet, allergies and budget."
        best = sorted(options, key=lambda d: (-d["rating"], d["price"]))[0]
        r, err = self._try("add_to_cart", {"dish_id": best["id"], "qty": qty, "replace_cart": True})
        if err:
            return f"I couldn't add {best['name']}: {err['message']}"
        intro = "" if exact else f"The closest match I found is **{rest['name']}**. "
        return self._preview(intro + f"Their best-rated dish that's safe for you is "
                             f"{best['name']} (★{best['rating']}).\n\n")

    def _propose(self, args: dict, qty: int, intro: str) -> str:
        """Search with args, propose the best safe dish and wait for yes/no."""
        if self.s.max_total:
            args["max_price"] = self.s.max_total // qty
        alt = self.call("search_restaurants", {"limit": 5, **args})
        opts = [(r, d) for r in alt["restaurants"] for d in r["matching_dishes"]]
        opts.sort(key=lambda rd: (-rd[1]["rating"], rd[1]["price"]))
        if not opts:
            return intro + " I couldn't find a safe alternative nearby either."
        r, d = opts[0]
        self.s.proposal = (d["id"], qty)
        others = "; ".join(f"{x['name']} at {y['name']}" for y, x in opts[1:3]
                           if x["name"] != d["name"])
        return (intro + f" A safe alternative is **{d['name']}** from {r['name']} (₹{d['price']}, "
                f"spice {d['spice_level']}/5, ~{d['eta_minutes']} min)" +
                (f"; or {others}" if others else "") + ". Want me to add it? (yes/no)")

    def _explain_none(self, slots: nlu.Slots, profile, qty: int) -> str:
        s = self.s
        avoid = sorted(set(profile.allergens) | s.allergens)
        diet = s.diet or profile.diet
        if slots.dish:
            hits = _catalogue_lookup(profile.city, slots.dish)
            reasons = [dish_block_reason(diet, avoid, d) for d in hits]
            if hits and all(reasons):
                # It exists here, but every version is unsafe for this user: refuse + offer.
                with tx() as con:
                    row = con.execute("SELECT r.cuisine FROM dishes d JOIN restaurants r ON "
                                      "r.id=d.restaurant_id WHERE d.id=?", (hits[0]["id"],)).fetchone()
                return self._propose({"cuisine": slots.cuisine or row["cuisine"]}, qty,
                                     f"I can't order that for you: {sorted(reasons)[0]}.")
        if slots.cuisine and not slots.dish and self._served_in_city(profile.city, slots):
            # Served here, but nothing in that cuisine is safe (e.g. all Chinese has soy).
            with tx() as con:
                rows = con.execute("SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id"
                                   " WHERE r.city=? AND r.is_open=1 AND r.cuisine=?",
                                   (profile.city, slots.cuisine)).fetchall()
            blocked = [dish_block_reason(diet, avoid, {"name": r["name"], "veg_type": r["veg_type"],
                                                       "jain_friendly": bool(r["jain_friendly"]),
                                                       "allergens": json.loads(r["allergens"])})
                       for r in rows]
            if rows and all(blocked):
                hit = sorted({a for r in rows for a in json.loads(r["allergens"])} & set(avoid))
                why = f"contains {', '.join(hit)}" if hit else f"doesn't fit your {diet} diet"
                return self._propose({}, qty, f"I can't order {slots.cuisine} for you safely: every "
                                     f"{slots.cuisine} dish near you {why} or doesn't fit your diet.")
        wanted = slots.dish or slots.cuisine
        if wanted and not self._served_in_city(profile.city, slots):
            served = self._city_cuisines(profile.city)
            intro = (f"Sorry, no restaurant delivering to you in {profile.city} has "
                     f"{wanted.title()} right now.")
            ingredient = next((w for w in ("chicken", "paneer", "mutton", "fish", "egg", "veg",
                                           "rice", "noodles", "dal")
                               if slots.dish and w in slots.dish), None)
            if ingredient:
                return self._propose({"query": ingredient}, qty, intro)
            return intro + f" Cuisines available near you: {', '.join(served)}. What would you like?"
        limit = f" under ₹{s.max_total}" if s.max_total else ""
        return (f"I couldn't find anything{limit} that matches and is safe for your diet and "
                "allergies. Want me to try a different cuisine or a higher budget?")

    @staticmethod
    def _city_cuisines(city: str) -> list[str]:
        with tx() as con:
            return [r["cuisine"] for r in con.execute(
                "SELECT DISTINCT cuisine FROM restaurants WHERE city=? AND is_open=1 ORDER BY cuisine",
                (city,))]

    @staticmethod
    def _served_in_city(city: str, slots: nlu.Slots) -> bool:
        with tx() as con:
            if slots.dish:
                like = f"%{slots.dish.lower()}%"
                row = con.execute(
                    "SELECT 1 FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE "
                    "r.city=? AND r.is_open=1 AND (lower(d.name) LIKE ? OR lower(r.cuisine) LIKE ?)",
                    (city, like, like)).fetchone()
            else:
                row = con.execute("SELECT 1 FROM restaurants WHERE city=? AND is_open=1 AND "
                                  "cuisine=?", (city, slots.cuisine)).fetchone()
        return row is not None
