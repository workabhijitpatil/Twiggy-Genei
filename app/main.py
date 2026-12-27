"""Twiggy Genie FastAPI application — Commerce REST API, MCP server at /mcp, and Genie Web UI."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import commerce
from app.agent import (
    detect_llm_config,
    get_session_messages,
    get_time_of_day_suggestions,
    stream_agent_turn,
)
from app.config import CITY_CENTROIDS, HIGH_VALUE_THRESHOLD_INR, IS_VERCEL
from app.db import is_postgres
from app.mcp_server import build_mcp_server, create_mcp_http_app
from app.schemas import (
    AddToCartRequest,
    CancelOrderRequest,
    ChatRequest,
    EvalTokenRequest,
    GroupAddItemRequest,
    GroupCreateRequest,
    LoginRequest,
    PlaceOrderRequest,
    ProfileUpdateRequest,
    SignupRequest,
    UpdateCartItemRequest,
)
from app.security import verify_access_token
from app.seed import ensure_seeded
from app.simulator import advance_order_status, broker, run_simulator_loop

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Build MCP server instance before FastAPI so we can wire its lifespan
mcp_server = build_mcp_server()
authed_mcp_app = create_mcp_http_app(mcp_server)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_seeded()
    stop_event = asyncio.Event()
    # On Vercel serverless, order statuses progress lazily on read via sync_order_status()
    sim_task = None if IS_VERCEL else asyncio.create_task(run_simulator_loop(stop_event))
    try:
        # Enter FastMCP session manager lifespan if present
        sm = getattr(mcp_server, "session_manager", None)
        if sm is not None and hasattr(sm, "run"):
            async with sm.run():
                yield
        else:
            yield
    finally:
        stop_event.set()
        if sim_task is not None:
            sim_task.cancel()
            try:
                await sim_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="Twiggy Genie",
    description="Food delivery commerce API, authenticated Streamable HTTP MCP server (/mcp), and Genie AI ordering agent.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(commerce.CommerceError)
async def commerce_error_handler(_request: Request, exc: commerce.CommerceError):
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


# ---------------------------------------------------------------------------
# Auth dependencies
# ---------------------------------------------------------------------------
def require_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <token> header.")
    token = authorization[7:].strip()
    payload = verify_access_token(token)
    if not payload or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    return commerce.get_user_by_id(payload["sub"])


def optional_user(authorization: str | None = Header(default=None)) -> dict[str, Any] | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    payload = verify_access_token(authorization[7:].strip())
    if not payload or not payload.get("sub"):
        return None
    try:
        return commerce.get_user_by_id(payload["sub"])
    except commerce.CommerceError:
        return None


# ---------------------------------------------------------------------------
# Health & Meta
# ---------------------------------------------------------------------------
@app.middleware("http")
async def lazy_init_middleware(request: Request, call_next):
    # Guarantees schema & dataset exist even if a serverless runtime skips lifespan
    if not request.url.path.startswith("/static/"):
        ensure_seeded()
    return await call_next(request)


@app.get("/api/health")
def health():
    llm = detect_llm_config()
    return {
        "ok": True,
        "service": "twiggy-genie",
        "mcp_endpoint": "/mcp",
        "db_backend": "postgres" if is_postgres() else "sqlite",
        "runtime": "vercel" if IS_VERCEL else "standard",
        "cities": sorted(CITY_CENTROIDS.keys()),
        "high_value_threshold_inr": HIGH_VALUE_THRESHOLD_INR,
        "llm_mode": f"{llm['provider']}:{llm['model']}" if llm else "deterministic_local",
    }


# ---------------------------------------------------------------------------
# Required Evaluation Token Contract: POST /api/eval/token
# ---------------------------------------------------------------------------
@app.post("/api/eval/token")
def eval_token(req: EvalTokenRequest):
    """Create a fresh isolated user matching the test profile and return a usable MCP bearer token."""
    return commerce.create_eval_user_and_token(
        diet=req.diet,
        allergens=req.allergens,
        city=req.city,
        budget=req.budget,
        address=req.address,
        name=req.name,
    )


# ---------------------------------------------------------------------------
# Auth & Profile (M1)
# ---------------------------------------------------------------------------
@app.post("/api/auth/signup")
def signup(req: SignupRequest):
    return commerce.signup_user(
        name=req.name,
        email=req.email,
        password=req.password,
        city=req.city,
        address=req.address,
        diet=req.diet,
        allergens=req.allergens,
        default_budget=req.default_budget,
    )


@app.post("/api/auth/login")
def login(req: LoginRequest):
    return commerce.login_user(email=req.email, password=req.password)


@app.get("/api/auth/me")
def me(user: dict[str, Any] = Depends(require_user)):
    prefs = commerce.get_user_preferences(user["id"])
    return {
        "ok": True,
        "user": user,
        "preferences": prefs,
        "suggestions": get_time_of_day_suggestions(user["city"]),
    }


@app.put("/api/auth/profile")
def update_profile(req: ProfileUpdateRequest, user: dict[str, Any] = Depends(require_user)):
    updated = commerce.update_user_profile(user["id"], req.model_dump(exclude_none=True))
    return {"ok": True, "user": updated}


@app.get("/api/profile/preferences")
def preferences(user: dict[str, Any] = Depends(require_user)):
    return {
        "ok": True,
        "preferences": commerce.get_user_preferences(user["id"]),
        "suggestions": get_time_of_day_suggestions(user["city"]),
    }


# ---------------------------------------------------------------------------
# Commerce API: Restaurants & Menus (M2)
# ---------------------------------------------------------------------------
@app.get("/api/restaurants")
def list_restaurants(
    city: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    query: str | None = Query(default=None),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, ge=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    only_open: bool = Query(default=True),
    price_band: int | None = Query(default=None, ge=1, le=4),
    limit: int = Query(default=20, ge=1, le=40),
    user: dict[str, Any] | None = Depends(optional_user),
):
    return commerce.search_restaurants(
        user=user,
        city=city,
        cuisine=cuisine,
        query=query,
        veg_only=veg_only,
        jain_only=jain_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        only_open=only_open,
        price_band=price_band,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    query: str | None = Query(default=None),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, ge=0),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    safe_only: bool = Query(default=False),
    user: dict[str, Any] | None = Depends(optional_user),
):
    return commerce.get_menu(
        restaurant_id,
        user=user,
        query=query,
        veg_only=veg_only,
        jain_only=jain_only,
        max_price=max_price,
        max_spice=max_spice,
        min_spice=min_spice,
        safe_only=safe_only,
    )


# ---------------------------------------------------------------------------
# Cart (M2 + M5)
# ---------------------------------------------------------------------------
@app.get("/api/cart")
def get_cart(user: dict[str, Any] = Depends(require_user)):
    return commerce.view_cart(user["id"])


@app.post("/api/cart/items")
def add_cart_item(req: AddToCartRequest, user: dict[str, Any] = Depends(require_user)):
    return commerce.add_to_cart(user["id"], req.dish_id, req.quantity)


@app.patch("/api/cart/items/{dish_id}")
def patch_cart_item(dish_id: str, req: UpdateCartItemRequest, user: dict[str, Any] = Depends(require_user)):
    return commerce.update_cart_item(user["id"], dish_id, req.quantity)


@app.delete("/api/cart/items/{dish_id}")
def delete_cart_item(dish_id: str, user: dict[str, Any] = Depends(require_user)):
    return commerce.update_cart_item(user["id"], dish_id, 0)


@app.delete("/api/cart")
def empty_cart(user: dict[str, Any] = Depends(require_user)):
    return commerce.clear_cart(user["id"])


# ---------------------------------------------------------------------------
# Orders & Live Tracking SSE (M2 + G3)
# ---------------------------------------------------------------------------
@app.post("/api/orders/preview")
def preview_order_api(user: dict[str, Any] = Depends(require_user)):
    return commerce.preview_order(user["id"])


@app.post("/api/orders")
def place_order_api(req: PlaceOrderRequest, user: dict[str, Any] = Depends(require_user)):
    return commerce.place_order(
        user["id"],
        req.confirmation_id,
        confirm_high_value=req.confirm_high_value,
        confirmed_amount=req.confirmed_amount,
    )


@app.get("/api/orders")
def my_orders(user: dict[str, Any] = Depends(require_user)):
    return {"ok": True, "orders": commerce.list_orders(user["id"])}


@app.get("/api/orders/{order_id}")
def get_order(order_id: str, user: dict[str, Any] = Depends(require_user)):
    return commerce.track_order(user["id"], order_id)


@app.post("/api/orders/{order_id}/cancel")
def cancel_order_api(order_id: str, req: CancelOrderRequest, user: dict[str, Any] = Depends(require_user)):
    return commerce.cancel_order(user["id"], order_id, req.reason)


@app.post("/api/orders/{order_id}/advance")
def advance_order_api(order_id: str, user: dict[str, Any] = Depends(require_user)):
    """Demo helper: advance the caller's own order by one lifecycle state."""
    order = advance_order_status(order_id.strip().upper(), user_id=user["id"])
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    return {"ok": True, "order": order}


@app.get("/api/orders/{order_id}/stream")
async def stream_order_status(order_id: str, token: str | None = Query(default=None), authorization: str | None = Header(default=None)):
    """SSE stream pushing live order status transitions into Genie chat (G3)."""
    raw_token = token or (authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else "")
    payload = verify_access_token(raw_token) if raw_token else None
    if not payload or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Valid auth token required.")
    uid = payload["sub"]
    oid = order_id.strip().upper()
    initial = commerce.track_order(uid, oid)["order"]

    async def event_gen():
        q = broker.subscribe(oid)
        last_status = initial["status"]
        try:
            yield f"event: status\ndata: {json.dumps(initial)}\n\n"
            if last_status in ("DELIVERED", "CANCELLED"):
                return
            poll_timeout = 6.0 if IS_VERCEL else 20.0
            while True:
                try:
                    update = await asyncio.wait_for(q.get(), timeout=poll_timeout)
                    last_status = update["status"]
                    yield f"event: status\ndata: {json.dumps(update)}\n\n"
                    if last_status in ("DELIVERED", "CANCELLED"):
                        return
                except asyncio.TimeoutError:
                    # On serverless/multi-instance Postgres, check lazy progression on poll
                    refreshed = commerce.track_order(uid, oid)["order"]
                    if refreshed["status"] != last_status:
                        last_status = refreshed["status"]
                        yield f"event: status\ndata: {json.dumps(refreshed)}\n\n"
                        if last_status in ("DELIVERED", "CANCELLED"):
                            return
                    else:
                        yield ": keepalive\n\n"
        finally:
            broker.unsubscribe(oid, q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Genie Chat SSE (M4 + G1)
# ---------------------------------------------------------------------------
@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, user: dict[str, Any] = Depends(require_user)):
    return StreamingResponse(
        stream_agent_turn(user["id"], req.message, session_id=req.session_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/chat/{session_id}/messages")
def chat_history(session_id: str, user: dict[str, Any] = Depends(require_user)):
    return {"ok": True, "messages": get_session_messages(user["id"], session_id)}


# ---------------------------------------------------------------------------
# Group Orders (Bonus)
# ---------------------------------------------------------------------------
@app.post("/api/groups")
def create_group(req: GroupCreateRequest, user: dict[str, Any] = Depends(require_user)):
    return commerce.create_group_order(user["id"], req.title, city=req.city, restaurant_id=req.restaurant_id)


@app.get("/api/groups/{code}")
def get_group(code: str):
    return commerce.get_group_order(code)


@app.post("/api/groups/{code}/items")
def add_group_item(code: str, req: GroupAddItemRequest):
    return commerce.add_item_to_group(code, req.member_name, req.dish_id, req.quantity, req.note)


@app.post("/api/groups/{code}/import")
def import_group(code: str, user: dict[str, Any] = Depends(require_user)):
    return commerce.import_group_to_host_cart(code, user["id"])


# ---------------------------------------------------------------------------
# Mount Authenticated MCP Server at /mcp
# ---------------------------------------------------------------------------
# Mount Authenticated MCP Server at /mcp AND rewrite bare /mcp -> /mcp/ to avoid 307 redirects on POST
class _MCPSlashNormalizer:
    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
            if "raw_path" in scope:
                scope["raw_path"] = b"/mcp/"
        await self.asgi_app(scope, receive, send)


app.add_middleware(_MCPSlashNormalizer)
app.mount("/mcp", authed_mcp_app)

# ---------------------------------------------------------------------------
# Static Assets & Web App Routes
# ---------------------------------------------------------------------------
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index_page():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/group/{code}")
def group_page(code: str):
    return FileResponse(STATIC_DIR / "group.html")
