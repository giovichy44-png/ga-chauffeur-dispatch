"""Automatic WhatsApp arrival notifications via Meta WhatsApp Cloud API with 1-tap wa.me fallback."""
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_API_VERSION = "v21.0"
DEFAULT_ARRIVAL_TEMPLATE = "chauffeur_arrived"
DEFAULT_TEMPLATE_LANG = "en_GB"


def _get_ssl_context():
    for cafile in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
        if os.path.exists(cafile):
            try:
                return ssl.create_default_context(cafile=cafile)
            except Exception:
                pass
    return ssl.create_default_context()


def normalize_whatsapp_phone(raw_phone, default_country="44"):
    """Normalize a UK or international phone number to E.164 digits without a leading '+'."""
    text = str(raw_phone or "").strip()
    if not text:
        return ""
    has_plus = text.startswith("+")
    digits = re.sub(r"[^0-9]", "", text)
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    elif not has_plus and digits.startswith("0"):
        digits = str(default_country or "44") + digits[1:]
    elif not has_plus and len(digits) == 10 and digits.startswith("7"):
        digits = str(default_country or "44") + digits
    if digits.startswith("440") and len(digits) >= 12:
        digits = "44" + digits[3:]
    if not (8 <= len(digits) <= 15):
        return ""
    return digits


def sanitize_template_param(value, fallback="-", max_len=240):
    """Meta Cloud API rejects empty strings, newlines, tabs, or >4 consecutive spaces in template params."""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(value or ""))
    cleaned = re.sub(r" {2,}", " ", cleaned).strip()
    if not cleaned:
        cleaned = str(fallback or "-")
    return cleaned[:max_len]


def _setting(key, env_key, default="", db_getter=None):
    env_val = str(os.environ.get(env_key, "") or "").strip()
    if env_val:
        return env_val
    if db_getter is not None:
        try:
            db_val = str(db_getter(key, "") or "").strip()
            if db_val:
                return db_val
        except Exception:
            pass
    return str(default or "").strip()


def get_config(db_getter=None):
    """Read Meta WhatsApp Cloud API configuration from env vars (falling back to DB settings)."""
    mode = _setting("whatsapp_send_mode", "WHATSAPP_SEND_MODE", "template", db_getter).lower()
    if mode not in ("template", "text"):
        mode = "template"
    return {
        "access_token": _setting("whatsapp_access_token", "WHATSAPP_ACCESS_TOKEN", "", db_getter),
        "phone_number_id": _setting("whatsapp_phone_number_id", "WHATSAPP_PHONE_NUMBER_ID", "", db_getter),
        "template_name": _setting("whatsapp_arrival_template", "WHATSAPP_ARRIVAL_TEMPLATE", DEFAULT_ARRIVAL_TEMPLATE, db_getter),
        "template_lang": _setting("whatsapp_template_lang", "WHATSAPP_TEMPLATE_LANG", DEFAULT_TEMPLATE_LANG, db_getter),
        "api_version": _setting("whatsapp_api_version", "WHATSAPP_API_VERSION", DEFAULT_API_VERSION, db_getter),
        "send_mode": mode,
    }


def is_configured(db_getter=None):
    cfg = get_config(db_getter)
    return bool(cfg["access_token"] and cfg["phone_number_id"])


def build_arrival_whatsapp(booking, chauffeur, *, vehicle_name="", pickup_address="", pickup_time="", nameboard=""):
    """Build WhatsApp arrival text, Meta template parameters, and 1-tap wa.me fallback URL."""
    customer_phone_raw = str(booking.get("customer_phone") or "").strip()
    wa_to = normalize_whatsapp_phone(customer_phone_raw)
    customer = str(booking.get("customer_name") or "Passenger").strip()
    code = str(booking.get("confirmation_code") or booking.get("id") or "").strip()
    pickup = str(pickup_address or booking.get("pickup_address") or "").strip()
    if booking.get("pickup_unit") and str(booking["pickup_unit"]) not in pickup:
        pickup = f"{pickup} ({booking['pickup_unit']})"
    chauffeur_name = (str((chauffeur or {}).get("name") or "").split() or ["Your chauffeur"])[0]
    plate = str(booking.get("assigned_vehicle_plate") or (chauffeur or {}).get("license_plate") or "").strip()
    v_label = str(vehicle_name or booking.get("assigned_vehicle_model") or (chauffeur or {}).get("vehicle_model") or "Chauffeur vehicle").strip()
    vehicle_line = f"{v_label} ({plate})" if plate and plate.lower() not in v_label.lower() else v_label
    ch_phone = str((chauffeur or {}).get("phone") or "+44 7886 622082").strip()

    lines = [
        f"Dear {customer},",
        "",
        f"Your GA Chauffeur has arrived for booking {code}.",
        f"Pickup: {pickup}",
    ]
    if pickup_time:
        lines.append(f"Scheduled time: {pickup_time}")
    lines.extend([
        f"Chauffeur: {chauffeur_name}",
        f"Vehicle: {vehicle_line}",
        f"Chauffeur mobile: {ch_phone}",
    ])
    if nameboard:
        lines.append(f"Nameboard: {nameboard}")
    lines.extend([
        "",
        "Please contact us should you require any further assistance.",
    ])
    text = "\n".join(lines)

    wa_url = f"https://wa.me/{wa_to}?text={urllib.parse.quote(text)}" if wa_to else ""
    template_params = [
        sanitize_template_param(customer, "Passenger"),
        sanitize_template_param(code, "Booking"),
        sanitize_template_param(pickup, "Pickup location"),
        sanitize_template_param(chauffeur_name, "Your chauffeur"),
        sanitize_template_param(vehicle_line, "Chauffeur vehicle"),
        sanitize_template_param(ch_phone, "+44 7886 622082"),
    ]
    return {
        "to": wa_to,
        "recipient_display": customer_phone_raw or (f"+{wa_to}" if wa_to else ""),
        "text": text,
        "wa_url": wa_url,
        "template_params": template_params,
    }


def send_whatsapp_message(
    to_phone,
    *,
    text="",
    template_name="",
    template_lang=DEFAULT_TEMPLATE_LANG,
    template_params=(),
    config=None,
    db_getter=None,
    ssl_context=None,
):
    """Send a WhatsApp message via Meta Cloud API. Returns (ok, note, message_id)."""
    cfg = dict(config or get_config(db_getter))
    token = str(cfg.get("access_token") or "").strip()
    phone_id = str(cfg.get("phone_number_id") or "").strip()
    if not token or not phone_id:
        return False, "Meta WhatsApp Cloud API credentials (WHATSAPP_ACCESS_TOKEN / WHATSAPP_PHONE_NUMBER_ID) are not configured.", None

    wa_to = normalize_whatsapp_phone(to_phone)
    if not wa_to:
        return False, "Booking does not have a valid mobile phone number for WhatsApp.", None

    api_version = str(cfg.get("api_version") or DEFAULT_API_VERSION).strip()
    send_mode = str(cfg.get("send_mode") or "template").strip().lower()
    if send_mode == "text" and text:
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": wa_to,
            "type": "text",
            "text": {"preview_url": False, "body": str(text)[:4096]},
        }
    else:
        tpl = str(template_name or cfg.get("template_name") or DEFAULT_ARRIVAL_TEMPLATE).strip()
        lang = str(template_lang or cfg.get("template_lang") or DEFAULT_TEMPLATE_LANG).strip()
        components = []
        if template_params:
            components.append({
                "type": "body",
                "parameters": [
                    {"type": "text", "text": sanitize_template_param(p)}
                    for p in template_params
                ],
            })
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": wa_to,
            "type": "template",
            "template": {
                "name": tpl,
                "language": {"code": lang},
                **({"components": components} if components else {}),
            },
        }

    url = f"https://graph.facebook.com/{urllib.parse.quote(api_version, safe='')}/{urllib.parse.quote(phone_id, safe='')}/messages"
    encoded = json.dumps(body).encode("utf-8")
    ctx = ssl_context or _get_ssl_context()
    last_error = ""

    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=encoded,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": "GAChauffeurs-Dispatch/1.0 (+https://gachauffeurs.co.uk)",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw) if raw else {}
                msgs = data.get("messages") or []
                msg_id = str(msgs[0].get("id") or "") if msgs and isinstance(msgs[0], dict) else None
                return True, "Sent via Meta WhatsApp Cloud API", msg_id or None
        except urllib.error.HTTPError as e:
            err_detail = ""
            try:
                raw_err = e.read().decode("utf-8", errors="replace").strip()
                if raw_err:
                    parsed = json.loads(raw_err)
                    err_obj = parsed.get("error") if isinstance(parsed, dict) else None
                    if isinstance(err_obj, dict):
                        code_part = f" (code {err_obj.get('code')})" if err_obj.get("code") is not None else ""
                        err_detail = f"{err_obj.get('message') or raw_err}{code_part}"
                    else:
                        err_detail = raw_err
            except Exception:
                err_detail = ""
            last_error = f"Meta WhatsApp HTTP {e.code}: {err_detail or e.reason}"
            sys.stderr.write(f"[WhatsApp Error] Attempt {attempt + 1}/3 to {wa_to}: {last_error}\n")
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            break
        except Exception as e:
            last_error = f"Meta WhatsApp error: {e}"
            sys.stderr.write(f"[WhatsApp Error] Attempt {attempt + 1}/3 to {wa_to}: {e}\n")
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            break

    return False, last_error or "WhatsApp delivery failed.", None


def send_arrival_whatsapp(
    booking,
    chauffeur,
    *,
    vehicle_name="",
    pickup_address="",
    pickup_time="",
    nameboard="",
    db_getter=None,
    ssl_context=None,
):
    """Prepare and send an arrival WhatsApp message if Meta Cloud API is configured.

    Returns a dict with:
      - configured: bool
      - sent: bool
      - status: 'sent' | 'failed' | 'fallback' | 'skipped'
      - note: str
      - message_id: str | None
      - to: str
      - recipient: str
      - text: str
      - wa_url: str (non-empty for 1-tap fallback when automatic send did not succeed)
    """
    payload = build_arrival_whatsapp(
        booking,
        chauffeur,
        vehicle_name=vehicle_name,
        pickup_address=pickup_address,
        pickup_time=pickup_time,
        nameboard=nameboard,
    )
    if not payload["to"]:
        return {
            "configured": is_configured(db_getter),
            "sent": False,
            "status": "skipped",
            "note": "No valid customer mobile number on booking.",
            "message_id": None,
            "to": "",
            "recipient": payload["recipient_display"],
            "text": payload["text"],
            "wa_url": "",
        }
    cfg = get_config(db_getter)
    if not (cfg["access_token"] and cfg["phone_number_id"]):
        return {
            "configured": False,
            "sent": False,
            "status": "fallback",
            "note": "Meta WhatsApp Cloud API not configured yet — use 1-tap WhatsApp fallback.",
            "message_id": None,
            "to": payload["to"],
            "recipient": payload["recipient_display"],
            "text": payload["text"],
            "wa_url": payload["wa_url"],
        }
    ok, note, msg_id = send_whatsapp_message(
        payload["to"],
        text=payload["text"],
        template_name=cfg["template_name"],
        template_lang=cfg["template_lang"],
        template_params=payload["template_params"],
        config=cfg,
        ssl_context=ssl_context,
    )
    return {
        "configured": True,
        "sent": bool(ok),
        "status": "sent" if ok else "failed",
        "note": note,
        "message_id": msg_id,
        "to": payload["to"],
        "recipient": payload["recipient_display"],
        "text": payload["text"],
        "wa_url": "" if ok else payload["wa_url"],
    }
