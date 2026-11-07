# tests for accounts (web/auth.py): register, login, logout, sessions, access

import re
import time

import pytest

from conftest import BROKER, broker_available, requires_broker
from web.auth import LoginThrottle, safe_next


PASSWORD = "pass-word-99"


# ---------- unit tests (no RabbitMQ) ----------

def test_throttle_blocks_after_limit_and_resets_on_success():
    t = LoginThrottle(limit=3, window=60)

    t.failed("user:a")
    t.failed("user:a")
    assert t.retry_after("user:a") == 0

    t.failed("user:a")
    assert 0 < t.retry_after("user:a") <= 61

    assert t.retry_after("user:b") == 0

    t.succeeded("user:a")
    assert t.retry_after("user:a") == 0


def test_throttle_window_expires():
    t = LoginThrottle(limit=1, window=0.2)
    t.failed("k")
    assert t.retry_after("k") > 0

    time.sleep(0.25)
    assert t.retry_after("k") == 0


@pytest.mark.parametrize(
    "target, expected",
    [
        (None, "/"),
        ("/", "/"),
        ("/#/trading", "/#/trading"),
        ("/api/docs", "/api/docs"),
        ("https://evil.example/", "/"),
        ("//evil.example", "/"),
        ("javascript:alert(1)", "/"),
        ("relative/path", "/"),
    ],
)
def test_safe_next_blocks_open_redirects(target, expected):
    assert safe_next(target) == expected


# ---------- helpers ----------

# a fresh app and empty database per test
@pytest.fixture()
def app(tmp_path):
    if not broker_available():
        pytest.skip("RabbitMQ not running")
    from web.app import create_app

    db_path = f"sqlite:///{tmp_path / 'auth.db'}"
    app = create_app(BROKER, database=db_path, secret="test-key")
    yield app
    app.config["shutdown"]()


# the csrf token from a page's html
def csrf_of(html):
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


# register through the html form; success is a 302
def register(client, username="alice", password="correct-horse-42", confirm=None):
    if confirm is None:
        confirm = password

    page = client.get("/register").get_data(as_text=True)
    form = {
        "csrf": csrf_of(page),
        "username": username,
        "password": password,
        "confirm": confirm,
        "next": "/",
    }
    return client.post("/register", data=form)


# ---------- app tests (need RabbitMQ) ----------

@requires_broker
def test_everything_needs_sign_in(app):
    c = app.test_client()

    r = c.get("/")
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/login")

    r = c.get("/api/v1/chat/rooms")
    assert r.status_code == 401
    assert r.json["error"]["code"] == "unauthorized"
    assert c.get("/api/v1/records").status_code == 401

    assert c.get("/api/v1/health").status_code in (200, 503)
    assert c.get("/login").status_code == 200
    assert c.get("/register").status_code == 200
    assert c.get("/static/css/app.css").status_code == 200


@requires_broker
def test_register_then_use_console_then_sign_out(app):
    c = app.test_client()

    r = register(c)
    assert r.status_code == 302
    assert r.headers["Location"] == "/"

    page = c.get("/").get_data(as_text=True)
    assert 'data-user="alice"' in page
    assert c.get("/api/v1/auth/me").json["user"]["username"] == "alice"

    from web.models import User, db

    with app.app_context():
        stored = db.session.query(User).one().password_hash
    assert "correct-horse-42" not in stored
    assert stored.startswith("pbkdf2:sha256:600000$")

    r = c.post("/logout", data={"csrf": csrf_of(page)})
    assert r.status_code == 302
    assert c.get("/api/v1/auth/me").status_code == 401


@requires_broker
def test_logout_without_csrf_token_does_nothing(app):
    c = app.test_client()
    register(c)

    c.post("/logout", data={})
    assert c.get("/api/v1/auth/me").status_code == 200   # still logged in


@requires_broker
def test_registration_rules(app):
    c = app.test_client()

    r = register(c, password="short")
    assert "at least 8" in r.get_data(as_text=True)

    r = register(c, confirm="different-42")
    assert "do not match" in r.get_data(as_text=True)

    assert register(c, username="bad name").status_code == 400

    assert register(c, username="bob", password="bob").status_code == 400

    assert register(c).status_code == 302

    c2 = app.test_client()
    r = register(c2, username="ALICE")
    assert r.status_code == 409
    assert "already taken" in r.get_data(as_text=True)


@requires_broker
def test_form_without_csrf_is_rejected(app):
    c = app.test_client()
    form = {"username": "eve", "password": "long-enough-1", "confirm": "x"}

    r = c.post("/register", data=form)
    assert r.status_code == 400
    assert "expired" in r.get_data(as_text=True)


@requires_broker
def test_sign_in_wrong_password_and_throttling(app):
    c = app.test_client()

    assert register(c, "carol", PASSWORD).status_code == 302
    c.post("/api/v1/auth/logout")

    r = c.post("/api/v1/auth/login", json={"username": "carol", "password": "nope"})
    assert r.status_code == 401
    assert r.json["error"]["code"] == "invalid_credentials"

    # same error for an unknown user, so usernames can't be guessed
    r = c.post("/api/v1/auth/login", json={"username": "nobody", "password": "nope"})
    assert r.json["error"]["code"] == "invalid_credentials"

    r = c.post("/api/v1/auth/login", json={"username": "CAROL", "password": PASSWORD})
    assert r.status_code == 200
    assert r.json["user"]["username"] == "carol"
    c.post("/api/v1/auth/logout")

    for _ in range(5):
        c.post("/api/v1/auth/login", json={"username": "carol", "password": "wrong"})

    r = c.post("/api/v1/auth/login", json={"username": "carol", "password": PASSWORD})
    assert r.status_code == 429
    assert r.json["error"]["code"] == "too_many_attempts"


@requires_broker
def test_login_redirects_back_but_never_off_site(app):
    c = app.test_client()
    register(c, "dave", PASSWORD)
    c.post("/api/v1/auth/logout")

    tests = [
        ("/api/docs", "/api/docs"),
        ("https://evil.example", "/"),
    ]

    for target, expected in tests:
        page = c.get(f"/login?next={target}").get_data(as_text=True)
        form = {
            "csrf": csrf_of(page),
            "username": "dave",
            "password": PASSWORD,
            "next": target,
        }
        r = c.post("/login", data=form)
        assert r.headers["Location"] == expected
        c.post("/api/v1/auth/logout")


@requires_broker
def test_chat_and_orders_are_sent_as_the_signed_in_account(app):
    c = app.test_client()
    register(c, "erin", PASSWORD)

    room = f"auth{int(time.time() * 1000) % 100000}"

    msg = {"username": "mallory", "client_id": "x", "text": "who am I?"}
    r = c.post(f"/api/v1/chat/rooms/{room}/messages", json=msg)
    assert r.status_code == 201
    assert r.json["message"]["username"] == "erin"

    order = {"username": "mallory", "side": "BUY", "price": 1.0, "symbol": "AUTHT"}
    r = c.post("/api/v1/trading/orders", json=order)
    assert r.status_code == 202
    assert r.json["order"]["username"] == "erin"


@requires_broker
def test_invite_link_sends_visitors_to_sign_in_and_back(app):
    c = app.test_client()

    r = c.get("/join/general")
    assert r.status_code == 302
    assert r.headers["Location"] == "/login?next=/join/general"

    page = c.get("/register?next=/join/general").get_data(as_text=True)
    form = {
        "csrf": csrf_of(page),
        "username": "guest1",
        "password": PASSWORD,
        "confirm": PASSWORD,
        "next": "/join/general",
    }
    r = c.post("/register", data=form)
    assert r.headers["Location"] == "/join/general"

    r = c.get("/join/general")
    assert r.headers["Location"].endswith("/#/chat/general")


@requires_broker
def test_private_group_rooms(app):
    owner = app.test_client()
    friend = app.test_client()
    outsider = app.test_client()

    assert register(owner, "gina", PASSWORD).status_code == 302
    assert register(friend, "hugo", PASSWORD).status_code == 302
    assert register(outsider, "ivan", PASSWORD).status_code == 302

    room = {"name": "team9", "private": True}
    assert owner.post("/api/v1/chat/rooms", json=room).status_code == 201
    assert owner.post("/api/v1/chat/rooms", json=room).status_code == 409

    names = [r["name"] for r in friend.get("/api/v1/chat/rooms").json["rooms"]]
    assert "team9" not in names
    assert friend.get("/api/v1/chat/rooms/team9/messages").status_code == 403
    r = friend.post("/api/v1/chat/rooms/team9/messages", json={"text": "hi"})
    assert r.status_code == 403

    r = owner.post("/api/v1/chat/rooms/team9/members", json={"username": "ghost"})
    assert r.status_code == 404

    r = owner.post("/api/v1/chat/rooms/team9/members", json={"username": "HUGO"})
    assert r.status_code == 201
    assert r.json["username"] == "hugo"

    r = owner.post("/api/v1/chat/rooms/team9/members", json={"username": "hugo"})
    assert r.status_code == 409

    rooms = {r["name"]: r for r in friend.get("/api/v1/chat/rooms").json["rooms"]}
    assert rooms["team9"]["private"] is True
    r = friend.post("/api/v1/chat/rooms/team9/messages", json={"text": "hi"})
    assert r.status_code == 201

    members = owner.get("/api/v1/chat/rooms/team9/members").json
    assert members["private"] is True
    usernames = {m["username"] for m in members["members"]}
    assert usernames == {"gina", "hugo"}

    r = owner.post("/api/v1/chat/rooms/general/members", json={"username": "hugo"})
    assert r.status_code == 400

    # the invite link adds you to the room
    r = outsider.get("/join/team9")
    assert r.headers["Location"].endswith("/#/chat/team9")
    assert outsider.get("/api/v1/chat/rooms/team9/messages").status_code == 200

    assert owner.delete("/api/v1/chat/rooms/team9/members/ivan").status_code == 204
    assert outsider.get("/api/v1/chat/rooms/team9/messages").status_code == 403

    users = set(owner.get("/api/v1/users").json["users"])
    assert {"gina", "hugo", "ivan"} <= users


@requires_broker
def test_member_profile_shows_linked_team_details(app):
    c = app.test_client()
    register(c, "jade", PASSWORD)

    r = c.post("/api/v1/team", json={"name": "Jade Lim", "username": "ghost"})
    assert r.status_code == 400

    member = {"name": "Jade Lim", "student_id": "A123", "username": "JADE"}
    r = c.post("/api/v1/team", json=member)
    assert r.status_code == 201
    assert r.json["member"]["username"] == "jade"

    profile = c.get("/api/v1/users/jade").json
    assert profile["username"] == "jade"
    assert profile["team"]["student_id"] == "A123"

    assert c.get("/api/v1/users/nobody").status_code == 404


# ---------- online mode (start.py --online) ----------

def test_invite_codes_compare_without_case_spaces_or_dashes():
    from web.auth import normalise_invite

    assert normalise_invite(" abcd-efgh ") == "ABCDEFGH"
    assert normalise_invite("ABCDEFGH") == "ABCDEFGH"
    assert normalise_invite(None) == ""


def test_invite_code_is_kept_between_starts(tmp_path, monkeypatch):
    import web.app as webapp

    monkeypatch.delenv("PBT205_INVITE_CODE", raising=False)
    monkeypatch.setattr(webapp, "ROOT", str(tmp_path))

    first = webapp.invite_code()
    assert len(first) == 9
    assert first[4] == "-"
    assert set(first.replace("-", "")) <= set(webapp.INVITE_ALPHABET)

    assert webapp.invite_code() == first

    monkeypatch.setenv("PBT205_INVITE_CODE", "MY-CODE")
    assert webapp.invite_code() == "MY-CODE"


@pytest.fixture()
def online_app(tmp_path):
    if not broker_available():
        pytest.skip("RabbitMQ not running")
    from web.app import create_app

    app = create_app(
        BROKER,
        database=f"sqlite:///{tmp_path / 'online.db'}",
        secret="test-key",
        public=True,
        invite="ABCD-EFGH",
    )
    yield app
    app.config["shutdown"]()


# the headers the cloudflare tunnel adds
TUNNEL = {
    "X-Forwarded-For": "203.0.113.7",
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "demo.trycloudflare.com",
}


def test_online_mode_cannot_switch_sign_in_off(tmp_path):
    from web.app import create_app

    with pytest.raises(ValueError):
        create_app(
            BROKER,
            database=f"sqlite:///{tmp_path / 'x.db'}",
            public=True,
            login_required=False,
        )


@requires_broker
def test_online_registration_needs_the_invite_code(online_app):
    c = online_app.test_client()
    body = {"username": "kim", "password": PASSWORD}

    r = c.post("/api/v1/auth/register", json=body, headers=TUNNEL)
    assert r.status_code == 403
    assert r.json["error"]["code"] == "invite_required"

    body["invite"] = "WRONG-123"
    r = c.post("/api/v1/auth/register", json=body, headers=TUNNEL)
    assert r.status_code == 403
    assert r.json["error"]["code"] == "invalid_invite"

    body["invite"] = "abcd efgh"
    r = c.post("/api/v1/auth/register", json=body, headers=TUNNEL)
    assert r.status_code == 201

    c = online_app.test_client()
    page = c.get("/register?invite=ABCD-EFGH&next=/join/general").get_data(as_text=True)
    assert 'name="invite" value="ABCD-EFGH"' in page

    form = {
        "csrf": csrf_of(page),
        "username": "lee",
        "password": PASSWORD,
        "confirm": PASSWORD,
        "invite": "nope",
        "next": "/join/general",
    }
    r = c.post("/register", data=form, headers=TUNNEL)
    assert r.status_code == 403
    assert "not correct" in r.get_data(as_text=True)


@requires_broker
def test_online_wrong_invite_codes_are_throttled_per_visitor(online_app):
    c = online_app.test_client()
    body = {"username": "max", "password": PASSWORD, "invite": "GUESS"}

    for _ in range(5):
        c.post("/api/v1/auth/register", json=body, headers=TUNNEL)

    body["invite"] = "ABCD-EFGH"
    r = c.post("/api/v1/auth/register", json=body, headers=TUNNEL)
    assert r.status_code == 429

    other = {**TUNNEL, "X-Forwarded-For": "198.51.100.9"}
    r = c.post("/api/v1/auth/register", json=body, headers=other)
    assert r.status_code == 201


@requires_broker
def test_online_cookie_is_https_only_and_links_use_the_public_address(online_app):
    c = online_app.test_client()
    body = {"username": "ivy", "password": PASSWORD, "invite": "ABCD-EFGH"}
    r = c.post("/api/v1/auth/register", json=body, headers=TUNNEL)

    cookie = r.headers["Set-Cookie"]
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert r.headers["Strict-Transport-Security"].startswith("max-age=")
    assert r.headers["X-Frame-Options"] == "DENY"

    share = c.get("/api/v1/share", headers=TUNNEL, base_url="https://localhost").json
    assert share["public"] is True
    assert share["invite_code"] == "ABCD-EFGH"
    assert share["base_urls"] == ["https://demo.trycloudflare.com"]


@requires_broker
def test_local_mode_needs_no_invite_and_hides_none(app):
    c = app.test_client()

    body = {"username": "noa", "password": PASSWORD}
    r = c.post("/api/v1/auth/register", json=body)
    assert r.status_code == 201
    assert "Secure" not in r.headers["Set-Cookie"]

    share = c.get("/api/v1/share").json
    assert share["public"] is False
    assert share["invite_code"] is None

    page = app.test_client().get("/register").get_data(as_text=True)
    assert 'name="invite"' not in page