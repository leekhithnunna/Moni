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

from monitor_server import auth, config, db, manage
from monitor_server.api import (
    routes_admin,
    routes_auth,
    routes_events,
    routes_export,
    routes_ingest,
)
from monitor_server.deps import (
    CurrentUser,
    DashboardAdminDep,
    DashboardUserDep,
    user_from_token,
)
from monitor_server.models import UserCreate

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
        notice = None
        if request.query_params.get("changed"):
            notice = "Password changed. Sign in with the new one (and log in again on each agent)."
        elif request.query_params.get("registered"):
            notice = "Account created. Sign in with your new username and password."
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": None,
                "notice": notice,
                "username": request.query_params.get("username"),
                "can_register": bool(config.settings.registration_code),
            },
        )

    # ----- Self-registration with the admin's invite code (REGISTRATION_CODE). -----
    # A public form like /login: no session cookie is read or written, and it can
    # only ever create a 'user' account.

    def register_page(
        request: Request,
        error: str | None = None,
        form: dict[str, str] | None = None,
        status_code: int = status.HTTP_200_OK,
    ) -> Response:
        return templates.TemplateResponse(
            request,
            "register.html",
            {
                "error": error,
                "form": form or {},
                "min_password": config.settings.password_min_length,
            },
            status_code=status_code,
        )

    @app.get("/register", response_class=HTMLResponse, include_in_schema=False)
    def register_get(request: Request) -> Response:
        if not config.settings.registration_code:
            return _redirect("/login")
        return register_page(request)

    @app.post("/register", include_in_schema=False)
    def register_post(
        request: Request,
        username: Annotated[str, Form(max_length=64)],
        password: Annotated[str, Form(max_length=256)],
        repeat_password: Annotated[str, Form(max_length=256)],
        invite_code: Annotated[str, Form(max_length=256)],
    ) -> Response:
        form = {"username": username}
        if password != repeat_password:
            return register_page(request, "The passwords don't match.", form, 400)
        try:
            created = routes_auth.register_user(username, password, invite_code)
        except routes_auth.RegistrationError as exc:
            return register_page(request, str(exc), form, exc.status_code)
        query = urlencode({"registered": 1, "username": created.username})
        return _redirect(f"/login?{query}")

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
                {
                    "error": "Invalid username or password",
                    "username": username,
                    "can_register": bool(config.settings.registration_code),
                },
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
        admin: DashboardAdminDep,
        user_id: Annotated[int, Form()],
        next_page: Annotated[str, Form(alias="next")] = "",
    ) -> Response:
        result = routes_admin.revoke_user(user_id)
        if result.user_id == admin.id:
            return _redirect("/login")  # the admin just ended their own session too
        if next_page == "users":
            n = result.sessions_ended
            return _users_redirect(
                notice=f"Force-logged-out {result.username}: {n} login{'' if n == 1 else 's'} ended."
            )
        query = urlencode({"revoked": result.username, "ended": result.sessions_ended})
        return _redirect(f"/dashboard?{query}")

    # ----- Users page (admin). Documented cookie+CSRF form routes, CLAUDE.md s.8 -----

    def users_page(
        request: Request,
        user: CurrentUser,
        *,
        error: str | None = None,
        form: dict[str, str] | None = None,
        status_code: int = status.HTTP_200_OK,
    ) -> Response:
        with db.connect() as conn:
            users = manage.list_users(conn)
            admins = manage.count_admins(conn)
        return templates.TemplateResponse(
            request,
            "users.html",
            {
                "user": user,
                "users": users,
                "admin_count": admins,
                "csrf": auth.csrf_token(user.session_id),
                "notice": request.query_params.get("notice"),
                "error": error or request.query_params.get("error"),
                "form": form or {},
                "min_password": config.settings.password_min_length,
            },
            status_code=status_code,
        )

    @app.get("/dashboard/users", response_class=HTMLResponse, include_in_schema=False)
    def users_get(request: Request) -> Response:
        user = _dashboard_user(request)
        if user is None:
            return _redirect("/login")
        if not user.is_admin:
            return _redirect("/dashboard")
        return users_page(request, user)

    @app.post("/dashboard/users", include_in_schema=False)
    def users_create(
        request: Request,
        admin: DashboardAdminDep,
        username: Annotated[str, Form(max_length=64)],
        password: Annotated[str, Form(max_length=256)],
        role: Annotated[str, Form(max_length=8)] = "user",
        display_name: Annotated[str, Form(max_length=128)] = "",
    ) -> Response:
        form = {"username": username, "display_name": display_name, "role": role}
        if role not in config.ROLES:
            return users_page(
                request, admin, error="Unknown role.", form=form, status_code=400
            )
        try:
            created = routes_admin.create_user(
                UserCreate(
                    username=username,
                    password=password,
                    role=role,
                    display_name=display_name.strip() or None,
                )
            )
        except HTTPException as exc:
            return users_page(
                request,
                admin,
                error=str(exc.detail),
                form=form,
                status_code=exc.status_code,
            )
        return _users_redirect(notice=f"Created {created.role} '{created.username}'.")

    @app.post("/dashboard/users/{user_id}/role", include_in_schema=False)
    def users_role(
        request: Request,
        user_id: int,
        admin: DashboardAdminDep,
        role: Annotated[str, Form(max_length=8)],
    ) -> Response:
        if role not in config.ROLES:
            return users_page(request, admin, error="Unknown role.", status_code=400)
        try:
            changed = routes_admin.change_role(user_id, role)
        except HTTPException as exc:
            return users_page(
                request, admin, error=str(exc.detail), status_code=exc.status_code
            )
        if changed.user_id == admin.id and changed.role != "admin":
            return _redirect(
                "/dashboard"
            )  # you demoted yourself: no Users page any more
        return _users_redirect(notice=f"'{changed.username}' is now {changed.role}.")

    # ----- Change your own password (any role; cookie + CSRF + current password) -----

    def password_page(
        request: Request,
        user: CurrentUser,
        error: str | None = None,
        status_code: int = status.HTTP_200_OK,
    ) -> Response:
        return templates.TemplateResponse(
            request,
            "password.html",
            {
                "user": user,
                "csrf": auth.csrf_token(user.session_id),
                "error": error,
                "min_password": config.settings.password_min_length,
            },
            status_code=status_code,
        )

    @app.get("/account/password", response_class=HTMLResponse, include_in_schema=False)
    def password_get(request: Request) -> Response:
        user = _dashboard_user(request)
        if user is None:
            return _redirect("/login")
        return password_page(request, user)

    @app.post("/account/password", include_in_schema=False)
    def password_post(
        request: Request,
        user: DashboardUserDep,
        current_password: Annotated[str, Form(max_length=256)],
        new_password: Annotated[str, Form(max_length=256)],
        repeat_password: Annotated[str, Form(max_length=256)],
    ) -> Response:
        if new_password != repeat_password:
            return password_page(request, user, "The new passwords don't match.", 400)
        try:
            routes_auth.change_password(user.id, current_password, new_password)
        except manage.UserError as exc:
            return password_page(request, user, str(exc), 400)
        # Every session ended, this one included: sign in again.
        response = _redirect("/login?changed=1")
        response.delete_cookie(auth.SESSION_COOKIE)
        return response


def _users_redirect(**query: str) -> RedirectResponse:
    return _redirect(f"/dashboard/users?{urlencode(query)}")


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
