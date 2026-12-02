# Instagram Unfollowers

A small local web app that shows **who doesn't follow you back** on Instagram — and, the other way around, who follows you that you don't follow back ("fans").

It runs entirely on your own computer: a tiny Flask server on `127.0.0.1` talks to Instagram through [instagrapi](https://github.com/subzeroid/instagrapi), and you use it in your browser.

## Features

- Log in with username + password; supports **two-factor authentication** and Instagram's **e-mail/SMS security checks**
- **Saved session** — after the first login you can refresh without typing your password again (the password itself is never stored)
- Two lists: **Not following back** and **Fans**, with search and links to each profile
- **CSV export** of either list (opens correctly in Excel)
- Last result is cached, so opening the app doesn't hit Instagram every time
- Light/dark theme, no external CDNs, no tracking

## Requirements

- Python **3.11+**
- An Instagram account

## Getting started

```bash
git clone https://github.com/Rucler0/instagram-unfollowers.git
cd instagram-unfollowers

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
python app.py
```

Your browser opens <http://127.0.0.1:5000>. Log in, enter a verification code if Instagram asks for one, and wait while both lists are fetched. Large accounts can take a few minutes — requests are deliberately spaced out (1–3 s apart).

## How it works

```
browser ──► Flask (app.py, 127.0.0.1 only)
               │  background thread
               ▼
         InstagramService (insta_client.py) ──► Instagram private API (instagrapi)
               │
               ▼
         analysis.py  →  following − followers  = not following back
                         followers − following  = fans
```

| File | Purpose |
| --- | --- |
| `app.py` | Flask routes, background job, progress polling, CSV export |
| `insta_client.py` | instagrapi wrapper: login, 2FA/challenge codes, session reuse, friendly error messages |
| `analysis.py` | Pure set arithmetic on the two lists (compared by user id, not username) |
| `templates/` | Login, progress and results pages |
| `tests/` | pytest suite; uses fakes, never contacts Instagram |

## Files created at runtime

| File | Contents | Keep it private? |
| --- | --- | --- |
| `session.json` | Instagram session cookies + device ids | **Yes — it gives access to your account.** |
| `results_cache.json` | Last fetched lists | Yes |

Both are in `.gitignore`. **Log out** in the app deletes both.

## Important notes & risks

- This uses Instagram's **unofficial private API**. It is against Instagram's Terms of Use, and Instagram may ask for extra verification, temporarily limit, or in rare cases lock accounts that use such tools. Use at your own risk.
- **Run it on your own computer / home network.** Logging in from a server or VPN IP almost always triggers a "suspicious login" check.
- **Don't refresh too often.** Once or twice a day is plenty. If you see a "limiting requests" message, wait at least 15–30 minutes.
- If Instagram shows a "Was this you?" prompt in the app on your phone, confirm it and try again.
- **Two-factor via phone notification:** approving the login request on your phone does not complete the login here — the app needs a *code*. On the phone's request screen tap *Try another way* (SMS/WhatsApp), use your authenticator app, or enter an 8-digit **backup code** (Settings → Accounts Center → Password and security → Two-factor authentication → Additional methods → Backup codes).
- The server only listens on `127.0.0.1`, rejects requests for other hostnames, and protects every form with a CSRF token.

## Running the tests

```bash
pip install -r requirements-dev.txt
pytest
```

## License

[MIT](LICENSE)
