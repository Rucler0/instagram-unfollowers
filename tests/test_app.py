"""Flask flow tests with a fake Instagram service — no real network requests."""

import time

import pytest

from app import create_app
from insta_client import InstagramError

CSRF = "test-token"


def user(pk, username, full_name=""):
    return {"pk": str(pk), "username": username, "full_name": full_name, "is_private": False}


class FakeService:
    def __init__(self, needs_code=None, login_error=None, session=False, profile=None):
        self.needs_code = needs_code
        self.profile = profile if profile is not None else {"following": 3, "followers": 2}
        self.expected = {}
        self.login_error = login_error
        self.session = session
        self.username = ""
        self.following = [user(1, "alice", "Alice A."), user(2, "bob"), user(3, "carol")]
        self.followers = [user(1, "alice", "Alice A."), user(4, "dave")]

    def has_session(self):
        return self.session

    def login(self, username, password, code_provider):
        if self.login_error:
            raise InstagramError(self.login_error)
        if self.needs_code:
            if code_provider(self.needs_code) != "123456":
                raise InstagramError("Invalid code")
        self.session = True
        self.username = username

    def resume(self):
        if not self.session:
            raise InstagramError("No saved session found. Please log in.")
        self.username = "me"

    def fetch_profile_counts(self):
        return self.profile

    def fetch_following(self, expected=None):
        self.expected["following"] = expected
        return self.following

    def fetch_followers(self, expected=None):
        self.expected["followers"] = expected
        return self.followers

    def logout(self):
        self.session = False
        self.username = ""


@pytest.fixture
def make_client(tmp_path):
    def _make(service=None, **kwargs):
        service = service or FakeService()
        app = create_app(service=service, data_dir=tmp_path, **kwargs)
        app.testing = True
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["csrf"] = CSRF
        client.application = app
        return client, service

    return _make


def wait_for(client, *stages, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get("/status").get_json()
        if data["stage"] in stages:
            return data
        time.sleep(0.02)
    raise AssertionError(f"stage never reached {stages}, last: {data}")


def join_job(client):
    thread = client.application.extensions["job"].thread
    if thread:
        thread.join(timeout=5)


def login(client, username="me", password="secret"):
    return client.post("/login", data={"username": username, "password": password, "csrf_token": CSRF})


def test_index_shows_login_form(make_client):
    client, _ = make_client()
    page = client.get("/").get_data(as_text=True)
    assert 'name="password"' in page
    assert "Saved session found" not in page


def test_index_offers_saved_session(make_client):
    client, _ = make_client(FakeService(session=True))
    assert "Saved session found" in client.get("/").get_data(as_text=True)


def test_full_login_flow(make_client, tmp_path):
    client, _ = make_client()
    response = login(client)
    assert response.status_code == 302 and response.headers["Location"].endswith("/progress")

    status = wait_for(client, "done", "error")
    assert status["stage"] == "done"
    assert status["following_count"] == 3 and status["followers_count"] == 2
    join_job(client)
    assert (tmp_path / "results_cache.json").exists()

    page = client.get("/results").get_data(as_text=True)
    assert "@bob" in page and "@carol" in page and "@dave" in page
    assert client.get("/").headers["Location"].endswith("/results")


def test_password_is_not_written_to_disk(make_client, tmp_path):
    client, _ = make_client()
    login(client, password="hunter2-very-secret")
    wait_for(client, "done")
    join_job(client)
    for path in tmp_path.iterdir():
        assert "hunter2-very-secret" not in path.read_text(encoding="utf-8")


def test_two_factor_flow(make_client):
    client, _ = make_client(FakeService(needs_code="two_factor"))
    login(client)
    status = wait_for(client, "awaiting_code")
    assert status["code_kind"] == "two_factor"

    response = client.post("/code", data={"code": "123 456", "csrf_token": CSRF})
    assert response.get_json() == {"ok": True}
    assert wait_for(client, "done", "error")["stage"] == "done"


def test_wrong_code_shows_error(make_client):
    client, _ = make_client(FakeService(needs_code="challenge_email"))
    login(client)
    wait_for(client, "awaiting_code")
    client.post("/code", data={"code": "000000", "csrf_token": CSRF})
    status = wait_for(client, "done", "error")
    assert status["stage"] == "error" and status["error"] == "Invalid code"


def test_code_timeout(make_client):
    client, _ = make_client(FakeService(needs_code="two_factor"), code_timeout=0.1)
    login(client)
    status = wait_for(client, "error")
    assert "in time" in status["error"]


def test_cancel_while_waiting_for_code(make_client):
    client, _ = make_client(FakeService(needs_code="two_factor"))
    login(client)
    wait_for(client, "awaiting_code")
    assert client.post("/cancel", data={"csrf_token": CSRF}).get_json() == {"ok": True}
    status = wait_for(client, "error")
    assert "cancelled" in status["error"]


def test_backup_code_is_passed_through(make_client):
    service = FakeService(needs_code="two_factor")
    received = []
    original = service.login

    def spy(username, password, code_provider):
        return original(username, password, lambda kind: received.append(code_provider(kind)) or "123456")

    service.login = spy
    client, _ = make_client(service)
    login(client)
    wait_for(client, "awaiting_code")
    client.post("/code", data={"code": "1234 5678", "csrf_token": CSRF})
    wait_for(client, "done")
    assert received == ["12345678"]


def test_code_rejected_when_not_requested(make_client):
    client, _ = make_client()
    response = client.post("/code", data={"code": "123456", "csrf_token": CSRF})
    assert response.status_code == 409


def test_login_error_is_reported(make_client):
    client, _ = make_client(FakeService(login_error="Wrong username or password."))
    login(client)
    status = wait_for(client, "error")
    assert status["error"] == "Wrong username or password."


def test_missing_credentials(make_client):
    client, _ = make_client()
    response = client.post("/login", data={"username": "", "password": "", "csrf_token": CSRF})
    assert response.headers["Location"].endswith("/")


def test_post_without_csrf_token_is_rejected(make_client):
    client, _ = make_client()
    assert client.post("/login", data={"username": "me", "password": "x"}).status_code == 400


def test_foreign_host_is_rejected(make_client):
    client, _ = make_client()
    assert client.get("/", base_url="http://evil.example").status_code == 400


def test_refresh_with_saved_session(make_client):
    client, _ = make_client(FakeService(session=True))
    response = client.post("/refresh", data={"csrf_token": CSRF})
    assert response.headers["Location"].endswith("/progress")
    assert wait_for(client, "done", "error")["stage"] == "done"


def test_refresh_without_session_goes_to_login(make_client):
    client, _ = make_client()
    response = client.post("/refresh", data={"csrf_token": CSRF})
    assert response.headers["Location"].endswith("/")


def test_csv_export(make_client):
    client, _ = make_client()
    login(client)
    wait_for(client, "done")
    join_job(client)

    body = client.get("/results.csv?list=not_following_back").get_data(as_text=True)
    lines = body.lstrip("﻿").splitlines()
    assert lines[0] == "username,full_name,profile_url"
    assert lines[1:] == [
        "bob,,https://www.instagram.com/bob/",
        "carol,,https://www.instagram.com/carol/",
    ]
    assert "dave" in client.get("/results.csv?list=fans").get_data(as_text=True)
    assert client.get("/results.csv?list=nope").status_code == 404


def test_logout_clears_everything(make_client, tmp_path):
    client, service = make_client()
    login(client)
    wait_for(client, "done")
    join_job(client)

    response = client.post("/logout", data={"csrf_token": CSRF})
    assert response.headers["Location"].endswith("/")
    assert not (tmp_path / "results_cache.json").exists()
    assert service.session is False
    assert client.get("/results").headers["Location"].endswith("/")


def test_profile_counts_are_passed_and_complete_lists_show_no_warning(make_client):
    client, service = make_client()
    login(client)
    wait_for(client, "done")
    join_job(client)
    assert service.expected == {"following": 3, "followers": 2}
    assert "incomplete-warning" not in client.get("/results").get_data(as_text=True)


def test_incomplete_lists_show_warning(make_client):
    client, _ = make_client(FakeService(profile={"following": 10, "followers": 5}))
    login(client)
    status = wait_for(client, "done")
    assert status["expected_following"] == 10
    join_job(client)
    page = client.get("/results").get_data(as_text=True)
    assert "incomplete-warning" in page
    assert "Got 3 of 10 accounts you follow" in page
    assert "Got 2 of 5 followers" in page


def test_missing_profile_counts_are_fine(make_client):
    client, _ = make_client(FakeService(profile={}))
    login(client)
    assert wait_for(client, "done", "error")["stage"] == "done"
    join_job(client)
    assert "incomplete-warning" not in client.get("/results").get_data(as_text=True)
