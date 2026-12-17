"""FastAPI app factory + dashboard routes.

    python -m monitor_server.web.app        # WEB_HOST/WEB_PORT (+ SSL_* = HTTPS) from server/.env
    uvicorn monitor_server.web.app:app --host 127.0.0.1 --port 8000   # plain HTTP, dev

The dashboard pages only carry who is logged in (username, role, id). All
activity data is fetched by the browser from the role-scoped /api endpoints,
using the signed session cookie, so the API alone decides what anyone can see.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from monitor_server import auth, config, db
from monitor_server.api import (
    routes_admin,
    routes_auth,
    routes_events,
    routes_export,
    routes_ingest,
)
from monitor_server.deps import CurrentUser, DashboardAdminDep, user_from_token

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=WEB_DIR / "templates")

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_SECURITY_HEADERS = {
    # Scripts and styles only from our own /static: injected markup can't run.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}
# Sent only on HTTPS responses: browsers then refuse plain HTTP to this host.
_HSTS = "max-age=31536000"


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    s = config.settings
    db.init_db()
    if config.DEFAULT_SECRET in (s.jwt_secret, s.session_secret):
        log.warning(
            "JWT_SECRET/SESSION_SECRET are still 'change-me'. Set them in server/.env."
        )
    try:
        tls = bool(config.tls_options(s))
    except config.TLSConfigError:
        tls = False  # main() refuses to start; under the uvicorn CLI it's ignored
    if s.web_host not in _LOCAL_HOSTS and not tls:
        log.warning(
            "Listening on %s over plain HTTP: LAN development only; use TLS for real use.",
            s.web_host,
        )
    yield


def _dashboard_user(request: Request) -> CurrentUser | None:
    token = auth.read_session_cookie(request.cookies.get(auth.SESSION_COOKIE))
    if token is None:
        return None
    try:
        return user_from_token(token)
    except HTTPException:
        return None


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


def _add_dashboard_routes(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return _redirect("/dashboard")

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page(request: Request) -> Response:
        if _dashboard_user(request) is not None:
            return _redirect("/dashboard")
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @app.post("/login", include_in_schema=False)
    def login_submit(
        request: Request,
        username: Annotated[str, Form(max_length=64)],
        password: Annotated[str, Form(max_length=256)],
    ) -> Response:
        try:
            opened = routes_auth.open_session(username, password, device_name=None)
        except routes_auth.InvalidLogin:
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Invalid username or password", "username": username},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        response = _redirect("/dashboard")
        response.set_cookie(
            auth.SESSION_COOKIE,
            auth.make_session_cookie(opened.token),
            max_age=auth.session_cookie_max_age(),
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.post("/logout", include_in_schema=False)
    def logout_submit(request: Request) -> Response:
        user = _dashboard_user(request)
        if user is not None:
            routes_auth.close_session(user.session_id)
        response = _redirect("/login")
        response.delete_cookie(auth.SESSION_COOKIE)
        return response

    @app.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
    def dashboard(request: Request) -> Response:
        user = _dashboard_user(request)
        if user is None:
            return _redirect("/login")
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {"user": user, "csrf": auth.csrf_token(user.session_id)},
        )

    @app.post("/dashboard/force-logout", include_in_schema=False)
    def force_logout_submit(
        admin: DashboardAdminDep, user_id: Annotated[int, Form()]
    ) -> Response:
        result = routes_admin.revoke_user(user_id)
        if result.user_id == admin.id:
            return _redirect("/login")  # the admin just ended their own session too
        query = urlencode({"revoked": result.username, "ended": result.sessions_ended})
        return _redirect(f"/dashboard?{query}")


def create_app() -> FastAPI:
    app = FastAPI(title="Monitor", version="0.2.0", lifespan=_lifespan)
    app.include_router(routes_auth.router)
    app.include_router(routes_ingest.router)
    app.include_router(routes_events.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_export.router)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    _add_dashboard_routes(app)

    @app.middleware("http")
    async def _security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.scheme == "https":
            response.headers.setdefault("Strict-Transport-Security", _HSTS)
        return response

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    s = config.settings
    try:
        tls = config.tls_options(s)
    except config.TLSConfigError as exc:
        raise SystemExit(f"TLS config error: {exc}") from None
    scheme = "https" if tls else "http"
    log.info("Serving %s://%s:%s/dashboard", scheme, s.web_host, s.web_port)
    uvicorn.run(
        app,
        host=s.web_host,
        port=s.web_port,
        proxy_headers=True,  # trust X-Forwarded-Proto from FORWARDED_ALLOW_IPS only
        forwarded_allow_ips=s.forwarded_allow_ips,
        **tls,
    )


if __name__ == "__main__":
    main()
