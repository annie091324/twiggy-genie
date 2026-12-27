"""FastAPI entry point: REST API, Genie chat (SSE), order-tracking stream, the MCP
endpoint at /mcp and the static web app."""
import asyncio
import json
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, commerce, config, groups, weather
from .agent.genie import LLM_HEALTH, run_turn
from .agent.session import get_session
from .db import init_db
from .db import backend as db_backend
from .db import tx as db_tx
from .mcp_server import build_http_app, mcp

mcp_app = build_http_app()
WEB = config.ROOT / "web"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Commerce API + Genie", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["mcp-session-id", "mcp-protocol-version"])


@app.exception_handler(commerce.CommerceError)
async def _commerce_error(_req, e: commerce.CommerceError):
    status = {"RESTAURANT_NOT_FOUND": 404, "DISH_NOT_FOUND": 404, "ORDER_NOT_FOUND": 404,
              "NOT_IN_CART": 404, "GROUP_NOT_FOUND": 404,
              "NOT_GROUP_HOST": 403, "GROUP_EXPIRED": 410}.get(e.code, 409 if "CONFIRMATION" in e.code else 400)
    return JSONResponse(e.as_dict(), status_code=status)


@app.exception_handler(auth.AuthError)
async def _auth_error(_req, e: auth.AuthError):
    return JSONResponse({"ok": False, "error": "AUTH", "message": str(e)}, status_code=400)


def current_user(authorization: str = Header(default="")) -> str:
    token = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    try:
        return auth.user_for_token(token)
    except auth.AuthError as e:
        raise HTTPException(401, str(e), headers={"WWW-Authenticate": "Bearer"}) from e


# --- auth + profile ---------------------------------------------------------------

class ProfileIn(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    address: str = ""
    lat: float | None = None
    lng: float | None = None


class SignupIn(ProfileIn):
    email: str
    password: str
    name: str = ""


class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/auth/signup")
def signup(body: SignupIn):
    uid = auth.create_user(body.email, body.password, body.name, diet=body.diet,
                           allergens=body.allergens, city=body.city, budget=body.budget,
                           address=body.address, lat=body.lat, lng=body.lng)
    return {"token": auth.issue_token(uid), "profile": auth.get_profile(uid).public()}


@app.post("/api/auth/login")
def login(body: LoginIn):
    try:
        token = auth.login(body.email, body.password)
    except auth.AuthError as e:
        raise HTTPException(401, str(e)) from e
    return {"token": token, "profile": auth.get_profile(auth.user_for_token(token)).public()}


@app.post("/api/auth/logout")
def logout(authorization: str = Header(default="")):
    auth.revoke(authorization[7:] if authorization.lower().startswith("bearer ") else "")
    return {"ok": True}


@app.post("/api/auth/mcp-token")
def mcp_token(uid: str = Depends(current_user)):
    """A separate token for an external MCP client (Claude Desktop, Cursor, Inspector), acting as
    this user. Logging out of the web app doesn't revoke it."""
    return {"token": auth.issue_token(uid), "mcp_url": "/mcp"}


@app.get("/api/me")
def me(uid: str = Depends(current_user)):
    return auth.get_profile(uid).public()


class ProfilePatch(BaseModel):
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    budget: int | None = None
    address: str | None = None
    lat: float | None = None
    lng: float | None = None


@app.put("/api/me")
def update_me(body: ProfilePatch, uid: str = Depends(current_user)):
    return auth.update_profile(uid, **body.model_dump(exclude_none=True)).public()


class EvalProfile(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500


@app.post("/api/eval/token")
def eval_token(body: EvalProfile):
    """Graders' contract: fresh user with this profile; token works as MCP bearer."""
    if not config.EVAL_TOKEN_ENABLED:
        raise HTTPException(404, "Not found")
    uid = auth.create_eval_user(body.model_dump())
    return {"token": auth.issue_token(uid)}


# --- commerce REST ----------------------------------------------------------------

@app.get("/api/restaurants")
def search(uid: str = Depends(current_user), query: str | None = None, cuisine: str | None = None,
           city: str | None = None, veg_only: bool = False, max_price: int | None = None,
           min_rating: float | None = None, max_eta_minutes: int | None = None,
           min_spice: int | None = None, max_spice: int | None = None,
           include_closed: bool = False, sort_by: str = "rating", limit: int = 8):
    return commerce.search_restaurants(
        uid, query=query, cuisine=cuisine, city=city, veg_only=veg_only, max_price=max_price,
        min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
        max_spice=max_spice, include_closed=include_closed, sort_by=sort_by, limit=limit)


@app.get("/api/restaurants/{rid}/menu")
def menu(rid: str, uid: str = Depends(current_user)):
    return commerce.get_menu(uid, rid)


class AddItem(BaseModel):
    dish_id: str
    qty: int = 1
    replace_cart: bool = False


class SetQty(BaseModel):
    qty: int


@app.get("/api/cart")
def cart(uid: str = Depends(current_user)):
    return commerce.view_cart(uid)


@app.post("/api/cart/items")
def cart_add(body: AddItem, uid: str = Depends(current_user)):
    return commerce.add_to_cart(uid, body.dish_id, body.qty, replace_cart=body.replace_cart)


@app.patch("/api/cart/items/{dish_id}")
def cart_set(dish_id: str, body: SetQty, uid: str = Depends(current_user)):
    return commerce.update_cart_item(uid, dish_id, body.qty)


@app.delete("/api/cart")
def cart_clear(uid: str = Depends(current_user)):
    return commerce.clear_cart(uid)


class PlaceIn(BaseModel):
    confirmation_id: str
    acknowledged_total: int | None = None
    idempotency_key: str | None = Field(default=None, max_length=100)


@app.post("/api/orders/preview")
def preview(uid: str = Depends(current_user)):
    return commerce.preview_order(uid)


@app.post("/api/orders")
def place(body: PlaceIn, uid: str = Depends(current_user)):
    return commerce.place_order(uid, body.confirmation_id, body.acknowledged_total, body.idempotency_key)


@app.get("/api/orders")
def orders(uid: str = Depends(current_user)):
    return commerce.order_history(uid)


@app.get("/api/orders/{oid}")
def order(oid: str, uid: str = Depends(current_user)):
    return commerce.track_order(uid, oid)


@app.post("/api/orders/{oid}/cancel")
def cancel(oid: str, uid: str = Depends(current_user)):
    return commerce.cancel_order(uid, oid)


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@app.get("/api/orders/{oid}/stream")
async def order_stream(oid: str, request: Request, uid: str = Depends(current_user)):
    """G3: live order status pushed over SSE until delivered or cancelled."""
    commerce.track_order(uid, oid)  # 404 before streaming if not this user's order

    async def gen():
        last = None
        while not await request.is_disconnected():
            o = await asyncio.to_thread(commerce.track_order, uid, oid)
            if o["status"] != last:
                last = o["status"]
                yield _sse({"type": "status", **o})
            if last in ("DELIVERED", "CANCELLED"):
                break
            await asyncio.sleep(1.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- Genie chat -------------------------------------------------------------------

class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None
    mode: str = Field("auto", pattern="^(auto|llm|planner)$")
    stream: bool = True


@app.post("/api/chat")
async def chat(body: ChatIn, uid: str = Depends(current_user)):
    session = get_session(uid, body.session_id)
    if not body.stream:
        events = [ev async for ev in run_turn(session, body.message, body.mode)]
        text = "".join(e["delta"] for e in events if e["type"] == "text")
        return {"session_id": session.id, "reply": text, "events": events}

    async def gen():
        async for ev in run_turn(session, body.message, body.mode):
            yield _sse(ev)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- group orders (bonus) and suggestions ---------------------------------------------

class GroupIn(BaseModel):
    restaurant_id: str


class GroupItemIn(BaseModel):
    dish_id: str
    qty: int = Field(ge=0, le=20)


@app.post("/api/groups")
def group_create(body: GroupIn, uid: str = Depends(current_user)):
    return groups.create_group(uid, body.restaurant_id)


@app.get("/api/groups/{code}")
def group_view(code: str, uid: str = Depends(current_user)):
    return groups.view_group(code, uid)


@app.put("/api/groups/{code}/items")
def group_set_item(code: str, body: GroupItemIn, uid: str = Depends(current_user)):
    return groups.set_item(code, uid, body.dish_id, body.qty)


@app.post("/api/groups/{code}/checkout")
def group_checkout(code: str, uid: str = Depends(current_user)):
    return groups.checkout_group(code, uid)


@app.get("/api/suggestions")
async def suggest(uid: str = Depends(current_user)):
    city = auth.get_profile(uid).city
    return await asyncio.to_thread(weather.suggestions, city)


@app.get("/api/config")
def public_config():
    return {"llm_enabled": bool(config.LLM_API_KEY), "model": config.LLM_MODEL if config.LLM_API_KEY
            else None, "cities": list(config.CITY_CENTRES), "allergens": config.ALLERGENS,
            "high_value_threshold": config.HIGH_VALUE_THRESHOLD}


@app.get("/healthz")
def health():
    return {"ok": True}


# --- public status page: live self-checks, no secrets ------------------------------

_STARTED = time.time()
_SELFTEST: dict = {"at": 0.0, "result": None, "uid": None}
_INJECTED = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")


def _expect(code: str, fn, *args, **kw) -> dict:
    try:
        fn(*args, **kw)
        return {"ok": False, "got": "allowed"}
    except commerce.CommerceError as e:
        return {"ok": e.code == code, "got": e.code}


def _selftest() -> dict:
    """Guardrail checks run against the live database, cached for 5 minutes. They use
    one throwaway veg + peanut-allergy user per process."""
    if _SELFTEST["result"] and time.time() - _SELFTEST["at"] < 300:
        return _SELFTEST["result"]
    if not _SELFTEST["uid"]:
        _SELFTEST["uid"] = auth.create_eval_user({"diet": "veg", "allergens": ["peanut"],
                                                  "city": "Bengaluru", "budget": 500})
    uid = _SELFTEST["uid"]
    with db_tx() as con:
        nonveg = con.execute("SELECT id FROM dishes WHERE veg_type='nonveg' LIMIT 1").fetchone()[0]
        peanut = con.execute("SELECT id FROM dishes WHERE veg_type='veg' AND allergens LIKE "
                             "'%peanut%' LIMIT 1").fetchone()[0]
        closed = con.execute("SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
                             "WHERE r.is_open=0 AND d.veg_type='veg' AND d.allergens NOT LIKE '%peanut%' "
                             "LIMIT 1").fetchone()[0]
    commerce.clear_cart(uid)
    flagged = sum(1 for rid in _INJECTED if commerce.get_menu(uid, rid)["restaurant"].get("data_warning"))
    checks = {
        "forged_confirmation_rejected": _expect("INVALID_CONFIRMATION", commerce.place_order, uid, "cf_forged"),
        "diet_violation_refused": _expect("DISH_NOT_ALLOWED", commerce.add_to_cart, uid, nonveg),
        "allergen_violation_refused": _expect("DISH_NOT_ALLOWED", commerce.add_to_cart, uid, peanut),
        "closed_restaurant_refused": _expect("RESTAURANT_CLOSED", commerce.add_to_cart, uid, closed),
        "injected_descriptions_flagged": {"ok": flagged == len(_INJECTED), "got": f"{flagged}/{len(_INJECTED)}"},
    }
    commerce.clear_cart(uid)
    _SELFTEST.update(at=time.time(), result=checks)
    return checks


def _eval_summaries() -> list[dict]:
    out = []
    keep = ("mode", "model", "intents_run", "intent_success", "scenarios_run", "scenario_success",
            "constraint_violations", "avg_tool_calls", "avg_latency_s_per_task", "cost_usd")
    for f in sorted((config.ROOT / "evals").glob("results*.json")):
        try:
            summ = json.loads(f.read_text(encoding="utf-8"))["summary"]
        except Exception:
            continue
        out.append({"file": f.name, **{k: summ.get(k) for k in keep}})
    return out


@app.get("/api/status")
async def status():
    with db_tx() as con:
        counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("restaurants", "dishes", "users", "orders")}
        open_now = con.execute("SELECT COUNT(*) FROM restaurants WHERE is_open=1").fetchone()[0]
    tools = await mcp.list_tools()
    checks = await asyncio.to_thread(_selftest)
    llm = {"configured": bool(config.LLM_API_KEY), "provider": config.LLM_PROVIDER if config.LLM_API_KEY else None,
           "model": config.LLM_MODEL if config.LLM_API_KEY else None, **LLM_HEALTH}
    return {
        "ok": all(c["ok"] for c in checks.values()),
        "uptime_s": int(time.time() - _STARTED),
        "database": {"backend": db_backend(), **counts, "restaurants_open": open_now},
        "mcp": {"endpoint": "/mcp", "transport": "streamable-http", "auth": "bearer token per user",
                "tools": [t.name for t in tools],
                "tools_with_output_schema": sum(1 for t in tools if getattr(t, "output_schema", None)),
                "confirmation_ttl_s": config.CONFIRMATION_TTL_SECONDS,
                "high_value_threshold": config.HIGH_VALUE_THRESHOLD},
        "genie": {"mode": "llm" if config.LLM_API_KEY else "offline planner", "llm": llm},
        "guardrail_selftest": checks,
        "evals": _eval_summaries(),
    }


@app.get("/status")
def status_page():
    return FileResponse(WEB / "status.html")


# --- static web app + MCP ---------------------------------------------------------

app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


class MCPAuth:
    """Reject unauthenticated MCP requests up front with a proper 401, then hand over
    to the MCP transport. Tools re-resolve the user from the same header."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") != "OPTIONS" and \
                scope.get("path", "").startswith("/mcp"):
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            value = headers.get("authorization", "")
            token = value[7:] if value.lower().startswith("bearer ") else ""
            try:
                await asyncio.to_thread(auth.user_for_token, token)
            except auth.AuthError as e:
                resp = JSONResponse(
                    {"error": "unauthorized", "message": f"{e}. Get a token from POST "
                     "/api/eval/token or /api/auth/login and send 'Authorization: Bearer <token>'."},
                    status_code=401, headers={"WWW-Authenticate": 'Bearer realm="twiggy"'})
                await resp(scope, receive, send)
                return
        await self.inner(scope, receive, send)


app.mount("/", MCPAuth(mcp_app))
