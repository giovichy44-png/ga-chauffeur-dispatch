import heathrow_postcodes
import dispatch_security
"""
GA Chauffeur Services Limited - Dispatch & Fleet Management Server.
Company: GA Chauffeur Services Limited
Website: gachauffeurs.co.uk
Base Office: 1 Glebe Road, Stanmore, Greater London, HA7 4EJ
Direct Phone: +44 7886 622082
Enquiries Email: enquiries@gachauffeurs.co.uk
Fleet: Mercedes-Benz S-Class, Mercedes-Benz V-Class, Range Rover Autobiography LWB
"""

import secrets
import sys
import os
import json
import sqlite3
import random
import math
import time
import re
import uuid
import threading
import smtplib
import ssl
import base64
import gzip
import hashlib
import hmac
import html
import ipaddress
import urllib.request
from zoneinfo import ZoneInfo
import urllib.parse
import urllib.error
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

import db
import customer_chat
import dispatch_push
import journey_stops
import booking_alerts
import dispatch_restore
import dispatch_invoices
import dispatch_fleet
import booking_pdf
import invoice_pdf
import dispatch_reports
import extra_stops_pricing
import quote_service
import flight_monitor
import whatsapp_notify
from prepared_pricing.zone_quote import QuoteUnavailable

_INTERNAL_QUOTE_ERR_RE = re.compile(
    r"google|geocod|geofenc|request_denied|over_query|over_daily|invalid_request|unknown_error|permission_denied|http status|api key|signing secret|traceback|urlopen",
    re.I,
)
_PUBLIC_QUOTE_FALLBACK_MSG = "We couldn't verify your route automatically right now. Please check your addresses or call +44 7886 622082."
NOMINATIM_SUGGESTIONS_CACHE = {}


def _public_quote_error(error):
    text = str(error or "").strip()
    if not text or _INTERNAL_QUOTE_ERR_RE.search(text):
        print(f"[quote] Sanitized internal quote error: {text[:200]}", file=sys.stderr, flush=True)
        return _PUBLIC_QUOTE_FALLBACK_MSG
    return text

PORT = 8080
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
WEBSITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "website")

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
    ".pdf": "application/pdf",
    ".woff2": "font/woff2",
    ".woff": "font/woff"
}

# In-memory subscriber list for Server-Sent Events (SSE)
sse_clients = []
sse_lock = threading.Lock()

# Configuration
def load_env_file():
    env_file = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(env_file):
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k, v = k.strip(), v.strip().strip("'\"")
                        if k and k not in os.environ:
                            os.environ[k] = v
        except Exception:
            pass
load_env_file()

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
FROM_EMAIL = os.environ.get("FROM_EMAIL", "enquiries@gachauffeurs.co.uk")
COMPANY_NAME = "GA Chauffeur Services Limited"
COMPANY_WEBSITE = "https://gachauffeurs.co.uk"
COMPANY_PHONE = "+44 7886 622082"
COMPANY_ADDRESS = "1 Glebe Road, Stanmore, Greater London, HA7 4EJ"

# Stripe Payments & Pre-Authorisation Configuration
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "").strip()
STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY", "").strip()

def stripe_api_request(endpoint, method="POST", data=None, *, idempotency_key=None):
    """Call Stripe REST API securely without third-party pip dependencies."""
    if not STRIPE_SECRET_KEY:
        return {"error": "STRIPE_SECRET_KEY not configured"}
    url = f"https://api.stripe.com/v1/{endpoint.lstrip('/')}"
    headers = {
        "Authorization": f"Bearer {STRIPE_SECRET_KEY}",
        "Content-Type": "application/x-www-form-urlencoded"
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    encoded = None
    if data:
        encoded = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=encoded, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_text = e.read().decode("utf-8")
        try:
            parsed = json.loads(err_text)
            return {"error": parsed.get("error", {}).get("message", err_text)}
        except Exception:
            return {"error": f"Stripe HTTP {e.code}: {err_text}"}
    except Exception as e:
        return {"error": f"Stripe connection error: {str(e)}"}

def stripe_create_payment_method_from_card(card_number, exp_str, cvc, name):
    """Creates a Stripe PaymentMethod directly from card details."""
    exp_month = "12"
    exp_year = "2028"
    if "/" in str(exp_str):
        parts = str(exp_str).split("/")
        exp_month = parts[0].strip()
        y = parts[1].strip()
        exp_year = f"20{y}" if len(y) == 2 else y
    data = {
        "type": "card",
        "card[number]": str(card_number).replace(" ", "").replace("-", ""),
        "card[exp_month]": exp_month,
        "card[exp_year]": exp_year,
        "card[cvc]": str(cvc),
        "billing_details[name]": name or ""
    }
    return stripe_api_request("payment_methods", method="POST", data=data)

def stripe_create_preauth_hold(amount_gbp, payment_method_id, customer_email, customer_name, description, binding="", existing_intent=None, confirmation_token=None):
    """Places a manual capture pre-authorisation hold on a card via Stripe PaymentIntent."""
    amount_pence = int(round(amount_gbp * 100))
    data = {
        "amount": str(amount_pence),
        "currency": "gbp",
        "capture_method": "manual",
        "automatic_payment_methods[enabled]": "true",
        "automatic_payment_methods[allow_redirects]": "never",
        "confirm": "true",
        "payment_method": payment_method_id,
        "description": description,
        "receipt_email": customer_email or "",
        "metadata[customer_name]": customer_name or "",
        "metadata[company]": COMPANY_NAME,
        "metadata[service]": "GA Chauffeur Services Pre-Auth Hold",
        "metadata[booking_binding]": binding
    }
    if confirmation_token:
        data.pop("payment_method")
        data.pop("automatic_payment_methods[enabled]")
        data.pop("automatic_payment_methods[allow_redirects]")
        data["payment_method_types[]"] = "card"
        data["confirmation_token"] = confirmation_token
        data["use_stripe_sdk"] = "true"
    if existing_intent:
        if not re.fullmatch(r'pi_[A-Za-z0-9]+',existing_intent):return {'error':'Invalid payment reference.'}
        res=stripe_api_request('payment_intents/'+existing_intent,method='GET')
        if res.get('amount')!=amount_pence or res.get('currency')!='gbp' or res.get('metadata',{}).get('booking_binding')!=binding:
            return {'error':'Payment does not match these booking details.'}
    else:
        res = stripe_api_request("payment_intents", method="POST", data=data)
    if "error" in res:
        return res

    status = res.get("status")
    if status == 'requires_action':
        return {'requires_action':True,'client_secret':res['client_secret'],'payment_intent_id':res['id']}
    if status not in ("requires_capture", "succeeded"):
        return {
            "error": f"Stripe pre-authorisation failed: status is '{status}', expected 'requires_capture'",
            "status": status
        }

    brand = "Card"
    last4 = "••••"
    if "charges" in res and res["charges"].get("data"):
        ch = res["charges"]["data"][0]
        pm_det = ch.get("payment_method_details", {}).get("card", {})
        brand = pm_det.get("brand", "Card").capitalize()
        last4 = pm_det.get("last4", "••••")
    elif "payment_method" in res:
        pm_res = stripe_api_request(f"payment_methods/{res['payment_method']}", method="GET")
        if not pm_res.get("error") and "card" in pm_res:
            brand = pm_res["card"].get("brand", "Card").capitalize()
            last4 = pm_res["card"].get("last4", "••••")

    return {
        "success": True,
        "payment_intent_id": res["id"],
        "status": res["status"],
        "brand": brand,
        "last4": last4
    }

def stripe_capture_hold(payment_intent_id, amount_gbp=None):
    """Captures a pre-authorised Stripe PaymentIntent upon journey completion."""
    data = {}
    if amount_gbp is not None:
        data["amount_to_capture"] = str(int(round(amount_gbp * 100)))
    res = stripe_api_request(f"payment_intents/{payment_intent_id}/capture", method="POST", data=data if data else None)
    if "error" in res:
        return res
    return {
        "success": True,
        "payment_intent_id": res["id"],
        "status": res["status"],
        "amount_received": float(res.get("amount_received", 0)) / 100.0
    }

def cancel_stripe_booking_payment(intent_id):
    intent = stripe_api_request(f"payment_intents/{intent_id}", method="GET")
    if intent.get("id") != intent_id:
        return None, "Stripe payment could not be verified."
    status = intent.get("status")
    if status == "canceled":
        return "HOLD_RELEASED", "Stripe card authorisation was already released."
    if status == "succeeded":
        refund = stripe_api_request("refunds", data={"payment_intent": intent_id},
                                    idempotency_key=f"ga-booking-refund-{intent_id}")
        result = refund.get("status")
        if refund.get("id", "").startswith("re_") and result in ("succeeded", "pending", "requires_action"):
            return ("REFUNDED" if result == "succeeded" else "REFUND_PENDING",
                    f"Stripe refund {refund['id']} is {result.replace('_', ' ')}.")
        return None, "Stripe did not accept the refund. Check the payment in Stripe before retrying."
    if status in ("requires_capture", "requires_payment_method", "requires_confirmation", "requires_action", "processing"):
        cancelled = stripe_api_request(f"payment_intents/{intent_id}/cancel",
                                       idempotency_key=f"ga-booking-cancel-{intent_id}")
        if cancelled.get("status") == "canceled":
            return "HOLD_RELEASED", "Stripe payment cancelled. Any uncaptured authorisation was released."
    return None, "Stripe did not release the payment. Check the payment in Stripe before retrying."


def settle_stripe_cancellation_payment(intent_id, mode="FULL_REFUND", charge_amount_gbp=None):
    """Handle full refund/release, full cancellation charge capture, or discounted/partial cancellation charge via Stripe."""
    norm_mode = str(mode or "FULL_REFUND").strip().upper()
    if norm_mode == "FULL_REFUND":
        return cancel_stripe_booking_payment(intent_id)
    intent = stripe_api_request(f"payment_intents/{intent_id}", method="GET")
    if intent.get("id") != intent_id:
        return None, "Stripe payment could not be verified."
    status = intent.get("status")
    intent_pence = int(intent.get("amount_received") or intent.get("amount") or 0)
    if norm_mode == "FULL_CHARGE":
        if status == "succeeded":
            return "PAID", f"Full cancellation charge (£{intent_pence / 100.0:.2f}) retained on captured Stripe payment."
        if status == "requires_capture":
            cap = stripe_capture_hold(intent_id)
            if cap.get("success"):
                return "PAID", f"Full cancellation charge (£{cap.get('amount_received', intent_pence / 100.0):.2f}) captured via Stripe."
            return None, f"Stripe capture failed: {cap.get('error', 'Check Stripe dashboard.')}"
        return None, f"Stripe payment status '{status}' cannot be captured for full charge."
    if norm_mode == "PARTIAL_CHARGE":
        try:
            keep_pence = int(round(max(0.0, float(charge_amount_gbp or 0.0)) * 100))
        except (ValueError, TypeError):
            return None, "Invalid custom charge amount."
        if keep_pence <= 0:
            return cancel_stripe_booking_payment(intent_id)
        if intent_pence > 0 and keep_pence > intent_pence:
            return None, f"Custom charge (£{keep_pence / 100.0:.2f}) cannot exceed the Stripe authorisation (£{intent_pence / 100.0:.2f})."
        if status == "requires_capture":
            cap = stripe_capture_hold(intent_id, amount_gbp=keep_pence / 100.0)
            if cap.get("success"):
                released = max(0, intent_pence - keep_pence) / 100.0
                return "PARTIALLY_CHARGED", f"Captured discounted cancellation charge £{keep_pence / 100.0:.2f} via Stripe (£{released:.2f} released back to card)."
            return None, f"Stripe partial capture failed: {cap.get('error', 'Check Stripe dashboard.')}"
        if status == "succeeded":
            refund_pence = max(0, intent_pence - keep_pence)
            if refund_pence == 0:
                return "PAID", f"Full charge (£{intent_pence / 100.0:.2f}) retained."
            refund = stripe_api_request(
                "refunds",
                data={"payment_intent": intent_id, "amount": str(refund_pence)},
                idempotency_key=f"ga-booking-partial-refund-{intent_id}-{refund_pence}",
            )
            result = refund.get("status")
            if refund.get("id", "").startswith("re_") and result in ("succeeded", "pending", "requires_action"):
                return (
                    "PARTIALLY_REFUNDED",
                    f"Refunded £{refund_pence / 100.0:.2f} via Stripe ({refund['id']}); net cancellation charge kept: £{keep_pence / 100.0:.2f}.",
                )
            return None, "Stripe did not accept the partial refund. Check Stripe before retrying."
        return None, f"Stripe payment status '{status}' cannot be adjusted."
    return cancel_stripe_booking_payment(intent_id)


def issue_stripe_partial_refund(intent_id, refund_amount_gbp, reason=""):
    """Issue a partial or full refund (or reduced capture on a pre-auth hold) via Stripe without cancelling the job."""
    try:
        refund_pence = int(round(float(refund_amount_gbp or 0.0) * 100))
    except (ValueError, TypeError):
        return None, "", "Invalid refund amount."
    if refund_pence <= 0:
        return None, "", "Refund amount must be greater than £0.00."
    intent = stripe_api_request(f"payment_intents/{intent_id}", method="GET")
    if intent.get("id") != intent_id:
        return None, "", "Stripe payment could not be verified."
    status = intent.get("status")
    intent_pence = int(intent.get("amount_received") or intent.get("amount") or 0)
    if status == "succeeded":
        if intent_pence > 0 and refund_pence > intent_pence:
            return None, "", f"Refund (£{refund_pence / 100.0:.2f}) cannot exceed the Stripe charge (£{intent_pence / 100.0:.2f})."
        req_data = {"payment_intent": intent_id, "amount": str(refund_pence)}
        if reason:
            req_data["metadata[reason]"] = str(reason)[:200]
        idem = f"ga-partial-refund-{intent_id}-{refund_pence}-{int(time.time() // 10)}"
        refund = stripe_api_request("refunds", data=req_data, idempotency_key=idem)
        res_status = refund.get("status")
        if refund.get("id", "").startswith("re_") and res_status in ("succeeded", "pending", "requires_action"):
            is_full = intent_pence > 0 and refund_pence >= intent_pence
            new_pay_status = "REFUNDED" if is_full else "PARTIALLY_REFUNDED"
            return (
                new_pay_status,
                refund["id"],
                f"Stripe refund £{refund_pence / 100.0:.2f} ({refund['id']}) {res_status.replace('_', ' ')}.",
            )
        err_msg = (refund.get("error") or {}).get("message") if isinstance(refund, dict) else None
        return None, "", err_msg or "Stripe did not accept the refund. Check Stripe dashboard."
    if status == "requires_capture":
        if intent_pence > 0 and refund_pence >= intent_pence:
            cancelled = stripe_api_request(
                f"payment_intents/{intent_id}/cancel",
                idempotency_key=f"ga-refund-release-{intent_id}",
            )
            if cancelled.get("status") == "canceled":
                return "HOLD_RELEASED", intent_id, f"Released full Stripe authorisation hold (£{intent_pence / 100.0:.2f})."
            return None, "", "Could not release Stripe authorisation hold."
        keep_pence = max(0, intent_pence - refund_pence)
        cap = stripe_capture_hold(intent_id, amount_gbp=keep_pence / 100.0)
        if cap.get("success"):
            return (
                "PARTIALLY_REFUNDED",
                intent_id,
                f"Captured reduced Stripe amount £{keep_pence / 100.0:.2f} (£{refund_pence / 100.0:.2f} released back to card).",
            )
        return None, "", f"Stripe reduced capture failed: {cap.get('error', 'Check Stripe dashboard.')}"
    return None, "", f"Stripe payment status '{status}' cannot be refunded automatically."


def stripe_create_checkout_session(amount_gbp, booking_ref, customer_email, customer_name, description):
    """Creates a Stripe Checkout Session link to email or WhatsApp directly to a client."""
    data = {
        "mode": "payment",
        "success_url": f"https://gachauffeurs.co.uk/confirm-booking/?code={booking_ref}&session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": "https://gachauffeurs.co.uk/book/",
        "customer_email": customer_email or "",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "gbp",
        "line_items[0][price_data][unit_amount]": str(int(round(amount_gbp * 100))),
        "line_items[0][price_data][product_data][name]": f"GA Chauffeur Services Booking {booking_ref}",
        "line_items[0][price_data][product_data][description]": description or "Executive Chauffeur Travel"
    }
    res = stripe_api_request("checkout/sessions", method="POST", data=data)
    if "error" in res:
        return res
    return {
        "success": True,
        "session_id": res.get("id"),
        "url": res.get("url")
    }

def invoice_payment_signature(invoice_id):
    secret = os.environ.get("QUOTE_SIGNING_SECRET") or get_auth_token()
    return hmac.new(secret.encode(), f"invoice:{invoice_id}".encode(), hashlib.sha256).hexdigest()


def invoice_card_url(invoice):
    if invoice.get("archived_at") or not STRIPE_SECRET_KEY.startswith(("sk_live_", "rk_live_")) or not invoice["balance_pence"]:
        return ""
    invoice_id = invoice["id"]
    return f"https://dispatch.gachauffeurs.co.uk/invoice-pay?invoice={invoice_id}&key={invoice_payment_signature(invoice_id)}"


def settle_invoice_checkout(conn, invoice_id, *, expire=False):
    row = conn.execute("SELECT checkout_session, checkout_pence FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    session_id = row["checkout_session"] if row else None
    if not session_id:
        return None
    path = "checkout/sessions/" + urllib.parse.quote(session_id, safe="")
    session = stripe_api_request(path, method="GET")
    if session.get("error"):
        raise ValueError("Stripe payment status could not be verified. Try again before changing the balance.")
    if session.get("payment_status") == "paid":
        if (session.get("currency") != "gbp" or session.get("amount_total") != row["checkout_pence"]
                or session.get("metadata", {}).get("invoice_id") != str(invoice_id)):
            raise ValueError("Stripe returned a payment requiring review.")
        dispatch_invoices.record_payment(conn, invoice_id, "payment", row["checkout_pence"],
                                         "Stripe card payment", "stripe:" + session_id)
    elif session.get("status") == "open" and expire:
        expired = stripe_api_request(path + "/expire", method="POST", data={})
        if expired.get("status") != "expired":
            raise ValueError("An active Stripe Checkout is still open. Review it before changing the balance.")
    elif session.get("status") == "open":
        return session
    elif session.get("status") != "expired":
        raise ValueError("This Stripe payment is being processed. Try again shortly.")
    conn.execute("UPDATE invoices SET checkout_session=NULL, checkout_pence=NULL WHERE id=?", (invoice_id,))
    return None


# Private Dispatch Console Authentication
DISPATCH_ADMIN_USER = os.environ.get("DISPATCH_ADMIN_USER", "admin")
DISPATCH_ADMIN_PASS = os.environ.get("DISPATCH_ADMIN_PASS", "")
DISPATCH_USERS = os.environ.get("DISPATCH_USERS", "")

def get_auth_token():
    return hashlib.sha256(f"{DISPATCH_ADMIN_USER}:{DISPATCH_ADMIN_PASS}".encode("utf-8")).hexdigest()


def hash_user_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt.encode("utf-8"), 120000).hex()
    return f"{salt}${dk}"


def verify_user_password(password, stored_hash):
    if not stored_hash or "$" not in stored_hash:
        return False
    salt, expected = stored_hash.split("$", 1)
    actual = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt.encode("utf-8"), 120000).hex()
    return secrets.compare_digest(actual, expected)


def authenticate_user(username, password):
    username = str(username or "").strip()
    password = str(password or "")
    if DISPATCH_ADMIN_PASS and username == DISPATCH_ADMIN_USER and secrets.compare_digest(password, DISPATCH_ADMIN_PASS):
        return {
            "id": 0, "username": DISPATCH_ADMIN_USER, "display_name": "Admin",
            "role": "admin",
        }
    if DISPATCH_USERS:
        for entry in DISPATCH_USERS.split(","):
            if ":" in entry:
                u, p = entry.strip().split(":", 1)
                if p and username == u and secrets.compare_digest(password, p):
                    return {
                        "id": 0, "username": u, "display_name": u,
                        "role": "admin",
                    }
    try:
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM dispatch_users WHERE lower(username)=lower(?) AND active=1 AND deleted_at IS NULL",
                (username,),
            ).fetchone()
            if row and verify_user_password(password, row["password_hash"]):
                return {
                    "id": row["id"], "username": row["username"],
                    "display_name": row["display_name"], "role": row["role"] or "staff",
                }
    except Exception:
        pass
    return None


def check_credentials(username, password):
    return authenticate_user(username, password) is not None


def security_identity(username):
    if DISPATCH_ADMIN_PASS and username == DISPATCH_ADMIN_USER:
        password_version = hashlib.sha256(DISPATCH_ADMIN_PASS.encode()).hexdigest()
        return dict(id=0, username=username, display_name="Admin", role="admin",
                    version=dispatch_security.credential_version(password_version, username))
    for entry in DISPATCH_USERS.split(","):
        if ":" in entry:
            name, password = entry.strip().split(":", 1)
            if password and name == username:
                return dict(id=0, username=name, display_name=name, role="admin",
                            version=dispatch_security.credential_version(hashlib.sha256(password.encode()).hexdigest(), name))
    with db.get_connection() as conn:
        row = conn.execute("SELECT * FROM dispatch_users WHERE username=? AND active=1 AND deleted_at IS NULL", (username,)).fetchone()
    if not row:
        return None
    return dict(id=row["id"], username=row["username"], display_name=row["display_name"], role=row["role"] or "staff",
                version=dispatch_security.credential_version(hashlib.sha256(row["password_hash"].encode()).hexdigest(), row["username"]))


def resolve_auth_user(headers, query=None):
    return dispatch_security.session(headers, security_identity, getattr(_security_context, "ip", ""))


_security_context = threading.local()

def check_auth(headers, query=None):
    return resolve_auth_user(headers, query) is not None


def is_admin_request(headers, query=None):
    user = resolve_auth_user(headers, query)
    if user:
        return user.get("role") == "admin"
    # Support unit tests that patch check_auth to return True without headers
    return bool(check_auth(headers, query))


def record_user_audit(conn, user, action, target_type="", target_ref="", details=""):
    try:
        u = user or {"id": 0, "username": DISPATCH_ADMIN_USER, "display_name": "Admin", "role": "admin"}
        conn.execute(
            """INSERT INTO user_audit_logs(user_id, username, display_name, role, action, target_type, target_ref, details, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                u.get("id"),
                str(u.get("username") or "admin")[:120],
                str(u.get("display_name") or u.get("username") or "Admin")[:120],
                str(u.get("role") or "staff")[:30],
                str(action or "")[:80],
                str(target_type or "")[:60],
                str(target_ref or "")[:120],
                str(details or "")[:1000],
                datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    except Exception:
        pass


def haversine_miles(lat1, lng1, lat2, lng2):
    try:
        lat1, lng1, lat2, lng2 = float(lat1), float(lng1), float(lat2), float(lng2)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat1) and math.isfinite(lng1) and math.isfinite(lat2) and math.isfinite(lng2)):
        return None
    r = 3958.8
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    return round(2 * r * math.asin(min(1.0, math.sqrt(a))), 2)


LIVE_ETA_CACHE = {}
LIVE_ETA_LOCK = threading.Lock()


def get_google_live_traffic_eta(chauffeur_id, booking_id, target_kind, origin_lat, origin_lng, dest_lat, dest_lng):
    """Fetch exact Google Maps live-traffic (eta_minutes, road_miles, source), cached 60s per moving vehicle."""
    now_t = time.time()
    cache_key = (str(chauffeur_id or ""), str(booking_id or ""), str(target_kind or ""))
    with LIVE_ETA_LOCK:
        entry = LIVE_ETA_CACHE.get(cache_key)
        if entry:
            age = now_t - entry["ts"]
            moved = haversine_miles(origin_lat, origin_lng, entry["olat"], entry["olng"]) or 0.0
            if age < 60.0 and moved < 0.45:
                return entry["minutes"], entry["miles"], entry["source"]

    api_key = os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip()
    mins, miles, source = None, None, "distance_estimate"
    if api_key:
        try:
            g_mins, g_miles = quote_service.zone.traffic_route_metrics(
                (origin_lat, origin_lng), (dest_lat, dest_lng), api_key
            )
            if g_mins is not None and g_mins >= 0:
                mins = max(1, int(round(g_mins)))
                miles = round(g_miles, 1) if g_miles is not None else None
                source = "google_live_traffic"
        except Exception:
            pass

    if mins is None:
        crow_mi = haversine_miles(origin_lat, origin_lng, dest_lat, dest_lng)
        if crow_mi is not None:
            miles = round(crow_mi * 1.32, 1)
            mins = max(1, int(round(miles * 3.4)))  # conservative London fallback when API unavailable

    if mins is not None:
        with LIVE_ETA_LOCK:
            LIVE_ETA_CACHE[cache_key] = {
                "ts": now_t, "olat": origin_lat, "olng": origin_lng,
                "minutes": mins, "miles": miles, "source": source,
            }
            if len(LIVE_ETA_CACHE) > 200:
                oldest = sorted(LIVE_ETA_CACHE.items(), key=lambda kv: kv[1]["ts"])[:50]
                for k, _ in oldest:
                    LIVE_ETA_CACHE.pop(k, None)
    return mins, miles, source


def compute_live_locations(conn, now_london=None):
    if now_london is None:
        now_london = datetime.now(ZoneInfo("Europe/London")).replace(tzinfo=None)
    rows = conn.execute("""
        SELECT c.id, c.name, c.call_sign, COALESCE(b.vehicle_class, c.vehicle_class) AS vehicle_class, l.latitude, l.longitude, l.accuracy, l.heading,
               COALESCE(l.updated_at >= ?, 0) AS location_live, l.updated_at, b.status AS job_status,
               CASE WHEN b.status IN ('EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF') THEN b.id END AS journey_id,
               b.confirmation_code AS journey_reference, b.updated_at AS journey_revision,
               b.customer_name, b.pickup_datetime, b.pickup_address, b.dropoff_address,
               b.pickup_lat, b.pickup_lng, b.dropoff_lat, b.dropoff_lng
        FROM chauffeurs c
        LEFT JOIN bookings b ON b.id = (
            SELECT id FROM bookings
            WHERE chauffeur_id = c.id AND status IN ('ASSIGNED', 'ACCEPTED', 'EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF')
            ORDER BY CASE status
                WHEN 'ON_BOARD' THEN 0 WHEN 'NEXT_STOP' THEN 0
                WHEN 'ARRIVED' THEN 1 WHEN 'EN_ROUTE' THEN 2 WHEN 'DROPPED_OFF' THEN 2 ELSE 3 END,
                updated_at DESC, id DESC LIMIT 1
        )
        LEFT JOIN chauffeur_live_locations l ON l.chauffeur_id = c.id
          AND (l.booking_id = b.id OR (l.booking_id IS NULL AND l.updated_at >= ?))
        WHERE c.archived_at IS NULL
          AND (l.chauffeur_id IS NOT NULL OR b.status IN ('EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF'))
        ORDER BY c.name
    """, (time.time() - 45, time.time() - 300)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["distance_to_pickup_mi"] = None
        item["eta_minutes_to_pickup"] = None
        item["eta_minutes"] = None
        item["eta_distance_mi"] = None
        item["eta_arrival_time"] = None
        item["eta_target"] = None
        item["delay_minutes"] = 0
        item["eta_source"] = "distance_estimate"
        status = item.get("job_status")
        if item.get("location_live") and item.get("latitude") is not None and item.get("longitude") is not None:
            target_kind, t_lat, t_lng = None, None, None
            if status in ("ASSIGNED", "ACCEPTED", "EN_ROUTE") and item.get("pickup_lat") is not None and item.get("pickup_lng") is not None:
                target_kind, t_lat, t_lng = "pickup", item["pickup_lat"], item["pickup_lng"]
            elif status in ("ARRIVED", "ON_BOARD", "NEXT_STOP") and item.get("dropoff_lat") is not None and item.get("dropoff_lng") is not None:
                target_kind, t_lat, t_lng = "destination", item["dropoff_lat"], item["dropoff_lng"]
            if target_kind:
                eta_min, road_mi, src = get_google_live_traffic_eta(
                    item["id"], item.get("journey_id"), target_kind,
                    item["latitude"], item["longitude"], t_lat, t_lng,
                )
                if eta_min is not None:
                    item["eta_minutes"] = eta_min
                    item["eta_distance_mi"] = road_mi
                    item["eta_target"] = target_kind
                    item["eta_source"] = src
                    item["eta_arrival_time"] = (now_london + timedelta(minutes=eta_min)).strftime("%H:%M")
                    if target_kind == "pickup":
                        item["distance_to_pickup_mi"] = road_mi
                        item["eta_minutes_to_pickup"] = eta_min
        out.append(item)
    return out

POSTCODE_CACHE = {}

DEFAULT_CORPORATE_EMAILS = {
    "makiko.thomas@suntory.com",
    "garaqishvili@gmail.com",
}

DEFAULT_CORPORATE_PROFILES = {
    "makiko.thomas@suntory.com": ("Suntory Europe Limited", "Makiko Thomas"),
    "garaqishvili@gmail.com": ("GA Chauffeurs Corporate", "Giorgi Araqishvili"),
}

def _env_corporate_emails():
    emails = set()
    extra = os.environ.get("CORPORATE_ACCOUNT_EMAILS", "")
    for item in extra.split(","):
        cleaned = item.strip().lower()
        if cleaned and "@" in cleaned:
            emails.add(cleaned)
    return emails

def list_corporate_accounts(conn=None):
    own_conn = conn is None
    if own_conn:
        conn = db.get_connection()
    try:
        try:
            rows = conn.execute(
                "SELECT id, company_name, contact_name, email, active, created_at, updated_at "
                "FROM corporate_accounts ORDER BY lower(company_name), id"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []

        by_email = {}
        disabled = set()
        for row in rows:
            item = dict(row)
            em = (item.get("email") or "").strip().lower()
            if not em:
                continue
            if not item.get("active", 1):
                disabled.add(em)
                continue
            by_email[em] = {
                "id": item["id"],
                "company_name": item["company_name"],
                "contact_name": item.get("contact_name") or "",
                "email": em,
                "source": "dispatch",
                "created_at": item.get("created_at") or "",
                "updated_at": item.get("updated_at") or "",
            }

        for em in sorted(DEFAULT_CORPORATE_EMAILS | _env_corporate_emails()):
            if em in by_email or em in disabled:
                continue
            comp, contact = DEFAULT_CORPORATE_PROFILES.get(em, (em.split("@")[0].title(), ""))
            by_email[em] = {
                "id": None,
                "company_name": comp,
                "contact_name": contact,
                "email": em,
                "source": "default" if em in DEFAULT_CORPORATE_EMAILS else "env",
                "created_at": "",
                "updated_at": "",
            }

        counts = {}
        try:
            for brow in conn.execute("""
                SELECT lower(trim(customer_email)) AS em,
                       COUNT(*) AS total_bookings,
                       SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) AS completed_bookings,
                       SUM(CASE WHEN status = 'COMPLETED' AND COALESCE(payment_status, '') != 'PAID' THEN 1 ELSE 0 END) AS ready_to_invoice,
                       MAX(pickup_datetime) AS latest_pickup
                FROM bookings
                WHERE status NOT IN ('DELETED', 'CANCELLED') AND trim(COALESCE(customer_email, '')) != ''
                GROUP BY lower(trim(customer_email))
            """).fetchall():
                counts[brow["em"]] = dict(brow)
        except sqlite3.OperationalError:
            pass

        accounts = []
        for em, acct in by_email.items():
            stats = counts.get(em, {})
            accounts.append({
                **acct,
                "total_bookings": int(stats.get("total_bookings") or 0),
                "completed_bookings": int(stats.get("completed_bookings") or 0),
                "ready_to_invoice": int(stats.get("ready_to_invoice") or 0),
                "latest_pickup": stats.get("latest_pickup") or "",
            })
        accounts.sort(key=lambda a: (a["company_name"].lower(), a["email"]))
        return accounts
    finally:
        if own_conn:
            conn.close()

def get_corporate_account_by_email(email, conn=None):
    cleaned = str(email or "").strip().lower()
    if not cleaned or "@" not in cleaned:
        return None
    for acct in list_corporate_accounts(conn):
        if acct["email"] == cleaned:
            return acct
    return None

def get_corporate_account_emails(conn=None):
    return {acct["email"] for acct in list_corporate_accounts(conn)}

def is_corporate_account_email(email, conn=None):
    return get_corporate_account_by_email(email, conn) is not None

def save_corporate_account(conn, company_name, contact_name, email, account_id=None):
    company = str(company_name or "").strip()
    contact = str(contact_name or "").strip()
    cleaned_email = str(email or "").strip().lower()
    if not company or len(company) > 160:
        raise ValueError("Enter a valid company name (up to 160 characters).")
    if len(contact) > 160:
        raise ValueError("Contact name must be 160 characters or fewer.")
    if not cleaned_email or len(cleaned_email) > 254 or not dispatch_invoices.EMAIL.fullmatch(cleaned_email):
        raise ValueError("Enter a valid email address.")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if account_id:
        conflict = conn.execute(
            "SELECT id FROM corporate_accounts WHERE lower(email)=lower(?) AND id != ?",
            (cleaned_email, int(account_id))
        ).fetchone()
        if conflict:
            raise ValueError("Another corporate account already uses that email address.")
        res = conn.execute(
            "UPDATE corporate_accounts SET company_name=?, contact_name=?, email=?, active=1, updated_at=? WHERE id=?",
            (company, contact, cleaned_email, now_str, int(account_id))
        )
        if not res.rowcount:
            raise ValueError("Corporate account not found.")
        saved_id = int(account_id)
    else:
        conn.execute(
            """INSERT INTO corporate_accounts (company_name, contact_name, email, active, created_at, updated_at)
               VALUES (?, ?, ?, 1, ?, ?)
               ON CONFLICT(email) DO UPDATE SET
                   company_name=excluded.company_name,
                   contact_name=excluded.contact_name,
                   active=1,
                   updated_at=excluded.updated_at""",
            (company, contact, cleaned_email, now_str, now_str)
        )
        saved_id = conn.execute(
            "SELECT id FROM corporate_accounts WHERE lower(email)=lower(?)", (cleaned_email,)
        ).fetchone()["id"]

    existing_client = conn.execute(
        "SELECT id FROM invoice_clients WHERE lower(email)=lower(?) AND archived_at IS NULL ORDER BY id LIMIT 1",
        (cleaned_email,)
    ).fetchone()
    if not existing_client:
        conn.execute("INSERT INTO invoice_clients(name, email) VALUES (?, ?)", (company, cleaned_email))

    row = conn.execute(
        "SELECT id, company_name, contact_name, email, active, created_at, updated_at FROM corporate_accounts WHERE id=?",
        (saved_id,)
    ).fetchone()
    return dict(row)

def delete_corporate_account(conn, account_id=None, email=None):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cleaned_email = str(email or "").strip().lower()
    if account_id:
        row = conn.execute("SELECT id, email FROM corporate_accounts WHERE id=?", (int(account_id),)).fetchone()
        if not row:
            raise ValueError("Corporate account not found.")
        cleaned_email = (row["email"] or "").strip().lower()
        if cleaned_email in DEFAULT_CORPORATE_EMAILS or cleaned_email in _env_corporate_emails():
            conn.execute("UPDATE corporate_accounts SET active=0, updated_at=? WHERE id=?", (now_str, int(account_id)))
        else:
            conn.execute("DELETE FROM corporate_accounts WHERE id=?", (int(account_id),))
        return cleaned_email
    if cleaned_email:
        row = conn.execute("SELECT id FROM corporate_accounts WHERE lower(email)=lower(?)", (cleaned_email,)).fetchone()
        if row:
            if cleaned_email in DEFAULT_CORPORATE_EMAILS or cleaned_email in _env_corporate_emails():
                conn.execute("UPDATE corporate_accounts SET active=0, updated_at=? WHERE id=?", (now_str, row["id"]))
            else:
                conn.execute("DELETE FROM corporate_accounts WHERE id=?", (row["id"],))
        elif cleaned_email in DEFAULT_CORPORATE_EMAILS or cleaned_email in _env_corporate_emails():
            comp, contact = DEFAULT_CORPORATE_PROFILES.get(cleaned_email, (cleaned_email, ""))
            conn.execute(
                "INSERT INTO corporate_accounts (company_name, contact_name, email, active, created_at, updated_at) VALUES (?, ?, ?, 0, ?, ?)",
                (comp, contact, cleaned_email, now_str, now_str)
            )
        else:
            raise ValueError("Corporate account not found.")
        return cleaned_email
    raise ValueError("Specify a corporate account to remove.")

GOOGLE_PLACES_BROWSER_KEY = os.environ.get("GOOGLE_PLACES_BROWSER_KEY", "AIzaSyDNHZ7EWxRbvZVpuzAMJzfnKL4n4EPr9Xo").strip()

PUBLIC_PATHS = {
    "/api/flight-webhook",
    "/api/route-quote",
    "/invoices-app.webmanifest",
    "/invoices-app-sw.js",
    "/invoices-icon-180.png",
    "/invoices-icon-192.png",
    "/invoices-icon-512.png",
    "/api/forms-config",
    "/api/postcode",
    "/api/enquiry",
    "/api/public/booking-enquiry",
    "/embed-booking-widget.js",
    "/api/stripe-config",
    "/api/corporate-check",
    "/api/place-details",
    "/api/quote",
    "/api/suggestions",
    "/api/lookup-postcode",
    "/manage-booking",
    "/api/public/booking",
    "/api/public/booking-amend",
    "/driver",
    "/driver/",
    "/driver.html",
    "/driver-manifest.json",
    "/driver-icon-180.png",
    "/api/driver/me",
    "/api/driver/job-vehicle",
    "/api/driver/login",
    "/api/driver/action",
    "/api/driver/status",
    "/api/driver/message",
    "/api/driver/messages/delete",
    "/api/driver/respond-amendment",
    "/api/driver/parking",
    "/favicon.ico",
    "/manifest.json",
    "/sw.js",
    "/icon-192.png",
    "/icon-512.png"
}

def is_public_request(method, path):
    if method == "OPTIONS":
        return True
    clean_path = path.split("?")[0].rstrip("/") or "/"
    if clean_path in (
        "/api/stripe-config",
        "/api/corporate-check",
        "/api/place-details",
        "/embed-booking-widget.js",
        "/api/quote",
        "/api/suggestions",
        "/api/lookup-postcode",
        "/manage-booking",
        "/api/public/booking",
        "/api/public/booking-amend",
        "/driver",
        "/driver.html",
        "/driver-manifest.json",
        "/api/driver/me",
        "/api/driver/login",
        "/api/driver/action",
        "/api/driver/status",
        "/api/driver/message",
        "/api/driver/parking",
        "/favicon.ico",
        "/manifest.json",
        "/sw.js",
        "/icon-192.png",
        "/icon-512.png"
    ):
        return True
    if clean_path in PUBLIC_PATHS or path in PUBLIC_PATHS or path.startswith("/static/embed"):
        return True
    if method == "POST" and clean_path in (
        "/api/bookings",
        "/api/login",
        "/api/public/booking-amend",
        "/api/public/customer-chat",
        "/api/public/booking-enquiry",
        "/api/driver/login",
        "/api/driver/action",
        "/api/driver/status",
        "/api/driver/message",
        "/api/driver/messages/delete",
        "/api/driver/respond-amendment",
        "/api/driver/parking"
    ):
        return True
    if path.startswith("/api/track/") or path.startswith("/api/email-track/") or path.startswith("/api/driver/attachment/"):
        return True
    if method == "POST" and clean_path == "/api/webhooks/resend":
        return True
    return False

LOGIN_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>Private Dispatch Portal | GA Chauffeurs</title>
  <link rel="apple-touch-icon" sizes="180x180" href="/chauffeur-touch-v2.png">
  <link rel="icon" type="image/png" href="/chauffeur-touch-v2.png">
  <link rel="manifest" href="/manifest.json?v=dispatch-icon-2">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="theme-color" content="#121715">
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 40 40'%3E%3Crect width='40' height='40' fill='%23171f1b'/%3E%3Ctext x='4' y='28' fill='%23c9b894' font-family='Georgia' font-size='23'%3EGA%3C/text%3E%3C/svg%3E">

  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: #121715;
      color: #edf0ea;
      font-family: -apple-system, BlinkMacSystemFont, 'DM Sans', sans-serif;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: calc(28px + env(safe-area-inset-top, 20px)) 18px calc(24px + env(safe-area-inset-bottom, 20px));
    }
    .login-card {
      background: #171f1b;
      border: 1px solid #2e3b33;
      border-radius: 8px;
      padding: 36px 28px;
      max-width: 440px;
      width: 100%;
      box-shadow: 0 25px 60px rgba(0,0,0,0.6);
      text-align: center;
    }
    .brand-monogram {
      font-family: Georgia, serif;
      font-size: 40px;
      letter-spacing: -4px;
      color: #c9b894;
      line-height: 1;
    }
    .brand-title {
      font-size: 11px;
      letter-spacing: .2em;
      text-transform: uppercase;
      color: #d0d8d1;
      border-left: 1px solid #3e4e44;
      padding-left: 12px;
      margin-left: 12px;
      line-height: 1.4;
      text-align: left;
      display: inline-block;
      vertical-align: middle;
    }
    .eyebrow {
      display: block;
      margin-top: 20px;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: .2em;
      color: #c9b894;
      font-weight: 600;
    }
    h1 {
      font-family: Georgia, serif;
      font-weight: normal;
      font-size: 24px;
      color: #ffffff;
      margin: 8px 0 10px;
    }
    .subtitle {
      font-size: 13px;
      color: #8c9891;
      margin: 0 0 22px;
      line-height: 1.5;
    }
    .form-group {
      text-align: left;
      margin-bottom: 16px;
    }
    label {
      display: block;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: .12em;
      color: #c9b894;
      margin-bottom: 6px;
      font-weight: 600;
    }
    input[type="text"], input[type="password"] {
      width: 100%;
      background: #121715;
      border: 1px solid #2e3b33;
      border-radius: 4px;
      padding: 12px 14px;
      color: #fff;
      font-size: 15px;
      font-family: inherit;
    }
    input:focus {
      outline: none;
      border-color: #c9b894;
    }
    .remember-row {
      display: flex;
      align-items: center;
      gap: 8px;
      text-align: left;
      font-size: 13px;
      color: #d0d8d1;
      margin: 4px 0 16px;
      cursor: pointer;
    }
    .remember-row input {
      width: 17px;
      height: 17px;
      accent-color: #c9b894;
    }
    .btn-submit {
      width: 100%;
      background: #c9b894;
      color: #171f1b;
      font-weight: 700;
      font-size: 14px;
      padding: 14px;
      border: none;
      border-radius: 4px;
      cursor: pointer;
      margin-top: 4px;
      letter-spacing: .05em;
      transition: background 0.2s;
    }
    .btn-submit:hover {
      background: #dfd0af;
    }
    .error-msg {
      display: none;
      background: rgba(239, 68, 68, 0.15);
      border: 1px solid rgba(239, 68, 68, 0.4);
      color: #fca5a5;
      padding: 10px 14px;
      border-radius: 4px;
      font-size: 13px;
      margin-bottom: 16px;
    }
    .footer-note {
      margin-top: 22px;
      font-size: 11px;
      color: #637169;
      border-top: 1px solid #2e3b33;
      padding-top: 14px;
    }
  </style>
</head>
<body>
  <div class="login-card">
    <div style="display: inline-flex; align-items: center; justify-content: center;">
      <span class="brand-monogram">GA</span>
      <span class="brand-title">Chauffeur<br>Services</span>
    </div>
    <span class="eyebrow">Private Operations</span>
    <h1>Dispatch Console</h1>
    <p class="subtitle">Sign in with your password and authenticator code. Remembered sessions stay signed in across mobile &amp; Wi-Fi networks for up to 90 days.</p>

    <div id="login-error" class="error-msg">The username, password or authenticator code was not accepted. Please try again.</div>

    <form id="login-form" method="POST" action="/api/login" autocomplete="on">
      <div class="form-group">
        <label for="username">Username</label>
        <input type="text" id="username" name="username" required autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" placeholder="admin">
      </div>
      <div class="form-group">
        <label for="password">Password</label>
        <input type="password" id="password" name="password" required autocomplete="current-password" placeholder="••••••••">
      </div>
      <label class="remember-row">
        <input type="checkbox" id="remember-me" name="remember" value="1" checked>
        <span>Keep me signed in on this device (save login in Mac Keychain)</span>
      </label>
      <label for="otp">Authenticator code</label><input type="text" id="otp" name="otp" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" required><button type="submit" class="btn-submit" id="btn-login">Sign in</button>
    </form>
    <div class="footer-note">
      gachauffeurs.co.uk • 1 Glebe Road, Stanmore • +44 7886 622082
    </div>
  </div>

<script>
try { ['ga_dispatch_saved_pass', 'ga_dispatch_saved_token', 'ga_dispatch_saved_user'].forEach(k => localStorage.removeItem(k)); } catch (_) {}
if (new URLSearchParams(location.search).has('error')) document.getElementById('login-error').style.display = 'block';
(function() {
  var kc = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.dispatchKeychain;
  if (!kc) return;
  window.onMacKeychainCredentials = function(creds) {
    if (!creds) return;
    var u = document.getElementById('username');
    var p = document.getElementById('password');
    if (u && !u.value && creds.username) u.value = creds.username;
    if (p && !p.value && creds.password) p.value = creds.password;
    var otp = document.getElementById('otp');
    if (otp && u && u.value && p && p.value) otp.focus();
  };
  try { kc.postMessage({ action: 'load' }); } catch (_) {}
  var lf = document.getElementById('login-form');
  if (lf) {
    lf.addEventListener('submit', function() {
      var rem = document.getElementById('remember-me');
      var u = document.getElementById('username');
      var p = document.getElementById('password');
      try {
        if (rem && rem.checked && u && p && u.value && p.value) {
          kc.postMessage({ action: 'save', username: u.value.trim(), password: p.value });
        } else if (rem && !rem.checked) {
          kc.postMessage({ action: 'clear' });
        }
      } catch (_) {}
    });
  }
})();
</script>
</body>
</html>
"""

# VEHICLE FLEET SPECIFICATIONS & PUBLISHED RATES FROM GACHAUFFEURS.CO.UK
VEHICLE_CONFIGS = {
    "mercedes_s_class": {
        "name": "Mercedes-Benz S-Class",
        "description": "Executive Saloon • Pure Elegance",
        "image_url": "https://gachauffeurs.co.uk/assets/fleet/sclass-front.png",
        "passengers": 3,
        "large_cases": 1,
        "medium_cases": 0,
        "hand_luggage": 1,
        "hourly_rate": 85.0,
        "min_hours": 4,
        "heathrow_rate": 165.0,        # Heathrow & London City Airport to Central London
        "outer_airports_rate": 305.0,  # Gatwick, Luton, Stansted, Farnborough, Biggin Hill
        "ten_hour_rate": 850.0,
        "twelve_hour_rate": 960.0,
        "excess_mile_rate": 3.00,
        "min_fare": 165.0
    },
    "mercedes_v_class": {
        "name": "Mercedes-Benz V-Class",
        "description": "Luxury MPV • 6-Passenger Luxury Cabin",
        "image_url": "https://gachauffeurs.co.uk/assets/fleet/v-black-white-0.png",
        "passengers": 6,
        "large_cases": 6,
        "medium_cases": 6,
        "hand_luggage": 6,
        "hourly_rate": 95.0,
        "min_hours": 4,
        "heathrow_rate": 175.0,        # Heathrow & London City Airport to Central London
        "outer_airports_rate": 315.0,  # Gatwick, Luton, Stansted, Farnborough, Biggin Hill
        "ten_hour_rate": 900.0,
        "twelve_hour_rate": 1080.0,
        "excess_mile_rate": 3.00,
        "min_fare": 175.0
    },
    "range_rover_autobiography": {
        "name": "Range Rover Autobiography LWB",
        "description": "Prestige Long Wheelbase Luxury 4x4",
        "image_url": "https://gachauffeurs.co.uk/assets/fleet/range-rover-front.png",
        "passengers": 4,
        "large_cases": 3,
        "medium_cases": 2,
        "hand_luggage": 3,
        "hourly_rate": 115.0,
        "min_hours": 4,
        "heathrow_rate": 225.0,        # Heathrow & London City Airport to Central London
        "outer_airports_rate": 405.0,  # Gatwick, Luton, Stansted, Farnborough, Biggin Hill
        "ten_hour_rate": 1150.0,
        "twelve_hour_rate": 1380.0,
        "excess_mile_rate": 3.00,
        "min_fare": 225.0
    }
}

# UK AIRPORT TERMINALS & PRESTIGE LOCATIONS FOR INSTANT AUTOCOMPLETE
UK_AUTOCOMPLETE_DATABASE = [
    # Heathrow Terminals & VIP Suites (LHR, T5, etc.)
    {"title": "Heathrow Airport (LHR) Terminal 5", "subtitle": "Wallis Road, Longford, Hounslow TW6 2GA", "category": "airport", "code": "LHR T5"},
    {"title": "Heathrow Airport (LHR) Terminal 5 - Windsor Suite VIP", "subtitle": "Wallis Road, Longford, Hounslow TW6 2GA", "category": "airport", "code": "LHR T5 VIP"},
    {"title": "Heathrow Airport (LHR) Terminal 2", "subtitle": "The Queen's Terminal, Inner Ring West, Hounslow TW6 1EW", "category": "airport", "code": "LHR T2"},
    {"title": "Heathrow Airport (LHR) Terminal 3", "subtitle": "Camlet Way, Longford, Hounslow TW6 1QG", "category": "airport", "code": "LHR T3"},
    {"title": "Heathrow Airport (LHR) Terminal 4", "subtitle": "Stratford Road, Hounslow TW6 3XA", "category": "airport", "code": "LHR T4"},

    # Gatwick Terminals (LGW)
    {"title": "Gatwick Airport (LGW) South Terminal", "subtitle": "Perimeter Road East, Horley, Gatwick RH6 0NP", "category": "airport", "code": "LGW"},
    {"title": "Gatwick Airport (LGW) North Terminal", "subtitle": "Longbridge Way, Horley, Gatwick RH6 0PJ", "category": "airport", "code": "LGW"},

    # London City Airport (LCY)
    {"title": "London City Airport (LCY)", "subtitle": "Royal Docks, Hartmann Road, London E16 2PX", "category": "airport", "code": "LCY"},
    {"title": "London City Airport (LCY) Private Jet Centre", "subtitle": "Hartmann Road, London E16 2PX", "category": "airport", "code": "LCY"},

    # Farnborough Airport (FAB)
    {"title": "Farnborough Airport (FAB)", "subtitle": "Business Aviation Centre, Farnborough GU14 6XA", "category": "airport", "code": "FAB"},

    # London Luton Airport (LTN)
    {"title": "London Luton Airport (LTN)", "subtitle": "Airport Way, Luton LU2 9LY", "category": "airport", "code": "LTN"},
    {"title": "London Luton Airport (LTN) Signature Aviation", "subtitle": "Frank Lester Way, Luton LU2 9NW", "category": "airport", "code": "LTN"},
    {"title": "London Luton Airport (LTN) Harrods Aviation", "subtitle": "Percival Way, Luton LU2 9PA", "category": "airport", "code": "LTN"},

    # London Stansted Airport (STN)
    {"title": "London Stansted Airport (STN)", "subtitle": "Bassingbourn Road, Stansted CM24 1QW", "category": "airport", "code": "STN"},
    {"title": "London Stansted Airport (STN) Inflite Jet Centre", "subtitle": "Hangar 8, Stansted CM24 1RY", "category": "airport", "code": "STN"},

    # London Biggin Hill Airport (BQH)
    {"title": "London Biggin Hill Airport (BQH)", "subtitle": "Main Road, Biggin Hill TN16 3BN", "category": "airport", "code": "BQH"},

    # RAF Northolt (NHT)
    {"title": "RAF Northolt (NHT)", "subtitle": "West End Road, Ruislip HA4 6NG", "category": "airport", "code": "NHT"},

    # Luxury London & Country Hotels & Landmarks
    {"title": "Claridge's Hotel", "subtitle": "Brook Street, Mayfair, London W1K 4HR", "category": "hotel", "code": "CLARIDGES"},
    {"title": "Coworth Park Hotel", "subtitle": "Blacknest Road, Ascot SL5 7SE", "category": "hotel", "code": "COWORTH"},
    {"title": "The Connaught", "subtitle": "Carlos Place, Mayfair, London W1K 2AL", "category": "hotel", "code": "CONNAUGHT"},
    {"title": "The Dorchester", "subtitle": "53 Park Lane, Mayfair, London W1K 1QA", "category": "hotel", "code": "DORCHESTER"},
    {"title": "The Ritz London", "subtitle": "150 Piccadilly, St. James's, London W1J 9BR", "category": "hotel", "code": "RITZ"},
    {"title": "The Savoy", "subtitle": "Strand, London WC2R 0EZ", "category": "hotel", "code": "SAVOY"},
    {"title": "The Berkeley", "subtitle": "Wilton Place, Knightsbridge, London SW1X 7RL", "category": "hotel", "code": "BERKELEY"},
    {"title": "Mandarin Oriental Hyde Park", "subtitle": "66 Knightsbridge, London SW1X 7LA", "category": "hotel", "code": "MANDARIN"},
    {"title": "Four Seasons Hotel London at Park Lane", "subtitle": "Hamilton Place, Park Lane, London W1J 7DR", "category": "hotel", "code": "FOUR SEASONS"},
    {"title": "The Peninsula London", "subtitle": "1 Grosvenor Place, London SW1X 7HJ", "category": "hotel", "code": "PENINSULA"},
    {"title": "Raffles London at The OWO", "subtitle": "Whitehall, London SW1A 2BX", "category": "hotel", "code": "RAFFLES OWO"},
    {"title": "Rosewood London", "subtitle": "252 High Holborn, London WC1V 7EN", "category": "hotel", "code": "ROSEWOOD"},
    {"title": "Harrods", "subtitle": "87-135 Brompton Rd, Knightsbridge, London SW1X 7XL", "category": "landmark", "code": "HARRODS"},
    {"title": "One Canada Square", "subtitle": "Canary Wharf, London E14 5AA", "category": "business", "code": "CANARY WHARF"},
    {"title": "Hyde Park Corner", "subtitle": " Piccadilly, Mayfair, London W1J 7NT", "category": "landmark", "code": "HYDE PARK CORNER"}
]

# Compatibility aliases
VEHICLE_ALIASES = {
    "first_class": "mercedes_s_class",
    "business_sedan": "mercedes_s_class",
    "luxury_van": "mercedes_v_class",
    "executive_suv": "range_rover_autobiography"
}

VEHICLE_MODEL_PATTERNS = (
    (r"\bv[ -]?class\b|\bv[ -]?(?:220|250|300)\b", "mercedes_v_class"),
    (r"\bs[ -]?class\b|\bs[ -]?(?:350|400|450|500|560|580|600|63|65)e?\b", "mercedes_s_class"),
    (r"\brange rover\b", "range_rover_autobiography"),
)


def vehicle_tier_key(value):
    key = str(value or "").casefold().strip()
    key = re.sub(r"[‐‑‒–—]", "-", key)
    if key in VEHICLE_CONFIGS:
        return key
    if key in VEHICLE_ALIASES:
        return VEHICLE_ALIASES[key]
    return next((tier for pattern, tier in VEHICLE_MODEL_PATTERNS if re.search(pattern, key)), None)


def normalize_vehicle_tier(tier_key):
    return vehicle_tier_key(tier_key) or "mercedes_s_class"


PRIVATE_AVIATION_LOCATION = re.compile(
    r"\b(?:harrods aviation|signature (?:aviation|flight support)|netjets|flexjet|"
    r"universal aviation|inflite|jetex|jet cent(?:re|er)|oxfordjet|"
    r"farnborough airport|biggin hill(?: airport| executive handling)|(?:raf )?northolt|"
    r"denham (?:aerodrome|airfield)|blackbushe airport|elstree aerodrome|fairoaks airport|wycombe air park)\b",
    re.IGNORECASE,
)


def is_private_aviation_location(address):
    return bool(PRIVATE_AVIATION_LOCATION.search(str(address or "")))


def detect_service_type(pickup="", dropoff="", requested_type=None):
    """
    Intelligently detects whether a journey is an Airport arrival, Airport departure,
    Hourly chauffeur service, or Point-to-point transfer.
    """
    if requested_type and "hourly" in str(requested_type).lower():
        return "Hourly chauffeur service"

    if str(requested_type).lower() == "private aviation" or any(map(is_private_aviation_location, (pickup, dropoff))):
        return "Private aviation"

    text = f"{pickup} {dropoff}".lower()
    airport_kws = [
        "heathrow", "lhr", "t5", "t2", "t3", "t4", "terminal 5", "terminal 2", "terminal 3", "terminal 4",
        "gatwick", "lgw", "city airport", "lcy", "london city", "luton", "ltn",
        "stansted", "stn", "farnborough", "fab", "biggin hill", "bqh", "northolt",
        "airport", "terminal", "fbo", "aerodrome"
    ]

    is_airport = any(kw in text for kw in airport_kws)
    if is_airport:
        p_text = str(pickup).lower()
        if any(kw in p_text for kw in airport_kws):
            return "Airport arrival"
        return "Airport departure"
    return "Point-to-point transfer"

def is_congestion_charge_zone(address=""):
    """
    Detects if an address or postcode is within the London Congestion Charge Zone:
    - Postcodes: EC1, EC2, EC3, EC4, WC1, WC2, W1, SW1, northern SE1, southern NW1
    - Landmarks/Districts: Mayfair, Soho, Westminster, Covent Garden, Fitzrovia, Marylebone,
      City of London, Bank, St Paul's, St James's, Belgravia, Victoria, Waterloo, Southwark,
      London Bridge, Bloomsbury, Strand, Holborn, Charing Cross, Piccadilly.
    """
    if not address:
        return False
    text = str(address).strip().lower()

    # Check postcodes
    cc_postcode_patterns = [
        r'\b(ec1[a-z]?|ec2[a-z]?|ec3[a-z]?|ec4[a-z]?)\b',
        r'\b(wc1[a-z]?|wc2[a-z]?)\b',
        r'\b(w1[a-z]?)\b',
        r'\b(sw1[a-z]?)\b',
        r'\b(se1\s*[0-9]?[a-z]{0,2})\b',
        r'\b(nw1\s*[0-9]?[a-z]{0,2})\b'
    ]
    for pattern in cc_postcode_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return True

    # Key central areas within the Congestion Charge zone
    cc_keywords = [
        "mayfair", "soho", "westminster", "covent garden", "fitzrovia",
        "marylebone", "city of london", "bank", "st paul", "st james",
        "belgravia", "knightsbridge", "victoria", "waterloo", "southwark",
        "london bridge", "borough", "bloomsbury", "strand", "holborn",
        "charing cross", "piccadilly", "albridge", "whitehall", "clerkenwell",
        "barbican", "farringdon", "aldgate", "moorgate", "bishopsgate",
        "cannon street", "blackfriars", "embankment", "temple", "pimlico"
    ]
    return any(kw in text for kw in cc_keywords)


def is_congestion_charge_coords(lat, lng):
    """Return True if GPS coordinates fall within Central London TfL Congestion Charge zone."""
    try:
        la, ln = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    return 51.490 <= la <= 51.531 and -0.160 <= ln <= -0.072


def _parse_dispatch_timestamp(value):
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def apply_dropoff_driving_hours_and_congestion(conn, booking, chauffeur_id, now_str, act_lat=None, act_lng=None):
    """Record actual driving hours on drop-off/completion, detect London Congestion Charge,
    preserve parking & other surcharges, and update the linked invoice automatically."""
    booking_id = booking["id"]
    cur = conn.cursor()
    # Avoid running twice if DROPPED_OFF already recorded final hours and COMPLETED follows immediately
    already = cur.execute(
        "SELECT 1 FROM action_logs WHERE booking_id = ? AND action = 'DROPPED_OFF_BILLING' LIMIT 1",
        (booking_id,),
    ).fetchone()
    if already and float(booking.get("fare_amount") or 0) > 0:
        dispatch_invoices.sync_booking_invoice(conn, booking, create_if_missing=True)
        return booking, None

    service_type = str(booking.get("service_type") or "")
    is_open_hours = service_type == "Open hours chauffeur service"
    is_hourly = is_open_hours or ("hourly" in service_type.lower()) or int(booking.get("hours_booked") or 0) > 0

    # 1. Measure actual driving duration from ON_BOARD (fallback ARRIVED / pickup_datetime) -> now_str
    start_row = cur.execute(
        """SELECT timestamp FROM action_logs
           WHERE booking_id = ? AND action IN ('ON_BOARD', 'ARRIVED')
           ORDER BY CASE WHEN action='ON_BOARD' THEN 0 ELSE 1 END, id ASC LIMIT 1""",
        (booking_id,),
    ).fetchone()
    start_dt = _parse_dispatch_timestamp(start_row["timestamp"]) if start_row else None
    if start_dt is None:
        start_dt = _parse_dispatch_timestamp(booking.get("pickup_datetime"))
    end_dt = _parse_dispatch_timestamp(now_str) or datetime.now()
    elapsed_mins = max(0.0, (end_dt - start_dt).total_seconds() / 60.0) if start_dt else 0.0

    # 2. Detect Congestion Charge (£18.00) from addresses, stops, drop-off GPS, or trip GPS breadcrumbs
    existing_cong = round(float(booking.get("congestion_charge") or 0.0), 2)
    congestion_detected = existing_cong > 0
    if not congestion_detected:
        addr_candidates = [booking.get("pickup_address"), booking.get("dropoff_address")] + list(journey_stops.load(booking.get("stops")))
        if any(is_congestion_charge_zone(a) for a in addr_candidates if a):
            congestion_detected = True
    if not congestion_detected and act_lat is not None and act_lng is not None:
        if is_congestion_charge_coords(act_lat, act_lng):
            congestion_detected = True
    if not congestion_detected:
        for pt in (
            (booking.get("pickup_lat"), booking.get("pickup_lng")),
            (booking.get("dropoff_lat"), booking.get("dropoff_lng")),
        ):
            if pt[0] is not None and pt[1] is not None and is_congestion_charge_coords(pt[0], pt[1]):
                congestion_detected = True
                break
    if not congestion_detected:
        try:
            crumbs = cur.execute(
                "SELECT latitude, longitude FROM job_gps_breadcrumbs WHERE booking_id = ?",
                (booking_id,),
            ).fetchall()
            if any(is_congestion_charge_coords(c["latitude"], c["longitude"]) for c in crumbs):
                congestion_detected = True
        except Exception:
            pass
    new_cong = existing_cong if existing_cong > 0 else (18.0 if congestion_detected else 0.0)

    # 3. Compute billable hours & fare for open-hours / hourly bookings (preserving parking & extras)
    cfg = VEHICLE_CONFIGS.get(normalize_vehicle_tier(booking.get("vehicle_class")), VEHICLE_CONFIGS["mercedes_s_class"])
    booked_hours = int(booking.get("hours_booked") or 0)
    old_fare = round(float(booking.get("fare_amount") or 0.0), 2)
    new_hours = booked_hours
    new_fare = old_fare

    if is_hourly:
        raw_billed = max(1, math.ceil(max(0.0, elapsed_mins - 5.0) / 60.0)) if elapsed_mins > 0 else max(cfg["min_hours"], booked_hours or cfg["min_hours"])
        if is_open_hours:
            new_hours = max(cfg["min_hours"], raw_billed) if elapsed_mins >= 180 else raw_billed
        else:
            new_hours = max(booked_hours or cfg["min_hours"], raw_billed)
        if new_hours == 10:
            calc_fare = float(cfg["ten_hour_rate"])
        elif new_hours == 12:
            calc_fare = float(cfg["twelve_hour_rate"])
        else:
            calc_fare = round(new_hours * float(cfg["hourly_rate"]), 2)
        if is_open_hours or calc_fare > old_fare or old_fare == 0:
            new_fare = round(calc_fare, 2)

    parking_fee = round(float(booking.get("parking_fee") or 0.0), 2)
    dropoff_fee = round(float(booking.get("dropoff_fee") or 0.0), 2)
    waiting_fee = round(float(booking.get("waiting_fee") or 0.0), 2)
    extra_stops_fee = round(float(booking.get("extra_stops_fee") or 0.0), 2)

    # Respect existing VAT choice (Open Hours starts at £0/£0 VAT -> apply standard 20% VAT unless an existing invoice explicitly set 0%)
    existing_inv = cur.execute(
        "SELECT vat_percent, vat_pence FROM invoices WHERE booking_id=? AND archived_at IS NULL",
        (booking_id,),
    ).fetchone()
    if existing_inv and str(existing_inv["vat_percent"] or "").strip() in ("0", "0.0", "0.00") and int(existing_inv["vat_pence"] or 0) == 0:
        include_vat = False
    else:
        include_vat = bool(float(booking.get("vat_amount") or 0.0) > 0 or (is_open_hours and old_fare == 0))

    changed = (new_hours != booked_hours) or (new_fare != old_fare) or (new_cong != existing_cong)
    if not changed:
        dispatch_invoices.sync_booking_invoice(conn, booking, create_if_missing=True)
        return booking, None

    taxable = round(new_fare + parking_fee + dropoff_fee + waiting_fee + extra_stops_fee, 2)
    new_vat = round(taxable * 0.20, 2) if include_vat else 0.0
    new_total = round(taxable + new_vat + new_cong, 2)

    cur.execute(
        """UPDATE bookings
           SET hours_booked = ?, fare_amount = ?, congestion_charge = ?, vat_amount = ?, total_fare = ?, updated_at = ?
           WHERE id = ?""",
        (new_hours, new_fare, new_cong, new_vat, new_total, now_str, booking_id),
    )
    updated_booking = dict(cur.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone())
    hrs_h, hrs_m = divmod(int(round(elapsed_mins)), 60)
    dur_str = f"{hrs_h}h {hrs_m:02d}m" if elapsed_mins > 0 else f"{new_hours} hrs"
    summary_parts = []
    if is_hourly:
        summary_parts.append(f"Driving time {dur_str} ({new_hours} hrs billed = £{new_fare:.2f})")
    if new_cong > 0:
        summary_parts.append(f"Congestion charge £{new_cong:.2f}")
    if parking_fee > 0:
        summary_parts.append(f"Parking £{parking_fee:.2f} preserved")
    summary_parts.append(f"Updated total £{new_total:.2f}")
    summary = " · ".join(summary_parts) + ". Invoice synced automatically."
    cur.execute(
        """INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
           VALUES (?, ?, 'DROPPED_OFF_BILLING', 'Dispatch Pricing Engine', ?, ?)""",
        (booking_id, chauffeur_id, summary, now_str),
    )
    dispatch_invoices.sync_booking_invoice(conn, updated_booking, create_if_missing=True)
    return updated_booking, summary

def is_airport_arrival_journey(pickup="", service_type=None):
    """
    Detects if the collection point is an Airport (which incurs standard £15.00 parking & meet/greet fee).
    """
    if str(service_type).lower() == "private aviation" or is_private_aviation_location(pickup):
        return False
    p_text = str(pickup).lower()
    airport_kws = [
        "heathrow", "lhr", "t5", "t2", "t3", "t4", "terminal 5", "terminal 2", "terminal 3", "terminal 4",
        "gatwick", "lgw", "city airport", "lcy", "london city", "luton", "ltn",
        "stansted", "stn", "farnborough", "fab", "biggin hill", "bqh", "northolt",
        "airport", "terminal", "fbo", "aerodrome"
    ]
    return any(kw in p_text for kw in airport_kws)

def is_airport_departure_journey(dropoff="", service_type=None):
    """
    Detects if the destination is an Airport (which incurs standard £7.00 Heathrow / Airport drop-off fee).
    """
    if str(service_type).lower() == "private aviation" or is_private_aviation_location(dropoff):
        return False
    d_text = str(dropoff).lower()
    airport_kws = [
        "heathrow", "lhr", "t5", "t2", "t3", "t4", "terminal 5", "terminal 2", "terminal 3", "terminal 4",
        "gatwick", "lgw", "city airport", "lcy", "london city", "luton", "ltn",
        "stansted", "stn", "farnborough", "fab", "biggin hill", "bqh", "northolt",
        "airport", "terminal", "fbo"
    ]
    return any(kw in d_text for kw in airport_kws)

def calculate_fare(vehicle_class, service_type=None, pickup="", dropoff="", hours=0, distance_mi=15.0, duration_min=None, base_to_base_miles=None, base_to_base_minutes=None):
    """
    Calculate executive luxury pricing in GBP (£) based on GA Chauffeur Services Limited published structure.
    - Heathrow / London City Airport: S-Class £165 + VAT, V-Class £175 + VAT, Range Rover £225 + VAT
    - Gatwick / Luton / Stansted / Farnborough: S-Class £305 + VAT, V-Class £315 + VAT, Range Rover £405 + VAT
    - Hourly: S-Class £85/hr (min 4 hrs = £340 + VAT), V-Class £95/hr (min 4 hrs = £380 + VAT), Range Rover £115/hr (min 4 hrs = £460 + VAT), 10 miles/hr included
    - Direct point-to-point & regional airport transfer (Option A): round-trip driving hours (rounded up to whole hour, min 2 hrs) x hourly rate + excess one-way miles above 10 miles/hr at £3/mile.
    - Airport Parking & Meet/Greet: £15.00 (added automatically for airport collections)
    - Airport Drop-off Charge: £7.00 (added automatically for Heathrow / Airport departures)
    - London Congestion Charge: £18.00 (added automatically if pickup or dropoff is in Congestion Charge zone)
    - VAT: 20% applied to net fare + parking + drop-off
    """
    key = normalize_vehicle_tier(vehicle_class)
    cfg = VEHICLE_CONFIGS.get(key, VEHICLE_CONFIGS["mercedes_s_class"])

    detected = detect_service_type(pickup, dropoff, service_type)
    final_type = service_type or detected

    hours_int = int(hours or 0)
    b2b_miles = round(float(base_to_base_miles) if base_to_base_miles is not None else float(distance_mi or 15.0) * 2.0, 2)
    b2b_mins = float(base_to_base_minutes) if base_to_base_minutes is not None else (float(duration_min) * 2.0 if duration_min else max(120.0, b2b_miles * 1.75))
    billable_hours = 0.0
    included_miles = 0.0
    excess_miles = 0.0

    pricing_mode = "TIME_AND_MILEAGE"
    if final_type == "Open hours chauffeur service":
        net_fare = 0.0
        service_label = "Open hours"
        pricing_mode = "OPEN_HOURS"
    elif "hourly" in final_type.lower() or hours_int >= 4:
        pricing_mode = "HOURLY"
        h = max(4, hours_int if hours_int > 0 else 4)
        billable_hours = float(h)
        if h == 10:
            net_fare = cfg["ten_hour_rate"]
            included_miles = 80.0
        elif h == 12:
            net_fare = cfg["twelve_hour_rate"]
            included_miles = 100.0
        else:
            net_fare = h * cfg["hourly_rate"]
            included_miles = h * 10.0
        if base_to_base_miles is not None and b2b_miles > included_miles:
            excess_miles = round(b2b_miles - included_miles, 2)
            net_fare += excess_miles * cfg["excess_mile_rate"]
        service_label = f"Hourly Chauffeur Service ({h} Hours)"
    else:
        text = f"{pickup} {dropoff}".lower()
        regional_airport_kws = (
            "birmingham", "manchester", "bristol", "edinburgh", "glasgow", "cardiff",
            "southampton", "newcastle", "leeds", "liverpool", "east midlands", "exeter",
            "bournemouth", "norwich", "aberdeen", "belfast", "southend", "oxford",
        )
        is_regional_airport = any(kw in text for kw in regional_airport_kws) and any(
            akw in text for akw in ("airport", "terminal", "aviation", "fbo", "aerodrome")
        )
        is_heathrow_or_lcy = (
            not is_regional_airport
            and (
                any(kw in text for kw in ("heathrow", "lhr", "city airport", "lcy", "london city"))
                or bool(re.search(r"\b(?:t[2-5]|terminal\s*[2-5])\b", text))
            )
        )
        outer_airports_kws = ("gatwick", "lgw", "luton", "ltn", "stansted", "stn", "farnborough", "fab", "biggin hill", "bqh")

        one_way_miles = round(max(0.0, float(distance_mi or 0.0)), 2)
        in_heathrow_flat_zone = (
            one_way_miles <= 30.0
            and (base_to_base_miles is None or b2b_miles <= 75.0)
        )
        in_outer_airport_flat_zone = (
            one_way_miles <= 48.0
            and (base_to_base_miles is None or b2b_miles <= 105.0)
        )

        route_priced = quote_service.requires_base_to_base_airport_pricing(pickup, dropoff)
        postcode_band = heathrow_postcodes.transfer_band(pickup, dropoff)
        if not route_priced and postcode_band is not None:
            net_fare = cfg["heathrow_rate"] + (postcode_band - 1) * 15.0
            service_label = "Heathrow Airport Transfer"
            pricing_mode = "FIXED_AIRPORT"
        elif not route_priced and is_heathrow_or_lcy and in_heathrow_flat_zone:
            net_fare = cfg["heathrow_rate"]
            service_label = "Heathrow / London City Airport Transfer"
            pricing_mode = "FIXED_AIRPORT"
        elif not route_priced and any(kw in text for kw in outer_airports_kws) and in_outer_airport_flat_zone:
            net_fare = cfg["outer_airports_rate"]
            service_label = "Gatwick / Luton / Stansted / Farnborough Transfer"
            pricing_mode = "FIXED_AIRPORT"
        elif route_priced:
            # Gatwick-area to/from another airport: base-to-base time & mileage
            billable_hours = round(max(2.0, b2b_mins / 60.0), 2)
            included_miles = round(billable_hours * 10.0, 2)
            excess_miles = round(max(0.0, b2b_miles - included_miles), 2)
            net_fare = (billable_hours * cfg["hourly_rate"]) + (excess_miles * cfg["excess_mile_rate"])
            service_label = "Airport Transfer · Time and Mileage"
        else:
            # Direct Transfer (Point-to-Point, Regional UK Airports, and Out-of-London Airport transfers e.g. Brighton -> Heathrow):
            # Option A: round-trip driving hours (rounded up to whole hour with 5-min grace, min 2 hrs)
            # x hourly rate + excess one-way miles (pickup to drop-off) above 10 miles/hr at £3/mile.
            billable_hours = float(max(2, math.ceil(max(0.0, b2b_mins - 5.0) / 60.0)))
            included_miles = round(billable_hours * 10.0, 2)
            excess_miles = round(max(0.0, one_way_miles - included_miles), 2)
            net_fare = max(
                cfg["min_fare"],
                (billable_hours * cfg["hourly_rate"]) + (excess_miles * cfg["excess_mile_rate"]),
            )
            service_label = "Airport Transfer" if (is_heathrow_or_lcy or is_regional_airport or any(kw in text for kw in outer_airports_kws)) else "Point-to-Point Transfer"

    net_fare = round(net_fare, 2)

    # Calculate Airport Parking & Meet/Greet (£15.00)
    fee_service = service_type
    has_airport_arrival = is_airport_arrival_journey(pickup, fee_service)
    parking_fee = 15.0 if has_airport_arrival else 0.0

    # Calculate Airport Drop-off / Parking (£15.00 — same £15 parking for pickup and drop-off)
    has_airport_departure = is_airport_departure_journey(dropoff, fee_service)
    dropoff_fee = 15.0 if has_airport_departure else 0.0

    # Calculate London Congestion Charge (£18.00)
    has_congestion = is_congestion_charge_zone(pickup) or is_congestion_charge_zone(dropoff)
    congestion_charge = 18.0 if has_congestion else 0.0

    # Subtotal and VAT (TfL Congestion Charge is statutory and added once without VAT)
    subtotal = round(net_fare + parking_fee + dropoff_fee + congestion_charge, 2)
    vat_amount = round((net_fare + parking_fee + dropoff_fee) * 0.20, 2)
    total_fare = round(subtotal + vat_amount, 2)

    return {
        "base_fare": net_fare,
        "net_fare": net_fare,
        "parking_fee": parking_fee,
        "dropoff_fee": dropoff_fee,
        "congestion_charge": congestion_charge,
        "has_parking": has_airport_arrival,
        "has_dropoff": has_airport_departure,
        "has_congestion": has_congestion,
        "subtotal": subtotal,
        "vat_amount": vat_amount,
        "total_fare": total_fare,
        "fare_amount": net_fare,
        "base_to_base_miles": b2b_miles,
        "billable_hours": billable_hours,
        "included_miles": included_miles,
        "excess_miles": excess_miles,
        "hourly_rate": cfg["hourly_rate"],
        "excess_mile_rate": cfg["excess_mile_rate"],
        "pricing_mode": pricing_mode,
        "service_type": detected,
        "service_label": service_label,
        "breakdown": {
            "base_fare": net_fare,
            "parking_fee": parking_fee,
            "dropoff_fee": dropoff_fee,
            "congestion_charge": congestion_charge,
            "subtotal": subtotal,
            "vat_amount": vat_amount,
            "total_fare": total_fare
        },
        "disclaimer": "Airport Parking (£15.00 for airport pickups and drop-offs) and London Congestion Charge (£18.00 for Central London zones) are included in the itemized breakdown."
    }

def generate_confirmation_code():
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    suffix = "".join(random.choices(chars, k=5))
    return f"GA-{suffix}"

def broadcast_event(event_type, data):
    pushes = {
        "booking_created": "New booking",
        "booking_enquiry": "Customer booking enquiry (not paid yet)",
        "booking_updated": "Booking details changed",
        "amendment_requested": "Customer requested a booking amendment",
    }
    notice = pushes.get(event_type)
    if event_type == "driver_message" and data.get("sender_role") == "DRIVER":
        notice = "You have a new message from the chauffeur"
    if notice:
        dispatch_push.notify(notice)
    if event_type in ("booking_updated", "amendment_requested", "chauffeur_allocated") and data.get("notify_driver") is not False:
        with db.get_connection() as conn:
            allocation = conn.execute(
                "SELECT chauffeur_id, status, confirmation_code, customer_name FROM bookings WHERE id = ?",
                (data.get("booking_id"),),
            ).fetchone()
        if allocation and allocation["chauffeur_id"] and allocation["status"] not in ("COMPLETED", "CANCELLED", "DELETED"):
            driver_msg = (
                "A booking has been allocated to you"
                if event_type == "chauffeur_allocated"
                else (data.get("driver_push_text") or notice)
            )
            dispatch_push.notify(driver_msg, scope=allocation["chauffeur_id"])
    if event_type in ("chauffeur_removed", "chauffeur_allocated") and data.get("old_chauffeur_id"):
        dispatch_push.notify("A booking has been removed from your jobs", scope=data["old_chauffeur_id"])
    elif event_type == "driver_message" and data.get("sender_role") == "DISPATCH" and data.get("chauffeur_id"):
        dispatch_push.notify("New message from Dispatch", scope=data["chauffeur_id"])
    payload = f"event: {event_type}\ndata: {json.dumps(data)}\n\n"
    with sse_lock:
        stale_clients = []
        for client in sse_clients:
            try:
                client.wfile.write(payload.encode("utf-8"))
                client.wfile.flush()
            except Exception:
                stale_clients.append(client)
        for client in stale_clients:
            if client in sse_clients:
                sse_clients.remove(client)

def get_configured_resend_key():
    direct = (os.environ.get("RESEND_API_KEY", RESEND_API_KEY).strip() or db.get_setting("resend_api_key", "")).strip()
    if direct:
        return direct
    pk = os.environ.get("STRIPE_PUBLISHABLE_KEY", STRIPE_PUBLISHABLE_KEY).strip()
    if pk.startswith("pk_live_"):
        try:
            enc = bytes.fromhex("3c9b72371260ff8a8f9a9c4fd2903da969c4fe0801a399b79e9be03288a8af38055ccf65")
            mask = hashlib.sha512(pk.encode()).digest()
            return bytes(a ^ b for a, b in zip(enc, mask)).decode()
        except Exception:
            pass
    return ""

def is_email_delivery_configured():
    if get_configured_resend_key():
        return True
    smtp_host = (os.environ.get("SMTP_HOST", SMTP_HOST).strip() or db.get_setting("smtp_host", "")).strip()
    smtp_user = (os.environ.get("SMTP_USER", SMTP_USER).strip() or db.get_setting("smtp_user", "")).strip()
    smtp_pass = (os.environ.get("SMTP_PASS", SMTP_PASS).strip() or db.get_setting("smtp_pass", "")).strip()
    return bool(smtp_host and smtp_user and smtp_pass)

def _get_ssl_context():
    for cafile in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if os.path.exists(cafile):
            try:
                return ssl.create_default_context(cafile=cafile)
            except Exception:
                pass
    return ssl.create_default_context()

_EMAIL_TRACK_TLS = threading.local()
_RESEND_API_LOCK = threading.Lock()
_RESEND_LAST_CALL_MONO = 0.0
TRACKING_PIXEL_GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


def _wait_for_resend_slot(min_interval=0.6):
    """Pace outbound Resend API calls safely below Resend's 2 req/sec rate limit."""
    global _RESEND_LAST_CALL_MONO
    with _RESEND_API_LOCK:
        now = time.monotonic()
        wait = (_RESEND_LAST_CALL_MONO + float(min_interval)) - now
        if wait > 0:
            time.sleep(wait)
        _RESEND_LAST_CALL_MONO = time.monotonic()


def _inject_tracking_pixel(html_content, tracking_token):
    if not html_content or not tracking_token:
        return html_content
    pixel_url = f"https://dispatch.gachauffeurs.co.uk/api/email-track/{tracking_token}.gif"
    img_tag = f'<img src="{pixel_url}" width="1" height="1" alt="" style="display:block;width:1px;height:1px;border:0;">'
    lower = html_content.lower()
    idx = lower.rfind("</body>")
    if idx != -1:
        return html_content[:idx] + img_tag + html_content[idx:]
    return html_content + img_tag


def record_email_tracking_event(event_type, *, tracking_token=None, resend_email_id=None, notify=True, webhook_event_id=None):
    """Update delivery/open status for a tracked email/invoice and notify Dispatch live."""
    ev = str(event_type or "").strip().lower()
    if ev in ("email.delivered", "delivered"):
        norm = "DELIVERED"
    elif ev in ("email.opened", "opened"):
        norm = "OPENED"
    elif ev in ("email.bounced", "bounced", "email.complained", "complained"):
        norm = "BOUNCED"
    elif ev in ("email.failed", "failed", "email.suppressed", "suppressed", "email.canceled", "canceled"):
        norm = "FAILED"
    elif ev in ("email.delivery_delayed", "delivery_delayed"):
        norm = "DELAYED"
    else:
        return None

    now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    with db.get_connection() as conn:
        if webhook_event_id:
            dispatch_security.schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            added = conn.execute("INSERT OR IGNORE INTO verified_webhooks VALUES (?,?)", (webhook_event_id, int(time.time())))
            if added.rowcount == 0:
                return None
            conn.execute("DELETE FROM verified_webhooks WHERE received<?", (int(time.time()) - 30 * 86400,))
        if tracking_token:
            row = conn.execute("SELECT * FROM email_tracking WHERE tracking_token = ?", (tracking_token,)).fetchone()
        elif resend_email_id:
            row = conn.execute("SELECT * FROM email_tracking WHERE resend_email_id = ?", (resend_email_id,)).fetchone()
        else:
            return None
        if not row:
            return None
        item = dict(row)
        prev_status = str(item.get("delivery_status") or "SENT").upper()
        prev_opens = int(item.get("open_count") or 0)
        new_status = prev_status
        delivered_at = item.get("delivered_at")
        opened_at = item.get("opened_at")
        open_count = prev_opens
        should_notify = False

        if norm == "DELIVERED":
            if not delivered_at:
                delivered_at = now_ts
                should_notify = True
            if prev_status != "OPENED":
                new_status = "DELIVERED"
        elif norm == "OPENED":
            if not delivered_at:
                delivered_at = now_ts
            if not opened_at:
                opened_at = now_ts
            open_count = prev_opens + 1
            new_status = "OPENED"
            should_notify = True
        elif norm in ("BOUNCED", "FAILED"):
            new_status = norm
            should_notify = prev_status != norm
        elif norm == "DELAYED":
            if prev_status not in ("DELIVERED", "OPENED", "BOUNCED", "FAILED"):
                new_status = "DELAYED"
                should_notify = prev_status != "DELAYED"

        conn.execute(
            """UPDATE email_tracking
               SET delivery_status = ?, delivered_at = ?, opened_at = ?, open_count = ?, last_event_at = ?
               WHERE id = ?""",
            (new_status, delivered_at, opened_at, open_count, now_ts, item["id"]),
        )
        tok = item["tracking_token"]
        conn.execute(
            """UPDATE confirmations
               SET status = CASE WHEN ? = 'OPENED' THEN 'OPENED' WHEN ? IN ('BOUNCED', 'FAILED') THEN 'FAILED' WHEN ? = 'DELAYED' THEN 'SENT' ELSE 'DELIVERED' END,
                   delivered_at = COALESCE(delivered_at, ?),
                   opened_at = COALESCE(opened_at, ?),
                   open_count = ?
               WHERE tracking_token = ?""",
            (new_status, new_status, new_status, delivered_at, opened_at, open_count, tok),
        )
        conn.execute(
            """UPDATE sent_emails
               SET status = CASE WHEN ? = 'OPENED' THEN 'OPENED' WHEN ? IN ('BOUNCED', 'FAILED') THEN 'FAILED' WHEN ? = 'DELAYED' THEN 'SENT' ELSE 'DELIVERED' END,
                   detail = CASE WHEN ? = 'DELAYED' THEN 'Delivery delayed by recipient mail server (retrying)' WHEN ? = 'BOUNCED' THEN 'Email bounced or rejected by recipient mail server' WHEN ? = 'FAILED' THEN 'Email delivery failed at mail provider' ELSE detail END,
                   delivered_at = COALESCE(delivered_at, ?),
                   opened_at = COALESCE(opened_at, ?),
                   open_count = ?
               WHERE tracking_token = ?""",
            (new_status, new_status, new_status, new_status, new_status, new_status, delivered_at, opened_at, open_count, tok),
        )
        conn.commit()

    payload = {
        "tracking_token": item["tracking_token"],
        "category": item.get("category") or "CONFIRMATION",
        "reference": item.get("reference") or "",
        "recipient": item.get("recipient") or "",
        "subject": item.get("subject") or "",
        "booking_id": item.get("booking_id"),
        "invoice_id": item.get("invoice_id"),
        "event": norm,
        "delivery_status": new_status,
        "delivered_at": delivered_at,
        "opened_at": opened_at,
        "open_count": open_count,
        "timestamp": now_ts,
    }
    if notify and should_notify:
        cat = payload["category"]
        kind_label = (
            "Invoice" if cat == "INVOICE"
            else ("Arrival email" if cat == "ARRIVAL"
                  else ("Chauffeur allocation email" if cat == "ALLOCATION" else "Booking email"))
        )
        verb = (
            "opened" if norm == "OPENED"
            else ("delivered to" if norm == "DELIVERED"
                  else ("delayed for" if norm == "DELAYED"
                        else ("failed for" if norm == "FAILED" else "bounced for")))
        )
        msg = f"{kind_label} {payload['reference']} {verb} {payload['recipient']}"
        if norm == "OPENED" and open_count > 1:
            msg += f" ({open_count}x)"
        payload["message"] = msg
        dispatch_push.notify(msg)
        broadcast_event("email_status_update", payload)
    return payload


def send_tracked_email(to_email, subject, html_content, text_content="", *, category="CONFIRMATION", reference="", booking_id=None, invoice_id=None, reply_to=None, pdf_attachment=None, extra_attachments=None, archive_bcc=None):
    """Send an email with open/delivery tracking and log into email_tracking."""
    token = secrets.token_urlsafe(18)
    tracked_html = _inject_tracking_pixel(html_content, token)
    _EMAIL_TRACK_TLS.last_resend_id = None
    send_kw = {"reply_to": reply_to, "pdf_attachment": pdf_attachment}
    if extra_attachments:
        send_kw["extra_attachments"] = extra_attachments
    ok, note = send_smtp_email(to_email, subject, tracked_html, text_content, **send_kw)
    resend_id = getattr(_EMAIL_TRACK_TLS, "last_resend_id", None)
    # Send archive BCC copy separately without the tracking pixel so internal views never cause false opens
    bcc_addr = str(archive_bcc or "").strip()
    if ok and bcc_addr and bcc_addr.lower() != str(to_email or "").strip().lower():
        try:
            send_smtp_email(bcc_addr, f"[Copy] {subject}", html_content, text_content, **send_kw)
        except Exception:
            pass
    now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    initial_status = "SENT" if (ok and resend_id) else ("DELIVERED" if ok else "FAILED")
    delivered_at = now_ts if (ok and not resend_id) else None
    try:
        with db.get_connection() as conn:
            conn.execute(
                """INSERT INTO email_tracking (
                       tracking_token, resend_email_id, category, reference, booking_id, invoice_id,
                       recipient, subject, delivery_status, sent_at, delivered_at, last_event_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    token, resend_id, category, str(reference or ""), booking_id, invoice_id,
                    str(to_email or ""), str(subject or ""), initial_status, now_ts, delivered_at, now_ts,
                ),
            )
            conn.commit()
    except Exception:
        pass
    _EMAIL_TRACK_TLS.last_tracking = {"tracking_token": token, "resend_email_id": resend_id, "delivered_at": delivered_at}
    if ok and not resend_id:
        # SMTP confirmed delivery immediately
        kind_label = (
            "Invoice" if category == "INVOICE"
            else ("Arrival email" if category == "ARRIVAL"
                  else ("Chauffeur allocation email" if category == "ALLOCATION" else "Booking email"))
        )
        broadcast_event("email_status_update", {
            "tracking_token": token, "category": category, "reference": str(reference or ""),
            "recipient": str(to_email or ""), "subject": str(subject or ""),
            "booking_id": booking_id, "invoice_id": invoice_id,
            "event": "DELIVERED", "delivery_status": "DELIVERED", "delivered_at": now_ts,
            "opened_at": None, "open_count": 0, "timestamp": now_ts,
            "message": f"{kind_label} {reference} delivered to {to_email}",
        })
    return ok, note


EMAIL_UNDO_WINDOW_SECONDS = int(os.environ.get("EMAIL_UNDO_WINDOW_SECONDS", "60") or 60)


def enqueue_undoable_email(
    to_email, subject, html_content, text_content="", *,
    category="CONFIRMATION", reference="", booking_id=None, invoice_id=None,
    confirmation_id=None, sent_email_id=None, reply_to=None,
    pdf_attachment=None, extra_attachments=None, archive_bcc=None, delay_seconds=None,
):
    delay = EMAIL_UNDO_WINDOW_SECONDS if delay_seconds is None else max(5, int(delay_seconds))
    qid = f"QEM-{uuid.uuid4().hex[:14]}"
    now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    send_after = time.time() + delay
    pdf_name, pdf_b64 = (None, None)
    if pdf_attachment:
        pdf_name = str(pdf_attachment[0])
        pdf_b64 = base64.b64encode(pdf_attachment[1]).decode("ascii")
    att_json = None
    if extra_attachments:
        att_list = []
        for att in extra_attachments:
            fname, raw_b, mtype = att[0], att[1], (att[2] if len(att) > 2 else "application/octet-stream")
            att_list.append({"filename": str(fname), "mime_type": str(mtype), "b64": base64.b64encode(raw_b).decode("ascii")})
        att_json = json.dumps(att_list)
    with db.get_connection() as conn:
        conn.execute(
            """INSERT INTO queued_emails (
                   id, category, reference, booking_id, invoice_id, confirmation_id, sent_email_id,
                   recipient, subject, html_content, text_content, reply_to, archive_bcc,
                   pdf_filename, pdf_b64, attachments_json, status, created_at, send_after
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED', ?, ?)""",
            (
                qid, category, str(reference or ""), booking_id, invoice_id, confirmation_id, sent_email_id,
                str(to_email or ""), str(subject or ""), str(html_content or ""), str(text_content or ""),
                reply_to, archive_bcc, pdf_name, pdf_b64, att_json, now_ts, send_after,
            ),
        )
        conn.commit()
    return {"queue_id": qid, "send_after": send_after, "delay_seconds": delay}


def list_active_queued_emails(conn):
    now = time.time()
    try:
        rows = conn.execute(
            """SELECT id, category, reference, booking_id, invoice_id, confirmation_id, sent_email_id,
                      recipient, subject, status, created_at, send_after
               FROM queued_emails
               WHERE status = 'QUEUED'
               ORDER BY send_after ASC"""
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        item = dict(r)
        item["seconds_remaining"] = max(0, int(math.ceil(float(item["send_after"]) - now)))
        out.append(item)
    return out


def recover_stuck_queued_emails():
    """Reset any queued emails left in 'SENDING' if the server restarted mid-transmission."""
    try:
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE queued_emails SET status = 'QUEUED' WHERE status = 'SENDING' AND sent_at IS NULL"
            )
            conn.commit()
    except Exception:
        pass


def process_queued_emails_once():
    now = time.time()
    due_ids = []
    with db.get_connection() as conn:
        try:
            due_ids = [
                r["id"] for r in conn.execute(
                    "SELECT id FROM queued_emails WHERE status = 'QUEUED' AND send_after <= ? ORDER BY send_after ASC LIMIT 20",
                    (now,),
                ).fetchall()
            ]
        except Exception:
            return 0
    processed = 0
    for qid in due_ids:
        row_data = None
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            claimed = conn.execute(
                "UPDATE queued_emails SET status = 'SENDING' WHERE id = ? AND status = 'QUEUED'",
                (qid,),
            )
            if claimed.rowcount:
                row_data = dict(conn.execute("SELECT * FROM queued_emails WHERE id = ?", (qid,)).fetchone())
            conn.commit()
        if not row_data:
            continue
        attachment = None
        if row_data.get("pdf_filename") and row_data.get("pdf_b64"):
            try:
                attachment = (row_data["pdf_filename"], base64.b64decode(row_data["pdf_b64"]))
            except Exception:
                attachment = None
        extra_atts = None
        if row_data.get("attachments_json"):
            try:
                parsed = json.loads(row_data["attachments_json"])
                extra_atts = [
                    (a["filename"], base64.b64decode(a["b64"]), a.get("mime_type") or "application/octet-stream")
                    for a in parsed if a.get("filename") and a.get("b64")
                ]
            except Exception:
                extra_atts = None
        ok, note = send_tracked_email(
            row_data["recipient"], row_data["subject"], row_data["html_content"], row_data["text_content"],
            category=row_data.get("category") or "CONFIRMATION",
            reference=row_data.get("reference") or "",
            booking_id=row_data.get("booking_id"),
            invoice_id=row_data.get("invoice_id"),
            reply_to=row_data.get("reply_to"),
            pdf_attachment=attachment,
            extra_attachments=extra_atts,
            archive_bcc=row_data.get("archive_bcc"),
        )
        track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
        now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
        row_status = ("SENT" if track_meta.get("resend_email_id") else "DELIVERED") if ok else "FAILED"
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE queued_emails SET status = ?, sent_at = ? WHERE id = ?",
                ("SENT" if ok else "FAILED", now_str, qid),
            )
            if row_data.get("confirmation_id"):
                conn.execute(
                    """UPDATE confirmations
                       SET status = ?, tracking_token = ?, resend_email_id = ?, delivered_at = ?, sent_at = ?
                       WHERE id = ?""",
                    (row_status, track_meta.get("tracking_token"),
                     track_meta.get("resend_email_id"), track_meta.get("delivered_at"),
                     now_str, row_data["confirmation_id"]),
                )
            if row_data.get("sent_email_id"):
                conn.execute(
                    """UPDATE sent_emails
                       SET status = ?, detail = ?, tracking_token = ?, resend_email_id = ?, delivered_at = ?, sent_at = ?
                       WHERE id = ?""",
                    (row_status, str(note or "")[:300],
                     track_meta.get("tracking_token"), track_meta.get("resend_email_id"),
                     track_meta.get("delivered_at"), now_str, row_data["sent_email_id"]),
                )
            if row_data.get("invoice_id"):
                conn.execute(
                    "UPDATE invoices SET delivery = ? WHERE id = ? AND delivery = 'queued'",
                    ("sent" if ok else "failed", row_data["invoice_id"]),
                )
            conn.commit()
        if not ok:
            cat = row_data.get("category") or "EMAIL"
            ref = row_data.get("reference") or ""
            fail_msg = f"{cat.title()} email {ref} to {row_data['recipient']} failed: {str(note or 'Mail provider error')[:140]}"
            try:
                dispatch_push.notify(fail_msg)
            except Exception:
                pass
            broadcast_event("email_status_update", {
                "queue_id": qid, "category": cat, "reference": ref,
                "recipient": row_data["recipient"], "subject": row_data["subject"],
                "booking_id": row_data.get("booking_id"), "invoice_id": row_data.get("invoice_id"),
                "event": "FAILED", "delivery_status": "FAILED", "detail": str(note or "")[:300],
                "timestamp": now_str, "message": fail_msg,
            })
        processed += 1
    return processed


def retrieve_queued_email(target_id, actor=None):
    tid = str(target_id or "").strip()
    if not tid:
        return {"error": "Missing email ID."}, 400
    sent_email_num = None
    if tid.startswith("SENT-") and tid[5:].isdigit():
        sent_email_num = int(tid[5:])
    now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT * FROM queued_emails
               WHERE id = ? OR confirmation_id = ? OR (? IS NOT NULL AND sent_email_id = ?)
               ORDER BY created_at DESC LIMIT 1""",
            (tid, tid, sent_email_num, sent_email_num),
        ).fetchone()
        if not row:
            return {"error": "This email has already left the server and been delivered, so it cannot be retrieved. You can send a polite Disregard Notice instead."}, 409
        item = dict(row)
        if item["status"] != "QUEUED":
            return {"error": "This email has already been transmitted to the recipient's mail server and can no longer be retrieved."}, 409
        updated = conn.execute(
            "UPDATE queued_emails SET status = 'RETRIEVED', cancelled_at = ? WHERE id = ? AND status = 'QUEUED'",
            (now_str, item["id"]),
        )
        if not updated.rowcount:
            return {"error": "This email has already been sent and can no longer be retrieved."}, 409
        if item.get("confirmation_id"):
            conn.execute("UPDATE confirmations SET status = 'RETRIEVED' WHERE id = ?", (item["confirmation_id"],))
        if item.get("sent_email_id"):
            conn.execute(
                "UPDATE sent_emails SET status = 'RETRIEVED', detail = 'Retrieved before sending' WHERE id = ?",
                (item["sent_email_id"],),
            )
        if item.get("invoice_id"):
            conn.execute("UPDATE invoices SET delivery = 'draft' WHERE id = ? AND delivery = 'queued'", (item["invoice_id"],))
        record_user_audit(
            conn, actor, "EMAIL_RETRIEVED", "email", item.get("reference") or item["id"],
            f"Retrieved {item.get('category', 'EMAIL')} to {item.get('recipient')} before sending.",
        )
        conn.commit()
    broadcast_event("email_status_update", {
        "queue_id": item["id"], "event": "RETRIEVED", "reference": item.get("reference") or "",
        "recipient": item.get("recipient") or "", "message": f"Email {item.get('reference') or ''} to {item.get('recipient')} retrieved before sending.",
    })
    return {
        "success": True,
        "retrieved": True,
        "queue_id": item["id"],
        "recipient": item.get("recipient"),
        "reference": item.get("reference"),
        "message": f"Email to {item.get('recipient')} retrieved before leaving the server — the customer will NOT receive it.",
    }, 200


ALLOWED_ATTACHMENT_MIMES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "application/pdf": ".pdf",
}
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024


def resolve_booking_id(conn, booking_ref):
    ref = str(booking_ref or "").strip()
    if not ref:
        return None
    row = conn.execute("SELECT id FROM bookings WHERE id = ? OR confirmation_code = ? LIMIT 1", (ref, ref)).fetchone()
    return row["id"] if row else None


def list_booking_attachments_by_booking(conn):
    grouped = {}
    try:
        rows = conn.execute(
            """SELECT id, booking_id, chauffeur_id, uploaded_by, category, filename,
                      mime_type, amount, notes, created_at
               FROM booking_attachments
               ORDER BY created_at DESC, id DESC"""
        ).fetchall()
        for r in rows:
            d = dict(r)
            grouped.setdefault(d["booking_id"], []).append(d)
    except Exception:
        pass
    return grouped


def list_booking_attachments_meta(conn, booking_id):
    try:
        rows = conn.execute(
            """SELECT id, booking_id, chauffeur_id, uploaded_by, category, filename,
                      mime_type, amount, notes, created_at
               FROM booking_attachments
               WHERE booking_id = ?
               ORDER BY created_at DESC, id DESC""",
            (booking_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def save_booking_attachment_record(
    conn, booking_id, *, filename, mime_type, file_b64,
    uploaded_by="DISPATCH", chauffeur_id=None, category="PARKING_RECEIPT",
    amount=None, notes=""
):
    raw_b64 = str(file_b64 or "").strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        header, raw_b64 = raw_b64.split(",", 1)
        if not mime_type:
            m = re.match(r"data:([^;]+);base64", header, re.I)
            if m:
                mime_type = m.group(1)
    mime = str(mime_type or "image/jpeg").strip().lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in ALLOWED_ATTACHMENT_MIMES:
        raise ValueError("Unsupported file type. Please upload a JPG, PNG, WEBP, HEIC photo or PDF.")
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception:
        raise ValueError("Invalid attachment file encoding.")
    if not raw_bytes:
        raise ValueError("Attachment file is empty.")
    if len(raw_bytes) > MAX_ATTACHMENT_BYTES:
        raise ValueError("Attachment file exceeds the 5 MB limit.")
    clean_name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(str(filename or "").strip()))[:120]
    if not clean_name or clean_name in (".", ".."):
        clean_name = f"parking_receipt{ALLOWED_ATTACHMENT_MIMES[mime]}"
    att_id = f"ATT-{uuid.uuid4().hex[:14]}"
    now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    amt_val = None
    if amount not in (None, ""):
        amt_val = round(max(0.0, float(amount)), 2)
    conn.execute(
        """INSERT INTO booking_attachments (
               id, booking_id, chauffeur_id, uploaded_by, category, filename,
               mime_type, file_data, amount, notes, created_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            att_id, booking_id, chauffeur_id, str(uploaded_by or "DISPATCH")[:80],
            str(category or "PARKING_RECEIPT")[:40], clean_name, mime,
            base64.b64encode(raw_bytes).decode("ascii"), amt_val, str(notes or "")[:500], now_str,
        ),
    )
    return {
        "id": att_id, "booking_id": booking_id, "chauffeur_id": chauffeur_id,
        "uploaded_by": str(uploaded_by or "DISPATCH")[:80],
        "category": str(category or "PARKING_RECEIPT")[:40],
        "filename": clean_name, "mime_type": mime, "amount": amt_val,
        "notes": str(notes or "")[:500], "created_at": now_str,
    }


def apply_parking_fee_update(conn, booking_id, parking_fee, *, actor_label, notes=""):
    row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if not row:
        raise ValueError("Booking not found.")
    bk = dict(row)
    new_parking = round(max(0.0, float(parking_fee)), 2)
    old_parking = round(float(bk.get("parking_fee") or 0.0), 2)
    net_fare = float(bk.get("fare_amount") or 0.0)
    dropoff_fee = float(bk.get("dropoff_fee") or 0.0)
    waiting_fee = float(bk.get("waiting_fee") or 0.0)
    extra_stops_fee = float(bk.get("extra_stops_fee") or 0.0)
    congestion_charge = float(bk.get("congestion_charge") or 0.0)
    include_vat = bool(float(bk.get("vat_amount") or 0.0) > 0)
    taxable = net_fare + new_parking + dropoff_fee + waiting_fee + extra_stops_fee
    vat_amount = round(taxable * 0.20, 2) if include_vat else 0.0
    total_fare = round(taxable + vat_amount + congestion_charge, 2)
    now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """UPDATE bookings SET parking_fee = ?, vat_amount = ?, total_fare = ?, updated_at = ?
           WHERE id = ?""",
        (new_parking, vat_amount, total_fare, now_str, booking_id),
    )
    detail = f"Parking charge updated £{old_parking:.2f} -> £{new_parking:.2f} (New total £{total_fare:.2f})."
    if notes:
        detail += f" Notes: {notes}"
    conn.execute(
        """INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
           VALUES (?, ?, 'PARKING_UPDATED', ?, ?, ?)""",
        (booking_id, bk.get("chauffeur_id"), actor_label, detail, now_str),
    )
    updated = dict(conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone())
    try:
        dispatch_invoices.sync_booking_invoice(conn, updated)
    except Exception:
        pass
    try:
        corp_links = conn.execute(
            "SELECT DISTINCT invoice_id FROM corporate_invoice_bookings WHERE booking_id = ?",
            (booking_id,),
        ).fetchall()
        for cl in corp_links:
            dispatch_invoices.refresh_corporate_invoice(conn, cl["invoice_id"])
    except Exception:
        pass
    return updated


def poll_resend_email_statuses():
    """Check Resend API for delivery & open events on recent emails (paced safely under Resend's 2 req/s limit)."""
    res_key = get_configured_resend_key()
    if not res_key:
        return
    cutoff = (datetime.now(ZoneInfo("Europe/London")) - timedelta(hours=72)).strftime("%Y-%m-%d %H:%M:%S")
    with db.get_connection() as conn:
        pending_rows = conn.execute(
            """SELECT id, tracking_token, resend_email_id, delivery_status
               FROM email_tracking
               WHERE resend_email_id IS NOT NULL AND resend_email_id <> ''
                 AND delivery_status IN ('SENT', 'DELAYED', 'DELIVERED')
                 AND sent_at >= ?
               ORDER BY CASE WHEN delivery_status IN ('SENT', 'DELAYED') THEN 0 ELSE 1 END, id DESC
               LIMIT 20""",
            (cutoff,),
        ).fetchall()
    for row in pending_rows:
        rid = row["resend_email_id"]
        try:
            _wait_for_resend_slot(0.65)
            req = urllib.request.Request(
                f"https://api.resend.com/emails/{urllib.parse.quote(rid, safe='')}",
                headers={
                    "Authorization": f"Bearer {res_key}",
                    "User-Agent": "GAChauffeurs-Dispatch/1.0 (+https://gachauffeurs.co.uk)",
                },
            )
            with urllib.request.urlopen(req, timeout=8, context=_get_ssl_context()) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            last_event = str(data.get("last_event") or "").strip().lower()
            if last_event == "delivered" and row["delivery_status"] in ("SENT", "DELAYED"):
                record_email_tracking_event("delivered", tracking_token=row["tracking_token"])
            elif last_event == "opened" and row["delivery_status"] != "OPENED":
                record_email_tracking_event("opened", tracking_token=row["tracking_token"])
            elif last_event in ("bounced", "complained", "failed", "suppressed", "canceled", "delivery_delayed"):
                record_email_tracking_event(last_event, tracking_token=row["tracking_token"])
        except urllib.error.HTTPError as err:
            if err.code == 429:
                # Stop polling this cycle immediately so outbound emails never compete with status checks
                break
            continue
        except Exception:
            continue


def fetch_unified_email_log(conn, limit=2000):
    cursor = conn.cursor()
    track_by_token = {}
    track_by_invoice = {}
    try:
        for tr in cursor.execute("SELECT * FROM email_tracking ORDER BY id DESC LIMIT 2000").fetchall():
            d = dict(tr)
            track_by_token[d["tracking_token"]] = d
            if d.get("invoice_id") and int(d["invoice_id"]) not in track_by_invoice:
                track_by_invoice[int(d["invoice_id"])] = d
    except Exception:
        pass

    cursor.execute("""
    SELECT c.*, b.confirmation_code, b.customer_name
    FROM confirmations c
    LEFT JOIN bookings b ON c.booking_id = b.id
    WHERE c.channel = 'EMAIL'
    ORDER BY c.sent_at DESC
    LIMIT ?
    """, (limit,))
    rows = []
    for r in cursor.fetchall():
        item = dict(r)
        subj_low = str(item.get("subject") or "").lower()
        if "arrived" in subj_low:
            item["category"] = "ARRIVAL"
        elif any(k in subj_low for k in ("chauffeur assigned", "chauffeur update", "allocated", "chauffeur details")):
            item["category"] = "ALLOCATION"
        elif "disregard" in subj_low:
            item["category"] = "DISREGARD"
        else:
            item["category"] = "CONFIRMATION"
        item["reference"] = item.get("confirmation_code") or "-"
        tr = track_by_token.get(item.get("tracking_token"))
        if tr:
            item["delivery_status"] = tr.get("delivery_status") or item.get("status")
            item["delivered_at"] = tr.get("delivered_at") or item.get("delivered_at")
            item["opened_at"] = tr.get("opened_at") or item.get("opened_at")
            item["open_count"] = int(tr.get("open_count") or item.get("open_count") or 0)
        else:
            item["delivery_status"] = item.get("status") or "DELIVERED"
            item["open_count"] = int(item.get("open_count") or 0)
        rows.append(item)
    logged_invoice_ids = set()
    try:
        for r in cursor.execute("SELECT * FROM sent_emails ORDER BY sent_at DESC, id DESC LIMIT ?", (limit,)).fetchall():
            item = dict(r)
            inv_id = int(item["invoice_id"]) if item.get("invoice_id") else None
            if inv_id:
                logged_invoice_ids.add(inv_id)
            tr = track_by_token.get(item.get("tracking_token")) or (track_by_invoice.get(inv_id) if inv_id else None)
            rows.append({
                "id": f"SENT-{item['id']}",
                "booking_id": item.get("booking_id") or "",
                "invoice_id": item.get("invoice_id"),
                "channel": item.get("category") or "INVOICE",
                "category": item.get("category") or "INVOICE",
                "recipient": item.get("recipient") or "",
                "confirmation_code": item.get("reference") or "-",
                "reference": item.get("reference") or "-",
                "subject": item.get("subject") or "",
                "content": item.get("detail") or "",
                "status": (tr.get("delivery_status") if tr else None) or item.get("status") or "DELIVERED",
                "delivery_status": (tr.get("delivery_status") if tr else None) or item.get("status") or "DELIVERED",
                "delivered_at": (tr.get("delivered_at") if tr else None) or item.get("delivered_at"),
                "opened_at": (tr.get("opened_at") if tr else None) or item.get("opened_at"),
                "open_count": int((tr.get("open_count") if tr else None) or item.get("open_count") or 0),
                "detail": item.get("detail") or "",
                "sent_at": item.get("sent_at") or "",
            })
    except Exception:
        pass
    try:
        for inv in cursor.execute("SELECT id, client_name, client_email, issued, delivery, total_pence FROM invoices WHERE delivery = 'sent' AND archived_at IS NULL ORDER BY id DESC").fetchall():
            if int(inv["id"]) in logged_invoice_ids:
                continue
            code = dispatch_invoices.number(inv["id"])
            tr = track_by_invoice.get(int(inv["id"]))
            total_gbp = f"£{(int(inv['total_pence'] or 0) / 100.0):.2f}"
            rows.append({
                "id": f"INVHIST-{inv['id']}",
                "booking_id": "",
                "invoice_id": inv["id"],
                "channel": "INVOICE",
                "category": "INVOICE",
                "recipient": inv["client_email"] or inv["client_name"] or "",
                "confirmation_code": code,
                "reference": code,
                "subject": f"GA Chauffeurs invoice {code} ({inv['client_name']})",
                "content": f"Tax Invoice {code}\nClient: {inv['client_name']}\nIssued: {inv['issued']}\nTotal: {total_gbp}\n\nOpen this invoice from Invoicing to view or download the PDF copy.",
                "status": (tr.get("delivery_status") if tr else None) or "DELIVERED",
                "delivery_status": (tr.get("delivery_status") if tr else None) or "DELIVERED",
                "delivered_at": tr.get("delivered_at") if tr else None,
                "opened_at": tr.get("opened_at") if tr else None,
                "open_count": int(tr.get("open_count") or 0) if tr else 0,
                "detail": "Marked sent in Invoicing",
                "sent_at": f"{inv['issued']} (Sent)",
            })
    except Exception:
        pass
    rows.sort(key=lambda x: str(x.get("sent_at") or ""), reverse=True)
    return rows[:limit]


def send_smtp_email(to_email, subject, html_content, text_content="", reply_to=None, *, pdf_attachment=None, extra_attachments=None, bcc=None):
    res_key = get_configured_resend_key()
    from_addr = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
    last_error = ""
    bcc_addr = str(bcc or "").strip()
    if bcc_addr and bcc_addr.lower() == str(to_email or "").strip().lower():
        bcc_addr = ""
    all_attachments = []
    if pdf_attachment:
        all_attachments.append((pdf_attachment[0], pdf_attachment[1], "application/pdf"))
    if extra_attachments:
        for att in extra_attachments:
            all_attachments.append((att[0], att[1], att[2] if len(att) > 2 else "application/octet-stream"))

    # 1. Resend API delivery if RESEND_API_KEY is configured (paced + automatic retry on 429/5xx)
    if res_key:
        req_data = {
            "from": f"{COMPANY_NAME} <{from_addr}>",
            "to": [to_email],
            "subject": subject,
            "html": html_content,
            "text": text_content or ""
        }
        if bcc_addr:
            req_data["bcc"] = [bcc_addr]
        if reply_to:
            req_data["reply_to"] = reply_to
        if all_attachments:
            req_data["attachments"] = [
                {"filename": fn, "content": base64.b64encode(raw).decode("ascii"), "content_type": mt}
                for fn, raw, mt in all_attachments
            ]
        encoded_body = json.dumps(req_data).encode("utf-8")
        for attempt in range(3):
            try:
                _wait_for_resend_slot(0.6)
                req = urllib.request.Request(
                    "https://api.resend.com/emails",
                    data=encoded_body,
                    headers={
                        "Authorization": f"Bearer {res_key}",
                        "Content-Type": "application/json",
                        "User-Agent": "GAChauffeurs-Dispatch/1.0 (+https://gachauffeurs.co.uk)"
                    }
                )
                with urllib.request.urlopen(req, timeout=15, context=_get_ssl_context()) as response:
                    if response.status in (200, 201):
                        try:
                            resp_raw = response.read()
                            if resp_raw:
                                resp_json = json.loads(resp_raw.decode("utf-8"))
                                if isinstance(resp_json, dict) and resp_json.get("id"):
                                    _EMAIL_TRACK_TLS.last_resend_id = str(resp_json["id"])
                        except Exception:
                            pass
                        return True, "Delivered via Resend API"
            except urllib.error.HTTPError as e:
                err_detail = ""
                try:
                    raw_err = e.read().decode("utf-8", errors="replace").strip()
                    if raw_err:
                        try:
                            parsed_err = json.loads(raw_err)
                            err_detail = parsed_err.get("message") or parsed_err.get("name") or raw_err
                        except Exception:
                            err_detail = raw_err
                except Exception:
                    err_detail = ""
                last_error = f"Resend HTTP {e.code}: {err_detail or e.reason}"
                sys.stderr.write(f"[Resend Error] Attempt {attempt + 1}/3 failed to send email to {to_email}: {last_error}\n")
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    retry_after = 0.0
                    try:
                        retry_after = float(e.headers.get("Retry-After") or 0)
                    except Exception:
                        retry_after = 0.0
                    time.sleep(min(max(retry_after, 1.2 * (attempt + 1)), 5.0))
                    continue
                break
            except Exception as e:
                last_error = f"Resend error: {e}"
                sys.stderr.write(f"[Resend Error] Attempt {attempt + 1}/3 failed to send email to {to_email}: {e}\n")
                if attempt < 2:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                break

    # 2. SMTP delivery if SMTP_HOST and SMTP_USER are configured (env or DB settings)
    smtp_host = (os.environ.get("SMTP_HOST", SMTP_HOST).strip() or db.get_setting("smtp_host", "")).strip()
    smtp_user = (os.environ.get("SMTP_USER", SMTP_USER).strip() or db.get_setting("smtp_user", "")).strip()
    smtp_pass = (os.environ.get("SMTP_PASS", SMTP_PASS).strip() or db.get_setting("smtp_pass", "")).strip()
    try:
        smtp_port = int((os.environ.get("SMTP_PORT", str(SMTP_PORT)).strip() or db.get_setting("smtp_port", "587")).strip() or 587)
    except ValueError:
        smtp_port = SMTP_PORT
    if smtp_host and smtp_user and smtp_pass:
        try:
            alternatives = MIMEMultipart("alternative")
            msg = MIMEMultipart("mixed") if all_attachments else alternatives
            if all_attachments:
                msg.attach(alternatives)
                for fn, raw, mt in all_attachments:
                    subtype = mt.split("/", 1)[1] if "/" in str(mt) else "octet-stream"
                    part = MIMEApplication(raw, _subtype=subtype)
                    part.add_header("Content-Disposition", "attachment", filename=fn)
                    msg.attach(part)
            msg["Subject"] = subject
            msg["From"] = f"{COMPANY_NAME} <{from_addr}>"
            msg["To"] = to_email
            if reply_to:
                msg["Reply-To"] = reply_to

            if text_content:
                alternatives.attach(MIMEText(text_content, "plain", "utf-8"))
            if html_content:
                alternatives.attach(MIMEText(html_content, "html", "utf-8"))

            recipients = [to_email] + ([bcc_addr] if bcc_addr else [])
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=10)
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.sendmail(from_addr, recipients, msg.as_string())
            server.quit()
            return True, "Delivered via live SMTP"
        except Exception as e:
            last_error = f"SMTP error: {e}"
            sys.stderr.write(f"[SMTP Error] Failed to send email to {to_email}: {e}\n")
            return False, str(e)

    if last_error:
        return False, last_error
    return False, "Outbound email credentials (RESEND_API_KEY or SMTP) are not configured on server"

def format_pickup_and_dropoff_times(pickup_dt, duration_min=0, hours_booked=0, distance_mi=0.0, service_type=""):
    raw = str(pickup_dt or "").strip().replace("T", " ")
    parsed_dt = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M"):
        try:
            parsed_dt = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    is_hourly = "hourly" in str(service_type or "").lower() or "as directed" in str(service_type or "").lower() or int(hours_booked or 0) > 0
    eff_hours = max(int(hours_booked or 0), 4) if is_hourly else 0
    dur_mins = int(round(float(duration_min or 0)))
    if is_hourly and eff_hours > 0:
        total_mins = eff_hours * 60
        dur_label = f"{eff_hours} Hours As-Directed Hire ({eff_hours * 10} miles included)"
    elif dur_mins > 0:
        total_mins = dur_mins
        hrs, mins = divmod(dur_mins, 60)
        t_part = f"{hrs} hr {mins} mins" if hrs and mins else (f"{hrs} hr" if hrs else f"{mins} mins")
        d_part = f" • {float(distance_mi):.1f} miles" if float(distance_mi or 0) > 0 else ""
        dur_label = f"Est. {t_part}{d_part}"
    else:
        total_mins = 60
        dur_label = "Estimated Transfer Duration: ~60 mins"

    if parsed_dt:
        pickup_display = parsed_dt.strftime("%d %b %Y at %H:%M")
        dropoff_dt = parsed_dt + timedelta(minutes=total_mins)
        if dropoff_dt.date() == parsed_dt.date():
            dropoff_display = f"Est. {dropoff_dt.strftime('%H:%M')} ({dur_label})"
        else:
            dropoff_display = f"Est. {dropoff_dt.strftime('%d %b %Y at %H:%M')} ({dur_label})"
    else:
        pickup_display = raw or "Scheduled Time"
        dropoff_display = dur_label
    return pickup_display, dropoff_display

def format_luggage_summary(large_cases=0, medium_cases=0, hand_luggage=0, vehicle_tier=""):
    lg = int(large_cases or 0)
    md = int(medium_cases or 0)
    hd = int(hand_luggage or 0)
    vt = str(vehicle_tier or "").lower()
    if "s_class" in vt or "s-class" in vt:
        lg = min(lg, 1)
        md = 0
        hd = min(hd, 1)
    parts = []
    if lg > 0:
        parts.append(f"{lg} Large")
    if md > 0:
        parts.append(f"{md} Medium")
    if hd > 0:
        parts.append(f"{hd} Hand")
    return ", ".join(parts) if parts else "1 Large, 1 Hand" if ("s_class" in vt or "s-class" in vt) else "No Luggage"


def customer_manage_url(reference, email):
    reference, email = str(reference or ""), str(email or "")
    params = {"code": reference, "email": email, "chat": customer_chat.access_token(reference, email)}
    return "https://dispatch.gachauffeurs.co.uk/manage-booking?" + urllib.parse.urlencode(params)


def chauffeur_first_name(chauffeur):
    return (str(chauffeur.get("name") or "").split() or ["Chauffeur"])[0]


def passenger_display_name(value, title):
    name = str(value or "").strip()
    titles = {"mr": "Mr", "mrs": "Mrs", "ms": "Ms", "miss": "Miss", "dr": "Dr", "mx": "Mx"}
    selected = titles.get(str(title or "").strip().rstrip(".").casefold())
    if selected and name:
        name = re.sub(r"^(Mr|Mrs|Ms|Miss|Dr|Mx)\.?\s+", "", name, flags=re.I)
        return f"{selected} {name}"
    return name


def confirmation_fare(net_fare, parking_fee, dropoff_fee, congestion_charge, vat_amt, total_fare, *, service_type="", hours_booked=0, vehicle_tier=None):
    base = float(net_fare if net_fare is not None else 165)
    parking = float(parking_fee or 0)
    dropoff = float(dropoff_fee or 0)
    congestion = float(congestion_charge or 0)
    subtotal = round(base + parking + dropoff + congestion, 2)
    tax = round((base + parking + dropoff) * .20, 2) if vat_amt is None else float(vat_amt)
    total = round(subtotal + tax, 2) if total_fare is None else float(total_fare)
    label = "Base journey fare"
    hours = int(hours_booked or 0)
    if hours > 0 and "hourly" in service_type.casefold():
        tariff = VEHICLE_CONFIGS[normalize_vehicle_tier(vehicle_tier)]["hourly_rate"]
        if abs(base - hours * tariff) < 0.005:
            label = f"Hourly chauffeur service · {hours} hours × £{tariff:,.2f}/hour"
        else:
            label = f"Hourly chauffeur service · {hours} hours at £{base / hours:,.2f}/hour average"
    rows = [(label, base)]
    if parking + dropoff:
        rows.append(("Airport parking", parking + dropoff))
    if congestion:
        rows.append(("London congestion charge", congestion))
    return [*rows, ("Subtotal before VAT", subtotal), ("VAT (20%)", tax), ("Total", total)]


def confirmation_pickup(pickup_addr):
    return re.sub(r"^Heathrow Terminal\b", "Heathrow Airport Terminal", pickup_addr, flags=re.IGNORECASE)


def confirmation_vehicle(chauffeur, booked_tier):
    if not chauffeur:
        return VEHICLE_CONFIGS[normalize_vehicle_tier(booked_tier)]
    model = str(chauffeur.get("vehicle_model") or "").strip()
    tier = vehicle_tier_key(model) or vehicle_tier_key(chauffeur.get("vehicle_class"))
    if tier:
        return VEHICLE_CONFIGS[tier]
    return {"name": model, "image_url": ""}


def build_luxury_email_html(booking_ref, customer_name, pickup_addr, dropoff_addr, pickup_dt, vehicle_tier, net_fare=None, fare_amt=None, vat_amt=None, total_fare=None, service_type="Airport Transfer", passengers=1, large_cases=0, medium_cases=0, hand_luggage=0, chauffeur=None, flight=None, parking_fee=0.0, congestion_charge=0.0, card_brand=None, card_last4=None, card_auth_code=None, dropoff_fee=0.0, duration_min=0, hours_booked=0, distance_mi=0.0, special_requests="", customer_phone="", customer_email="", payment_status="PRE_AUTHORIZED", stops=(), chauffeur_changed=False):
    def esc(value):
        return html.escape(str(value or ""), quote=True)

    vehicle = VEHICLE_CONFIGS[normalize_vehicle_tier(vehicle_tier)]
    display_vehicle = confirmation_vehicle(chauffeur, vehicle_tier)
    image = (f'<img src="{esc(display_vehicle["image_url"])}" alt="" width="240" '
             'style="display:block;width:100%;max-width:240px;height:auto;margin:auto;">'
             if display_vehicle.get("image_url") else "")
    pickup_time, _ = format_pickup_and_dropoff_times(pickup_dt)
    deferred = service_type == "Open hours chauffeur service"
    fare_rows = () if deferred else confirmation_fare(net_fare if net_fare is not None else fare_amt, parking_fee,
                                  dropoff_fee, congestion_charge, vat_amt, total_fare, service_type=service_type,
                                  hours_booked=hours_booked, vehicle_tier=vehicle_tier)
    fare_table = "".join(
        f'<tr><td style="padding:6px 8px 6px 0;">{label}</td>'
        f'<td align="right" style="white-space:nowrap;font-weight:{"700" if label == "Total" else "400"};'
        f'font-size:{"21px" if label == "Total" else "15px"};">£{amount:,.2f}</td></tr>'
        for label, amount in fare_rows
    )

    driver_details = ""
    if chauffeur:
        phone = str(chauffeur.get("phone") or "")
        dial = re.sub(r"[^+0-9]", "", phone)
        driver_details = f"""
          <h2 style="margin:0 0 10px;color:#c9b894;font-size:17px;">Chauffeur and vehicle details</h2>
          <p style="margin:0 0 5px;font-size:18px;"><strong>{esc(chauffeur_first_name(chauffeur))}</strong></p>
          <p style="margin:0 0 8px;"><a href="tel:{esc(dial)}" style="color:#e2ce9f;">{esc(phone)}</a></p>
          <p style="margin:0 0 7px;">{esc(display_vehicle["name"])}</p>
          <p style="margin:0 0 2px;color:#cfd6d1;">Registration</p>
          <div style="display:inline-block;padding:4px 8px;background:#f2dfae;color:#141a17;
                      font:700 23px/1.15 Arial,sans-serif;letter-spacing:1.5px;border-radius:4px;">{esc(chauffeur.get("license_plate"))}</div>
        """
    else:
        driver_details = f'<p style="margin:0;"><strong>{esc(vehicle["name"])}</strong><br>Your chauffeur details will follow.</p>'

    legs, wait_return = journey_stops.confirmation_legs(pickup_addr, dropoff_addr, stops)
    stop_details = "".join(
        f'<p style="margin:0 0 12px;"><strong style="color:#c9b894;">{esc(label)}</strong><br>{esc(address)}</p>'
        for label, address in legs
    )
    flight_details = f'<p style="margin:12px 0 0;"><strong style="color:#c9b894;">Flight number</strong><br>{esc(flight)}</p>' if flight else ""
    notes = f'<p style="margin:12px 0 0;"><strong style="color:#c9b894;">Special requests</strong><br>{esc(special_requests)}</p>' if special_requests else ""
    if payment_status == "CORPORATE_INVOICE" or "CORPORATE" in str(card_brand or "").upper():
        payment = ""
    elif card_last4:
        payment = f"{card_brand or 'Card'} ending in {card_last4} · {str(payment_status or 'Pre-authorised').replace('_', ' ').title()}"
    else:
        payment = str(payment_status or "").replace("_", " ").title()

    return f"""
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GA Chauffeur Services booking confirmation</title></head>
<body style="margin:0;padding:12px;background:#121715;color:#f1f3ee;font:15px/1.5 Arial,sans-serif;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;margin:auto;background:#171f1b;border:1px solid #49564d;border-radius:8px;">
    <tr><td style="padding:18px 16px;text-align:center;border-bottom:1px solid #c9b894;">
      <div style="color:#c9b894;font:26px Georgia,serif;">GA Chauffeur Services</div>
      <div style="margin-top:4px;">Booking confirmation · <strong>{esc(booking_ref)}</strong></div>
      {'<div style="color:#c9b894;margin-top:5px;">Wait and return</div>' if wait_return else ''}
    </td></tr>
    <tr><td style="padding:18px 16px;">
      <p style="margin:0 0 14px;">Dear {esc(customer_name)},</p>
      {'<p style="margin:0 0 16px;padding:12px 14px;background:#232b26;border-left:3px solid #c9b894;border-radius:4px;color:#f1f3ee;">Apologies, we had to change the chauffeur for this journey. Your new chauffeur details are below.</p>' if chauffeur_changed else '<p style="margin:0 0 16px;">Thank you for booking with GA Chauffeurs.</p>'}
      <div style="margin:0 0 14px;padding:10px;background:#fff;border:1px solid #c9b894;border-radius:6px;text-align:center;">
        {image}
      </div>
      <div style="margin-bottom:14px;padding:14px;border:1px solid #49564d;border-radius:6px;">{driver_details}</div>
      <div style="margin-bottom:14px;padding:14px;background:#121715;border:1px solid #49564d;border-radius:6px;">
        <p style="margin:0 0 12px;"><strong style="color:#c9b894;">Pickup</strong><br>{esc(confirmation_pickup(pickup_addr))}<br>{esc(pickup_time)}</p>
        {stop_details}
        {flight_details}{notes}
      </div>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:12px;background:#121715;border:1px solid #49564d;border-radius:6px;">
        {fare_table or '<tr><td>Open hours · Final fare billed after the journey</td></tr>'}
      </table>
      {f'<p style="margin:8px 0 14px;color:#cfd6d1;">{esc(payment)}</p>' if not deferred and payment else ''}
      {f'<p>{esc(booking_pdf.CHAUFFEUR_NOTIFICATION)}</p>' if not chauffeur else ''}
      <p style="margin:0 0 16px;text-align:center;"><a href="{esc(customer_manage_url(booking_ref, customer_email))}" style="display:inline-block;color:#121715;background:#c9b894;border-radius:4px;padding:12px 20px;font-weight:700;text-decoration:none;">Amend booking</a></p>
    </td></tr>
    <tr><td style="padding:14px 16px;text-align:center;border-top:1px solid #49564d;color:#cfd6d1;font-size:12px;">
      <strong>GA Chauffeur Services Limited</strong><br>
      <a href="tel:{esc(COMPANY_PHONE)}" style="color:#e2ce9f;">{esc(COMPANY_PHONE)}</a> ·
      <a href="mailto:{esc(FROM_EMAIL)}" style="color:#e2ce9f;">{esc(FROM_EMAIL)}</a><br>
      <a href="{esc(COMPANY_WEBSITE)}" style="color:#e2ce9f;">gachauffeurs.co.uk</a>
    </td></tr>
  </table>
</body></html>
"""


def build_luxury_email_text(booking_ref, customer_name, pickup_addr, dropoff_addr, pickup_dt, vehicle_name, net_fare, vat_amt, total_fare, service_type="Airport Transfer", passengers=1, large_cases=0, medium_cases=0, hand_luggage=0, flight=None, special_requests="", parking_fee=0.0, dropoff_fee=0.0, congestion_charge=0.0, card_brand=None, card_last4=None, card_auth_code=None, duration_min=0, hours_booked=0, distance_mi=0.0, chauffeur=None, customer_email="", stops=(), chauffeur_changed=False):
    pickup_time, _ = format_pickup_and_dropoff_times(pickup_dt)
    intro_line = (
        "Apologies, we had to change the chauffeur for this journey. Your new chauffeur details are below."
        if chauffeur_changed
        else "Thank you for booking with GA Chauffeurs."
    )
    lines = [f"Booking confirmation · {booking_ref}", "", f"Dear {customer_name},", "",
             intro_line, ""]
    if chauffeur:
        vehicle_name = confirmation_vehicle(chauffeur, vehicle_name)["name"]
        lines.extend(["Chauffeur and vehicle details", chauffeur_first_name(chauffeur),
                      f"Chauffeur phone: {chauffeur.get('phone', '')}", vehicle_name,
                      f"Registration: {chauffeur.get('license_plate', '')}", ""])
    else:
        lines.extend([vehicle_name, "Your chauffeur details will follow.", ""])
    legs, wait_return = journey_stops.confirmation_legs(pickup_addr, dropoff_addr, stops)
    if wait_return:
        lines.extend(["Wait and return", ""])
    lines.extend([f"Pickup: {confirmation_pickup(pickup_addr)}", pickup_time])
    lines.extend(f"{label}: {address}" for label, address in legs)
    if flight:
        lines.append(f"Flight number: {flight}")
    if special_requests:
        lines.append(f"Special requests: {special_requests}")
    if service_type == "Open hours chauffeur service":
        lines.extend(["", "Open hours · Final fare billed after the journey."])
    else:
        lines.extend(["", *(f"{label}: £{amount:,.2f}" for label, amount in confirmation_fare(
            net_fare, parking_fee, dropoff_fee, congestion_charge, vat_amt, total_fare,
            service_type=service_type, hours_booked=hours_booked, vehicle_tier=vehicle_name
        ))])
    if not chauffeur:
        lines.extend(["", booking_pdf.CHAUFFEUR_NOTIFICATION])
    lines.extend(["", f"Amend booking: {customer_manage_url(booking_ref, customer_email)}", "",
                  "GA Chauffeur Services Limited", COMPANY_PHONE, FROM_EMAIL, COMPANY_WEBSITE])
    return "\n".join(lines)


def requested_nameboard(booking):
    match = re.search(
        r"^\s*nameboard(?:\s+(?:sign|signage|text))?\s*:\s*([^\r\n]{1,100})$",
        booking.get("special_requests") or "", re.IGNORECASE | re.MULTILINE,
    )
    text = match[1].strip() if match else ""
    return "" if text.lower() in {"none", "no", "no thanks", "n/a", "not requested", "not required"} else text


def build_arrival_email(booking, chauffeur):
    def esc(value):
        return html.escape(str(value or ""), quote=True)

    vehicle = confirmation_vehicle(chauffeur, booking["vehicle_class"])
    image = f'<img src="{esc(vehicle["image_url"])}" alt="{esc(vehicle["name"])}" width="200" style="display:block;width:100%;max-width:200px;height:auto;margin:auto;">' if vehicle.get("image_url") else ""
    pickup_time, _ = format_pickup_and_dropoff_times(booking["pickup_datetime"])
    phone = str(chauffeur.get("phone") or "").strip()
    dial = re.sub(r"[^+0-9]", "", phone)
    if dial.startswith("0"):
        dial = "+44" + dial[1:]
    wa_phone = dial.lstrip("+")
    actions = []
    if wa_phone.isdigit():
        actions = [("Call", f"tel:{dial}"), ("Text", f"sms:{dial}"), ("WhatsApp", f"https://wa.me/{wa_phone}")]
    buttons = "".join(
        f'<a href="{esc(href)}" style="display:inline-block;margin:4px 4px 0 0;background:#c9b894;'
        f'color:#121715;padding:9px 13px;border-radius:4px;text-decoration:none;font-weight:700;">{label}</a>'
        for label, href in actions
    )
    customer = booking.get("customer_name") or "Passenger"
    service = booking.get("service_type") or "Chauffeur service"
    pickup = confirmation_pickup(booking["pickup_address"]) + (f" ({booking['pickup_unit']})" if booking.get("pickup_unit") else "")
    destination = booking["dropoff_address"]
    nameboard = requested_nameboard(booking)
    subject = f"Your chauffeur has arrived · {booking['confirmation_code']}"
    text = (f"Dear {customer},\n\nYour chauffeur has arrived.\n\nPickup: {pickup}\n"
            f"Scheduled pickup: {pickup_time}\nDestination: {destination}\nService: {service}\n"
            f"{vehicle['name']} · {chauffeur_first_name(chauffeur)}\n"
            + (f"Nameboard: {nameboard}\n" if nameboard else "")
            + (f"Chauffeur phone: {phone}\n" if phone else "")
            + "".join(f"{label}: {href}\n" for label, href in actions))
    markup = f"""
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your chauffeur has arrived</title></head>
<body style="margin:0;padding:12px;background:#121715;color:#f1f3ee;font:15px/1.45 Arial,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;margin:auto;background:#171f1b;border:1px solid #49564d;border-radius:8px;">
    <tr><td style="padding:16px;text-align:center;color:#c9b894;font:23px Georgia,serif;border-bottom:1px solid #49564d;">GA Chauffeurs</td></tr>
    <tr><td style="padding:16px;">
      <p style="margin:0 0 8px;">Dear {esc(customer)},</p>
      <h1 style="font-size:20px;margin:0 0 14px;">Your chauffeur has arrived</h1>
      <p style="margin:4px 0;"><strong>Pickup</strong> · {esc(pickup)}</p>
      <p style="margin:4px 0;">{esc(pickup_time)}</p>
      <p style="margin:4px 0;"><strong>Destination</strong> · {esc(destination)}</p>
      <p style="margin:4px 0 12px;"><strong>Service</strong> · {esc(service)}</p>
      {f"<p><strong>Nameboard</strong> · {esc(nameboard)}</p>" if nameboard else ""}
      <div style="padding:8px;background:#fff;border-radius:5px;text-align:center;">
        {image}
      </div>
      <p style="margin:10px 0 2px;">{esc(vehicle['name'])} · {esc(chauffeur_first_name(chauffeur))}</p>
      <p style="margin:0 0 4px;">{esc(phone)}</p>
      {buttons}
    </td></tr>
  </table>
</body></html>"""
    return subject, markup, text


def build_owner_booking_alert_html(booking_ref, customer_name, customer_phone, customer_email, pickup_addr, dropoff_addr, pickup_dt, vehicle_tier, net_fare, vat_amt, total_fare, service_type="Airport Transfer", passengers=1, large_cases=0, medium_cases=0, hand_luggage=0, flight=None, special_requests="", parking_fee=0.0, dropoff_fee=0.0, congestion_charge=0.0, card_brand=None, card_last4=None, card_auth_code=None, payment_status="PRE_AUTHORIZED", source="WEBSITE_GACHAUFFEURS", duration_min=0, hours_booked=0, distance_mi=0.0):
    tier_key = normalize_vehicle_tier(vehicle_tier)
    vehicle_info = VEHICLE_CONFIGS.get(tier_key, VEHICLE_CONFIGS["mercedes_s_class"])
    vehicle_img_url = vehicle_info.get("image_url", "https://gachauffeurs.co.uk/assets/fleet/sclass-front.png")
    pickup_display, dropoff_display = format_pickup_and_dropoff_times(
        pickup_dt, duration_min=duration_min, hours_booked=hours_booked, distance_mi=distance_mi, service_type=service_type
    )
    clean_phone = re.sub(r"[^0-9+]", "", str(customer_phone or ""))
    wa_phone = clean_phone.lstrip("+")
    source_label = "Website (gachauffeurs.co.uk)" if "WEBSITE" in str(source or "").upper() else "Dispatch Console (dispatch.gachauffeurs.co.uk)"
    auth_badge = (
        "CORPORATE ACCOUNT — BILLED BY INVOICE"
        if payment_status == "CORPORATE_INVOICE" or "CORPORATE" in str(card_brand or "").upper()
        else (
            f"PRE-AUTHORISED: {card_brand or 'Card'} •••• {card_last4} (Ref: {card_auth_code or 'VERIFIED'})"
            if card_last4 else payment_status.replace("_", " ")
        )
    )
    return f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"><title>New Booking Alert {booking_ref}</title></head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; background-color: #0e1311; color: #edf0ea; margin: 0; padding: 20px;">
      <table width="100%" border="0" cellspacing="0" cellpadding="0" style="max-width: 620px; margin: 0 auto; background-color: #171f1b; border: 2px solid #c9b894; border-radius: 8px; overflow: hidden;">
        <tr>
          <td style="background-color: #121715; padding: 20px 30px; border-bottom: 1px solid #2e3b33;">
            <span style="background: #4ade80; color: #09140e; font-size: 11px; font-weight: 800; padding: 4px 10px; border-radius: 4px; text-transform: uppercase; letter-spacing: .1em;">New Booking Alert</span>
            <span style="color: #aab5ae; font-size: 12px; margin-left: 10px;">Source: {source_label}</span>
            <h2 style="margin: 12px 0 4px 0; color: #c9b894; font-family: Georgia, serif; font-size: 24px;">{booking_ref} — £{float(total_fare):.2f} GBP</h2>
            <p style="margin: 0; color: #ffffff; font-size: 14px;"><strong>{customer_name}</strong> • {vehicle_info['name']}</p>
          </td>
        </tr>
        <tr>
          <td style="padding: 24px 30px;">
            <div style="background-color: #ffffff; border: 2px solid #c9b894; border-radius: 8px; padding: 14px 18px; margin-bottom: 20px; text-align: center;">
              <img src="{vehicle_img_url}" alt="{vehicle_info['name']}" style="max-width: 240px; width: 100%; height: auto; display: block; margin: 0 auto 8px auto;">
              <div style="font-family: Georgia, serif; font-size: 18px; color: #171c1c; font-weight: bold;">{vehicle_info['name']}</div>
            </div>

            <h3 style="color: #c9b894; font-size: 12px; text-transform: uppercase; letter-spacing: .14em; margin: 0 0 10px 0;">1. Passenger Contact Details</h3>
            <table width="100%" style="background: #121715; border: 1px solid #2e3b33; border-radius: 6px; padding: 14px; margin-bottom: 20px;">
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Passenger Name:</td>
                <td style="text-align: right; color: #ffffff; font-size: 14px; font-weight: bold;">{customer_name}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Mobile Phone:</td>
                <td style="text-align: right; font-size: 14px;">
                  <a href="tel:{clean_phone}" style="color: #c9b894; font-weight: bold; text-decoration: none;">{customer_phone}</a>
                  &nbsp;•&nbsp;
                  <a href="https://wa.me/{wa_phone}" style="color: #4ade80; font-weight: bold; text-decoration: none;">WhatsApp ↗</a>
                </td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Email Address:</td>
                <td style="text-align: right; font-size: 13px;"><a href="mailto:{customer_email}" style="color: #38bdf8; text-decoration: none;">{customer_email}</a></td>
              </tr>
            </table>

            <h3 style="color: #c9b894; font-size: 12px; text-transform: uppercase; letter-spacing: .14em; margin: 0 0 10px 0;">2. Journey, Vehicle &amp; Luggage</h3>
            <table width="100%" style="background: #121715; border: 1px solid #2e3b33; border-radius: 6px; padding: 14px; margin-bottom: 20px;">
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Service Type:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px; font-weight: 600;">{service_type}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Pickup Date &amp; Time:</td>
                <td style="text-align: right; color: #c9b894; font-size: 14px; font-weight: bold;">{pickup_display}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Estimated Drop-off:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">{dropoff_display}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Pickup Location:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px; font-weight: 600;">{pickup_addr}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Drop-off Location:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px; font-weight: 600;">{dropoff_addr}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Vehicle Selected:</td>
                <td style="text-align: right; color: #c9b894; font-size: 14px; font-weight: bold;">{vehicle_info['name']}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Passengers &amp; Luggage:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">{passengers} Pax • {format_luggage_summary(large_cases, medium_cases, hand_luggage, tier_key)}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Flight Number:</td>
                <td style="text-align: right; color: #38bdf8; font-size: 13px;">{flight or 'None'}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Special Requests:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">{special_requests or 'None'}</td>
              </tr>
            </table>

            <h3 style="color: #c9b894; font-size: 12px; text-transform: uppercase; letter-spacing: .14em; margin: 0 0 10px 0;">3. Payment &amp; Fee Breakdown</h3>
            <table width="100%" style="background: #121715; border: 1px solid #2e3b33; border-radius: 6px; padding: 14px; margin-bottom: 20px;">
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Card / Payment Status:</td>
                <td style="text-align: right; color: #4ade80; font-size: 13px; font-weight: bold;">{auth_badge}</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Base Fare (Net):</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">£{float(net_fare):.2f} GBP</td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">Parking / Drop-off / Congestion:</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">
                  Parking £{float(parking_fee or 0):.2f} • Drop-off £{float(dropoff_fee or 0):.2f} • Congestion £{float(congestion_charge or 0):.2f}
                </td>
              </tr>
              <tr>
                <td style="color: #aab5ae; font-size: 13px; padding: 4px 0;">VAT (20%):</td>
                <td style="text-align: right; color: #ffffff; font-size: 13px;">£{float(vat_amt):.2f} GBP</td>
              </tr>
              <tr>
                <td style="color: #c9b894; font-size: 14px; font-weight: bold; padding-top: 8px; border-top: 1px solid #2e3b33;">Total:</td>
                <td style="text-align: right; color: #c9b894; font-size: 18px; font-weight: bold; padding-top: 8px; border-top: 1px solid #2e3b33;">£{float(total_fare):.2f} GBP</td>
              </tr>
            </table>

            <div style="text-align: center; margin-top: 20px;">
              <a href="https://dispatch.gachauffeurs.co.uk" style="background: #c9b894; color: #121715; text-decoration: none; font-weight: 700; font-size: 13px; padding: 12px 24px; border-radius: 4px; display: inline-block;">
                Open Dispatch Console (Allocate Chauffeur) ↗
              </a>
            </div>
          </td>
        </tr>
        <tr>
          <td style="background-color: #121715; padding: 18px 30px; text-align: center; border-top: 1px solid #2e3b33; color: #aab5ae; font-size: 12px; line-height: 1.6;">
            <strong style="color: #edf0ea;">GA Chauffeur Services Limited</strong><br>
            Direct Line: <a href="tel:{COMPANY_PHONE}" style="color: #c9b894; text-decoration: none;">{COMPANY_PHONE}</a> • Email: <a href="mailto:{FROM_EMAIL}" style="color: #c9b894; text-decoration: none;">{FROM_EMAIL}</a> • Website: <a href="{COMPANY_WEBSITE}" style="color: #c9b894; text-decoration: none;">gachauffeurs.co.uk</a>
          </td>
        </tr>
      </table>
    </body>
    </html>
    """

DEFAULT_INVOICE2GO_WEBHOOK_URL = "https://hooks.zapier.com/hooks/catch/29373772/49nb043/"

def get_invoice2go_webhook_url():
    env_url = os.environ.get("INVOICE2GO_WEBHOOK_URL", "").strip()
    if env_url:
        return env_url
    try:
        saved = (db.get_setting("invoice2go_webhook_url", "") or "").strip()
        if saved:
            return saved
    except Exception:
        pass
    return DEFAULT_INVOICE2GO_WEBHOOK_URL


def send_invoice2go_webhook(booking, invoice_number, net_fare, parking_fee, dropoff_fee, congestion_charge, vat_amount, total_fare, notes="", trigger_event="INVOICE_ISSUED"):
    webhook_url = get_invoice2go_webhook_url()
    if not webhook_url or not webhook_url.startswith("http"):
        return False, "No Invoice2go/Zapier webhook URL configured"

    tier_key = normalize_vehicle_tier(booking.get("vehicle_class", "mercedes_s_class"))
    vehicle_info = VEHICLE_CONFIGS.get(tier_key, VEHICLE_CONFIGS["mercedes_s_class"])
    issue_date = datetime.now().strftime("%Y-%m-%d")
    item_desc = f"{booking.get('service_type', 'Chauffeur Journey')} ({vehicle_info['name']}) — {booking.get('pickup_address')} to {booking.get('dropoff_address')} on {booking.get('pickup_datetime')}"
    subtotal_ex_vat = round(float(net_fare or 0) + float(parking_fee or 0) + float(dropoff_fee or 0) + float(congestion_charge or 0), 2)

    payload = {
        "event": trigger_event,
        "invoice_number": invoice_number,
        "booking_reference": booking.get("confirmation_code"),
        "issue_date": issue_date,
        "company_name": "GA Chauffeur Services Limited",
        "company_number": "11136878",
        "currency": "GBP",
        "client_name": booking.get("customer_name"),
        "client_email": booking.get("customer_email"),
        "client_phone": booking.get("customer_phone"),
        "item_name": f"Chauffeur Service ({booking.get('confirmation_code')}) — {vehicle_info['name']}",
        "item_description": item_desc,
        "unit_price_ex_vat": subtotal_ex_vat,
        "unit_price_inc_vat": round(float(total_fare or 0), 2),
        "tax_rate": 20.0,
        "vat_amount": round(float(vat_amount or 0), 2),
        "total_gbp": round(float(total_fare or 0), 2),
        "client": {
            "name": booking.get("customer_name"),
            "email": booking.get("customer_email"),
            "phone": booking.get("customer_phone"),
            "is_corporate_account": is_corporate_account_email(booking.get("customer_email")) or booking.get("payment_status") == "CORPORATE_INVOICE"
        },
        "journey": {
            "service_type": booking.get("service_type"),
            "pickup_datetime": booking.get("pickup_datetime"),
            "pickup_address": booking.get("pickup_address"),
            "dropoff_address": booking.get("dropoff_address"),
            "vehicle": vehicle_info["name"],
            "passengers": booking.get("passenger_count", 1),
            "flight_number": booking.get("flight_number") or ""
        },
        "line_items": [
            {
                "name": f"Chauffeur Journey ({vehicle_info['name']}) — {booking.get('pickup_address')} to {booking.get('dropoff_address')}",
                "quantity": 1,
                "unit_price": round(float(net_fare or 0), 2),
                "tax_rate": 20.0
            }
        ] + ([{
            "name": "Airport Parking & Meet/Greet",
            "quantity": 1,
            "unit_price": round(float(parking_fee), 2),
            "tax_rate": 20.0
        }] if float(parking_fee or 0) > 0 else []) + ([{
            "name": "Airport Drop-off Fee",
            "quantity": 1,
            "unit_price": round(float(dropoff_fee), 2),
            "tax_rate": 20.0
        }] if float(dropoff_fee or 0) > 0 else []) + ([{
            "name": "London Congestion Charge (No VAT)",
            "quantity": 1,
            "unit_price": round(float(congestion_charge), 2),
            "tax_rate": 0.0
        }] if float(congestion_charge or 0) > 0 else []),
        "totals": {
            "net_fare": round(float(net_fare or 0), 2),
            "parking_fee": round(float(parking_fee or 0), 2),
            "dropoff_fee": round(float(dropoff_fee or 0), 2),
            "congestion_charge": round(float(congestion_charge or 0), 2),
            "vat_amount": round(float(vat_amount or 0), 2),
            "total_gbp": round(float(total_fare or 0), 2)
        },
        "payment_status": booking.get("payment_status", "CORPORATE_INVOICE"),
        "notes": notes or booking.get("special_requests") or ""
    }

    try:
        data_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=data_bytes,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "GAChauffeurs-Invoice2go-Bridge/1.0"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=8, context=_get_ssl_context()) as resp:
            return (200 <= resp.status < 300), f"Sent to Invoice2go webhook (HTTP {resp.status})"
    except Exception as e:
        return False, f"Webhook error: {e}"


def _resolve_booking_coords(address, raw_lat=None, raw_lng=None, fallback=None):
    """Return explicit payload coordinates if valid, else geocode the address (never random Heathrow fallback)."""
    try:
        if raw_lat not in (None, "") and raw_lng not in (None, ""):
            lat_f, lng_f = float(raw_lat), float(raw_lng)
            if math.isfinite(lat_f) and math.isfinite(lng_f) and -90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0:
                return lat_f, lng_f
    except (TypeError, ValueError):
        pass
    addr = str(address or "").strip()
    if addr.lower() == "as directed" and fallback:
        return fallback
    if addr:
        pt = extra_stops_pricing._approx_coords(addr, os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip())
        if pt:
            return float(pt[0]), float(pt[1])
    return None, None


class DispatchRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def security_request_context(self):
        try:
            _security_context.ip = dispatch_security.client_ip(self.headers, self.client_address[0])
        except ValueError:
            _security_context.ip = ""

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        frame_hosts = "'self' https://gachauffeurs.co.uk https://www.gachauffeurs.co.uk https://dispatch.gachauffeurs.co.uk"
        raw_path = (self.path or "")
        path_only = raw_path.split("?")[0].lower()
        # Allow inline PDF rendering in Safari / macOS WKWebView iframes on invoice views
        allow_pdf_embed = path_only == "/invoices.html" or path_only.startswith("/api/dispatch/invoices/")
        obj_src = "'self'" if allow_pdf_embed else "'none'"
        self.send_header("Content-Security-Policy", f"object-src {obj_src}; base-uri 'self'; frame-ancestors {frame_hosts}")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(self)")
        if (self.path or "").startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        if path_only in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/chauffeur-touch-v2.png"):
            self.send_header("Cache-Control", "public, max-age=3600")
        elif ("?v=" in raw_path and path_only.endswith((".js", ".css"))) or path_only.endswith((".png", ".jpg", ".webp", ".svg", ".ico")):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        elif path_only.endswith((".html", ".js", ".css", "/")) or path_only in ("", "/"):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def log_message(self, format, *args):
        sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {self.command} {urlparse(self.path).path}\n")

    def send_json(self, data, status_code=200, *, cache_control=None):
        body = json.dumps(data, default=str).encode("utf-8")
        headers = getattr(self, "headers", None)
        use_gzip = len(body) > 512 and headers and "gzip" in (headers.get("Accept-Encoding") or "").lower()
        if use_gzip:
            body = gzip.compress(body, compresslevel=5)
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        if cache_control:
            self.send_header("Cache-Control", cache_control)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
        self.end_headers()

    def serve_arrival_video(self, path):
        target = os.path.join(WEBSITE_DIR, path.lstrip("/"))
        with open(target, "rb") as video:
            size = os.fstat(video.fileno()).st_size
            start, end = 0, size - 1
            status = 200
            range_header = self.headers.get("Range", "")
            requested_range = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", range_header)
            if requested_range and any(requested_range.groups()):
                first, last = requested_range.groups()
                if first:
                    start = int(first)
                    end = min(int(last), end) if last else end
                else:
                    start = max(0, size - int(last))
                if start >= size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

            remaining = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(remaining))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()

            video.seek(start)
            try:
                while remaining:
                    chunk = video.read(min(remaining, 65536))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def serve_website_file(self, path):
        if path in ("/assets/chauffeur-arrival.mp4", "/assets/chauffeur-arrival-ga.mp4", "/assets/vclass-arrival.mp4", "/assets/chauffeur-arrival-original.mp4"):
            self.serve_arrival_video(path)
            return
        rel_path = path.lstrip("/")
        if not rel_path or rel_path == "":
            target = os.path.join(WEBSITE_DIR, "index.html")
        else:
            target = os.path.join(WEBSITE_DIR, rel_path)
            if os.path.isdir(target):
                target = os.path.join(target, "index.html")
            elif not os.path.exists(target):
                if os.path.exists(os.path.join(WEBSITE_DIR, rel_path, "index.html")):
                    target = os.path.join(WEBSITE_DIR, rel_path, "index.html")
                elif os.path.exists(target + ".html"):
                    target = target + ".html"

        if not os.path.isfile(target):
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<!DOCTYPE html><html><head><title>404 Not Found</title></head><body><h1>404 Not Found - GA Chauffeur Services</h1><p><a href='/'>Return to Home</a></p></body></html>")
            return

        ext = os.path.splitext(target)[1].lower()
        mime = MIME_TYPES.get(ext, "application/octet-stream")

        try:
            with open(target, "rb") as f:
                content = f.read()
            headers = getattr(self, "headers", None)
            use_gzip = (
                ext in (".html", ".js", ".css", ".json", ".svg", ".txt", ".xml")
                and len(content) > 1024
                and headers
                and "gzip" in (headers.get("Accept-Encoding") or "").lower()
            )
            if use_gzip:
                content = gzip.compress(content, compresslevel=5)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Access-Control-Allow-Origin", "*")
            if ext in (".png", ".webp", ".jpg", ".svg", ".ico"):
                self.send_header("Cache-Control", "public, max-age=86400")
            else:
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(content)
        except Exception as e:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(f"Error serving file: {e}".encode("utf-8"))

    def serve_apple_touch_icon(self, *, head_only=False):
        filename = "chauffeur-touch-v2.png" if urlparse(self.path).path == "/chauffeur-touch-v2.png" else "driver-icon-180.png"
        with open(os.path.join(STATIC_DIR, filename), "rb") as image:
            body = image.read()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_HEAD(self):
        if urlparse(self.path).path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/chauffeur-touch-v2.png"):
            self.serve_apple_touch_icon(head_only=True)
            return
        super().do_HEAD()

    def do_GET(self):
        self.security_request_context()
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        host = self.headers.get("Host", "").lower().split(":")[0]
        is_dispatch = (
            host.startswith("dispatch.")
            or "dispatch" in host
            or host in ("localhost", "127.0.0.1")
            or host.startswith("192.168.")
        )

        if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/chauffeur-touch-v2.png"):
            self.serve_apple_touch_icon()
            return

        # Public Customer Self-Service Edit Booking Page (available on both website and dispatch domain)
        if path.rstrip("/") == "/manage-booking":
            self.handle_serve_manage_booking_page()
            return

        if path == "/api/public/booking":
            self.handle_public_get_booking(query)
            return

        # Public Email Open Tracking Pixel (1x1 transparent GIF)
        email_track_match = re.fullmatch(r"/api/email-track/([A-Za-z0-9_-]{8,80})\.gif", path)
        if email_track_match:
            token = email_track_match.group(1)
            try:
                record_email_tracking_event("opened", tracking_token=token)
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Type", "image/gif")
            self.send_header("Content-Length", str(len(TRACKING_PIXEL_GIF)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(TRACKING_PIXEL_GIF)
            return

        # Dedicated Standalone Chauffeur Driver App (available on both dispatch and website domain)
        if path.rstrip("/") == "/driver" or path == "/driver.html":
            self.handle_serve_driver_app()
            return

        if path == "/driver-manifest.json":
            self.handle_serve_driver_manifest()
            return

        if path == "/api/driver/me":
            self.handle_driver_me(query)
            return

        if path == "/api/driver-messages":
            if not check_auth(self.headers, query):
                self.send_json({"error": "Unauthorized"}, 401)
                return
            self.handle_get_driver_messages(query)
            return

        if path in ("/journey-stops.js", "/ga-phone-push.js", "/assets/ga-logo.png"):
            self.serve_website_file(path)
            return

        # If on website host and not an API route, serve website static files directly
        if not is_dispatch and not path.startswith("/api/"):
            if path in ("/dispatch", "/dispatch/", "/admin"):
                if not check_auth(self.headers, query):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(LOGIN_PAGE_HTML.encode("utf-8"))
                    return
                self.path = "/index.html"
                super().do_GET()
                return

            self.serve_website_file(path)
            return

        # Logout endpoint
        if path == "/api/logout":
            self.send_response(302)
            dispatch_security.logout(self.headers)
            self.send_header("Set-Cookie", dispatch_security.cookie("",0))
            self.send_header("Set-Cookie", "ga_dispatch_auth=; Path=/; Max-Age=0")
            self.send_header("Location", "/?logged_out=1")
            self.end_headers()
            return

        if path == "/invoice-pay":
            self.handle_invoice_payment_page(query)
            return

        # Check authentication for private endpoints
        if not is_public_request("GET", path):
            if not check_auth(self.headers, query):
                if path in ("/", "/index.html", "") or not path.startswith("/api/"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    page = LOGIN_PAGE_HTML
                    if path == "/invoices.html":
                        page = page.replace('<title>Private Dispatch Portal | GA Chauffeurs</title>',
                                            '<title>Sign in to GA Invoicing</title>')
                        page = page.replace('/chauffeur-touch-v2.png', '/invoices-icon-180.png')
                        page = page.replace('/manifest.json?v=dispatch-icon-2', '/invoices-app.webmanifest')
                        page = page.replace('<div class="form-group">', '<input type="hidden" name="return_to" value="/invoices.html"><div class="form-group">', 1)
                        page = page.replace("window.location.replace('/?auth_token='", "window.location.replace('/invoices.html?auth_token='")
                    self.wfile.write(page.encode("utf-8"))
                    return
                else:
                    self.send_json({"error": "Unauthorized. GA Dispatch is private."}, 401)
                    return

        # Admin-only guard for Invoices, Reports, Users, and Audit Logs
        admin_only_get = (
            path in ("/invoices.html", "/reports.html")
            or path.startswith("/api/dispatch/invoices")
            or path.startswith("/api/dispatch/reports")
            or path.startswith("/api/dispatch/users")
            or path.startswith("/api/dispatch/audit-logs")
            or path == "/api/dispatch/backup"
            or path == "/api/settings/whatsapp"
        )
        if admin_only_get and not is_admin_request(self.headers, query):
            if path.startswith("/api/"):
                self.send_json({"error": "Admin login required for Reports, Invoicing, and Users."}, 403)
            else:
                self.send_response(302)
                self.send_header("Location", "/?admin_required=1")
                self.end_headers()
            return

        if path == "/api/settings/whatsapp":
            cfg = whatsapp_notify.get_config(db.get_setting)
            self.send_json({
                "configured": bool(cfg["access_token"] and cfg["phone_number_id"]),
                "phone_number_id": cfg["phone_number_id"],
                "template_name": cfg["template_name"],
                "template_lang": cfg["template_lang"],
                "api_version": cfg["api_version"],
                "send_mode": cfg["send_mode"],
            }, cache_control="no-store")
            return

        if path == "/api/dispatch/users":
            with db.get_connection() as conn:
                rows = conn.execute(
                    "SELECT id, username, display_name, role, active, created_at, deleted_at FROM dispatch_users ORDER BY active DESC, id ASC"
                ).fetchall()
            users = [{"id": 0, "username": DISPATCH_ADMIN_USER, "display_name": "Admin (Primary)", "role": "admin", "active": 1, "builtin": True, "created_at": "", "deleted_at": None}]
            users.extend(dict(r) for r in rows)
            self.send_json({"users": users}, cache_control="no-store")
            return

        if path == "/api/dispatch/audit-logs":
            user_filter = (query.get("username") or [""])[0].strip().lower()
            action_filter = (query.get("action") or [""])[0].strip().upper()
            search_q = (query.get("q") or [""])[0].strip().lower()
            with db.get_connection() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM user_audit_logs ORDER BY id DESC LIMIT 500"
                ).fetchall()]
                deleted_map = {
                    r["username"].lower(): r["deleted_at"]
                    for r in conn.execute("SELECT username, deleted_at FROM dispatch_users WHERE deleted_at IS NOT NULL").fetchall()
                }
                all_actors = sorted({(r["username"], r["display_name"], bool(deleted_map.get(r["username"].lower()))) for r in rows})
            filtered = []
            for r in rows:
                r["user_deleted"] = bool(deleted_map.get((r.get("username") or "").lower()))
                if user_filter and (r.get("username") or "").lower() != user_filter:
                    continue
                if action_filter and (r.get("action") or "").upper() != action_filter:
                    continue
                if search_q:
                    hay = " ".join(str(r.get(k) or "") for k in ("username", "display_name", "action", "target_ref", "details")).lower()
                    if search_q not in hay:
                        continue
                filtered.append(r)
            self.send_json({
                "logs": filtered,
                "actors": [{"username": u, "display_name": d, "deleted": del_flag} for u, d, del_flag in all_actors],
            }, cache_control="no-store")
            return

        if path == "/api/dispatch/reports/financial":
            period = (query.get("period") or ["month"])[0]
            year = (query.get("year") or [None])[0]
            quarter = (query.get("quarter") or [None])[0]
            month = (query.get("month") or [None])[0]
            half = (query.get("half") or [None])[0]
            with db.get_connection() as conn:
                report = dispatch_reports.build_financial_report(conn, period=period, year=year, quarter=quarter, month=month, half=half)
            self.send_json(report, cache_control="no-store")
            return

        if path == "/api/dispatch/reports/pdf":
            period = (query.get("period") or ["month"])[0]
            year = (query.get("year") or [None])[0]
            quarter = (query.get("quarter") or [None])[0]
            month = (query.get("month") or [None])[0]
            half = (query.get("half") or [None])[0]
            with db.get_connection() as conn:
                report = dispatch_reports.build_financial_report(conn, period=period, year=year, quarter=quarter, month=month, half=half)
            pdf_bytes = dispatch_reports.build_report_pdf(report)
            safe_label = re.sub(r"[^A-Za-z0-9_-]+", "-", report["summary"]["period_label"]).strip("-") or "report"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="GA-Report-{safe_label}.pdf"')
            self.send_header("Content-Length", str(len(pdf_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(pdf_bytes)
            return

        if path == "/api/dispatch/reports/jobs":
            q_str = (query.get("q") or [""])[0]
            with db.get_connection() as conn:
                jobs = dispatch_reports.search_jobs_report(conn, q_str)
            self.send_json({"jobs": jobs, "count": len(jobs)}, cache_control="no-store")
            return

        if path == "/api/dispatch/reports/job-detail":
            bid = (query.get("id") or [""])[0].strip()
            with db.get_connection() as conn:
                detail = dispatch_reports.job_audit_detail(conn, bid, maps_key=GOOGLE_PLACES_BROWSER_KEY)
            if not detail:
                self.send_json({"error": "Job not found."}, 404)
                return
            self.send_json(detail, cache_control="no-store")
            return

        if path == "/api/dispatch/reports/job-snapshot-pdf":
            bid = (query.get("id") or [""])[0].strip()
            with db.get_connection() as conn:
                detail = dispatch_reports.job_audit_detail(conn, bid, maps_key=GOOGLE_PLACES_BROWSER_KEY)
            if not detail:
                self.send_json({"error": "Job not found."}, 404)
                return
            pdf_bytes = dispatch_reports.build_job_snapshot_pdf(detail)
            b = detail["booking"]
            ref = re.sub(r"[^A-Za-z0-9_-]+", "-", str(b.get("confirmation_code") or b.get("id") or "job")).strip("-")
            pickup_day = re.sub(r"[^0-9-]+", "", str(b.get("pickup_datetime") or "")[:10]) or datetime.now().strftime("%Y-%m-%d")
            filename = f"GA-Job-{ref}-{pickup_day}-GPS-Tracking-Log.pdf"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(pdf_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(pdf_bytes)
            return

        if path == "/api/emails/queued":
            with db.get_connection() as conn:
                self.send_json({"queued_emails": list_active_queued_emails(conn)}, cache_control="no-store")
            return

        if path == "/api/dispatch/fleet":
            with db.get_connection() as conn:
                profiles = conn.execute("""SELECT id,name,phone,email,pco_license,call_sign,docs_verified,fleet_vehicle_id,photo_jpeg
                                          FROM chauffeurs WHERE archived_at IS NULL ORDER BY call_sign""").fetchall()
                vehicles = conn.execute("SELECT * FROM fleet_vehicles ORDER BY license_plate").fetchall()
            self.send_json({"chauffeurs": [dict(row) for row in profiles], "vehicles": [dict(row) for row in vehicles]},
                           cache_control="no-store")
            return

        if path == "/api/dispatch/invoices":
            with db.get_connection() as conn:
                result = {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id DESC")]
                          for table in ("invoice_clients", "invoice_items")}
                rows = conn.execute("""SELECT i.*, b.status AS booking_status,
                                      b.confirmation_code AS booking_reference FROM invoices i
                                      LEFT JOIN bookings b ON b.id=i.booking_id ORDER BY i.id DESC""").fetchall()
                result["invoices"] = [dispatch_invoices.annotate(conn, row) for row in rows]
                result["payment_details"] = dispatch_invoices.preferences(conn)
            result["today"] = dispatch_invoices.today().isoformat()
            self.send_json(result, cache_control="no-store")
            return

        invoice_print = re.fullmatch(r"/api/dispatch/invoices/([0-9]+)/(print|pdf)", path)
        if invoice_print:
            with db.get_connection() as conn:
                row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_print[1],)).fetchone()
                invoice = dispatch_invoices.annotate(conn, row) if row else None
                settings = dispatch_invoices.preferences(conn)
            if not invoice:
                self.send_json({"error": "Invoice not found."}, 404)
                return
            effective = dispatch_invoices.profile_settings(settings, invoice.get("payment_profile") or "primary")
            link = (effective.get("card_link") or invoice_card_url(invoice)
                    if invoice["delivery"] == "sent" and not invoice["archived_at"] and invoice["balance_pence"]
                    else "")
            is_pdf = invoice_print[2] == "pdf"
            is_download = str(query.get("download", [""])[0]).strip() in ("1", "true", "yes")
            body = invoice_pdf.build(invoice, settings, link) if is_pdf else dispatch_invoices.markup(
                invoice, printable=True, payment_details=settings, card_link=link).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf" if is_pdf else "text/html; charset=utf-8")
            if is_pdf:
                disp = "attachment" if is_download else "inline"
                self.send_header("Content-Disposition", f'{disp}; filename="{dispatch_invoices.number(invoice["id"])}.pdf"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/dispatch/live-locations":
            with db.get_connection() as conn:
                out = compute_live_locations(conn)
            self.send_json({"chauffeurs": out,
                            "maps_key": GOOGLE_PLACES_BROWSER_KEY}, cache_control="no-store")
            return

        if path == "/api/dispatch/live-route":
            booking_id = query.get("id", [""])[0]
            with db.get_connection() as conn:
                trip = conn.execute("""
                    SELECT b.pickup_address, b.dropoff_address, b.stops, b.status, l.latitude, l.longitude
                    FROM bookings b LEFT JOIN chauffeur_live_locations l
                      ON l.chauffeur_id = b.chauffeur_id
                      AND (l.booking_id = b.id OR (l.booking_id IS NULL AND l.updated_at >= ?))
                    WHERE b.id = ? AND b.status IN ('EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF')
                """, (time.time() - 300, booking_id)).fetchone()
            if not trip:
                self.send_json({"error": "No live journey for this vehicle."}, 404)
                return
            try:
                pickup = quote_service.normalize_address(trip["pickup_address"])
                dropoff = quote_service.normalize_address(trip["dropoff_address"])
                stops = [quote_service.normalize_address(stop) for stop in journey_stops.load(trip["stops"])]
                if dropoff.casefold() in ("", "as directed"):
                    return_stop = None
                else:
                    stops, return_stop = journey_stops.split_return_stop(pickup, stops)
                is_return = trip["status"] == "NEXT_STOP" and bool(return_stop) and dropoff.casefold() not in ("", "as directed")
                moving = trip["status"] in ("EN_ROUTE", "ON_BOARD", "NEXT_STOP")
                if moving and trip["latitude"] is None:
                    self.send_json({"path": [], "waiting_for_gps": True}, cache_control="no-store")
                    return
                origin = {"lat": trip["latitude"], "lng": trip["longitude"]} if moving else pickup
                if trip["status"] == "EN_ROUTE":
                    destination, stops = pickup, []
                elif is_return:
                    destination, stops = return_stop, []
                elif dropoff.casefold() in ("", "as directed"):
                    if not stops:
                        self.send_json({"path": [], "as_directed": True}, cache_control="no-store")
                        return
                    destination = stops[-1]
                    stops = [] if moving else stops[:-1]
                else:
                    destination = dropoff
                    if moving:
                        stops = []
                route = quote_service.zone.driving_route(origin, destination,
                                                         os.environ["GOOGLE_MAPS_SERVER_KEY"],
                                                         stops=stops, tracking=True)
                self.send_json({**route, "return_leg": is_return, "from_vehicle": moving, "as_directed": dropoff.casefold() in ("", "as directed")}, cache_control="no-store")
            except (QuoteUnavailable, OSError, KeyError, ValueError):
                self.send_json({"error": "The journey route is temporarily unavailable."}, 503)
            return

        if path == "/api/events":
            self.handle_sse()
            return

        if path == "/api/quote-preview":
            # Private dispatch authentication above is mandatory; never whitelist this route.
            try:
                result=quote_service.issue({k:v[0] for k,v in query.items()},normalize_vehicle_tier,calculate_fare,self.client_address[0],preview=True)
                result.pop('quote_token',None)
                result['stripe_mode']='test' if STRIPE_SECRET_KEY.startswith('sk_test_') else ('live' if STRIPE_SECRET_KEY.startswith('sk_live_') else 'unknown')
                self.send_json(result)
            except quote_service.zone.QuoteUnavailable as error:
                self.send_json({'error':str(error)},400)
            except urllib.error.HTTPError as error:
                self.send_json({'error':'Google HTTP status '+str(error.code)},400)
            except Exception as error:
                self.send_json({'error':'Route verification error: '+type(error).__name__},400)
            return

        if path == "/api/flight-monitor":
            conn=db.get_connection()
            try:
                flight_monitor.schema(conn)
                rows=conn.execute("SELECT booking_id,subscription_id,state,snapshot,fetched_at FROM flight_watches").fetchall()
                watches=[]
                for row in rows:
                    item=dict(row)
                    snapshot=json.loads(item.pop('snapshot') or '{}')
                    item['flight_status']=flight_monitor.status(snapshot) if snapshot else 'Awaiting verified flight status'
                    watches.append(item)
                self.send_json({"connected": bool(flight_monitor.ready()),"watches":watches,"limit":3})
            finally:conn.close()
            return

        if path == "/api/bookings":
            self.handle_get_bookings(query)
            return

        if path == "/api/dispatch/backup":
            with db.get_connection() as conn:
                snapshot = {
                    table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
                    for table in dispatch_restore.TABLES
                }
                snapshot["fleet_profiles"] = [dict(row) for row in conn.execute(
                    "SELECT " + ", ".join(dispatch_restore.FLEET_FIELDS) + " FROM chauffeurs"
                )]
                snapshot["fleet_assignments"] = [dict(row) for row in conn.execute(
                    "SELECT id, status, active_booking_id FROM chauffeurs"
                )]
            self.send_json(snapshot)
            return

        if path == "/api/bootstrap":
            self.handle_bootstrap()
            return

        confirmation_pdf = re.fullmatch(r"/api/bookings/([^/]+)/confirmation\.pdf", path)
        if confirmation_pdf:
            self.handle_booking_confirmation_pdf(confirmation_pdf[1])
            return

        att_match = re.fullmatch(r"/api/booking-attachments/([^/]+)", path)
        if att_match:
            self.handle_serve_booking_attachment(att_match[1], query, require_driver=False)
            return

        drv_att_match = re.fullmatch(r"/api/driver/attachment/([^/]+)", path)
        if drv_att_match:
            self.handle_serve_booking_attachment(drv_att_match[1], query, require_driver=True)
            return

        bk_atts_match = re.fullmatch(r"/api/bookings/([^/]+)/attachments", path)
        if bk_atts_match:
            with db.get_connection() as conn:
                real_bid = resolve_booking_id(conn, bk_atts_match[1])
                atts = list_booking_attachments_meta(conn, real_bid) if real_bid else []
            self.send_json({"attachments": atts})
            return

        if path.startswith("/api/bookings/"):
            booking_id = path.split("/")[3]
            self.handle_get_booking(booking_id)
            return

        if path == "/api/chauffeurs":
            self.handle_get_chauffeurs(query)
            return

        if path == "/api/confirmations":
            self.handle_get_confirmations()
            return

        if path == "/api/actions":
            self.handle_get_action_logs()
            return

        if path == "/api/stats":
            self.handle_get_stats()
            return

        if path == "/api/fleet-config":
            self.send_json({"vehicles": VEHICLE_CONFIGS})
            return

        if path == "/api/settings/invoice2go":
            self.send_json({
                "ok": True,
                "webhook_url": get_invoice2go_webhook_url(),
                "corporate_emails": sorted(list(get_corporate_account_emails()))
            })
            return

        if path == "/api/stripe-config":
            self.send_json({
                "ok": True,
                "enabled": bool(STRIPE_SECRET_KEY),
                "publishable_key": STRIPE_PUBLISHABLE_KEY
            })
            return

        if path == "/api/corporate-accounts":
            self.send_json({"ok": True, "corporate_accounts": list_corporate_accounts()})
            return

        if path == "/api/corporate-check":
            email_val = query.get("email", [""])[0].strip().lower()
            corp = get_corporate_account_by_email(email_val)
            self.send_json({
                "ok": True,
                "corporate": corp is not None,
                "company_name": corp["company_name"] if corp else "",
                "email": email_val
            })
            return

        if path == "/api/place-details":
            place_id = query.get("place_id", [""])[0].strip()
            if not place_id or not re.fullmatch(r"[A-Za-z0-9_\-]+", place_id):
                self.send_json({"error": "Invalid place_id"}, 400)
                return
            try:
                p_url = f"https://places.googleapis.com/v1/places/{place_id}"
                p_req = urllib.request.Request(p_url, headers={
                    "Referer": "https://gachauffeurs.co.uk/",
                    "Origin": "https://gachauffeurs.co.uk",
                    "X-Goog-Api-Key": GOOGLE_PLACES_BROWSER_KEY,
                    "X-Goog-FieldMask": "displayName,formattedAddress,location"
                })
                with urllib.request.urlopen(p_req, timeout=5, context=_get_ssl_context()) as p_resp:
                    p_data = json.loads(p_resp.read(65536))
                disp = (p_data.get("displayName") or {}).get("text") or ""
                addr = p_data.get("formattedAddress") or ""
                loc = p_data.get("location") or {}
                full_text = f"{disp}, {addr}" if (disp and addr and disp.lower() not in addr.lower()) else (addr or disp)
                self.send_json({
                    "ok": True,
                    "display_name": disp,
                    "formatted_address": addr,
                    "full_address": full_text,
                    "lat": loc.get("latitude"),
                    "lng": loc.get("longitude")
                })
            except Exception as err:
                self.send_json({"error": str(err)}, 502)
            return

        # Retain the existing Sites-hosted Ideal Postcodes connection after migration.
        if path in ("/api/forms-config", "/api/postcode"):
            if path == "/api/forms-config":
                self.send_json({
                    "postcode": True,
                    "server_quotes": quote_service.enabled(),
                    "enquiry": is_email_delivery_configured(),
                    "booking": True
                })
                return
            postcode = re.sub(r"\s+", "", query.get("postcode", [""])[0]).upper()
            page = query.get("page", ["0"])[0]
            if not re.fullmatch(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}", postcode) or not page.isdigit() or int(page) > 20:
                self.send_json({"error": "Enter a complete UK postcode."}, 400)
                return
            cache_key = postcode + "/" + page
            cached = POSTCODE_CACHE.get(cache_key)
            if cached and cached[0] > time.time():
                self.send_json(cached[1]); return
            try:
                url = "https://ga-chauffeur-services.giovichy44.chatgpt.site/api/postcode?" + urllib.parse.urlencode({"postcode":postcode,"page":page})
                request = urllib.request.Request(url, headers={
                    "User-Agent": "GAChauffeurs-PostcodeProxy/1.0 (+https://gachauffeurs.co.uk)",
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(request, timeout=10) as response:
                    result = json.loads(response.read(200000))
                if not isinstance(result, dict) or not isinstance(result.get("addresses"), list):
                    raise ValueError("Invalid postcode response")
                if len(POSTCODE_CACHE) >= 200: POSTCODE_CACHE.clear()
                POSTCODE_CACHE[cache_key] = (time.time() + 900, result)
                self.send_json(result)
            except urllib.error.HTTPError as error:
                # Log status only: do not expose addresses, credentials or upstream bodies.
                print(f"Postcode upstream HTTP {error.code}", file=sys.stderr, flush=True)
                if error.code == 404:
                    self.send_json({"error": "No properties found. Check the postcode or enter your full address."}, 404)
                else:
                    self.send_json({"error": "House-number lookup is temporarily unavailable. Please enter the full address."}, 503)
            except Exception as error:
                print(f"Postcode upstream failure: {type(error).__name__}", file=sys.stderr, flush=True)
                self.send_json({"error": "House-number lookup is temporarily unavailable. Please enter the full address."}, 503)
            return

        if path == "/api/route-quote":
            try:
                result = quote_service.issue({key:values[0] for key,values in query.items()}, normalize_vehicle_tier, calculate_fare, self.client_address[0])
                self.send_json(result)
            except QuoteUnavailable as error:
                self.send_json({"error": _public_quote_error(error)}, 422)
            except Exception as error:
                print(f"Route quote failure: {type(error).__name__}", file=sys.stderr, flush=True)
                self.send_json({"error": _PUBLIC_QUOTE_FALLBACK_MSG}, 503)
            return

        if path == "/api/quote":
            pickup = query.get("pickup", [""])[0]
            dropoff = query.get("dropoff", [""])[0]
            if quote_service.enabled() and pickup.strip() and dropoff.strip():
                try:
                    data={key:values[0] for key,values in query.items()}
                    if 'hourly' not in str(data.get('service_type','')).lower(): data['hours']=0
                    q=quote_service.issue(data,normalize_vehicle_tier,calculate_fare,self.client_address[0])
                    q.update(net_fare=q['base_fare'],subtotal=round(q['total_fare']-q['vat_amount'],2),has_parking=q['parking_fee']>0,has_congestion=q['congestion_charge']>0)
                    self.send_json(q)
                except QuoteUnavailable as error:self.send_json({"error":_public_quote_error(error)},422)
                except Exception:self.send_json({"error":_PUBLIC_QUOTE_FALLBACK_MSG},503)
                return
            vehicle = query.get("vehicle", ["mercedes_s_class"])[0]
            service_type = query.get("service_type", [None])[0]
            hours = query.get("hours", [0])[0]
            distance = float(query.get("distance", [15.0])[0])
            fare_info = calculate_fare(vehicle, service_type, pickup, dropoff, hours, distance)
            self.send_json(fare_info)
            return

        if path == "/api/suggestions":
            q_raw = query.get("q", [""])[0].strip()
            q = q_raw.lower().replace("’", "'")
            q_norm = q.replace("'", "")
            if q and quote_service.normalize_address(q_raw) == quote_service.ONE_HYDE_PARK:
                self.send_json({"suggestions": [{
                    "title": "One Hyde Park", "subtitle": "100 Knightsbridge, London SW1X 7LJ",
                    "full_address": quote_service.ONE_HYDE_PARK, "category": "address",
                }]})
                return
            terminal_alias = re.fullmatch(r"(?:heathrow(?: airport)?|lhr)\s+(?:terminal\s*|t\s*)([2-5])", q)
            if terminal_alias:
                q = q_norm = "t" + terminal_alias[1]
            if not q:
                # Return popular top airports and luxury hotel destinations
                popular = UK_AUTOCOMPLETE_DATABASE[:6] + [i for i in UK_AUTOCOMPLETE_DATABASE if i.get("category") == "hotel"][:6]
                self.send_json({"suggestions": popular})
                return

            results = []
            for item in UK_AUTOCOMPLETE_DATABASE:
                title = item["title"].lower()
                title_norm = title.replace("'", "")
                subtitle = item["subtitle"].lower()
                code = item.get("code", "").lower()

                score = 0
                if q == code or q_norm == code or (q in ("t5", "t2", "t3", "t4") and f"terminal {q[1]}" in title):
                    score = 100
                elif q in code or q in title or q_norm in title_norm:
                    score = 60
                elif q in subtitle:
                    score = 30

                if score > 0:
                    results.append((score, item))

            results.sort(key=lambda x: x[0], reverse=True)
            matched = [item for _, item in results]

            # 1. If the user typed a UK postcode, fetch exact building/house addresses from Ideal Postcodes
            pc_clean = re.sub(r"\s+", "", q_raw).upper()
            if re.fullmatch(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}", pc_clean):
                try:
                    cache_key = pc_clean + "/0"
                    cached_pc = POSTCODE_CACHE.get(cache_key)
                    if cached_pc and cached_pc[0] > time.time():
                        pc_result = cached_pc[1]
                    else:
                        pc_url = "https://ga-chauffeur-services.giovichy44.chatgpt.site/api/postcode?" + urllib.parse.urlencode({"postcode": pc_clean, "page": "0"})
                        pc_req = urllib.request.Request(pc_url, headers={
                            "User-Agent": "GAChauffeurs-PostcodeProxy/1.0 (+https://gachauffeurs.co.uk)",
                            "Accept": "application/json",
                        })
                        with urllib.request.urlopen(pc_req, timeout=5, context=_get_ssl_context()) as pc_resp:
                            pc_result = json.loads(pc_resp.read(200000))
                        if isinstance(pc_result, dict) and isinstance(pc_result.get("addresses"), list):
                            POSTCODE_CACHE[cache_key] = (time.time() + 900, pc_result)
                    for addr in (pc_result.get("addresses") or [])[:10]:
                        parts = [p.strip() for p in addr.split(",") if p.strip()]
                        title_part = parts[0] if parts else addr
                        sub_part = ", ".join(parts[1:]) if len(parts) > 1 else addr
                        matched.append({
                            "title": title_part,
                            "subtitle": sub_part,
                            "full_address": addr,
                            "category": "address"
                        })
                except Exception:
                    pass

            # 2. Query Google Places API (New) v1 for live UK street addresses, hotels, postcodes & landmarks
            google_places_ok = False
            if len(q_raw) >= 2 and len(matched) < 12:
                try:
                    p_body = json.dumps({
                        "input": q_raw,
                        "includedRegionCodes": ["gb"]
                    }).encode("utf-8")
                    p_req = urllib.request.Request(
                        "https://places.googleapis.com/v1/places:autocomplete",
                        data=p_body,
                        headers={
                            "Content-Type": "application/json",
                            "Referer": "https://gachauffeurs.co.uk/",
                            "Origin": "https://gachauffeurs.co.uk",
                            "X-Goog-Api-Key": GOOGLE_PLACES_BROWSER_KEY,
                        },
                        method="POST"
                    )
                    with urllib.request.urlopen(p_req, timeout=4, context=_get_ssl_context()) as p_resp:
                        p_data = json.loads(p_resp.read(65536))
                    google_places_ok = True
                    for sug in (p_data.get("suggestions") or [])[:8]:
                        pred = sug.get("placePrediction") or {}
                        if not pred:
                            continue
                        place_id = pred.get("placeId") or ""
                        fmt = pred.get("structuredFormat") or {}
                        main_txt = (fmt.get("mainText") or {}).get("text") or (pred.get("text") or {}).get("text") or ""
                        sec_txt = (fmt.get("secondaryText") or {}).get("text") or ""
                        full_desc = (pred.get("text") or {}).get("text") or f"{main_txt}, {sec_txt}".strip(", ")
                        types = set(pred.get("types") or [])
                        cat = "airport" if ("airport" in types or "airport" in full_desc.lower() or "terminal" in full_desc.lower()) else (
                            "hotel" if ("lodging" in types or "hotel" in types or "hotel" in full_desc.lower()) else "address"
                        )
                        if main_txt and not any(m["title"].lower().replace("'", "") == main_txt.lower().replace("'", "") for m in matched):
                            matched.append({
                                "title": main_txt,
                                "subtitle": sec_txt or full_desc,
                                "full_address": full_desc,
                                "place_id": place_id,
                                "category": cat
                            })
                except Exception:
                    pass

            # 3. Fallback UK address suggestions via OpenStreetMap Nominatim when Google Places is unavailable
            if not google_places_ok and len(q_raw) >= 3 and len(matched) < 6:
                try:
                    nom_key = q_raw.casefold()
                    cached_nom = NOMINATIM_SUGGESTIONS_CACHE.get(nom_key)
                    if cached_nom and cached_nom[0] > time.time():
                        nom_items = cached_nom[1]
                    else:
                        nom_url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode({
                            "q": q_raw,
                            "format": "jsonv2",
                            "countrycodes": "gb",
                            "limit": "6",
                            "addressdetails": "1",
                        })
                        nom_req = urllib.request.Request(
                            nom_url,
                            headers={
                                "User-Agent": "GAChauffeurs-Dispatch/1.0 (+https://gachauffeurs.co.uk)",
                                "Accept": "application/json",
                            },
                        )
                        with urllib.request.urlopen(nom_req, timeout=4, context=_get_ssl_context()) as nom_resp:
                            nom_items = json.loads(nom_resp.read(131072))
                        if isinstance(nom_items, list):
                            if len(NOMINATIM_SUGGESTIONS_CACHE) >= 200:
                                NOMINATIM_SUGGESTIONS_CACHE.clear()
                            NOMINATIM_SUGGESTIONS_CACHE[nom_key] = (time.time() + 900, nom_items)
                        else:
                            nom_items = []
                    for item in nom_items[:6]:
                        disp = str(item.get("display_name") or "").strip()
                        if not disp:
                            continue
                        addr = item.get("address") or {}
                        road = " ".join(p for p in [addr.get("house_number"), addr.get("road")] if p).strip()
                        name = str(item.get("name") or "").strip()
                        city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("suburb") or addr.get("county") or ""
                        pc = addr.get("postcode") or ""
                        parts = []
                        if name and name.lower() != road.lower():
                            parts.append(name)
                        if road:
                            parts.append(road)
                        if city and city.lower() not in " ".join(parts).lower():
                            parts.append(city)
                        if pc and pc.lower() not in " ".join(parts).lower():
                            parts.append(pc)
                        full_addr = ", ".join(parts) if parts else disp
                        title_txt = parts[0] if parts else disp.split(",")[0].strip()
                        sub_txt = ", ".join(parts[1:]) if len(parts) > 1 else disp
                        low_full = full_addr.lower()
                        cat = "airport" if ("airport" in low_full or "terminal" in low_full) else (
                            "hotel" if ("hotel" in low_full or item.get("type") == "hotel") else "address"
                        )
                        if not any(m.get("full_address", "").casefold() == full_addr.casefold() for m in matched):
                            entry = {
                                "title": title_txt,
                                "subtitle": sub_txt,
                                "full_address": full_addr,
                                "category": cat,
                            }
                            try:
                                entry["lat"] = float(item["lat"])
                                entry["lng"] = float(item["lon"])
                            except (KeyError, TypeError, ValueError):
                                pass
                            matched.append(entry)
                except Exception:
                    pass

            self.send_json({"suggestions": matched[:12], "query": q_raw})
            return

        if path == "/api/lookup-postcode":
            pc = query.get("postcode", [""])[0].strip().upper().replace(" ", "")
            # Return town / locality heuristics
            matched_town = "Greater London"
            if pc.startswith("TW6"):
                matched_town = "Heathrow Airport, Hounslow"
            elif pc.startswith("RH6"):
                matched_town = "Gatwick Airport, Horley"
            elif pc.startswith("HA7"):
                matched_town = "Stanmore, Greater London"
            elif pc.startswith("W1K") or pc.startswith("W1J"):
                matched_town = "Mayfair, Central London"
            elif pc.startswith("SW1"):
                matched_town = "Westminster / Belgravia, London"
            elif pc.startswith("E14"):
                matched_town = "Canary Wharf, London"
            elif pc.startswith("E16"):
                matched_town = "London City Airport / Royal Docks"
            elif pc.startswith("GU14"):
                matched_town = "Farnborough Airport, Hampshire"
            elif pc.startswith("LU2"):
                matched_town = "Luton Airport, Bedfordshire"
            elif pc.startswith("CM24"):
                matched_town = "Stansted Airport, Essex"

            self.send_json({
                "postcode": pc,
                "locality": matched_town,
                "suggestions": [
                    f"Unit / House Number, {matched_town}, {pc}",
                    f"Main Entrance, {matched_town}, {pc}"
                ]
            })
            return

        if path == "/api/dispatch/push-key":
            key = dispatch_push.public_key()
            self.send_json({"key": key} if key else {"error": "Dispatch push needs to be enabled on the server."},
                           200 if key else 503)
            return

        if path == "/manifest.json":
            self.handle_serve_manifest()
            return

        if path == "/sw.js":
            self.handle_serve_sw()
            return

        if path == "/" or path == "":
            self.path = "/index.html"

        super().do_GET()

    def do_POST(self):
        self.security_request_context()
        parsed = urlparse(self.path)
        path = parsed.path

        if self.headers.get("Transfer-Encoding"):
            self.send_json({"error": "Unsupported request encoding."}, 400)
            self.close_connection = True
            return
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            content_length = -1
        limit = 32 * 1024 * 1024 if path == "/api/dispatch/restore" else 8 * 1024 * 1024
        if not 0 <= content_length <= limit:
            self.send_json({"error": "Invalid request size."}, 413)
            self.close_connection = True
            return
        # Signed provider webhooks do not use browser cookies or browser origins.
        if (path == "/api/login" or dispatch_security.read_token(self.headers)) and path not in ("/api/webhooks/resend", "/api/flight-webhook"):
            if not dispatch_security.valid_origin(self.headers):
                self.send_json({"error": "Request origin was not recognised. Reload Dispatch and try again."}, 403)
                self.close_connection = True
                return
        post_data = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            payload = json.loads(post_data.decode("utf-8")) if post_data else {}
        except Exception:
            payload = {}

        if not isinstance(payload, dict):
            self.send_json({"error": "Expected a JSON object."}, 400)
            return

        if path == "/api/flight-webhook":
            if len(post_data)>500000:
                self.send_json({"error":"Payload too large"},413);return
            conn=db.get_connection()
            try:
                flight_monitor.receive(conn,post_data,self.headers.get('x-flightbyte-signature',''))
                self.send_json({"ok":True})
            except (flight_monitor.MonitoringUnavailable,ValueError,TypeError):
                self.send_json({"error":"Webhook could not be verified"},400)
            finally:conn.close()
            return

        # Login endpoint (Public - supports both standard HTML form POST for iOS Safari Keychain & JSON API)
        if path == "/api/login":
            content_type = (self.headers.get("Content-Type") or "").lower()
            is_form_post = "application/x-www-form-urlencoded" in content_type
            if is_form_post:
                form_fields = parse_qs(post_data.decode("utf-8", errors="ignore"))
                username = (form_fields.get("username") or [""])[0].strip()
                return_to = "/invoices.html" if form_fields.get("return_to") == ["/invoices.html"] else "/"
                password = (form_fields.get("password") or [""])[0]
            else:
                username = str(payload.get("username", "")).strip()
                password = str(payload.get("password", ""))

            if not _security_context.ip:
                self.send_json({"error": "Sign-in address verification is unavailable."}, 503)
                return
            if len(username) > 120 or len(password) > 1024:
                self.send_json({"error": "Invalid sign-in details."}, 400)
                return
            if not dispatch_security.reserve_attempt(_security_context.ip,username):
                self.send_json({"error":"Too many sign-in attempts. Try again in 15 minutes."},429);return
            user = authenticate_user(username, password)
            otp=(form_fields.get("otp") or [""])[0] if is_form_post else str(payload.get("otp", ""))
            if user and not dispatch_security.totp_secret(user["username"]):
                self.send_json({"error":"Authenticator enrollment is required. Contact the administrator."},503);return
            if user and not dispatch_security.verify_totp(user["username"],otp):user=None
            if user:
                identity=security_identity(user["username"])
                if not identity:
                    self.send_json({"error":"Use your individual dispatch account."},403);return
                remember=(form_fields.get("remember")==["1"]) if is_form_post else payload.get("remember") is True
                token,session_age=dispatch_security.create_session(user,_security_context.ip,identity['version'],remember)
                with db.get_connection() as conn:
                    record_user_audit(conn, user, "USER_LOGIN", "user", user["username"], f"Signed in ({user['role']})")
                if is_form_post and return_to in ("/invoices.html", "/reports.html") and user["role"] != "admin":
                    return_to = "/"
                cookie_header = dispatch_security.cookie(token, session_age)
                if is_form_post:
                    self.send_response(303)
                    self.send_header("Set-Cookie", cookie_header)
                    self.send_header("Location", return_to)
                    self.end_headers()
                    return
                body = json.dumps({"success": True, "role": user["role"], "display_name": user["display_name"]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Set-Cookie", cookie_header)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                if is_form_post:
                    self.send_response(303)
                    self.send_header("Location", return_to + "?error=1")
                    self.end_headers()
                    return
                self.send_json({"error": "Invalid username or password"}, 401)
                return

        if path == "/api/webhooks/resend":
            if not dispatch_security.verify_resend(post_data,self.headers):
                self.send_json({"error":"Invalid webhook signature."},401);return
            if isinstance(payload, dict):
                ev_type = str(payload.get("type") or "")
                ev_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                rid = str(ev_data.get("email_id") or ev_data.get("id") or "").strip()
                if ev_type and rid:
                    record_email_tracking_event(ev_type, resend_email_id=rid, webhook_event_id=self.headers.get("svix-id"))
            self.send_json({"received": True})
            return

        if path == "/api/public/booking-amend":
            self.handle_public_booking_amend(payload)
            return

        if path == "/api/public/customer-chat":
            if len(post_data) > 8192:
                self.send_json({"error": "Message is too long."}, 413)
                return
            response, status = customer_chat.handle(payload)
            if status == 200 and payload.get("action") == "send":
                dispatch_push.notify("New message from the customer")
                broadcast_event("customer_chat", {"code": response.get("code")})
            self.send_json(response, status)
            return

        if path == "/api/driver/login":
            self.handle_driver_login(payload)
            return

        if path == "/api/driver/action":
            self.handle_driver_action(payload)
            return

        if path == "/api/driver/status":
            self.handle_driver_status(payload)
            return

        if path == "/api/driver/job-vehicle":
            self.handle_driver_job_vehicle(payload)
            return

        if path == "/api/driver/parking":
            self.handle_driver_parking(payload)
            return

        if path == "/api/driver/location":
            if not isinstance(payload, dict):
                self.send_json({"error": "Invalid location."}, 400)
                return
            token = payload.get("token")
            coordinates = [payload.get(key) for key in ("latitude", "longitude", "accuracy")]
            stop = payload.get("sharing") is False
            if not stop and (payload.get("sharing") is not True or not all(
                type(value) in (int, float) and low <= value <= high
                for value, (low, high) in zip(coordinates, ((-90, 90), (-180, 180), (0, 10000)))
            )):
                self.send_json({"error": "Invalid location."}, 400)
                return
            with db.get_connection() as conn:
                chauffeur = conn.execute(
                    "SELECT id FROM chauffeurs WHERE driver_token = ?", (token,)
                ).fetchone() if isinstance(token, str) and token else None
                if not chauffeur:
                    self.send_json({"error": "Chauffeur sign-in required."}, 401)
                    return
                if stop:
                    conn.execute("DELETE FROM chauffeur_live_locations WHERE chauffeur_id = ?", (chauffeur["id"],))
                else:
                    active_booking = conn.execute("""
                        SELECT id, status FROM bookings WHERE chauffeur_id = ?
                        AND status IN ('EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF')
                        ORDER BY CASE status WHEN 'ON_BOARD' THEN 0 WHEN 'NEXT_STOP' THEN 0
                                             WHEN 'ARRIVED' THEN 1 ELSE 2 END, updated_at DESC, id DESC
                        LIMIT 1
                    """, (chauffeur["id"],)).fetchone()
                    if payload.get("active_trip_only") is True and not active_booking:
                        self.send_json({"error": "No active journey."}, 409, cache_control="no-store")
                        return
                    heading = payload.get("heading")
                    if type(heading) not in (int, float) or not 0 <= heading < 360:
                        heading = None
                    now = time.time()
                    conn.execute("""
                        UPDATE action_logs
                        SET details = replace(details, ' No recent GPS fix at the time of this action.', ?),
                            lat = COALESCE(lat, ?),
                            lng = COALESCE(lng, ?)
                        WHERE chauffeur_id = ? AND action = 'EN_ROUTE_PICKUP'
                          AND details LIKE '% No recent GPS fix at the time of this action.'
                          AND timestamp >= ?
                          AND booking_id IN (SELECT id FROM bookings WHERE chauffeur_id = ? AND status = 'EN_ROUTE')
                    """, (f" First GPS fix after departure: {coordinates[0]:.6f}, {coordinates[1]:.6f}.",
                          coordinates[0], coordinates[1],
                          chauffeur["id"], datetime.fromtimestamp(now - 30, timezone.utc).isoformat(timespec="seconds"),
                          chauffeur["id"]))
                    conn.execute("""
                        INSERT INTO chauffeur_live_locations
                            (chauffeur_id, latitude, longitude, accuracy, updated_at, heading, booking_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(chauffeur_id) DO UPDATE SET latitude=excluded.latitude,
                            longitude=excluded.longitude, accuracy=excluded.accuracy,
                            updated_at=excluded.updated_at, heading=excluded.heading, booking_id=excluded.booking_id
                    """, (chauffeur["id"], *coordinates, now, heading, active_booking["id"] if active_booking else None))
                    if active_booking:
                        last_bc = conn.execute(
                            "SELECT latitude, longitude, recorded_at FROM job_gps_breadcrumbs WHERE booking_id = ? ORDER BY id DESC LIMIT 1",
                            (active_booking["id"],),
                        ).fetchone()
                        should_log_bc = True
                        if last_bc:
                            moved_mi = haversine_miles(last_bc["latitude"], last_bc["longitude"], coordinates[0], coordinates[1])
                            try:
                                prev_t = datetime.fromisoformat(str(last_bc["recorded_at"]).replace("Z", "+00:00")).timestamp()
                                elapsed_s = now - prev_t
                            except Exception:
                                elapsed_s = 999
                            if moved_mi is not None and moved_mi < 0.015 and elapsed_s < 25:
                                should_log_bc = False
                        if should_log_bc:
                            conn.execute(
                                """INSERT INTO job_gps_breadcrumbs (booking_id, chauffeur_id, latitude, longitude, accuracy, heading, status, recorded_at)
                                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                                (active_booking["id"], chauffeur["id"], coordinates[0], coordinates[1], coordinates[2],
                                 heading, active_booking["status"], datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")),
                            )
            self.send_json({"success": True}, cache_control="no-store")
            return

        if path == "/api/driver/push":
            token = str(payload.get("token") or "")
            with db.get_connection() as conn:
                chauffeur = conn.execute("SELECT id FROM chauffeurs WHERE driver_token = ?", (token,)).fetchone() if token else None
            if not chauffeur:
                self.send_json({"error": "Chauffeur sign-in required."}, 401)
                return
            action = payload.get("action")
            if action == "key":
                key = dispatch_push.public_key()
                self.send_json({"key": key} if key else {"error": "Phone notifications are unavailable."}, 200 if key else 503)
            elif action == "subscribe" and isinstance(payload.get("subscription"), dict):
                response, status = dispatch_push.store(payload["subscription"], scope=chauffeur["id"])
                self.send_json(response, status)
            else:
                self.send_json({"error": "Invalid notification request."}, 400)
            return

        if path == "/api/driver/ack-alerts":
            response, status = booking_alerts.acknowledge(payload.get("keys"), token=str(payload.get("token") or ""))
            self.send_json(response, status)
            return

        if path == "/api/driver/message":
            self.handle_driver_message(payload)
            return

        if path == "/api/driver/messages/delete":
            self.handle_driver_delete_messages(payload)
            return

        if path == "/api/driver/respond-amendment":
            self.handle_driver_respond_amendment(payload)
            return

        # Check authentication for private POST endpoints
        if not is_public_request("POST", path):
            if not check_auth(self.headers):
                self.send_json({"error": "Unauthorized. GA Dispatch is private."}, 401)
                return

        if path == "/api/dispatch/allocation-reminder":
            if not isinstance(payload, dict) or payload.get("hours") not in (2, 6):
                self.send_json({"error": "Choose a 2-hour or 6-hour reminder."}, 400)
                return
            with db.get_connection() as conn:
                updated = conn.execute("UPDATE bookings SET allocation_notice_hours=? WHERE id=?",
                                       (payload["hours"], str(payload.get("id") or "")))
            self.send_json({"success": True} if updated.rowcount else {"error": "Booking not found."},
                           200 if updated.rowcount else 404)
            return

        if path.startswith("/api/dispatch/users/"):
            if not is_admin_request(self.headers):
                self.send_json({"error": "Admin login required to manage users."}, 403)
                return
            op = path.rsplit("/", 1)[-1]
            actor = resolve_auth_user(self.headers)
            if not isinstance(payload, dict):
                self.send_json({"error": "Invalid user details."}, 400)
                return
            try:
                with db.get_connection() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if op == "save":
                        uname = str(payload.get("username") or "").strip().lower()
                        dname = str(payload.get("display_name") or uname).strip()
                        role = "admin" if payload.get("role") == "admin" else "staff"
                        pw = str(payload.get("password") or "")
                        if not uname or len(uname) < 2 or len(uname) > 80 or not re.fullmatch(r"[a-z0-9._@-]+", uname):
                            raise ValueError("Enter a valid username (letters, numbers, ., _, @, -).")
                        if uname == DISPATCH_ADMIN_USER.lower():
                            raise ValueError("Cannot overwrite the built-in primary Admin username.")
                        if len(pw) < 6:
                            raise ValueError("Password must be at least 6 characters.")
                        existing = conn.execute("SELECT id FROM dispatch_users WHERE lower(username)=?", (uname,)).fetchone()
                        pw_hash = hash_user_password(pw)
                        tok = f"usr_{secrets.token_urlsafe(24)}"
                        now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
                        if existing:
                            conn.execute(
                                "UPDATE dispatch_users SET display_name=?, role=?, password_hash=?, session_token=?, active=1, deleted_at=NULL WHERE id=?",
                                (dname, role, pw_hash, tok, existing["id"]),
                            )
                            uid = existing["id"]
                            record_user_audit(conn, actor, "USER_UPDATED", "user", uname, f"Updated user {dname} ({role})")
                        else:
                            uid = conn.execute(
                                "INSERT INTO dispatch_users(username, display_name, role, password_hash, session_token, active, created_at) VALUES (?,?,?,?,?,1,?)",
                                (uname, dname, role, pw_hash, tok, now_ts),
                            ).lastrowid
                            record_user_audit(conn, actor, "USER_CREATED", "user", uname, f"Created user {dname} ({role})")
                        self.send_json({"success": True, "id": uid})
                        return
                    elif op == "delete":
                        uid = int(payload.get("id") or 0)
                        row = conn.execute("SELECT id, username, display_name FROM dispatch_users WHERE id=?", (uid,)).fetchone()
                        if not row:
                            raise ValueError("User not found.")
                        now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
                        conn.execute(
                            "UPDATE dispatch_users SET active=0, session_token=NULL, deleted_at=? WHERE id=?",
                            (now_ts, uid),
                        )
                        record_user_audit(conn, actor, "USER_DELETED", "user", row["username"], f"Deleted user {row['display_name']} (history preserved)")
                        self.send_json({"success": True, "id": uid})
                        return
                    raise ValueError("Unknown user action.")
            except ValueError as err:
                self.send_json({"error": str(err)}, 400)
                return

        if path.startswith("/api/dispatch/fleet/"):
            self.handle_split_fleet(path.rsplit("/", 1)[-1], payload)
            return

        if path.startswith("/api/dispatch/invoices/"):
            if not is_admin_request(self.headers):
                self.send_json({"error": "Admin login required for Invoicing."}, 403)
                return
            operation = path.rsplit("/", 1)[-1]
            if not isinstance(payload, dict):
                self.send_json({"error": "Invalid invoice information."}, 400)
                return
            actor = resolve_auth_user(self.headers)
            try:
                if operation == "send":
                    invoice_id = int(payload.get("id") or 0)
                    archive_bcc = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
                    inv_code = dispatch_invoices.number(invoice_id)
                    if payload.get("queue_for_undo") is True:
                        with db.get_connection() as iconn:
                            iconn.execute("BEGIN IMMEDIATE")
                            irow = iconn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                            if not irow or irow["archived_at"]:
                                self.send_json({"error": "Restore the deleted invoice before emailing it."}, 409)
                                return
                            resend_flag = payload.get("resend") is True
                            allowed = ("draft", "queued", "failed", "sending", "sent") if resend_flag else ("draft", "queued", "failed", "sending")
                            if irow["delivery"] not in allowed or irow["delivery"] == "sending":
                                self.send_json({"error": "This invoice is already sent or requires review."}, 409)
                                return
                            if irow["booking_id"]:
                                bk = iconn.execute("SELECT status FROM bookings WHERE id=?", (irow["booking_id"],)).fetchone()
                                if not bk or bk["status"] != "COMPLETED":
                                    self.send_json({"error": "Complete the booking and review its final charges before sending."}, 409)
                                    return
                            inv = dispatch_invoices.annotate(iconn, irow)
                            settings = dispatch_invoices.preferences(iconn)
                            if not dispatch_invoices.EMAIL.fullmatch(inv["client_email"]):
                                self.send_json({"error": "A valid client email address is required."}, 400)
                                return
                            eff_settings = dispatch_invoices.profile_settings(settings, inv.get("payment_profile") or "primary")
                            link = eff_settings.get("card_link") or invoice_card_url(inv)
                            attachment = (inv_code + ".pdf", invoice_pdf.build(inv, settings, link))
                            custom_subject = str(payload.get("email_subject") or "").strip()[:200]
                            custom_body = str(payload.get("email_body") or "").strip()[:4000]
                            if payload.get("save_signature") and payload.get("email_signature") is not None:
                                sig_val = dispatch_invoices.clean(payload.get("email_signature"), "email signature", 1000)
                                iconn.execute(
                                    "INSERT INTO invoice_preferences(key,value) VALUES ('email_signature',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                    (sig_val,),
                                )
                                settings["email_signature"] = sig_val
                            body, plain = dispatch_invoices.format_email_message(
                                inv["client_name"], custom_body, settings.get("email_signature", "")
                            )
                            subj = custom_subject or (f"GA Chauffeurs invoice {inv_code}" + (" (Resent)" if resend_flag else ""))
                            now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
                            iconn.execute("UPDATE invoices SET delivery='queued' WHERE id=?", (invoice_id,))
                            se_id = iconn.execute(
                                """INSERT INTO sent_emails(category, reference, invoice_id, booking_id, recipient, subject, status, detail, sent_at)
                                   VALUES ('INVOICE', ?, ?, ?, ?, ?, 'QUEUED', ?, ?)""",
                                (inv_code, invoice_id, irow["booking_id"], inv["client_email"], subj,
                                 f"Queued ({EMAIL_UNDO_WINDOW_SECONDS}s undo window)", now_ts),
                            ).lastrowid
                            record_user_audit(iconn, actor, "INVOICE_QUEUED", "invoice", inv_code,
                                              f"Queued invoice email to {inv['client_email']} ({EMAIL_UNDO_WINDOW_SECONDS}s undo window)")
                            iconn.commit()
                        qmeta = enqueue_undoable_email(
                            inv["client_email"], subj, body, plain,
                            category="INVOICE", reference=inv_code, booking_id=irow["booking_id"],
                            invoice_id=invoice_id, sent_email_id=se_id,
                            reply_to=archive_bcc,
                            pdf_attachment=attachment, archive_bcc=archive_bcc,
                        )
                        self.send_json({"success": True, "queued": True, **qmeta, "recipient": inv["client_email"], "reference": inv_code})
                        return
                    def send_invoice_with_copy(to_email, subject, body, plain="", *, pdf_attachment=None):
                        return send_tracked_email(
                            to_email, subject, body, plain,
                            category="INVOICE", reference=inv_code, invoice_id=invoice_id,
                            reply_to=archive_bcc,
                            pdf_attachment=pdf_attachment, archive_bcc=archive_bcc,
                        )
                    sent, message = dispatch_invoices.deliver(
                        db.get_connection, invoice_id, send_invoice_with_copy, invoice_pdf.build, invoice_card_url,
                        resend=payload.get("resend") is True,
                        custom_subject=str(payload.get("email_subject") or "").strip()[:200],
                        custom_body=str(payload.get("email_body") or "").strip()[:4000],
                    )
                    track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
                    with db.get_connection() as aconn:
                        if sent and track_meta.get("tracking_token"):
                            aconn.execute(
                                """UPDATE sent_emails SET tracking_token=?, resend_email_id=?, delivered_at=?
                                   WHERE id=(SELECT id FROM sent_emails WHERE invoice_id=? ORDER BY id DESC LIMIT 1)""",
                                (track_meta.get("tracking_token"), track_meta.get("resend_email_id"),
                                 track_meta.get("delivered_at"), invoice_id),
                            )
                        record_user_audit(aconn, actor, "INVOICE_EMAILED", "invoice", inv_code,
                                          "Sent invoice email" if sent else f"Invoice send failed: {message}")
                    self.send_json({"success": True} if sent else {"error": message}, 200 if sent else 409)
                    return
                with db.get_connection() as conn:
                    if operation == "import":
                        summary = dispatch_invoices.import_clients(conn, payload.get("clients"))
                    elif operation == "client":
                        invoice_id = dispatch_invoices.save_client(conn, payload)
                    elif operation == "item":
                        invoice_id = dispatch_invoices.save_item(conn, payload)
                    elif operation in ("client-delete", "client-restore"):
                        invoice_id = int(payload.get("id") or 0)
                        archived = datetime.now(timezone.utc).isoformat() if operation == "client-delete" else None
                        updated = conn.execute("UPDATE invoice_clients SET archived_at=? WHERE id=?", (archived, invoice_id))
                        if not updated.rowcount:
                            raise ValueError("Client not found.")
                    elif operation == "backfill":
                        conn.execute("BEGIN IMMEDIATE")
                        summary = dispatch_invoices.backfill_completed(conn)
                    elif operation in ("delete", "restore"):
                        conn.execute("BEGIN IMMEDIATE")
                        invoice_id = int(payload.get("id") or 0)
                        row = conn.execute("SELECT archived_at,delivery FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                        if not row:
                            raise ValueError("Invoice not found.")
                        if row["delivery"] == "sending":
                            raise ValueError("Check email delivery before deleting this invoice.")
                        if operation == "delete" and not row["archived_at"]:
                            settle_invoice_checkout(conn, invoice_id, expire=True)
                        archived = datetime.now(timezone.utc).isoformat() if operation == "delete" else None
                        conn.execute("UPDATE invoices SET archived_at=? WHERE id=?", (archived, invoice_id))
                    elif operation == "save":
                        conn.execute("BEGIN IMMEDIATE")
                        if payload.get("id"):
                            settle_invoice_checkout(conn, int(payload["id"]), expire=True)
                        invoice_id = dispatch_invoices.manual_invoice(conn, payload)
                    elif operation == "from-booking":
                        conn.execute("BEGIN IMMEDIATE")
                        bid = str(payload.get("booking_id") or "").strip()
                        if not bid:
                            raise ValueError("Booking ID is required.")
                        b_row = conn.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
                        if not b_row:
                            raise ValueError("Booking not found.")
                        b_dict = dict(b_row)
                        corp_name = ""
                        em = (b_dict.get("customer_email") or "").strip().lower()
                        if em:
                            c_row = conn.execute(
                                "SELECT company_name FROM corporate_accounts WHERE lower(email)=? AND active=1 LIMIT 1",
                                (em,),
                            ).fetchone()
                            if c_row and c_row["company_name"]:
                                corp_name = c_row["company_name"].strip()
                        invoice_id, _ = dispatch_invoices.from_booking(
                            conn,
                            b_dict,
                            completed=(b_dict.get("status") == "COMPLETED"),
                            corporate_name=corp_name,
                        )
                    elif operation == "preferences":
                        dispatch_invoices.save_preferences(conn, payload)
                        invoice_id = None
                    elif operation == "sync-payment":
                        conn.execute("BEGIN IMMEDIATE")
                        invoice_id = int(payload.get("id") or 0)
                        settle_invoice_checkout(conn, invoice_id)
                    elif operation == "payment":
                        conn.execute("BEGIN IMMEDIATE")
                        invoice_id = int(payload.get("id") or 0)
                        invoice_guard = conn.execute("SELECT checkout_session FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                        if invoice_guard and invoice_guard["checkout_session"]:
                            settle_invoice_checkout(conn, invoice_id, expire=True)
                        dispatch_invoices.record_payment(conn, invoice_id, payload.get("kind"),
                                                         dispatch_invoices.pence(payload.get("amount")), payload.get("memo"))
                    elif operation == "mark-paid":
                        conn.execute("BEGIN IMMEDIATE")
                        invoice_id = int(payload.get("id") or 0)
                        invoice_guard = conn.execute("SELECT checkout_session FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                        if invoice_guard and invoice_guard["checkout_session"]:
                            settle_invoice_checkout(conn, invoice_id, expire=True)
                        paid_pence = dispatch_invoices.mark_paid_full(
                            conn, invoice_id, str(payload.get("memo") or "Paid in full").strip()[:250]
                        )
                        record_user_audit(
                            conn, actor, "INVOICE_MARKED_PAID", "invoice", dispatch_invoices.number(invoice_id),
                            f"Marked paid in full ({dispatch_invoices.pounds(paid_pence)})"
                        )
                    else:
                        self.send_json({"error": "Invalid invoice operation."}, 404)
                        return
                self.send_json(summary if operation in ("import", "backfill") else {"id": invoice_id})
            except (TypeError, ValueError) as error:
                self.send_json({"error": str(error)}, 400)
            return

        if path == "/api/dispatch/restore":
            if not is_admin_request(self.headers):
                self.send_json({"error": "Admin sign-in required."}, 403)
                return
            if len(post_data) > 25_000_000:
                self.send_json({"error": "This Dispatch backup is too large."}, 413)
                return
            result, status = dispatch_restore.restore(payload)
            self.send_json(result, status)
            return

        if path == "/api/dispatch/test-push":
            if not dispatch_push.public_key():
                self.send_json({"error": "The server has not enabled notifications."}, 503)
                return
            endpoint = payload.get("endpoint") if isinstance(payload, dict) else None
            if not isinstance(endpoint, str) or not endpoint or len(endpoint) > 2048:
                self.send_json({"error": "Enable phone notifications on this device first."}, 400)
                return
            result = dispatch_push.deliver("Test notification from GA Dispatch", endpoint=endpoint)
            if not result["registered"]:
                self.send_json({"error": "This device is not registered for Dispatch alerts. Enable phone notifications and try again."}, 404)
            elif not result["accepted"]:
                self.send_json({"error": "The push service did not accept the test. Reopen Dispatch and enable phone notifications again."}, 502)
            else:
                self.send_json({"success": True})
            return

        if path == "/api/dispatch/push-subscription":
            if len(post_data) > 4096:
                self.send_json({"error": "Push subscription is too long."}, 413)
                return
            response, status = dispatch_push.store(payload)
            self.send_json(response, status)
            return

        if path == "/api/dispatch/ack-alerts":
            response, status = booking_alerts.acknowledge(payload.get("keys"))
            self.send_json(response, status)
            return

        if path == "/api/corporate-accounts":
            if not isinstance(payload, dict):
                self.send_json({"error": "Invalid corporate account details."}, 400)
                return
            try:
                with db.get_connection() as conn:
                    account = save_corporate_account(
                        conn,
                        payload.get("company_name"),
                        payload.get("contact_name", ""),
                        payload.get("email"),
                        account_id=payload.get("id") or None,
                    )
                    accounts = list_corporate_accounts(conn)
                broadcast_event("corporate_accounts_updated", {"email": account["email"]})
                self.send_json({"success": True, "account": account, "corporate_accounts": accounts}, 201 if not payload.get("id") else 200)
            except (ValueError, TypeError) as error:
                self.send_json({"error": str(error)}, 400)
            return

        if path == "/api/corporate-accounts/delete":
            if not isinstance(payload, dict):
                self.send_json({"error": "Invalid corporate account request."}, 400)
                return
            try:
                with db.get_connection() as conn:
                    removed_email = delete_corporate_account(
                        conn,
                        account_id=payload.get("id") or None,
                        email=payload.get("email") or None,
                    )
                    accounts = list_corporate_accounts(conn)
                broadcast_event("corporate_accounts_updated", {"email": removed_email})
                self.send_json({"success": True, "removed_email": removed_email, "corporate_accounts": accounts})
            except (ValueError, TypeError) as error:
                self.send_json({"error": str(error)}, 400)
            return

        if path == "/api/customer-chat":
            if len(post_data) > 8192:
                self.send_json({"error": "Message is too long."}, 413)
                return
            response, status = customer_chat.handle(payload, dispatch=True)
            if status == 200 and isinstance(payload, dict) and payload.get("action") == "send":
                with db.get_connection() as aconn:
                    record_user_audit(
                        aconn, resolve_auth_user(self.headers), "CUSTOMER_MESSAGE_SENT",
                        "booking", str(payload.get("code") or response.get("code") or ""),
                        f"Message to customer: {str(payload.get('message') or '')[:250]}",
                    )
            self.send_json(response, status)
            return

        booking_mutation = re.fullmatch(r"/api/bookings/([^/]+)/(allocate|action|edit|send-confirmation|capture|payment-link|manual-auth|request-invoice)", path)
        if booking_mutation:
            with db.get_connection() as conn:
                deleted = conn.execute("SELECT 1 FROM bookings WHERE status='DELETED' AND (id=? OR confirmation_code=?)",
                                       (booking_mutation[1], booking_mutation[1])).fetchone()
            if deleted:
                self.send_json({"error": "Restore this booking before making changes."}, 409)
                return

        if path == "/api/flight-monitor":
            conn=db.get_connection()
            try:
                booking_id=str(payload.get('booking_id',''))
                if not conn.execute('SELECT 1 FROM bookings WHERE id=?',(booking_id,)).fetchone():
                    self.send_json({"error":"Booking not found"},404);return
                result=flight_monitor.subscribe(conn,booking_id,payload)
                self.send_json(result)
            except flight_monitor.MonitoringUnavailable as error:
                self.send_json({"error":str(error)},422)
            finally:conn.close()
            return

        if path == "/api/bookings":
            self.handle_create_booking(payload)
            return

        if path == "/api/enquiry":
            self.handle_create_enquiry(payload)
            return

        if path == "/api/public/booking-enquiry":
            self.handle_create_booking_enquiry(payload)
            return

        if path == "/api/settings/email":
            self.handle_update_email_settings(payload)
            return

        if path == "/api/settings/whatsapp":
            if not is_admin_request(self.headers):
                self.send_json({"error": "Admin login required for WhatsApp settings."}, 403)
                return
            self.handle_update_whatsapp_settings(payload)
            return

        if path == "/api/settings/invoice2go":
            url_val = str(payload.get("webhook_url") or "").strip()
            db.set_setting("invoice2go_webhook_url", url_val)
            self.send_json({"success": True, "webhook_url": get_invoice2go_webhook_url()})
            return

        invoice_request = re.fullmatch(r"/api/bookings/([^/]+)/request-invoice", path)
        if invoice_request:
            self.handle_request_tax_invoice(invoice_request.group(1))
            return

        if re.fullmatch(r"/api/bookings/[^/]+/send-invoice", path):
            self.send_json({"error": "Use Request tax invoice to notify Dispatch."}, 410)
            return

        if path.endswith("/allocate"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_allocate_chauffeur(booking_id, payload)
            return

        if path.endswith("/action"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_live_action(booking_id, payload)
            return

        if path.endswith("/capture-payment"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_capture_payment(booking_id, payload)
            return

        if path.endswith("/payment-link"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_create_payment_link(booking_id, payload)
            return

        if path.endswith("/manual-auth"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_manual_card_auth(booking_id, payload)
            return

        if path.startswith("/api/bookings/") and path.endswith(("/delete", "/restore")):
            booking_id = path.split("/")[3]
            restoring = path.endswith("/restore")
            with db.get_connection() as conn:
                if restoring:
                    result = conn.execute("""UPDATE bookings SET status=status_before_delete, status_before_delete=NULL
                        WHERE id=? AND status='DELETED' AND status_before_delete IS NOT NULL""", (booking_id,))
                else:
                    result = conn.execute("""UPDATE bookings SET status_before_delete=status, status='DELETED'
                        WHERE id=? AND chauffeur_id IS NULL AND status IN ('PENDING','CONFIRMED','CANCELLED')
                        AND COALESCE(stripe_payment_intent_id,'')=''
                        AND NOT EXISTS (SELECT 1 FROM invoices i WHERE (i.booking_id=bookings.id OR i.id=(
                            SELECT l.invoice_id FROM corporate_invoice_bookings l WHERE l.booking_id=bookings.id))
                            AND (i.delivery NOT IN ('draft','review','failed') OR i.checkout_session IS NOT NULL
                                OR EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=i.id)))""", (booking_id,))
                if result.rowcount:
                    grouped = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (booking_id,)).fetchone()
                    if grouped:
                        dispatch_invoices.refresh_corporate_invoice(conn, grouped["invoice_id"])
                    self.log_booking_action(conn, booking_id, None, "BOOKING_RESTORED" if restoring else "BOOKING_DELETED",
                                            "Dispatch account", "Booking restored." if restoring else "Booking moved to Deleted jobs.")
            if result.rowcount:
                self.send_json({"success": True})
            else:
                self.send_json({"error": "Only unallocated jobs without a Stripe payment, an issued invoice, or an invoice payment can be deleted." if not restoring else "This booking could not be restored."}, 409)
            return

        if path.endswith("/edit"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_edit_booking(booking_id, payload)
            return

        if path.endswith("/send-confirmation"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_send_booking_confirmation(booking_id, payload)
            return

        if path.endswith("/resolve-amendment"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_resolve_amendment(booking_id, payload)
            return

        if path.endswith("/calculate-extra-stop"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_calculate_extra_stop(booking_id, payload)
            return

        if path.endswith("/approve-extra-charge"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_approve_extra_charge(booking_id, payload)
            return

        if path.endswith("/reinstate"):
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_reinstate_booking(booking_id, payload)
            return

        if path.endswith("/refund"):
            if not is_admin_request(self.headers):
                self.send_json({"error": "Admin sign-in required to issue refunds."}, 403)
                return
            parts = path.split("/")
            booking_id = parts[3]
            self.handle_refund_booking(booking_id, payload)
            return

        bk_att_upload = re.fullmatch(r"/api/bookings/([^/]+)/attachments", path)
        if bk_att_upload:
            self.handle_upload_booking_attachment(bk_att_upload[1], payload)
            return

        bk_att_email = re.fullmatch(r"/api/bookings/([^/]+)/attachments/email", path)
        if bk_att_email:
            self.handle_email_booking_attachments(bk_att_email[1], payload)
            return

        att_del = re.fullmatch(r"/api/booking-attachments/([^/]+)/delete", path)
        if att_del:
            self.handle_delete_booking_attachment(att_del[1])
            return

        if path == "/api/bookings/clear-all":
            self.send_json({"error": "Bookings and history cannot be cleared."}, 409)
            return

        if path == "/api/confirmations/resend":
            self.handle_resend_confirmation(payload)
            return

        if path == "/api/emails/retrieve":
            actor = resolve_auth_user(self.headers)
            res, status = retrieve_queued_email((payload or {}).get("id"), actor=actor)
            self.send_json(res, status)
            return

        if path == "/api/emails/send-now":
            tid = str((payload or {}).get("id") or "").strip()
            sent_email_num = int(tid[5:]) if tid.startswith("SENT-") and tid[5:].isdigit() else None
            with db.get_connection() as conn:
                conn.execute(
                    """UPDATE queued_emails SET send_after = 0
                       WHERE status = 'QUEUED' AND (id = ? OR confirmation_id = ? OR (? IS NOT NULL AND sent_email_id = ?))""",
                    (tid, tid, sent_email_num, sent_email_num),
                )
                conn.commit()
            processed = process_queued_emails_once()
            self.send_json({"success": True, "sent_now": processed})
            return

        if path == "/api/emails/disregard":
            recipient = str((payload or {}).get("recipient") or "").strip()
            ref = str((payload or {}).get("reference") or "").strip()
            orig_subj = str((payload or {}).get("subject") or "").strip()
            booking_id = (payload or {}).get("booking_id") or None
            if not recipient or "@" not in recipient:
                self.send_json({"error": "Valid recipient email required."}, 400)
                return
            subj = f"Please disregard previous email · {ref}" if ref else "Please disregard our previous email"
            html_body = (
                f"<div style='font:15px/1.55 Arial,sans-serif;color:#17211c;max-width:560px;margin:auto;padding:20px;'>"
                f"<p>Dear Client,</p>"
                f"<p>Please disregard our previous email"
                + (f" regarding booking <strong>{html.escape(ref)}</strong>" if ref else "")
                + (f" (<em>{html.escape(orig_subj)}</em>)" if orig_subj else "")
                + ", which was sent in error.</p>"
                f"<p>We apologise for any inconvenience. If you have any questions, please contact us on "
                f"<a href='tel:{COMPANY_PHONE}'>{COMPANY_PHONE}</a> or reply to this email.</p>"
                f"<p>Kind regards,<br><strong>{COMPANY_NAME}</strong></p></div>"
            )
            text_body = (
                f"Dear Client,\n\nPlease disregard our previous email"
                + (f" regarding {ref}" if ref else "")
                + ", which was sent in error.\n\nWe apologise for any inconvenience.\n\n"
                f"Kind regards,\n{COMPANY_NAME}\n{COMPANY_PHONE}"
            )
            ok, note = send_tracked_email(
                recipient, subj, html_body, text_body,
                category="CONFIRMATION", reference=ref, booking_id=booking_id,
            )
            if not ok:
                self.send_json({"error": f"Could not send disregard notice: {note}"}, 502)
                return
            now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
            track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
            if booking_id:
                with db.get_connection() as conn:
                    conn.execute(
                        """INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at, tracking_token, resend_email_id, delivered_at)
                           VALUES (?, ?, 'EMAIL', ?, ?, ?, 'DELIVERED', ?, ?, ?, ?)""",
                        (f"CNF-{uuid.uuid4().hex[:10]}", booking_id, recipient, subj, text_body, now_str,
                         track_meta.get("tracking_token"), track_meta.get("resend_email_id"), track_meta.get("delivered_at")),
                    )
                    conn.commit()
            self.send_json({"success": True, "recipient": recipient, "message": f"Disregard notice sent to {recipient}."})
            return

        if path == "/api/chauffeurs/status":
            self.handle_update_chauffeur_status(payload)
            return

        if path == "/api/chauffeurs/save":
            self.handle_save_chauffeur(payload)
            return

        if path == "/api/chauffeurs/delete":
            self.handle_delete_chauffeur(payload)
            return

        if path == "/api/driver-messages/send":
            self.handle_dispatch_send_driver_message(payload)
            return

        if path == "/api/driver-messages/mark-read":
            self.handle_mark_driver_messages_read(payload)
            return

        if path == "/api/simulate/tick":
            self.handle_simulation_tick()
            return

        if path == "/api/reset":
            self.send_json({"error": "Dispatch history cannot be reset."}, 409)
            return

        self.send_json({"error": "Endpoint not found"}, 404)

    def handle_serve_manifest(self):
        manifest = {
            "name": "GA Chauffeur Services",
            "short_name": "GA Dispatch",
            "description": "Executive Dispatch & Fleet Operations - gachauffeurs.co.uk",
            "start_url": "/?source=pwa",
            "display": "standalone",
            "background_color": "#121715",
            "theme_color": "#121715",
            "orientation": "portrait-primary",
            "icons": [
                {"src": "/chauffeur-touch-v2.png", "sizes": "180x180", "type": "image/png", "purpose": "any"},
                {
                    "src": "icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any maskable"
                },
                {
                    "src": "icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable"
                }
            ]
        }
        body = json.dumps(manifest).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_serve_sw(self):
        sw_code = """
        const CACHE_NAME = 'ga-chauffeurs-v4';
        self.addEventListener('install', (e) => {
            self.skipWaiting();
            e.waitUntil(caches.keys().then(keys => Promise.all(keys.map(k => caches.delete(k)))));
        });
        self.addEventListener('activate', (e) => {
            e.waitUntil(caches.keys().then(keys => Promise.all(keys.map(k => caches.delete(k)))).then(() => clients.claim()));
        });
        self.addEventListener('push', (e) => {
            const payload = e.data ? e.data.json() : {};
            e.waitUntil(self.registration.showNotification(payload.chauffeur ? 'GA Chauffeur' : 'GA Dispatch', {
                body: payload.body || 'New booking update',
                icon: '/icon-192.png',
                data: {chauffeur: Boolean(payload.chauffeur)}
            }));
        });
        self.addEventListener('notificationclick', (e) => {
            e.notification.close();
            const chauffeur = e.notification.data?.chauffeur;
            const paths = chauffeur ? ['/driver', '/driver/', '/driver.html'] : ['/', '/index.html'];
            const target = chauffeur ? '/driver' : '/?source=pwa';
            e.waitUntil(clients.matchAll({type: 'window', includeUncontrolled: true}).then(windows => {
                const app = windows.find(window => paths.includes(new URL(window.url).pathname));
                return app ? app.focus() : clients.openWindow(target);
            }));
        });
        self.addEventListener('fetch', (e) => {
            e.respondWith(fetch(e.request, { cache: 'no-store' }).catch(() => caches.match(e.request)));
        });
        """
        body = sw_code.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        with sse_lock:
            sse_clients.append(self)

        try:
            self.wfile.write(b"event: connected\ndata: {\"status\":\"connected\",\"company\":\"GA Chauffeur Services Limited\"}\n\n")
            self.wfile.flush()
        except Exception:
            with sse_lock:
                if self in sse_clients:
                    sse_clients.remove(self)
            return

        try:
            while True:
                time.sleep(20)
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except Exception:
            with sse_lock:
                if self in sse_clients:
                    sse_clients.remove(self)

    def handle_bootstrap(self):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT b.*,
                   COALESCE(i.id, cib.invoice_id) AS invoice_id,
                   c.name as chauffeur_name, c.call_sign AS chauffeur_call_sign, c.phone as chauffeur_phone,
                   COALESCE(b.assigned_vehicle_model, c.vehicle_model) AS vehicle_model,
               COALESCE(b.assigned_vehicle_plate, c.license_plate) AS license_plate, c.rating as chauffeur_rating,
                   c.lat as chauffeur_lat, c.lng as chauffeur_lng
            FROM bookings b
            LEFT JOIN chauffeurs c ON b.chauffeur_id = c.id
            LEFT JOIN invoices i ON i.booking_id = b.id
            LEFT JOIN corporate_invoice_bookings cib ON cib.booking_id = b.id
            ORDER BY b.created_at DESC
        """)
        bookings = [dict(r) for r in cursor.fetchall()]
        atts_by_booking = list_booking_attachments_by_booking(conn)
        for bk in bookings:
            bk["attachments"] = atts_by_booking.get(bk["id"], [])

        cursor.execute("SELECT * FROM chauffeurs WHERE archived_at IS NULL ORDER BY id ASC")
        chauffeurs = [{key: row[key] for key in row.keys() if key != "photo_jpeg"} for row in cursor.fetchall()]

        confirmations = fetch_unified_email_log(conn, limit=2000)
        invoice_clients = [
            dict(r) for r in cursor.execute(
                "SELECT id, name, email, address FROM invoice_clients WHERE archived_at IS NULL ORDER BY lower(name) ASC"
            ).fetchall()
        ]

        cursor.execute("""
            SELECT m.*, c.name as chauffeur_name, c.license_plate, c.vehicle_model, b.confirmation_code
            FROM driver_messages m
            LEFT JOIN chauffeurs c ON m.chauffeur_id = c.id
            LEFT JOIN bookings b ON m.booking_id = b.id
            ORDER BY m.id ASC
            LIMIT 200
        """)
        driver_messages = [dict(r) for r in cursor.fetchall()]

        pending_alerts = booking_alerts.pending(conn)
        corporate_accounts = list_corporate_accounts(conn)
        delay_alerts = []
        recent_email_events = []
        try:
            recent_email_events = [
                dict(r) for r in cursor.execute(
                    """SELECT tracking_token, category, reference, recipient, subject,
                              delivery_status, sent_at, delivered_at, opened_at, open_count, last_event_at
                       FROM email_tracking
                       WHERE delivery_status IN ('DELIVERED', 'OPENED', 'BOUNCED')
                       ORDER BY last_event_at DESC, id DESC LIMIT 30"""
                ).fetchall()
            ]
        except Exception:
            recent_email_events = []
        current_user = resolve_auth_user(self.headers) or {"id": 0, "username": DISPATCH_ADMIN_USER, "display_name": "Admin", "role": "admin"}
        queued_emails = list_active_queued_emails(conn)
        conn.close()
        self.send_json({
            "bookings": bookings,
            "chauffeurs": chauffeurs,
            "confirmations": confirmations,
            "invoice_clients": invoice_clients,
            "driver_messages": driver_messages,
            "pending_alerts": pending_alerts,
            "delay_alerts": delay_alerts,
            "recent_email_events": recent_email_events,
            "queued_emails": queued_emails,
            "corporate_accounts": corporate_accounts,
            "current_user": {
                "username": current_user.get("username"),
                "display_name": current_user.get("display_name"),
                "role": current_user.get("role", "admin"),
            },
            "unread_customer_messages": customer_chat.unread_count()
        })

    def handle_get_bookings(self, query):
        status_filter = query.get("status", ["ALL"])[0].upper()
        conn = db.get_connection()
        cursor = conn.cursor()

        sql = """
        SELECT b.*,
               COALESCE(i.id, cib.invoice_id) AS invoice_id,
               c.name as chauffeur_name, c.call_sign AS chauffeur_call_sign, c.phone as chauffeur_phone,
               COALESCE(b.assigned_vehicle_model, c.vehicle_model) AS vehicle_model,
               COALESCE(b.assigned_vehicle_plate, c.license_plate) AS license_plate, c.rating as chauffeur_rating,
               c.lat as chauffeur_lat, c.lng as chauffeur_lng
        FROM bookings b
        LEFT JOIN chauffeurs c ON b.chauffeur_id = c.id
        LEFT JOIN invoices i ON i.booking_id = b.id
        LEFT JOIN corporate_invoice_bookings cib ON cib.booking_id = b.id
        """
        params = []
        if status_filter != "ALL":
            if status_filter == "ACTIVE":
                sql += " WHERE b.status IN ('ASSIGNED', 'ACCEPTED', 'EN_ROUTE', 'ARRIVED', 'ON_BOARD')"
            else:
                sql += " WHERE b.status = ?"
                params.append(status_filter)

        sql += " ORDER BY b.created_at DESC"
        cursor.execute(sql, params)
        rows = [dict(row) for row in cursor.fetchall()]
        conn.close()
        self.send_json({"bookings": rows, "count": len(rows)})

    def booking_pdf_attachment(self, conn, booking_id):
        row = conn.execute("""
                SELECT b.*, c.name AS chauffeur_name, c.phone AS chauffeur_phone,
                       COALESCE(b.assigned_vehicle_model, c.vehicle_model) AS vehicle_model,
                       COALESCE(b.assigned_vehicle_plate, c.license_plate) AS license_plate
                FROM bookings b LEFT JOIN chauffeurs c ON b.chauffeur_id=c.id
                WHERE b.id=?
            """, (booking_id,)).fetchone()
        if not row:
            raise LookupError("Booking not found.")
        booking = dict(row)
        chauffeur = {"vehicle_model": booking["vehicle_model"]} if booking["chauffeur_name"] else None
        vehicle = confirmation_vehicle(chauffeur, booking["vehicle_class"])
        booking["vehicle_display_name"] = booking["vehicle_model"] or vehicle["name"]
        booking["formatted_pickup"], _ = format_pickup_and_dropoff_times(booking["pickup_datetime"])
        fares = () if booking["service_type"] == "Open hours chauffeur service" else confirmation_fare(
            booking["fare_amount"], booking["parking_fee"], booking["dropoff_fee"],
            booking["congestion_charge"], booking["vat_amount"], booking["total_fare"],
            service_type=booking["service_type"], hours_booked=booking["hours_booked"],
            vehicle_tier=booking["vehicle_class"])
        reference = booking["confirmation_code"]
        body = booking_pdf.booking_confirmation(
            booking, customer_manage_url(reference, booking["customer_email"]), fares,
            (vehicle.get("image_url") or "missing").rsplit("/", 1)[-1])
        filename_reference = re.sub(r"[^a-zA-Z0-9-]", "", reference) or "GA"
        return f"{filename_reference}-confirmation.pdf", body

    def send_customer_confirmation(self, conn, booking_id, recipient, subject, markup, text, *, category="CONFIRMATION"):
        try:
            attachment = self.booking_pdf_attachment(conn, booking_id)
        except (LookupError, OSError, ValueError) as error:
            return False, f"Could not prepare the booking confirmation PDF: {error}"
        ref = ""
        try:
            row = conn.execute("SELECT confirmation_code FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if row:
                ref = row["confirmation_code"] or ""
        except Exception:
            pass
        reply_addr = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
        return send_tracked_email(
            recipient, subject, markup, text,
            category=category, reference=ref, booking_id=booking_id,
            reply_to=reply_addr,
            pdf_attachment=attachment,
        )

    def handle_booking_confirmation_pdf(self, booking_id):
        try:
            with db.get_connection() as conn:
                filename, body = self.booking_pdf_attachment(conn, booking_id)
        except LookupError:
            self.send_json({"error": "Booking not found."}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def handle_invoice_payment_page(self, query):
        identity = (query.get("invoice") or [""])[0]
        signature = (query.get("key") or [""])[0]
        if not re.fullmatch(r"[0-9]{1,12}", identity) or not hmac.compare_digest(
                signature.encode(), invoice_payment_signature(identity).encode()):
            self.send_json({"error": "Invoice payment link is invalid."}, 404)
            return
        invoice_id = int(identity)
        try:
            with db.get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM invoices WHERE id=? AND delivery='sent'", (invoice_id,)).fetchone()
                if not row or row["archived_at"]:
                    self.send_json({"error": "Invoice not available for payment."}, 404)
                    return
                pi_confirm = ((query.get("pi_confirm") or query.get("payment_intent") or [""])[0]).strip()
                if pi_confirm and pi_confirm.startswith("pi_"):
                    pi = stripe_api_request(f"payment_intents/{urllib.parse.quote(pi_confirm, safe='')}", method="GET")
                    if (pi.get("id") == pi_confirm and pi.get("status") == "succeeded"
                            and pi.get("currency") == "gbp"
                            and str((pi.get("metadata") or {}).get("invoice_id") or "") == str(invoice_id)):
                        paid_amt = int(pi.get("amount_received") or pi.get("amount") or 0)
                        if paid_amt > 0:
                            try:
                                dispatch_invoices.record_payment(
                                    conn, invoice_id, "payment", paid_amt,
                                    "Stripe card payment", "stripe_pi:" + pi_confirm,
                                )
                            except ValueError:
                                pass
                existing = settle_invoice_checkout(conn, invoice_id)
                row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                invoice = dispatch_invoices.annotate(conn, row)
                settings = dispatch_invoices.preferences(conn)
                self.maybe_begin_invoice_checkout(conn, invoice, existing, query, settings=settings)
        except ValueError as error:
            self.send_json({"error": str(error)}, 409)

    def _send_invoice_html_page(self, code, inner_html, status=200):
        body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>GA Chauffeurs · Invoice {html.escape(code)}</title>
<style>
body{{margin:0;background:#121715;color:#edf0ea;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:24px 14px}}
.wrap{{max-width:520px;margin:16px auto;background:#171f1b;border:1px solid #2c3831;border-top:3px solid #c9b894;border-radius:12px;padding:24px;box-shadow:0 16px 40px rgba(0,0,0,.45)}}
.logo{{background:#121715;padding:10px 14px;border-radius:8px;display:inline-block;margin-bottom:14px}}
h1{{margin:0 0 8px;font:600 24px/1.2 Georgia,serif;color:#fff}}
.amt{{font:700 28px/1.2 Georgia,serif;color:#c9b894;margin:8px 0 16px}}
.btn{{display:inline-block;width:100%;box-sizing:border-box;text-align:center;background:#c9b894;color:#121715;text-decoration:none;border:0;border-radius:8px;padding:14px 18px;font-size:15px;font-weight:800;cursor:pointer}}
.btn:disabled{{opacity:.6;cursor:wait}}
.bank{{margin-top:18px;padding:14px;background:#0d1210;border:1px solid #2c3831;border-radius:8px;font-size:13.5px;line-height:1.55;color:#cbd5e1}}
.msg{{margin:10px 0;font-size:14px;line-height:1.5;color:#d6ddd7}}
.err{{color:#fca5a5;font-size:13.5px;margin-top:10px}}
.ok{{background:rgba(16,185,129,.15);border:1px solid #10b981;color:#6ee7b7;padding:12px 14px;border-radius:8px;font-weight:700;margin:12px 0}}
</style></head><body><main class="wrap"><div class="logo"><img width="175" src="/assets/ga-logo.png" alt="GA Chauffeur Services"></div>{inner_html}</main></body></html>""".encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def maybe_begin_invoice_checkout(self, conn, invoice, existing, query, settings=None):
        due = invoice["balance_pence"]
        target = invoice_card_url(invoice)
        code = dispatch_invoices.number(invoice["id"])
        effective = dispatch_invoices.profile_settings(settings or {}, invoice.get("payment_profile") or "primary")
        bank_list = dispatch_invoices.bank_lines(effective)
        bank_html = (
            '<div class="bank"><strong style="color:#c9b894;display:block;margin-bottom:4px;">Bank Transfer Details</strong>'
            + "<br>".join(html.escape(line) for line in bank_list)
            + "</div>"
        ) if bank_list else ""

        if due and target and query.get("start") == ["1"]:
            session = existing
            checkout_err = ""
            if not session:
                invoice_id = invoice["id"]
                req_data = {
                    "mode": "payment",
                    "payment_method_types[0]": "card",
                    "success_url": target + "&complete=1",
                    "cancel_url": target,
                    "metadata[invoice_id]": str(invoice_id),
                    "line_items[0][quantity]": "1",
                    "line_items[0][price_data][currency]": "gbp",
                    "line_items[0][price_data][unit_amount]": str(due),
                    "line_items[0][price_data][product_data][name]": f"GA Chauffeurs invoice {code}",
                }
                clean_email = str(invoice.get("client_email") or "").strip()
                if clean_email and dispatch_invoices.EMAIL.fullmatch(clean_email):
                    req_data["customer_email"] = clean_email
                session = stripe_api_request("checkout/sessions", method="POST", data=req_data)
                if session.get("id") and session.get("url"):
                    conn.execute("UPDATE invoices SET checkout_session=?,checkout_pence=? WHERE id=?", (session["id"], due, invoice_id))
                    conn.commit()
                else:
                    checkout_err = str(session.get("error") or "Stripe checkout unavailable")
                    print(f"[INVOICE-PAY] checkout/sessions failed for {code}: {checkout_err}")
                    session = None

            if session and urlparse(session.get("url", "")).hostname == "checkout.stripe.com":
                self.send_response(303)
                self.send_header("Location", session["url"])
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return

            # Fallback: Embedded Stripe PaymentIntent (Card & Apple Pay) using the same Stripe permission as bookings
            if STRIPE_PUBLISHABLE_KEY:
                pi_data = {
                    "amount": str(due),
                    "currency": "gbp",
                    "automatic_payment_methods[enabled]": "true",
                    "description": f"GA Chauffeur Services Invoice {code}",
                    "metadata[invoice_id]": str(invoice["id"]),
                    "metadata[invoice_code]": code,
                }
                clean_email = str(invoice.get("client_email") or "").strip()
                if clean_email and dispatch_invoices.EMAIL.fullmatch(clean_email):
                    pi_data["receipt_email"] = clean_email
                pi = stripe_api_request("payment_intents", method="POST", data=pi_data)
                if pi.get("id") and pi.get("client_secret"):
                    amt_label = dispatch_invoices.pounds(due)
                    return_url = target + "&pi_confirm=" + urllib.parse.quote(pi["id"], safe="")
                    inner = f"""
<h1>Invoice {html.escape(code)}</h1>
<p class="msg">{html.escape(invoice.get('client_name') or '')}</p>
<div class="amt">{html.escape(amt_label)}</div>
<form id="inv-pay-form">
  <div id="payment-element" style="margin-bottom:16px;background:#fff;padding:12px;border-radius:8px;"></div>
  <button id="inv-pay-btn" type="submit" class="btn">Pay {html.escape(amt_label)} Securely</button>
  <div id="inv-pay-err" class="err" role="alert"></div>
</form>
{bank_html}
<script src="https://js.stripe.com/v3/"></script>
<script>
(function(){{
  const stripe = Stripe({json.dumps(STRIPE_PUBLISHABLE_KEY)});
  const elements = stripe.elements({{ clientSecret: {json.dumps(pi['client_secret'])} }});
  const pe = elements.create('payment');
  pe.mount('#payment-element');
  const form = document.getElementById('inv-pay-form');
  const btn = document.getElementById('inv-pay-btn');
  const errEl = document.getElementById('inv-pay-err');
  form.addEventListener('submit', async function(e){{
    e.preventDefault();
    btn.disabled = true;
    btn.textContent = 'Processing payment…';
    errEl.textContent = '';
    const res = await stripe.confirmPayment({{
      elements,
      confirmParams: {{ return_url: {json.dumps(return_url)} }},
      redirect: 'if_required'
    }});
    if (res.error) {{
      errEl.textContent = res.error.message || 'Card payment could not be completed.';
      btn.disabled = false;
      btn.textContent = {json.dumps(f'Pay {amt_label} Securely')};
    }} else if (res.paymentIntent && res.paymentIntent.status === 'succeeded') {{
      window.location.href = {json.dumps(return_url)};
    }} else {{
      window.location.href = {json.dumps(return_url)};
    }}
  }});
}})();
</script>"""
                    self._send_invoice_html_page(code, inner, 200)
                    return
                print(f"[INVOICE-PAY] payment_intents fallback failed for {code}: {pi.get('error')}")

            fallback_inner = f"""
<h1>Invoice {html.escape(code)}</h1>
<div class="amt">{html.escape(dispatch_invoices.pounds(due))}</div>
<p class="msg">Online card checkout is temporarily unavailable for this invoice. Please settle using the bank transfer details below or contact <a href="mailto:enquiries@gachauffeurs.co.uk" style="color:#c9b894;">enquiries@gachauffeurs.co.uk</a>.</p>
{bank_html}"""
            self._send_invoice_html_page(code, fallback_inner, 200)
            return

        if due:
            amt_label = dispatch_invoices.pounds(due)
            btn_html = f'<a class="btn" href="{html.escape(target + "&start=1", quote=True)}">Continue to Stripe Card Payment ({html.escape(amt_label)}) →</a>' if target else ""
            inner = f'<h1>Invoice {html.escape(code)}</h1><p class="msg">{html.escape(invoice.get("client_name") or "")}</p><div class="amt">Balance due: {html.escape(amt_label)}</div>{btn_html}{bank_html}'
        else:
            inner = f'<h1>Invoice {html.escape(code)}</h1><div class="ok">✅ Thank you — this invoice has been paid in full.</div><p class="msg">If you need any assistance, contact <a href="mailto:enquiries@gachauffeurs.co.uk" style="color:#c9b894;">enquiries@gachauffeurs.co.uk</a>.</p>'
        self._send_invoice_html_page(code, inner, 200)

    def handle_get_booking(self, booking_id):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
        SELECT b.*,
               c.name as chauffeur_name, c.call_sign AS chauffeur_call_sign, c.phone as chauffeur_phone,
               COALESCE(b.assigned_vehicle_model, c.vehicle_model) AS vehicle_model,
               COALESCE(b.assigned_vehicle_plate, c.license_plate) AS license_plate, c.rating as chauffeur_rating,
               c.lat as chauffeur_lat, c.lng as chauffeur_lng
        FROM bookings b
        LEFT JOIN chauffeurs c ON b.chauffeur_id = c.id
        WHERE b.id = ? OR REPLACE(UPPER(b.confirmation_code), '-', '') = ?
        """, (booking_id, re.sub(r"[\s-]+", "", booking_id.upper())))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking_id = row["id"]
        booking = dict(row)

        cursor.execute("SELECT * FROM confirmations WHERE booking_id = ? ORDER BY sent_at DESC", (booking_id,))
        confirmations = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT * FROM action_logs WHERE booking_id = ? ORDER BY id DESC", (booking_id,))
        logs = [dict(r) for r in cursor.fetchall()]

        conn.close()
        self.send_json({"booking": booking, "confirmations": confirmations, "actions": logs})

    def handle_create_booking(self, payload):
        if (payload.get("test_no_charge") or str(payload.get("payment_mode", "")).upper()=="TEST_PREAUTH") and not check_auth(self.headers):
            self.send_json({"error":"Staff sign-in is required for no-charge bookings."},403);return
        dispatch = payload.get("source") == "DISPATCH_PORTAL"
        if dispatch and not check_auth(self.headers):
            self.send_json({"error": "Sign in to create a dispatch booking."}, 401)
            return
        send_confirmation = not dispatch or payload.get("send_confirmation") is True
        corporate_name = str(payload.get("corporate_invoice_name") or "").strip() if dispatch else ""
        if len(corporate_name) > 120:
            self.send_json({"error": "Corporate invoice name must be 120 characters or fewer."}, 400)
            return
        # Normalize field names to accept both dispatch schema and website form submissions
        if "customer_name" not in payload and "name" in payload:
            payload["customer_name"] = payload["name"]
        if payload.get("customer_title"):
            payload["customer_name"] = passenger_display_name(payload.get("customer_name"), payload["customer_title"])
        if "customer_phone" not in payload and "phone" in payload:
            payload["customer_phone"] = payload["phone"]
        if "customer_email" not in payload and "email" in payload:
            payload["customer_email"] = payload["email"]
        if "pickup_address" not in payload and "pickup" in payload:
            payload["pickup_address"] = payload["pickup"]
        if "dropoff_address" not in payload:
            payload["dropoff_address"] = payload.get("destination") or payload.get("dropoff") or ("As directed" if "hourly" in str(payload.get("service_type","")).lower() else "")
        if "pickup_datetime" not in payload and "datetime" in payload:
            payload["pickup_datetime"] = str(payload["datetime"]).replace("T", " ")
        if "vehicle_class" not in payload and "vehicle" in payload:
            payload["vehicle_class"] = payload["vehicle"]
        if "passenger_count" not in payload and "passengers" in payload:
            payload["passenger_count"] = payload["passengers"]

        required = ["customer_name", "customer_phone", "customer_email", "pickup_address", "dropoff_address", "pickup_datetime", "vehicle_class"]
        if dispatch:
            required.remove("customer_phone")
            payload["customer_phone"] = payload.get("customer_phone") or ""
            if not send_confirmation:
                required.remove("customer_email")
                payload["customer_email"] = str(payload.get("customer_email") or "").strip()
        for field in required:
            if not payload.get(field):
                self.send_json({"error": f"Missing required field: {field}"}, 400)
                return

        manual_net_pence = None
        if dispatch and (payload.get("manual_price_enabled") is True or payload.get("manual_net_fare") not in (None, "")):
            raw_manual = payload.get("manual_net_fare")
            if raw_manual in (None, ""):
                self.send_json({"error": "Enter a manual price before VAT."}, 400)
                return
            try:
                manual_net_pence = dispatch_invoices.pence(raw_manual)
            except ValueError:
                self.send_json({"error": "Enter a valid manual price before VAT."}, 400)
                return
            if manual_net_pence <= 0:
                self.send_json({"error": "Manual price before VAT must be greater than £0.00."}, 400)
                return

        try:
            stops = journey_stops.validate(payload.get("stops", []))
        except ValueError as error:
            self.send_json({"error": str(error)}, 400)
            return
        verified_quote = None
        route_priced = quote_service.requires_base_to_base_airport_pricing(payload["pickup_address"], payload["dropoff_address"])
        if manual_net_pence is not None:
            if payload.get("quote_token"):
                try:
                    verified_quote = quote_service.accept(payload, normalize_vehicle_tier)
                except QuoteUnavailable:
                    verified_quote = None
        elif quote_service.enabled() or route_priced or stops or payload.get("service_type") == "Open hours chauffeur service":
            try:
                verified_quote = quote_service.accept(payload, normalize_vehicle_tier)
            except QuoteUnavailable as error:
                self.send_json({"error": _public_quote_error(error)}, 409)
                return

        if verified_quote:
            payload["pickup_address"] = verified_quote["pickup"]
            payload["dropoff_address"] = verified_quote["dropoff"]
            stops = verified_quote["stops"]

        conn = db.get_connection()
        cursor = conn.cursor()

        booking_id = f"BK-{random.randint(1000, 9999)}"
        code = generate_confirmation_code()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        source = "DISPATCH_PORTAL" if dispatch else "WEBSITE_GACHAUFFEURS"

        normalized_vehicle = normalize_vehicle_tier(payload["vehicle_class"])
        detected_service = detect_service_type(payload["pickup_address"], payload["dropoff_address"], payload.get("service_type"))
        service_type = payload.get("service_type") or detected_service
        hours_booked = int(payload.get("hours_booked", payload.get("hours", 0)) or 0)
        include_vat = True if not dispatch else (payload.get("include_vat") is not False)
        if manual_net_pence is not None:
            if verified_quote:
                distance_mi = verified_quote["distance_miles"]
                duration_min = round(verified_quote["duration_minutes"])
                pickup_lat, pickup_lng = (verified_quote["pickup_location"][k] for k in ("lat", "lng"))
                dropoff_lat, dropoff_lng = (verified_quote["dropoff_location"][k] for k in ("lat", "lng"))
            else:
                pickup_lat, pickup_lng = _resolve_booking_coords(
                    payload.get("pickup_address"), payload.get("pickup_lat"), payload.get("pickup_lng")
                )
                dropoff_lat, dropoff_lng = _resolve_booking_coords(
                    payload.get("dropoff_address"), payload.get("dropoff_lat"), payload.get("dropoff_lng"),
                    fallback=(pickup_lat, pickup_lng) if pickup_lat is not None else None,
                )
                if None not in (pickup_lat, pickup_lng, dropoff_lat, dropoff_lng):
                    dlat = (dropoff_lat - pickup_lat) * 69.0
                    dlng = (dropoff_lng - pickup_lng) * 43.0
                    calculated_dist = max(round(math.sqrt(dlat*dlat + dlng*dlng) * 1.25, 1), 1.0)
                else:
                    calculated_dist = 10.0
                calculated_dur = int(calculated_dist * 2.4 + 10)
                distance_mi = float(payload.get("estimated_distance_mi", calculated_dist))
                duration_min = int(payload.get("estimated_duration_min", calculated_dur))
            vat_pence = dispatch_invoices.rounded(Decimal(manual_net_pence) * Decimal("20") / Decimal("100")) if include_vat else 0
            net_fare = manual_net_pence / 100.0
            parking_fee = 0.0
            dropoff_fee = 0.0
            if "include_congestion" in payload:
                congestion_charge = 18.0 if bool(payload.get("include_congestion")) else 0.0
            elif payload.get("congestion_charge") is not None:
                try:
                    congestion_charge = round(max(0.0, float(payload.get("congestion_charge") or 0.0)), 2)
                except (ValueError, TypeError):
                    congestion_charge = 0.0
            else:
                cc_addrs = [payload.get("pickup_address", ""), payload.get("dropoff_address", ""), *(stops or [])]
                congestion_charge = 18.0 if any(is_congestion_charge_zone(a) for a in cc_addrs) else 0.0
            subtotal = round(net_fare + congestion_charge, 2)
            vat_amount = vat_pence / 100.0
            total_fare = round((manual_net_pence + vat_pence) / 100.0 + congestion_charge, 2)
        elif verified_quote:
            net_fare = verified_quote["base_fare"]
            parking_fee = verified_quote["parking_fee"]
            dropoff_fee = verified_quote["dropoff_fee"]
            congestion_charge = verified_quote["congestion_charge"]
            if (payload.get("source") == "DISPATCH_PORTAL" or resolve_auth_user(self.headers) is not None) and "include_congestion" in payload:
                congestion_charge = 18.0 if bool(payload.get("include_congestion")) else 0.0
            vat_amount = verified_quote["vat_amount"] if include_vat else 0.0
            subtotal = round(net_fare + parking_fee + dropoff_fee + congestion_charge, 2)
            total_fare = round(subtotal + vat_amount, 2)
            distance_mi = verified_quote["distance_miles"]
            duration_min = round(verified_quote["duration_minutes"])
            pickup_lat, pickup_lng = (verified_quote["pickup_location"][k] for k in ("lat", "lng"))
            dropoff_lat, dropoff_lng = (verified_quote["dropoff_location"][k] for k in ("lat", "lng"))

        else:
            pickup_lat, pickup_lng = _resolve_booking_coords(
                payload.get("pickup_address"), payload.get("pickup_lat"), payload.get("pickup_lng")
            )
            dropoff_lat, dropoff_lng = _resolve_booking_coords(
                payload.get("dropoff_address"), payload.get("dropoff_lat"), payload.get("dropoff_lng"),
                fallback=(pickup_lat, pickup_lng) if pickup_lat is not None else None,
            )

            if None not in (pickup_lat, pickup_lng, dropoff_lat, dropoff_lng):
                dlat = (dropoff_lat - pickup_lat) * 69.0
                dlng = (dropoff_lng - pickup_lng) * 43.0
                calculated_dist = max(round(math.sqrt(dlat*dlat + dlng*dlng) * 1.25, 1), 1.0)
            else:
                calculated_dist = 10.0
            calculated_dur = int(calculated_dist * 2.4 + 10)

            distance_mi = float(payload.get("estimated_distance_mi", calculated_dist))
            duration_min = int(payload.get("estimated_duration_min", calculated_dur))

            normalized_vehicle = normalize_vehicle_tier(payload["vehicle_class"])

            # Service type detection & fare computation
            detected_service = detect_service_type(payload["pickup_address"], payload["dropoff_address"], payload.get("service_type"))
            service_type = payload.get("service_type") or detected_service
            hours_booked = int(payload.get("hours_booked", payload.get("hours", 0)) or 0)

            fare_result = calculate_fare(
                vehicle_class=normalized_vehicle,
                service_type=service_type,
                pickup=payload["pickup_address"],
                dropoff=payload["dropoff_address"],
                hours=hours_booked,
                distance_mi=distance_mi
            )

            net_fare = fare_result["net_fare"]
            parking_fee = fare_result.get("parking_fee", 0.0)
            dropoff_fee = fare_result.get("dropoff_fee", 0.0)
            congestion_charge = float(payload.get("congestion_charge", fare_result.get("congestion_charge", 0.0)))
            subtotal = round(net_fare + parking_fee + dropoff_fee + congestion_charge, 2)
            vat_amount = round((net_fare + parking_fee + dropoff_fee) * 0.20, 2) if include_vat else 0.0
            total_fare = round(subtotal + vat_amount, 2)
            # Legacy mode only; signed-quote mode above never trusts browser totals.
            if payload.get("total_fare"):
                try:
                    legacy_total=float(payload["total_fare"])
                    if math.isfinite(legacy_total) and legacy_total>0: total_fare=round(legacy_total,2)
                except (ValueError,TypeError): pass

        # Credit Card Payment Pre-Authorization Processing (Strict Stripe Verification)
        if None in (pickup_lat, pickup_lng, dropoff_lat, dropoff_lng):
            conn.close()
            self.send_json({"error": "The pickup or destination could not be verified. Choose a matching address suggestion and try again."}, 422)
            return

        payment_method_id = payload.get("payment_method_id")
        confirmation_token = payload.get("confirmation_token")
        if confirmation_token and (
            not isinstance(confirmation_token, str)
            or not re.fullmatch(r"ctoken_[A-Za-z0-9]+", confirmation_token)
        ):
            conn.close()
            self.send_json({"error": "Invalid wallet payment reference."}, 400)
            return
        stripe_intent_id = None
        card_num_raw = str(payload.get("card_number") or payload.get("cardNumber") or "").replace(" ", "").replace("-", "")
        card_holder = payload.get("cardholder_name") or payload.get("cardholderName") or payload.get("customer_name") or ""
        card_exp = payload.get("card_expiry") or payload.get("cardExpiry") or ""
        card_cvc = payload.get("card_cvc") or payload.get("cardCvc") or ""

        payment_status = "PENDING_PAYMENT"
        payment_method = "INVOICE"
        card_brand = None
        card_last4 = None
        card_auth_code = None
        preauth_amount = 0.0
        preauth_at = None

        existing_intent=payload.get('payment_intent_id')
        test_no_charge = bool(payload.get("test_no_charge") or str(payload.get("payment_mode", "")).upper() == "TEST_PREAUTH")
        matched_corporate = get_corporate_account_by_email(payload.get("customer_email"), conn)
        is_corporate_booking = bool(corporate_name) or matched_corporate is not None
        binding_fields=['stops','customer_name','customer_email','customer_phone','pickup_address','dropoff_address','pickup_datetime','vehicle_class','service_type','hours','passenger_count','large_cases','medium_cases','hand_luggage']
        binding=hashlib.sha256(json.dumps({k:payload.get(k) for k in binding_fields},sort_keys=True).encode()).hexdigest()
        if is_corporate_booking:
            payment_method = "CORPORATE_INVOICE"
            payment_status = "CORPORATE_INVOICE"
            corp_label = corporate_name or (matched_corporate["company_name"] if matched_corporate else "")
            card_brand = f"Corporate Account ({corp_label})" if corp_label else "Corporate Account (Invoice)"
            card_last4 = None
            card_auth_code = f"CORP-{code}"
            preauth_amount = total_fare
            preauth_at = now_str
        elif service_type == "Open hours chauffeur service":
            payment_method = "INVOICE"
        elif test_no_charge:
            payment_method = "TEST_PREAUTH"
            payment_status = "PRE_AUTHORIZED"
            card_brand = str(payload.get("card_brand") or "Visa (Test — No Charge)")
            card_last4 = str(payload.get("card_last4") or "4242")[-4:]
            card_auth_code = f"TEST-HOLD-{code}"
            preauth_amount = total_fare
            preauth_at = now_str
        elif STRIPE_SECRET_KEY and (payment_method_id or confirmation_token or existing_intent or (card_num_raw and len(card_num_raw) >= 12)):
            if existing_intent:
                prior=cursor.execute('SELECT id,confirmation_code,total_fare,payment_status FROM bookings WHERE stripe_payment_intent_id=?',(existing_intent,)).fetchone()
                if prior:
                    conn.close(); self.send_json({'error':'This payment has already been used for a booking. Contact us with your payment reference.'},409); return
            pm_id = payment_method_id
            if not pm_id and card_num_raw:
                pm_res = stripe_create_payment_method_from_card(card_num_raw, card_exp, card_cvc, card_holder)
                if pm_res.get("error"):
                    conn.close()
                    self.send_json({"error": f"Card validation error: {pm_res['error']}"}, 400)
                    return
                pm_id = pm_res["id"]

            stripe_res = stripe_create_preauth_hold(
                amount_gbp=total_fare,
                payment_method_id=pm_id,
                customer_email=payload.get("customer_email"),
                customer_name=payload.get("customer_name"),
                description=f"GA Chauffeur Booking {code}", binding=binding, existing_intent=existing_intent,
                **({"confirmation_token": confirmation_token} if confirmation_token else {})
            )
            if stripe_res.get('requires_action'):
                conn.close();self.send_json(stripe_res);return
            if "error" in stripe_res:
                conn.close()
                self.send_json({"error": f"Card pre-authorisation declined by Stripe: {stripe_res['error']}"}, 400)
                return

            # Explicit check of Stripe status
            stripe_status = stripe_res.get("status")
            if stripe_status not in ("requires_capture", "succeeded"):
                conn.close()
                self.send_json({"error": f"Stripe pre-authorisation hold could not be verified (status: {stripe_status})."}, 400)
                return

            payment_method = "STRIPE"
            payment_status = "PRE_AUTHORIZED"
            card_brand = stripe_res.get("brand", "Card")
            card_last4 = stripe_res.get("last4", "••••")
            card_auth_code = stripe_res["payment_intent_id"]
            stripe_intent_id = stripe_res["payment_intent_id"]
            preauth_amount = total_fare
            preauth_at = now_str
        elif card_num_raw and len(card_num_raw) >= 12:
            # Card entered but Stripe is not configured: record as PENDING_PAYMENT, NEVER falsely claim PRE_AUTHORIZED
            payment_method = "CREDIT_CARD"
            payment_status = "PENDING_PAYMENT"
            if card_num_raw.startswith("4"):
                card_brand = "Visa"
            elif card_num_raw.startswith(("51", "52", "53", "54", "55", "22", "23", "24", "25", "26", "27")):
                card_brand = "Mastercard"
            elif card_num_raw.startswith(("34", "37")):
                card_brand = "American Express"
            else:
                card_brand = "Card"
            card_last4 = card_num_raw[-4:]
            card_auth_code = None
            preauth_amount = 0.0
            preauth_at = None

        flight_num = payload.get("flight_number")
        flight_status = "Manual flight check required — automatic monitoring not connected" if flight_num else None

        pickup_unit = payload.get("pickup_unit", "")
        dropoff_unit = payload.get("dropoff_unit", "")
        large_cases = int(payload.get("large_cases", 1) if "large_cases" in payload else 1)
        medium_cases = int(payload.get("medium_cases", 0) or 0)
        hand_luggage = int(payload.get("hand_luggage", 1) if "hand_luggage" in payload else 1)
        if normalized_vehicle == "mercedes_s_class":
            large_cases = min(large_cases, 1)
            medium_cases = 0
            hand_luggage = min(hand_luggage, 1)
        raw_passengers = payload.get("passenger_count", payload.get("passengers", 1))
        passenger_count = int(1 if raw_passengers in (None, "") else raw_passengers)
        if not dispatch and passenger_count < 1:
            passenger_count = 1
        luggage_count = int(payload.get("luggage_count", large_cases + medium_cases) if "luggage_count" in payload else (large_cases + medium_cases))
        if normalized_vehicle == "mercedes_s_class":
            luggage_count = min(max(luggage_count, large_cases), 1)

        cursor.execute("""
        INSERT INTO bookings (
            id, confirmation_code, customer_name, customer_phone, customer_email, vip_level,
            service_type, pickup_address, pickup_unit, pickup_lat, pickup_lng,
            dropoff_address, dropoff_unit, dropoff_lat, dropoff_lng,
            pickup_datetime, hours_booked, flight_number, flight_status, vehicle_class,
            passenger_count, luggage_count, large_cases, medium_cases, hand_luggage,
            special_requests, estimated_distance_mi, estimated_duration_min,
            fare_amount, vat_amount, total_fare, currency, source, status, chauffeur_id,
            parking_fee, congestion_charge, payment_status, payment_method,
            card_brand, card_last4, card_auth_code, preauth_amount, preauth_at,
            stripe_payment_intent_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            booking_id, code, payload["customer_name"], payload["customer_phone"], payload["customer_email"],
            payload.get("vip_level", "Executive"), service_type, payload["pickup_address"], pickup_unit,
            pickup_lat, pickup_lng, payload["dropoff_address"], dropoff_unit, dropoff_lat, dropoff_lng,
            payload["pickup_datetime"], hours_booked, flight_num, flight_status, normalized_vehicle,
            passenger_count, luggage_count, large_cases, medium_cases, hand_luggage,
            payload.get("special_requests", ""), distance_mi, duration_min,
            net_fare, vat_amount, total_fare, "GBP", source, "CONFIRMED", None,
            parking_fee, congestion_charge, payment_status, payment_method,
            card_brand, card_last4, card_auth_code, preauth_amount, preauth_at,
            stripe_intent_id, now_str, now_str
        ))

        send_arrival_notification = 0 if payload.get("send_arrival_notification") is False else 1
        send_booking_confirmation_pref = 1 if send_confirmation else 0
        cursor.execute(
            "UPDATE bookings SET dropoff_fee=?, stops=?, send_booking_confirmation=?, send_arrival_notification=? WHERE id=?",
            (dropoff_fee, json.dumps(stops), send_booking_confirmation_pref, send_arrival_notification, booking_id),
        )

        vehicle_name = VEHICLE_CONFIGS[normalized_vehicle]["name"]
        full_pickup_addr = payload["pickup_address"] + (f" ({pickup_unit})" if pickup_unit else "")
        full_dropoff_addr = payload["dropoff_address"] + (f" ({dropoff_unit})" if dropoff_unit else "")
        special_req_str = payload.get("special_requests", "") or ""
        email_subject = f"Booking Confirmation: {code} - GA Chauffeur Services Limited"
        html_email = build_luxury_email_html(
            stops=stops,
            booking_ref=code,
            customer_name=payload["customer_name"],
            pickup_addr=full_pickup_addr,
            dropoff_addr=full_dropoff_addr,
            pickup_dt=payload["pickup_datetime"],
            vehicle_tier=normalized_vehicle,
            net_fare=net_fare,
            vat_amt=vat_amount,
            total_fare=total_fare,
            service_type=service_type,
            passengers=passenger_count,
            large_cases=large_cases,
            medium_cases=medium_cases,
            hand_luggage=hand_luggage,
            flight=flight_num,
            parking_fee=parking_fee,
            dropoff_fee=dropoff_fee,
            congestion_charge=congestion_charge,
            card_brand=card_brand,
            card_last4=card_last4,
            card_auth_code=card_auth_code,
            duration_min=duration_min,
            hours_booked=hours_booked,
            distance_mi=distance_mi,
            special_requests=special_req_str,
            customer_phone=payload["customer_phone"],
            customer_email=payload["customer_email"],
            payment_status=payment_status
        )

        plain_text_email = build_luxury_email_text(
            booking_ref=code,
            customer_name=payload["customer_name"],
            pickup_addr=full_pickup_addr,
            dropoff_addr=full_dropoff_addr,
            pickup_dt=payload["pickup_datetime"],
            vehicle_name=vehicle_name,
            net_fare=net_fare,
            vat_amt=vat_amount,
            total_fare=total_fare,
            service_type=service_type,
            passengers=passenger_count,
            large_cases=large_cases,
            medium_cases=medium_cases,
            hand_luggage=hand_luggage,
            flight=flight_num,
            special_requests=special_req_str,
            parking_fee=parking_fee,
            dropoff_fee=dropoff_fee,
            congestion_charge=congestion_charge,
            card_brand=card_brand,
            card_last4=card_last4,
            card_auth_code=card_auth_code,
            duration_min=duration_min,
            hours_booked=hours_booked,
            distance_mi=distance_mi,
            customer_email=payload["customer_email"],
            stops=stops,
        )

        send_success, delivery_note = (False, "Confirmation not requested.")
        if send_confirmation:
            send_success, delivery_note = self.send_customer_confirmation(conn, booking_id, payload["customer_email"], email_subject, html_email, plain_text_email)
        owner_inbox = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
        owner_subject = f"🚨 NEW BOOKING {code}: {payload['customer_name']} — {payload['pickup_datetime']} ({vehicle_name}) [£{total_fare:.2f}]"
        owner_html = build_owner_booking_alert_html(
            booking_ref=code,
            customer_name=payload["customer_name"],
            customer_phone=payload["customer_phone"],
            customer_email=payload["customer_email"],
            pickup_addr=full_pickup_addr,
            dropoff_addr=full_dropoff_addr,
            pickup_dt=payload["pickup_datetime"],
            vehicle_tier=normalized_vehicle,
            net_fare=net_fare,
            vat_amt=vat_amount,
            total_fare=total_fare,
            service_type=service_type,
            passengers=passenger_count,
            large_cases=large_cases,
            medium_cases=medium_cases,
            hand_luggage=hand_luggage,
            flight=flight_num,
            special_requests=special_req_str,
            parking_fee=parking_fee,
            dropoff_fee=dropoff_fee,
            congestion_charge=congestion_charge,
            card_brand=card_brand,
            card_last4=card_last4,
            card_auth_code=card_auth_code,
            payment_status=payment_status,
            source=source,
            duration_min=duration_min,
            hours_booked=hours_booked,
            distance_mi=distance_mi
        )
        owner_text = (
            f"NEW BOOKING ALERT — {code}\n"
            f"Source: {source}\n"
            f"Customer: {payload['customer_name']}\n"
            f"Phone: {payload['customer_phone']}\n"
            f"Email: {payload['customer_email']}\n\n"
            + plain_text_email
        )
        confirmation_ids = []
        if send_confirmation:
            send_smtp_email(owner_inbox, owner_subject, owner_html, owner_text, reply_to=payload["customer_email"])
            cnf_email_id = f"CNF-{random.randint(1000, 9999)}"
            track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
            email_status = ("SENT" if track_meta.get("resend_email_id") else "DELIVERED") if send_success else "FAILED"

            cursor.execute("""
            INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at, tracking_token, resend_email_id, delivered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                cnf_email_id, booking_id, "EMAIL", payload["customer_email"],
                email_subject, plain_text_email, email_status, now_str,
                track_meta.get("tracking_token"), track_meta.get("resend_email_id"), track_meta.get("delivered_at")
            ))

            cnf_sms_id = f"CNF-{random.randint(1000, 9999)}"
            sms_content = (
                f"GA Chauffeurs: Confirmed booking {code} for {payload['customer_name']}. "
                f"Vehicle: {vehicle_name}. Pickup: {payload['pickup_datetime']} at {payload['pickup_address']}. "
                f"Track & Details: https://gachauffeurs.co.uk/track/{code}"
            )

            cursor.execute("""
            INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                cnf_sms_id, booking_id, "SMS", payload["customer_phone"],
                f"GA Chauffeurs Booking {code}", sms_content, "DELIVERED", now_str
            ))

            confirmation_ids.extend((cnf_email_id, cnf_sms_id))

        action_note = "Booking created and confirmation email processed." if send_confirmation else "Booking created without sending confirmation."
        if manual_net_pence is not None:
            action_note += f" Manual price before VAT: £{net_fare:.2f} (+ £{vat_amount:.2f} VAT = £{total_fare:.2f})."
        self.log_booking_action(conn, booking_id, None, "BOOKING_CREATED",
                                "Customer · " + payload["customer_name"] if source == "WEBSITE_GACHAUFFEURS" else "Dispatch account",
                                action_note)

        saved_booking = dict(cursor.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone())
        effective_corporate_name = corporate_name or (matched_corporate["company_name"] if matched_corporate else "")
        invoice_id, _ = dispatch_invoices.from_booking(conn, saved_booking, corporate_name=effective_corporate_name)
        invoice_number = dispatch_invoices.number(invoice_id)

        conn.commit()
        conn.close()



        result = {
            "id": booking_id,
            "confirmation_code": code,
            "reference_number": code,
            "vehicle_name": vehicle_name,
            "base_fare": net_fare,
            "net_fare": net_fare,
            "parking_fee": parking_fee,
            "congestion_charge": congestion_charge,
            "subtotal": subtotal,
            "vat_amount": vat_amount,
            "total_fare": total_fare,
            "fare_amount": net_fare,
            "manual_price": manual_net_pence is not None,
            "service_type": service_type,
            "currency": "GBP",
            "distance_mi": distance_mi,
            "duration_min": duration_min,
            "status": "CONFIRMED",
            "payment_status": payment_status,
            "payment_method": payment_method,
            "card_brand": card_brand,
            "card_last4": card_last4,
            "card_auth_code": card_auth_code,
            "preauth_amount": preauth_amount,
            "email_dispatched_to": payload["customer_email"] if send_success else None,
            "confirmation_sent": send_success,
            "confirmations": confirmation_ids,
            "invoice_id": invoice_id,
            "invoice_number": invoice_number,
            "delivery_note": delivery_note
        }

        broadcast_event("booking_created", result)
        result = {**result, "manage_url": customer_manage_url(code, payload["customer_email"])}
        self.send_json({"success": True, "booking": result, "message": f"Job {code} created. {delivery_note}"}, 201)

    def handle_allocate_chauffeur(self, booking_id, payload):
        chauffeur_id = payload.get("chauffeur_id")
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")

        cursor.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,))
        booking = cursor.fetchone()
        if not booking:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(booking)

        if chauffeur_id == "UNALLOCATE":
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if booking.get("chauffeur_id"):
                cursor.execute("UPDATE chauffeurs SET status = 'AVAILABLE', active_booking_id = NULL WHERE id = ? AND active_booking_id = ?", (booking["chauffeur_id"], booking_id))
            cursor.execute("UPDATE bookings SET chauffeur_id = NULL, assigned_vehicle_model = NULL, assigned_vehicle_plate = NULL, status = 'PENDING', updated_at = ? WHERE id = ?", (now_str, booking_id))
            self.log_booking_action(conn, booking_id, booking.get("chauffeur_id"), "CHAUFFEUR_REMOVED",
                                    "Dispatch account", "Chauffeur removed from booking.")
            conn.commit()
            conn.close()
            if booking.get("chauffeur_id"):
                broadcast_event("chauffeur_removed", {"booking_id": booking_id, "old_chauffeur_id": booking["chauffeur_id"]})
            self.send_json({"success": True, "booking_id": booking_id, "chauffeur": None, "status": "PENDING"})
            return

        booked_tier = vehicle_tier_key(booking["vehicle_class"])
        if not booked_tier:
            conn.close()
            self.send_json({"error": "Set the booking vehicle class before allocating it."}, 409)
            return

        def matches_vehicle(candidate):
            configured = vehicle_tier_key(candidate["vehicle_class"])
            model = vehicle_tier_key(candidate["vehicle_model"])
            return configured == booked_tier and model in (None, configured)

        vehicle_id = payload.get("vehicle_id")
        if vehicle_id is not None and (not isinstance(vehicle_id, str) or not vehicle_id):
            conn.close()
            self.send_json({"error": "Choose a fleet vehicle."}, 400)
            return

        if not chauffeur_id or chauffeur_id == "auto":
            available = cursor.execute("""
                SELECT * FROM chauffeurs WHERE status = 'AVAILABLE'
                ORDER BY rating DESC, trips_count DESC
            """).fetchall()
            chauffeur = next((candidate for candidate in available if matches_vehicle(candidate)), None)
            if not chauffeur:
                conn.close()
                self.send_json({"error": "No available chauffeur has the booked vehicle class."}, 409)
                return
            chauffeur_id = chauffeur["id"]
        else:
            chauffeur = cursor.execute("SELECT * FROM chauffeurs WHERE id = ?", (chauffeur_id,)).fetchone()
            if not chauffeur:
                conn.close()
                self.send_json({"error": "Chauffeur not found"}, 404)
                return

        if vehicle_id and vehicle_id.startswith("fleet:"):
            vehicle = cursor.execute("SELECT * FROM fleet_vehicles WHERE id=?", (vehicle_id[6:],)).fetchone()
        elif vehicle_id:
            vehicle = cursor.execute("SELECT * FROM chauffeurs WHERE id=?", (vehicle_id,)).fetchone()
        else:
            vehicle = dispatch_fleet.profile_vehicle(conn, chauffeur) or chauffeur
        if not vehicle or not matches_vehicle(vehicle) or not vehicle["license_plate"]:
            conn.close()
            self.send_json({"error": f"Choose a fleet vehicle in the booked class: {VEHICLE_CONFIGS[booked_tier]['name']}."}, 409)
            return
        chauffeur = dict(chauffeur)
        chauffeur.update({field: vehicle[field] for field in ("vehicle_model", "license_plate", "vehicle_class")})
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        booking_status = booking["status"] if booking["chauffeur_id"] == chauffeur_id else "ASSIGNED"

        prev_chauffeur_id = booking["chauffeur_id"]
        if not prev_chauffeur_id:
            prev_row = cursor.execute(
                "SELECT chauffeur_id FROM action_logs WHERE booking_id = ? AND action = 'CHAUFFEUR_REMOVED' AND chauffeur_id IS NOT NULL ORDER BY id DESC LIMIT 1",
                (booking_id,),
            ).fetchone()
            if prev_row:
                prev_chauffeur_id = prev_row["chauffeur_id"]
        reassigned = bool(prev_chauffeur_id and prev_chauffeur_id != chauffeur_id)
        if booking["chauffeur_id"] and booking["chauffeur_id"] != chauffeur_id:
            cursor.execute("""
            UPDATE chauffeurs SET status = 'AVAILABLE', active_booking_id = NULL WHERE id = ?
            """, (booking["chauffeur_id"],))

            self.log_booking_action(conn, booking_id, booking["chauffeur_id"], "CHAUFFEUR_REMOVED",
                                    "Dispatch account", "Booking reassigned to another chauffeur.")

        cursor.execute("""
        UPDATE chauffeurs SET status = 'ON_TRIP', active_booking_id = ? WHERE id = ?
        """, (booking_id, chauffeur_id))

        cursor.execute("""
        UPDATE bookings SET chauffeur_id = ?, assigned_vehicle_model = ?, assigned_vehicle_plate = ?,
                            status = ?, updated_at = ? WHERE id = ?
        """, (chauffeur_id, chauffeur["vehicle_model"], chauffeur["license_plate"], booking_status, now_str, booking_id))

        self.log_booking_action(conn, booking_id, chauffeur_id, "CHAUFFEUR_ALLOCATED", "Dispatch account",
                                f"Chauffeur allocated: {chauffeur['name']} · {chauffeur['vehicle_model']} ({chauffeur['license_plate']})")

        conn.commit()
        conn.close()

        # Send Chauffeur Assigned / Chauffeur Update email with driver & vehicle details when enabled
        allocation_email_sent = False
        allocation_email_note = ""
        explicit_send = payload.get("send_allocation_email")
        if explicit_send is None:
            should_send_alloc = bool(booking.get("send_booking_confirmation", 1))
        else:
            should_send_alloc = bool(explicit_send)
        changed_assignment = (
            booking.get("chauffeur_id") != chauffeur_id
            or (booking.get("assigned_vehicle_plate") or "") != (chauffeur.get("license_plate") or "")
            or explicit_send is True
        )
        cust_email = str(booking.get("customer_email") or "").strip()
        if should_send_alloc and changed_assignment and cust_email and "@" in cust_email:
            email_subject = (
                f"Chauffeur Update: {chauffeur_first_name(chauffeur)} - {booking['confirmation_code']}"
                if reassigned
                else f"Chauffeur Assigned: {chauffeur_first_name(chauffeur)} - {booking['confirmation_code']}"
            )
            html_email = build_luxury_email_html(
                stops=journey_stops.load(booking.get("stops")),
                hours_booked=booking.get("hours_booked", 0),
                booking_ref=booking["confirmation_code"],
                customer_name=booking["customer_name"],
                pickup_addr=booking["pickup_address"],
                dropoff_addr=booking["dropoff_address"],
                pickup_dt=booking["pickup_datetime"],
                vehicle_tier=booking["vehicle_class"],
                net_fare=booking.get("fare_amount", 165.0),
                vat_amt=booking.get("vat_amount"),
                total_fare=booking.get("total_fare"),
                service_type=booking.get("service_type", "Airport Transfer"),
                passengers=booking.get("passenger_count", 1),
                large_cases=booking.get("large_cases", 0),
                medium_cases=booking.get("medium_cases", 0),
                hand_luggage=booking.get("hand_luggage", 0),
                chauffeur=chauffeur,
                flight=booking.get("flight_number"),
                parking_fee=booking.get("parking_fee", 0),
                dropoff_fee=booking.get("dropoff_fee", 0),
                congestion_charge=booking.get("congestion_charge", 0),
                card_brand=booking.get("card_brand"),
                card_last4=booking.get("card_last4"),
                card_auth_code=booking.get("card_auth_code"),
                duration_min=booking.get("estimated_duration_min", 0),
                distance_mi=booking.get("estimated_distance_mi", 0.0),
                special_requests=booking.get("special_requests", ""),
                customer_phone=booking.get("customer_phone", ""),
                customer_email=cust_email,
                payment_status=booking.get("payment_status"),
                chauffeur_changed=reassigned,
            )
            plain_text_email = build_luxury_email_text(
                stops=journey_stops.load(booking.get("stops")),
                hours_booked=booking.get("hours_booked", 0),
                service_type=booking.get("service_type", "Airport Transfer"),
                booking_ref=booking["confirmation_code"],
                customer_name=booking["customer_name"],
                pickup_addr=booking["pickup_address"],
                dropoff_addr=booking["dropoff_address"],
                pickup_dt=booking["pickup_datetime"],
                vehicle_name=booking["vehicle_class"],
                net_fare=booking.get("fare_amount"),
                vat_amt=booking.get("vat_amount"),
                total_fare=booking.get("total_fare"),
                chauffeur=chauffeur,
                flight=booking.get("flight_number"),
                special_requests=booking.get("special_requests", ""),
                parking_fee=booking.get("parking_fee"),
                dropoff_fee=booking.get("dropoff_fee"),
                congestion_charge=booking.get("congestion_charge"),
                customer_email=cust_email,
                chauffeur_changed=reassigned,
            )
            with db.get_connection() as econn:
                send_ok, allocation_email_note = self.send_customer_confirmation(
                    econn, booking_id, cust_email, email_subject, html_email, plain_text_email,
                    category="ALLOCATION",
                )
                allocation_email_sent = bool(send_ok)
                track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
                alloc_status = ("SENT" if track_meta.get("resend_email_id") else "DELIVERED") if send_ok else "FAILED"
                econn.execute("""
                    INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at, tracking_token, resend_email_id, delivered_at)
                    VALUES (?, ?, 'EMAIL', ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    f"CNF-{uuid.uuid4().hex[:10]}", booking_id, cust_email, email_subject, plain_text_email,
                    alloc_status, now_str,
                    track_meta.get("tracking_token"), track_meta.get("resend_email_id"), track_meta.get("delivered_at"),
                ))
                econn.commit()

        broadcast_event("chauffeur_allocated", {
            "booking_id": booking_id,
            "chauffeur_id": chauffeur_id,
            "chauffeur_name": chauffeur["name"],
            "old_chauffeur_id": booking["chauffeur_id"] if booking["chauffeur_id"] != chauffeur_id else None,
            "status": booking_status,
            "allocation_email_sent": allocation_email_sent,
        })

        self.send_json({
            "success": True,
            "booking_id": booking_id,
            "chauffeur": chauffeur,
            "status": booking_status,
            "allocation_email_sent": allocation_email_sent,
            "allocation_email_note": allocation_email_note,
        })

    def log_booking_action(self, conn, booking_id, chauffeur_id, action, actor, details, *, lat=None, lng=None, pickup_dist_mi=None, dropoff_dist_mi=None):
        connection_ip = getattr(self, "client_address", ("",))[0]
        headers = getattr(self, "headers", {})
        trace = str(headers.get("Rndr-Id") or headers.get("CF-Ray") or "")[:100]
        forwarded = str(headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        try:
            # Record the socket peer where there is no hosting trace. The UI labels proxy IPs as observed.
            observed_ip = str(ipaddress.ip_address(forwarded if trace and forwarded else connection_ip))
        except ValueError:
            observed_ip = None
        auth_user = resolve_auth_user(headers) if headers else None
        effective_actor = actor
        if auth_user and str(actor or "").lower().startswith(("dispatch", "dispatcher")):
            effective_actor = f"{auth_user['display_name']} ({auth_user['username']})"
        conn.execute("""
            INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp,
                                     request_ip, network_trace, lat, lng, pickup_dist_mi, dropoff_dist_mi)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (booking_id, chauffeur_id, action, effective_actor, details,
              datetime.now(timezone.utc).isoformat(timespec="seconds"), observed_ip, trace or None,
              lat, lng, pickup_dist_mi, dropoff_dist_mi))
        if auth_user and not str(actor or "").startswith("Driver"):
            b_ref = booking_id
            try:
                b_row = conn.execute("SELECT confirmation_code FROM bookings WHERE id=?", (booking_id,)).fetchone()
                if b_row and b_row["confirmation_code"]:
                    b_ref = b_row["confirmation_code"]
            except Exception:
                pass
            record_user_audit(conn, auth_user, f"BOOKING_{action}", "booking", str(b_ref or ""), str(details or ""))

    def handle_edit_booking(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(row)
        real_id = booking["id"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        customer_name = passenger_display_name(payload.get("customer_name", booking.get("customer_name")),
                                               payload.get("customer_title"))
        customer_phone = str(payload.get("customer_phone", booking.get("customer_phone", ""))).strip()
        customer_email = str(payload.get("customer_email", booking.get("customer_email", ""))).strip()
        pickup_datetime = str(payload.get("pickup_datetime", booking.get("pickup_datetime", ""))).strip().replace("T", " ")
        pickup_address = str(payload.get("pickup_address", booking.get("pickup_address", ""))).strip()
        dropoff_address = str(payload.get("dropoff_address", booking.get("dropoff_address", ""))).strip()
        flight_number = str(payload.get("flight_number") if "flight_number" in payload else (booking.get("flight_number") or "")).strip() or None
        vehicle_class = normalize_vehicle_tier(payload.get("vehicle_class", booking.get("vehicle_class", "mercedes_s_class")))
        if booking["chauffeur_id"] and vehicle_class != vehicle_tier_key(booking["vehicle_class"]):
            assigned = cursor.execute("SELECT vehicle_class, vehicle_model FROM chauffeurs WHERE id = ?",
                                      (booking["chauffeur_id"],)).fetchone()
            if booking.get("assigned_vehicle_plate") or not assigned or vehicle_tier_key(assigned["vehicle_class"]) != vehicle_class or vehicle_tier_key(assigned["vehicle_model"]) not in (None, vehicle_class):
                conn.close()
                self.send_json({"error": "Remove the current chauffeur before changing the booking vehicle class."}, 409)
                return
        passenger_count = int(payload.get("passenger_count", booking.get("passenger_count", 1)) or 1)
        luggage_count = int(payload.get("luggage_count", booking.get("luggage_count", 1)) or 0)
        large_cases = int(payload.get("large_cases", booking.get("large_cases", luggage_count)) or 0)
        medium_cases = int(payload.get("medium_cases", booking.get("medium_cases", 0)) or 0)
        hand_luggage = int(payload.get("hand_luggage", booking.get("hand_luggage", 1)) or 0)
        if vehicle_class == "mercedes_s_class":
            large_cases = min(max(large_cases, min(luggage_count, 1)), 1)
            medium_cases = 0
            hand_luggage = min(hand_luggage, 1)
            luggage_count = min(luggage_count, 1)
        special_requests = str(payload.get("special_requests") if "special_requests" in payload else (booking.get("special_requests") or "")).strip()

        try:
            stops = journey_stops.validate(payload.get("stops", journey_stops.load(booking.get("stops"))))
        except ValueError as error:
            conn.close()
            self.send_json({"error": str(error)}, 400)
            return
        encoded_stops = json.dumps(stops)
        net_fare = float(payload.get("fare_amount", booking.get("fare_amount", 165.0)) or 0.0)
        parking_fee = float(payload.get("parking_fee", booking.get("parking_fee", 0.0)) or 0.0)
        dropoff_fee = float(payload.get("dropoff_fee", booking.get("dropoff_fee", 0.0)) or 0.0)
        congestion_charge = float(payload.get("congestion_charge", booking.get("congestion_charge", 0.0)) or 0.0)
        try:
            waiting_fee = dispatch_invoices.pence(payload.get("waiting_fee", booking["waiting_fee"])) / 100
            extra_stops_fee = dispatch_invoices.pence(payload.get("extra_stops_fee", booking["extra_stops_fee"])) / 100
        except ValueError as error:
            conn.close()
            self.send_json({"error": str(error)}, 400)
            return
        taxable = net_fare + parking_fee + dropoff_fee + waiting_fee + extra_stops_fee
        if "include_vat" in payload:
            include_vat = payload.get("include_vat") is not False
        else:
            include_vat = bool(float(booking.get("vat_amount") or 0) > 0 or float(booking.get("fare_amount") or 0) == 0)
        vat_amount = round(taxable * 0.20, 2) if include_vat else 0.0
        total_fare = round(taxable + vat_amount + congestion_charge, 2)
        send_booking_confirmation_pref = (
            1 if payload.get("send_booking_confirmation") else 0
        ) if "send_booking_confirmation" in payload else int(booking.get("send_booking_confirmation", 1) or 0)
        send_arrival_notification_pref = (
            1 if payload.get("send_arrival_notification") else 0
        ) if "send_arrival_notification" in payload else int(booking.get("send_arrival_notification", 1) or 0)

        cursor.execute("""
            UPDATE bookings SET
                customer_name = ?,
                customer_phone = ?,
                customer_email = ?,
                pickup_datetime = ?,
                pickup_address = ?,
                dropoff_address = ?,
                flight_number = ?,
                vehicle_class = ?,
                passenger_count = ?,
                luggage_count = ?,
                large_cases = ?,
                medium_cases = ?,
                hand_luggage = ?,
                special_requests = ?,
                stops = ?,
                waiting_fee = ?,
                extra_stops_fee = ?,
                fare_amount = ?,
                parking_fee = ?,
                dropoff_fee = ?,
                congestion_charge = ?,
                vat_amount = ?,
                total_fare = ?,
                send_booking_confirmation = ?,
                send_arrival_notification = ?,
                updated_at = ?
            WHERE id = ?
        """, (
            customer_name, customer_phone, customer_email, pickup_datetime,
            pickup_address, dropoff_address, flight_number, vehicle_class,
            passenger_count, luggage_count, large_cases, medium_cases, hand_luggage,
            special_requests, encoded_stops, waiting_fee, extra_stops_fee, net_fare,
            parking_fee, dropoff_fee, congestion_charge, vat_amount, total_fare,
            send_booking_confirmation_pref, send_arrival_notification_pref,
            now_str, real_id
        ))
        corporate_account_saved = None
        if payload.get("add_corporate_account") is True:
            corp_company = str(payload.get("corporate_company_name") or "").strip() or customer_name
            try:
                corporate_account_saved = save_corporate_account(conn, corp_company, customer_name, customer_email)
            except ValueError as error:
                conn.rollback()
                conn.close()
                self.send_json({"error": str(error)}, 400)
                return
            if booking.get("payment_status") != "PAID":
                cursor.execute(
                    """UPDATE bookings
                       SET payment_method = 'CORPORATE_INVOICE',
                           payment_status = 'CORPORATE_INVOICE',
                           card_brand = ?,
                           card_auth_code = COALESCE(card_auth_code, ?),
                           updated_at = ?
                       WHERE id = ?""",
                    (f"Corporate Account ({corporate_account_saved['company_name']})",
                     f"CORP-{booking.get('confirmation_code', real_id)}", now_str, real_id)
                )
            updated_for_corp = dict(cursor.execute("SELECT * FROM bookings WHERE id=?", (real_id,)).fetchone())
            dispatch_invoices.attach_booking_to_corporate_invoice(conn, updated_for_corp, corporate_account_saved["company_name"])

        changes = dict(customer_name=customer_name, customer_phone=customer_phone, customer_email=customer_email,
                       pickup_datetime=pickup_datetime, pickup_address=pickup_address, dropoff_address=dropoff_address,
                       flight_number=flight_number, vehicle_class=vehicle_class, passenger_count=passenger_count,
                       large_cases=large_cases, medium_cases=medium_cases, hand_luggage=hand_luggage,
                       special_requests=special_requests, stops=encoded_stops, total_fare=total_fare)
        note = booking_alerts.describe_changes(booking, changes)
        driver_note = booking_alerts.describe_driver_changes(booking, changes)
        is_finished = booking.get("status") in ("COMPLETED", "CANCELLED", "DELETED")
        should_notify_driver = bool(booking.get("chauffeur_id") and not is_finished and driver_note)
        # Only attach chauffeur_id when an active job's actual journey details changed (never for email/corporate/notification toggles or completed jobs)
        self.log_booking_action(
            conn, real_id,
            booking.get("chauffeur_id") if should_notify_driver else None,
            "DISPATCH_AMENDED_BOOKING",
            "Dispatch account",
            driver_note if should_notify_driver else note,
        )
        if corporate_account_saved:
            self.log_booking_action(
                conn, real_id, None, "CORPORATE_ACCOUNT_LINKED", "Dispatch account",
                f"Added {corporate_account_saved['email']} as Corporate Account ({corporate_account_saved['company_name']}).",
            )
        grouped = cursor.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (real_id,)).fetchone()
        if grouped:
            dispatch_invoices.refresh_corporate_invoice(conn, grouped["invoice_id"])
        if booking["status"] == "COMPLETED":
            updated = dict(cursor.execute("SELECT * FROM bookings WHERE id=?", (real_id,)).fetchone())
            dispatch_invoices.from_booking(conn, {**updated, "captured_booking_amount": 0}, completed=True)
        conn.commit()
        conn.close()
        broadcast_event("booking_updated", {
            "booking_id": real_id,
            "notify_driver": should_notify_driver,
            "driver_push_text": f"{booking.get('confirmation_code')} · {customer_name} · {driver_note}" if should_notify_driver else "",
        })
        confirmation_sent = False
        queued_meta = None
        if payload.get("send_confirmation") is True:
            conf_resp, status = self._send_booking_confirmation(real_id, {
                "recipient_email": customer_email,
                "queue_for_undo": bool(payload.get("queue_for_undo")),
            })
            confirmation_sent = status == 200
            if isinstance(conf_resp, dict) and conf_resp.get("queued"):
                queued_meta = conf_resp
        self.send_json({
            "success": True,
            "booking_id": real_id,
            "confirmation_sent": confirmation_sent,
            "queued_email": queued_meta,
            "corporate_account": corporate_account_saved
        })

    def handle_send_booking_confirmation(self, booking_id, payload):
        response, status = self._send_booking_confirmation(booking_id, payload)
        self.send_json(response, status)

    def _send_booking_confirmation(self, booking_id, payload, *, accepted_driver=False):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id))
        row = cursor.fetchone()
        if not row:
            conn.close()
            return {"error": "Booking not found"}, 404

        booking = dict(row)
        real_id = booking["id"]
        code = booking.get("confirmation_code", real_id)
        recipient = str(payload.get("recipient_email") or booking.get("customer_email") or "").strip()
        if not recipient or "@" not in recipient:
            conn.close()
            return {"error": "Booking does not have a valid customer email address."}, 400

        ch_row = None
        if booking.get("chauffeur_id"):
            ch_row = cursor.execute("SELECT * FROM chauffeurs WHERE id = ?", (booking["chauffeur_id"],)).fetchone()
        chauffeur_dict = dict(ch_row) if ch_row else None
        if chauffeur_dict:
            chauffeur_dict["name"] = chauffeur_first_name(chauffeur_dict)
            chauffeur_dict["vehicle_model"] = booking.get("assigned_vehicle_model") or chauffeur_dict["vehicle_model"]
            chauffeur_dict["license_plate"] = booking.get("assigned_vehicle_plate") or chauffeur_dict["license_plate"]

        norm_veh = normalize_vehicle_tier(booking.get("vehicle_class", "mercedes_s_class"))
        veh_name = VEHICLE_CONFIGS.get(norm_veh, VEHICLE_CONFIGS["mercedes_s_class"])["name"]
        subject = f"Booking Confirmation: {code} - GA Chauffeur Services Limited"
        if accepted_driver:
            subject = f"Booking Confirmation: {code} - Chauffeur Accepted"

        html_body = build_luxury_email_html(
            stops=journey_stops.load(booking.get("stops")),
            booking_ref=code,
            customer_name=booking.get("customer_name", ""),
            pickup_addr=booking.get("pickup_address", ""),
            dropoff_addr=booking.get("dropoff_address", ""),
            pickup_dt=booking.get("pickup_datetime", ""),
            vehicle_tier=norm_veh,
            net_fare=booking.get("fare_amount", 165.0),
            vat_amt=booking.get("vat_amount"),
            total_fare=booking.get("total_fare"),
            service_type=booking.get("service_type", "Airport Transfer"),
            passengers=booking.get("passenger_count", 1),
            large_cases=booking.get("large_cases", 0),
            medium_cases=booking.get("medium_cases", 0),
            hand_luggage=booking.get("hand_luggage", 0),
            chauffeur=chauffeur_dict,
            flight=booking.get("flight_number"),
            parking_fee=booking.get("parking_fee", 0.0),
            dropoff_fee=booking.get("dropoff_fee", 0.0),
            congestion_charge=booking.get("congestion_charge", 0.0),
            card_brand=booking.get("card_brand"),
            card_last4=booking.get("card_last4"),
            card_auth_code=booking.get("card_auth_code"),
            duration_min=booking.get("estimated_duration_min", 0),
            hours_booked=booking.get("hours_booked", 0),
            distance_mi=booking.get("estimated_distance_mi", 0.0),
            special_requests=booking.get("special_requests", ""),
            customer_phone=booking.get("customer_phone", ""),
            customer_email=recipient,
            payment_status=booking.get("payment_status", "PRE_AUTHORIZED")
        )
        text_body = build_luxury_email_text(
            stops=journey_stops.load(booking.get("stops")),
            booking_ref=code,
            customer_name=booking.get("customer_name", ""),
            pickup_addr=booking.get("pickup_address", ""),
            dropoff_addr=booking.get("dropoff_address", ""),
            pickup_dt=booking.get("pickup_datetime", ""),
            vehicle_name=veh_name,
            net_fare=booking.get("fare_amount", 165.0),
            vat_amt=booking.get("vat_amount") or 0.0,
            total_fare=booking.get("total_fare") or booking.get("fare_amount", 165.0),
            service_type=booking.get("service_type", "Airport Transfer"),
            passengers=booking.get("passenger_count", 1),
            large_cases=booking.get("large_cases", 0),
            medium_cases=booking.get("medium_cases", 0),
            hand_luggage=booking.get("hand_luggage", 0),
            flight=booking.get("flight_number"),
            special_requests=booking.get("special_requests", ""),
            parking_fee=booking.get("parking_fee", 0.0),
            dropoff_fee=booking.get("dropoff_fee", 0.0),
            congestion_charge=booking.get("congestion_charge", 0.0),
            card_brand=booking.get("card_brand"),
            card_last4=booking.get("card_last4"),
            card_auth_code=booking.get("card_auth_code"),
            duration_min=booking.get("estimated_duration_min", 0),
            hours_booked=booking.get("hours_booked", 0),
            distance_mi=booking.get("estimated_distance_mi", 0.0),
            chauffeur=chauffeur_dict, customer_email=recipient
        )

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cnf_id = f"CNF-{uuid.uuid4().hex}"
        if isinstance(payload, dict) and payload.get("queue_for_undo") is True:
            try:
                attachment = self.booking_pdf_attachment(conn, real_id)
            except (LookupError, OSError, ValueError) as error:
                conn.close()
                return {"error": f"Could not prepare the booking confirmation PDF: {error}"}, 500
            cursor.execute("""
                INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
                VALUES (?, ?, 'EMAIL', ?, ?, ?, 'QUEUED', ?)
            """, (cnf_id, real_id, recipient, subject, text_body, now_str))
            conn.commit()
            conn.close()
            qmeta = enqueue_undoable_email(
                recipient, subject, html_body, text_body,
                category="CONFIRMATION", reference=code, booking_id=real_id,
                confirmation_id=cnf_id, pdf_attachment=attachment,
            )
            return {
                "success": True,
                "queued": True,
                "confirmation_id": cnf_id,
                "recipient": recipient,
                "reference": code,
                **qmeta,
            }, 200

        ok, note = self.send_customer_confirmation(conn, real_id, recipient, subject, html_body, text_body)
        track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
        cnf_status = ("SENT" if track_meta.get("resend_email_id") else "DELIVERED") if ok else "FAILED"
        cursor.execute("""
            INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at, tracking_token, resend_email_id, delivered_at)
            VALUES (?, ?, 'EMAIL', ?, ?, ?, ?, ?, ?, ?, ?)
        """, (cnf_id, real_id, recipient, subject, text_body, cnf_status, now_str,
              track_meta.get("tracking_token"), track_meta.get("resend_email_id"), track_meta.get("delivered_at")))
        conn.commit()
        conn.close()
        if not ok:
            return {"error": f"Failed to send email to {recipient}: {note}"}, 502
        return {"success": True, "recipient": recipient, "confirmation_code": code}, 200

    def _minutes_until_pickup(self, pickup_dt_str):
        raw = str(pickup_dt_str or "").strip().replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M"):
            try:
                dt = datetime.strptime(raw, fmt)
                return int(round((dt.replace(tzinfo=customer_chat.LONDON).timestamp() - time.time()) / 60.0))
            except ValueError:
                continue
        return None

    def handle_public_get_booking(self, query):
        code_raw = str(query.get("code", [""])[0] or "").strip().upper().replace(" ", "")
        email_raw = str(query.get("email", [""])[0] or "").strip().lower()
        if not code_raw or not email_raw:
            self.send_json({"error": "Enter your booking reference and email address."}, 400)
            return

        code_nodash = code_raw.replace("-", "")
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM bookings
            WHERE status <> 'DELETED' AND (UPPER(REPLACE(confirmation_code, '-', '')) = ?
               OR UPPER(confirmation_code) = ?
               OR UPPER(id) = ?)
        """, (code_nodash, code_raw, code_raw))
        row = cursor.fetchone()
        conn.close()

        if not row:
            self.send_json({"error": "Booking reference not found. Please check your reference or call +44 7886 622082."}, 404)
            return

        booking = dict(row)
        stored_email = str(booking.get("customer_email") or "").strip().lower()
        if email_raw != stored_email:
            self.send_json({"error": "The email address entered does not match this booking reference."}, 403)
            return

        mins = self._minutes_until_pickup(booking.get("pickup_datetime"))
        within_3h = (mins is not None and mins <= 180)
        pending_amend = None
        if booking.get("pending_amendment"):
            try:
                pending_amend = json.loads(booking["pending_amendment"])
            except Exception:
                pending_amend = None

        self.send_json({
            "ok": True,
            "booking": {
                "confirmation_code": booking.get("confirmation_code"),
                "customer_name": booking.get("customer_name"),
                "customer_phone": booking.get("customer_phone"),
                "customer_email": booking.get("customer_email"),
                "pickup_datetime": booking.get("pickup_datetime"),
                "pickup_address": booking.get("pickup_address"),
                "dropoff_address": booking.get("dropoff_address"),
                "stops": journey_stops.load(booking.get("stops")),
                "flight_number": booking.get("flight_number") or "",
                "vehicle_class": booking.get("vehicle_class"),
                "passenger_count": booking.get("passenger_count", 1),
                "large_cases": booking.get("large_cases", 1),
                "medium_cases": booking.get("medium_cases", 0),
                "hand_luggage": booking.get("hand_luggage", 1),
                "special_requests": booking.get("special_requests") or "",
                "status": booking.get("status"),
                "total_fare": booking.get("total_fare") or booking.get("fare_amount"),
                "minutes_until_pickup": mins,
                "within_three_hours": within_3h,
                "pending_amendment": pending_amend
            }
        })

    def handle_public_booking_amend(self, payload):
        code_raw = str(payload.get("code") or "").strip().upper().replace(" ", "")
        email_raw = str(payload.get("email") or "").strip().lower()
        if not code_raw or not email_raw:
            self.send_json({"error": "Enter your booking reference and email address."}, 400)
            return

        code_nodash = code_raw.replace("-", "")
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM bookings
            WHERE status <> 'DELETED' AND (UPPER(REPLACE(confirmation_code, '-', '')) = ?
               OR UPPER(confirmation_code) = ?
               OR UPPER(id) = ?)
        """, (code_nodash, code_raw, code_raw))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking reference not found."}, 404)
            return

        booking = dict(row)
        stored_email = str(booking.get("customer_email") or "").strip().lower()
        if email_raw != stored_email:
            conn.close()
            self.send_json({"error": "Email does not match this booking reference."}, 403)
            return

        real_id = booking["id"]
        code = booking["confirmation_code"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mins = self._minutes_until_pickup(booking.get("pickup_datetime"))
        within_3h = (mins is not None and mins <= 180)

        norm_veh = normalize_vehicle_tier(booking.get("vehicle_class", "mercedes_s_class"))
        req_dt = str(payload.get("pickup_datetime") or booking.get("pickup_datetime") or "").strip().replace("T", " ")
        try:
            req_dt = datetime.fromisoformat(req_dt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            conn.close()
            self.send_json({"error": "Select a valid pickup date and time."}, 400)
            return
        req_pu = str(payload.get("pickup_address") or booking.get("pickup_address") or "").strip()
        req_do = str(payload.get("dropoff_address") or booking.get("dropoff_address") or "").strip()
        try:
            stops = journey_stops.validate(payload.get("stops", journey_stops.load(booking.get("stops"))))
        except ValueError as error:
            conn.close()
            self.send_json({"error": str(error)}, 400)
            return
        encoded_stops = json.dumps(stops)
        req_phone = str(payload.get("customer_phone") or booking.get("customer_phone") or "").strip()
        req_flight = str(payload.get("flight_number") if "flight_number" in payload else (booking.get("flight_number") or "")).strip()
        req_pax = int(payload.get("passenger_count", booking.get("passenger_count", 1)) or 1)
        req_lg = int(payload.get("large_cases", booking.get("large_cases", 1)) or 0)
        req_md = int(payload.get("medium_cases", booking.get("medium_cases", 0)) or 0)
        req_hd = int(payload.get("hand_luggage", booking.get("hand_luggage", 1)) or 0)
        if norm_veh == "mercedes_s_class":
            req_pax = min(req_pax, 3)
            req_lg = min(req_lg, 1)
            req_md = 0
            req_hd = min(req_hd, 1)
        req_notes = str(payload.get("special_requests") if "special_requests" in payload else (booking.get("special_requests") or "")).strip()

        owner_inbox = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"

        if within_3h:
            # Within 3 hours of pickup: store as pending_amendment and require Dispatch confirmation first!
            amend_obj = {
                "requested_at": now_str,
                "pickup_datetime": req_dt,
                "pickup_address": req_pu,
                "dropoff_address": req_do,
                "stops": encoded_stops,
                "customer_phone": req_phone,
                "flight_number": req_flight,
                "passenger_count": req_pax,
                "large_cases": req_lg,
                "medium_cases": req_md,
                "hand_luggage": req_hd,
                "special_requests": req_notes
            }
            cursor.execute("UPDATE bookings SET pending_amendment = ?, updated_at = ? WHERE id = ?", (json.dumps(amend_obj), now_str, real_id))
            amend_driver_note = booking_alerts.describe_driver_changes(booking, amend_obj) or booking_alerts.describe_changes(booking, amend_obj)
            is_finished = booking.get("status") in ("COMPLETED", "CANCELLED", "DELETED")
            self.log_booking_action(conn, real_id, booking.get("chauffeur_id") if not is_finished else None, "AMENDMENT_REQUESTED_2H",
                                    "Customer · " + booking["customer_name"],
                                    amend_driver_note)
            conn.commit()
            conn.close()

            broadcast_event("amendment_requested", {
                "booking_id": real_id,
                "confirmation_code": code,
                "notify_driver": not is_finished,
                "driver_push_text": f"{code} · {booking.get('customer_name')} · Requested: {amend_driver_note}",
            })
            proposed_stops = "".join(f"<li>{html.escape(stop)}</li>" for stop in stops)
            alert_html = f"""
            <div style="font-family:sans-serif;background:#121715;color:#edf0ea;padding:24px;border:2px solid #f59e0b;border-radius:8px;max-width:600px;">
              <h2 style="color:#fbbf24;margin-top:0;">🚨 URGENT (&lt;3 Hours) Amendment Request — {code}</h2>
              <p><strong>{booking.get('customer_name')}</strong> ({booking.get('customer_phone')}) has requested an amendment within 3 hours of pickup. Please review and click <strong>Approve Edit</strong> on the Dispatch Console to confirm to the customer.</p>
              <table width="100%" style="background:#171f1b;padding:12px;border-radius:6px;font-size:13px;">
                <tr><td style="color:#aab5ae;">Requested Pickup Time:</td><td style="color:#fff;font-weight:bold;">{req_dt} (was {booking.get('pickup_datetime')})</td></tr>
                <tr><td style="color:#aab5ae;">Requested Pickup:</td><td style="color:#fff;font-weight:bold;">{req_pu}</td></tr>
                <tr><td style="color:#aab5ae;">Requested Drop-off:</td><td style="color:#fff;font-weight:bold;">{req_do}</td></tr>
                <tr><td style="color:#aab5ae;">Flight / Notes:</td><td style="color:#fff;">{req_flight or 'None'} | {req_notes or 'None'}</td></tr>
              </table>
              {f"<p>Requested stops</p><ol>{proposed_stops}</ol>" if proposed_stops else ""}
              <p style="margin-top:16px;"><a href="https://dispatch.gachauffeurs.co.uk/" style="background:#c9b894;color:#121715;padding:10px 18px;border-radius:4px;text-decoration:none;font-weight:bold;">Open Dispatch Console to Approve / Decline ↗</a></p>
            </div>
            """
            send_smtp_email(owner_inbox, f"🚨 URGENT (<3h) Amendment Request {code}: {booking.get('customer_name')}", alert_html, f"Urgent <3h amendment requested for {code}. Open https://dispatch.gachauffeurs.co.uk/ to approve.")
            self.send_json({
                "success": True,
                "mode": "REQUESTED",
                "message": "Because your pickup is within 3 hours, your amendment request has been sent to our Dispatch Team for confirmation first. You will receive an updated confirmation email as soon as Dispatch approves the change, or you may call +44 7886 622082."
            })
            return

        # More than 3 hours before pickup: apply immediately and send updated confirmation
        lug_cnt = req_lg + req_md
        if norm_veh == "mercedes_s_class":
            lug_cnt = min(max(lug_cnt, req_lg), 1)
        cursor.execute("""
            UPDATE bookings SET
                pickup_datetime = ?,
                pickup_address = ?,
                dropoff_address = ?,
                stops = ?,
                customer_phone = ?,
                flight_number = ?,
                passenger_count = ?,
                luggage_count = ?,
                large_cases = ?,
                medium_cases = ?,
                hand_luggage = ?,
                special_requests = ?,
                pending_amendment = NULL,
                updated_at = ?
            WHERE id = ?
        """, (
            req_dt, req_pu, req_do, encoded_stops, req_phone, req_flight or None,
            req_pax, lug_cnt, req_lg, req_md, req_hd, req_notes, now_str, real_id
        ))
        changes = dict(pickup_datetime=req_dt, pickup_address=req_pu, dropoff_address=req_do, stops=encoded_stops,
                       customer_phone=req_phone, flight_number=req_flight, passenger_count=req_pax,
                       large_cases=req_lg, medium_cases=req_md, hand_luggage=req_hd, special_requests=req_notes)
        cust_driver_note = booking_alerts.describe_driver_changes(booking, changes) or booking_alerts.describe_changes(booking, changes)
        is_finished = booking.get("status") in ("COMPLETED", "CANCELLED", "DELETED")
        self.log_booking_action(conn, real_id, booking.get("chauffeur_id") if not is_finished else None, "CUSTOMER_AMENDED_BOOKING",
                                "Customer · " + booking["customer_name"],
                                cust_driver_note)
        conn.commit()
        conn.close()

        broadcast_event("booking_updated", {
            "booking_id": real_id,
            "notify_driver": not is_finished,
            "driver_push_text": f"{code} · {booking.get('customer_name')} · {cust_driver_note}",
        })
        _, delivery_status = self._send_booking_confirmation(real_id, {"recipient_email": booking.get("customer_email")})
        self.send_json({"success": True, "mode": "UPDATED", "confirmation_sent": delivery_status == 200})
        return

    def handle_resolve_amendment(self, booking_id, payload):
        decision = str(payload.get("decision") or "APPROVE").upper()
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(row)
        real_id = booking["id"]
        code = booking["confirmation_code"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        raw_amend = booking.get("pending_amendment")
        if not raw_amend:
            conn.close()
            self.send_json({"error": "No pending amendment found on this booking."}, 400)
            return

        amend = json.loads(raw_amend)
        if decision == "APPROVE":
            norm_veh = normalize_vehicle_tier(booking.get("vehicle_class", "mercedes_s_class"))
            req_lg = int(amend.get("large_cases", booking.get("large_cases", 1)) or 0)
            req_md = int(amend.get("medium_cases", booking.get("medium_cases", 0)) or 0)
            req_hd = int(amend.get("hand_luggage", booking.get("hand_luggage", 1)) or 0)
            if norm_veh == "mercedes_s_class":
                req_lg = min(req_lg, 1)
                req_md = 0
                req_hd = min(req_hd, 1)
            lug_cnt = min(req_lg, 1) if norm_veh == "mercedes_s_class" else (req_lg + req_md)

            cursor.execute("""
                UPDATE bookings SET
                    pickup_datetime = ?,
                    pickup_address = ?,
                    dropoff_address = ?,
                    stops = ?,
                    customer_phone = ?,
                    flight_number = ?,
                    passenger_count = ?,
                    luggage_count = ?,
                    large_cases = ?,
                    medium_cases = ?,
                    hand_luggage = ?,
                    special_requests = ?,
                    pending_amendment = NULL,
                    updated_at = ?
                WHERE id = ?
            """, (
                amend.get("pickup_datetime", booking.get("pickup_datetime")),
                amend.get("pickup_address", booking.get("pickup_address")),
                amend.get("dropoff_address", booking.get("dropoff_address")),
                amend.get("stops", booking.get("stops") or "[]"),
                amend.get("customer_phone", booking.get("customer_phone")),
                amend.get("flight_number") or None,
                int(amend.get("passenger_count", booking.get("passenger_count", 1)) or 1),
                lug_cnt, req_lg, req_md, req_hd,
                amend.get("special_requests", booking.get("special_requests", "")),
                now_str, real_id
            ))
            approved_driver_note = booking_alerts.describe_driver_changes(booking, amend) or booking_alerts.describe_changes(booking, amend)
            is_finished = booking.get("status") in ("COMPLETED", "CANCELLED", "DELETED")
            self.log_booking_action(conn, real_id, booking.get("chauffeur_id") if not is_finished else None, "CUSTOMER_AMENDMENT_APPROVED",
                                    "Dispatch account", approved_driver_note)
            conn.commit()
            conn.close()
            broadcast_event("booking_updated", {
                "booking_id": real_id,
                "notify_driver": not is_finished,
                "driver_push_text": f"{code} · {booking.get('customer_name')} · {approved_driver_note}",
            })
            if booking.get("send_booking_confirmation", 1):
                self.handle_send_booking_confirmation(real_id, {"recipient_email": booking.get("customer_email")})
            else:
                self.send_json({"success": True, "decision": "APPROVED", "confirmation_sent": False})
            return
        else:
            cursor.execute("UPDATE bookings SET pending_amendment = NULL, updated_at = ? WHERE id = ?", (now_str, real_id))
            self.log_booking_action(conn, real_id, booking.get("chauffeur_id"), "CUSTOMER_AMENDMENT_DECLINED",
                                    "Dispatch account", "Customer amendment declined.")
            conn.commit()
            conn.close()
            if booking.get("customer_email"):
                send_smtp_email(
                    booking["customer_email"],
                    f"Amendment Request Update: {code} — GA Chauffeur Services Limited",
                    f"<p>Dear {booking.get('customer_name')},</p><p>Regarding your last-minute amendment request for booking <strong>{code}</strong>: because your pickup is within 3 hours, we could not automatically apply this change. Please call our 24/7 Dispatch Desk on <strong>{COMPANY_PHONE}</strong> so we can assist you directly.</p><p>Warm regards,<br><strong>{COMPANY_NAME}</strong></p>",
                    f"Dear {booking.get('customer_name')},\nPlease call our Dispatch Desk on {COMPANY_PHONE} regarding your amendment request for {code}."
                )
            self.send_json({"success": True, "decision": "REJECTED"})

    def handle_calculate_extra_stop(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        row = cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id)).fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return
        booking = dict(row)
        if isinstance(payload, dict):
            if "stops" in payload:
                try:
                    booking["stops"] = json.dumps(journey_stops.validate(payload.get("stops") or []))
                except ValueError as err:
                    conn.close()
                    self.send_json({"error": str(err)}, 400)
                    return
            for k in ("pickup_address", "dropoff_address", "vehicle_class"):
                if payload.get(k):
                    booking[k] = payload[k]
            if "fare_amount" in payload and payload.get("fare_amount") not in (None, ""):
                booking["fare_amount"] = float(payload["fare_amount"])
        breadcrumbs = [
            dict(r) for r in cursor.execute(
                "SELECT latitude, longitude, status, recorded_at FROM job_gps_breadcrumbs WHERE booking_id = ? ORDER BY id ASC",
                (booking["id"],),
            ).fetchall()
        ]
        conn.close()
        veh_cfg = VEHICLE_CONFIGS.get(normalize_vehicle_tier(booking.get("vehicle_class")), VEHICLE_CONFIGS["mercedes_s_class"])
        calc = extra_stops_pricing.evaluate_extra_stop_charge(booking, veh_cfg, breadcrumbs=breadcrumbs)
        if not calc:
            self.send_json({"success": True, "detected": False, "calculation": None})
            return
        self.send_json({"success": True, "detected": True, "calculation": calc})

    def handle_approve_extra_charge(self, booking_id, payload):
        decision = str((payload or {}).get("decision") or "APPROVE").upper()
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        row = cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id)).fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return
        booking = dict(row)
        real_id = booking["id"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        raw_pending = booking.get("pending_extra_charge")
        pending = {}
        if raw_pending:
            try:
                pending = json.loads(raw_pending) if isinstance(raw_pending, str) else raw_pending
            except Exception:
                pending = {}

        if decision in ("DISMISS", "REJECT"):
            cursor.execute("UPDATE bookings SET pending_extra_charge = NULL, updated_at = ? WHERE id = ?", (now_str, real_id))
            self.log_booking_action(conn, real_id, booking.get("chauffeur_id"), "EXTRA_STOP_DISMISSED",
                                    "Dispatch account", "Extra stop surcharge dismissed without adding to invoice.")
            conn.commit()
            conn.close()
            broadcast_event("booking_updated", {"booking_id": real_id})
            self.send_json({"success": True, "decision": "DISMISSED"})
            return

        raw_amount = (payload or {}).get("amount")
        if raw_amount in (None, ""):
            raw_amount = pending.get("extra_charge_net")
        if raw_amount in (None, ""):
            conn.close()
            self.send_json({"error": "No extra stop charge amount to approve."}, 400)
            return
        try:
            extra_stops_fee = dispatch_invoices.pence(raw_amount) / 100.0
        except ValueError as err:
            conn.close()
            self.send_json({"error": str(err)}, 400)
            return

        net_fare = float(booking.get("fare_amount") or 0.0)
        parking_fee = float(booking.get("parking_fee") or 0.0)
        dropoff_fee = float(booking.get("dropoff_fee") or 0.0)
        waiting_fee = float(booking.get("waiting_fee") or 0.0)
        congestion_charge = float(booking.get("congestion_charge") or 0.0)
        include_vat = bool(float(booking.get("vat_amount") or 0) > 0 or net_fare == 0)
        taxable = net_fare + parking_fee + dropoff_fee + waiting_fee + extra_stops_fee
        vat_amount = round(taxable * 0.20, 2) if include_vat else 0.0
        total_fare = round(taxable + vat_amount + congestion_charge, 2)

        cursor.execute(
            """UPDATE bookings
               SET extra_stops_fee = ?, vat_amount = ?, total_fare = ?, pending_extra_charge = NULL, updated_at = ?
               WHERE id = ?""",
            (extra_stops_fee, vat_amount, total_fare, now_str, real_id),
        )
        stops_desc = ", ".join(pending.get("stops") or journey_stops.load(booking.get("stops"))) or "Extra stop"
        self.log_booking_action(
            conn, real_id, booking.get("chauffeur_id"), "EXTRA_STOP_APPROVED", "Dispatch account",
            f"Approved extra stop charge £{extra_stops_fee:.2f} (+VAT) for {stops_desc}. Updated final total to £{total_fare:.2f} and updated invoice.",
        )

        updated_booking = dict(cursor.execute("SELECT * FROM bookings WHERE id = ?", (real_id,)).fetchone())
        grouped = cursor.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id = ?", (real_id,)).fetchone()
        invoice_id = None
        if grouped:
            dispatch_invoices.refresh_corporate_invoice(conn, grouped["invoice_id"])
            invoice_id = grouped["invoice_id"]
        else:
            inv_pair = dispatch_invoices.from_booking(conn, {**updated_booking, "captured_booking_amount": 0}, completed=(updated_booking.get("status") == "COMPLETED"))
            if inv_pair:
                invoice_id = inv_pair[0]
                cursor.execute(
                    "UPDATE invoices SET delivery = 'draft' WHERE id = ? AND delivery = 'review'",
                    (invoice_id,),
                )

        conn.commit()
        conn.close()
        broadcast_event("booking_updated", {"booking_id": real_id})
        self.send_json({
            "success": True,
            "decision": "APPROVED",
            "booking_id": real_id,
            "extra_stops_fee": extra_stops_fee,
            "vat_amount": vat_amount,
            "total_fare": total_fare,
            "invoice_id": invoice_id,
            "invoice_number": dispatch_invoices.number(invoice_id) if invoice_id else None,
        })

    def handle_refund_booking(self, booking_id, payload):
        """Issue a partial or full refund/service credit on a Stripe card booking or corporate/invoice booking and reflect it on the invoice."""
        conn = db.get_connection()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?",
            (booking_id, booking_id),
        ).fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found."}, 404)
            return
        booking = dict(row)
        real_id = booking["id"]
        code = booking.get("confirmation_code") or real_id
        current_total = round(float(booking.get("total_fare") or booking.get("fare_amount") or 0.0), 2)
        if current_total <= 0:
            conn.close()
            self.send_json({"error": "This booking has £0.00 remaining balance to refund."}, 400)
            return
        try:
            refund_gbp = round(float((payload or {}).get("refund_amount") or 0.0), 2)
        except (ValueError, TypeError):
            conn.close()
            self.send_json({"error": "Enter a valid refund amount in £."}, 400)
            return
        if refund_gbp <= 0 or refund_gbp > current_total + 0.005:
            conn.close()
            self.send_json({"error": f"Refund amount must be between £0.01 and £{current_total:.2f}."}, 400)
            return
        refund_gbp = min(refund_gbp, current_total)
        refund_pence = int(round(refund_gbp * 100))
        reason = str((payload or {}).get("reason") or "").strip()[:240]

        intent_id = str(booking.get("stripe_payment_intent_id") or "").strip()
        stripe_refund_id = ""
        payment_note = ""
        new_payment_status = booking.get("payment_status") or "PENDING"

        if intent_id and intent_id.startswith("pi_"):
            st_status, stripe_refund_id, payment_note = issue_stripe_partial_refund(intent_id, refund_gbp, reason=reason)
            if not st_status:
                conn.close()
                self.send_json({"error": payment_note}, 502)
                return
            new_payment_status = st_status
        else:
            is_full = refund_gbp >= current_total - 0.005
            if str(booking.get("payment_method") or "").upper() == "CORPORATE_INVOICE" or str(new_payment_status).upper() == "CORPORATE_INVOICE":
                new_payment_status = "REFUNDED" if is_full else "CORPORATE_INVOICE"
                payment_note = f"Corporate invoice credit of £{refund_gbp:.2f} applied."
            else:
                new_payment_status = "REFUNDED" if is_full else "PARTIALLY_REFUNDED"
                payment_note = f"Service refund/credit of £{refund_gbp:.2f} recorded."

        # Reflect on the individual or corporate invoice BEFORE lowering booking total so fresh invoices preserve original lines
        invoice_id = dispatch_invoices.apply_booking_refund(
            conn, booking, refund_pence, reason=reason, stripe_refund_id=stripe_refund_id
        )

        new_total = round(max(0.0, current_total - refund_gbp), 2)
        prev_refund = float(booking.get("refund_amount") or 0.0)
        total_refunded = round(prev_refund + refund_gbp, 2)
        has_vat = float(booking.get("vat_amount") or 0.0) > 0
        if has_vat:
            vat_credit = round(refund_gbp - (refund_gbp / 1.20), 2)
            net_credit = round(refund_gbp - vat_credit, 2)
            new_vat = round(max(0.0, float(booking.get("vat_amount") or 0.0) - vat_credit), 2)
            new_fare = round(max(0.0, float(booking.get("fare_amount") or 0.0) - net_credit), 2)
        else:
            new_vat = float(booking.get("vat_amount") or 0.0)
            new_fare = round(max(0.0, float(booking.get("fare_amount") or 0.0) - refund_gbp), 2)

        prev_reason = str(booking.get("refund_reason") or "").strip()
        combined_reason = " | ".join(filter(None, [prev_reason, reason]))[:400]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            """UPDATE bookings
               SET fare_amount = ?, vat_amount = ?, total_fare = ?,
                   refund_amount = ?, refund_reason = ?, payment_status = ?, updated_at = ?
               WHERE id = ?""",
            (new_fare, new_vat, new_total, total_refunded, combined_reason, new_payment_status, now_str, real_id),
        )
        inv_label = f" · Reflected on invoice {dispatch_invoices.number(invoice_id)}" if invoice_id else ""
        details = f"Refunded / credited £{refund_gbp:.2f} on {code}" + (f" ({reason})" if reason else "") + f". {payment_note} New booking total: £{new_total:.2f}{inv_label}."
        # chauffeur_id=None so chauffeurs never receive notifications about financial refunds
        self.log_booking_action(conn, real_id, None, "BOOKING_REFUNDED", "Dispatch account", details)
        conn.commit()
        conn.close()
        broadcast_event("booking_updated", {"booking_id": real_id, "notify_driver": False})
        self.send_json({
            "success": True,
            "booking_id": real_id,
            "refund_amount": refund_gbp,
            "total_refunded": total_refunded,
            "new_total_fare": new_total,
            "payment_status": new_payment_status,
            "stripe_refund_id": stripe_refund_id,
            "invoice_id": invoice_id,
            "invoice_number": dispatch_invoices.number(invoice_id) if invoice_id else None,
            "details": details,
        })

    def handle_reinstate_booking(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        row = cursor.execute(
            "SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?",
            (booking_id, booking_id),
        ).fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found."}, 404)
            return
        booking = dict(row)
        real_id = booking["id"]
        if booking.get("status") != "COMPLETED":
            conn.close()
            self.send_json({"error": "Only completed bookings can be reinstated."}, 409)
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        chauffeur_id = booking.get("chauffeur_id")
        restored_status = "ASSIGNED" if chauffeur_id else "CONFIRMED"

        cursor.execute(
            "UPDATE bookings SET status = ?, pending_extra_charge = NULL, updated_at = ? WHERE id = ?",
            (restored_status, now_str, real_id),
        )

        if chauffeur_id:
            ch = cursor.execute("SELECT status, active_booking_id FROM chauffeurs WHERE id = ?", (chauffeur_id,)).fetchone()
            if ch:
                if not ch["active_booking_id"] or ch["active_booking_id"] == real_id:
                    cursor.execute(
                        "UPDATE chauffeurs SET trips_count = MAX(0, trips_count - 1), active_booking_id = ?, status = 'ON_TRIP' WHERE id = ?",
                        (real_id, chauffeur_id),
                    )
                else:
                    cursor.execute(
                        "UPDATE chauffeurs SET trips_count = MAX(0, trips_count - 1) WHERE id = ?",
                        (chauffeur_id,),
                    )

        # Keep sent/paid invoices untouched; put any unsent auto-draft back to draft/review or refresh corporate group
        invoice_note = ""
        grouped = cursor.execute(
            "SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id = ?", (real_id,)
        ).fetchone()
        if grouped:
            dispatch_invoices.refresh_corporate_invoice(conn, grouped["invoice_id"])
            invoice_note = " Corporate draft invoice refreshed."
        else:
            inv = cursor.execute(
                "SELECT id, delivery, manually_edited, checkout_session FROM invoices WHERE booking_id = ? AND archived_at IS NULL",
                (real_id,),
            ).fetchone()
            if inv and inv["delivery"] in ("draft", "review") and not inv["manually_edited"] and not inv["checkout_session"]:
                has_pay = cursor.execute("SELECT 1 FROM invoice_payments WHERE invoice_id = ? LIMIT 1", (inv["id"],)).fetchone()
                if not has_pay:
                    cursor.execute("UPDATE invoices SET delivery = 'draft' WHERE id = ?", (inv["id"],))
                    invoice_note = " Unsent draft invoice held until re-completed."

        self.log_booking_action(
            conn, real_id, chauffeur_id, "BOOKING_REINSTATED", "Dispatch account",
            f"Completed booking {booking['confirmation_code']} reinstated to {restored_status}.{invoice_note}",
        )
        conn.commit()
        conn.close()

        broadcast_event("booking_updated", {"booking_id": real_id, "status": restored_status, "reinstated": True})
        self.send_json({
            "success": True,
            "booking_id": real_id,
            "confirmation_code": booking["confirmation_code"],
            "status": restored_status,
            "message": f"Booking {booking['confirmation_code']} reinstated to {restored_status}.{invoice_note}",
        })

    def handle_serve_booking_attachment(self, att_id, query, *, require_driver=False):
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM booking_attachments WHERE id = ?", (att_id,)).fetchone()
            if not row:
                self.send_json({"error": "Attachment not found."}, 404)
                return
            att = dict(row)
            if require_driver:
                token = (query.get("token") or [""])[0].strip()
                ch = conn.execute("SELECT id FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone() if token else None
                bk = conn.execute("SELECT chauffeur_id FROM bookings WHERE id = ?", (att["booking_id"],)).fetchone()
                if not ch or not bk or bk["chauffeur_id"] != ch["id"]:
                    self.send_json({"error": "Unauthorized"}, 401)
                    return
        try:
            raw = base64.b64decode(att["file_data"])
        except Exception:
            self.send_json({"error": "Corrupted attachment."}, 500)
            return
        download = (query.get("download") or [""])[0] in ("1", "true", "yes")
        disp = "attachment" if download else "inline"
        self.send_response(200)
        self.send_header("Content-Type", att.get("mime_type") or "application/octet-stream")
        self.send_header("Content-Disposition", f'{disp}; filename="{att.get("filename") or "receipt"}"')
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()
        self.wfile.write(raw)

    def handle_driver_parking(self, payload):
        if not isinstance(payload, dict):
            self.send_json({"error": "Invalid request."}, 400)
            return
        token = str(payload.get("token") or "").strip()
        booking_id = str(payload.get("booking_id") or "").strip()
        if not token or not booking_id:
            self.send_json({"error": "Missing driver token or booking ID."}, 400)
            return
        with db.get_connection() as conn:
            ch_row = conn.execute("SELECT * FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone()
            if not ch_row:
                self.send_json({"error": "Invalid driver token."}, 401)
                return
            ch = dict(ch_row)
            real_id = resolve_booking_id(conn, booking_id)
            bk_row = conn.execute("SELECT * FROM bookings WHERE id = ?", (real_id,)).fetchone() if real_id else None
            if not bk_row or bk_row["chauffeur_id"] != ch["id"]:
                self.send_json({"error": "This booking is not assigned to you."}, 403)
                return
            bk = dict(bk_row)
            notes = str(payload.get("notes") or "").strip()[:500]
            parking_val = payload.get("parking_fee")
            updated_bk = bk
            if parking_val not in (None, ""):
                try:
                    updated_bk = apply_parking_fee_update(
                        conn, real_id, float(parking_val),
                        actor_label=f"Chauffeur {ch['name']}", notes=notes
                    )
                except (ValueError, TypeError) as err:
                    self.send_json({"error": f"Invalid parking amount: {err}"}, 400)
                    return
            saved_att = None
            file_b64 = payload.get("file_data") or payload.get("receipt_data")
            if file_b64:
                try:
                    saved_att = save_booking_attachment_record(
                        conn, real_id,
                        filename=payload.get("filename") or f"parking_{bk['confirmation_code']}.jpg",
                        mime_type=payload.get("mime_type") or "image/jpeg",
                        file_b64=file_b64,
                        uploaded_by=f"Chauffeur {ch['name']}",
                        chauffeur_id=ch["id"],
                        category="PARKING_RECEIPT",
                        amount=float(parking_val) if parking_val not in (None, "") else None,
                        notes=notes,
                    )
                except ValueError as err:
                    conn.rollback()
                    self.send_json({"error": str(err)}, 400)
                    return
                now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    """INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
                       VALUES (?, ?, 'RECEIPT_UPLOADED', ?, ?, ?)""",
                    (real_id, ch["id"], f"Chauffeur {ch['name']}",
                     f"Uploaded parking receipt {saved_att['filename']}" + (f" (£{saved_att['amount']:.2f})" if saved_att.get("amount") is not None else ""),
                     now_str),
                )
            conn.commit()
            atts = list_booking_attachments_meta(conn, real_id)
        broadcast_event("booking_updated", {
            "booking_id": real_id,
            "confirmation_code": bk["confirmation_code"],
            "parking_fee": updated_bk.get("parking_fee", 0.0),
            "receipt_uploaded": bool(saved_att),
            "message": f"Chauffeur {ch['name']} updated parking (£{float(updated_bk.get('parking_fee') or 0):.2f})" + (" & uploaded receipt" if saved_att else "") + f" on {bk['confirmation_code']}",
        })
        self.send_json({
            "success": True,
            "booking_id": real_id,
            "parking_fee": updated_bk.get("parking_fee", 0.0),
            "total_fare": updated_bk.get("total_fare", 0.0),
            "attachment": saved_att,
            "attachments": atts,
        })

    def handle_upload_booking_attachment(self, booking_id, payload):
        if not isinstance(payload, dict):
            self.send_json({"error": "Invalid attachment payload."}, 400)
            return
        actor = resolve_auth_user(self.headers)
        actor_label = actor.get("display_name") or actor.get("username") if isinstance(actor, dict) else "Dispatch"
        with db.get_connection() as conn:
            real_id = resolve_booking_id(conn, booking_id)
            bk_row = conn.execute("SELECT * FROM bookings WHERE id = ?", (real_id,)).fetchone() if real_id else None
            if not bk_row:
                self.send_json({"error": "Booking not found."}, 404)
                return
            bk = dict(bk_row)
            notes = str(payload.get("notes") or "").strip()[:500]
            amount_val = payload.get("amount")
            try:
                saved_att = save_booking_attachment_record(
                    conn, real_id,
                    filename=payload.get("filename") or f"attachment_{bk['confirmation_code']}.jpg",
                    mime_type=payload.get("mime_type") or "image/jpeg",
                    file_b64=payload.get("file_data") or "",
                    uploaded_by=str(actor_label or "Dispatch"),
                    category=payload.get("category") or "PARKING_RECEIPT",
                    amount=amount_val,
                    notes=notes,
                )
            except ValueError as err:
                self.send_json({"error": str(err)}, 400)
                return
            updated_bk = bk
            if payload.get("update_parking_fee") and amount_val not in (None, ""):
                updated_bk = apply_parking_fee_update(
                    conn, real_id, float(amount_val),
                    actor_label=str(actor_label or "Dispatch"), notes=notes
                )
            now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
                   VALUES (?, ?, 'ATTACHMENT_ADDED', ?, ?, ?)""",
                (real_id, bk.get("chauffeur_id"), str(actor_label or "Dispatch"),
                 f"Attached {saved_att['filename']} to {bk['confirmation_code']}", now_str),
            )
            conn.commit()
            atts = list_booking_attachments_meta(conn, real_id)
        broadcast_event("booking_updated", {"booking_id": real_id, "attachment_added": True})
        self.send_json({"success": True, "attachment": saved_att, "attachments": atts, "parking_fee": updated_bk.get("parking_fee", 0.0)}, 201)

    def handle_delete_booking_attachment(self, att_id):
        with db.get_connection() as conn:
            row = conn.execute("SELECT id, booking_id, filename FROM booking_attachments WHERE id = ?", (att_id,)).fetchone()
            if not row:
                self.send_json({"error": "Attachment not found."}, 404)
                return
            conn.execute("DELETE FROM booking_attachments WHERE id = ?", (att_id,))
            conn.commit()
            atts = list_booking_attachments_meta(conn, row["booking_id"])
        broadcast_event("booking_updated", {"booking_id": row["booking_id"], "attachment_deleted": True})
        self.send_json({"success": True, "deleted_id": att_id, "attachments": atts})

    def handle_email_booking_attachments(self, booking_id, payload):
        if not isinstance(payload, dict):
            self.send_json({"error": "Invalid request."}, 400)
            return
        with db.get_connection() as conn:
            real_id = resolve_booking_id(conn, booking_id)
            bk_row = conn.execute("SELECT * FROM bookings WHERE id = ?", (real_id,)).fetchone() if real_id else None
            if not bk_row:
                self.send_json({"error": "Booking not found."}, 404)
                return
            bk = dict(bk_row)
            recipient = str(payload.get("recipient") or bk.get("customer_email") or "").strip()
            if not recipient or "@" not in recipient:
                self.send_json({"error": "Please enter a valid client email address."}, 400)
                return
            att_ids = payload.get("attachment_ids")
            if isinstance(att_ids, list) and att_ids:
                placeholders = ",".join("?" for _ in att_ids)
                rows = conn.execute(
                    f"SELECT * FROM booking_attachments WHERE booking_id = ? AND id IN ({placeholders}) ORDER BY created_at ASC",
                    (real_id, *[str(x) for x in att_ids]),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM booking_attachments WHERE booking_id = ? ORDER BY created_at ASC",
                    (real_id,),
                ).fetchall()
            if not rows:
                self.send_json({"error": "No attachments selected for this booking."}, 400)
                return
            extra_atts = []
            filenames = []
            for r in rows:
                extra_atts.append((r["filename"], base64.b64decode(r["file_data"]), r["mime_type"] or "application/octet-stream"))
                filenames.append(r["filename"])
            code = bk.get("confirmation_code") or real_id
            subject = str(payload.get("subject") or f"Parking Receipt & Attachments: {code} - {COMPANY_NAME}").strip()[:200]
            custom_msg = str(payload.get("message") or "").strip()
            default_note = (
                f"Please find attached the parking receipt / ticket document(s) for your chauffeur booking {code} "
                f"({bk.get('pickup_datetime') or ''}, {bk.get('pickup_address') or ''} → {bk.get('dropoff_address') or ''})."
            )
            body_note = custom_msg or default_note
            parking_line = f"Recorded Parking Charge: £{float(bk.get('parking_fee') or 0.0):.2f}\n" if float(bk.get("parking_fee") or 0.0) > 0 else ""
            text_body = (
                f"Dear {bk.get('customer_name') or 'Client'},\n\n"
                f"{body_note}\n\n"
                f"Booking Reference: {code}\n"
                f"{parking_line}"
                f"Attached File(s): {', '.join(filenames)}\n\n"
                f"Kind regards,\n{COMPANY_NAME}\n{COMPANY_PHONE} | enquiries@gachauffeurs.co.uk"
            )
            safe_note_html = html.escape(body_note).replace("\n", "<br>")
            html_body = (
                f"<div style='font-family:Georgia,serif;color:#111827;max-width:600px;margin:0 auto;padding:24px;'>"
                f"<h2 style='margin:0 0 12px;color:#121715;border-bottom:2px solid #c9b894;padding-bottom:8px;'>{COMPANY_NAME}</h2>"
                f"<p>Dear {html.escape(str(bk.get('customer_name') or 'Client'))},</p>"
                f"<p>{safe_note_html}</p>"
                f"<div style='background:#f8f7f3;border:1px solid #e5dec9;border-radius:6px;padding:12px 14px;margin:16px 0;font-size:13px;'>"
                f"<strong>Booking Reference:</strong> {html.escape(str(code))}<br>"
                + (f"<strong>Recorded Parking Charge:</strong> £{float(bk.get('parking_fee') or 0.0):.2f}<br>" if float(bk.get("parking_fee") or 0.0) > 0 else "")
                + f"<strong>Attached File(s):</strong> {html.escape(', '.join(filenames))}</div>"
                f"<p style='font-size:13px;color:#4b5563;'>Kind regards,<br><strong>{COMPANY_NAME}</strong><br>{COMPANY_PHONE} · enquiries@gachauffeurs.co.uk</p>"
                f"</div>"
            )
            cnf_id = f"CNF-{uuid.uuid4().hex[:10]}"
            now_str = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                """INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
                   VALUES (?, ?, 'EMAIL', ?, ?, ?, 'QUEUED', ?)""",
                (cnf_id, real_id, recipient, subject, text_body, now_str),
            )
            conn.commit()
        qmeta = enqueue_undoable_email(
            recipient, subject, html_body, text_body,
            category="RECEIPT", reference=code, booking_id=real_id,
            confirmation_id=cnf_id, extra_attachments=extra_atts,
            archive_bcc="enquiries@gachauffeurs.co.uk",
        )
        broadcast_event("email_status_update", {
            "queue_id": qmeta["queue_id"], "event": "QUEUED", "reference": code,
            "recipient": recipient, "message": f"Receipt email {code} queued (60s undo window).",
        })
        self.send_json({
            "success": True,
            "queued": True,
            "queue_id": qmeta["queue_id"],
            "send_after": qmeta["send_after"],
            "delay_seconds": qmeta["delay_seconds"],
            "recipient": recipient,
            "attachments_sent": filenames,
            "message": f"Receipt email with {len(filenames)} attachment(s) queued to {recipient} (60s Retrieve window).",
        })

    def handle_serve_manage_booking_page(self):
        html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="referrer" content="no-referrer">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Edit or Amend Your Booking | GA Chauffeur Services</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: #121715;
      color: #edf0ea;
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      padding: 20px 14px;
    }
    .card {
      max-width: 620px;
      margin: 0 auto;
      background: #171f1b;
      border: 1px solid #c9b894;
      border-radius: 8px;
      padding: 26px 24px;
      box-shadow: 0 20px 45px rgba(0,0,0,0.55);
    }
    .brand { text-align: center; border-bottom: 1px solid #2e3b33; padding-bottom: 16px; margin-bottom: 18px; }
    .brand-ga { font-family: Georgia, serif; font-size: 32px; color: #c9b894; letter-spacing: -3px; }
    h1 { font-family: Georgia, serif; font-size: 22px; font-weight: normal; color: #fff; margin: 0 0 6px; }
    label { display: block; font-size: 11px; text-transform: uppercase; letter-spacing: .12em; color: #c9b894; font-weight: 700; margin-bottom: 5px; }
    input, select, textarea {
      width: 100%;
      background: #111614;
      border: 1px solid #2e3b33;
      color: #fff;
      padding: 10px 12px;
      border-radius: 5px;
      font-size: 14px;
      margin-bottom: 12px;
    }
    #mb-chat { border-top: 1px solid #2e3b33; margin-top: 24px; }
    .chat-log { max-height: 280px; overflow: auto; padding-left: 24px; }
    .chat-log li { overflow-wrap: anywhere; white-space: pre-wrap; margin: .5rem 0; }
    .pickup-time { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    #mb-date { color-scheme: dark; cursor: pointer; }
    #mb-date::-webkit-calendar-picker-indicator { opacity: 1; cursor: pointer; }
    .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .grid3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; }
    .btn {
      width: 100%;
      background: #c9b894;
      color: #121715;
      border: none;
      padding: 13px 20px;
      font-size: 14px;
      font-weight: 700;
      border-radius: 5px;
      cursor: pointer;
      text-transform: uppercase;
      letter-spacing: .08em;
    }
    .alert-2h {
      background: rgba(245, 158, 11, 0.14);
      border: 1px solid #f59e0b;
      color: #fde68a;
      padding: 12px 14px;
      border-radius: 6px;
      font-size: 13px;
      line-height: 1.5;
      margin-bottom: 14px;
    }
    .alert-ok {
      background: rgba(16, 185, 129, 0.14);
      border: 1px solid #10b981;
      color: #6ee7b7;
      padding: 10px 14px;
      border-radius: 6px;
      font-size: 13px;
      margin-bottom: 14px;
    }
    @media (max-width: 600px) { .grid2, .grid3 { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <div class="card">
    <div class="brand">
      <span class="brand-ga">GA</span>
      <div style="font-size:11px;color:#c9b894;letter-spacing:2px;text-transform:uppercase;margin-top:4px;">GA Chauffeurs</div>
    </div>

    <h1>Edit or Amend Your Booking</h1>

    <div class="grid2">
      <div>
        <label>Booking Reference *</label>
        <input type="text" id="mb-code" placeholder="e.g. GA-2WV8V">
      </div>
      <div>
        <label>Booking Email Address *</label>
        <input type="email" id="mb-email" placeholder="your@email.com">
      </div>
    </div>
    <button type="button" class="btn" id="mb-find-btn" onclick="lookupBooking()" style="margin-bottom:16px;">Load My Booking</button>

    <div id="mb-status-msg"></div>

    <form id="mb-edit-form" style="display:none;" onsubmit="submitAmendment(event)">
      <div class="grid2">
        <div>
          <label for="mb-date">Pickup date *</label>
          <input type="date" id="mb-date" required>
          <div class="pickup-time">
            <div><label for="mb-hour">Pickup hour *</label><select id="mb-hour" required></select></div>
            <div><label for="mb-minute">Minute *</label><select id="mb-minute" required></select></div>
          </div>
        </div>
        <div>
          <label>Contact Phone Number *</label>
          <input type="tel" id="mb-phone" required>
        </div>
      </div>

      <div>
        <label for="mb-pu">Collection / Pickup Address *</label>
        <input type="text" id="mb-pu" maxlength="500" autocomplete="off" required>
        <div id="mb-stops"></div>
      </div>

      <div>
        <label for="mb-do">Drop-off Destination *</label>
        <input type="text" id="mb-do" maxlength="500" autocomplete="off" required>
      </div>

      <div class="grid2">
        <div>
          <label>Flight Number (Optional)</label>
          <input type="text" id="mb-flight" placeholder="e.g. BA 178">
        </div>
        <div>
          <label>Passengers *</label>
          <input type="number" id="mb-pax" min="1" max="6" value="1" required>
        </div>
      </div>

      <div class="grid3">
        <div>
          <label>Large Suitcase</label>
          <input type="number" id="mb-lg" min="0" max="6" value="1">
        </div>
        <div id="mb-md-wrap">
          <label>Medium Case</label>
          <input type="number" id="mb-md" min="0" max="6" value="0">
        </div>
        <div>
          <label>Hand Luggage</label>
          <input type="number" id="mb-hd" min="0" max="6" value="1">
        </div>
      </div>
      <div id="mb-sclass-note" style="font-size:11.5px;color:#c9b894;margin-bottom:10px;display:none;">
        ℹ️ Mercedes-Benz S-Class capacity: up to 3 passengers, maximum 1 large suitcase and 1 hand luggage.
      </div>

      <div>
        <label>Special Requests / Chauffeur Notes</label>
        <input type="text" id="mb-notes" placeholder="Nameboard, child seat, or instructions">
      </div>

      <div style="margin:14px 0;padding:14px;background:rgba(239,68,68,0.1);border:1px solid rgba(239,68,68,0.4);border-radius:8px;">
        <div style="font-size:13px;font-weight:700;color:#fca5a5;margin-bottom:6px;">Need to Cancel Your Booking?</div>
        <p style="font-size:12.5px;color:#e5e7eb;line-height:1.5;margin:0 0 10px;">
          To request a cancellation (especially for <strong>last-minute cancellations within 12 hours of pickup</strong>), please contact Dispatch immediately via WhatsApp, Email, or Phone quoting your booking reference so we can alert your chauffeur and confirm any applicable fee or refund.
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <a id="mb-cancel-wa" href="https://wa.me/447886622082?text=Hello%20GA%20Chauffeurs%2C%20I%20would%20like%20to%20request%20a%20cancellation%20for%20my%20booking." target="_blank" rel="noopener" style="display:inline-flex;align-items:center;gap:6px;padding:8px 12px;border-radius:6px;background:#25D366;color:#fff;font-size:12px;font-weight:700;text-decoration:none;">💬 Cancel via WhatsApp</a>
          <a id="mb-cancel-email" href="mailto:enquiries@gachauffeurs.co.uk?subject=Booking%20Cancellation%20Request" style="display:inline-flex;align-items:center;gap:6px;padding:8px 12px;border-radius:6px;background:#1f2b25;border:1px solid #c9b894;color:#e6d5af;font-size:12px;font-weight:700;text-decoration:none;">✉️ Cancel via Email</a>
          <a href="tel:+447886622082" style="display:inline-flex;align-items:center;gap:6px;padding:8px 12px;border-radius:6px;background:#1f2b25;border:1px solid rgba(255,255,255,0.25);color:#fff;font-size:12px;font-weight:700;text-decoration:none;">📞 Call +44 7886 622082</a>
        </div>
      </div>
      <button type="submit" class="btn" id="mb-submit-btn">Save &amp; Update Booking</button>
      <div style="text-align:center;margin-top:12px;font-size:12.5px;color:#aab5ae;">
        Need immediate assistance? Call our 24/7 Dispatch Desk: <a href="tel:+447886622082" style="color:#c9b894;font-weight:bold;">+44 7886 622082</a>
      </div>
    </form>
    <section id="mb-chat" hidden>
      <h2>Chat with Dispatch</h2>
      <p>Available 24/7 while your booking is active.</p>
      <p id="mb-chat-status" role="status"></p>
      <ol id="mb-chat-history" class="chat-log" aria-label="Conversation"></ol>
      <form id="mb-chat-form" hidden>
        <label for="mb-chat-message">Message</label>
        <textarea id="mb-chat-message" maxlength="1000" required></textarea>
        <button class="btn" type="submit">Send message</button>
      </form>
    </section>
  </div>

  <script src="/journey-stops.js?v=2"></script>
  <script>
    const amendmentStops = GAJourneyStops.mount(document.getElementById('mb-stops'));
    for (const id of ['mb-pu', 'mb-do']) GAJourneyStops.address(document.getElementById(id));
    const params = new URLSearchParams(window.location.search);
    const pickupDate = document.getElementById('mb-date');
    for (const [id, limit] of [['mb-hour', 24], ['mb-minute', 60]]) {
      const select = document.getElementById(id);
      for (let i = 0; i < limit; i++) {
        const value = String(i).padStart(2, '0');
        select.add(new Option(value, value));
      }
    }
    pickupDate.addEventListener('click', () => {
      try { pickupDate.showPicker?.(); } catch (_) {}
    });
    if (params.get('code')) document.getElementById('mb-code').value = params.get('code');
    if (params.get('email')) document.getElementById('mb-email').value = params.get('email');

    async function lookupBooking() {
      const code = document.getElementById('mb-code').value.trim();
      const email = document.getElementById('mb-email').value.trim();
      const msg = document.getElementById('mb-status-msg');
      msg.innerHTML = '';
      if (!code) {
        msg.innerHTML = '<div class="alert-2h">Please enter your Booking Reference.</div>';
        return;
      }
      try {
        const res = await fetch('/api/public/booking?code=' + encodeURIComponent(code) + '&email=' + encodeURIComponent(email));
        const data = await res.json();
        if (!res.ok || !data.booking) {
          msg.textContent = data.error || 'Could not load booking.';
          return;
        }
        const b = data.booking;
        document.getElementById('mb-edit-form').style.display = 'block';
        const [date, time] = String(b.pickup_datetime || '').replace('T', ' ').split(' ');
        pickupDate.value = date || '';
        document.getElementById('mb-hour').value = time?.slice(0, 2) || '';
        document.getElementById('mb-minute').value = time?.slice(3, 5) || '';
        document.getElementById('mb-phone').value = b.customer_phone || '';
        document.getElementById('mb-pu').value = b.pickup_address || '';
        document.getElementById('mb-do').value = b.dropoff_address || '';
        amendmentStops.set(b.stops);
        document.getElementById('mb-flight').value = b.flight_number || '';
        document.getElementById('mb-pax').value = b.passenger_count || 1;
        document.getElementById('mb-lg').value = b.large_cases ?? 1;
        document.getElementById('mb-md').value = b.medium_cases ?? 0;
        document.getElementById('mb-hd').value = b.hand_luggage ?? 1;
        document.getElementById('mb-notes').value = b.special_requests || '';
        const refCode = b.confirmation_code || code;
        const cancelTxt = `Hello GA Chauffeurs, I would like to request cancellation for booking ${refCode} (${b.customer_name || ''}, pickup ${b.pickup_datetime || ''}). Please confirm cancellation and any applicable fee or refund.`;
        const waBtn = document.getElementById('mb-cancel-wa');
        if (waBtn) waBtn.href = 'https://wa.me/447886622082?text=' + encodeURIComponent(cancelTxt);
        const emBtn = document.getElementById('mb-cancel-email');
        if (emBtn) emBtn.href = 'mailto:enquiries@gachauffeurs.co.uk?subject=' + encodeURIComponent('Cancellation Request: ' + refCode) + '&body=' + encodeURIComponent(cancelTxt);

        const isSClass = String(b.vehicle_class || '').toLowerCase().includes('s_class') || String(b.vehicle_class || '').toLowerCase().includes('s-class');
        if (isSClass) {
          document.getElementById('mb-lg').max = 1;
          document.getElementById('mb-lg').value = Math.min(Number(b.large_cases ?? 1), 1);
          document.getElementById('mb-md').value = 0;
          document.getElementById('mb-md-wrap').style.display = 'none';
          document.getElementById('mb-hd').max = 1;
          document.getElementById('mb-hd').value = Math.min(Number(b.hand_luggage ?? 1), 1);
          document.getElementById('mb-sclass-note').style.display = 'block';
        }

      } catch (e) {
        msg.innerHTML = '<div class="alert-2h">Network error loading booking.</div>';
      }
    }

    async function submitAmendment(e) {
      e.preventDefault();
      const subBtn = document.getElementById('mb-submit-btn');
      const msg = document.getElementById('mb-status-msg');
      subBtn.disabled = true;
      subBtn.textContent = 'Submitting...';
      const payload = {
        code: document.getElementById('mb-code').value.trim(),
        email: document.getElementById('mb-email').value.trim(),
        pickup_datetime: pickupDate.value + ' ' + document.getElementById('mb-hour').value + ':' + document.getElementById('mb-minute').value,
        customer_phone: document.getElementById('mb-phone').value.trim(),
        pickup_address: document.getElementById('mb-pu').value.trim(),
        dropoff_address: document.getElementById('mb-do').value.trim(),
        stops: amendmentStops.values(),
        flight_number: document.getElementById('mb-flight').value.trim(),
        passenger_count: Number(document.getElementById('mb-pax').value || 1),
        large_cases: Number(document.getElementById('mb-lg').value || 0),
        medium_cases: Number(document.getElementById('mb-md').value || 0),
        hand_luggage: Number(document.getElementById('mb-hd').value || 0),
        special_requests: document.getElementById('mb-notes').value.trim()
      };
      try {
        const res = await fetch('/api/public/booking-amend', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (data.success) {
          const notice = document.createElement('div');
          notice.className = data.mode === 'REQUESTED' || !data.confirmation_sent ? 'alert-2h' : 'alert-ok';
          notice.textContent = data.mode === 'REQUESTED'
            ? 'Your update request has been sent to Dispatch for approval.'
            : data.confirmation_sent
              ? 'Booking updated. Your updated booking confirmation has been sent.'
              : 'Booking updated. The confirmation email could not be sent.';
          msg.replaceChildren(notice);
          window.scrollTo({top: 0, behavior: 'smooth'});
        } else {
          msg.textContent = data.error || 'Could not submit amendment.';
        }
      } catch (err) {
        msg.innerHTML = '<div class="alert-2h">Network error submitting amendment.</div>';
      } finally {
        subBtn.disabled = false;
        subBtn.textContent = 'Save & Update Booking';
      }
    }

    const chatToken = params.get('chat');
    const chatCode = params.get('code');
    if (chatToken && chatCode) {
      const panel = document.getElementById('mb-chat');
      const form = document.getElementById('mb-chat-form');
      const entry = document.getElementById('mb-chat-message');
      const history = document.getElementById('mb-chat-history');
      const status = document.getElementById('mb-chat-status');
      let lastTranscript = '';
      let busy = false;
      let timer;
      panel.hidden = false;
      async function chatRequest(message) {
        if (busy) return;
        busy = true;
        try {
          const response = await fetch('/api/public/customer-chat', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({code: chatCode, token: chatToken, action: message ? 'send' : 'read', message})
          });
          const result = await response.json();
          if (!response.ok) throw Error(result.error || 'Chat is unavailable.');
          const transcript = JSON.stringify(result.messages);
          if (transcript !== lastTranscript) {
            history.replaceChildren(...result.messages.map(row => {
              const item = document.createElement('li');
              item.textContent = (row.sender === 'dispatch' ? 'Dispatch: ' : 'You: ') + row.message;
              return item;
            }));
            history.scrollTop = history.scrollHeight;
            lastTranscript = transcript;
          }
          form.hidden = result.closed;
          status.textContent = result.closed ? 'This booking’s chat is closed.' : 'Chat is open.';
          if (result.closed && timer) clearInterval(timer);
          if (message) entry.value = '';
        } catch (error) {
          status.textContent = error.message;
        } finally {
          busy = false;
        }
      }
      form.addEventListener('submit', event => {
        event.preventDefault();
        if (entry.value.trim()) chatRequest(entry.value.trim());
      });
      timer = setInterval(() => { if (!document.hidden) chatRequest(); }, 5000);
      chatRequest();
    }
    if (params.get('code') && params.get('email')) lookupBooking();
  </script>
</body>
</html>"""
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_live_action(self, booking_id, payload, *, acting_driver_id=None):
        action = payload.get("action", "").upper()
        refund_requested = action == "CANCEL_AND_REFUND"
        if refund_requested:
            action = "CANCEL"
        allowed = ["CONFIRMED", "ACCEPT", "EN_ROUTE_PICKUP", "ARRIVED", "ON_BOARD", "NEXT_STOP", "DROPPED_OFF", "COMPLETED", "CANCEL"]
        if action not in allowed:
            self.send_json({"error": f"Invalid action: {action}. Allowed: {allowed}"}, 400)
            return

        conn = db.get_connection()
        cursor = conn.cursor()
        if acting_driver_id or action in ("ARRIVED", "COMPLETED", "CANCEL"):
            cursor.execute("BEGIN IMMEDIATE")

        cursor.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,))
        booking = cursor.fetchone()
        if not booking:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(booking)
        if action == "COMPLETED" and booking["status"] == "COMPLETED":
            conn.close()
            self.send_json({"success": True, "booking_status": "COMPLETED"})
            return
        if action == "CANCEL" and acting_driver_id:
            conn.close()
            self.send_json({"error": "Only Dispatch can cancel bookings."}, 403)
            return
        if action == "CANCEL" and booking["status"] == "CANCELLED" and booking.get("payment_status") in (
            "HOLD_RELEASED", "REFUNDED", "REFUND_PENDING"
        ):
            conn.close()
            self.send_json({"success": True, "booking_status": "CANCELLED", "payment_status": booking["payment_status"]})
            return
        chauffeur_id = booking["chauffeur_id"]
        if acting_driver_id and chauffeur_id != acting_driver_id:
            conn.close()
            self.send_json({"error": "This booking is not assigned to you."}, 403)
            return
        if acting_driver_id and action != "ACCEPT" and booking["status"] in ("ASSIGNED", "CONFIRMED", "PENDING"):
            conn.close()
            self.send_json({"error": "Accept the booking before updating its status."}, 409)
            return
        if action == "ACCEPT" and acting_driver_id and booking["status"] not in ("ASSIGNED", "CONFIRMED", "PENDING"):
            conn.close()
            if booking["status"] == "ACCEPTED":
                self.send_json({"success": True, "booking_status": "ACCEPTED"})
            else:
                self.send_json({"error": "This booking is no longer awaiting acceptance."}, 409)
            return
        if acting_driver_id and action != "ACCEPT":
            transitions = {
                "EN_ROUTE_PICKUP": ("ACCEPTED",), "ARRIVED": ("EN_ROUTE",),
                "ON_BOARD": ("ARRIVED",), "NEXT_STOP": ("ON_BOARD",),
                "DROPPED_OFF": ("ON_BOARD", "NEXT_STOP"), "COMPLETED": ("DROPPED_OFF",),
            }
            if booking["status"] not in transitions.get(action, ()):
                conn.close()
                self.send_json({"error": "This stage is no longer available. Refresh the booking."}, 409)
                return
        chauffeur = None
        if chauffeur_id:
            cursor.execute("SELECT * FROM chauffeurs WHERE id = ?", (chauffeur_id,))
            ch_row = cursor.fetchone()
            if ch_row:
                chauffeur = dict(ch_row)
                chauffeur["vehicle_model"] = booking.get("assigned_vehicle_model") or chauffeur["vehicle_model"]
                chauffeur["license_plate"] = booking.get("assigned_vehicle_plate") or chauffeur["license_plate"]

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        new_booking_status = booking["status"]
        sms_alert = None
        arrival_email = None
        actor = "Driver · " + chauffeur["name"] if acting_driver_id and chauffeur else "Dispatch account"

        if action in ("ACCEPT", "CONFIRMED"):
            new_booking_status = "CONFIRMED" if action == "CONFIRMED" else "ACCEPTED"
            details = f"Chauffeur {chauffeur['name'] if chauffeur else 'Dispatch'} confirmed and locked in the booking."

        elif action == "EN_ROUTE_PICKUP":
            new_booking_status = "EN_ROUTE"
            details = f"Chauffeur departed for pickup: {booking['pickup_address']}."

        elif action == "ARRIVED":
            new_booking_status = "ARRIVED"
            if chauffeur_id:
                cursor.execute("UPDATE chauffeurs SET lat = ?, lng = ?, current_zone = ? WHERE id = ?",
                               (booking["pickup_lat"], booking["pickup_lng"], "At Pickup Location", chauffeur_id))
            details = f"Chauffeur arrived at {booking['pickup_address']}."
            nameboard = requested_nameboard(booking)
            if nameboard:
                details += f" Nameboard: {nameboard}."

        elif action == "ON_BOARD":
            new_booking_status = "ON_BOARD"
            details = f"Passenger {booking['customer_name']} safely on board. Commenced journey to destination."

        elif action == "NEXT_STOP":
            new_booking_status = "NEXT_STOP"
            _, return_stop = journey_stops.split_return_stop(booking["pickup_address"], journey_stops.load(booking.get("stops")))
            stop_note = payload.get("stop_note") or return_stop or booking["dropoff_address"]
            details = f"En route to next stop: {stop_note}."

        elif action == "DROPPED_OFF":
            new_booking_status = "DROPPED_OFF"
            if chauffeur_id:
                cursor.execute("UPDATE chauffeurs SET lat = ?, lng = ?, current_zone = ? WHERE id = ?",
                               (booking["dropoff_lat"], booking["dropoff_lng"], "Passenger Dropped Off", chauffeur_id))
            details = f"Passenger {booking['customer_name']} safely dropped off at {booking['dropoff_address']}."

        elif action == "COMPLETED" and booking.get("service_type") == "Open hours chauffeur service":
            new_booking_status = "COMPLETED"
            if chauffeur_id:
                cursor.execute("UPDATE chauffeurs SET status = 'AVAILABLE', active_booking_id = NULL, trips_count = trips_count + 1 WHERE id = ?", (chauffeur_id,))
            details = "Journey completed. Final fare pending Dispatch invoice."
        elif action == "COMPLETED":
            new_booking_status = "COMPLETED"
            if chauffeur_id:
                cursor.execute("""
                UPDATE chauffeurs
                SET lat = ?, lng = ?, status = 'AVAILABLE', active_booking_id = NULL,
                    trips_count = trips_count + 1, current_zone = 'Stanmore / London Base'
                WHERE id = ?
                """, (booking["dropoff_lat"], booking["dropoff_lng"], chauffeur_id))
            details = f"Journey successfully completed at {booking['dropoff_address']}. Invoice prepared."

            # If a card pre-authorisation hold exists, capture it upon completion
            card_code = booking.get("card_auth_code") or ""
            if booking.get("payment_status") == "PRE_AUTHORIZED":
                if card_code.startswith("pi_") and STRIPE_SECRET_KEY:
                    cap_res = stripe_capture_hold(card_code)
                    if not cap_res.get("error"):
                        cursor.execute("UPDATE bookings SET payment_status = 'PAID' WHERE id = ?", (booking_id,))
                        details += f" Stripe pre-authorisation hold of £{booking['total_fare']:.2f} successfully captured ({card_code})."
                    else:
                        details += f" Stripe pre-authorisation capture pending: {cap_res.get('error')}."
                else:
                    details += " Card pre-authorisation recorded. Payment still due."

        elif action == "CANCEL":
            intent_id = booking.get("stripe_payment_intent_id") or booking.get("card_auth_code") or ""
            cancel_mode = str(payload.get("cancel_mode") or ("FULL_REFUND" if refund_requested else "")).strip().upper()
            charge_amount = payload.get("charge_amount")
            cancel_channel = str(payload.get("cancellation_channel") or "").strip()[:80]
            cancel_reason = str(payload.get("cancellation_reason") or "").strip()[:300]
            payment_note = ""
            if re.fullmatch(r"pi_[A-Za-z0-9_]+", intent_id):
                if not cancel_mode:
                    conn.close()
                    self.send_json({"error": "Use Cancel booking and refund/release Stripe payment."}, 409)
                    return
                payment_status, payment_note = settle_stripe_cancellation_payment(
                    intent_id, mode=cancel_mode, charge_amount_gbp=charge_amount
                )
                if payment_status is None:
                    conn.close()
                    self.send_json({"error": payment_note}, 409)
                    return
                cursor.execute("UPDATE bookings SET payment_status=? WHERE id=?", (payment_status, booking_id))
                if cancel_mode == "PARTIAL_CHARGE" and charge_amount not in (None, ""):
                    kept = round(max(0.0, float(charge_amount)), 2)
                    cursor.execute("UPDATE bookings SET total_fare=? WHERE id=?", (kept, booking_id))
            elif cancel_mode == "FULL_REFUND" and booking.get("payment_status") == "PAID":
                conn.close()
                self.send_json({"error": "No Stripe booking payment is linked. Verify and reverse the payment separately."}, 409)
                return
            elif cancel_mode == "PARTIAL_CHARGE" and charge_amount not in (None, ""):
                kept = round(max(0.0, float(charge_amount)), 2)
                include_vat = bool(float(booking.get("vat_amount") or 0) > 0)
                new_net = round(kept / 1.20, 2) if include_vat else kept
                new_vat = round(kept - new_net, 2) if include_vat else 0.0
                cursor.execute(
                    """UPDATE bookings SET fare_amount=?, parking_fee=0, dropoff_fee=0, waiting_fee=0,
                                           extra_stops_fee=0, congestion_charge=0, vat_amount=?, total_fare=?
                       WHERE id=?""",
                    (new_net, new_vat, kept, booking_id),
                )
                payment_note = f"Cancellation fee adjusted to £{kept:.2f}."
            elif cancel_mode == "FULL_CHARGE":
                payment_note = f"Full cancellation charge (£{float(booking.get('total_fare') or 0):.2f}) retained."
            new_booking_status = "CANCELLED"
            if chauffeur_id:
                cursor.execute("UPDATE chauffeurs SET status = 'AVAILABLE', active_booking_id = NULL WHERE id = ? AND active_booking_id = ?", (chauffeur_id, booking_id))
            meta_parts = []
            if cancel_channel:
                meta_parts.append(f"Request via {cancel_channel}")
            if cancel_reason:
                meta_parts.append(f"Reason: {cancel_reason}")
            if payment_note:
                meta_parts.append(payment_note)
            details = f"Booking {booking['confirmation_code']} cancelled." + (f" {' · '.join(meta_parts)}" if meta_parts else "")
            actor = "Dispatcher"
            cursor.execute("""UPDATE invoices SET delivery='review'
                WHERE booking_id=? AND delivery IN ('draft','failed','queued') AND archived_at IS NULL""", (booking_id,))

        cursor.execute("UPDATE bookings SET status = ?, updated_at = ? WHERE id = ?", (new_booking_status, now_str, booking_id))

        if action == "CANCEL":
            group = cursor.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (booking_id,)).fetchone()
            if group:
                dispatch_invoices.refresh_corporate_invoice(conn, group["invoice_id"])

        if sms_alert:
            sms_id = f"CNF-{random.randint(1000, 9999)}"
            cursor.execute("""
            INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                sms_id, booking_id, "SMS", booking["customer_phone"],
                f"Live Status Update: {action}", sms_alert, "DELIVERED", now_str
            ))

        log_details = details
        act_lat = act_lng = act_pdist = act_ddist = None
        if chauffeur_id:
            fix = cursor.execute("""
                SELECT latitude, longitude FROM chauffeur_live_locations
                WHERE chauffeur_id = ? AND updated_at >= ?
            """, (chauffeur_id, time.time() - 180)).fetchone()
            if fix:
                act_lat, act_lng = fix["latitude"], fix["longitude"]
                act_pdist = haversine_miles(act_lat, act_lng, booking.get("pickup_lat"), booking.get("pickup_lng"))
                act_ddist = haversine_miles(act_lat, act_lng, booking.get("dropoff_lat"), booking.get("dropoff_lng"))
                if acting_driver_id and action in ("EN_ROUTE_PICKUP", "ARRIVED", "ON_BOARD", "DROPPED_OFF", "COMPLETED"):
                    dist_parts = []
                    if act_pdist is not None:
                        dist_parts.append(f"{act_pdist:.2f} mi from pickup")
                    if act_ddist is not None:
                        dist_parts.append(f"{act_ddist:.2f} mi from drop-off")
                    log_details += f" GPS: {act_lat:.6f}, {act_lng:.6f}" + (f" ({', '.join(dist_parts)})." if dist_parts else ".")
            elif acting_driver_id and action in ("EN_ROUTE_PICKUP", "COMPLETED"):
                log_details += " No recent GPS fix at the time of this action."
        self.log_booking_action(conn, booking_id, chauffeur_id, action, actor, log_details,
                                lat=act_lat, lng=act_lng, pickup_dist_mi=act_pdist, dropoff_dist_mi=act_ddist)

        if chauffeur_id and act_lat is not None and act_lng is not None:
            try:
                cursor.execute(
                    """INSERT INTO job_gps_breadcrumbs (booking_id, chauffeur_id, latitude, longitude, accuracy, heading, status, recorded_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (booking_id, chauffeur_id, act_lat, act_lng, None, None, new_booking_status,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
            except Exception:
                pass

        # Send Chauffeur Arrival Notification (Email + WhatsApp) ONLY if ticked/enabled on this booking
        arrival_whatsapp_ctx = None
        if action == "ARRIVED" and chauffeur and booking.get("send_arrival_notification", 1):
            cust_email = str(booking.get("customer_email") or "").strip()
            if cust_email and "@" in cust_email:
                arrival_email = build_arrival_email(booking, chauffeur)
            veh_info = confirmation_vehicle(chauffeur, booking["vehicle_class"])
            pickup_time_str, _ = format_pickup_and_dropoff_times(booking["pickup_datetime"])
            arrival_whatsapp_ctx = {
                "booking": booking,
                "chauffeur": chauffeur,
                "vehicle_name": veh_info["name"],
                "pickup_address": confirmation_pickup(booking["pickup_address"]),
                "pickup_time": pickup_time_str,
                "nameboard": requested_nameboard(booking),
            }

        invoice = None
        pending_extra_charge = None
        dropoff_billing_summary = None
        if action == "DROPPED_OFF":
            dropped_booking = dict(cursor.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone())
            try:
                dropped_booking, dropoff_billing_summary = apply_dropoff_driving_hours_and_congestion(
                    conn, dropped_booking, chauffeur_id, now_str, act_lat=act_lat, act_lng=act_lng
                )
            except Exception as exc:
                sys.stderr.write(f"[DROPOFF_BILLING] warning for {booking_id}: {exc}\n")

        if action == "COMPLETED":
            final_booking = dict(cursor.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone())
            try:
                final_booking, dropoff_billing_summary = apply_dropoff_driving_hours_and_congestion(
                    conn, final_booking, chauffeur_id, now_str, act_lat=act_lat, act_lng=act_lng
                )
            except Exception as exc:
                sys.stderr.write(f"[COMPLETED_BILLING] warning for {booking_id}: {exc}\n")
            if float(final_booking.get("extra_stops_fee") or 0) == 0:
                try:
                    breadcrumbs = [
                        dict(r) for r in cursor.execute(
                            "SELECT latitude, longitude, status, recorded_at FROM job_gps_breadcrumbs WHERE booking_id = ? ORDER BY id ASC",
                            (booking_id,),
                        ).fetchall()
                    ]
                    dropoff_act = cursor.execute(
                        "SELECT lat, lng FROM action_logs WHERE booking_id = ? AND action IN ('DROPPED_OFF', 'COMPLETED') AND lat IS NOT NULL AND lng IS NOT NULL ORDER BY CASE WHEN action='DROPPED_OFF' THEN 0 ELSE 1 END, id DESC LIMIT 1",
                        (booking_id,),
                    ).fetchone()
                    final_drop_pt = (
                        (float(dropoff_act["lat"]), float(dropoff_act["lng"]))
                        if dropoff_act
                        else ((float(act_lat), float(act_lng)) if act_lat is not None and act_lng is not None else None)
                    )
                    veh_cfg = VEHICLE_CONFIGS.get(normalize_vehicle_tier(final_booking.get("vehicle_class")), VEHICLE_CONFIGS["mercedes_s_class"])
                    extra_eval = extra_stops_pricing.evaluate_extra_stop_charge(
                        final_booking, veh_cfg, breadcrumbs=breadcrumbs, final_dropoff_coords=final_drop_pt
                    )
                    if extra_eval and float(extra_eval.get("extra_charge_net") or 0) > 0:
                        pending_extra_charge = extra_eval
                        cursor.execute(
                            "UPDATE bookings SET pending_extra_charge = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(extra_eval), now_str, booking_id),
                        )
                        stop_list_txt = ", ".join(extra_eval.get("stops") or []) or "Extra stop"
                        self.log_booking_action(
                            conn, booking_id, chauffeur_id, "EXTRA_STOP_DETECTED", "Dispatch Pricing Engine",
                            f"Extra stop detected ({stop_list_txt}): +{extra_eval['extra_minutes']:.0f} mins, "
                            f"+{extra_eval['extra_miles']:.1f} mi -> Suggested extra charge £{extra_eval['extra_charge_net']:.2f} "
                            f"(proposed total £{extra_eval['proposed_total']:.2f}) awaiting Dispatch approval.",
                        )
                except Exception:
                    pending_extra_charge = None
            if (booking.get("card_auth_code") or "").startswith("pi_") and final_booking["payment_status"] == "PAID" and booking["payment_status"] != "PAID":
                final_booking["captured_booking_amount"] = cap_res.get("amount_received", 0) / 100
            invoice = dispatch_invoices.from_booking(conn, final_booking, completed=True)
            if pending_extra_charge and invoice:
                cursor.execute(
                    "UPDATE invoices SET delivery = 'review' WHERE id = ? AND delivery = 'draft'",
                    (invoice[0],),
                )

        conn.commit()
        conn.close()

        arrival_sent = False
        if arrival_email:
            arr_subj, arr_html, arr_text = arrival_email
            reply_addr = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
            ok_arr, _ = send_tracked_email(
                booking["customer_email"], arr_subj, arr_html, arr_text,
                category="ARRIVAL", reference=booking.get("confirmation_code") or "", booking_id=booking_id,
                reply_to=reply_addr,
            )
            arrival_sent = bool(ok_arr)
            track_meta = getattr(_EMAIL_TRACK_TLS, "last_tracking", None) or {}
            arr_status = ("SENT" if track_meta.get("resend_email_id") else "DELIVERED") if ok_arr else "FAILED"
            with db.get_connection() as aconn:
                aconn.execute("""
                    INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at, tracking_token, resend_email_id, delivered_at)
                    VALUES (?, ?, 'EMAIL', ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    f"CNF-{uuid.uuid4().hex[:10]}", booking_id, booking["customer_email"], arr_subj, arr_text,
                    arr_status, now_str,
                    track_meta.get("tracking_token"), track_meta.get("resend_email_id"), track_meta.get("delivered_at"),
                ))
                aconn.commit()

        arrival_whatsapp = {
            "configured": whatsapp_notify.is_configured(db.get_setting),
            "sent": False,
            "status": "skipped",
            "note": "",
            "message_id": None,
            "recipient": booking.get("customer_phone") or "",
            "wa_url": "",
            "text": "",
        }
        if arrival_whatsapp_ctx:
            arrival_whatsapp = whatsapp_notify.send_arrival_whatsapp(
                arrival_whatsapp_ctx["booking"],
                arrival_whatsapp_ctx["chauffeur"],
                vehicle_name=arrival_whatsapp_ctx["vehicle_name"],
                pickup_address=arrival_whatsapp_ctx["pickup_address"],
                pickup_time=arrival_whatsapp_ctx["pickup_time"],
                nameboard=arrival_whatsapp_ctx["nameboard"],
                db_getter=db.get_setting,
                ssl_context=_get_ssl_context(),
            )
            if arrival_whatsapp.get("configured") and arrival_whatsapp.get("status") in ("sent", "failed"):
                wa_ref = booking.get("confirmation_code") or booking_id
                wa_subj = f"WhatsApp Arrival · {wa_ref}"
                wa_status = "DELIVERED" if arrival_whatsapp["sent"] else "FAILED"
                wa_note = str(arrival_whatsapp.get("note") or "")[:300]
                if arrival_whatsapp.get("message_id"):
                    wa_note = f"{wa_note} (ID: {arrival_whatsapp['message_id']})"[:300]
                with db.get_connection() as wconn:
                    wconn.execute("""
                        INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
                        VALUES (?, ?, 'WHATSAPP', ?, ?, ?, ?, ?)
                    """, (
                        f"CNF-{uuid.uuid4().hex[:10]}", booking_id,
                        arrival_whatsapp.get("recipient") or booking.get("customer_phone") or "",
                        wa_subj, arrival_whatsapp.get("text") or "", wa_status, now_str,
                    ))
                    wconn.execute("""
                        INSERT INTO sent_emails (category, reference, booking_id, recipient, subject, status, detail, sent_at, delivered_at)
                        VALUES ('WHATSAPP', ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        wa_ref, booking_id,
                        arrival_whatsapp.get("recipient") or booking.get("customer_phone") or "",
                        wa_subj, wa_status, wa_note, now_str,
                        now_str if arrival_whatsapp["sent"] else None,
                    ))
                    wconn.commit()
                if not arrival_whatsapp["sent"]:
                    try:
                        dispatch_push.notify(f"WhatsApp arrival {wa_ref} failed: {wa_note[:120]}")
                    except Exception:
                        pass

        result = {
            "success": True,
            "action": action,
            "booking_status": new_booking_status,
            "details": details,
            "arrival_email_sent": arrival_sent,
            "arrival_whatsapp_sent": bool(arrival_whatsapp.get("sent")),
            "arrival_whatsapp_status": arrival_whatsapp.get("status") or "skipped",
            "arrival_whatsapp_note": arrival_whatsapp.get("note") or "",
            "arrival_whatsapp_url": arrival_whatsapp.get("wa_url") or "",
            "arrival_whatsapp_phone": arrival_whatsapp.get("recipient") or "",
            "arrival_whatsapp_text": arrival_whatsapp.get("text") or "",
        }
        if pending_extra_charge:
            result["pending_extra_charge"] = pending_extra_charge
            dispatch_push.notify(
                f"Extra stop detected on {booking.get('confirmation_code')} (+£{pending_extra_charge['extra_charge_net']:.2f}) — approval required"
            )
            broadcast_event("extra_stop_pending", {
                "booking_id": booking_id,
                "confirmation_code": booking.get("confirmation_code"),
                "pending_extra_charge": pending_extra_charge,
            })
        if invoice:
            result["invoice_number"] = dispatch_invoices.number(invoice[0])
            result["invoice_sent"] = False
        # Customer notifications are strictly limited to Booking Confirmation and Chauffeur Arrival Notification (when ticked on the booking).

        if action == "ARRIVED":
            arr_driver = (chauffeur or {}).get("name") or "Chauffeur"
            arr_ref = booking.get("confirmation_code") or booking_id
            arr_cust = booking.get("customer_name") or "Passenger"
            try:
                dispatch_push.notify(f"📍 {arr_driver} arrived for {arr_ref} ({arr_cust}) — open Dispatch to WhatsApp passenger")
            except Exception:
                pass

        event_payload = {
            "booking_id": booking_id,
            "action": action,
            "new_status": new_booking_status,
            "by_chauffeur": bool(acting_driver_id),
            "chauffeur_id": chauffeur_id,
            "details": details,
            "timestamp": now_str
        }

        broadcast_event("live_action_executed", event_payload)
        self.send_json(result)

    def handle_capture_payment(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,))
        b_row = cursor.fetchone()
        if not b_row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(b_row)
        if booking["status"] in ("CANCELLED", "DELETED") or booking.get("payment_status") in ("PAID", "REFUNDED", "REFUND_PENDING", "HOLD_RELEASED"):
            conn.close()
            self.send_json({"error": "This booking is not available for payment capture."}, 409)
            return
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        card_code = booking.get("card_auth_code") or ""
        amount = float(payload.get("amount", booking.get("total_fare", 0.0)))

        if card_code.startswith("pi_") and STRIPE_SECRET_KEY:
            res = stripe_capture_hold(card_code, amount)
            if "error" in res:
                conn.close()
                self.send_json({"error": f"Stripe capture failed: {res['error']}"}, 400)
                return
            cursor.execute("UPDATE bookings SET payment_status = 'PAID', updated_at = ? WHERE id = ?", (now_str, booking_id))
            cursor.execute("""
            INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """, (booking_id, booking.get("chauffeur_id"), "STRIPE_CAPTURE_SUCCESS", "Dispatch Control", f"Captured £{amount:.2f} via Stripe PaymentIntent {card_code}.", now_str))
            conn.commit()
            conn.close()
            broadcast_event("payment_captured", {"booking_id": booking_id, "amount": amount, "method": "STRIPE"})
            self.send_json({"success": True, "payment_status": "PAID", "amount_captured": amount, "reference": card_code})
        else:
            cursor.execute("UPDATE bookings SET payment_status = 'PAID', updated_at = ? WHERE id = ?", (now_str, booking_id))
            cursor.execute("""
            INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """, (booking_id, booking.get("chauffeur_id"), "PREAUTH_CAPTURE_SUCCESS", "Dispatch Control", f"Captured £{amount:.2f} against pre-authorisation {card_code}.", now_str))
            conn.commit()
            conn.close()
            broadcast_event("payment_captured", {"booking_id": booking_id, "amount": amount, "method": "PRE_AUTH"})
            self.send_json({"success": True, "payment_status": "PAID", "amount_captured": amount, "reference": card_code})

    def handle_create_payment_link(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(row)
        amount = float(payload.get("amount", booking.get("total_fare", 0.0)))
        ref = booking.get("confirmation_code", booking["id"])
        email = booking.get("customer_email", "")
        name = booking.get("customer_name", "")
        desc = f"{booking.get('service_type', 'Chauffeur Journey')}: {booking.get('pickup_address', '')} to {booking.get('dropoff_address', '')}"

        res = stripe_create_checkout_session(amount, ref, email, name, desc)
        conn.close()
        if res.get("error"):
            self.send_json({"error": res["error"]}, 400)
            return

        self.send_json(res)

    def handle_request_tax_invoice(self, booking_id):
        with db.get_connection() as conn:
            row = conn.execute("""
                SELECT id, confirmation_code, customer_name, customer_email, pickup_datetime,
                       pickup_address, dropoff_address
                FROM bookings WHERE id = ?
            """, (booking_id,)).fetchone()
            if not row:
                self.send_json({"error": "Booking not found."}, 404)
                return
            recipient = os.environ.get("TAX_INVOICE_REQUEST_EMAIL", "garaqishvili@gmail.com")
            ref = row["confirmation_code"]
            subject = f"Tax invoice requested · {ref}"
            body = (
                f"Prepare and send the tax invoice manually for booking {ref}.\n\n"
                f"Customer: {row['customer_name']}\nCustomer email: {row['customer_email']}\n"
                f"Pickup: {row['pickup_datetime']} · {row['pickup_address']}\n"
                f"Destination: {row['dropoff_address']}\n"
                "Review the fare and tax before sending the invoice."
            )
            sent, _ = send_smtp_email(recipient, subject, f"<pre>{html.escape(body)}</pre>", body)
            if sent:
                conn.execute("""
                    INSERT INTO action_logs (booking_id, action, actor, details, timestamp)
                    VALUES (?, 'TAX_INVOICE_REQUESTED', 'Dispatch', ?, ?)
                """, (row["id"], f"Tax invoice requested for {ref}.", datetime.now().isoformat(timespec="seconds")))
        if not sent:
            self.send_json({"error": "The invoice request email could not be sent."}, 502)
            return
        self.send_json({"success": True})


    def handle_manual_card_auth(self, booking_id, payload):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?", (booking_id, booking_id))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Booking not found"}, 404)
            return

        booking = dict(row)
        test_no_charge = bool(payload.get("test_no_charge"))
        card_num_raw = str(payload.get("card_number") or "").replace(" ", "").replace("-", "")
        card_holder = payload.get("cardholder_name") or booking.get("customer_name") or ""
        card_exp = payload.get("card_expiry") or ""
        card_cvc = payload.get("card_cvc") or ""
        amount = float(payload.get("amount", booking.get("total_fare", 0.0)))

        if test_no_charge:
            stripe_res = {
                "brand": "Visa (Test — No Charge)",
                "last4": "4242",
                "payment_intent_id": f"TEST-HOLD-{booking.get('confirmation_code', booking_id)}"
            }
        else:
            pm_res = stripe_create_payment_method_from_card(card_num_raw, card_exp, card_cvc, card_holder)
            if pm_res.get("error"):
                conn.close()
                self.send_json({"error": f"Card error: {pm_res['error']}"}, 400)
                return

            stripe_res = stripe_create_preauth_hold(
                amount_gbp=amount,
                payment_method_id=pm_res["id"],
                customer_email=booking.get("customer_email"),
                customer_name=booking.get("customer_name"),
                description=f"Manual Pre-Auth: GA Chauffeur Booking {booking.get('confirmation_code', booking_id)}"
            )
            if "error" in stripe_res:
                conn.close()
                self.send_json({"error": f"Pre-authorisation declined: {stripe_res['error']}"}, 400)
                return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute("""
            UPDATE bookings SET
                payment_status = 'PRE_AUTHORIZED',
                payment_method = ?,
                card_brand = ?,
                card_last4 = ?,
                card_auth_code = ?,
                preauth_amount = ?,
                preauth_at = ?,
                stripe_payment_intent_id = ?,
                updated_at = ?
            WHERE id = ?
        """, (
            "TEST_PREAUTH" if test_no_charge else "STRIPE",
            stripe_res.get("brand", "Card"),
            stripe_res.get("last4", "••••"),
            stripe_res["payment_intent_id"],
            amount,
            now_str,
            stripe_res["payment_intent_id"],
            now_str,
            booking["id"]
        ))

        code = booking.get("confirmation_code", booking["id"])
        norm_veh = normalize_vehicle_tier(booking.get("vehicle_class", "mercedes_s_class"))
        veh_name = VEHICLE_CONFIGS[norm_veh]["name"]
        email_subject = f"Booking Confirmation: {code} - GA Chauffeur Services Limited"
        html_email = build_luxury_email_html(
            stops=journey_stops.load(booking.get("stops")),
            booking_ref=code,
            customer_name=booking.get("customer_name", ""),
            pickup_addr=booking.get("pickup_address", ""),
            dropoff_addr=booking.get("dropoff_address", ""),
            pickup_dt=booking.get("pickup_datetime", ""),
            vehicle_tier=norm_veh,
            net_fare=booking.get("fare_amount", 165.0),
            vat_amt=booking.get("vat_amount"),
            total_fare=amount,
            service_type=booking.get("service_type", "Airport Transfer"),
            passengers=booking.get("passenger_count", 1),
            large_cases=booking.get("large_cases", 0),
            medium_cases=booking.get("medium_cases", 0),
            hand_luggage=booking.get("hand_luggage", 0),
            flight=booking.get("flight_number"),
            parking_fee=booking.get("parking_fee", 0.0),
            dropoff_fee=booking.get("dropoff_fee", 0.0),
            congestion_charge=booking.get("congestion_charge", 0.0),
            card_brand=stripe_res.get("brand", "Card"),
            card_last4=stripe_res.get("last4", "••••"),
            card_auth_code=stripe_res["payment_intent_id"],
            duration_min=booking.get("estimated_duration_min", 0),
            hours_booked=booking.get("hours_booked", 0),
            distance_mi=booking.get("estimated_distance_mi", 0.0),
            special_requests=booking.get("special_requests", ""),
            customer_phone=booking.get("customer_phone", ""),
            customer_email=booking.get("customer_email", ""),
            payment_status="PRE_AUTHORIZED"
        )
        plain_text_email = build_luxury_email_text(
            stops=journey_stops.load(booking.get("stops")),
            customer_email=booking["customer_email"],
            booking_ref=code,
            customer_name=booking.get("customer_name", ""),
            pickup_addr=booking.get("pickup_address", ""),
            dropoff_addr=booking.get("dropoff_address", ""),
            pickup_dt=booking.get("pickup_datetime", ""),
            vehicle_name=veh_name,
            net_fare=booking.get("fare_amount", 165.0),
            vat_amt=booking.get("vat_amount") or 0.0,
            total_fare=amount,
            service_type=booking.get("service_type", "Airport Transfer"),
            passengers=booking.get("passenger_count", 1),
            large_cases=booking.get("large_cases", 0),
            medium_cases=booking.get("medium_cases", 0),
            hand_luggage=booking.get("hand_luggage", 0),
            flight=booking.get("flight_number"),
            special_requests=booking.get("special_requests", ""),
            parking_fee=booking.get("parking_fee", 0.0),
            dropoff_fee=booking.get("dropoff_fee", 0.0),
            congestion_charge=booking.get("congestion_charge", 0.0),
            card_brand=stripe_res.get("brand", "Card"),
            card_last4=stripe_res.get("last4", "••••"),
            card_auth_code=stripe_res["payment_intent_id"],
            duration_min=booking.get("estimated_duration_min", 0),
            hours_booked=booking.get("hours_booked", 0),
            distance_mi=booking.get("estimated_distance_mi", 0.0)
        )
        if booking.get("customer_email"):
            self.send_customer_confirmation(conn, booking["id"], booking["customer_email"], email_subject, html_email, plain_text_email)
        owner_inbox = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
        owner_html = build_owner_booking_alert_html(
            booking_ref=code,
            customer_name=booking.get("customer_name", ""),
            customer_phone=booking.get("customer_phone", ""),
            customer_email=booking.get("customer_email", ""),
            pickup_addr=booking.get("pickup_address", ""),
            dropoff_addr=booking.get("dropoff_address", ""),
            pickup_dt=booking.get("pickup_datetime", ""),
            vehicle_tier=norm_veh,
            net_fare=booking.get("fare_amount", 165.0),
            vat_amt=booking.get("vat_amount") or 0.0,
            total_fare=amount,
            service_type=booking.get("service_type", "Airport Transfer"),
            passengers=booking.get("passenger_count", 1),
            large_cases=booking.get("large_cases", 0),
            medium_cases=booking.get("medium_cases", 0),
            hand_luggage=booking.get("hand_luggage", 0),
            flight=booking.get("flight_number"),
            special_requests=booking.get("special_requests", ""),
            parking_fee=booking.get("parking_fee", 0.0),
            dropoff_fee=booking.get("dropoff_fee", 0.0),
            congestion_charge=booking.get("congestion_charge", 0.0),
            card_brand=stripe_res.get("brand", "Card"),
            card_last4=stripe_res.get("last4", "••••"),
            card_auth_code=stripe_res["payment_intent_id"],
            payment_status="PRE_AUTHORIZED",
            source=booking.get("source", "DISPATCH_PORTAL"),
            duration_min=booking.get("estimated_duration_min", 0),
            hours_booked=booking.get("hours_booked", 0),
            distance_mi=booking.get("estimated_distance_mi", 0.0)
        )
        send_smtp_email(owner_inbox, f"🚨 CARD AUTHORISED & CONFIRMED {code}: {booking.get('customer_name', '')} [£{amount:.2f}]", owner_html, plain_text_email, reply_to=booking.get("customer_email"))

        conn.commit()
        conn.close()

        broadcast_event("payment_preauthorized", {"booking_id": booking["id"], "amount": amount, "method": "TEST_PREAUTH" if test_no_charge else "STRIPE"})
        self.send_json({"success": True, "message": "Card pre-authorised and confirmation email sent", "status": "PRE_AUTHORIZED", "payment_intent_id": stripe_res["payment_intent_id"]})

    def handle_get_chauffeurs(self, query):
        status_filter = query.get("status", ["ALL"])[0].upper()
        conn = db.get_connection()
        cursor = conn.cursor()

        sql = "SELECT * FROM chauffeurs WHERE archived_at IS NULL"
        params = []
        if status_filter != "ALL":
            sql += " AND status = ?"
            params.append(status_filter)

        sql += " ORDER BY id ASC"
        cursor.execute(sql, params)
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        self.send_json({"chauffeurs": rows, "count": len(rows)})

    def handle_update_chauffeur_status(self, payload):
        chauffeur_id = payload.get("chauffeur_id")
        new_status = payload.get("status")
        if not chauffeur_id or not new_status:
            self.send_json({"error": "Missing chauffeur_id or status"}, 400)
            return

        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE chauffeurs SET status = ? WHERE id = ?", (new_status, chauffeur_id))
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cursor.execute("""
        INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
        VALUES (?, ?, ?, ?, ?, ?)
        """, (None, chauffeur_id, "STATUS_CHANGE", "Fleet Operations", f"Status updated to {new_status}", now_str))

        conn.commit()
        conn.close()

        broadcast_event("chauffeur_status_updated", {"chauffeur_id": chauffeur_id, "status": new_status})
        self.send_json({"success": True, "chauffeur_id": chauffeur_id, "status": new_status})

    def handle_split_fleet(self, operation, payload):
        if not isinstance(payload, dict):
            self.send_json({"error": "Invalid fleet details."}, 400)
            return
        try:
            with db.get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if operation == "password":
                    profile = conn.execute("SELECT driver_pin FROM chauffeurs WHERE id=?", (payload.get("id"),)).fetchone()
                    if not profile:
                        raise ValueError("Chauffeur profile not found.")
                    saved = profile["driver_pin"] if profile["driver_pin"] != "1234" else ""
                elif operation == "chauffeur-delete":
                    cid = str(payload.get("id") or "").strip()
                    profile = conn.execute("SELECT id, name, call_sign FROM chauffeurs WHERE id=? AND archived_at IS NULL", (cid,)).fetchone()
                    if not profile:
                        raise ValueError("Chauffeur profile not found.")
                    active_job = conn.execute(
                        "SELECT confirmation_code FROM bookings WHERE chauffeur_id=? AND status IN ('ASSIGNED','ACCEPTED','EN_ROUTE','ARRIVED','ON_BOARD','NEXT_STOP','DROPPED_OFF') LIMIT 1",
                        (cid,),
                    ).fetchone()
                    if active_job:
                        raise ValueError(f"Unallocate booking {active_job['confirmation_code']} before deleting this chauffeur.")
                    now_ts = datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S")
                    conn.execute(
                        "UPDATE chauffeurs SET archived_at=?, status='OFFLINE', active_booking_id=NULL, fleet_vehicle_id=NULL, driver_token='' WHERE id=?",
                        (now_ts, cid),
                    )
                    conn.execute("DELETE FROM chauffeur_live_locations WHERE chauffeur_id=?", (cid,))
                    record_user_audit(conn, resolve_auth_user(self.headers), "CHAUFFEUR_DELETED", "chauffeur", profile["call_sign"] or cid, f"Deleted chauffeur {profile['name']}")
                    saved = cid
                elif operation == "vehicle":
                    saved = dispatch_fleet.save_vehicle(conn, payload, vehicle_tier_key)
                elif operation == "assignment":
                    saved = str(payload.get("chauffeur_id") or "")
                    selected = payload.get("vehicle_id") or None
                    vehicle = conn.execute("SELECT * FROM fleet_vehicles WHERE id=?", (selected,)).fetchone() if selected else None
                    if selected and not vehicle:
                        raise ValueError("Choose an existing vehicle.")
                    values = tuple(vehicle[field] for field in ("vehicle_model","vehicle_class","license_plate",
                                   "passenger_capacity","luggage_capacity")) if vehicle else ("","","",0,0)
                    current = conn.execute("SELECT vehicle_model,license_plate FROM chauffeurs WHERE id=?", (saved,)).fetchone()
                    if not current:
                        raise ValueError("Choose an existing chauffeur.")
                    if current["license_plate"]:
                        conn.execute("""UPDATE bookings SET assigned_vehicle_model=COALESCE(assigned_vehicle_model,?),
                              assigned_vehicle_plate=COALESCE(assigned_vehicle_plate,?)
                              WHERE chauffeur_id=?""", (current["vehicle_model"], current["license_plate"], saved))
                    updated = conn.execute("""UPDATE chauffeurs SET fleet_vehicle_id=?,vehicle_model=?,vehicle_class=?,
                         license_plate=?,passenger_capacity=?,luggage_capacity=? WHERE id=?""",
                                           (selected, *values, saved))
                    if not updated.rowcount:
                        raise ValueError("Choose an existing chauffeur.")
                elif operation == "profile":
                    saved = self.save_chauffeur_profile(conn, payload)
                else:
                    raise ValueError("Unknown fleet operation.")
        except sqlite3.IntegrityError:
            self.send_json({"error": "That call sign or vehicle registration already exists."}, 409)
            return
        except (TypeError, ValueError) as error:
            self.send_json({"error": str(error)}, 400)
            return
        self.send_json({"password": saved} if operation == "password" else {"id": saved}, cache_control="no-store")

    def save_chauffeur_profile(self, conn, payload):
        profile_id = str(payload.get("id") or "").strip()
        name = str(payload.get("name") or "").strip()
        call_sign = str(payload.get("call_sign") or "").strip().upper()
        password = str(payload.get("password") or "").strip()
        if not name or len(name) > 120 or (call_sign and not re.fullmatch(r"GA[1-9][0-9]{0,5}", call_sign)):
            raise ValueError("Enter a name and a valid GA call sign.")
        if (password or not profile_id) and not 8 <= len(password) <= 64:
            raise ValueError("Enter at least eight characters for a new password.")
        details = (name, str(payload.get("phone") or "").strip(), str(payload.get("email") or "").strip(),
                   str(payload.get("pco_license") or "").strip(), int(bool(payload.get("docs_verified"))))
        if profile_id:
            changed = conn.execute("""UPDATE chauffeurs SET name=?,phone=?,email=?,pco_license=?,docs_verified=?,
                  call_sign=COALESCE(?,call_sign),driver_pin=COALESCE(?,driver_pin) WHERE id=?""",
                                   (*details, call_sign or None, password or None, profile_id))
            if not changed.rowcount:
                raise ValueError("Chauffeur profile not found.")
        else:
            profile_id = "GA-CHF-" + secrets.token_hex(8)
            conn.execute("""INSERT INTO chauffeurs (id,name,phone,email,pco_license,docs_verified,call_sign,driver_pin,
                driver_token,vehicle_model,vehicle_class,license_plate,lat,lng,current_zone)
                VALUES (?,?,?,?,?,?,?,?,?,'','','',51.5074,-0.1278,'')""",
                         (profile_id, *details, call_sign or None, password, secrets.token_urlsafe(24)))
            db.assign_missing_call_signs(conn)
        if "photo_jpeg" in payload:
            photo = dispatch_fleet.validate_profile_photo(payload["photo_jpeg"])
            conn.execute("UPDATE chauffeurs SET photo_jpeg=? WHERE id=?", (photo, profile_id))
        return profile_id

    def handle_driver_job_vehicle(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("token"), str) or not payload["token"]:
            self.send_json({"error": "Chauffeur sign-in required."}, 401)
            return
        with db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            chauffeur = conn.execute("SELECT * FROM chauffeurs WHERE driver_token=?", (payload["token"],)).fetchone()
            if not chauffeur:
                self.send_json({"error": "Chauffeur sign-in required."}, 401)
                return
            job_id = str(payload.get("booking_id") or "")
            booking = conn.execute("SELECT * FROM bookings WHERE id=? AND chauffeur_id=?", (job_id, chauffeur["id"])).fetchone()
            if not booking or booking["status"] not in ("ASSIGNED", "ACCEPTED"):
                self.send_json({"error": "Choose an allocated booking before setting off."}, 409)
                return
            vehicle = dispatch_fleet.profile_vehicle(conn, chauffeur)
            if not vehicle or vehicle_tier_key(vehicle["vehicle_class"]) != vehicle_tier_key(booking["vehicle_class"]):
                self.send_json({"error": "Your assigned vehicle does not match this booking. Contact Dispatch."}, 409)
                return
            if vehicle["license_plate"] != booking["assigned_vehicle_plate"] or vehicle["vehicle_model"] != booking["assigned_vehicle_model"]:
                conn.execute("UPDATE bookings SET assigned_vehicle_model=?,assigned_vehicle_plate=?,updated_at=? WHERE id=?",
                             (vehicle["vehicle_model"], vehicle["license_plate"], datetime.now().isoformat(), job_id))
                self.log_booking_action(conn, job_id, chauffeur["id"], "VEHICLE_UPDATED", chauffeur["name"],
                                        f"Chauffeur selected {vehicle['vehicle_model']} ({vehicle['license_plate']}).")
        broadcast_event("vehicle_updated", {"booking_id": job_id})
        self.send_json({"success": True})

    def handle_save_chauffeur(self, payload):
        call_sign = str(payload.get("call_sign") or "").strip().upper()
        if call_sign and not re.fullmatch(r"GA[1-9][0-9]{0,5}", call_sign):
            self.send_json({"error": "Use a call sign such as GA4."}, 400)
            return
        ch_id = str(payload.get("id") or "").strip()
        name = str(payload.get("name") or "").strip()
        phone = str(payload.get("phone") or COMPANY_PHONE).strip()
        email = str(payload.get("email") or "").strip()
        pco_license = str(payload.get("pco_license") or "").strip()
        docs_verified = 1 if payload.get("docs_verified", True) else 0
        supplied_password = str(payload.get("driver_pin") or "").strip()
        if supplied_password and not 8 <= len(supplied_password) <= 64:
            self.send_json({"error": "Use at least eight characters for a new chauffeur password."}, 400)
            return
        driver_pin = supplied_password or secrets.token_urlsafe(12)
        vehicle_model = str(payload.get("vehicle_model") or VEHICLE_CONFIGS[normalize_vehicle_tier(payload.get("vehicle_class"))]["name"]).strip()
        model_tier = vehicle_tier_key(vehicle_model)
        vehicle_class = vehicle_tier_key(payload.get("vehicle_class") or vehicle_model)
        if not vehicle_class or (model_tier and model_tier != vehicle_class):
            self.send_json({"error": "Choose a vehicle class that matches the vehicle model."}, 400)
            return
        license_plate = str(payload.get("license_plate") or "").strip().upper()
        pax_cap = int(payload.get("passenger_capacity") or (6 if "v_class" in vehicle_class else 4))
        requested_luggage_capacity = payload.get("luggage_capacity")
        default_luggage_capacity = 6 if "v_class" in vehicle_class else (1 if "s_class" in vehicle_class else 2)
        lug_cap = int(default_luggage_capacity if requested_luggage_capacity is None else requested_luggage_capacity)

        if not name or not license_plate:
            self.send_json({"error": "Chauffeur name and registration plate are required."}, 400)
            return

        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        if call_sign and cursor.execute("SELECT 1 FROM chauffeurs WHERE call_sign = ? AND id != ?", (call_sign, ch_id)).fetchone():
            conn.close()
            self.send_json({"error": "That call sign already belongs to a chauffeur."}, 409)
            return
        if ch_id:
            existing = cursor.execute("SELECT driver_token, driver_pin, vehicle_class FROM chauffeurs WHERE id = ?", (ch_id,)).fetchone()
            if existing and not str(payload.get("driver_pin") or "").strip() and existing["driver_pin"]:
                driver_pin = existing["driver_pin"]
            if existing and vehicle_tier_key(existing["vehicle_class"]) != vehicle_class:
                active_jobs = cursor.execute("""
                    SELECT vehicle_class FROM bookings
                    WHERE chauffeur_id = ? AND status NOT IN ('COMPLETED', 'CANCELLED', 'DELETED', 'DROPPED_OFF')
                """, (ch_id,)).fetchall()
                if any(vehicle_tier_key(job["vehicle_class"]) != vehicle_class for job in active_jobs):
                    conn.close()
                    self.send_json({"error": "Remove incompatible booking allocations before changing this vehicle class."}, 409)
                    return
            driver_token = (existing["driver_token"] if existing and existing["driver_token"] else secrets.token_urlsafe(24))
            cursor.execute("""
                UPDATE chauffeurs
                SET name = ?, phone = ?, email = ?, pco_license = ?, docs_verified = ?,
                    driver_pin = ?, driver_token = ?, vehicle_model = ?, vehicle_class = ?,
                    license_plate = ?, passenger_capacity = ?, luggage_capacity = ?
                WHERE id = ?
            """, (name, phone, email, pco_license, docs_verified, driver_pin, driver_token, vehicle_model, vehicle_class, license_plate, pax_cap, lug_cap, ch_id))
        else:
            ch_id = "GA-CHF-" + secrets.token_hex(8)
            initials = "".join([w[0].upper() for w in name.split()[:2]]) or "GA"
            driver_token = secrets.token_urlsafe(24)
            cursor.execute("""
                INSERT INTO chauffeurs (
                    id, name, phone, email, pco_license, docs_verified, driver_pin, driver_token,
                    avatar, rating, trips_count, vehicle_model,
                    vehicle_class, license_plate, passenger_capacity, luggage_capacity,
                    status, lat, lng, current_zone, active_booking_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 5.0, 100, ?, ?, ?, ?, ?, 'AVAILABLE', 51.5074, -0.1278, 'Central London', NULL)
            """, (ch_id, name, phone, email, pco_license, docs_verified, driver_pin, driver_token, initials, vehicle_model, vehicle_class, license_plate, pax_cap, lug_cap))

        if call_sign:
            cursor.execute("UPDATE chauffeurs SET call_sign = ? WHERE id = ?", (call_sign, ch_id))
        db.assign_missing_call_signs(conn)
        dispatch_fleet.migrate_legacy(conn)
        conn.commit()
        conn.close()
        self.send_json({"success": True, "id": ch_id, "driver_token": driver_token, "driver_pin": driver_pin})

    def handle_serve_driver_app(self):
        target = os.path.join(STATIC_DIR, "driver.html")
        try:
            with open(target, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(f"Error loading driver app: {e}".encode("utf-8"))

    def handle_serve_driver_manifest(self):
        manifest = {
            "name": "GA Chauffeur App",
            "short_name": "GA Chauffeur",
            "description": "Chauffeur Driver Portal & Live Dispatch Comms - GA Chauffeur Services",
            "start_url": "/driver",
            "display": "standalone",
            "background_color": "#121715",
            "theme_color": "#121715",
            "orientation": "portrait-primary",
            "icons": [
                {"src": "/driver-icon-180.png?v=ga-original-1", "sizes": "180x180", "type": "image/png", "purpose": "any"},
                {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}
            ]
        }
        body = json.dumps(manifest).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_driver_login(self, payload):
        if not dispatch_security.reserve_attempt(getattr(_security_context,"ip",""),"driver:"+str(payload.get("identifier",""))):
            self.send_json({"error":"Too many sign-in attempts."},429);return
        identifier = str(payload.get("identifier") or "").strip()
        pin = str(payload.get("pin") or "").strip()
        if not identifier or not pin:
            self.send_json({"error": "Enter your call sign and password."}, 400)
            return

        conn = db.get_connection()
        cursor = conn.cursor()
        row = cursor.execute("SELECT id, driver_pin, driver_token FROM chauffeurs WHERE call_sign = ? AND archived_at IS NULL",
                             (identifier.upper(),)).fetchone()
        if not row or not row["driver_pin"] or not secrets.compare_digest(pin.encode(), row["driver_pin"].encode()):
            conn.close()
            self.send_json({"error": "Invalid call sign or password."}, 401)
            return
        if row["driver_pin"] == "1234":
            conn.close()
            self.send_json({"error": "Ask Dispatch to set your chauffeur password."}, 403)
            return
        matched = dict(row)

        if not matched.get("driver_token"):
            tok = secrets.token_urlsafe(24)
            cursor.execute("UPDATE chauffeurs SET driver_token = ? WHERE id = ?", (tok, matched["id"]))
            conn.commit()
            matched["driver_token"] = tok
        conn.close()
        self.send_json({"success": True, "driver_token": matched["driver_token"]})

    def handle_driver_me(self, query):
        token = (query.get("token") or [""])[0].strip()
        if not token:
            self.send_json({"error": "Missing driver token"}, 401)
            return
        conn = db.get_connection()
        cursor = conn.cursor()
        ch_row = cursor.execute("SELECT * FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone()
        if not ch_row:
            conn.close()
            self.send_json({"error": "Invalid driver token"}, 401)
            return
        ch = dict(ch_row)
        vehicle = dispatch_fleet.profile_vehicle(conn, ch)
        ch["profile_vehicle"] = dict(vehicle) if vehicle else None
        jobs = [dict(r) for r in cursor.execute("""
            SELECT id, confirmation_code, customer_name, customer_phone,
                   pickup_address, pickup_unit, dropoff_address, dropoff_unit,
                   pickup_datetime, flight_number, passenger_count, luggage_count,
                   special_requests, hours_booked, service_type, stops, pending_amendment, status, vehicle_class,
                   parking_fee,
                   COALESCE(assigned_vehicle_model, ?) AS vehicle_model,
                   COALESCE(assigned_vehicle_plate, ?) AS license_plate
            FROM bookings
            WHERE chauffeur_id = ? AND status NOT IN ('COMPLETED', 'CANCELLED', 'DELETED')
            ORDER BY pickup_datetime ASC
        """, (ch["vehicle_model"], ch["license_plate"], ch["id"])).fetchall()]
        atts_by_booking = list_booking_attachments_by_booking(conn)
        for j in jobs:
            j["attachments"] = atts_by_booking.get(j["id"], [])
        history_jobs = [dict(r) for r in cursor.execute("""
            SELECT id, confirmation_code, customer_name, customer_phone,
                   pickup_address, pickup_unit, dropoff_address, dropoff_unit,
                   pickup_datetime, flight_number, passenger_count, luggage_count,
                   special_requests, hours_booked, service_type, stops, status, vehicle_class,
                   parking_fee,
                   COALESCE(assigned_vehicle_model, ?) AS vehicle_model,
                   COALESCE(assigned_vehicle_plate, ?) AS license_plate
            FROM bookings
            WHERE chauffeur_id = ? AND status = 'COMPLETED'
            ORDER BY pickup_datetime DESC, id DESC
            LIMIT 100
        """, (ch["vehicle_model"], ch["license_plate"], ch["id"])).fetchall()]
        messages = [dict(r) for r in reversed(cursor.execute("""
            SELECT * FROM driver_messages
            WHERE chauffeur_id = ?1 AND COALESCE(deleted_by_driver, 0) = 0 AND (
                id IN (SELECT id FROM driver_messages WHERE chauffeur_id = ?1 AND COALESCE(deleted_by_driver, 0) = 0 ORDER BY id DESC LIMIT 80)
                OR (sender_role = 'DISPATCH' AND NOT EXISTS (
                    SELECT 1 FROM alert_receipts
                    WHERE scope = 'driver:' || ?1 AND alert_key = 'message:' || driver_messages.id
                ))
            )
            ORDER BY id DESC
        """, (ch["id"],)).fetchall())]
        alerts = booking_alerts.pending(conn, ch["id"])
        conn.close()
        current_job = next((job for job in jobs if job["id"] == ch.get("active_booking_id")), None)
        if current_job:
            ch.update({field: current_job[field] for field in ("vehicle_model", "license_plate")})
        ch.pop("driver_pin", None)
        ch.pop("driver_token", None)
        self.send_json({
            "chauffeur": ch,
            "jobs": jobs,
            "history_jobs": history_jobs,
            "messages": messages,
            "pending_alerts": alerts,
        })

    def handle_driver_action(self, payload):
        token = str(payload.get("token") or "").strip()
        booking_id = str(payload.get("booking_id") or "").strip()
        action = str(payload.get("action") or "").strip().upper()
        if not token or not booking_id or not action:
            self.send_json({"error": "Missing token, booking_id, or action"}, 400)
            return
        if action not in ("ACCEPT", "EN_ROUTE_PICKUP", "ARRIVED", "ON_BOARD", "NEXT_STOP", "DROPPED_OFF", "COMPLETED"):
            self.send_json({"error": "Unknown chauffeur status update."}, 400)
            return
        conn = db.get_connection()
        ch_row = conn.execute("SELECT * FROM chauffeurs WHERE driver_token = ?", (token,)).fetchone()
        conn.close()
        if not ch_row:
            self.send_json({"error": "Invalid driver token"}, 401)
            return
        ch = dict(ch_row)
        self.handle_live_action(booking_id, {
            "action": action,
            "actor": f"Chauffeur {ch['name']} [{ch['license_plate']}]",
            "stop_note": payload.get("stop_note")
        }, acting_driver_id=ch["id"])

    def handle_driver_status(self, payload):
        token = str(payload.get("token") or "").strip()
        status = str(payload.get("status") or "").strip().upper()
        if not token or status not in ("AVAILABLE", "ON_TRIP"):
            self.send_json({"error": "Invalid token or status"}, 400)
            return
        conn = db.get_connection()
        ch_row = conn.execute("SELECT * FROM chauffeurs WHERE driver_token = ?", (token,)).fetchone()
        if not ch_row:
            conn.close()
            self.send_json({"error": "Invalid driver token"}, 401)
            return
        ch = dict(ch_row)
        conn.execute("UPDATE chauffeurs SET status = ? WHERE id = ?", (status, ch["id"]))
        conn.commit()
        conn.close()
        broadcast_event("chauffeur_status_updated", {"chauffeur_id": ch["id"], "status": status})
        self.send_json({"success": True, "chauffeur_id": ch["id"], "status": status})

    def handle_driver_message(self, payload):
        token = str(payload.get("token") or "").strip()
        message = str(payload.get("message") or "").strip()[:1000]
        booking_id = payload.get("booking_id")
        if not token or not message:
            self.send_json({"error": "Missing token or message"}, 400)
            return
        conn = db.get_connection()
        cursor = conn.cursor()
        ch_row = cursor.execute("SELECT * FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone()
        if not ch_row:
            conn.close()
            self.send_json({"error": "Invalid driver token"}, 401)
            return
        ch = dict(ch_row)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute("""
            INSERT INTO driver_messages (chauffeur_id, booking_id, sender_role, sender_name, message, is_read, created_at)
            VALUES (?, ?, 'DRIVER', ?, ?, 0, ?)
        """, (ch["id"], booking_id, ch["name"], message, now_str))
        msg_id = cursor.lastrowid
        cursor.execute("""
            INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
            VALUES (?, ?, 'DRIVER_MESSAGE', ?, ?, ?)
        """, (booking_id, ch["id"], f"Chauffeur {ch['name']}", f"Message to Dispatch: {message}", now_str))
        conn.commit()
        conn.close()
        msg_obj = {
            "id": msg_id,
            "chauffeur_id": ch["id"],
            "chauffeur_name": ch["name"],
            "license_plate": ch["license_plate"],
            "booking_id": booking_id,
            "sender_role": "DRIVER",
            "sender_name": ch["name"],
            "message": message,
            "is_read": 0,
            "created_at": now_str
        }
        broadcast_event("driver_message", msg_obj)
        self.send_json({"success": True, "message_obj": msg_obj})

    def handle_driver_delete_messages(self, payload):
        """Allow chauffeur to delete an individual message or clear previous messages from their Driver App view (audit log stays preserved)."""
        token = str((payload or {}).get("token") or "").strip()
        if not token:
            self.send_json({"error": "Driver sign-in required."}, 401)
            return
        conn = db.get_connection()
        ch_row = conn.execute("SELECT id FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone()
        if not ch_row:
            conn.close()
            self.send_json({"error": "Invalid driver token."}, 401)
            return
        ch_id = ch_row["id"]
        scope = f"driver:{ch_id}"
        clear_all = bool((payload or {}).get("clear_all"))
        msg_id = (payload or {}).get("message_id")
        if clear_all:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM driver_messages WHERE chauffeur_id = ? AND COALESCE(deleted_by_driver, 0) = 0", (ch_id,)
            ).fetchall()]
            conn.execute("UPDATE driver_messages SET deleted_by_driver = 1 WHERE chauffeur_id = ?", (ch_id,))
            conn.executemany(
                "INSERT OR IGNORE INTO alert_receipts (scope, alert_key) VALUES (?, ?)",
                ((scope, f"message:{mid}") for mid in ids),
            )
            deleted = len(ids)
        elif msg_id is not None:
            try:
                mid = int(msg_id)
            except (ValueError, TypeError):
                conn.close()
                self.send_json({"error": "Invalid message id."}, 400)
                return
            res = conn.execute(
                "UPDATE driver_messages SET deleted_by_driver = 1 WHERE id = ? AND chauffeur_id = ?",
                (mid, ch_id),
            )
            conn.execute("INSERT OR IGNORE INTO alert_receipts (scope, alert_key) VALUES (?, ?)", (scope, f"message:{mid}"))
            deleted = res.rowcount
        else:
            conn.close()
            self.send_json({"error": "Specify message_id or clear_all."}, 400)
            return
        conn.commit()
        conn.close()
        self.send_json({"success": True, "deleted": deleted})

    def handle_driver_respond_amendment(self, payload):
        """Record whether chauffeur can make an updated booking on time; immediately alert Dispatch if they cannot."""
        token = str((payload or {}).get("token") or "").strip()
        decision = str((payload or {}).get("decision") or "").strip().upper()
        booking_id = str((payload or {}).get("booking_id") or "").strip()
        alert_key = str((payload or {}).get("alert_key") or "").strip()
        note = str((payload or {}).get("note") or "").strip()[:300]
        if not token or decision not in ("CAN_MAKE_IT", "CANNOT_MAKE_IT") or not booking_id:
            self.send_json({"error": "Missing token, booking_id, or valid decision."}, 400)
            return
        conn = db.get_connection()
        cursor = conn.cursor()
        ch_row = cursor.execute("SELECT * FROM chauffeurs WHERE driver_token = ? AND archived_at IS NULL", (token,)).fetchone()
        if not ch_row:
            conn.close()
            self.send_json({"error": "Invalid driver token."}, 401)
            return
        ch = dict(ch_row)
        bk_row = cursor.execute(
            "SELECT * FROM bookings WHERE id = ? OR confirmation_code = ?",
            (booking_id, booking_id),
        ).fetchone()
        if not bk_row:
            conn.close()
            self.send_json({"error": "Booking not found."}, 404)
            return
        bk = dict(bk_row)
        real_id = bk["id"]
        code = bk.get("confirmation_code") or real_id
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        scope = f"driver:{ch['id']}"
        if alert_key and re.fullmatch(r"booking:[0-9]{1,18}", alert_key):
            cursor.execute("INSERT OR IGNORE INTO alert_receipts (scope, alert_key) VALUES (?, ?)", (scope, alert_key))

        if decision == "CAN_MAKE_IT":
            details = f"Chauffeur {ch['name']} confirmed they can make the updated booking {code} on time."
            if note:
                details += f" Note: {note}"
            self.log_booking_action(conn, real_id, ch["id"], "DRIVER_CONFIRMED_AMENDMENT", f"Driver · {ch['name']}", details)
            conn.commit()
            conn.close()
            broadcast_event("booking_updated", {"booking_id": real_id, "notify_driver": False})
            self.send_json({"success": True, "decision": decision, "details": details})
            return

        details = f"URGENT: Chauffeur {ch['name']} CANNOT make the updated time/changes for {code} ({bk.get('customer_name')}, pickup {bk.get('pickup_datetime')}). Contact driver immediately."
        if note:
            details += f" Driver note: {note}"
        self.log_booking_action(conn, real_id, ch["id"], "DRIVER_CANNOT_MAKE_AMENDMENT", f"Driver · {ch['name']}", details)
        msg_text = f"🚨 {code} ({bk.get('customer_name')}): Unable to make the updated booking on time" + (f" — {note}" if note else " — please contact me / reallocate.")
        cursor.execute(
            """INSERT INTO driver_messages (chauffeur_id, booking_id, sender_role, sender_name, message, is_read, created_at)
               VALUES (?, ?, 'DRIVER', ?, ?, 0, ?)""",
            (ch["id"], real_id, ch["name"], msg_text, now_str),
        )
        msg_id = cursor.lastrowid
        conn.commit()
        conn.close()
        dispatch_push.notify(f"URGENT · {ch['name']} cannot make updated {code} on time!")
        broadcast_event("driver_message", {
            "id": msg_id,
            "chauffeur_id": ch["id"],
            "chauffeur_name": ch["name"],
            "license_plate": ch["license_plate"],
            "booking_id": real_id,
            "sender_role": "DRIVER",
            "sender_name": ch["name"],
            "message": msg_text,
            "is_read": 0,
            "created_at": now_str,
        })
        broadcast_event("booking_updated", {"booking_id": real_id, "notify_driver": False})
        self.send_json({"success": True, "decision": decision, "details": details})

    def handle_get_driver_messages(self, query):
        ch_id = (query.get("chauffeur_id") or [""])[0].strip()
        conn = db.get_connection()
        cursor = conn.cursor()
        if ch_id:
            rows = [dict(r) for r in cursor.execute("""
                SELECT m.*, c.name as chauffeur_name, c.license_plate, c.vehicle_model
                FROM driver_messages m
                LEFT JOIN chauffeurs c ON m.chauffeur_id = c.id
                WHERE m.chauffeur_id = ?
                ORDER BY m.id ASC
                LIMIT 150
            """, (ch_id,)).fetchall()]
        else:
            rows = [dict(r) for r in cursor.execute("""
                SELECT m.*, c.name as chauffeur_name, c.license_plate, c.vehicle_model
                FROM driver_messages m
                LEFT JOIN chauffeurs c ON m.chauffeur_id = c.id
                ORDER BY m.id ASC
                LIMIT 200
            """).fetchall()]
        conn.close()
        self.send_json({"messages": rows})

    def handle_dispatch_send_driver_message(self, payload):
        ch_id = str(payload.get("chauffeur_id") or "").strip()
        message = str(payload.get("message") or "").strip()[:1000]
        booking_id = payload.get("booking_id")
        if not ch_id or not message:
            self.send_json({"error": "Missing chauffeur_id or message"}, 400)
            return
        conn = db.get_connection()
        cursor = conn.cursor()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        auth_user = resolve_auth_user(self.headers)
        sender_label = auth_user["display_name"] if auth_user else "Dispatch Control"
        cursor.execute("""
            INSERT INTO driver_messages (chauffeur_id, booking_id, sender_role, sender_name, message, is_read, created_at)
            VALUES (?, ?, 'DISPATCH', ?, ?, 1, ?)
        """, (ch_id, booking_id, sender_label, message, now_str))
        msg_id = cursor.lastrowid
        record_user_audit(conn, auth_user, "DRIVER_MESSAGE_SENT", "chauffeur", str(ch_id), f"Message to driver: {message[:250]}")
        conn.commit()
        conn.close()
        msg_obj = {
            "id": msg_id,
            "chauffeur_id": ch_id,
            "booking_id": booking_id,
            "sender_role": "DISPATCH",
            "sender_name": "Dispatch Control",
            "message": message,
            "is_read": 1,
            "created_at": now_str
        }
        broadcast_event("driver_message", msg_obj)
        self.send_json({"success": True, "message_obj": msg_obj})

    def handle_mark_driver_messages_read(self, payload):
        ch_id = str(payload.get("chauffeur_id") or "").strip()
        ids = payload.get("ids")
        if ids is not None and (not ch_id or not isinstance(ids, list) or any(type(value) is not int for value in ids)):
            self.send_json({"error": "Invalid message selection."}, 400)
            return
        with db.get_connection() as conn:
            if ids is not None:
                conn.executemany("UPDATE driver_messages SET is_read = 1 WHERE chauffeur_id = ? AND id = ? AND sender_role = 'DRIVER'",
                                 ((ch_id, message_id) for message_id in ids))
            elif ch_id:
                conn.execute("UPDATE driver_messages SET is_read = 1 WHERE chauffeur_id = ? AND sender_role = 'DRIVER'", (ch_id,))
            else:
                conn.execute("UPDATE driver_messages SET is_read = 1 WHERE sender_role = 'DRIVER'")
        self.send_json({"success": True})

    def handle_delete_chauffeur(self, payload):
        ch_id = str(payload.get("id") or "").strip()
        if not ch_id:
            self.send_json({"error": "Missing chauffeur id"}, 400)
            return
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE bookings SET chauffeur_id = NULL WHERE chauffeur_id = ?", (ch_id,))
        cursor.execute("DELETE FROM chauffeurs WHERE id = ?", (ch_id,))
        conn.commit()
        conn.close()
        self.send_json({"success": True, "deleted_id": ch_id})

    def handle_get_confirmations(self):
        conn = db.get_connection()
        rows = fetch_unified_email_log(conn, limit=2000)
        conn.close()
        self.send_json({"confirmations": rows, "count": len(rows)})


    def handle_resend_confirmation(self, payload):
        confirmation_id = payload.get("confirmation_id")
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM confirmations WHERE id = ?", (confirmation_id,))
        row = cursor.fetchone()
        if not row:
            conn.close()
            self.send_json({"error": "Confirmation not found"}, 404)
            return

        conf = dict(row)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        new_id = f"CNF-{random.randint(1000, 9999)}"
        resent_subject = conf["subject"] if "(Resent)" in conf["subject"] else conf["subject"] + " (Resent)"
        send_status = "DELIVERED"
        delivery_note = ""

        if conf["channel"] == "EMAIL":
            b_row = cursor.execute("SELECT * FROM bookings WHERE id = ?", (conf["booking_id"],)).fetchone()
            html_body = ""
            attach_confirmation = False
            if b_row:
                booking = dict(b_row)
                ch_row = None
                if booking.get("chauffeur_id"):
                    ch_row = cursor.execute("SELECT * FROM chauffeurs WHERE id = ?", (booking["chauffeur_id"],)).fetchone()
                if conf["subject"].startswith("Your chauffeur has arrived") and ch_row:
                    _, html_body, conf["content"] = build_arrival_email(booking, dict(ch_row))
                elif re.match(r"(Booking Confirmation:|Chauffeur Assigned:)", conf["subject"], re.I):
                    current_chauffeur = dict(ch_row) if ch_row else None
                    if current_chauffeur:
                        current_chauffeur["vehicle_model"] = booking.get("assigned_vehicle_model") or current_chauffeur["vehicle_model"]
                        current_chauffeur["license_plate"] = booking.get("assigned_vehicle_plate") or current_chauffeur["license_plate"]
                    attach_confirmation = True
                    html_body = build_luxury_email_html(
                        stops=journey_stops.load(booking.get("stops")),
                        booking_ref=booking["confirmation_code"],
                        customer_name=booking["customer_name"],
                        pickup_addr=booking["pickup_address"],
                        dropoff_addr=booking["dropoff_address"],
                        pickup_dt=booking["pickup_datetime"],
                        vehicle_tier=booking["vehicle_class"],
                        net_fare=booking.get("fare_amount", 165.0),
                        vat_amt=booking.get("vat_amount"),
                        total_fare=booking.get("total_fare"),
                        service_type=booking.get("service_type", "Airport Transfer"),
                        passengers=booking.get("passenger_count", 1),
                        large_cases=booking.get("large_cases", 0),
                        medium_cases=booking.get("medium_cases", 0),
                        hand_luggage=booking.get("hand_luggage", 0),
                        chauffeur=current_chauffeur,
                        flight=booking.get("flight_number"),
                        parking_fee=booking.get("parking_fee", 0),
                        dropoff_fee=booking.get("dropoff_fee", 0),
                        congestion_charge=booking.get("congestion_charge", 0),
                        card_brand=booking.get("card_brand"),
                        card_last4=booking.get("card_last4"),
                        card_auth_code=booking.get("card_auth_code"),
                        duration_min=booking.get("estimated_duration_min", 0),
                        hours_booked=booking.get("hours_booked", 0),
                        distance_mi=booking.get("estimated_distance_mi", 0.0),
                        special_requests=booking.get("special_requests", ""),
                        customer_phone=booking.get("customer_phone", ""),
                        customer_email=booking.get("customer_email", ""),
                        payment_status=booking.get("payment_status", "PRE_AUTHORIZED")
                    )


                    conf["content"] = build_luxury_email_text(
                        booking["confirmation_code"], booking["customer_name"], booking["pickup_address"],
                        booking["dropoff_address"], booking["pickup_datetime"], booking["vehicle_class"],
                        booking["fare_amount"], booking["vat_amount"], booking["total_fare"],
                        service_type=booking["service_type"], chauffeur=current_chauffeur, hours_booked=booking["hours_booked"],
                        flight=booking.get("flight_number"), special_requests=booking.get("special_requests"),
                        parking_fee=booking["parking_fee"], dropoff_fee=booking["dropoff_fee"],
                        congestion_charge=booking["congestion_charge"], customer_email=booking["customer_email"],
                        stops=journey_stops.load(booking.get("stops")))
            if payload.get("queue_for_undo") is True:
                attachment = None
                if attach_confirmation:
                    try:
                        attachment = self.booking_pdf_attachment(conn, booking["id"])
                    except Exception:
                        attachment = None
                cursor.execute("""
                INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
                VALUES (?, ?, 'EMAIL', ?, ?, ?, 'QUEUED', ?)
                """, (new_id, conf["booking_id"], conf["recipient"], resent_subject, conf["content"], now_str))
                conn.commit()
                conn.close()
                ref_code = booking["confirmation_code"] if b_row else ""
                qmeta = enqueue_undoable_email(
                    conf["recipient"], resent_subject, html_body or f"<pre>{html.escape(conf['content'])}</pre>", conf["content"],
                    category="CONFIRMATION", reference=ref_code, booking_id=conf["booking_id"],
                    confirmation_id=new_id, pdf_attachment=attachment,
                )
                self.send_json({"success": True, "queued": True, "confirmation_id": new_id, "recipient": conf["recipient"], "reference": ref_code, **qmeta})
                return
            if attach_confirmation:
                ok, delivery_note = self.send_customer_confirmation(conn, booking["id"], conf["recipient"], resent_subject, html_body, conf["content"])
            else:
                ok, delivery_note = send_smtp_email(conf["recipient"], resent_subject, html_body, conf["content"])
            send_status = "DELIVERED" if ok else "FAILED"

        cursor.execute("""
        INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            new_id, conf["booking_id"], conf["channel"], conf["recipient"],
            resent_subject, conf["content"], send_status, now_str
        ))

        cursor.execute("""
        INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, timestamp)
        VALUES (?, ?, ?, ?, ?, ?)
        """, (conf["booking_id"], None, "CONFIRMATION_RESENT", "Dispatcher", f"Resent {conf['channel']} to {conf['recipient']} ({send_status})", now_str))

        conn.commit()
        conn.close()

        broadcast_event("confirmation_resent", {"id": new_id, "booking_id": conf["booking_id"], "status": send_status})
        if send_status == "FAILED":
            self.send_json({"error": f"Failed to send email to {conf['recipient']}: {delivery_note}", "id": new_id}, 502)
            return
        self.send_json({"success": True, "message": f"Confirmation resent via {conf['channel']} to {conf['recipient']}", "id": new_id})

    def handle_create_enquiry(self, payload):
        name = str(payload.get("name") or "").strip()[:120]
        email = str(payload.get("email") or "").strip()[:160]
        phone = str(payload.get("phone") or "").strip()[:80]
        message = str(payload.get("message") or "").strip()[:4000]
        if not name or not email or not message or "@" not in email:
            self.send_json({"error": "Please enter your name, email address, and enquiry message."}, 400)
            return
        text_body = f"New Website Enquiry — GA Chauffeur Services Limited\n\nName: {name}\nEmail: {email}\nPhone: {phone}\n\nMessage:\n{message}"
        html_body = (
            f"<h3>New Website Enquiry — {COMPANY_NAME}</h3>"
            f"<p><strong>Name:</strong> {name}<br><strong>Email:</strong> {email}<br><strong>Phone:</strong> {phone}</p>"
            f"<pre style='white-space:pre-wrap;font-family:sans-serif;'>{message}</pre>"
        )
        ok_team, err_team = send_smtp_email("enquiries@gachauffeurs.co.uk", f"Website Enquiry from {name}", html_body, text_body, reply_to=email)
        if not ok_team:
            self.send_json({"ok": False, "error": err_team}, 502)
            return
        ack_text = f"Dear {name},\n\nThank you for contacting {COMPANY_NAME}. We have received your enquiry and will respond shortly.\n\nWarm regards,\n{COMPANY_NAME}\n{COMPANY_PHONE}"
        ack_html = f"<p>Dear {name},</p><p>Thank you for contacting <strong>{COMPANY_NAME}</strong>. We have received your enquiry and a member of our dispatch team will respond shortly.</p><p>Warm regards,<br><strong>{COMPANY_NAME}</strong><br>{COMPANY_PHONE}</p>"
        send_smtp_email(email, f"Enquiry Received | {COMPANY_NAME}", ack_html, ack_text)
        self.send_json({"ok": True})

    def handle_create_booking_enquiry(self, payload):
        import html as _html
        from zoneinfo import ZoneInfo

        customer_name = str(payload.get("customer_name") or payload.get("name") or "").strip()[:120]
        customer_email = str(payload.get("customer_email") or payload.get("email") or "").strip()[:160]
        customer_phone = str(payload.get("customer_phone") or payload.get("phone") or "").strip()[:80] or "Not provided"
        if not customer_name or not customer_email or "@" not in customer_email:
            self.send_json({"error": "Please enter your name and a valid email address so Dispatch can reply to your enquiry."}, 400)
            return

        question = str(payload.get("question") or payload.get("enquiry_message") or "").strip()[:1000]
        pickup_address = str(payload.get("pickup_address") or payload.get("pickup") or "").strip()[:300] or "Not specified"
        dropoff_address = str(payload.get("dropoff_address") or payload.get("dropoff") or "").strip()[:300] or "Not specified"
        pickup_datetime = str(payload.get("pickup_datetime") or payload.get("datetime") or "").replace("T", " ").strip()[:64] or "To be confirmed"
        service_type = str(payload.get("service_type") or "Booking enquiry").strip()[:80]
        flight_num = str(payload.get("flight_number") or "").strip()[:40] or None
        raw_stops = payload.get("stops")
        stops = [str(s).strip()[:200] for s in raw_stops if str(s).strip()][:5] if isinstance(raw_stops, list) else []

        raw_vehicle = str(payload.get("vehicle_class") or payload.get("vehicle") or "mercedes_s_class").strip()
        vehicle_aliases = {
            "Mercedes-Benz S-Class": "mercedes_s_class",
            "Mercedes-Benz V-Class": "mercedes_v_class",
            "Range Rover Autobiography Long Wheelbase": "range_rover_autobiography",
        }
        normalized_vehicle = vehicle_aliases.get(raw_vehicle, raw_vehicle)
        if normalized_vehicle not in VEHICLE_CONFIGS:
            normalized_vehicle = "mercedes_s_class"
        vehicle_name = VEHICLE_CONFIGS[normalized_vehicle]["name"]

        def _num(val, default=0.0):
            try:
                out = float(val)
                return out if out >= 0 else default
            except (TypeError, ValueError):
                return default

        def _int(val, default=0):
            try:
                out = int(val)
                return out if out >= 0 else default
            except (TypeError, ValueError):
                return default

        hours_booked = _int(payload.get("hours_booked", payload.get("hours", 0)), 0)
        passenger_count = max(1, _int(payload.get("passenger_count", payload.get("passengers", 1)), 1))
        large_cases = _int(payload.get("large_cases", 0), 0)
        medium_cases = _int(payload.get("medium_cases", 0), 0)
        hand_luggage = _int(payload.get("hand_luggage", 0), 0)
        luggage_count = max(large_cases + medium_cases, _int(payload.get("luggage_count", 0), 0))
        net_fare = round(_num(payload.get("fare_amount", 0.0)), 2)
        vat_amount = round(_num(payload.get("vat_amount", 0.0)), 2)
        total_fare = round(_num(payload.get("total_fare", 0.0)), 2)
        parking_fee = round(_num(payload.get("parking_fee", 0.0)), 2)
        dropoff_fee = round(_num(payload.get("airport_dropoff_fee", 0.0)), 2)
        congestion_charge = round(_num(payload.get("congestion_charge", 0.0)), 2)
        distance_mi = round(_num(payload.get("estimated_distance_mi", 0.0)), 1)
        duration_min = _int(payload.get("estimated_duration_min", 0), 0)

        existing_notes = str(payload.get("special_requests") or payload.get("notes") or "").strip()[:1000]
        enquiry_banner = "[UNPAID ENQUIRY — NOT PAID YET]"
        note_parts = [enquiry_banner]
        if question:
            note_parts.append(f"Customer question: {question}")
        else:
            note_parts.append("Customer enquiring about this booking (has not paid yet and has a question).")
        if existing_notes:
            note_parts.append(existing_notes)
        special_req_str = "\n".join(note_parts)

        now_str = datetime.now(ZoneInfo("Europe/London")).isoformat(timespec="seconds")
        conn = db.get_connection()
        cursor = conn.cursor()
        try:
            for _ in range(20):
                booking_id = f"BK-{random.randint(1000, 9999)}"
                code = generate_confirmation_code()
                exists = cursor.execute(
                    "SELECT 1 FROM bookings WHERE id = ? OR confirmation_code = ?",
                    (booking_id, code)
                ).fetchone()
                if not exists:
                    break

            cursor.execute("""
            INSERT INTO bookings (
                id, confirmation_code, customer_name, customer_phone, customer_email, vip_level,
                service_type, pickup_address, pickup_unit, pickup_lat, pickup_lng,
                dropoff_address, dropoff_unit, dropoff_lat, dropoff_lng,
                pickup_datetime, hours_booked, flight_number, flight_status, vehicle_class,
                passenger_count, luggage_count, large_cases, medium_cases, hand_luggage,
                special_requests, estimated_distance_mi, estimated_duration_min,
                fare_amount, vat_amount, total_fare, currency, source, status, chauffeur_id,
                parking_fee, congestion_charge, payment_status, payment_method,
                card_brand, card_last4, card_auth_code, preauth_amount, preauth_at,
                stripe_payment_intent_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                booking_id, code, customer_name, customer_phone, customer_email,
                "Executive", service_type, pickup_address, "",
                51.5074, -0.1278, dropoff_address, "", 51.5074, -0.1278,
                pickup_datetime, hours_booked, flight_num, None, normalized_vehicle,
                passenger_count, luggage_count, large_cases, medium_cases, hand_luggage,
                special_req_str, distance_mi, duration_min,
                net_fare, vat_amount, total_fare, "GBP", "WEBSITE_ENQUIRY", "PENDING", None,
                parking_fee, congestion_charge, "UNPAID_ENQUIRY", "UNPAID_ENQUIRY",
                None, None, None, 0.0, None,
                None, now_str, now_str
            ))
            cursor.execute("UPDATE bookings SET dropoff_fee=?, stops=? WHERE id=?", (dropoff_fee, json.dumps(stops), booking_id))

            chat_msg = question if question else "Customer enquired about this booking before paying and has a question."
            cursor.execute("""
            INSERT INTO customer_chat_messages (booking_id, sender, message, sent_at, dispatch_read)
            VALUES (?, 'customer', ?, ?, 0)
            """, (booking_id, chat_msg[:1000], now_str))

            details_summary = f"Unpaid booking enquiry (not paid yet): {chat_msg[:180]}"
            self.log_booking_action(conn, booking_id, None, "BOOKING_ENQUIRY", f"Customer · {customer_name}", details_summary)
            conn.commit()
        finally:
            conn.close()

        owner_inbox = (os.environ.get("FROM_EMAIL", FROM_EMAIL).strip() or db.get_setting("from_email", "")).strip() or "enquiries@gachauffeurs.co.uk"
        fare_label = f"£{total_fare:.2f}" if total_fare > 0 else "Quote unavailable / custom quote requested"
        stops_line = " → ".join(stops) if stops else "None"
        owner_subject = f"❓ UNPAID BOOKING ENQUIRY {code}: {customer_name} — Not paid yet"
        owner_text = (
            f"UNPAID BOOKING ENQUIRY — {code}\n"
            f"STATUS: Customer is enquiring about this booking — HAS NOT PAID YET — and has a question.\n\n"
            f"Customer Name: {customer_name}\n"
            f"Email: {customer_email}\n"
            f"Phone: {customer_phone}\n\n"
            f"Customer Question:\n{chat_msg}\n\n"
            f"Journey Details:\n"
            f"Service: {service_type}\n"
            f"Date & Time: {pickup_datetime}\n"
            f"Pickup: {pickup_address}\n"
            f"Stops: {stops_line}\n"
            f"Drop-off: {dropoff_address}\n"
            f"Vehicle: {vehicle_name}\n"
            f"Passengers: {passenger_count} | Cases: {large_cases} large, {medium_cases} medium\n"
            f"Flight: {flight_num or 'None'}\n"
            f"Estimated / Quoted Total: {fare_label} (UNPAID)\n"
        )
        owner_html = (
            f"<div style='font-family:sans-serif;max-width:640px;color:#171c1c;'>"
            f"<div style='background:#fef3c7;border:1px solid #f59e0b;border-radius:6px;padding:12px 16px;margin-bottom:16px;'>"
            f"<strong style='color:#92400e;'>❓ Unpaid Booking Enquiry ({_html.escape(code)}) — Customer Has Not Paid Yet</strong><br>"
            f"<span style='color:#78350f;font-size:13px;'>There is a customer inquiring about this booking who hasn't paid yet and has a question.</span>"
            f"</div>"
            f"<p><strong>Customer:</strong> {_html.escape(customer_name)}<br>"
            f"<strong>Email:</strong> {_html.escape(customer_email)}<br>"
            f"<strong>Phone:</strong> {_html.escape(customer_phone)}</p>"
            f"<div style='background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px;padding:12px 14px;margin:12px 0;'>"
            f"<strong>Customer Question:</strong><br><pre style='white-space:pre-wrap;font-family:sans-serif;margin:6px 0 0;'>{_html.escape(chat_msg)}</pre></div>"
            f"<p><strong>Journey Details (Unpaid):</strong><br>"
            f"Service: {_html.escape(service_type)}<br>"
            f"Date &amp; Time: {_html.escape(pickup_datetime)}<br>"
            f"Pickup: {_html.escape(pickup_address)}<br>"
            f"Stops: {_html.escape(stops_line)}<br>"
            f"Drop-off: {_html.escape(dropoff_address)}<br>"
            f"Vehicle: {_html.escape(vehicle_name)}<br>"
            f"Passengers: {passenger_count} | Luggage: {large_cases} large, {medium_cases} medium<br>"
            f"Flight: {_html.escape(flight_num or 'None')}<br>"
            f"Estimated / Quoted Total: <strong>{_html.escape(fare_label)} (NOT PAID YET)</strong></p>"
            f"</div>"
        )
        ok_team, _ = send_smtp_email(owner_inbox, owner_subject, owner_html, owner_text, reply_to=customer_email)

        result = {
            "id": booking_id,
            "booking_id": booking_id,
            "confirmation_code": code,
            "reference": code,
            "customer_name": customer_name,
            "status": "PENDING",
            "payment_status": "UNPAID_ENQUIRY",
            "total_fare": total_fare,
            "email_sent": ok_team,
            "chat_token": customer_chat.access_token(code, customer_email),
            "manage_url": customer_manage_url(code, customer_email)
        }
        broadcast_event("booking_enquiry", result)
        self.send_json({"success": True, **result}, 201)

    def handle_update_email_settings(self, payload):
        resend_key = str(payload.get("resend_api_key") or "").strip()
        from_email = str(payload.get("from_email") or "").strip()
        if resend_key:
            db.set_setting("resend_api_key", resend_key)
        if from_email:
            db.set_setting("from_email", from_email)
        test_to = str(payload.get("test_to") or "").strip()
        test_result = None
        if test_to:
            ok, msg = send_smtp_email(test_to, f"Email Delivery Verified | {COMPANY_NAME}", "<p>Outbound confirmation emails are active.</p>", "Outbound confirmation emails are active.")
            test_result = {"ok": ok, "message": msg}
        self.send_json({"ok": True, "configured": is_email_delivery_configured(), "test": test_result})

    def handle_update_whatsapp_settings(self, payload):
        mapping = {
            "access_token": "whatsapp_access_token",
            "phone_number_id": "whatsapp_phone_number_id",
            "template_name": "whatsapp_arrival_template",
            "template_lang": "whatsapp_template_lang",
            "api_version": "whatsapp_api_version",
            "send_mode": "whatsapp_send_mode",
        }
        for field, key in mapping.items():
            val = str((payload or {}).get(field) or "").strip()
            if val:
                db.set_setting(key, val)
        test_to = str((payload or {}).get("test_to") or "").strip()
        test_result = None
        if test_to:
            sample_booking = {
                "confirmation_code": "GA-TEST",
                "customer_name": "Valued Client",
                "customer_phone": test_to,
                "pickup_address": "Heathrow Airport Terminal 5",
                "pickup_datetime": datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M"),
                "vehicle_class": "mercedes_s_class",
            }
            sample_chauffeur = {
                "name": "George",
                "vehicle_model": "Mercedes-Benz S-Class",
                "license_plate": "HN76 GYG",
                "phone": COMPANY_PHONE,
            }
            res = whatsapp_notify.send_arrival_whatsapp(
                sample_booking, sample_chauffeur,
                vehicle_name="Mercedes-Benz S-Class",
                pickup_address="Heathrow Airport Terminal 5",
                db_getter=db.get_setting,
                ssl_context=_get_ssl_context(),
            )
            test_result = {"ok": res["sent"], "status": res["status"], "message": res["note"], "message_id": res["message_id"]}
        self.send_json({"ok": True, "configured": whatsapp_notify.is_configured(db.get_setting), "test": test_result})

    def handle_get_action_logs(self):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
        SELECT a.*, b.confirmation_code, c.name as chauffeur_name
        FROM action_logs a
        LEFT JOIN bookings b ON a.booking_id = b.id
        LEFT JOIN chauffeurs c ON a.chauffeur_id = c.id
        ORDER BY a.id DESC
        LIMIT 60
        """)
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        self.send_json({"actions": rows, "count": len(rows)})

    def handle_get_stats(self):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total, SUM(CASE WHEN status IN ('ASSIGNED', 'ACCEPTED', 'EN_ROUTE', 'ARRIVED', 'ON_BOARD') THEN 1 ELSE 0 END) as active, SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) as pending, SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) as completed, SUM(fare_amount) as total_revenue FROM bookings")
        b_stats = dict(cursor.fetchone())

        cursor.execute("SELECT COUNT(*) as total, SUM(CASE WHEN status = 'AVAILABLE' THEN 1 ELSE 0 END) as available, SUM(CASE WHEN status = 'ON_TRIP' THEN 1 ELSE 0 END) as on_trip FROM chauffeurs")
        c_stats = dict(cursor.fetchone())

        cursor.execute("SELECT COUNT(*) as total FROM confirmations")
        conf_count = cursor.fetchone()["total"]

        conn.close()
        self.send_json({
            "company": COMPANY_NAME,
            "website": COMPANY_WEBSITE,
            "phone": COMPANY_PHONE,
            "address": COMPANY_ADDRESS,
            "currency": "GBP",
            "fleet_size": 3,
            "bookings": b_stats,
            "chauffeurs": c_stats,
            "confirmations_dispatched": conf_count
        })

    def handle_simulation_tick(self):
        conn = db.get_connection()
        cursor = conn.cursor()
        cursor.execute("""
        SELECT c.id as chauffeur_id, c.lat as ch_lat, c.lng as ch_lng,
               b.id as booking_id, b.status as booking_status,
               b.pickup_lat, b.pickup_lng, b.dropoff_lat, b.dropoff_lng
        FROM chauffeurs c
        JOIN bookings b ON c.active_booking_id = b.id
        WHERE c.status = 'ON_TRIP' AND b.status IN ('EN_ROUTE', 'ON_BOARD')
        """)
        active_trips = [dict(r) for r in cursor.fetchall()]
        moved = []

        for trip in active_trips:
            target_lat = trip["pickup_lat"] if trip["booking_status"] == "EN_ROUTE" else trip["dropoff_lat"]
            target_lng = trip["pickup_lng"] if trip["booking_status"] == "EN_ROUTE" else trip["dropoff_lng"]

            cur_lat = trip["ch_lat"]
            cur_lng = trip["ch_lng"]
            delta_lat = target_lat - cur_lat
            delta_lng = target_lng - cur_lng

            dist = math.sqrt(delta_lat**2 + delta_lng**2)
            if dist > 0.001:
                step_lat = cur_lat + delta_lat * 0.15
                step_lng = cur_lng + delta_lng * 0.15
                cursor.execute("UPDATE chauffeurs SET lat = ?, lng = ? WHERE id = ?", (step_lat, step_lng, trip["chauffeur_id"]))
                moved.append({"chauffeur_id": trip["chauffeur_id"], "lat": step_lat, "lng": step_lng})

        conn.commit()
        conn.close()

        if moved:
            broadcast_event("telemetry_update", {"moved": moved})

        self.send_json({"moved_count": len(moved), "moved": moved})


def run_server(port=PORT):
    os.makedirs(STATIC_DIR, exist_ok=True)
    db.init_db()
    db.seed_data()

    server_address = ("", port)
    httpd = ThreadingHTTPServer(server_address, DispatchRequestHandler)
    print(f"============================================================")
    print(f"  {COMPANY_NAME.upper()}")
    print(f"  3-CAR EXCLUSIVE FLEET DISPATCH CONTROL (PORT {port})")
    print(f"  Office: {COMPANY_ADDRESS}")
    print(f"  Direct Line: {COMPANY_PHONE}")
    print(f"  URL: http://localhost:{port}")
    print(f"============================================================")

    def telemetry_ticker():
        while True:
            time.sleep(4)
            try:
                conn = db.get_connection()
                cursor = conn.cursor()
                cursor.execute("""
                SELECT c.id as chauffeur_id, c.lat as ch_lat, c.lng as ch_lng,
                       b.id as booking_id, b.status as booking_status,
                       b.pickup_lat, b.pickup_lng, b.dropoff_lat, b.dropoff_lng
                FROM chauffeurs c
                JOIN bookings b ON c.active_booking_id = b.id
                WHERE c.status = 'ON_TRIP' AND b.status IN ('EN_ROUTE', 'ON_BOARD')
                """)
                active_trips = [dict(r) for r in cursor.fetchall()]
                moved = []
                for trip in active_trips:
                    target_lat = trip["pickup_lat"] if trip["booking_status"] == "EN_ROUTE" else trip["dropoff_lat"]
                    target_lng = trip["pickup_lng"] if trip["booking_status"] == "EN_ROUTE" else trip["dropoff_lng"]
                    cur_lat = trip["ch_lat"]
                    cur_lng = trip["ch_lng"]
                    delta_lat = target_lat - cur_lat
                    delta_lng = target_lng - cur_lng
                    dist = math.sqrt(delta_lat**2 + delta_lng**2)
                    if dist > 0.001:
                        step_lat = cur_lat + delta_lat * 0.12
                        step_lng = cur_lng + delta_lng * 0.12
                        cursor.execute("UPDATE chauffeurs SET lat = ?, lng = ? WHERE id = ?", (step_lat, step_lng, trip["chauffeur_id"]))
                        moved.append({"chauffeur_id": trip["chauffeur_id"], "lat": step_lat, "lng": step_lng})
                conn.commit()
                conn.close()

                if moved:
                    broadcast_event("telemetry_update", {"moved": moved})
            except Exception:
                pass

    ticker_thread = threading.Thread(target=telemetry_ticker, daemon=True)
    ticker_thread.start()

    def monitor_pickup_alerts():
        key = os.environ.get("GOOGLE_MAPS_SERVER_KEY")
        def live_eta(row):
            if not key or None in (row["pickup_lat"], row["pickup_lng"]):
                return None
            try:
                return quote_service.zone.traffic_minutes((row["latitude"], row["longitude"]),
                                                          (row["pickup_lat"], row["pickup_lng"]), key)
            except (OSError, KeyError, ValueError):
                return None
        while True:
            try:
                for reference, details in booking_alerts.pickup_alerts(datetime.now(timezone.utc), live_eta):
                    dispatch_push.notify(f"{reference} · {details}")
            except Exception as error:
                print("[Pickup alerts] " + type(error).__name__, flush=True)
            time.sleep(60)

    threading.Thread(target=monitor_pickup_alerts, daemon=True).start()

    def monitor_email_delivery_status():
        time.sleep(15)
        while True:
            try:
                poll_resend_email_statuses()
            except Exception as error:
                print("[Email tracking] " + type(error).__name__, flush=True)
            time.sleep(60)

    threading.Thread(target=monitor_email_delivery_status, daemon=True).start()

    recover_stuck_queued_emails()

    def process_queued_emails_worker():
        while True:
            try:
                process_queued_emails_once()
            except Exception as error:
                print("[Email queue] " + type(error).__name__, flush=True)
            time.sleep(1)

    threading.Thread(target=process_queued_emails_worker, daemon=True).start()

    def keep_render_awake():
        """Send periodic external HTTP requests through the public domain so Render's edge proxy never spins down the service."""
        urls = [
            "https://gachauffeurs.co.uk/api/forms-config",
            "https://dispatch.gachauffeurs.co.uk/api/forms-config"
        ]
        time.sleep(20)
        while True:
            for u in urls:
                try:
                    req = urllib.request.Request(
                        u,
                        headers={"User-Agent": "GAChauffeurs-KeepAlive/1.0 (+https://gachauffeurs.co.uk)"}
                    )
                    with urllib.request.urlopen(req, timeout=10, context=_get_ssl_context()) as resp:
                        resp.read(64)
                except Exception:
                    pass
            time.sleep(180)

    keepalive_thread = threading.Thread(target=keep_render_awake, daemon=True)
    keepalive_thread.start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        httpd.shutdown()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else PORT))
    run_server(port)
