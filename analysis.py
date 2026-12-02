"""Pure follower-list arithmetic. Never talks to Instagram, so it is easy to test.

A "user" is a plain dict with at least ``pk`` (Instagram's numeric user id) and
``username``. Users are compared by ``pk`` because usernames can change.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

User = Dict[str, Any]


def _unique(users: Iterable[User]) -> List[User]:
    """Drop duplicate users (same ``pk``), keeping the first occurrence."""
    seen = set()
    result = []
    for user in users:
        key = str(user["pk"])
        if key not in seen:
            seen.add(key)
            result.append(user)
    return result


def _sorted(users: Iterable[User]) -> List[User]:
    return sorted(users, key=lambda u: str(u.get("username") or "").lower())


def _ids(users: Iterable[User]) -> set:
    return {str(u["pk"]) for u in users}


def not_following_back(following: Iterable[User], followers: Iterable[User]) -> List[User]:
    """Accounts I follow that do not follow me back, sorted by username."""
    follower_ids = _ids(followers)
    return _sorted(u for u in _unique(following) if str(u["pk"]) not in follower_ids)


def fans(following: Iterable[User], followers: Iterable[User]) -> List[User]:
    """Accounts that follow me but I do not follow back, sorted by username."""
    following_ids = _ids(following)
    return _sorted(u for u in _unique(followers) if str(u["pk"]) not in following_ids)
