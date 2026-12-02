"""Local web UI that shows which Instagram accounts don't follow you back.

Run ``python app.py`` and open http://127.0.0.1:5000 in your browser.
The server only listens on 127.0.0.1, so it is reachable from this computer only.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import queue
import secrets
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from analysis import fans, not_following_back
from insta_client import InstagramError, InstagramService

BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 5000
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
CODE_TIMEOUT_SECONDS = 300

LISTS = {
    "not_following_back": ("Not following back", not_following_back),
    "fans": ("Fans", fans),
}

log = logging.getLogger(__name__)


class Job:
    """State of the single background job (this is a one-user local app)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.codes: "queue.Queue[Optional[str]]" = queue.Queue()  # None = cancel
        self.thread: Optional[threading.Thread] = None
        self._state: Dict[str, Any] = {}
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._state = {
                "stage": "idle",
                "message": "",
                "error": None,
                "code_kind": None,
                "following_count": None,
                "followers_count": None,
                "expected_following": None,
                "expected_followers": None,
            }

    def update(self, **changes: Any) -> None:
        with self._lock:
            self._state.update(changes)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def is_running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


def create_app(
    service: Optional[Any] = None,
    data_dir: Optional[Path] = None,
    code_timeout: float = CODE_TIMEOUT_SECONDS,
) -> Flask:
    data_dir = Path(data_dir or BASE_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    service = service or InstagramService(data_dir / "session.json")
    cache_path = data_dir / "results_cache.json"
    job = Job()

    app = Flask(__name__)
    app.secret_key = secrets.token_hex(32)
    app.extensions["job"] = job
    app.extensions["service"] = service

    # ------------------------------------------------------------- cache I/O
    def load_cache() -> Optional[Dict[str, Any]]:
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save_cache(data: Dict[str, Any]) -> None:
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cache_path)

    def delete_cache() -> None:
        try:
            cache_path.unlink()
        except FileNotFoundError:
            pass

    # ------------------------------------------------------------- security
    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def protect() -> None:
        # Blocks DNS-rebinding: only answer requests addressed to localhost.
        if (request.host or "").rsplit(":", 1)[0] not in ALLOWED_HOSTS:
            abort(400)
        if request.method == "POST":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            expected = session.get("csrf")
            if not expected or not secrets.compare_digest(sent, expected):
                abort(400)

    # ------------------------------------------------------------ background
    def run_job(mode: str, username: str = "", password: str = "") -> None:
        def ask_code(kind: str) -> str:
            while not job.codes.empty():  # drop stale codes
                job.codes.get_nowait()
            job.update(stage="awaiting_code", code_kind=kind, message="Waiting for verification code...")
            try:
                code = job.codes.get(timeout=code_timeout)
            except queue.Empty:
                raise InstagramError("No verification code was entered in time. Please start again.")
            if code is None:  # user pressed "Cancel"
                raise InstagramError(
                    "Login cancelled. If you approved the login on your phone, wait a minute and log in again."
                )
            job.update(stage="logging_in", code_kind=None, message="Checking the code...")
            return code

        try:
            job.update(stage="logging_in", message="Logging in to Instagram...")
            if mode == "login":
                service.login(username, password, ask_code)
            else:
                service.resume()

            profile = service.fetch_profile_counts()
            job.update(
                expected_following=profile.get("following"),
                expected_followers=profile.get("followers"),
            )

            job.update(stage="fetching_following", message="Fetching the accounts you follow...")
            following = service.fetch_following(expected=profile.get("following"))
            job.update(following_count=len(following))

            job.update(stage="fetching_followers", message="Fetching your followers...")
            followers = service.fetch_followers(expected=profile.get("followers"))
            job.update(followers_count=len(followers))

            save_cache(
                {
                    "username": service.username,
                    "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "profile_counts": profile,
                    "following": following,
                    "followers": followers,
                }
            )
            job.update(stage="done", message="Done.")
        except InstagramError as exc:
            job.update(stage="error", error=str(exc), code_kind=None)
        except Exception as exc:  # noqa: BLE001 - never let the thread die silently
            log.exception("Background job failed")
            job.update(stage="error", error=f"Unexpected error: {exc}", code_kind=None)

    def start_job(mode: str, **kwargs: str) -> bool:
        if job.is_running():
            return False
        job.reset()
        job.update(stage="logging_in", message="Starting...")
        job.thread = threading.Thread(target=run_job, args=(mode,), kwargs=kwargs, daemon=True)
        job.thread.start()
        return True

    # ---------------------------------------------------------------- routes
    @app.get("/")
    def index():
        if job.is_running():
            return redirect(url_for("progress"))
        if load_cache():
            return redirect(url_for("results"))
        return render_template("login.html", has_session=service.has_session())

    @app.post("/login")
    def login():
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or not password:
            flash("Please enter both username and password.", "error")
            return redirect(url_for("index"))
        if not start_job("login", username=username, password=password):
            flash("A fetch is already running.", "error")
        return redirect(url_for("progress"))

    @app.get("/progress")
    def progress():
        return render_template("progress.html")

    @app.get("/status")
    def status():
        data = job.snapshot()
        data["running"] = job.is_running()
        return jsonify(data)

    @app.post("/code")
    def code():
        value = request.form.get("code", "").strip().replace(" ", "")
        if not value:
            return jsonify(ok=False, error="Please enter the code."), 400
        if job.snapshot()["stage"] != "awaiting_code":
            return jsonify(ok=False, error="No code is being requested right now."), 409
        job.codes.put(value)
        return jsonify(ok=True)

    @app.post("/cancel")
    def cancel():
        if job.snapshot()["stage"] == "awaiting_code":
            job.codes.put(None)  # wakes the waiting login thread, which then stops
        return jsonify(ok=True)

    @app.post("/refresh")
    def refresh():
        if not service.has_session():
            flash("Your session is gone. Please log in again.", "error")
            delete_cache()
            return redirect(url_for("index"))
        if not start_job("resume"):
            flash("A fetch is already running.", "error")
        return redirect(url_for("progress"))

    @app.post("/logout")
    def logout():
        if job.is_running():
            flash("Please wait until the current fetch finishes.", "error")
            return redirect(url_for("progress"))
        service.logout()
        delete_cache()
        job.reset()
        flash("Logged out. The saved session and cached results were deleted.", "info")
        return redirect(url_for("index"))

    @app.get("/results")
    def results():
        cache = load_cache()
        if not cache:
            return redirect(url_for("index"))
        following, followers = cache["following"], cache["followers"]
        lists = {key: fn(following, followers) for key, (_label, fn) in LISTS.items()}
        fetched_at = datetime.fromisoformat(cache["fetched_at"]).astimezone()
        profile = cache.get("profile_counts") or {}
        return render_template(
            "results.html",
            username=cache.get("username", ""),
            fetched_at=fetched_at.strftime("%Y-%m-%d %H:%M"),
            following_count=len(following),
            followers_count=len(followers),
            expected_following=profile.get("following"),
            expected_followers=profile.get("followers"),
            lists=lists,
            labels={key: label for key, (label, _fn) in LISTS.items()},
            has_session=service.has_session(),
        )

    @app.get("/results.csv")
    def results_csv():
        cache = load_cache()
        name = request.args.get("list", "not_following_back")
        if not cache or name not in LISTS:
            abort(404)
        users = LISTS[name][1](cache["following"], cache["followers"])
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["username", "full_name", "profile_url"])
        for user in users:
            writer.writerow(
                [user["username"], user["full_name"], f"https://www.instagram.com/{user['username']}/"]
            )
        # BOM so Excel opens non-ASCII names correctly.
        return Response(
            "﻿" + buffer.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
        )

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = create_app()
    url = f"http://{HOST}:{PORT}"
    print(f"\n  Instagram Unfollowers is running at {url}  (Ctrl+C to stop)\n")
    threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    app.run(host=HOST, port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
