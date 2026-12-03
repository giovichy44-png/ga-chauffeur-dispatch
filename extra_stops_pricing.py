"""Automatic extra-stop detection and time/mileage surcharge calculation."""
import json
import math
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime

import journey_stops
from prepared_pricing import zone_quote


LONDON_POSTCODE_COORDS = {
    "NW11": (51.5724, -0.2007),
    "WC1": (51.5236, -0.1240),
    "WC1B": (51.5177, -0.1268),
    "WC2": (51.5119, -0.1230),
    "E16": (51.5053, 0.0553),
    "E14": (51.5054, -0.0235),
    "W1": (51.5142, -0.1494),
    "SW1": (51.4975, -0.1357),
    "SW3": (51.4900, -0.1680),
    "SW7": (51.4941, -0.1740),
    "NW1": (51.5313, -0.1425),
    "NW3": (51.5556, -0.1779),
    "NW8": (51.5326, -0.1725),
    "HA7": (51.6150, -0.3080),
    "TW6": (51.4700, -0.4543),
    "RH6": (51.1537, -0.1821),
    "LU2": (51.8747, -0.3683),
    "CM24": (51.8860, 0.2389),
}


def haversine_miles(lat1, lng1, lat2, lng2):
    try:
        lat1, lng1, lat2, lng2 = float(lat1), float(lng1), float(lat2), float(lng2)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (lat1, lng1, lat2, lng2)):
        return None
    r = 3958.8
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _approx_coords(address, maps_key=""):
    """Geocode an address via Google Maps if configured, else UK postcode/landmark lookup."""
    text = str(address or "").strip()
    if not text:
        return None
    if maps_key:
        try:
            pt = zone_quote.geocode(text, maps_key)
            if pt and "lat" in pt and "lng" in pt:
                return float(pt["lat"]), float(pt["lng"])
        except Exception:
            pass
    low = text.lower()
    if "london city airport" in low or "lcy" in low:
        return (51.5048, 0.0495)
    if "bloomsbury hotel" in low:
        return (51.5171, -0.1292)
    if "heathrow" in low or "lhr" in low:
        return (51.4700, -0.4543)
    if "gatwick" in low or "lgw" in low:
        return (51.1537, -0.1821)
    if "luton" in low or "ltn" in low:
        return (51.8747, -0.3683)
    if "stansted" in low or "stn" in low:
        return (51.8860, 0.2389)
    # Match UK outward postcode (e.g. NW11, WC1B, SW1X)
    m = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?)\b", text.upper())
    if m:
        outward = m.group(1)
        if outward in LONDON_POSTCODE_COORDS:
            return LONDON_POSTCODE_COORDS[outward]
        short = re.sub(r"[A-Z]$", "", outward)
        if short in LONDON_POSTCODE_COORDS:
            return LONDON_POSTCODE_COORDS[short]
    return None


def _reverse_geocode(lat, lng, maps_key=""):
    if maps_key:
        try:
            url = "https://maps.googleapis.com/maps/api/geocode/json?" + urllib.parse.urlencode(
                {"latlng": f"{lat:.6f},{lng:.6f}", "key": maps_key}
            )
            with urllib.request.urlopen(url, timeout=6) as resp:
                data = json.load(resp)
            if data.get("status") == "OK" and data.get("results"):
                return data["results"][0].get("formatted_address") or f"{lat:.5f}, {lng:.5f}"
        except Exception:
            pass
    return f"GPS Stop ({lat:.5f}, {lng:.5f})"


def _route_metrics(pickup, dropoff, stops=(), *, pickup_coords=None, dropoff_coords=None, maps_key=""):
    """Return (distance_miles, duration_minutes, source)."""
    if maps_key:
        try:
            r = zone_quote.driving_route(pickup, dropoff, maps_key, stops=stops)
            return float(r["distance_miles"]), float(r["duration_minutes"]), "google_routes"
        except Exception:
            pass
    pts = []
    p_pt = pickup_coords or _approx_coords(pickup, maps_key)
    d_pt = dropoff_coords or _approx_coords(dropoff, maps_key)
    if not p_pt or not d_pt:
        return None, None, "unavailable"
    pts.append(p_pt)
    for s in stops:
        s_pt = _approx_coords(s, maps_key)
        if s_pt:
            pts.append(s_pt)
    pts.append(d_pt)
    total_crow = 0.0
    for a, b in zip(pts, pts[1:]):
        seg = haversine_miles(a[0], a[1], b[0], b[1]) or 0.0
        total_crow += seg
    road_miles = round(total_crow * 1.32, 2)
    # London urban/suburban chauffeur average ~20 mph => 3.0 min/mile + 5 min per extra stop dwell
    road_minutes = round(road_miles * 2.85 + len(stops) * 5.0, 1)
    return road_miles, road_minutes, "estimated"


def _analyze_gps_track(breadcrumbs, pickup_coords, dropoff_coords, maps_key=""):
    """Compute actual GPS mileage, duration, and any unscheduled dwell stops."""
    if not breadcrumbs or len(breadcrumbs) < 2:
        return None
    on_trip = [
        b for b in breadcrumbs
        if str(b.get("status") or "").upper() in ("ON_BOARD", "NEXT_STOP", "DROPPED_OFF", "COMPLETED", "")
    ]
    pts = on_trip if len(on_trip) >= 2 else breadcrumbs
    total_miles = 0.0
    for a, b in zip(pts, pts[1:]):
        seg = haversine_miles(a["latitude"], a["longitude"], b["latitude"], b["longitude"]) or 0.0
        # Filter GPS jitter (< 5m) and impossible jumps (> 25 mi single hop)
        if 0.003 <= seg <= 25.0:
            total_miles += seg

    def _ts(val):
        try:
            return datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp()
        except Exception:
            return None

    t0 = _ts(pts[0].get("recorded_at"))
    t1 = _ts(pts[-1].get("recorded_at"))
    actual_minutes = round(max(0.0, (t1 - t0) / 60.0), 1) if (t0 is not None and t1 is not None) else round(total_miles * 2.85, 1)

    # Detect unscheduled dwell stops (> 2 min within 0.08 mi radius, > 0.35 mi from pickup & dropoff)
    detected_stops = []
    anchor = None
    anchor_t = None
    for pt in pts:
        t = _ts(pt.get("recorded_at"))
        if t is None:
            continue
        if anchor is None:
            anchor = pt
            anchor_t = t
            continue
        dist = haversine_miles(anchor["latitude"], anchor["longitude"], pt["latitude"], pt["longitude"]) or 0.0
        if dist <= 0.08:
            if (t - anchor_t) >= 120.0:
                p_dist = haversine_miles(anchor["latitude"], anchor["longitude"], pickup_coords[0], pickup_coords[1]) if pickup_coords else 99.0
                d_dist = haversine_miles(anchor["latitude"], anchor["longitude"], dropoff_coords[0], dropoff_coords[1]) if dropoff_coords else 99.0
                if (p_dist or 0) > 0.35 and (d_dist or 0) > 0.35:
                    if not any(
                        (haversine_miles(anchor["latitude"], anchor["longitude"], s["lat"], s["lng"]) or 0) < 0.25
                        for s in detected_stops
                    ):
                        detected_stops.append({
                            "lat": float(anchor["latitude"]),
                            "lng": float(anchor["longitude"]),
                            "address": _reverse_geocode(anchor["latitude"], anchor["longitude"], maps_key),
                            "dwell_minutes": round((t - anchor_t) / 60.0, 1),
                        })
        else:
            anchor = pt
            anchor_t = t

    return {
        "actual_miles": round(total_miles, 2),
        "actual_minutes": actual_minutes,
        "detected_stops": detected_stops,
    }


def evaluate_extra_stop_charge(booking, vehicle_cfg, breadcrumbs=None, maps_key=None):
    """
    Detect extra stop(s) — either explicit booking stops or GPS-detected deviations —
    and calculate the extra time & mileage surcharge using the current vehicle tariff.

    Returns a structured dict or None if no extra stop surcharge applies.
    """
    if maps_key is None:
        maps_key = os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip()

    service = str(booking.get("service_type") or "")
    if "hourly" in service.lower() or "open hours" in service.lower():
        return None

    pickup = str(booking.get("pickup_address") or "").strip()
    dropoff = str(booking.get("dropoff_address") or "").strip()
    if not pickup or not dropoff:
        return None

    stops = journey_stops.load(booking.get("stops"))
    p_coords = (
        (float(booking["pickup_lat"]), float(booking["pickup_lng"]))
        if booking.get("pickup_lat") and booking.get("pickup_lng")
        else _approx_coords(pickup, maps_key)
    )
    d_coords = (
        (float(booking["dropoff_lat"]), float(booking["dropoff_lng"]))
        if booking.get("dropoff_lat") and booking.get("dropoff_lng")
        else _approx_coords(dropoff, maps_key)
    )

    direct_miles, direct_minutes, route_src = _route_metrics(
        pickup, dropoff, (), pickup_coords=p_coords, dropoff_coords=d_coords, maps_key=maps_key
    )
    if direct_miles is None:
        direct_miles = float(booking.get("estimated_distance_mi") or 10.0)
        direct_minutes = float(booking.get("estimated_duration_min") or 30.0)

    gps_info = _analyze_gps_track(breadcrumbs or [], p_coords, d_coords, maps_key=maps_key)

    stop_addresses = list(stops)
    detection_mode = "BOOKED_STOPS" if stops else ""

    if stops:
        full_miles, full_minutes, full_src = _route_metrics(
            pickup, dropoff, stops, pickup_coords=p_coords, dropoff_coords=d_coords, maps_key=maps_key
        )
        if full_miles is None:
            full_miles = direct_miles
            full_minutes = direct_minutes
        # If real GPS track was recorded and longer than the route estimate, prefer actual GPS
        if gps_info and gps_info["actual_miles"] > full_miles:
            full_miles = gps_info["actual_miles"]
            full_minutes = max(full_minutes, gps_info["actual_minutes"])
            detection_mode = "STOPS_AND_GPS"
    elif gps_info:
        gps_extra_mi = gps_info["actual_miles"] - direct_miles
        gps_extra_min = gps_info["actual_minutes"] - direct_minutes
        has_gps_stop = bool(gps_info["detected_stops"]) or (gps_extra_mi >= 1.5 and gps_extra_min >= 8.0)
        if not has_gps_stop:
            return None
        full_miles = gps_info["actual_miles"]
        full_minutes = gps_info["actual_minutes"]
        stop_addresses = [s["address"] for s in gps_info["detected_stops"]] or [
            f"Unscheduled route deviation (+{gps_extra_mi:.1f} mi)"
        ]
        detection_mode = "GPS_DETECTED"
    else:
        return None

    extra_miles = round(max(0.0, full_miles - direct_miles), 2)
    extra_minutes = round(max(0.0, full_minutes - direct_minutes), 1)
    if not stops and extra_miles < 1.0 and extra_minutes < 5.0:
        return None

    hourly_rate = float(vehicle_cfg.get("hourly_rate", 85.0))
    excess_mile_rate = float(vehicle_cfg.get("excess_mile_rate", 3.0))

    extra_hours = extra_minutes / 60.0
    time_charge = round(extra_hours * hourly_rate, 2)
    included_extra_miles = round(extra_hours * 10.0, 2)
    excess_extra_miles = round(max(0.0, extra_miles - included_extra_miles), 2)
    mileage_charge = round(excess_extra_miles * excess_mile_rate, 2)
    extra_charge_net = round(time_charge + mileage_charge, 2)
    # Minimum £15 extra stop fee when an explicit additional stop was added
    if stops and extra_charge_net < 15.0:
        extra_charge_net = 15.0

    has_vat = bool(float(booking.get("vat_amount") or 0) > 0 or float(booking.get("fare_amount") or 0) == 0)
    base_fare = float(booking.get("fare_amount") or 0.0)
    parking_fee = float(booking.get("parking_fee") or 0.0)
    dropoff_fee = float(booking.get("dropoff_fee") or 0.0)
    waiting_fee = float(booking.get("waiting_fee") or 0.0)
    congestion_charge = float(booking.get("congestion_charge") or 0.0)

    new_taxable = base_fare + parking_fee + dropoff_fee + waiting_fee + extra_charge_net
    new_vat = round(new_taxable * 0.20, 2) if has_vat else 0.0
    extra_vat = round(extra_charge_net * 0.20, 2) if has_vat else 0.0
    proposed_total = round(new_taxable + new_vat + congestion_charge, 2)

    return {
        "status": "PENDING_APPROVAL",
        "detection_mode": detection_mode,
        "stops": stop_addresses,
        "direct_miles": round(direct_miles, 2),
        "direct_minutes": round(direct_minutes, 1),
        "total_miles": round(full_miles, 2),
        "total_minutes": round(full_minutes, 1),
        "extra_miles": extra_miles,
        "extra_minutes": extra_minutes,
        "hourly_rate": hourly_rate,
        "excess_mile_rate": excess_mile_rate,
        "included_extra_miles": included_extra_miles,
        "excess_extra_miles": excess_extra_miles,
        "time_charge": time_charge,
        "mileage_charge": mileage_charge,
        "extra_charge_net": extra_charge_net,
        "extra_vat": extra_vat,
        "extra_charge_gross": round(extra_charge_net + extra_vat, 2),
        "base_fare": round(base_fare, 2),
        "current_total": round(float(booking.get("total_fare") or 0.0), 2),
        "proposed_total": proposed_total,
        "route_source": route_src,
    }
