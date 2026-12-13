"""Dispatch invoice ledger. Money is stored in integer GBP pence."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape
import json
import journey_stops
import os
import re
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

TABLES = ("invoice_clients", "invoice_items", "invoices", "invoice_payments", "invoice_preferences", "corporate_invoice_groups", "corporate_invoice_bookings")
ENQUIRIES_EMAIL = "enquiries@gachauffeurs.co.uk"
REVIEW_COMMENT = "Final charges require review in Dispatch."
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


def init(conn):
    for sql in (
        """CREATE TABLE IF NOT EXISTS invoice_clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, description TEXT NOT NULL, unit_pence INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT, booking_id TEXT UNIQUE,
            client_id INTEGER REFERENCES invoice_clients(id), client_name TEXT NOT NULL,
            client_email TEXT NOT NULL, client_address TEXT NOT NULL,
            issued TEXT NOT NULL, due TEXT NOT NULL, items TEXT NOT NULL, comments TEXT NOT NULL,
            discount_pence INTEGER NOT NULL, vat_percent TEXT NOT NULL, vat_pence INTEGER NOT NULL,
            subtotal_pence INTEGER NOT NULL, total_pence INTEGER NOT NULL,
            delivery TEXT NOT NULL DEFAULT 'draft', paid INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS invoice_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            kind TEXT NOT NULL, amount_pence INTEGER NOT NULL, noted_on TEXT NOT NULL, memo TEXT NOT NULL DEFAULT '',
            external_ref TEXT UNIQUE)""",
        """CREATE TABLE IF NOT EXISTS corporate_invoice_groups (
            invoice_id INTEGER PRIMARY KEY REFERENCES invoices(id), group_name TEXT NOT NULL,
            email TEXT NOT NULL, period TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS corporate_invoice_bookings (
            booking_id TEXT PRIMARY KEY REFERENCES bookings(id),
            invoice_id INTEGER NOT NULL REFERENCES corporate_invoice_groups(invoice_id))""",
        """CREATE TABLE IF NOT EXISTS invoice_preferences (
            key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    ):
        conn.execute(sql)

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(invoice_clients)")}
    if "source_key" not in columns:
        conn.execute("ALTER TABLE invoice_clients ADD COLUMN source_key TEXT")
    if "source_details" not in columns:
        conn.execute("ALTER TABLE invoice_clients ADD COLUMN source_details TEXT NOT NULL DEFAULT '{}'")
    if "archived_at" not in columns:
        conn.execute("ALTER TABLE invoice_clients ADD COLUMN archived_at TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS invoice_client_source ON invoice_clients(source_key)")
    invoice_columns = {row["name"] for row in conn.execute("PRAGMA table_info(invoices)")}
    if "checkout_session" not in invoice_columns:
        conn.execute("ALTER TABLE invoices ADD COLUMN checkout_session TEXT")
    if "checkout_pence" not in invoice_columns:
        conn.execute("ALTER TABLE invoices ADD COLUMN checkout_pence INTEGER")
    if "manually_edited" not in invoice_columns:
        conn.execute("ALTER TABLE invoices ADD COLUMN manually_edited INTEGER NOT NULL DEFAULT 0")
    if "archived_at" not in invoice_columns:
        conn.execute("ALTER TABLE invoices ADD COLUMN archived_at TEXT")
    if "payment_profile" not in invoice_columns:
        conn.execute("ALTER TABLE invoices ADD COLUMN payment_profile TEXT NOT NULL DEFAULT 'primary'")
    migrate_legacy_payments(conn)


def migrate_legacy_payments(conn):
    conn.execute("""INSERT OR IGNORE INTO invoice_payments(invoice_id,kind,amount_pence,noted_on,memo,external_ref)
        SELECT id,'payment',total_pence,issued,'Previously marked paid','legacy:'||id FROM invoices
        WHERE paid=1 AND total_pence>0 AND NOT EXISTS (SELECT 1 FROM invoice_payments p WHERE p.invoice_id=invoices.id)""")


PAYMENT_FIELDS = (
    "account_name", "sort_code", "account_number", "bic", "iban", "vat_number", "card_link",
    "secondary_label", "secondary_account_name", "secondary_sort_code", "secondary_account_number",
    "secondary_bic", "secondary_iban", "secondary_card_link", "email_signature",
)


def profile_settings(settings, profile="primary"):
    settings = settings or {}
    if profile == "secondary":
        return {
            "account_name": settings.get("secondary_account_name", ""),
            "sort_code": settings.get("secondary_sort_code", ""),
            "account_number": settings.get("secondary_account_number", ""),
            "bic": settings.get("secondary_bic", ""),
            "iban": settings.get("secondary_iban", ""),
            "vat_number": settings.get("vat_number", ""),
            "card_link": settings.get("secondary_card_link", ""),
        }
    return {
        "account_name": settings.get("account_name", ""),
        "sort_code": settings.get("sort_code", ""),
        "account_number": settings.get("account_number", ""),
        "bic": settings.get("bic", ""),
        "iban": settings.get("iban", ""),
        "vat_number": settings.get("vat_number", ""),
        "card_link": settings.get("card_link", ""),
    }


def preferences(conn):
    return {row["key"]: row["value"] for row in conn.execute("SELECT key,value FROM invoice_preferences")}


def save_preferences(conn, payload):
    entries = {
        key: clean(payload.get(key), key.replace("_", " "), 1000 if key == "email_signature" else 250)
        for key in PAYMENT_FIELDS
    }
    for link_key in ("card_link", "secondary_card_link"):
        if entries[link_key]:
            url = urlsplit(entries[link_key])
            host = (url.hostname or "").lower()
            if url.scheme != "https" or url.username or url.password or not (
                    host in ("buy.stripe.com", "checkout.stripe.com", "pay.sumup.com", "payment.sumup.com")
                    or host.endswith(".sumup.link") or host == "sumup.link"):
                raise ValueError("Enter a hosted Stripe or SumUp payment link.")
    conn.executemany("INSERT INTO invoice_preferences(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     entries.items())


def annotate(conn, invoice):
    invoice = dict(invoice)
    items = json.loads(invoice["items"])
    for item in items:
        legacy = re.match(r"^([^·]+?) · (GA-[A-Z0-9]+) · .+ → .+", item["description"])
        if not legacy:
            continue
        booking = conn.execute("SELECT * FROM bookings WHERE confirmation_code=?", (legacy[2],)).fetchone()
        if booking and (invoice["booking_id"] in (None, booking["id"])) and legacy[1] == booking["service_type"]:
            item["description"] = journey_description(dict(booking))
    invoice["items"] = json.dumps(items)
    payments = [dict(row) for row in conn.execute("SELECT * FROM invoice_payments WHERE invoice_id=? ORDER BY id", (invoice["id"],))]
    invoice["payments"] = payments
    raw_paid = sum(row["amount_pence"] for row in payments if row["kind"] == "payment")
    raw_refunded = sum(row["amount_pence"] for row in payments if row["kind"] == "refund")
    invoice["refunded_pence"] = raw_refunded
    invoice["paid_pence"] = max(0, raw_paid - raw_refunded)
    invoice["deducted_pence"] = sum(row["amount_pence"] for row in payments if row["kind"] == "deduction")
    invoice["balance_pence"] = max(0, invoice["total_pence"] - invoice["paid_pence"] - invoice["deducted_pence"])
    invoice["paid"] = int(invoice["total_pence"] > 0 and not invoice["balance_pence"])
    try:
        tr = conn.execute(
            """SELECT delivery_status, delivered_at, opened_at, open_count
               FROM email_tracking WHERE invoice_id=? ORDER BY id DESC LIMIT 1""",
            (invoice["id"],),
        ).fetchone()
        if tr:
            invoice["email_delivery_status"] = tr["delivery_status"]
            invoice["email_delivered_at"] = tr["delivered_at"]
            invoice["email_opened_at"] = tr["opened_at"]
            invoice["email_open_count"] = int(tr["open_count"] or 0)
    except Exception:
        pass
    return invoice


def record_payment(conn, invoice_id, kind, amount, memo="", external_ref=None):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not row:
        raise ValueError("Invoice not found.")
    if external_ref and conn.execute("SELECT 1 FROM invoice_payments WHERE external_ref=?", (external_ref,)).fetchone():
        return
    if kind not in ("payment", "deduction"):
        raise ValueError("Choose payment or deduction.")
    invoice = annotate(conn, row)
    if not 0 < amount <= invoice["balance_pence"]:
        raise ValueError("Enter an amount up to the outstanding balance.")
    conn.execute("""INSERT INTO invoice_payments(invoice_id,kind,amount_pence,noted_on,memo,external_ref)
                    VALUES (?,?,?,?,?,?)""", (invoice_id, kind, amount, today().isoformat(), clean(memo, "reference", 250), external_ref))
    conn.execute("UPDATE invoices SET paid=? WHERE id=?", (int(amount == invoice["balance_pence"]), invoice_id))


def mark_paid_full(conn, invoice_id, memo="Paid in full"):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not row:
        raise ValueError("Invoice not found.")
    if row["archived_at"]:
        raise ValueError("Restore the deleted invoice before marking it paid.")
    invoice = annotate(conn, row)
    if invoice["balance_pence"] <= 0:
        conn.execute("UPDATE invoices SET paid=1 WHERE id=?", (invoice_id,))
        return 0
    record_payment(conn, invoice_id, "payment", invoice["balance_pence"], memo or "Paid in full")
    return invoice["balance_pence"]


def import_clients(conn, data):
    if not isinstance(data, list) or not 1 <= len(data) <= 500:
        raise ValueError("Choose a client export with 1–500 records.")
    created = 0
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("Invalid client record.")
        key = clean(row.get("source_key"), "source client reference", 80, True)
        fields = row.get("details", {})
        if not isinstance(fields, dict) or len(fields) > 30:
            raise ValueError("Invalid client contact details.")
        details = {clean(label, "contact label", 80, True): clean(value, "contact details", 2000)
                   for label, value in fields.items() if value}
        billing_email = clean(row.get("email"), "billing email", 254)
        if billing_email and not EMAIL.fullmatch(billing_email):
            raise ValueError("Invalid billing email in the client export.")
        values = (key, clean(row.get("name"), "client name", required=True), billing_email,
                  clean(row.get("address"), "billing address", 1500), json.dumps(details))
        result = conn.execute("""INSERT INTO invoice_clients(source_key,name,email,address,source_details)
            VALUES (?,?,?,?,?) ON CONFLICT(source_key) DO NOTHING""", values)
        created += result.rowcount
    return {"created": created, "already_imported": len(data) - created}


def today():
    return datetime.now(ZoneInfo("Europe/London")).date()


def decimal(value, name, maximum, minimum=0):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"Enter a valid {name}.") from None
    if not number.is_finite() or not minimum <= number <= maximum:
        raise ValueError(f"Enter a valid {name}.")
    return number


def rounded(value):
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def pence(value):
    return rounded(decimal(value, "amount", 1000000) * 100)


def clean(value, name, maximum=500, required=False):
    value = str(value or "").strip()
    if len(value) > maximum or (required and not value):
        raise ValueError(f"Enter a valid {name}.")
    return value


def save_client(conn, data):
    name = clean(data.get("name"), "client name", required=True)
    email = clean(data.get("email"), "email address", 254)
    address = clean(data.get("address"), "billing address", 1500)
    if email and not EMAIL.fullmatch(email):
        raise ValueError("Enter a valid email address.")
    if data.get("id"):
        result = conn.execute("UPDATE invoice_clients SET name=?, email=?, address=? WHERE id=?",
                              (name, email, address, data["id"]))
        if not result.rowcount:
            raise ValueError("Client not found.")
        return data["id"]
    return conn.execute("INSERT INTO invoice_clients(name,email,address) VALUES (?,?,?)",
                        (name, email, address)).lastrowid


def save_item(conn, data):
    description = clean(data.get("description"), "item description", required=True)
    unit = pence(data.get("unit_price"))
    if data.get("id"):
        result = conn.execute("UPDATE invoice_items SET description=?, unit_pence=? WHERE id=?",
                              (description, unit, data["id"]))
        if not result.rowcount:
            raise ValueError("Item not found.")
        return data["id"]
    return conn.execute("INSERT INTO invoice_items(description,unit_pence) VALUES (?,?)",
                        (description, unit)).lastrowid


def manual_invoice(conn, data):
    client = conn.execute("SELECT * FROM invoice_clients WHERE id=?", (data.get("client_id"),)).fetchone()
    if not client:
        raise ValueError("Choose a client.")
    if client["archived_at"]:
        saved = conn.execute("SELECT client_id FROM invoices WHERE id=?", (data.get("id"),)).fetchone()
        if not saved or saved["client_id"] != client["id"]:
            raise ValueError("Restore the deleted client before creating a new invoice for them.")
    issued = date.fromisoformat(str(data.get("issued", "")))
    terms = data.get("terms_days")
    if terms not in (None, ""):
        if str(terms) not in ("0", "1", "7", "30"):
            raise ValueError("Choose same day, 1 day, 7 days or 30 days.")
        due = issued + timedelta(days=int(terms))
    else:
        due = date.fromisoformat(str(data.get("due", "")))
    if due < issued:
        raise ValueError("The due date must be on or after the invoice date.")
    raw = data.get("items")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 50:
        raise ValueError("Add between 1 and 50 line items.")
    items = []
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("Invalid line item.")
        qty = decimal(row.get("quantity"), "quantity", 10000, Decimal("0.001"))
        unit = pence(row.get("unit_price"))
        description = clean(row.get("description"), "line description", required=True)
        items.append(dict(description=description, quantity=str(qty), unit_pence=unit,
                          amount_pence=rounded(qty * unit)))
    subtotal = sum(row["amount_pence"] for row in items)
    discount = pence(data.get("discount") or 0)
    if discount > subtotal:
        raise ValueError("The discount cannot exceed the subtotal.")
    rate = decimal(data.get("vat_percent") or 0, "VAT rate", 100)
    vat = rounded(Decimal(subtotal - discount) * rate / 100)
    payment_profile = "secondary" if data.get("payment_profile") == "secondary" else "primary"
    values = (client["id"], client["name"], client["email"], client["address"], issued.isoformat(), due.isoformat(),
              json.dumps(items), clean(data.get("comments"), "comments", 3000), discount, str(rate), vat, subtotal,
              subtotal - discount + vat, payment_profile)
    if data.get("id"):
        old = conn.execute("SELECT * FROM invoices WHERE id=?", (data["id"],)).fetchone()
        if not old:
            raise ValueError("Invoice not found.")
        ledger = annotate(conn, old)
        if values[-2] < ledger["paid_pence"] + ledger["deducted_pence"]:
            raise ValueError("The invoice total cannot be less than payments and deductions already recorded.")
        result = conn.execute("""UPDATE invoices SET client_id=?, client_name=?, client_email=?, client_address=?,
                    issued=?, due=?, items=?, comments=?, discount_pence=?, vat_percent=?, vat_pence=?, subtotal_pence=?,
                    total_pence=?, payment_profile=?, delivery='draft', manually_edited=1 WHERE id=? AND archived_at IS NULL AND delivery IN ('draft','review','failed','queued','sent')""",
                              (*values, data["id"]))
        if not result.rowcount:
            raise ValueError("This invoice is currently being sent.")
        return data["id"]
    return conn.execute("""INSERT INTO invoices(client_id,client_name,client_email,client_address,issued,due,items,
                         comments,discount_pence,vat_percent,vat_pence,subtotal_pence,total_pence,payment_profile)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values).lastrowid


def uk_date(value):
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(value or "")


def invoice_dates(invoice):
    issued, due = invoice["issued"], invoice["due"]
    lines = ["Invoice date " + uk_date(issued)]
    days = (date.fromisoformat(due) - date.fromisoformat(issued)).days
    lines.append("Due on receipt" if days == 0 else f"Net {days} {'day' if days == 1 else 'days'}")
    lines.append("Due date " + uk_date(due))
    return lines


def public_comments(invoice):
    internal = re.compile(r"^Corrected billing recipient for GA-[A-Z0-9]+\. Original invoice GA-INV-\d+\.$")
    blocked_internal = {
        REVIEW_COMMENT.casefold(),
        "extra stop charge awaiting dispatch approval.",
        "extra stop charge waiting dispatch approval.",
        "extra stop charge awaiting dispatch approval",
        "extra stop charge waiting dispatch approval",
    }
    return "\n".join(
        line for line in str(invoice.get("comments") or "").splitlines()
        if line.strip().casefold() not in blocked_internal and not internal.fullmatch(line.strip())
    ).strip()


def brief_location(address):
    address = (address or "").strip()
    airport = re.match(r"^([^,()]+? Airport)(?:\s*\([A-Z]{3}\))?(?:\s+Terminal\s+([A-Za-z0-9]+))?", address, re.I)
    if airport:
        return airport[1] + (f" Terminal {airport[2]}" if airport[2] else "")
    first = address.split(",", 1)[0].strip()
    return re.sub(r"^The (?=Bloomsbury Hotel$)", "", first, flags=re.I)


def journey_description(booking):
    pickup = booking.get("pickup_datetime") or ""
    when = uk_date(pickup)
    if re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", pickup):
        when += " " + pickup[11:16]
    origin = brief_location(booking.get("pickup_address"))
    destination = brief_location(booking.get("dropoff_address"))
    route = " to ".join(filter(None, [origin, destination]))
    stops = list(filter(None, (brief_location(stop) for stop in journey_stops.load(booking.get("stops")))))
    if stops:
        route += " via " + ", ".join(stops)
    service = booking["service_type"]
    hours_val = float(booking.get("hours_booked") or 0)
    if "transfer" in service.casefold() or "airport" in service.casefold():
        label = "Transfer"
    elif "hours" in service.casefold() or "hourly" in service.casefold():
        if hours_val > 0:
            hrs_txt = str(int(hours_val)) if float(hours_val).is_integer() else f"{hours_val:.1f}"
            label = f"Hourly chauffeur service ({hrs_txt} {'hr' if hrs_txt == '1' else 'hrs'})"
        else:
            label = "Hourly chauffeur service"
    else:
        label = service
    return " · ".join(filter(None, [when, booking.get("customer_name"), label])) + "\n" + route


def booking_invoice_items(booking):
    items = []
    for description, key in (
        (journey_description(booking), "fare_amount"),
        ("Waiting time", "waiting_fee"), ("Extra stops", "extra_stops_fee"),
        ("Parking", "parking_fee"), ("Airport drop-off", "dropoff_fee"), ("Congestion charge", "congestion_charge"),
    ):
        amount = pence(booking.get(key) or 0)
        if amount or key == "fare_amount":
            items.append(dict(description=description, quantity="1", unit_pence=amount, amount_pence=amount))
    return items


def corporate_booking_items(booking):
    req = (booking.get("special_requests") or "").strip()[:160]
    items = []
    for idx, item in enumerate(booking_invoice_items(booking)):
        desc = f"{booking['confirmation_code']} · {item['description']}"
        if idx == 0 and req:
            desc += f"\nRequests: {req}"
        items.append({**item, "description": desc})
    return items


def refresh_corporate_invoice(conn, invoice_id):
    rows = conn.execute("""SELECT b.* FROM bookings b JOIN corporate_invoice_bookings l ON l.booking_id=b.id
        WHERE l.invoice_id=? AND b.status NOT IN ('DELETED','CANCELLED') ORDER BY b.pickup_datetime,b.id""", (invoice_id,)).fetchall()
    bookings = [dict(row) for row in rows]
    items = []
    for booking in bookings:
        items.extend(corporate_booking_items(booking))
    subtotal = sum(item["amount_pence"] for item in items)
    vat = sum(pence(booking.get("vat_amount") or 0) for booking in bookings)
    total = subtotal + vat
    vat_percent = "20" if vat and vat == rounded(Decimal(subtotal) * Decimal("20") / Decimal("100")) else ""
    needs_review = not total or any(
        sum(item["amount_pence"] for item in booking_invoice_items(booking)) + pence(booking.get("vat_amount") or 0)
        != pence(booking.get("total_fare") or 0) for booking in bookings
    )
    conn.execute("""UPDATE invoices SET items=?,vat_percent=?,subtotal_pence=?,vat_pence=?,total_pence=?,delivery=?
        WHERE id=? AND archived_at IS NULL AND delivery IN ('draft','review') AND manually_edited=0
        AND checkout_session IS NULL AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=?)""",
        (json.dumps(items), vat_percent, subtotal, vat, total, "review" if needs_review else "draft", invoice_id, invoice_id))


def corporate_invoice_for_booking(conn, booking, name):
    email = (booking.get("customer_email") or "").strip()
    period = booking["pickup_datetime"][:7]
    client = conn.execute("""SELECT * FROM invoice_clients WHERE archived_at IS NULL
        AND lower(trim(name))=lower(?) ORDER BY id LIMIT 1""", (name,)).fetchone()
    if not client:
        client_id = conn.execute("INSERT INTO invoice_clients(name,email) VALUES (?,?)",
                                 (name, email)).lastrowid
        client = conn.execute("SELECT * FROM invoice_clients WHERE id=?", (client_id,)).fetchone()
    draft = conn.execute("""SELECT i.* FROM invoices i JOIN corporate_invoice_groups g ON g.invoice_id=i.id
        WHERE lower(g.email)=lower(?) AND i.archived_at IS NULL
        AND i.delivery IN ('draft','review','queued','failed') AND i.checkout_session IS NULL
        AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=i.id)
        ORDER BY CASE WHEN g.period=? THEN 0 ELSE 1 END, i.id DESC LIMIT 1""",
        (email.casefold(), period)).fetchone()
    if draft:
        invoice_id = draft["id"]
        inserted = conn.execute("INSERT OR IGNORE INTO corporate_invoice_bookings VALUES (?,?)", (booking["id"], invoice_id))
        if draft["manually_edited"]:
            if inserted.rowcount:
                existing_items = json.loads(draft["items"] or "[]")
                new_items = corporate_booking_items(booking)
                merged_items = existing_items + new_items
                subtotal = sum(item["amount_pence"] for item in merged_items)
                discount = min(int(draft["discount_pence"] or 0), subtotal)
                if draft["vat_percent"]:
                    rate = decimal(draft["vat_percent"], "VAT rate", 100)
                    vat = rounded(Decimal(subtotal - discount) * rate / 100)
                else:
                    vat = int(draft["vat_pence"] or 0) + pence(booking.get("vat_amount") or 0)
                total = subtotal - discount + vat
                conn.execute(
                    "UPDATE invoices SET items=?, discount_pence=?, subtotal_pence=?, vat_pence=?, total_pence=? WHERE id=?",
                    (json.dumps(merged_items), discount, subtotal, vat, total, invoice_id)
                )
        else:
            refresh_corporate_invoice(conn, invoice_id)
        return invoice_id, False

    issued = today()
    invoice_id = conn.execute("""INSERT INTO invoices(client_id,client_name,client_email,client_address,
        issued,due,items,comments,discount_pence,vat_percent,vat_pence,subtotal_pence,total_pence,delivery)
        VALUES (?,?,?,?,?,?,'[]','',0,'',0,0,0,'draft')""", (client["id"], client["name"], email,
        client["address"], issued.isoformat(), (issued + timedelta(days=7)).isoformat())).lastrowid
    conn.execute("INSERT INTO corporate_invoice_groups VALUES (?,?,?,?)", (invoice_id, name, email.casefold(), period))
    conn.execute("INSERT OR IGNORE INTO corporate_invoice_bookings VALUES (?,?)", (booking["id"], invoice_id))
    refresh_corporate_invoice(conn, invoice_id)
    return invoice_id, False


def attach_booking_to_corporate_invoice(conn, booking, name):
    grouped = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (booking["id"],)).fetchone()
    if grouped:
        refresh_corporate_invoice(conn, grouped["invoice_id"])
        return grouped["invoice_id"], False
    individual = conn.execute(
        """SELECT id FROM invoices WHERE booking_id=? AND archived_at IS NULL AND manually_edited=0
           AND delivery IN ('draft','review') AND checkout_session IS NULL
           AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=invoices.id)""",
        (booking["id"],)
    ).fetchone()
    if individual:
        conn.execute("DELETE FROM invoices WHERE id=?", (individual["id"],))
    return corporate_invoice_for_booking(conn, booking, name)


def apply_booking_refund(conn, booking, refund_pence, reason="", stripe_refund_id=""):
    """Reflect a partial or full booking refund/credit directly on its individual or corporate invoice."""
    refund_pence = int(refund_pence or 0)
    if refund_pence <= 0:
        return None
    bid = booking["id"]
    ref = booking.get("confirmation_code") or bid
    grouped = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (bid,)).fetchone()
    invoice_id = grouped["invoice_id"] if grouped else None
    if not invoice_id:
        indiv = conn.execute("SELECT id FROM invoices WHERE booking_id=? AND archived_at IS NULL", (bid,)).fetchone()
        invoice_id = indiv["id"] if indiv else None
    if not invoice_id:
        is_corp = str(booking.get("payment_method") or "").upper() == "CORPORATE_INVOICE" or str(booking.get("payment_status") or "").upper() == "CORPORATE_INVOICE"
        if is_corp or booking.get("status") == "COMPLETED" or str(booking.get("payment_status") or "").upper() in ("PAID", "PARTIALLY_REFUNDED", "REFUNDED"):
            invoice_id, _ = from_booking(conn, booking, completed=(booking.get("status") == "COMPLETED"))
    if not invoice_id:
        return None
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not row:
        return None
    inv = annotate(conn, row)
    items = json.loads(inv["items"] or "[]")
    has_vat = bool(int(inv.get("vat_pence") or 0) > 0 or str(inv.get("vat_percent") or "").strip() == "20")
    if has_vat:
        net_credit = int(rounded(Decimal(refund_pence) / Decimal("1.20")))
        vat_credit = refund_pence - net_credit
    else:
        net_credit = refund_pence
        vat_credit = 0
    clean_reason = clean(reason, "refund reason", 180) if reason else ""
    desc = f"{ref} · Refund / Service Credit" + (f" ({clean_reason})" if clean_reason else "")
    if stripe_refund_id:
        desc += f" · Stripe {stripe_refund_id}"
    items.append(dict(description=desc, quantity="1", unit_pence=-net_credit, amount_pence=-net_credit))
    new_subtotal = max(0, int(inv["subtotal_pence"] or 0) - net_credit)
    new_vat = max(0, int(inv["vat_pence"] or 0) - vat_credit)
    new_total = max(0, int(inv["total_pence"] or 0) - refund_pence)
    conn.execute(
        """UPDATE invoices SET items=?, subtotal_pence=?, vat_pence=?, total_pence=?, manually_edited=1
           WHERE id=?""",
        (json.dumps(items), new_subtotal, new_vat, new_total, invoice_id),
    )
    if inv["paid_pence"] > 0:
        ledger_refund = min(refund_pence, inv["paid_pence"])
        memo_parts = [clean_reason or "Service refund / credit"]
        if stripe_refund_id:
            memo_parts.append(f"Stripe {stripe_refund_id}")
        ext_ref = f"refund:{bid}:{stripe_refund_id}" if stripe_refund_id else None
        conn.execute(
            """INSERT OR IGNORE INTO invoice_payments(invoice_id,kind,amount_pence,noted_on,memo,external_ref)
               VALUES (?,?,?,?,?,?)""",
            (invoice_id, "refund", ledger_refund, today().isoformat(), " · ".join(memo_parts)[:250], ext_ref),
        )
    refreshed = annotate(conn, conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone())
    conn.execute("UPDATE invoices SET paid=? WHERE id=?", (refreshed["paid"], invoice_id))
    return invoice_id


def sync_booking_invoice(conn, booking, *, create_if_missing=False):
    """Refresh an open unsent invoice (individual or corporate) when booking charges change (hours, parking, congestion)."""
    bid = booking["id"]
    grouped = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (bid,)).fetchone()
    if grouped:
        refresh_corporate_invoice(conn, grouped["invoice_id"])
        return grouped["invoice_id"]
    existing = conn.execute("SELECT * FROM invoices WHERE booking_id=? AND archived_at IS NULL", (bid,)).fetchone()
    if existing:
        if existing["delivery"] in ("draft", "review", "queued", "failed") and not existing["manually_edited"]:
            items = booking_invoice_items(booking)
            subtotal = sum(row["amount_pence"] for row in items)
            vat = pence(booking.get("vat_amount") or 0)
            total = subtotal + vat
            vat_percent = "20" if vat and vat == rounded(Decimal(subtotal) * Decimal("20") / Decimal("100")) else ""
            published_total = pence(booking.get("total_fare") or 0)
            needs_review = (not total or bool(published_total and published_total != total))
            current = annotate(conn, existing)
            if total >= current["paid_pence"] + current["deducted_pence"] and not existing["checkout_session"]:
                conn.execute(
                    """UPDATE invoices SET items=?, vat_percent=?, vat_pence=?, subtotal_pence=?, total_pence=?, delivery=?
                       WHERE id=?""",
                    (json.dumps(items), vat_percent, vat, subtotal, total, "review" if needs_review else "draft", existing["id"]),
                )
        return existing["id"]
    if create_if_missing:
        inv_id, _ = from_booking(conn, booking, completed=(booking.get("status") == "COMPLETED"))
        return inv_id
    return None


def from_booking(conn, booking, *, completed=False, corporate_name=""):
    grouped = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (booking["id"],)).fetchone()
    if grouped:
        if completed:
            refresh_corporate_invoice(conn, grouped["invoice_id"])
        return grouped["invoice_id"], False
    email = (booking.get("customer_email") or "").strip()
    corp_row = None
    if email:
        try:
            corp_row = conn.execute(
                "SELECT company_name FROM corporate_accounts WHERE lower(email)=lower(?) AND active=1 LIMIT 1",
                (email,)
            ).fetchone()
        except Exception:
            corp_row = None
    if not corporate_name and corp_row and corp_row["company_name"]:
        corporate_name = corp_row["company_name"].strip()
    if corporate_name:
        return corporate_invoice_for_booking(conn, booking, corporate_name)
    # If this booking is not already linked to an invoice and an open unsent draft invoice exists
    # for the same customer email, group multiple jobs onto that single open draft invoice until sent.
    existing = conn.execute("SELECT * FROM invoices WHERE booking_id=?", (booking["id"],)).fetchone()
    if not existing and email:
        open_group = conn.execute("""SELECT g.group_name FROM invoices i JOIN corporate_invoice_groups g ON g.invoice_id=i.id
            WHERE lower(g.email)=lower(?) AND i.archived_at IS NULL
            AND i.delivery IN ('draft','review','queued','failed') AND i.checkout_session IS NULL
            AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=i.id)
            ORDER BY i.id DESC LIMIT 1""", (email.casefold(),)).fetchone()
        if open_group:
            return corporate_invoice_for_booking(conn, booking, open_group["group_name"])
        open_draft = conn.execute("""SELECT * FROM invoices
            WHERE lower(client_email)=lower(?) AND archived_at IS NULL
            AND delivery IN ('draft','review','queued','failed') AND checkout_session IS NULL
            AND NOT EXISTS (SELECT 1 FROM invoice_payments WHERE invoice_id=invoices.id)
            ORDER BY id DESC LIMIT 1""", (email.casefold(),)).fetchone()
        if open_draft and open_draft["booking_id"] and open_draft["booking_id"] != booking["id"]:
            group_label = (open_draft["client_name"] or booking.get("customer_name") or email).strip()
            period = (booking.get("pickup_datetime") or today().isoformat())[:7]
            conn.execute("INSERT OR IGNORE INTO corporate_invoice_groups VALUES (?,?,?,?)",
                         (open_draft["id"], group_label, email.casefold(), period))
            conn.execute("INSERT OR IGNORE INTO corporate_invoice_bookings VALUES (?,?)",
                         (open_draft["booking_id"], open_draft["id"]))
            conn.execute("UPDATE invoices SET booking_id=NULL WHERE id=?", (open_draft["id"],))
            return corporate_invoice_for_booking(conn, booking, group_label)
    items = booking_invoice_items(booking)
    subtotal = sum(row["amount_pence"] for row in items)
    vat = pence(booking.get("vat_amount") or 0)
    total = subtotal + vat
    published_total = pence(booking.get("total_fare") or 0)
    needs_review = (not total or
                    bool(published_total and published_total != total))
    if existing:
        if completed and existing["delivery"] in ("draft", "review", "queued", "failed") and not existing["manually_edited"]:
            current = annotate(conn, existing)
            if total >= current["paid_pence"] + current["deducted_pence"] and not existing["checkout_session"]:
                conn.execute("""UPDATE invoices SET items=?, vat_pence=?, subtotal_pence=?, total_pence=?, delivery=?
                                WHERE id=?""", (json.dumps(items), vat, subtotal, total, "review" if needs_review else "draft", existing["id"]))
        if completed and booking.get("payment_status") == "PAID":
            invoice = annotate(conn, conn.execute("SELECT * FROM invoices WHERE id=?", (existing["id"],)).fetchone())
            captured = pence(booking.get("captured_booking_amount") if booking.get("captured_booking_amount") is not None else booking.get("total_fare") or 0)
            if captured and invoice["paid_pence"] == 0 and captured <= invoice["balance_pence"]:
                record_payment(conn, existing["id"], "payment", captured, "Booking payment captured", "booking:" + booking["id"])
        return existing["id"], False
    preferred_name = (corp_row["company_name"].strip() if corp_row and corp_row["company_name"] else "") or booking["customer_name"]
    client = conn.execute("""SELECT * FROM invoice_clients WHERE lower(email)=lower(?) AND archived_at IS NULL
        ORDER BY CASE WHEN lower(trim(name))=lower(trim(?)) THEN 0
                      WHEN lower(trim(name))='suntory europe limited' AND lower(email) LIKE '%@suntory.com' THEN 1
                      WHEN lower(trim(name))=lower(trim(?)) THEN 2 ELSE 3 END, id LIMIT 1""",
                          (email, preferred_name, booking["customer_name"])).fetchone() if email else None
    if not client and not email:
        client = conn.execute("""SELECT * FROM invoice_clients WHERE lower(trim(name))=lower(trim(?)) AND archived_at IS NULL
            ORDER BY id LIMIT 1""", (booking["customer_name"],)).fetchone()
    if not client:
        client_id = conn.execute("INSERT INTO invoice_clients(name,email) VALUES (?,?)",
                                 (preferred_name, email)).lastrowid
        client = conn.execute("SELECT * FROM invoice_clients WHERE id=?", (client_id,)).fetchone()
    invoice_email = email or client["email"]
    vat_percent = "20" if vat and vat == rounded(Decimal(subtotal) * Decimal("20") / Decimal("100")) else ""
    issued = today()
    paid = completed and booking.get("payment_status") == "PAID" and not needs_review
    invoice_id = conn.execute("""INSERT INTO invoices(booking_id,client_id,client_name,client_email,client_address,
         issued,due,items,comments,discount_pence,vat_percent,vat_pence,subtotal_pence,total_pence,delivery,paid)
         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (booking["id"], client["id"], client["name"], invoice_email, client["address"], issued.isoformat(),
         (issued + timedelta(days=7)).isoformat(), json.dumps(items),
         "", 0,
         vat_percent, vat, subtotal, total, "review" if needs_review else "draft", 0)).lastrowid
    captured = pence(booking.get("captured_booking_amount", booking.get("total_fare")) or 0)
    if paid and 0 < captured <= total:
        record_payment(conn, invoice_id, "payment", captured, "Booking payment captured", "booking:" + booking["id"])
    return invoice_id, False


def backfill_completed(conn):
    rows = conn.execute("""SELECT b.* FROM bookings b WHERE b.status='COMPLETED'
        AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.booking_id=b.id)
        AND NOT EXISTS (SELECT 1 FROM corporate_invoice_bookings l WHERE l.booking_id=b.id)
        ORDER BY b.pickup_datetime, b.id""").fetchall()
    for row in rows:
        from_booking(conn, dict(row), completed=True)
    return {"created": len(rows)}


def number(invoice_id):
    return f"GA-INV-{invoice_id:05d}"


def pounds(amount):
    return f"£{Decimal(amount) / 100:,.2f}"


def bank_lines(settings):
    labels = {"account_name": "Account name", "sort_code": "Sort code", "account_number": "Account number",
              "bic": "BIC", "iban": "IBAN"}
    return [f"{label}: {settings[key]}" for key, label in labels.items() if settings.get(key)]


def markup(invoice, *, printable=False, payment_details=None, card_link=""):
    rows = json.loads(invoice["items"])
    code = number(invoice["id"])
    line_rows = "".join(f"<tr><td>{escape(row['description'])}</td><td>{escape(row['quantity'])}</td>"
                        f"<td>{pounds(row['unit_pence'])}</td><td>{pounds(row['amount_pence'])}</td></tr>" for row in rows)
    discount = f"<tr><td colspan='3'>Discount</td><td>−{pounds(invoice['discount_pence'])}</td></tr>" if invoice["discount_pence"] else ""
    vat_label = f"VAT ({escape(invoice['vat_percent'])}%)" if invoice["vat_percent"] else "VAT"
    vat = f"<tr><td colspan='3'>{vat_label}</td><td>{pounds(invoice['vat_pence'])}</td></tr>" if invoice["vat_pence"] else ""
    banner = "<p><strong>Paid</strong></p>" if invoice["paid"] else ""
    dates = "<br>".join(escape(line) for line in invoice_dates(invoice))
    comments = escape(public_comments(invoice)).replace("\n", "<br>")
    print_bar = (
        '<div class="no-print" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:16px;padding:10px 14px;background:#f4f5f0;border:1px solid #d7ddd5;border-radius:10px;">'
        '<a href="/invoices.html" style="text-decoration:none;background:#18231d;color:#fff;padding:8px 14px;border-radius:8px;font-weight:600;">← Back to Invoices</a>'
        '<a href="/" style="text-decoration:none;background:#fff;color:#18231d;border:1px solid #18231d;padding:8px 14px;border-radius:8px;font-weight:600;">← Back to Dispatch</a>'
        '<button onclick="window.print()" style="margin-left:auto;background:#366052;color:#fff;border:0;padding:8px 14px;border-radius:8px;font-weight:600;cursor:pointer;">Print or Save PDF</button>'
        '</div>'
    ) if printable else ""
    print_button = '<button class="no-print" onclick="window.print()" style="margin-top:12px;background:#18231d;color:#fff;border:0;padding:10px 16px;border-radius:8px;font-weight:600;cursor:pointer;">Print or Save PDF</button>' if printable else ""
    address = escape(invoice["client_address"]).replace("\n", "<br>")
    payment_details = profile_settings(payment_details, invoice.get("payment_profile") or "primary")
    registration = escape(payment_details.get("vat_number") or os.environ.get("GA_VAT_REGISTRATION", "").strip())
    paid = invoice.get("paid_pence", invoice["total_pence"] if invoice["paid"] else 0)
    deductions = invoice.get("deducted_pence", 0)
    balance = invoice.get("balance_pence", max(0, invoice["total_pence"] - paid - deductions))
    ledger = f'<tr><td colspan="3">Paid</td><td>{pounds(paid)}</td></tr>'
    if deductions:
        ledger += f'<tr><td colspan="3">Deductions</td><td>{pounds(deductions)}</td></tr>'
    ledger += f'<tr style="font-weight:bold"><td colspan="3">Balance due</td><td>{pounds(balance)}</td></tr>'
    bank = bank_lines(payment_details) if balance else []
    bank_section = "<p><strong>Bank transfer</strong><br>" + "<br>".join(escape(line) for line in bank) + "</p>" if bank else ""
    payment_link = f'<p><a href="{escape(card_link, quote=True)}">Pay by card</a></p>' if balance and card_link else ""
    vat_number = f"<br>VAT registration {registration}" if invoice["vat_pence"] and registration else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Invoice {code}</title><style>
@media print {{ button, .no-print {{display:none !important}} body {{margin:0}} }}
td,th {{padding:9px 6px;text-align:right;border-bottom:1px solid #e2e7e2}} td:first-child, th:first-child {{text-align:left}}
</style></head><body style="font:15px Arial,sans-serif;color:#18231d;background:#fff">
<main style="max-width:680px;margin:24px auto;padding:0 16px">
{print_bar}
<div style="background:#18231d;padding:20px;color:#fff;border-radius:10px">
<img src="https://gachauffeurs.co.uk/assets/ga-logo.png" width="200" alt="GA Chauffeur Services">
<h1 style="font:36px Georgia;margin:15px 0 4px">Invoice</h1><p style="color:#e1c991;margin:0">{code}</p></div>
<p><strong>GA Chauffeur Services Limited</strong><br>1 Glebe Road, Stanmore, HA7 4EJ<br><a href="mailto:{ENQUIRIES_EMAIL}">{ENQUIRIES_EMAIL}</a>{vat_number}</p>
<p><strong>Bill to</strong><br>{escape(invoice['client_name'])}<br>{escape(invoice['client_email'])}<br>{address}</p>
<p>{dates}</p>{banner}
<table style="border-collapse:collapse;width:100%" cellspacing="0">
<thead><tr><th>Item</th><th>Qty</th><th>Rate</th><th>Amount</th></tr></thead>
<tbody>{line_rows}<tr><td colspan="3">Subtotal</td><td>{pounds(invoice['subtotal_pence'])}</td></tr>{discount}{vat}
<tr style="font-weight:bold"><td colspan="3">Total</td><td>{pounds(invoice['total_pence'])}</td></tr>{ledger}</tbody></table>
<p>{comments}</p>{bank_section}{payment_link}{print_button}</main></body></html>"""


def format_email_message(client_name, custom_body="", default_signature=""):
    plain = str(custom_body or "").strip()
    if not plain:
        name = (client_name or "Customer").strip()
        sig = str(default_signature or "").strip() or "Best regards,\nGA Chauffeur Services"
        plain = f"Dear {name},\n\nPlease find attached your invoice for chauffeur services.\n\n{sig}"
    paragraphs = [p.strip() for p in re.split(r"\r?\n\s*\r?\n", plain) if p.strip()]
    inner = "".join(
        '<p style="margin:0 0 14px;line-height:1.55;">' + escape(p).replace("\n", "<br>") + "</p>"
        for p in paragraphs
    )
    html_body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>GA Chauffeur Services Invoice</title></head>"
        '<body style="margin:0;padding:20px;background:#f7f7f5;color:#17211c;font:15px/1.55 Arial,Helvetica,sans-serif;">'
        '<div style="max-width:580px;margin:0 auto;background:#ffffff;border:1px solid #e2e4df;border-radius:6px;padding:24px;">'
        f"{inner}"
        "</div></body></html>"
    )
    return html_body, plain


def deliver(connection, invoice_id, sender, pdf_builder=None, card_url=None, *, resend=False, custom_subject="", custom_body=""):
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        if not row or row["archived_at"]:
            return False, "Restore the deleted invoice before emailing it."
        allowed = ("draft", "queued", "failed", "sending", "sent") if resend else ("draft", "queued", "failed", "sending")
        if row["delivery"] not in allowed:
            return False, "This invoice is already sent or requires review."
        if row["delivery"] == "sending":
            return False, "Delivery is in progress or needs checking."
        if row["booking_id"]:
            booking = conn.execute("SELECT status FROM bookings WHERE id=?", (row["booking_id"],)).fetchone()
            if not booking or booking["status"] != "COMPLETED":
                return False, "Complete the booking and review its final charges before sending."
        invoice = annotate(conn, row)
        settings = preferences(conn)
        if not EMAIL.fullmatch(invoice["client_email"]):
            conn.execute("UPDATE invoices SET delivery='failed' WHERE id=?", (invoice_id,))
            return False, "A valid client email address is required."
        code = number(invoice_id)
        effective_settings = profile_settings(settings, invoice.get("payment_profile") or "primary")
        link = effective_settings.get("card_link") or (card_url(invoice) if card_url else "")
        try:
            attachment = (code + ".pdf", pdf_builder(invoice, settings, link)) if pdf_builder else None
            body, plain = format_email_message(invoice["client_name"], custom_body, settings.get("email_signature", ""))
            subject = clean(custom_subject, "email subject", 200) if custom_subject else f"GA Chauffeurs invoice {code}"
        except Exception:
            return False, "The invoice PDF could not be prepared."
        conn.execute("UPDATE invoices SET delivery='sending' WHERE id=?", (invoice_id,))
    try:
        if attachment:
            sent, error = sender(invoice["client_email"], subject, body, plain,
                                 pdf_attachment=attachment)
        else:
            sent, error = sender(invoice["client_email"], subject, body, plain)
    except Exception:
        # A transport exception can occur after acceptance. Keep the claim so a retry cannot send twice.
        return False, "Delivery could not be confirmed. Check the mail provider before retrying."
    with connection() as conn:
        conn.execute("UPDATE invoices SET delivery=? WHERE id=?", ("sent" if sent or row["delivery"] == "sent" else "failed", invoice_id))
        try:
            conn.execute(
                """INSERT INTO sent_emails(category, reference, invoice_id, booking_id, recipient, subject, status, detail, sent_at)
                   VALUES ('INVOICE', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    code,
                    invoice_id,
                    row["booking_id"],
                    invoice["client_email"],
                    subject + (" (Resent)" if resend and "(Resent)" not in subject else ""),
                    "DELIVERED" if sent else "FAILED",
                    str(error or ("Delivered" if sent else "Delivery failed"))[:300],
                    datetime.now(ZoneInfo("Europe/London")).strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
        except Exception:
            pass
    return sent, "" if sent else "The invoice was saved, but email delivery failed."
