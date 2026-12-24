"""FastAPI app: REST API + MCP server at /mcp + Genie web app, in one deployable service."""
import asyncio
import contextlib
import json
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import auth, commerce, group
from app.db import get_db, session_scope
from app.errors import ServiceError
from app.mcp_server import mcp
from app.schemas import Profile, TokenOut
from app.seed import seed

STATIC = Path(__file__).parent / "static"
_genie = None  # created lazily so tests can inject a fake LLM


def get_genie():
    global _genie
    if _genie is None:
        from app.agent import Genie
        _genie = Genie()
    return _genie


def set_genie(genie):
    global _genie
    _genie = genie


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    seed()  # create tables + load dataset on first boot
    async with mcp.session_manager.run():  # needed for the MCP Streamable HTTP transport
        yield


app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)

# Mount the MCP endpoint (POST/GET /mcp) directly on the FastAPI router.
for route in mcp.streamable_http_app().routes:
    app.router.routes.append(route)


@app.middleware("http")
async def mcp_auth(request: Request, call_next):
    """Reject unauthenticated MCP calls early with a proper 401 (tools re-check the token too)."""
    if request.url.path.rstrip("/") == "/mcp" and request.method != "OPTIONS":
        token = auth.bearer_from_header(request.headers.get("authorization"))
        with session_scope() as db:
            ok = auth.user_from_token(db, token) is not None
        if not ok:
            return JSONResponse({"error": "unauthorized", "message": "Send Authorization: Bearer <token>. "
                                 "Get one from POST /api/eval/token or by logging in."}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="twiggy"'})
    return await call_next(request)


@app.exception_handler(ServiceError)
async def service_error_handler(_: Request, exc: ServiceError):
    return JSONResponse(exc.as_dict(), status_code=exc.status)


def current_user(authorization: str | None = Header(None), db: Session = Depends(get_db)):
    user = auth.user_from_token(db, auth.bearer_from_header(authorization))
    if user is None:
        raise HTTPException(401, "Missing or invalid bearer token")
    return user


def _done(db: Session, result):
    """Commit BEFORE the response is sent, so a client that immediately calls the
    next endpoint (e.g. place_order right after preview) always sees the data."""
    db.commit()
    return result


def _profile(u) -> Profile:
    return Profile(name=u.name, email=u.email, address=u.address, city=u.city, diet=u.diet, allergens=u.allergens,
                   budget=u.budget)


# ------------------------------------------------------------------ auth & profile

class EvalProfile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = 500
    address: str | None = None


class SignupIn(BaseModel):
    email: str
    password: str = Field(min_length=8)
    name: str = ""
    address: str = ""
    city: str = "Bengaluru"
    diet: str = "nonveg"
    allergens: list[str] = []
    budget: int = 500


class LoginIn(BaseModel):
    email: str
    password: str


class ProfileIn(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None


@app.post("/api/eval/token", response_model=TokenOut, tags=["eval"])
def eval_token(profile: EvalProfile, db: Session = Depends(get_db)):
    """Required contract: fresh user with this profile; returns an MCP bearer token."""
    return _done(db, TokenOut(token=auth.create_eval_user(db, profile.model_dump(exclude_none=True))))


@app.post("/api/auth/signup", tags=["auth"])
def signup(body: SignupIn, db: Session = Depends(get_db)):
    data = body.model_dump()
    user, token = auth.signup(db, data.pop("email"), data.pop("password"), data)
    return _done(db, {"token": token, "profile": _profile(user)})


@app.post("/api/auth/login", tags=["auth"])
def login(body: LoginIn, db: Session = Depends(get_db)):
    user, token = auth.login(db, body.email, body.password)
    return _done(db, {"token": token, "profile": _profile(user)})


@app.get("/api/me", response_model=Profile, tags=["auth"])
def me(user=Depends(current_user)):
    return _profile(user)


@app.put("/api/me", response_model=Profile, tags=["auth"])
def update_me(body: ProfileIn, user=Depends(current_user), db: Session = Depends(get_db)):
    auth.apply_profile(user, body.model_dump(exclude_none=True))
    db.flush()
    return _done(db, _profile(user))


# ------------------------------------------------------------------ commerce REST

@app.get("/api/restaurants", tags=["commerce"])
def search(q: str | None = None, cuisine: str | None = None, veg_only: bool = False, max_price: int | None = None,
           min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
           max_spice: int | None = None, city: str | None = None, include_closed: bool = False, limit: int = 8,
           user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.search_restaurants(db, user, q, city, cuisine, veg_only, max_price, min_rating,
                                                 max_eta_minutes, min_spice, max_spice, include_closed, limit))


@app.get("/api/restaurants/{restaurant_id}/menu", tags=["commerce"])
def menu(restaurant_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.get_menu(db, user, restaurant_id))


class CartIn(BaseModel):
    dish_id: str
    quantity: int = 1
    mode: str = "add"
    replace_cart: bool = False


@app.get("/api/cart", tags=["commerce"])
def get_cart(user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.view_cart(db, user))


@app.post("/api/cart/items", tags=["commerce"])
def cart_add(body: CartIn, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.add_to_cart(db, user, body.dish_id, body.quantity, body.mode, body.replace_cart))


@app.delete("/api/cart", tags=["commerce"])
def cart_clear(user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.clear_cart(db, user))


@app.post("/api/orders/preview", tags=["commerce"])
def order_preview(max_total: int | None = None, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.preview_order(db, user, max_total))


class PlaceIn(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False
    confirm_over_budget: bool = False


@app.post("/api/orders", tags=["commerce"])
def order_place(body: PlaceIn, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.place_order(db, user, body.confirmation_id, body.confirm_high_value, body.confirm_over_budget))


@app.get("/api/orders", tags=["commerce"])
def orders(user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, {"orders": commerce.list_orders(db, user)})


@app.get("/api/orders/{order_id}", tags=["commerce"])
def order_get(order_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.track_order(db, user, order_id))


@app.post("/api/orders/{order_id}/cancel", tags=["commerce"])
def order_cancel(order_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, commerce.cancel_order(db, user, order_id))


@app.get("/api/orders/{order_id}/stream", tags=["commerce"])
async def order_stream(order_id: str, token: str):
    """G3: live order tracking over Server-Sent Events (token in query: EventSource can't set headers)."""
    with session_scope() as db:
        user = auth.user_from_token(db, token)
        if user is None:
            raise HTTPException(401, "invalid token")
        commerce.track_order(db, user, order_id)  # 404 early if not theirs

    async def events():
        last = None
        while True:
            with session_scope() as db:
                o = commerce.track_order(db, user, order_id)
            if o.status != last:
                last = o.status
                yield f"data: {o.model_dump_json()}\n\n"
            if o.status in ("DELIVERED", "CANCELLED"):
                break
            await asyncio.sleep(2)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ------------------------------------------------------------------ group orders (bonus)

class GroupItemIn(BaseModel):
    dish_id: str
    quantity: int = 1
    name: str = Field("", max_length=40)


@app.post("/api/group", tags=["group"])
def group_create(user=Depends(current_user), db: Session = Depends(get_db)):
    return _done(db, group.create_group(db, user))


@app.get("/api/group/{code}", tags=["group"])
def group_get(code: str, db: Session = Depends(get_db)):
    return _done(db, group.group_view(db, code))


@app.post("/api/group/{code}/items", tags=["group"])
def group_add_item(code: str, body: GroupItemIn, db: Session = Depends(get_db)):
    return _done(db, group.group_add(db, code, body.dish_id, body.quantity, body.name))


@app.get("/g/{code}", include_in_schema=False)
def group_page(code: str):
    return FileResponse(STATIC / "group.html")


# ------------------------------------------------------------------ Genie chat

class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


@app.post("/api/chat", tags=["genie"])
async def chat(body: ChatIn, authorization: str | None = Header(None)):
    """Streams Genie's reply as Server-Sent Events: tokens, tool calls, cart updates, previews."""
    token = auth.bearer_from_header(authorization)
    with session_scope() as db:
        user = auth.user_from_token(db, token)
    if user is None:
        raise HTTPException(401, "Missing or invalid bearer token")

    async def events():
        try:
            async for ev in get_genie().run_turn(token, user, body.conversation_id, body.message):
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
        except Exception as e:  # surface the real error in the chat instead of a dead stream
            while isinstance(e, BaseExceptionGroup) and e.exceptions:  # MCP client wraps errors in task groups
                e = e.exceptions[0]
            detail = getattr(e, "body", None)  # the provider's own error message, if any
            text = f"{type(e).__name__}: {e}" + (f" | {json.dumps(detail)[:400]}" if detail else "")
            yield f"data: {json.dumps({'type': 'error', 'message': text[:600]})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ web app & health

@app.get("/health")
def health():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
