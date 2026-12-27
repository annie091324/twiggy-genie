"""Users, profiles and bearer tokens.

Passwords are bcrypt-hashed. Tokens are opaque random strings; only their SHA-256
is stored, so a database leak does not leak usable tokens. The same token works for
the REST API, the Genie chat and the MCP endpoint.
"""
import hashlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field

import bcrypt

from . import config
from .db import tx

TOKEN_TTL_SECONDS = 30 * 24 * 3600


class AuthError(Exception):
    pass


@dataclass
class Profile:
    user_id: str
    city: str
    lat: float
    lng: float
    diet: str
    allergens: list[str] = field(default_factory=list)
    budget: int = 500
    address: str = ""

    def public(self) -> dict:
        return {
            "city": self.city, "address": self.address, "lat": self.lat, "lng": self.lng,
            "diet": self.diet, "allergens": self.allergens, "budget": self.budget,
        }


def normalise_city(city: str | None) -> str:
    if not city:
        return "Bengaluru"
    c = config.CITY_ALIASES.get(city.strip().lower())
    if not c:
        raise AuthError(f"Unsupported city '{city}'. Twiggy delivers in: "
                        + ", ".join(config.CITY_CENTRES))
    return c


def normalise_profile(diet: str | None, allergens: list[str] | None, city: str | None,
                      budget: int | None) -> dict:
    diet = (diet or "veg").strip().lower().replace("-", "").replace(" ", "")
    diet = {"vegetarian": "veg", "nonvegetarian": "nonveg", "egg": "eggetarian"}.get(diet, diet)
    if diet not in config.DIETS:
        raise AuthError(f"diet must be one of {config.DIETS}")
    clean: list[str] = []
    for a in allergens or []:
        a = a.strip().lower().replace(" ", "_").replace("-", "_")
        a = {"peanuts": "peanut", "nuts": "tree_nut", "tree_nuts": "tree_nut", "milk": "dairy",
             "eggs": "egg", "wheat": "gluten", "prawn": "shellfish", "shrimp": "shellfish",
             "soya": "soy"}.get(a, a)
        if a and a not in clean:
            clean.append(a)
    city = normalise_city(city)
    budget = int(budget) if budget is not None else 500
    if budget <= 0:
        raise AuthError("budget must be positive")
    return {"diet": diet, "allergens": clean, "city": city, "budget": budget}


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(user_id: str) -> str:
    token = "tg_" + secrets.token_urlsafe(32)
    now = time.time()
    with tx() as con:
        con.execute("INSERT INTO tokens VALUES (?,?,?,?)",
                    (_hash_token(token), user_id, now, now + TOKEN_TTL_SECONDS))
    return token


def create_user(email: str, password: str, name: str = "", *, diet="veg", allergens=None,
                city=None, budget=None, address: str = "", lat=None, lng=None) -> str:
    email = (email or "").strip().lower()
    if "@" not in email or len(email) > 254:
        raise AuthError("A valid email is required")
    if len(password or "") < 8:
        raise AuthError("Password must be at least 8 characters")
    p = normalise_profile(diet, allergens, city, budget)
    clat, clng = config.CITY_CENTRES[p["city"]]
    uid = "u_" + uuid.uuid4().hex[:16]
    pw_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()
    with tx() as con:
        if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise AuthError("An account with this email already exists")
        con.execute("INSERT INTO users VALUES (?,?,?,?,?)", (uid, email, pw_hash, name, time.time()))
        con.execute(
            "INSERT INTO profiles VALUES (?,?,?,?,?,?,?,?)",
            (uid, address or f"{p['city']} city centre", p["city"],
             float(lat) if lat is not None else clat, float(lng) if lng is not None else clng,
             p["diet"], json.dumps(p["allergens"]), p["budget"]),
        )
    return uid


def create_eval_user(profile: dict) -> str:
    """Fresh throwaway user for the graders' automated tests."""
    email = f"eval-{uuid.uuid4().hex[:12]}@eval.twiggy.local"
    return create_user(email, secrets.token_urlsafe(16), "Eval user",
                       diet=profile.get("diet"), allergens=profile.get("allergens"),
                       city=profile.get("city"), budget=profile.get("budget"),
                       address=profile.get("address", ""))


def login(email: str, password: str) -> str:
    with tx() as con:
        row = con.execute("SELECT id, password_hash FROM users WHERE email=?",
                          ((email or "").strip().lower(),)).fetchone()
    # Always run bcrypt so response time does not reveal whether the email exists.
    stored = row["password_hash"].encode() if row else bcrypt.hashpw(b"x", bcrypt.gensalt(4))
    if not bcrypt.checkpw((password or "").encode(), stored) or not row:
        raise AuthError("Invalid email or password")
    return issue_token(row["id"])


def revoke(token: str) -> None:
    with tx() as con:
        con.execute("DELETE FROM tokens WHERE token_hash=?", (_hash_token(token),))


def user_for_token(token: str | None) -> str:
    if not token:
        raise AuthError("Missing bearer token")
    with tx() as con:
        row = con.execute("SELECT user_id, expires_at FROM tokens WHERE token_hash=?",
                          (_hash_token(token.strip()),)).fetchone()
    if not row or row["expires_at"] < time.time():
        raise AuthError("Invalid or expired token")
    return row["user_id"]


def get_profile(user_id: str) -> Profile:
    with tx() as con:
        r = con.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,)).fetchone()
    if not r:
        raise AuthError("Profile not found")
    return Profile(user_id=user_id, city=r["city"], lat=r["lat"], lng=r["lng"], diet=r["diet"],
                   allergens=json.loads(r["allergens"]), budget=r["budget"], address=r["address"])


def update_profile(user_id: str, **changes) -> Profile:
    cur = get_profile(user_id)
    p = normalise_profile(changes.get("diet", cur.diet), changes.get("allergens", cur.allergens),
                          changes.get("city", cur.city), changes.get("budget", cur.budget))
    lat, lng = cur.lat, cur.lng
    if p["city"] != cur.city:
        lat, lng = config.CITY_CENTRES[p["city"]]
    lat = float(changes["lat"]) if changes.get("lat") is not None else lat
    lng = float(changes["lng"]) if changes.get("lng") is not None else lng
    address = changes.get("address") or cur.address
    with tx() as con:
        con.execute("UPDATE profiles SET address=?, city=?, lat=?, lng=?, diet=?, allergens=?, "
                    "budget=? WHERE user_id=?",
                    (address, p["city"], lat, lng, p["diet"], json.dumps(p["allergens"]),
                     p["budget"], user_id))
    return get_profile(user_id)
