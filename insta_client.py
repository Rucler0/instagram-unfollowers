"""Thin wrapper around instagrapi's ``Client``.

Responsibilities:
* log in with username/password (handling 2FA and e-mail/SMS security checks),
* reuse a saved session (``session.json``) so we do not log in with the
  password over and over (which is what gets accounts locked),
* fetch the following / followers lists as plain dicts,
* translate instagrapi exceptions into messages a human can act on.

The password is never written to disk.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from instagrapi import Client
from instagrapi.exceptions import (
    BadCredentials,
    BadPassword,
    ChallengeRequired,
    ClientError,
    FeedbackRequired,
    LoginRequired,
    PleaseWaitFewMinutes,
    RateLimitError,
    TwoFactorRequired,
)

log = logging.getLogger(__name__)

# Called when Instagram wants a verification code. Receives the kind of code
# ("two_factor", "challenge_email", "challenge_sms" or "challenge") and must
# return the code the user typed. It may raise InstagramError (e.g. timeout).
CodeProvider = Callable[[str], str]

# Key used to remember which account the saved session belongs to.
_USERNAME_KEY = "_app_username"


class InstagramError(Exception):
    """An error whose message is safe and useful to show to the user."""


def to_user_error(exc: BaseException) -> InstagramError:
    """Map an instagrapi (or other) exception to a human-readable InstagramError."""
    if isinstance(exc, InstagramError):
        return exc
    if isinstance(exc, (BadPassword, BadCredentials)):
        return InstagramError("Wrong username or password.")
    if isinstance(exc, TwoFactorRequired):
        return InstagramError("The two-factor code was rejected. Please try again with a fresh code.")
    if isinstance(exc, ChallengeRequired):
        return InstagramError(
            "Instagram requested a security check that could not be completed here. "
            "Open the Instagram app, confirm the login attempt (\"This was me\"), then try again."
        )
    if isinstance(exc, (PleaseWaitFewMinutes, RateLimitError, FeedbackRequired)):
        return InstagramError(
            "Instagram is limiting requests from your account right now. "
            "Wait at least 15-30 minutes before trying again."
        )
    if isinstance(exc, LoginRequired):
        return InstagramError("Instagram ended the session. Please log in again.")
    if isinstance(exc, ClientError):
        return InstagramError(f"Instagram returned an error: {exc}")
    return InstagramError(f"Unexpected error ({type(exc).__name__}): {exc}")


def _user_to_dict(user: Any) -> Dict[str, Any]:
    return {
        "pk": str(user.pk),
        "username": user.username or "",
        "full_name": user.full_name or "",
        "is_private": bool(getattr(user, "is_private", False)),
    }


class InstagramService:
    """Logs in to Instagram and fetches follow lists for the logged-in account."""

    def __init__(
        self,
        session_path: Path,
        client_factory: Callable[[], Client] = Client,
        delay_range: Optional[List[float]] = None,
    ) -> None:
        self.session_path = Path(session_path)
        self._client_factory = client_factory
        self._delay_range = delay_range or [1, 3]
        self._client: Optional[Client] = None
        self.username: str = ""

    # ----------------------------------------------------------------- session
    def has_session(self) -> bool:
        return self.session_path.exists()

    def _read_session(self) -> Optional[Dict[str, Any]]:
        if not self.has_session():
            return None
        try:
            return json.loads(self.session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("Ignoring unreadable session file %s", self.session_path)
            return None

    def _save_session(self, client: Client) -> None:
        settings = client.get_settings()
        settings[_USERNAME_KEY] = self.username
        tmp = self.session_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        os.replace(tmp, self.session_path)

    def _delete_session(self) -> None:
        try:
            self.session_path.unlink()
        except FileNotFoundError:
            pass

    def _new_client(self, settings: Optional[Dict[str, Any]] = None) -> Client:
        client = self._client_factory()
        client.delay_range = self._delay_range
        if settings:
            settings = dict(settings)
            settings.pop(_USERNAME_KEY, None)
            client.set_settings(settings)
        return client

    # ------------------------------------------------------------------- login
    def login(self, username: str, password: str, code_provider: CodeProvider) -> None:
        """Log in with a password. Reuses the saved device/session if it is for the same account."""
        username = username.strip().lstrip("@")
        saved = self._read_session()
        if saved and saved.get(_USERNAME_KEY, "").lower() != username.lower():
            saved = None  # session belongs to another account
        client = self._new_client(saved)

        def on_challenge(_username: str, choice: Any) -> str:
            name = str(getattr(choice, "name", "") or "").lower()
            kind = "challenge_email" if "email" in name else "challenge_sms" if "sms" in name else "challenge"
            return code_provider(kind)

        client.challenge_code_handler = on_challenge

        try:
            try:
                client.login(username, password)
            except TwoFactorRequired:
                code = code_provider("two_factor")
                client.login(username, password, verification_code=code.strip())
        except Exception as exc:  # noqa: BLE001 - translated for the user
            raise to_user_error(exc) from exc

        self.username = username
        self._client = client
        self._save_session(client)

    def resume(self) -> None:
        """Reuse the saved session without asking for the password."""
        saved = self._read_session()
        if not saved:
            raise InstagramError("No saved session found. Please log in.")
        client = self._new_client(saved)
        try:
            account = client.account_info()  # cheap request that validates the session
        except LoginRequired as exc:
            self._delete_session()
            raise InstagramError("Your saved session has expired. Please log in again.") from exc
        except Exception as exc:  # noqa: BLE001
            raise to_user_error(exc) from exc
        self.username = getattr(account, "username", "") or saved.get(_USERNAME_KEY, "")
        self._client = client

    def logout(self) -> None:
        """Forget the session locally (does not call Instagram)."""
        self._client = None
        self.username = ""
        self._delete_session()

    # ------------------------------------------------------------------- lists
    def _require_client(self) -> Client:
        if self._client is None:
            raise InstagramError("Not logged in.")
        return self._client

    def fetch_profile_counts(self) -> Dict[str, int]:
        """Following/follower numbers shown on the profile, used to detect incomplete lists.

        Returns an empty dict if Instagram doesn't answer; this check is optional.
        """
        client = self._require_client()
        try:
            info = client.user_info_v1(str(client.user_id))
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not read profile counts: %s", exc)
            return {}
        return {"following": int(info.following_count), "followers": int(info.follower_count)}

    def _fetch(self, kind: str, expected: Optional[int] = None) -> List[Dict[str, Any]]:
        """Fetch "following" or "followers".

        Instagram sometimes stops paginating before the end of the list. When the
        result is shorter than the profile count, the list is fetched again via
        the private GraphQL endpoint in both sort orders and the results merged.
        """
        client = self._require_client()
        user_id = str(client.user_id)
        try:
            users = getattr(client, f"user_{kind}_v1")(user_id, amount=0)
        except LoginRequired as exc:
            self._delete_session()
            raise to_user_error(exc) from exc
        except Exception as exc:  # noqa: BLE001
            raise to_user_error(exc) from exc

        merged = {str(u.pk): u for u in users}
        if expected and len(merged) < expected:
            log.info("%s: got %d of %d, trying fallback", kind, len(merged), expected)
            for order in ("date_followed_latest", "date_followed_earliest"):
                try:
                    extra = getattr(client, f"user_{kind}_private_gql")(user_id, amount=0, order=order)
                except Exception as exc:  # noqa: BLE001 - fallback is best effort
                    log.warning("%s fallback (%s) failed: %s", kind, order, exc)
                    break
                for user in extra:
                    merged.setdefault(str(user.pk), user)
                log.info("%s: %d after %s pass", kind, len(merged), order)
                if len(merged) >= expected:
                    break

        self._save_session(client)  # cookies may have been refreshed
        return [_user_to_dict(u) for u in merged.values()]

    def fetch_following(self, expected: Optional[int] = None) -> List[Dict[str, Any]]:
        """Accounts the logged-in user follows."""
        return self._fetch("following", expected)

    def fetch_followers(self, expected: Optional[int] = None) -> List[Dict[str, Any]]:
        """Accounts that follow the logged-in user."""
        return self._fetch("followers", expected)
