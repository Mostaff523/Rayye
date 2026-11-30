"""Firebase ID-token verification without the Admin SDK (docs/ARCHITECTURE.md, "Auth").

Checks the signature against Google's public certificates (cached per Cache-Control) and the claims
Firebase documents: RS256, known kid, aud = project ID, iss = securetoken.google.com/<project>,
exp / iat / auth_time, non-empty sub.
"""
import json
import re
import time
import urllib.request
from threading import Lock

import jwt
from cryptography.x509 import load_pem_x509_certificate

CERTS_URL = 'https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com'
LEEWAY_S = 30
UNKNOWN_KID_REFETCH_S = 300   # forged tokens with random kids must not make us hammer Google


class TokenError(Exception):
    """The token is missing, malformed, badly signed or expired (HTTP 401)."""


class CertsUnavailable(Exception):
    """Google's certificates could not be fetched and none are cached (HTTP 503)."""


def fetch_google_certs(timeout=5):
    """Returns ({kid: pem}, max_age_seconds)."""
    with urllib.request.urlopen(CERTS_URL, timeout=timeout) as r:
        body = json.loads(r.read().decode())
        cache = r.headers.get('Cache-Control', '')
    match = re.search(r'max-age=(\d+)', cache)
    return body, int(match.group(1)) if match else 3600


class FirebaseVerifier:
    def __init__(self, fetch=fetch_google_certs, clock=time.time):
        self._fetch = fetch
        self._clock = clock
        self._keys = {}          # kid -> public key
        self._expires = 0.0
        self._last_fetch = 0.0
        self._lock = Lock()

    def _refresh(self, now):
        try:
            certs, max_age = self._fetch()
        except Exception as error:   # network, JSON, HTTP errors
            if not self._keys:
                raise CertsUnavailable(str(error)) from error
            return                    # keep using the cached keys
        self._keys = {kid: load_pem_x509_certificate(pem.encode()).public_key() for kid, pem in certs.items()}
        self._expires = now + max_age
        self._last_fetch = now

    def _key(self, kid):
        now = self._clock()
        with self._lock:
            if now >= self._expires or (kid not in self._keys and now - self._last_fetch >= UNKNOWN_KID_REFETCH_S):
                self._refresh(now)
            return self._keys.get(kid)

    def verify(self, token, project_id):
        """Returns the decoded claims or raises TokenError / CertsUnavailable."""
        if not project_id:
            raise TokenError('Firebase verification not configured (RAYYE_FIREBASE_PROJECT_ID)')
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise TokenError('Malformed token') from error
        if header.get('alg') != 'RS256':
            raise TokenError('Token must be RS256')
        key = self._key(header.get('kid'))
        if key is None:
            raise TokenError('Unknown signing key')
        try:
            claims = jwt.decode(
                token, key, algorithms=['RS256'], audience=project_id,
                issuer=f'https://securetoken.google.com/{project_id}', leeway=LEEWAY_S,
                options={'require': ['exp', 'iat', 'aud', 'iss', 'sub']},
            )
        except jwt.PyJWTError as error:
            raise TokenError(f'Invalid token: {error}') from error
        now = self._clock()
        if not isinstance(claims.get('sub'), str) or not claims['sub'] or len(claims['sub']) > 128:
            raise TokenError('Invalid subject')
        auth_time = claims.get('auth_time')
        if not isinstance(auth_time, (int, float)) or auth_time > now + LEEWAY_S:
            raise TokenError('Invalid auth_time')
        return claims
