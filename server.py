"""HTTP entry points, token boundary, and private event streams."""

import asyncio
import json
import logging
import re
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from pydantic import BaseModel, Field, ValidationError, validate_call
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import storage
from agent import turn
from catalog import CENTRES, ROOT, Profile
from commerce import (
    add_to_cart,
    cancel_order,
    current_user,
    get_menu,
    history,
    mcp,
    place_order,
    preview_order,
    receipt,
    search_restaurants,
    track_order,
    view_cart,
)

locks = WeakValueDictionary()
attempts = defaultdict(deque)
logger = logging.getLogger("twiggy")


def limit(request, maximum):
    now = time.monotonic()
    key = (request.client.host if request.client else "internal", request.url.path)
    recent = attempts[key]
    while recent and recent[0] < now - 60:
        recent.popleft()
    if len(recent) >= maximum:
        raise ValueError("Too many requests. Try again in one minute.")
    recent.append(now)


def json_error(msg, code):
    return JSONResponse({"error": msg}, status_code=code)


class Boundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        path = scope["path"]
        if req.headers.get("origin") and urlsplit(
            req.headers["origin"]
        ).netloc != req.headers.get("host"):
            return await json_error("Origin is not permitted.", 403)(
                scope, receive, send
            )
        public = {
            "/api/eval/token",
            "/api/auth/login",
            "/api/auth/signup",
            "/api/config",
        }
        if (
            path.startswith("/api/") or path.rstrip("/") == "/mcp"
        ) and path not in public:
            scheme, _, token = req.headers.get("authorization", "").partition(" ")
            uid = (
                storage.identity(token)
                if scheme.lower() == "bearer" and token
                else None
            )
            if uid is None:
                return await JSONResponse(
                    {"error": "A valid bearer token is required."},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)
            ctx = current_user.set(uid)
            scope["token"] = token
            try:
                return await self.app(scope, receive, send)
            finally:
                current_user.reset(ctx)
        return await self.app(scope, receive, send)


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    profile: Profile = Field(default_factory=Profile)


async def body(req):
    buf = bytearray()
    async for chunk in req.stream():
        buf.extend(chunk)
        if len(buf) > 16000:
            raise ValueError("Request too large.")
    data = json.loads(buf)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")  # noqa: TRY004 - handled as a client input error
    return data


async def auth(req):
    action = req.url.path.rsplit("/", 1)[-1]
    limit(req, 100 if action == "token" else 20)
    data = await body(req)
    if action == "token":
        token = storage.create(Profile.model_validate(data))
    else:
        item = Credentials.model_validate(data)
        email = item.email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise ValueError("Enter a valid email address.")
        token = (
            await asyncio.to_thread(
                storage.create,
                item.profile,
                email,
                item.password,
                req.headers.get("authorization", "").removeprefix("Bearer ").strip(),
            )
            if action == "signup"
            else await asyncio.to_thread(storage.login, email, item.password)
        )
    return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


async def profile(req):
    uid = current_user.get()
    if req.method == "PUT":
        p = Profile.model_validate(await body(req))
        with storage.transaction() as db:
            row = storage.user(db, uid)
            receipt(json.loads(row["cart"]), p)
            db.execute(
                "UPDATE users SET profile=?,confirmation=NULL,dialogue='{}' WHERE id=?",
                (p.model_dump_json(), uid),
            )
            db.execute("DELETE FROM chat_views WHERE user_id=?", (uid,))
    row = storage.read_user(uid)
    return JSONResponse({"profile": json.loads(row["profile"]), "email": row["email"]})


async def logout(req):
    with storage.transaction() as db:
        db.execute(
            "DELETE FROM sessions WHERE digest=?", (storage.digest(req.scope["token"]),)
        )
    return JSONResponse({"ok": True})


def event(kind, payload):
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def stream(gen):
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def chat(req):
    uid = current_user.get()
    limit(req, 150)
    data = await body(req)
    message = data.get("message")
    view_id = data.get("view_id")
    confirmation_id = data.get("confirmation_id")
    if view_id is not None and (
        not isinstance(view_id, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", view_id)
    ):
        raise ValueError("Invalid chat view.")
    if view_id is None and (
        req.headers.get("sec-fetch-mode") or req.headers.get("origin")
    ):
        raise ValueError("Reload Genie to start a new chat view.")
    if confirmation_id is not None and (
        not view_id
        or not isinstance(confirmation_id, str)
        or len(confirmation_id) > 128
    ):
        raise ValueError("Invalid preview reference.")
    if not isinstance(message, str) or not 0 < len(message.strip()) <= 1500:
        raise ValueError("Write a message between 1 and 1,500 characters.")
    lock = locks.setdefault(uid, asyncio.Lock())
    if lock.locked():
        return json_error("Finish the current turn first.", 409)

    async def events():
        q = asyncio.Queue()

        async def emit(kind, payload):
            await q.put(event(kind, payload))

        async def run():
            async with lock:
                try:
                    text = await turn(
                        app,
                        uid,
                        req.scope["token"],
                        message,
                        emit,
                        view_id,
                        confirmation_id,
                    )
                    for chunk in re.findall(r"\S+\s*", text):
                        await emit("delta", chunk)
                        await asyncio.sleep(0.005)
                except Exception:
                    logger.exception("Chat turn failed")
                    await emit(
                        "error",
                        "The ordering service could not finish this turn. Check your cart and retry.",
                    )
                finally:
                    await emit("done", {})

        task = asyncio.create_task(run())
        try:
            while True:
                e = await q.get()
                yield e
                if e.startswith("event: done"):
                    break
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return stream(events())


async def order_events(req):
    oid = req.path_params["oid"]
    track_order(oid)

    async def events():
        last = None
        while True:
            order = track_order(oid)
            if order.status != last:
                yield event("order", order.model_dump())
                last = order.status
            if last in {"DELIVERED", "CANCELLED"}:
                break
            await asyncio.sleep(2)

    return stream(events())


rest_call = lru_cache(maxsize=16)(validate_call)


async def api(req):
    path = req.url.path
    if path == "/api/orders":
        return JSONResponse({"orders": history(current_user.get())})
    if path == "/api/restaurants":
        raw = dict(req.query_params)
        if "exclude_allergens" in raw:
            raw["exclude_allergens"] = raw["exclude_allergens"].split(",")
        tool = search_restaurants
    elif path.endswith("/menu"):
        raw, tool = {"restaurant_id": req.path_params["rid"]}, get_menu
    elif path.startswith("/api/orders/") and "oid" in req.path_params:
        raw, tool = (
            {"order_id": req.path_params["oid"]},
            cancel_order if path.endswith("/cancel") else track_order,
        )
    else:
        tool = {
            "/api/cart": view_cart if req.method == "GET" else add_to_cart,
            "/api/preview": preview_order,
            "/api/checkout": place_order,
        }[path]
        raw = await body(req) if req.method == "POST" else {}
    return JSONResponse(rest_call(tool)(**raw).model_dump())


async def errors(req, exc):
    if isinstance(exc, ValidationError):
        message = " ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
        )
    else:
        message = str(exc)
    return json_error(message, 400)


@asynccontextmanager
async def lifespan(app):
    storage.init()
    async with mcp.session_manager.run():
        yield


async def home(req):
    return FileResponse(ROOT / "static" / "index.html")


async def config(req):
    return JSONResponse({"cities": list(CENTRES)})


async def health(req):
    return JSONResponse({"status": "ok"})


routes = [
    Route("/", home),
    Route("/health", health),
    Route("/api/config", config),
    *[
        Route(path, auth, methods=["POST"])
        for path in ("/api/eval/token", "/api/auth/signup", "/api/auth/login")
    ],
    Route("/api/profile", profile, methods=["GET", "PUT"]),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/chat", chat, methods=["POST"]),
    Route("/api/restaurants", api),
    Route("/api/restaurants/{rid}/menu", api),
    Route("/api/cart", api, methods=["GET", "POST"]),
    Route("/api/preview", api, methods=["POST"]),
    Route("/api/checkout", api, methods=["POST"]),
    Route("/api/orders", api),
    Route("/api/orders/{oid}", api),
    Route("/api/orders/{oid}/cancel", api, methods=["POST"]),
    Route("/api/orders/{oid}/events", order_events),
    Mount("/static", app=StaticFiles(directory=ROOT / "static")),
    Mount("/", app=mcp.streamable_http_app()),
]
app = Starlette(
    routes=routes, lifespan=lifespan, exception_handlers={ValueError: errors}
)
app.add_middleware(Boundary)
