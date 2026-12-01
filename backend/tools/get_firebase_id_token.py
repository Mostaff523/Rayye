"""Get a Firebase ID token for the Rayye alpha tests and save it to a file.

Prompts for your Firebase email + password (getpass: nothing is echoed), calls the
Firebase Auth REST endpoint accounts:signInWithPassword for project rayye-4de2f and
writes ONLY the ID token to %USERPROFILE%\\.rayye\\firebase_id_token (override: --out).
The token and the password are never printed. ID tokens last about 1 hour.

The Web API key is read at run time from app/lib/firebase_options.dart (the `web`
block) or from the env var RAYYE_FIREBASE_API_KEY; it is not printed either.

Only works for email/password accounts. A Google-sign-in-only account fails with
EMAIL_NOT_FOUND / INVALID_LOGIN_CREDENTIALS (see the hint printed on failure).

Usage:  python backend/tools/get_firebase_id_token.py
"""
import argparse
import base64
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ID = "rayye-4de2f"
REPO = Path(__file__).resolve().parents[2]
OPTIONS = REPO / "app" / "lib" / "firebase_options.dart"
DEFAULT_OUT = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".rayye" / "firebase_id_token"


def find_api_key():
    key = os.environ.get("RAYYE_FIREBASE_API_KEY", "").strip()
    if key:
        return key
    try:
        text = OPTIONS.read_text(encoding="utf-8")
    except OSError:
        return ""
    # the `web` block of firebase_options.dart
    m = re.search(r"FirebaseOptions\s+web\s*=\s*FirebaseOptions\((.*?)\);", text, re.S)
    block = m.group(1) if m else text
    k = re.search(r"apiKey:\s*'([^']+)'", block)
    return k.group(1) if k else ""


def token_audience(id_token):
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("aud")
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="token file (default: %(default)s)")
    args = ap.parse_args()

    api_key = find_api_key()
    if not api_key:
        sys.exit("No Web API key found (app/lib/firebase_options.dart `web` block or RAYYE_FIREBASE_API_KEY).")

    email = input("Firebase email: ").strip()
    password = getpass.getpass("Firebase password (hidden): ")
    body = json.dumps({"email": email, "password": password, "returnSecureToken": True}).encode()
    req = urllib.request.Request(
        "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=" + api_key,
        data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        print(f"Sign-in failed: HTTP {e.code} {msg}", file=sys.stderr)
        if msg.startswith(("EMAIL_NOT_FOUND", "INVALID_LOGIN_CREDENTIALS", "INVALID_PASSWORD", "INVALID_EMAIL")):
            print("Hint: wrong email/password, OR this account signs in with Google only (no password "
                  "provider). Check Firebase console -> Authentication -> Users -> 'Providers' column.",
                  file=sys.stderr)
        elif "API_KEY" in msg or "REFERRER" in msg:
            print("Hint: the Web API key is restricted; set RAYYE_FIREBASE_API_KEY to an unrestricted one.",
                  file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        sys.exit(f"Network error: {e.reason}")

    id_token = data.get("idToken", "")
    if not id_token:
        sys.exit("Response had no idToken.")
    aud = token_audience(id_token)
    if aud != PROJECT_ID:
        sys.exit(f"Token is for project {aud!r}, expected {PROJECT_ID!r}; not saved.")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(id_token, encoding="ascii")
    print(f"Signed in; ID token for project {PROJECT_ID} saved to {args.out} (valid ~1 h).")


if __name__ == "__main__":
    main()
