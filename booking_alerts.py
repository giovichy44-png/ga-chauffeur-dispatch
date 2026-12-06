"""Persistent, independently acknowledged Dispatch and chauffeur alerts."""
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo
import re

import db

DISPATCH_ACTIONS = ("BOOKING_CREATED", "BOOKING_ENQUIRY", "ALLOCATION_DUE", "EXTRA_STOP_DETECTED", "CUSTOMER_AMENDED_BOOKING", "AMENDMENT_REQUESTED_2H", "CUSTOMER_AMENDMENT_APPROVED", "DISPATCH_AMENDED_BOOKING", "DRIVER_CANNOT_MAKE_AMENDMENT")
DRIVER_ACTIONS = ("CHAUFFEUR_ALLOCATED", "CHAUFFEUR_REMOVED", "CUSTOMER_AMENDED_BOOKING", "DISPATCH_AMENDED_BOOKING", "CUSTOMER_AMENDMENT_APPROVED", "AMENDMENT_REQUESTED_2H")

_CORP_NOTE_RE = re.compile(r"\s*Added\s+\S+@\S+\s+as\s+Corporate\s+Account\s*\([^)]*\)\.?", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def sanitize_driver_details(text):
    """Remove customer email addresses and corporate account notices before showing updates to chauffeurs."""
    cleaned = str(text or "")
    cleaned = _CORP_NOTE_RE.sub("", cleaned)
    cleaned = _EMAIL_RE.sub("", cleaned)
    cleaned = re.sub(r"\bcontact email,?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r",\s*\.", ".", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def describe_driver_changes(previous, changes):
    """Build a clear, driver-facing summary of journey-only changes (returns '' if only admin/billing/email flags changed)."""
    parts = []

    def norm(val):
        return str(val or "").strip()

    old_dt, new_dt = norm(previous.get("pickup_datetime")), norm(changes.get("pickup_datetime", previous.get("pickup_datetime")))
    if "pickup_datetime" in changes and old_dt != new_dt:
        old_short = old_dt[11:16] if old_dt[:10] == new_dt[:10] and len(old_dt) >= 16 else old_dt
        new_short = new_dt[11:16] if old_dt[:10] == new_dt[:10] and len(new_dt) >= 16 else new_dt
        parts.append(f"Pickup time changed: {old_short} → {new_short}")

    old_pu, new_pu = norm(previous.get("pickup_address")), norm(changes.get("pickup_address", previous.get("pickup_address")))
    if "pickup_address" in changes and old_pu != new_pu:
        parts.append(f"Pickup changed to {new_pu}")

    old_do, new_do = norm(previous.get("dropoff_address")), norm(changes.get("dropoff_address", previous.get("dropoff_address")))
    if "dropoff_address" in changes and old_do != new_do:
        parts.append(f"Drop-off changed to {new_do}")

    if "stops" in changes and norm(previous.get("stops") or "[]") != norm(changes.get("stops") or "[]"):
        parts.append("Extra stop(s) updated")

    if "vehicle_class" in changes and norm(previous.get("vehicle_class")) != norm(changes.get("vehicle_class")):
        veh_labels = {
            "mercedes_s_class": "Mercedes-Benz S-Class",
            "mercedes_v_class": "Mercedes-Benz V-Class",
            "range_rover_autobiography": "Range Rover Autobiography LWB",
        }
        vnew = norm(changes.get("vehicle_class"))
        parts.append(f"Vehicle changed to {veh_labels.get(vnew, vnew.replace('_', ' ').title())}")

    if "passenger_count" in changes and int(previous.get("passenger_count") or 1) != int(changes.get("passenger_count") or 1):
        parts.append(f"Passengers: {int(previous.get('passenger_count') or 1)} → {int(changes.get('passenger_count') or 1)}")

    lug_changed = any(
        k in changes and int(previous.get(k) or 0) != int(changes.get(k) or 0)
        for k in ("large_cases", "medium_cases", "hand_luggage")
    )
    if lug_changed:
        lg = int(changes.get("large_cases", previous.get("large_cases") or 0) or 0)
        md = int(changes.get("medium_cases", previous.get("medium_cases") or 0) or 0)
        hd = int(changes.get("hand_luggage", previous.get("hand_luggage") or 0) or 0)
        parts.append(f"Luggage updated ({lg} large, {md} medium, {hd} hand)")

    if "flight_number" in changes and norm(previous.get("flight_number")) != norm(changes.get("flight_number")):
        fn = norm(changes.get("flight_number"))
        parts.append(f"Flight: {fn}" if fn else "Flight number removed")

    if "customer_name" in changes and norm(previous.get("customer_name")) != norm(changes.get("customer_name")):
        parts.append(f"Passenger name: {norm(changes.get('customer_name'))}")

    if "customer_phone" in changes and norm(previous.get("customer_phone")) != norm(changes.get("customer_phone")):
        parts.append("Passenger phone updated")

    if "special_requests" in changes and norm(previous.get("special_requests")) != norm(changes.get("special_requests")):
        parts.append("Journey notes updated")

    return " · ".join(parts)


def pending(conn, chauffeur_id=None):
    scope = f"driver:{chauffeur_id}" if chauffeur_id else "dispatch"
    actions = DRIVER_ACTIONS if chauffeur_id else DISPATCH_ACTIONS
    placeholders = ",".join("?" for _ in actions)
    where_driver = """AND ((a.action = 'CHAUFFEUR_REMOVED' AND a.chauffeur_id = ?)
        OR (a.action <> 'CHAUFFEUR_REMOVED' AND b.chauffeur_id = ? AND a.chauffeur_id = ?))""" if chauffeur_id else ""
    params = (*actions, *((chauffeur_id,) * 3 if chauffeur_id else ()), scope)
    bookings = conn.execute(f"""
        WITH latest AS (
            SELECT b.confirmation_code, b.customer_name, b.pickup_datetime, b.pickup_address, b.dropoff_address, MAX(a.id) AS alert_id
            FROM action_logs a JOIN bookings b ON a.booking_id = b.id
            WHERE a.action IN ({placeholders}) AND b.status NOT IN ('COMPLETED', 'CANCELLED', 'DELETED')
              AND (a.action <> 'ALLOCATION_DUE' OR
                (b.chauffeur_id IS NULL AND instr(a.details,b.pickup_datetime)>0))
              AND (a.action <> 'CHAUFFEUR_LATE' OR
                (a.chauffeur_id=b.chauffeur_id AND instr(a.details,b.pickup_datetime)>0
                 AND b.status IN ('PENDING','CONFIRMED','ASSIGNED','ACCEPTED','EN_ROUTE')))
              {where_driver}
            GROUP BY b.id
        )
        SELECT 'booking:' || alert_id AS key, action_logs.booking_id, latest.confirmation_code,
               latest.customer_name, latest.pickup_datetime, latest.pickup_address, latest.dropoff_address,
               'Booking update' AS label, action_logs.action, action_logs.details
        FROM latest JOIN action_logs ON action_logs.id = latest.alert_id
        WHERE NOT EXISTS (
            SELECT 1 FROM alert_receipts r WHERE r.scope = ? AND r.alert_key = 'booking:' || latest.alert_id
        )
    """, params).fetchall()
    output = []
    for row in bookings:
        item = dict(row)
        if chauffeur_id:
            item["details"] = sanitize_driver_details(item.get("details"))
        output.append(item)
    if chauffeur_id:
        messages = conn.execute("""
            SELECT 'message:' || m.id AS key, b.confirmation_code, 'Message from Dispatch' AS label
            FROM driver_messages m LEFT JOIN bookings b ON b.id = m.booking_id
            WHERE m.chauffeur_id = ? AND m.sender_role = 'DISPATCH'
              AND COALESCE(m.deleted_by_driver, 0) = 0
              AND NOT EXISTS (
                  SELECT 1 FROM alert_receipts r WHERE r.scope = ? AND r.alert_key = 'message:' || m.id
              )
        """, (chauffeur_id, scope)).fetchall()
        output.extend(dict(row) for row in messages)
    output.sort(key=lambda alert: int(alert["key"].split(":")[1]), reverse=True)
    return output


def acknowledge(keys, *, token=None):
    if not isinstance(keys, list) or len(keys) > 500 or any(
        not isinstance(key, str) or re.fullmatch(r"(booking|message):[0-9]{1,18}", key) is None
        for key in keys
    ):
        return {"error": "Invalid alert selection."}, 400
    with closing(db.get_connection()) as conn, conn:
        chauffeur_id = None
        if token is not None:
            if not token:
                return {"error": "Driver sign-in required."}, 401
            chauffeur = conn.execute("SELECT id FROM chauffeurs WHERE driver_token = ?", (token,)).fetchone()
            if not chauffeur:
                return {"error": "Driver sign-in required."}, 401
            chauffeur_id = chauffeur["id"]
        scope = f"driver:{chauffeur_id}" if chauffeur_id else "dispatch"
        allowed = {alert["key"] for alert in pending(conn, chauffeur_id)}
        conn.executemany("INSERT OR IGNORE INTO alert_receipts (scope, alert_key) VALUES (?, ?)",
                         ((scope, key) for key in keys if key in allowed))
    return {"success": True}, 200


def describe_changes(previous, changes):
    labels = {
        "customer_name": "customer name", "customer_phone": "contact phone", "customer_email": "contact email",
        "pickup_datetime": "pickup time", "pickup_address": "pickup address",
        "dropoff_address": "destination", "stops": "stops", "flight_number": "flight number",
        "vehicle_class": "vehicle", "passenger_count": "passenger count",
        "large_cases": "luggage", "medium_cases": "luggage", "hand_luggage": "luggage",
        "special_requests": "special requests", "total_fare": "fare",
    }
    modified = dict.fromkeys(labels[key] for key, value in changes.items()
                             if key in labels and (previous.get(key) or "") != (value or ""))
    return "Updated " + ", ".join(modified) + "." if modified else "Booking details saved."


def pickup_alerts(now, eta_minutes):
    """Report a reminder once per pickup time and time window, using only recent real GPS for ETA."""
    candidates = []
    with closing(db.get_connection()) as conn:
        for row in conn.execute("""
            SELECT b.id,b.confirmation_code,b.pickup_datetime,b.allocation_notice_hours,b.chauffeur_id,
                   b.status,b.pickup_lat,b.pickup_lng,l.latitude,l.longitude,l.updated_at AS gps_at,
                   EXISTS(SELECT 1 FROM action_logs a WHERE a.booking_id=b.id AND a.chauffeur_id=b.chauffeur_id
                          AND a.action='CHAUFFEUR_LATE' AND instr(a.details,b.pickup_datetime)>0) AS already_late
            FROM bookings b LEFT JOIN chauffeur_live_locations l ON l.chauffeur_id=b.chauffeur_id
            WHERE b.status IN ('PENDING','CONFIRMED','ASSIGNED','ACCEPTED','EN_ROUTE')
        """).fetchall():
            try:
                pickup = datetime.fromisoformat(row["pickup_datetime"])
                if pickup.tzinfo is None:
                    pickup = pickup.replace(tzinfo=ZoneInfo("Europe/London"))
            except (TypeError, ValueError):
                continue
            minutes = (pickup.timestamp() - now.timestamp()) / 60
            if not row["chauffeur_id"]:
                hours = row["allocation_notice_hours"]
                if -120 < minutes <= hours * 60:
                    candidates.append((row, "ALLOCATION_DUE", f"Still unallocated · pickup {row['pickup_datetime']} · {hours}-hour reminder"))
    alerts = []
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        for row, action, text in candidates:
            current = conn.execute("SELECT status,chauffeur_id,pickup_datetime,allocation_notice_hours FROM bookings WHERE id=?",
                                   (row["id"],)).fetchone()
            if not current or any(current[field] != row[field] for field in current.keys()):
                continue
            if conn.execute("""SELECT 1 FROM action_logs WHERE booking_id=? AND action=? AND details LIKE ?
                AND COALESCE(chauffeur_id,'')=COALESCE(?,'')""",
                (row["id"], action, f"%{row['pickup_datetime']}%", row["chauffeur_id"])).fetchone():
                continue
            conn.execute("""INSERT INTO action_logs(booking_id,chauffeur_id,action,actor,details,timestamp)
                            VALUES (?,?,?,'Dispatch alerts',?,?)""",
                         (row["id"], row["chauffeur_id"], action, text, now.isoformat()))
            alerts.append((row["confirmation_code"], text))
    return alerts
