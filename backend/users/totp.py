"""Two-factor authentication using Time-Based One-Time Password (TOTP, RFC 6238).

Works natively with Google Authenticator, Microsoft Authenticator, 1Password, Authy, etc.
Pure Python standard library implementation without external dependencies.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

BASE32_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def generate_secret(length: int = 32) -> str:
    """Generates a random base32 secret key."""
    return "".join(secrets.choice(BASE32_CHARS) for _ in range(length))


def get_totp_uri(secret: str, email: str, issuer: str = "PoliglotAi") -> str:
    """Returns the otpauth:// URI that authenticator apps consume."""
    label = urllib.parse.quote(f"{issuer}:{email}")
    issuer_param = urllib.parse.quote(issuer)
    return f"otpauth://totp/{label}?secret={secret}&issuer={issuer_param}&algorithm=SHA1&digits=6&period=30"


def generate_totp(secret: str, interval: int = 30) -> str:
    """Generates the current 6-digit TOTP code for the given secret."""
    padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded)
    counter = int(time.time() // interval)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def verify_totp(secret: str, code: str, window: int = 1, interval: int = 30) -> bool:
    """Verifies a 6-digit TOTP code against the secret within a tolerance window."""
    if not secret or not code:
        return False
    cleaned_code = code.strip().replace(" ", "")
    if len(cleaned_code) != 6 or not cleaned_code.isdigit():
        return False
    try:
        padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
        key = base64.b32decode(padded)
    except Exception:
        return False

    current_counter = int(time.time() // interval)
    for i in range(-window, window + 1):
        counter = current_counter + i
        msg = struct.pack(">Q", counter)
        digest = hmac.new(key, msg, hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        expected = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000
        if f"{expected:06d}" == cleaned_code:
            return True
    return False
