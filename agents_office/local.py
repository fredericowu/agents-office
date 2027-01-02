"""The local app: one office on this machine, fed by hook emitters, shown to whoever opens ``http://127.0.0.1:<port>``.

``build_local_app(cfg)`` returns the ASGI app. It is the ONLY place that calls a ``ViewAuth`` (``LocalViewAuth``: every caller that got
past the guard sees every building, because the guard is the whole trust boundary of a local office).

Default deny: the routes are the short list ``LOCAL_ROUTES`` and nothing else exists (the static viewer files are served for GET
only, the DJ files only when the ``dj`` flag is on). The guard (``LocalGuard``, pure ASGI so the SSE stream is never buffered):

- the process binds ``127.0.0.1`` only (``HOST``; ``serve`` has no host argument);
- a ``Host`` header that is not this server's own answers 421 (DNS rebinding: a page on another name cannot read this office);
- a write (POST, PUT, PATCH, DELETE) needs an ``Origin`` equal to the ``Host``; the WebSocket upgrade too;
- ``/ingest/v1/events`` is the opposite: a request that carries an ``Origin`` is refused (a browser never posts events);
- there is no CORS anywhere: no ``Access-Control-*`` header is ever sent and ``OPTIONS`` is a 405;
- every response carries a strict Content-Security-Policy;
- approvals are off: a ``permission`` event is dropped on ingest, so the page never shows a question it has no route to answer.

The hub is built with a non-empty tenant (``local``) and a ``world_doc_source`` that answers ``{rev, doc}`` with the bundled seed:
a hub with an empty tenant never reads its world (hub.py ``_refresh_world`` / ``load_world``).

Pure engine: FastAPI and the standard library.
"""

from __future__ import annotations

import hmac
import html
import json
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import ingest as ingest_mod
from . import live, push as push_mod, static, world
from .access import FULL, Access
from .hub import Hub
from .scope import Scope
from .seal import KeyStore, Receiver
from .serve import ChainStatic, Features
from .tower import clean_tower_name

HOST = "127.0.0.1"
DEFAULT_PORT = 9440
DEFAULT_NAME = "AW's Office"
TENANT = "local"
INGEST_TOKEN_FILE = "ingest_token"
KEYS_DIR = "keys"
PUBLIC_KEY_FILE = "hub_public.key"
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
NO_STORE = {"Cache-Control": "no-store"}

# The whole route table. Anything not listed here does not exist.
LOCAL_ROUTES = (
    ("GET", "/"), ("GET", "/index.html"), ("GET", "/api/stream"), ("GET", "/api/status"), ("GET", "/api/tower"),
    ("GET", "/api/features"), ("GET", "/api/me"), ("GET", "/api/world/structure"), ("GET", "/api/appearance"),
    ("POST", "/api/presence"), ("WS", "/api/play"), ("POST", ingest_mod.PATH),
)


@dataclass(frozen=True)
class LocalConfig:
    data_dir: Path
    port: int = DEFAULT_PORT
    name: str = DEFAULT_NAME      # the office name: sign (uppercased), header, document.title
    dj: bool = False              # the rooftop DJ: off by default, no DJ route, dj.js never imported, booth hidden
    cinematic: bool = False       # the GFX > Cinematic tier: off by default, no option, cinematic.js and vendor/ postprocessing 404
    use_keyring: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        object.__setattr__(self, "name", clean_tower_name(self.name) or DEFAULT_NAME)
        if not isinstance(self.port, int) or isinstance(self.port, bool) or not 1 <= self.port <= 65535:
            raise ValueError("port must be 1-65535")

    @property
    def hosts(self) -> frozenset:
        return frozenset({f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"})


def _plugin_config(data: Path) -> dict:
    """What the plugin's setup wrote to ``<data_dir>/config.json`` (office name, port, DJ flag); ``{}`` when there is none."""
    try:
        doc = json.loads((data / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    out: dict[str, Any] = {}
    office, loc, dj, cin = (doc.get(k) if isinstance(doc.get(k), dict) else {} for k in ("office", "local", "dj", "cinematic"))
    if isinstance(office.get("name"), str):
        out["name"] = office["name"]
    if isinstance(loc.get("port"), int) and not isinstance(loc.get("port"), bool):
        out["port"] = loc["port"]
    if isinstance(dj.get("enabled"), bool):
        out["dj"] = dj["enabled"]
    if isinstance(cin.get("enabled"), bool):
        out["cinematic"] = cin["enabled"]
    return out


def config_from_env(env=None, **over: Any) -> LocalConfig:
    """Arguments over the environment over the plugin's ``config.json`` over the defaults."""
    env = os.environ if env is None else env
    data = over.pop("data_dir", None) or env.get("AGENTS_OFFICE_HOME") or str(Path.home() / ".agents-office")
    file = _plugin_config(Path(data))
    kw = {"port": int(env.get("AGENTS_OFFICE_PORT") or file.get("port") or DEFAULT_PORT),
          "name": env.get("AGENTS_OFFICE_NAME") or file.get("name") or DEFAULT_NAME,
          "dj": env.get("AGENTS_OFFICE_DJ", "") in ("1", "true", "yes") or file.get("dj") is True,
          "cinematic": env.get("AGENTS_OFFICE_CINEMATIC", "") in ("1", "true", "yes") or file.get("cinematic") is True,
          "use_keyring": env.get("AGENTS_OFFICE_KEYRING", "1") not in ("0", "false", "no")}
    kw.update({k: v for k, v in over.items() if v is not None})
    return LocalConfig(Path(data), **kw)


# ------------------------------------------------------------------------------------------------ custody on disk


def key_store(cfg: LocalConfig) -> KeyStore:
    return KeyStore(cfg.data_dir / KEYS_DIR, use_keyring=cfg.use_keyring)


def ingest_token(cfg: LocalConfig, *, create: bool = True) -> str:
    """The bearer token the emitter posts with: a 0600 file, minted on first use."""
    path = cfg.data_dir / INGEST_TOKEN_FILE
    if path.is_file():
        return path.read_text().strip()
    if not create:
        return ""
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


class _LocalAuth:
    def __init__(self, token: str):
        self._token = token.encode()

    def authenticate(self, token: str):
        return "local" if token and hmac.compare_digest(token.encode(), self._token) else None


class _LocalKeys:
    def __init__(self, receiver: Receiver):
        self._r = receiver

    def receiver_for(self, identity: Any) -> Receiver | None:
        return self._r


class LocalPushState(push_mod.PushState):
    """Approvals are off in a local office: a ``permission`` event is refused, so no question is ever opened."""

    def ingest(self, raw_events: list) -> dict:
        kept = [e for e in raw_events if not (isinstance(e, dict) and e.get("kind") == "permission")]
        out = super().ingest(kept)
        dropped = len(raw_events) - len(kept)
        if dropped:
            out["rejected"] += dropped
            self.counts["rejected"] += dropped
        return out


class LocalPushSource(push_mod.PushSource):
    """A push source that primes an empty office: with nothing pushed yet the plain source leaves the tower to other sources, and a
    local hub has none, so a viewer would wait for the first event before it is sent anything."""

    async def feed(self, port, now: float) -> bool:
        self.store.release()   # the plain source releases first; an event delivered since the last tick makes the store ``ever``
        if not self.store.ever:
            port.set_roster([], [], [])
            self.state = ""
            return True
        return await super().feed(port, now)


class LocalViewAuth:
    """Every caller that passed the guard sees every building."""

    async def __call__(self, request: Any) -> Access:
        return FULL


# ------------------------------------------------------------------------------------------------ the guard


class LocalGuard:
    """Pure ASGI (a BaseHTTPMiddleware would buffer the SSE stream): Host, same-origin writes, ingest without Origin, CSP."""

    def __init__(self, app, cfg: LocalConfig):
        self.app, self.hosts = app, cfg.hosts
        origins = " ".join(f"ws://{h}" for h in sorted(self.hosts))
        self.csp = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                    f"font-src 'self' data:; media-src 'self' blob:; worker-src 'self' blob:; connect-src 'self' {origins}; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'")

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host, origin = h.get("host", "").lower(), h.get("origin")
        refuse = None
        if host not in self.hosts:
            refuse = (421, "misdirected_host")
        elif scope["type"] == "websocket":
            if origin is None or origin.lower() != f"http://{host}":
                refuse = (403, "cross_origin")
        elif scope["path"] == ingest_mod.PATH:
            if origin is not None:
                refuse = (403, "origin_refused")
        elif scope["method"] in WRITE_METHODS and (origin is None or origin.lower() != f"http://{host}"):
            refuse = (403, "cross_origin")
        if refuse is not None:
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await self._respond(JSONResponse({"error": refuse[1]}, status_code=refuse[0]), scope, receive, send)
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": self._secure(message["headers"])}
            await send(message)

        await self.app(scope, receive, guarded_send)

    def _secure(self, headers):
        hdrs = [(k, v) for k, v in headers if not k.lower().startswith(b"access-control-")]   # no CORS, ever
        return hdrs + [(b"content-security-policy", self.csp.encode()), (b"x-content-type-options", b"nosniff"),
                       (b"referrer-policy", b"no-referrer")]

    async def _respond(self, response, scope, receive, send):
        async def guarded_send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": self._secure(message["headers"])}
            await send(message)
        await response(scope, receive, guarded_send)


# ------------------------------------------------------------------------------------------------ the app


def local_seed() -> dict:
    """A fresh copy of the bundled 4-floor seed. Read from the bundled directory itself: ``world.SEED_PATH`` is process-wide and a host
    that configures another world (the hosted app's) must not change what a local office draws."""
    return json.loads((static.bundled_dir() / "world_and_rules.json").read_text(encoding="utf-8"))


def build_local_hub(cfg: LocalConfig, state: push_mod.PushState | None = None) -> tuple[Hub, push_mod.PushState]:
    state = state or LocalPushState()
    async def world_rev(tenant: str) -> int:
        return 1

    async def world_doc(tenant: str) -> dict:
        return {"rev": 1, "doc": local_seed()}

    hub = Hub([LocalPushSource(state)], scope=Scope(tenant=TENANT, workspace="local"), world_source=world_rev,
              world_doc_source=world_doc)
    return hub, state


def build_local_app(cfg: LocalConfig) -> FastAPI:
    """The local office as an ASGI app. The only caller of a ``ViewAuth``."""
    view_auth = LocalViewAuth()
    features = Features(dj=cfg.dj, cinematic=cfg.cinematic)
    hub, state = build_local_hub(cfg)
    chain = static.static_chain([static.bundled_dir()])
    receiver = Receiver(key_store(cfg))
    token = ingest_token(cfg)

    @asynccontextmanager
    async def lifespan(app):
        yield
        await hub.shutdown()

    app = FastAPI(title="agents-office (local)", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.hub, app.state.push, app.state.cfg = hub, state, cfg
    app.include_router(ingest_mod.build_ingest_router(lambda ident: ingest_mod.PushTarget(state, hub.wake), _LocalAuth(token),
                                                      _LocalKeys(receiver)))

    async def _access(request: Request) -> Access:
        return await view_auth(request)

    def _page() -> HTMLResponse:
        index = chain.locate("index.html")
        text = index.read_text(encoding="utf-8")
        text = text.replace("<title>The AW Office</title>", f"<title>{html.escape(cfg.name)} — The AW Office</title>", 1)
        text = text.replace('id="towerName">THE AW OFFICE<', f'id="towerName">{html.escape(cfg.name.upper())}<', 1)
        return HTMLResponse(text, headers=NO_STORE)

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def page() -> HTMLResponse:
        return _page()

    @app.get("/api/stream")
    async def stream(request: Request, source: str = Query("live", pattern="^live$"),
                     cid: str = Query("", pattern=r"^[A-Za-z0-9]{0,32}$")) -> StreamingResponse:
        access = await _access(request)
        return StreamingResponse(live._live_frames(hub, access, request.headers.get("last-event-id")), media_type="text/event-stream",
                                 headers=live.SSE_HEADERS)

    @app.get("/api/status")
    async def status(request: Request) -> dict:
        access = await _access(request)
        return {"hub": hub.status(access), "subscribers": hub.subscribers, "primed": hub.reducer.primed}

    @app.get("/api/tower")
    async def tower(request: Request) -> dict:
        await _access(request)
        return {"name": cfg.name}

    @app.get("/api/features")
    async def features_body(request: Request) -> JSONResponse:
        return JSONResponse(features.public(), headers=NO_STORE)

    @app.get("/api/me")
    async def me(request: Request) -> JSONResponse:
        await _access(request)
        return JSONResponse({"can_write": False}, headers=NO_STORE)

    @app.get("/api/world/structure")
    async def world_structure(request: Request) -> JSONResponse:
        await _access(request)
        doc = world.resolved(local_seed())
        blds = doc.get("buildings") or []
        if blds and isinstance(blds[0], dict):   # the sign of the first building is the office name
            blds[0] = {**blds[0], "shell": {**blds[0].get("shell", {}), "sign": cfg.name.upper()}}
        return JSONResponse({"rev": 1, "valid": True, **doc}, headers=NO_STORE)

    @app.get("/api/appearance")
    async def appearance(request: Request) -> JSONResponse:
        await _access(request)
        return JSONResponse({"rev": 0, "profiles": {}, "can_edit": False}, headers=NO_STORE)

    @app.post("/api/presence")
    async def presence(request: Request) -> Response:
        await _access(request)
        return Response(status_code=204, headers=NO_STORE)

    @app.websocket("/api/play")
    async def play(ws: WebSocket) -> None:
        """No live room in a local office: the tab is told it only watches, so it never reports a missing route."""
        await ws.accept()
        await ws.send_text(json.dumps({"t": "hello", "v": 1, "id": "", "tick_ms": 1000, "watch": True}, separators=(",", ":")))
        try:
            while True:
                await ws.receive_text()
        except Exception:  # noqa: BLE001 - the tab left
            return

    app.mount("/", ChainStatic(chain, hidden=features.hidden()), name="frontend")
    return _guarded(app, cfg)


class _Guarded:
    """The app behind the guard; ``state`` and ``router`` stay reachable for tests and the CLI."""

    def __init__(self, app: FastAPI, cfg: LocalConfig):
        self.inner, self.state = app, app.state
        self._guard = LocalGuard(app, cfg)

    async def __call__(self, scope, receive, send):
        await self._guard(scope, receive, send)


def _guarded(app: FastAPI, cfg: LocalConfig) -> _Guarded:
    return _Guarded(app, cfg)


def serve(cfg: LocalConfig) -> None:  # pragma: no cover - process entrypoint
    import uvicorn
    uvicorn.run(build_local_app(cfg), host=HOST, port=cfg.port, log_level="warning")
