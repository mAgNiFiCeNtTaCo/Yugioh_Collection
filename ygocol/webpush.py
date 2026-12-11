"""Web Push for the phone page (RFC 8291 message encryption, RFC 8292 VAPID). Pure functions, no network.

    priv = webpush.new_private_key()                       # once; kept in secrets.json by notify.py
    key = webpush.public_key_b64(priv)                     # what the phone page subscribes with
    body = webpush.encrypt(b'{"title": ...}', p256dh, auth)
    headers = webpush.headers(endpoint, priv, body)        # Authorization, Content-Encoding, TTL ...

Only the phone that subscribed can read a message: it is encrypted to that phone's own key, so Apple's push
service carries it without being able to read it. Uses the `cryptography` package already in the app's .venv.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import time
import urllib.parse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hmac import HMAC

# The VAPID "sub": who sends the pushes. The project's public page: no name or address of the owner.
CONTACT = "https://github.com/mAgNiFiCeNtTaCo/Yugioh_Collection"
RECORD_SIZE = 4096
TTL_SECONDS = 2 * 86400          # an alert that could not be delivered for two days is dropped


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    text = str(text).strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---- keys
def new_private_key() -> str:
    """A new P-256 private key as text (PEM), to keep in secrets.json."""
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


def _load(private_pem: str):
    return serialization.load_pem_private_key(private_pem.encode("ascii"), password=None)


def _raw_public(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key_b64(private_pem: str) -> str:
    """The 65-byte public key, base64url: the phone page's applicationServerKey."""
    return b64url(_raw_public(_load(private_pem)))


# ---- encryption (RFC 8291, aes128gcm)
def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    h = HMAC(salt, hashes.SHA256())
    h.update(ikm)
    prk = h.finalize()
    h = HMAC(prk, hashes.SHA256())
    h.update(info + b"\x01")
    return h.finalize()[:length]


def check_subscription(p256dh: str, auth: str) -> tuple:
    """(phone public key bytes, auth secret bytes). ValueError when they are not a real subscription."""
    try:
        ua_public = unb64url(p256dh)
        secret = unb64url(auth)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    except (ValueError, TypeError):
        raise ValueError("That is not a working notification sign-up.") from None
    if len(ua_public) != 65 or len(secret) != 16:
        raise ValueError("That is not a working notification sign-up.")
    return ua_public, secret


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None, server_key=None) -> bytes:
    """The encrypted body for one phone. salt and server_key are for tests only."""
    ua_public, secret = check_subscription(p256dh, auth)
    if len(payload) > RECORD_SIZE - 17 - 86:
        raise ValueError("A notification is limited to about 3,900 bytes.")
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(server_key)
    shared = server_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = _hkdf(secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    sealed = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)       # \x02: the last (only) record
    return salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public + sealed


def decrypt(body: bytes, ua_private, auth: str) -> bytes:
    """The phone's side of encrypt(); used by the tests to prove a message can be read."""
    salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    sealed = body[21 + idlen:]
    ua_public = _raw_public(ua_private)
    shared = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = _hkdf(unb64url(auth), shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, sealed, None)
    assert rs == RECORD_SIZE and plain.endswith(b"\x02")
    return plain[:-1]


# ---- VAPID (RFC 8292)
def vapid_token(endpoint: str, private_pem: str, now: float | None = None) -> str:
    """A signed token for the push service of this endpoint, good for 12 hours."""
    parts = urllib.parse.urlsplit(endpoint)
    claims = {"aud": "%s://%s" % (parts.scheme, parts.netloc), "exp": int((now or time.time()) + 12 * 3600),
              "sub": CONTACT}
    head = b64url(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing = ("%s.%s" % (head, body)).encode("ascii")
    r, s = decode_dss_signature(_load(private_pem).sign(signing, ec.ECDSA(hashes.SHA256())))
    return "%s.%s" % (signing.decode("ascii"), b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big")))


def headers(endpoint: str, private_pem: str, now: float | None = None) -> dict:
    return {"Authorization": "vapid t=%s, k=%s" % (vapid_token(endpoint, private_pem, now),
                                                   public_key_b64(private_pem)),
            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
            "TTL": str(TTL_SECONDS), "Urgency": "normal"}
