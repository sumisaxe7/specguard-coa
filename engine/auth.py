"""Password hashing & multi-tenant workspace constants for SpecGuard AI (stdlib-only)."""

from __future__ import annotations

import hashlib
import hmac
import secrets

PUBLIC_TENANT_ID = "public_sandbox"
SESSION_COOKIE_NAME = "specguard_session"
ADMIN_COOKIE_NAME = "specguard_admin"

DEMO_CLIENT_TENANT_ID = "demo_taloja"
DEMO_CLIENT_EMAIL = "demo@taloja-pharma.in"
DEMO_CLIENT_PASSWORD = "SpecGuardDemo2026"
DEMO_CLIENT_COMPANY = "Taloja Formulations Pvt. Ltd."
DEMO_CLIENT_LOCATION = "Plant 2, MIDC Taloja, Navi Mumbai"
DEMO_CLIENT_NAME = "Dr. Anita Deshmukh"
DEMO_CLIENT_ROLE = "QA Head"


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    _, salt, expected_hex = parts
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return hmac.compare_digest(dk.hex(), expected_hex)


def generate_token() -> str:
    return secrets.token_urlsafe(32)
