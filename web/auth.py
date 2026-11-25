# auth.py - accounts: register, login, logout
# passwords are stored as a salted hash, forms carry a csrf token,
# 5 wrong passwords in 5 minutes means a wait, and online mode needs an invite code

from __future__ import annotations

import collections
import hmac
import secrets
import threading
import time
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import func, select
from werkzeug.security import check_password_hash, generate_password_hash

from task1_chat.chat_core import validate_name
from web.models import User, db

PASSWORD_MIN = 8
PASSWORD_MAX = 128
HASH_METHOD = "pbkdf2:sha256:600000"
MAX_FAILURES = 5
FAILURE_WINDOW = 300.0

PUBLIC_PATHS = {
    "/login",
    "/register",
    "/api/v1/health",
    "/api/v1/auth/login",
    "/api/v1/auth/register",
}

# checked when the username doesn't exist, so a wrong user takes as long as a wrong password
_DUMMY_HASH = generate_password_hash("not-a-real-password", method=HASH_METHOD)

bp = Blueprint("auth", __name__)


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------- slowing down password guessing ----------

# remembers recent failed attempts per key, e.g. "user:alice" or "ip:1.2.3.4"
class LoginThrottle:
    def __init__(self, limit: int = MAX_FAILURES, window: float = FAILURE_WINDOW) -> None:
        self.limit = limit
        self.window = window
        self._lock = threading.Lock()
        self._fails: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    # the key's failures inside the window
    def _recent(self, key: str, now: float) -> collections.deque:
        failures = self._fails[key]
        while failures and now - failures[0] > self.window:
            failures.popleft()
        return failures

    # seconds until the next try is allowed (0 = now)
    def retry_after(self, *keys: str) -> int:
        now = time.time()
        with self._lock:
            waits = []
            for key in keys:
                failures = self._recent(key, now)
                if len(failures) >= self.limit:
                    waits.append(failures[0] + self.window - now)
        if not waits:
            return 0
        return int(max(waits)) + 1

    def failed(self, *keys: str) -> None:
        now = time.time()
        with self._lock:
            for key in keys:
                self._recent(key, now).append(now)

    def succeeded(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._fails.pop(key, None)


# one throttle per app, so tests don't share counts
def _throttle() -> LoginThrottle:
    return current_app.extensions.setdefault("pbt205_login_throttle", LoginThrottle())


# ---------- accounts ----------

# case-insensitive lookup: "Alice" finds "alice"
def find_user(username: str) -> User | None:
    statement = select(User).where(func.lower(User.username) == username.lower())
    return db.session.execute(statement).scalar_one_or_none()


def register_user(username: str | None, password: str | None, confirm: str | None = None) -> User:
    try:
        username = validate_name(str(username or "").strip(), "username")
    except ValueError as exc:
        raise AuthError(400, "invalid_username", str(exc)) from None

    password = str(password or "")
    if len(password) < PASSWORD_MIN:
        raise AuthError(
            400, "weak_password", f"password must be at least {PASSWORD_MIN} characters"
        )
    if len(password) > PASSWORD_MAX:
        raise AuthError(
            400, "invalid_password", f"password must be at most {PASSWORD_MAX} characters"
        )
    if password.lower() == username.lower():
        raise AuthError(400, "weak_password", "password must not be the same as the username")
    if confirm is not None and confirm != password:
        raise AuthError(400, "password_mismatch", "the two passwords do not match")
    if find_user(username):
        raise AuthError(409, "username_taken", f"the username '{username}' is already taken")

    user = User()
    user.username = username
    user.password_hash = generate_password_hash(password, method=HASH_METHOD)
    user.created_at = time.time()
    user.status = current_app.config.get("NEW_USER_STATUS", lambda name: "active")(username)
    db.session.add(user)
    db.session.commit()
    return user


# "abcd-efgh" and "ABCDEFGH" are the same code
def normalise_invite(code) -> str:
    letters_and_digits = [ch for ch in str(code or "").upper() if ch.isalnum()]
    return "".join(letters_and_digits)


# online mode only: registering needs the invite code
def check_invite(code) -> None:
    required = current_app.config.get("INVITE_CODE")
    if not required:
        return

    key = f"invite:{request.remote_addr}"
    throttle = _throttle()
    wait = throttle.retry_after(key)
    if wait:
        raise AuthError(
            429, "too_many_attempts", f"too many wrong invite codes - try again in {wait} seconds"
        )
    if not code:
        raise AuthError(403, "invite_required", "an invite code is needed to create an account")
    # compare_digest takes the same time whatever is wrong, so timing gives nothing away
    if not hmac.compare_digest(normalise_invite(code), normalise_invite(required)):
        throttle.failed(key)
        raise AuthError(403, "invalid_invite", "that invite code is not correct")
    throttle.succeeded(key)


# returns the User, or raises AuthError
def authenticate(username: str | None, password: str | None) -> User:
    username = str(username or "").strip()
    keys = (f"user:{username.lower()}", f"ip:{request.remote_addr}")
    throttle = _throttle()

    wait = throttle.retry_after(*keys)
    if wait:
        raise AuthError(
            429, "too_many_attempts", f"too many failed sign-ins - try again in {wait} seconds"
        )

    user = find_user(username) if username else None
    hash_to_check = user.password_hash if user else _DUMMY_HASH
    password_ok = check_password_hash(hash_to_check, str(password or ""))
    if not (user and password_ok):
        throttle.failed(*keys)
        raise AuthError(401, "invalid_credentials", "wrong username or password")

    throttle.succeeded(*keys)
    user.last_login = time.time()
    db.session.commit()
    return user


# ---------- the session and csrf tokens ----------

def start_session(user: User, remember: bool) -> None:
    session.clear()
    session["uid"] = user.id
    session["csrf"] = secrets.token_urlsafe(32)
    session.permanent = bool(remember)  # keep signed in for 14 days


# the signed-in user for this request, or None
def load_user() -> User | None:
    user_id = session.get("uid")
    if user_id is None:
        return None
    user = db.session.get(User, user_id)
    if user is None:  # account deleted or database cleared
        session.pop("uid", None)
    return user


def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_ok() -> bool:
    sent = request.form.get("csrf", "")
    return bool(sent) and hmac.compare_digest(sent, session.get("csrf", ""))


EXPIRED = "The form expired - please try again"


# only redirect to a page on this site
def safe_next(target: str | None) -> str:
    if not target:
        return "/"
    parts = urlparse(target)
    points_elsewhere = bool(parts.scheme or parts.netloc)
    if points_elsewhere or not target.startswith("/") or target.startswith("//"):
        return "/"
    return target


# ---------- html pages: /login, /register, /logout ----------

def _page(mode: str, status: int = 200, error: str | None = None, username: str = ""):
    html = render_template(
        "auth.html",
        mode=mode,
        error=error,
        username=username,
        next=safe_next(request.values.get("next")),
        csrf=csrf_token(),
        password_min=PASSWORD_MIN,
        invite_required=bool(current_app.config.get("INVITE_CODE")),
        invite=request.values.get("invite", "")[:64],
    )
    return html, status


def _first_letter_capital(message: str) -> str:
    return message[0].upper() + message[1:]


@bp.get("/login")
def login_page():
    if g.get("user"):
        return redirect(safe_next(request.args.get("next")))
    return _page("login")


@bp.post("/login")
def login_submit():
    username = request.form.get("username", "")
    if not csrf_ok():
        return _page("login", 400, EXPIRED, username)
    try:
        user = authenticate(username, request.form.get("password", ""))
    except AuthError as err:
        return _page("login", err.status, _first_letter_capital(err.message), username)
    start_session(user, request.form.get("remember") == "on")
    return redirect(safe_next(request.form.get("next")))


@bp.get("/register")
def register_page():
    if g.get("user"):
        return redirect("/")
    return _page("register")


@bp.post("/register")
def register_submit():
    username = request.form.get("username", "")
    if not csrf_ok():
        return _page("register", 400, EXPIRED, username)
    try:
        check_invite(request.form.get("invite", ""))
        user = register_user(
            username, request.form.get("password", ""), request.form.get("confirm", "")
        )
    except AuthError as err:
        return _page("register", err.status, _first_letter_capital(err.message), username)
    start_session(user, remember=False)
    return redirect(safe_next(request.form.get("next")))


@bp.post("/logout")
def logout_submit():
    if csrf_ok():
        session.clear()
    return redirect(url_for("auth.login_page"))


# ---------- json api: /api/v1/auth/... ----------

def _json() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise AuthError(400, "invalid_json", "request body must be a JSON object")
    return data


@bp.errorhandler(AuthError)
def _auth_error(err: AuthError):
    response = jsonify(error={"code": err.code, "message": err.message})
    return response, err.status


@bp.post("/api/v1/auth/register")
def api_register():
    data = _json()
    check_invite(data.get("invite"))
    user = register_user(data.get("username"), data.get("password"), data.get("confirm"))
    start_session(user, bool(data.get("remember")))
    return jsonify(user=user.public()), 201


@bp.post("/api/v1/auth/login")
def api_login():
    data = _json()
    user = authenticate(data.get("username"), data.get("password"))
    start_session(user, bool(data.get("remember")))
    return jsonify(user=user.public())


@bp.post("/api/v1/auth/logout")
def api_logout():
    session.clear()
    return "", 204


@bp.get("/api/v1/auth/me")
def api_me():
    user = g.get("user")
    if not user:
        raise AuthError(401, "unauthorized", "sign in first")
    return jsonify(user=user.public())