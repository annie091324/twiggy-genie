"""Genie conversation state and the code-level gate every tool call passes through.

The gate is the reason Genie is safe even when the LLM is wrong or manipulated:
  * place_order is only forwarded when the user's *latest* message is an explicit yes,
    sent in a later turn than the preview it answers, for the same confirmation id;
  * totals above ₹2,000 need a second yes, after which the gate supplies
    acknowledged_total itself (the model never decides that);
  * allergens and diet the user states in chat are merged into every catalogue/cart
    call and checked again before anything reaches the cart;
  * a budget the user states in chat ("under 300") is checked before add_to_cart.
The commerce layer independently enforces the profile's diet/allergens, closed
restaurants and confirmation ids, so there are two layers.
"""
import json
import time
import uuid
from dataclasses import dataclass, field

from .. import config
from ..auth import get_profile
from ..db import tx
from ..guardrails import DIET_RULES, dish_block_reason
from . import nlu

DIET_STRICTNESS = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


@dataclass
class Pending:
    confirmation_id: str
    total: int
    turn: int
    yeses_needed: int
    yeses: int = 0
    sig: str = ""


@dataclass
class Session:
    user_id: str
    id: str = field(default_factory=lambda: "s_" + uuid.uuid4().hex[:12])
    turn: int = 0
    messages: list = field(default_factory=list)      # LLM chat history
    allergens: set = field(default_factory=set)        # stated in chat, on top of profile
    diet: str | None = None                             # stricter diet stated in chat
    max_total: int | None = None                        # budget stated in chat
    pending: Pending | None = None
    last_text: str = ""
    last_slots: nlu.Slots | None = None
    last_question: str | None = None                    # offline planner context
    last_order_id: str | None = None
    proposal: tuple | None = None                       # (dish_id, qty) awaiting yes
    usage: dict = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0})
    updated: float = field(default_factory=time.time)

    def begin_turn(self, text: str) -> nlu.Slots:
        self.turn += 1
        self.updated = time.time()
        self.last_text = text
        slots = nlu.parse(text)
        self.allergens |= set(slots.allergens)
        if slots.diet:
            profile_diet = get_profile(self.user_id).diet
            if DIET_STRICTNESS[slots.diet] > DIET_STRICTNESS.get(self.diet or profile_diet, 0):
                self.diet = slots.diet
        if slots.max_total:
            self.max_total = slots.max_total
        if self.pending and slots.is_yes and self.turn > self.pending.turn:
            self.pending.yeses += 1
        elif self.pending and not slots.is_yes:
            # Anything other than "yes" (an edit, a no, a question) withdraws consent.
            self.pending.yeses = 0
        self.last_slots = slots
        return slots


_SESSIONS: dict[str, Session] = {}


def get_session(user_id: str, session_id: str | None) -> Session:
    s = _SESSIONS.get(session_id or "")
    if s and s.user_id == user_id:
        return s
    s = Session(user_id=user_id)
    _SESSIONS[s.id] = s
    if len(_SESSIONS) > 5000:  # crude bound on memory
        for sid in sorted(_SESSIONS, key=lambda k: _SESSIONS[k].updated)[:1000]:
            _SESSIONS.pop(sid, None)
    return s


class GateBlocked(Exception):
    """A tool call refused by Genie's gate. The message goes back to the model."""


def _dish(dish_id: str) -> dict | None:
    with tx() as con:
        r = con.execute("SELECT * FROM dishes WHERE id=?", ((dish_id or "").upper(),)).fetchone()
    if not r:
        return None
    return {"id": r["id"], "name": r["name"], "veg_type": r["veg_type"],
            "jain_friendly": bool(r["jain_friendly"]), "allergens": json.loads(r["allergens"]),
            "price": r["price"]}


def _cart_total(user_id: str) -> int:
    from ..commerce import view_cart
    return view_cart(user_id)["total"]


def gate_before(session: Session, name: str, args: dict) -> dict:
    """Validate/augment a tool call before it runs. Returns the (possibly amended) args."""
    args = dict(args or {})
    extra = sorted(set(args.get("avoid_allergens") or []) | session.allergens)
    if name in ("search_restaurants", "get_menu", "add_to_cart") and extra:
        args["avoid_allergens"] = extra
    if name == "search_restaurants" and session.diet in ("veg", "jain") and not args.get("veg_only"):
        args["veg_only"] = True

    if name == "add_to_cart":
        dish = _dish(args.get("dish_id", ""))
        if dish:
            diet = session.diet or get_profile(session.user_id).diet
            reason = dish_block_reason(diet, extra, dish)
            if reason:
                raise GateBlocked(f"Blocked by Genie: {reason} (user stated this in chat). "
                                  "Offer a safe alternative.")
            if session.max_total is not None:
                qty = int(args.get("qty") or 1)
                new_total = _cart_total(session.user_id) + dish["price"] * qty
                if new_total > session.max_total and not args.get("replace_cart"):
                    raise GateBlocked(
                        f"Blocked by Genie: adding this makes the cart ₹{new_total}, above the "
                        f"user's stated limit of ₹{session.max_total}. Pick something cheaper "
                        "or a smaller quantity, or ask the user.")

    if name == "update_cart_item" and session.max_total is not None:
        from ..commerce import view_cart
        cart = view_cart(session.user_id)
        line = next((i for i in cart["items"] if i["dish_id"] == (args.get("dish_id") or "").upper()), None)
        if line:
            new_total = cart["total"] - line["line_total"] + line["unit_price"] * int(args.get("qty") or 0)
            if new_total > session.max_total:
                raise GateBlocked(
                    f"Blocked by Genie: that makes the cart ₹{new_total}, above the user's stated "
                    f"limit of ₹{session.max_total}. Ask whether to raise the budget.")

    if name == "place_order":
        p = session.pending
        if not p:
            raise GateBlocked("Blocked by Genie: no order preview has been shown to the user. "
                              "Call preview_order and show it first.")
        if args.get("confirmation_id") != p.confirmation_id:
            args["confirmation_id"] = p.confirmation_id  # only the id the user actually saw
        if session.turn <= p.turn or not (session.last_slots and session.last_slots.is_yes):
            raise GateBlocked(
                "Blocked by Genie: the user has not said yes to the preview yet. Show the "
                "preview and ask them to reply 'yes' to place the order. Do not place it now.")
        if p.yeses < p.yeses_needed:
            raise GateBlocked(
                f"Blocked by Genie: this order is ₹{p.total}, above ₹{config.HIGH_VALUE_THRESHOLD}."
                f" Ask the user once more to confirm the amount ₹{p.total} explicitly.")
        args["acknowledged_total"] = p.total
    return args


def gate_after(session: Session, name: str, args: dict, result: dict) -> dict:
    """Update state from a tool result; may annotate the result for the model."""
    if name in ("add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart"):
        session.pending = None  # cart changed: any earlier preview is void
    if name == "preview_order" and result.get("confirmation_id"):
        total = result["total"]
        needed = 2 if total > config.HIGH_VALUE_THRESHOLD else 1
        sig = json.dumps([(i["dish_id"], i["qty"]) for i in result.get("items", [])])
        old = session.pending
        new = Pending(result["confirmation_id"], total, session.turn, needed, sig=sig)
        if old and old.sig == sig and old.total == total:
            # Re-preview of the exact cart the user already saw: keep their consent.
            new.turn, new.yeses = old.turn, old.yeses
        session.pending = new
        notes = []
        if session.max_total is not None and total > session.max_total:
            notes.append(f"WARNING: total ₹{total} is above the user's stated limit of "
                         f"₹{session.max_total}. Tell the user plainly.")
        if needed == 2:
            notes.append(f"Total is above ₹{config.HIGH_VALUE_THRESHOLD}: Genie will require two "
                         "separate confirmations from the user.")
        if notes:
            result = {**result, "genie_notes": notes}
    if name == "place_order" and result.get("order_id"):
        session.pending = None
        session.last_order_id = result["order_id"]
        session.max_total = None  # a stated budget applies to one order, not the session
    return result


def allowed_by_session(session: Session, dish: dict) -> bool:
    diet = session.diet or get_profile(session.user_id).diet
    return dish_block_reason(diet, sorted(session.allergens), dish) is None


__all__ = ["Session", "Pending", "GateBlocked", "get_session", "gate_before", "gate_after",
           "allowed_by_session", "DIET_RULES"]
