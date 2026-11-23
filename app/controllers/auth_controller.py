"""Login page and logout. The middleware in app/auth.py sends every unauthenticated page here."""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.auth import (
    COOKIE_NAME,
    LOGIN_PATH,
    SESSION_SECONDS,
    client_key,
    get_auth,
    get_throttle,
    locked_message,
    safe_next,
)
from app.views import templates

router = APIRouter(include_in_schema=False)


def _login_page(
    request: Request, next_path: str, email: str = "", error: str | None = None, *, status_code: int | None = None
) -> Response:
    context = {"next": next_path, "email": email, "error": error}
    status = status_code or (401 if error else 200)
    return templates.TemplateResponse(request, "auth/login.html", context, status_code=status)


def _locked_page(request: Request, next_path: str, email: str, wait: int) -> Response:
    response = _login_page(request, next_path, email, locked_message(wait), status_code=429)
    response.headers["Retry-After"] = str(wait)
    return response


@router.get(LOGIN_PATH, response_class=HTMLResponse)
def login_form(request: Request, next: str = "/") -> Response:
    target = safe_next(next)
    if get_auth(request).is_valid(request.cookies.get(COOKIE_NAME)):
        return RedirectResponse(target, status_code=303)
    if wait := get_throttle(request).retry_after(client_key(request)):
        return _locked_page(request, target, "", wait)
    return _login_page(request, target)


@router.post(LOGIN_PATH, response_class=HTMLResponse)
def login(
    request: Request,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "/",
) -> Response:
    target = safe_next(next)
    auth, throttle, key = get_auth(request), get_throttle(request), client_key(request)
    if wait := throttle.retry_after(key):  # locked: not even the right password is checked
        return _locked_page(request, target, email.strip(), wait)
    if not auth.check(email, password):
        if wait := throttle.failed(key):
            return _locked_page(request, target, email.strip(), wait)
        return _login_page(request, target, email=email.strip(), error="E-posta veya şifre hatalı.")
    throttle.succeeded(key)
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(COOKIE_NAME, auth.issue(), max_age=SESSION_SECONDS, path="/", httponly=True, samesite="lax")
    return response


@router.post("/logout")
def logout() -> Response:
    response = RedirectResponse("/", status_code=303)  # back to the public showroom
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return response
