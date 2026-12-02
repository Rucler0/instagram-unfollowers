"""InstagramService tests with a fake instagrapi Client — no real network requests."""

import json
from types import SimpleNamespace

import pytest
from instagrapi.exceptions import (
    BadPassword,
    ChallengeRequired,
    LoginRequired,
    PleaseWaitFewMinutes,
    TwoFactorRequired,
)

from insta_client import InstagramError, InstagramService, to_user_error


class FakeClient:
    """Mimics the small part of instagrapi.Client the service uses."""

    instances = []

    def __init__(self):
        self.settings = {}
        self.user_id = "42"
        self.login_calls = []
        self.challenge_code_handler = None
        self.fail_login_with = None
        self.require_2fa = False
        self.account_error = None
        FakeClient.instances.append(self)

    def set_settings(self, settings):
        self.settings = settings

    def get_settings(self):
        return {"uuids": {"phone_id": "x"}, "authorization_data": {"ds_user_id": "42"}}

    def login(self, username, password, verification_code=""):
        self.login_calls.append((username, password, verification_code))
        if self.fail_login_with:
            raise self.fail_login_with
        if self.require_2fa and not verification_code:
            raise TwoFactorRequired("2fa")
        return True

    def account_info(self):
        if self.account_error:
            raise self.account_error
        return SimpleNamespace(username="me")

    def user_following_v1(self, user_id, amount=0):
        assert user_id == "42" and amount == 0
        return [SimpleNamespace(pk=1, username="alice", full_name="Alice", is_private=True)]

    def user_followers_v1(self, user_id, amount=0):
        return [SimpleNamespace(pk="2", username="bob", full_name=None)]


@pytest.fixture(autouse=True)
def reset_instances():
    FakeClient.instances = []


def make_service(tmp_path, configure=None):
    def factory():
        client = FakeClient()
        if configure:
            configure(client)
        return client

    return InstagramService(tmp_path / "session.json", client_factory=factory)


def never_called(kind):
    raise AssertionError("code should not be requested")


def test_login_saves_session_without_password(tmp_path):
    service = make_service(tmp_path)
    service.login(" @Me ", "secret", never_called)
    saved = json.loads((tmp_path / "session.json").read_text())
    assert saved["_app_username"] == "Me"
    assert "secret" not in json.dumps(saved)
    assert FakeClient.instances[0].delay_range == [1, 3]


def test_two_factor_code_is_requested(tmp_path):
    service = make_service(tmp_path, lambda c: setattr(c, "require_2fa", True))
    kinds = []
    service.login("me", "pw", lambda kind: kinds.append(kind) or " 123456 ")
    assert kinds == ["two_factor"]
    assert FakeClient.instances[0].login_calls[-1] == ("me", "pw", "123456")


def test_challenge_handler_maps_choice_to_kind(tmp_path):
    kinds = []
    make_service(tmp_path).login("me", "pw", lambda kind: kinds.append(kind) or "1")
    handler = FakeClient.instances[0].challenge_code_handler
    assert handler("me", SimpleNamespace(name="EMAIL")) == "1"
    handler("me", SimpleNamespace(name="SMS"))
    handler("me", None)
    assert kinds == ["challenge_email", "challenge_sms", "challenge"]


def test_saved_session_is_reused_for_same_account_only(tmp_path):
    make_service(tmp_path).login("me", "pw", never_called)

    make_service(tmp_path).login("ME", "pw", never_called)
    assert FakeClient.instances[-1].settings  # reused

    make_service(tmp_path).login("someone_else", "pw", never_called)
    assert FakeClient.instances[-1].settings == {}  # fresh device for other account


def test_bad_password_is_translated(tmp_path):
    service = make_service(tmp_path, lambda c: setattr(c, "fail_login_with", BadPassword("x")))
    with pytest.raises(InstagramError, match="Wrong username or password"):
        service.login("me", "pw", never_called)
    assert not (tmp_path / "session.json").exists()


def test_resume_and_fetch(tmp_path):
    make_service(tmp_path).login("me", "pw", never_called)
    service = make_service(tmp_path)
    service.resume()
    assert service.username == "me"
    assert service.fetch_following() == [
        {"pk": "1", "username": "alice", "full_name": "Alice", "is_private": True}
    ]
    assert service.fetch_followers() == [
        {"pk": "2", "username": "bob", "full_name": "", "is_private": False}
    ]


def test_resume_without_session(tmp_path):
    with pytest.raises(InstagramError, match="No saved session"):
        make_service(tmp_path).resume()


def test_expired_session_is_deleted(tmp_path):
    make_service(tmp_path).login("me", "pw", never_called)
    service = make_service(tmp_path, lambda c: setattr(c, "account_error", LoginRequired("x")))
    with pytest.raises(InstagramError, match="expired"):
        service.resume()
    assert not (tmp_path / "session.json").exists()


def test_fetch_requires_login(tmp_path):
    with pytest.raises(InstagramError, match="Not logged in"):
        make_service(tmp_path).fetch_following()


def test_logout_deletes_session(tmp_path):
    service = make_service(tmp_path)
    service.login("me", "pw", never_called)
    service.logout()
    assert not service.has_session()


@pytest.mark.parametrize(
    "exc, text",
    [
        (PleaseWaitFewMinutes("x"), "limiting requests"),
        (ChallengeRequired("x"), "security check"),
        (LoginRequired("x"), "log in again"),
        (ValueError("boom"), "Unexpected error (ValueError): boom"),
    ],
)
def test_error_messages(exc, text):
    assert text in str(to_user_error(exc))
