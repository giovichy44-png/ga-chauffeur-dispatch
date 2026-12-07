"""Server-side dispatch sessions, TOTP, login limits and signed webhook checks."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import struct
import time
from contextlib import closing
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import db

COOKIE_NAME = "__Host-ga_dispatch_session"


def schema(conn):
    # Do not use executescript: it commits a caller's active transaction.
    for statement in (
        "CREATE TABLE IF NOT EXISTS secure_sessions (digest TEXT PRIMARY KEY, username TEXT NOT NULL, user_id INTEGER NOT NULL, role TEXT NOT NULL, display_name TEXT, ip TEXT NOT NULL, expires INTEGER NOT NULL, credential_version TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS auth_attempts (bucket TEXT PRIMARY KEY, start INTEGER NOT NULL, count INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS auth_totp_used (username TEXT PRIMARY KEY, counter INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS verified_webhooks (event_id TEXT PRIMARY KEY, received INTEGER NOT NULL)",
    ):
        conn.execute(statement)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def totp_secret(username):
    try:
        value = json.loads(os.environ.get("DISPATCH_TOTP_SECRETS", "{}")).get(username, "")
        return value if isinstance(value, str) else ""
    except (ValueError, AttributeError):
        return ""


def credential_version(password_version, username):
    # Changing an authenticator secret invalidates existing remembered sessions too.
    return digest(password_version + ":" + totp_secret(username))


def reserve_attempt(ip, username):
    now = int(time.time())
    with closing(db.get_connection()) as conn, conn:
        schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        entries = []
        for kind, value, cap in (("ip", ip, 20), ("user", username.casefold(), 10)):
            bucket = digest(kind + ":" + value)
            row = conn.execute("SELECT start,count FROM auth_attempts WHERE bucket=?", (bucket,)).fetchone()
            count = row["count"] if row and 0 <= now - row["start"] < 900 else 0
            if count >= cap:
                return False
            entries.append((bucket, row["start"] if count else now, count + 1))
        conn.executemany("INSERT OR REPLACE INTO auth_attempts VALUES (?,?,?)", entries)
        conn.execute("DELETE FROM auth_attempts WHERE start<?", (now - 86400,))
    return True


def verify_totp(username, code, now=None):
    secret = totp_secret(username)
    if not secret or not re.fullmatch(r"\d{6}", str(code), re.ASCII):
        return False
    try:
        key = base64.b32decode(secret.upper() + "=" * ((-len(secret)) % 8))
        if len(key) < 20:
            return False
    except (ValueError, TypeError):
        return False
    counter = int(time.time() if now is None else now) // 30
    matched = None
    for step in (counter - 1, counter, counter + 1):
        if step < 0:
            continue
        raw = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
        offset = raw[-1] & 15
        expected = str((struct.unpack(">I", raw[offset:offset + 4])[0] & 0x7fffffff) % 1000000).zfill(6)
        if hmac.compare_digest(expected, str(code)):
            matched = step
    if matched is None:
        return False
    # Secret rotation creates a different replay namespace.
    identity = digest(username + ":" + secret)
    with closing(db.get_connection()) as conn, conn:
        schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT counter FROM auth_totp_used WHERE username=?", (identity,)).fetchone()
        if old and old["counter"] >= matched:
            return False
        conn.execute("INSERT OR REPLACE INTO auth_totp_used VALUES (?,?)", (identity, matched))
    return True


def create_session(user, ip, version, remember=False):
    token = secrets.token_urlsafe(32)
    age = 90 * 86400 if remember else 7 * 86400
    with closing(db.get_connection()) as conn, conn:
        schema(conn)
        conn.execute("DELETE FROM secure_sessions WHERE expires<?", (int(time.time()),))
        conn.execute("INSERT INTO secure_sessions VALUES (?,?,?,?,?,?,?,?)", (
            digest(token), user["username"], user["id"], user["role"], user["display_name"],
            digest(ip), int(time.time()) + age, version,
        ))
    return token, age


def read_token(headers):
    try:
        cookies = SimpleCookie()
        cookies.load(headers.get("Cookie", ""))
        value = cookies.get(COOKIE_NAME)
        return value.value if value else ""
    except (ValueError, AttributeError):
        return ""


def strict_session_ip_enabled():
    return str(os.environ.get("DISPATCH_STRICT_SESSION_IP", "")).strip().lower() in ("1", "true", "yes", "on")


def session(headers, credential_lookup, ip):
    token = read_token(headers)
    if not token:
        return None
    strict_ip = strict_session_ip_enabled()
    if strict_ip and not ip:
        return None
    now = int(time.time())
    token_digest = digest(token)
    with closing(db.get_connection()) as conn, conn:
        schema(conn)
        row = conn.execute("SELECT * FROM secure_sessions WHERE digest=?", (token_digest,)).fetchone()
        if not row or row["expires"] <= now:
            return None
        if strict_ip and not hmac.compare_digest(row["ip"], digest(ip)):
            return None
        current = credential_lookup(row["username"])
        if not current or not hmac.compare_digest(current["version"], row["credential_version"]):
            return None
        # Sliding renewal: keep remembered sessions alive across mobile/Wi-Fi networks.
        if int(row["expires"]) - now < 80 * 86400:
            conn.execute(
                "UPDATE secure_sessions SET expires=?, ip=? WHERE digest=?",
                (now + 90 * 86400, digest(ip) if ip else row["ip"], token_digest),
            )
    return {key: current[key] for key in ("id", "username", "role", "display_name")}


def logout(headers):
    with closing(db.get_connection()) as conn, conn:
        schema(conn)
        conn.execute("DELETE FROM secure_sessions WHERE digest=?", (digest(read_token(headers)),))


def cookie(token, age):
    return f"{COOKIE_NAME}={token}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={age}"


def client_ip(headers, peer):
    """Trust a forwarded chain only behind explicitly configured proxy networks."""
    peer_ip = ipaddress.ip_address(peer)
    networks = [ipaddress.ip_network(value.strip()) for value in
                os.environ.get("DISPATCH_TRUSTED_PROXY_CIDRS", "").split(",") if value.strip()]
    if not networks or not any(peer_ip in network for network in networks):
        return str(peer_ip)
    header = os.environ.get("DISPATCH_TRUSTED_IP_HEADER", "X-Forwarded-For")
    chain = headers.get(header, "").split(",")
    if not chain or not chain[0].strip():
        raise ValueError("Trusted proxy did not supply a client address")
    for value in reversed(chain):
        candidate = ipaddress.ip_address(value.strip())
        if not any(candidate in network for network in networks):
            return str(candidate)
    return str(candidate)


def trusted_origins():
    defaults = "https://dispatch.gachauffeurs.co.uk,https://gachauffeurs.co.uk,https://www.gachauffeurs.co.uk"
    return {value.strip().rstrip("/") for value in os.environ.get("DISPATCH_ALLOWED_ORIGINS", defaults).split(",") if value.strip()}


def valid_origin(headers):
    origin = headers.get("Origin")
    if not origin and headers.get("Referer"):
        ref = urlsplit(headers["Referer"])
        origin = f"{ref.scheme}://{ref.netloc}"
    return origin in trusted_origins()


def verify_resend(raw, headers, now=None):
    secret = os.environ.get("RESEND_WEBHOOK_SECRET", "")
    ident, stamp = headers.get("svix-id", ""), headers.get("svix-timestamp", "")
    try:
        if not secret or not ident or len(ident) > 200 or abs(int(time.time() if now is None else now) - int(stamp)) > 300:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        expected = base64.b64encode(hmac.new(key, ident.encode() + b"." + stamp.encode() + b"." + raw, hashlib.sha256).digest()).decode()
        return any(hmac.compare_digest(expected, signature[3:]) for signature in headers.get("svix-signature", "").split() if signature.startswith("v1,"))
    except (ValueError, TypeError):
        return False
