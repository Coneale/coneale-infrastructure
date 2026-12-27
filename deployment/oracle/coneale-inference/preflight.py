"""Check the existing Turso database through the production driver before startup."""

import hashlib
import logging
import os
import syslog
from urllib.parse import urlsplit

import libsql

from app.security import decrypt_credential

logging.disable(logging.CRITICAL)

try:
    url = os.environ["TURSO_DATABASE_URL"]
    endpoint = urlsplit(url)
    if (
        endpoint.scheme != "libsql"
        or endpoint.netloc != "aiida-bchbenjamin.aws-ap-south-1.turso.io"
        or endpoint.path
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Unexpected production database")
    token = os.environ["TURSO_AUTH_TOKEN"]
    master = os.environ["GATEWAY_MASTER_KEY"]
    if not token.strip() or not master.strip():
        raise ValueError("Missing production credential")
    db = libsql.connect(database=url, auth_token=token)
    try:
        providers = db.execute("SELECT api_key FROM providers WHERE is_active=1").fetchall()
        if not providers:
            raise ValueError("No active provider credentials")
        for (encrypted,) in providers:
            if not encrypted.startswith("enc:") or not decrypt_credential(encrypted).strip():
                raise ValueError("Invalid encrypted provider credential")
        keys = db.execute(
            "SELECT key_hash, key_ciphertext FROM api_keys WHERE is_active=1"
        ).fetchall()
        if not keys:
            raise ValueError("No active client credentials")
        for digest, encrypted in keys:
            if encrypted:
                key = decrypt_credential(encrypted)
                if hashlib.sha256(key.strip().encode()).hexdigest() != digest:
                    raise ValueError("Client key hash mismatch")
    finally:
        db.close()
except Exception as exc:
    syslog.syslog(syslog.LOG_ERR, f"Production database preflight failed ({type(exc).__name__})")
    raise SystemExit(1) from None

syslog.syslog(syslog.LOG_INFO, f"Production database preflight passed ({len(providers)} active providers)")
