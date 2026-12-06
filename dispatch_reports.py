"""Admin financial reports, VAT/Non-VAT logs, PDF export, and Job GPS/Audit details."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from io import BytesIO
from html import escape
import json
import math
import os
import re
import ssl
import urllib.parse
import urllib.request

from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from booking_pdf import ASSETS, GOLD, INK, PAPER
import dispatch_invoices
import journey_stops
import extra_stops_pricing


def _period_bounds(period, year=None, quarter=None, month=None, half=None):
    today = dispatch_invoices.today()
    y = int(year or today.year)
    p = (period or "month").lower()
    if p == "month":
        m = int(month or today.month)
        start = f"{y:04d}-{m:02d}-01"
        end_m = m + 1
        end_y = y + (1 if end_m > 12 else 0)
        end_m = 1 if end_m > 12 else end_m
        end = f"{end_y:04d}-{end_m:02d}-01"
        label = date(y, m, 1).strftime("%B %Y")
    elif p == "quarter":
        q = int(quarter or ((today.month - 1) // 3 + 1))
        start_m = (q - 1) * 3 + 1
        start = f"{y:04d}-{start_m:02d}-01"
        end_m = start_m + 3
        end_y = y + (1 if end_m > 12 else 0)
        end_m = end_m - 12 if end_m > 12 else end_m
        end = f"{end_y:04d}-{end_m:02d}-01"
        label = f"Q{q} {y}"
    elif p == "half_year":
        h = int(half or (1 if today.month <= 6 else 2))
        if h == 1:
            start, end, label = f"{y:04d}-01-01", f"{y:04d}-07-01", f"H1 (Jan–Jun) {y}"
        else:
            start, end, label = f"{y:04d}-07-01", f"{y + 1:04d}-01-01", f"H2 (Jul–Dec) {y}"
    elif p == "year":
        start, end, label = f"{y:04d}-01-01", f"{y + 1:04d}-01-01", f"Full Year {y}"
    else:
        start, end, label = "", "", "All History"
    return start, end, label


def build_financial_report(conn, period="month", year=None, quarter=None, month=None, half=None):
    start, end, period_label = _period_bounds(period, year=year, quarter=quarter, month=month, half=half)

    inv_rows = conn.execute(
        """SELECT i.*, b.confirmation_code AS booking_reference
           FROM invoices i
           LEFT JOIN bookings b ON b.id = i.booking_id
           WHERE i.archived_at IS NULL
           ORDER BY i.issued DESC, i.id DESC"""
    ).fetchall()
    all_invoices = [dispatch_invoices.annotate(conn, r) for r in inv_rows]

    if start and end:
        invoices = [inv for inv in all_invoices if start <= (inv.get("issued") or "")[:10] < end]
    else:
        invoices = all_invoices

    booking_rows = conn.execute(
        """SELECT id, confirmation_code, customer_name, customer_email, vehicle_class,
                  pickup_datetime, total_fare, vat_amount, fare_amount, status, payment_status
           FROM bookings
           WHERE status NOT IN ('DELETED', 'CANCELLED')
           ORDER BY pickup_datetime DESC"""
    ).fetchall()
    all_bookings = [dict(r) for r in booking_rows]
    if start and end:
        bookings = [b for b in all_bookings if start <= (b.get("pickup_datetime") or "")[:10] < end]
    else:
        bookings = all_bookings

    # Map booking counts per invoice/client
    group_counts = {}
    for r in conn.execute("SELECT invoice_id, COUNT(*) AS cnt FROM corporate_invoice_bookings GROUP BY invoice_id").fetchall():
        group_counts[r["invoice_id"]] = r["cnt"]

    vat_invoices = []
    non_vat_invoices = []
    monthly = defaultdict(lambda: {
        "month": "", "invoices_count": 0, "jobs_count": 0,
        "vat_invoices_count": 0, "non_vat_invoices_count": 0,
        "subtotal_pence": 0, "vat_pence": 0, "total_pence": 0, "paid_pence": 0, "balance_pence": 0,
        "vat_total_pence": 0, "non_vat_total_pence": 0,
    })
    per_client = defaultdict(lambda: {
        "client_name": "", "client_email": "", "jobs_count": 0, "invoices_count": 0,
        "subtotal_pence": 0, "vat_pence": 0, "total_pence": 0, "paid_pence": 0, "balance_pence": 0,
    })

    for inv in invoices:
        has_vat = int(inv.get("vat_pence") or 0) > 0
        entry = {
            "id": inv["id"],
            "number": dispatch_invoices.number(inv["id"]),
            "issued": inv["issued"],
            "due": inv["due"],
            "client_name": inv["client_name"],
            "client_email": inv["client_email"],
            "delivery": inv["delivery"],
            "paid": bool(inv["paid"]),
            "subtotal_pence": inv["subtotal_pence"],
            "vat_pence": inv["vat_pence"],
            "vat_percent": inv["vat_percent"],
            "total_pence": inv["total_pence"],
            "paid_pence": inv["paid_pence"],
            "balance_pence": inv["balance_pence"],
            "jobs_count": group_counts.get(inv["id"], 1 if inv.get("booking_id") else len(json.loads(inv["items"] or "[]"))),
        }
        if has_vat:
            vat_invoices.append(entry)
        else:
            non_vat_invoices.append(entry)

        ym = (inv.get("issued") or "Unknown")[:7]
        m = monthly[ym]
        m["month"] = ym
        m["invoices_count"] += 1
        m["subtotal_pence"] += inv["subtotal_pence"]
        m["vat_pence"] += inv["vat_pence"]
        m["total_pence"] += inv["total_pence"]
        m["paid_pence"] += inv["paid_pence"]
        m["balance_pence"] += inv["balance_pence"]
        if has_vat:
            m["vat_invoices_count"] += 1
            m["vat_total_pence"] += inv["total_pence"]
        else:
            m["non_vat_invoices_count"] += 1
            m["non_vat_total_pence"] += inv["total_pence"]

        ckey = (inv.get("client_email") or inv.get("client_name") or "Unknown").strip().lower()
        c = per_client[ckey]
        if not c["client_name"]:
            c["client_name"] = inv["client_name"] or inv["client_email"] or "Unknown"
            c["client_email"] = inv["client_email"] or ""
        c["invoices_count"] += 1
        c["subtotal_pence"] += inv["subtotal_pence"]
        c["vat_pence"] += inv["vat_pence"]
        c["total_pence"] += inv["total_pence"]
        c["paid_pence"] += inv["paid_pence"]
        c["balance_pence"] += inv["balance_pence"]

    # Add actual booking counts per month and per client
    for b in bookings:
        ym = (b.get("pickup_datetime") or "Unknown")[:7]
        if ym in monthly or not invoices:
            monthly[ym]["month"] = ym
        monthly[ym]["jobs_count"] += 1
        ckey = (b.get("customer_email") or b.get("customer_name") or "Unknown").strip().lower()
        c = per_client[ckey]
        if not c["client_name"]:
            c["client_name"] = b.get("customer_name") or b.get("customer_email") or "Unknown"
            c["client_email"] = b.get("customer_email") or ""
        c["jobs_count"] += 1

    years = sorted({
        int((inv.get("issued") or "")[:4])
        for inv in all_invoices if (inv.get("issued") or "")[:4].isdigit()
    } | {dispatch_invoices.today().year}, reverse=True)

    summary = {
        "period": period,
        "period_label": period_label,
        "total_jobs": len(bookings),
        "total_invoices": len(invoices),
        "vat_invoices_count": len(vat_invoices),
        "non_vat_invoices_count": len(non_vat_invoices),
        "subtotal_pence": sum(i["subtotal_pence"] for i in invoices),
        "vat_pence": sum(i["vat_pence"] for i in invoices),
        "total_pence": sum(i["total_pence"] for i in invoices),
        "paid_pence": sum(i["paid_pence"] for i in invoices),
        "balance_pence": sum(i["balance_pence"] for i in invoices),
        "vat_total_pence": sum(i["total_pence"] for i in vat_invoices),
        "non_vat_total_pence": sum(i["total_pence"] for i in non_vat_invoices),
    }

    return {
        "summary": summary,
        "years": years,
        "monthly": sorted(monthly.values(), key=lambda r: r["month"], reverse=True),
        "per_client": sorted(per_client.values(), key=lambda r: (r["total_pence"], r["jobs_count"]), reverse=True),
        "vat_invoices": vat_invoices,
        "non_vat_invoices": non_vat_invoices,
    }


def build_report_pdf(report):
    buf = BytesIO()
    summary = report["summary"]
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=32, bottomMargin=32,
        title=f"GA Chauffeur Services Financial Report · {summary['period_label']}"
    )

    def p(text, size=9, colour=INK, font="Helvetica", right=False):
        style = ParagraphStyle("rep", fontName=font, fontSize=size, leading=size * 1.35,
                               textColor=colour, alignment=2 if right else 0)
        return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), style)

    def tbl(rows, widths, background=None, header=False):
        t = Table(rows, colWidths=widths, hAlign="LEFT", repeatRows=1 if header else 0)
        styles = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]
        if background:
            styles.append(("BACKGROUND", (0, 0), (-1, -1), background))
        if header:
            styles += [
                ("BACKGROUND", (0, 0), (-1, 0), PAPER),
                ("LINEBELOW", (0, 0), (-1, -1), 0.35, colors.HexColor("#daddd6")),
            ]
        t.setStyle(TableStyle(styles))
        return t

    w = doc.width
    logo = Image(str(ASSETS / "ga-logo.png"), width=148, height=44)
    logo.hAlign = "LEFT"
    banner = tbl(
        [[logo, [p("Financial Report", 22, colors.white, "Times-Roman", True),
                 p(summary["period_label"], 10, GOLD, right=True),
                 p(f"Generated {dispatch_invoices.today().strftime('%d/%m/%Y')}", 8, colors.HexColor("#cfd6d1"), right=True)]]],
        [w * 0.45, w * 0.55], INK,
    )

    kpi_rows = [
        [p("Total Jobs", 8, font="Helvetica-Bold"), p("Total Invoices", 8, font="Helvetica-Bold"),
         p("Gross Billed", 8, font="Helvetica-Bold", right=True), p("VAT Total", 8, font="Helvetica-Bold", right=True),
         p("Paid", 8, font="Helvetica-Bold", right=True), p("Outstanding", 8, font="Helvetica-Bold", right=True)],
        [p(summary["total_jobs"], 11, font="Helvetica-Bold"), p(summary["total_invoices"], 11, font="Helvetica-Bold"),
         p(dispatch_invoices.pounds(summary["total_pence"]), 11, font="Helvetica-Bold", right=True),
         p(dispatch_invoices.pounds(summary["vat_pence"]), 11, font="Helvetica-Bold", right=True),
         p(dispatch_invoices.pounds(summary["paid_pence"]), 11, font="Helvetica-Bold", right=True),
         p(dispatch_invoices.pounds(summary["balance_pence"]), 11, font="Helvetica-Bold", right=True)],
    ]

    content = [banner, Spacer(1, 14), tbl(kpi_rows, [w * 0.14, w * 0.14, w * 0.18, w * 0.18, w * 0.18, w * 0.18], PAPER)]

    if report["monthly"]:
        m_rows = [[p("Month", font="Helvetica-Bold"), p("Jobs", font="Helvetica-Bold", right=True),
                   p("Invoices", font="Helvetica-Bold", right=True), p("With VAT", font="Helvetica-Bold", right=True),
                   p("Without VAT", font="Helvetica-Bold", right=True), p("Total", font="Helvetica-Bold", right=True),
                   p("Paid", font="Helvetica-Bold", right=True)]]
        for m in report["monthly"]:
            m_rows.append([
                p(m["month"]), p(m["jobs_count"], right=True), p(m["invoices_count"], right=True),
                p(dispatch_invoices.pounds(m["vat_total_pence"]), right=True),
                p(dispatch_invoices.pounds(m["non_vat_total_pence"]), right=True),
                p(dispatch_invoices.pounds(m["total_pence"]), right=True),
                p(dispatch_invoices.pounds(m["paid_pence"]), right=True),
            ])
        content += [Spacer(1, 14), p("MONTHLY BREAKDOWN", 9, font="Helvetica-Bold"), Spacer(1, 4),
                    tbl(m_rows, [w * 0.15, w * 0.10, w * 0.11, w * 0.16, w * 0.16, w * 0.16, w * 0.16], header=True)]

    if report["per_client"]:
        c_rows = [[p("Client", font="Helvetica-Bold"), p("Jobs", font="Helvetica-Bold", right=True),
                   p("Invoices", font="Helvetica-Bold", right=True), p("Net", font="Helvetica-Bold", right=True),
                   p("VAT", font="Helvetica-Bold", right=True), p("Total", font="Helvetica-Bold", right=True),
                   p("Balance", font="Helvetica-Bold", right=True)]]
        for c in report["per_client"][:40]:
            c_rows.append([
                p(f"{c['client_name']}\n{c['client_email']}" if c["client_email"] else c["client_name"], 8),
                p(c["jobs_count"], right=True), p(c["invoices_count"], right=True),
                p(dispatch_invoices.pounds(c["subtotal_pence"]), right=True),
                p(dispatch_invoices.pounds(c["vat_pence"]), right=True),
                p(dispatch_invoices.pounds(c["total_pence"]), right=True),
                p(dispatch_invoices.pounds(c["balance_pence"]), right=True),
            ])
        content += [Spacer(1, 14), p("PER-CLIENT BREAKDOWN", 9, font="Helvetica-Bold"), Spacer(1, 4),
                    tbl(c_rows, [w * 0.30, w * 0.08, w * 0.10, w * 0.13, w * 0.13, w * 0.13, w * 0.13], header=True)]

    for title, items in (
        (f"INVOICES WITH VAT ({len(report['vat_invoices'])})", report["vat_invoices"]),
        (f"INVOICES WITHOUT VAT ({len(report['non_vat_invoices'])})", report["non_vat_invoices"]),
    ):
        if not items:
            continue
        i_rows = [[p("Invoice", font="Helvetica-Bold"), p("Issued", font="Helvetica-Bold"),
                   p("Client", font="Helvetica-Bold"), p("Status", font="Helvetica-Bold"),
                   p("VAT", font="Helvetica-Bold", right=True), p("Total", font="Helvetica-Bold", right=True)]]
        for inv in items[:60]:
            st = "Paid" if inv["paid"] else inv["delivery"].title()
            i_rows.append([
                p(inv["number"]), p(dispatch_invoices.uk_date(inv["issued"])),
                p(inv["client_name"], 8), p(st),
                p(dispatch_invoices.pounds(inv["vat_pence"]), right=True),
                p(dispatch_invoices.pounds(inv["total_pence"]), right=True),
            ])
        content += [Spacer(1, 14), p(title, 9, font="Helvetica-Bold"), Spacer(1, 4),
                    tbl(i_rows, [w * 0.17, w * 0.13, w * 0.30, w * 0.12, w * 0.14, w * 0.14], header=True)]

    doc.build(content)
    return buf.getvalue()


def search_jobs_report(conn, query=""):
    q = (query or "").strip().lower()
    rows = conn.execute(
        """SELECT b.*, c.name AS chauffeur_name, c.call_sign AS chauffeur_call_sign,
                  COALESCE(i.id, cib.invoice_id) AS invoice_id,
                  (SELECT COUNT(*) FROM action_logs a WHERE a.booking_id = b.id) AS actions_count,
                  (SELECT ca.company_name FROM corporate_accounts ca
                   WHERE lower(ca.email) = lower(b.customer_email) AND ca.active = 1 LIMIT 1) AS corporate_company
           FROM bookings b
           LEFT JOIN chauffeurs c ON c.id = b.chauffeur_id
           LEFT JOIN invoices i ON i.booking_id = b.id
           LEFT JOIN corporate_invoice_bookings cib ON cib.booking_id = b.id
           ORDER BY b.pickup_datetime DESC, b.id DESC
           LIMIT 400"""
    ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        if q:
            hay = " ".join(str(item.get(k) or "") for k in (
                "confirmation_code", "customer_name", "customer_email", "customer_phone",
                "pickup_datetime", "pickup_address", "dropoff_address", "vehicle_class",
                "chauffeur_name", "chauffeur_call_sign", "corporate_company", "status",
            )).lower()
            if q not in hay:
                continue
        result.append(item)
    return result


_ROUTE_CACHE = {}
_REV_GEO_CACHE = {}
_GEO_CACHE = {}
_GPS_IN_TEXT_RE = re.compile(
    r"(?:First GPS fix after departure|GPS)\s*:\s*(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)",
    re.IGNORECASE,
)


def _geocode_address_cached(address, server_key=""):
    text = str(address or "").strip()
    if not text or text.lower() == "as directed":
        return None
    cache_key = (text.lower(), bool(server_key))
    if cache_key in _GEO_CACHE:
        return _GEO_CACHE[cache_key]
    pt = extra_stops_pricing._approx_coords(text, server_key)
    if len(_GEO_CACHE) > 400:
        _GEO_CACHE.clear()
    _GEO_CACHE[cache_key] = pt
    return pt


def _ssl_ctx():
    if os.path.exists("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def _parse_iso_dt(value):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(raw[:19], fmt)
            except ValueError:
                continue
    return None


def _fmt_duration(minutes):
    if minutes is None:
        return "—"
    total = max(0, int(round(float(minutes))))
    hrs, mins = divmod(total, 60)
    if hrs and mins:
        return f"{hrs} hr {mins} min" if hrs == 1 else f"{hrs} hrs {mins} mins"
    if hrs:
        return f"{hrs} hr" if hrs == 1 else f"{hrs} hrs"
    return f"{mins} min" if mins == 1 else f"{mins} mins"


def _fmt_hhmm(value):
    dt = _parse_iso_dt(value)
    if not dt:
        return ""
    return dt.strftime("%H:%M")


def _reverse_geocode_cached(lat, lng, server_key=""):
    key = (round(float(lat), 4), round(float(lng), 4))
    if key in _REV_GEO_CACHE:
        return _REV_GEO_CACHE[key]
    label = f"{float(lat):.5f}, {float(lng):.5f}"
    if server_key:
        try:
            url = "https://maps.googleapis.com/maps/api/geocode/json?" + urllib.parse.urlencode(
                {"latlng": f"{lat:.6f},{lng:.6f}", "key": server_key}
            )
            req = urllib.request.Request(url, headers={"User-Agent": "GAChauffeurs-Dispatch/1.0"})
            with urllib.request.urlopen(req, timeout=6, context=_ssl_ctx()) as resp:
                data = json.load(resp)
            if data.get("status") == "OK" and data.get("results"):
                label = data["results"][0].get("formatted_address") or label
        except Exception:
            pass
    _REV_GEO_CACHE[key] = label
    return label


def _compute_road_route(points, server_key=""):
    """Compute a driving road polyline, distance (mi), duration (min), and main road name via Google Routes API v2."""
    if not points or len(points) < 2:
        return None
    cache_key = tuple((round(float(p[0]), 4), round(float(p[1]), 4)) for p in points)
    if cache_key in _ROUTE_CACHE:
        return _ROUTE_CACHE[cache_key]

    result = None
    if server_key:
        try:
            def wp(pt):
                return {"location": {"latLng": {"latitude": float(pt[0]), "longitude": float(pt[1])}}}

            body = {
                "origin": wp(points[0]),
                "destination": wp(points[-1]),
                "travelMode": "DRIVE",
                "routingPreference": "TRAFFIC_UNAWARE",
                "polylineEncoding": "GEO_JSON_LINESTRING",
            }
            if len(points) > 2:
                body["intermediates"] = [wp(p) for p in points[1:-1][:20]]
            req = urllib.request.Request(
                "https://routes.googleapis.com/directions/v2:computeRoutes",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Goog-Api-Key": server_key,
                    "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.description,routes.polyline.geoJsonLinestring",
                },
            )
            with urllib.request.urlopen(req, timeout=10, context=_ssl_ctx()) as resp:
                data = json.load(resp)
            routes = data.get("routes") or []
            if routes:
                r0 = routes[0]
                coords = (r0.get("polyline") or {}).get("geoJsonLinestring", {}).get("coordinates") or []
                path = [{"lat": float(c[1]), "lng": float(c[0])} for c in coords if len(c) >= 2]
                miles = round(float(r0.get("distanceMeters", 0)) / 1609.344, 2)
                mins = round(float(str(r0.get("duration", "0s")).rstrip("s") or 0) / 60.0, 1)
                desc = str(r0.get("description") or "").strip()
                if len(path) >= 2:
                    result = {"path": path, "distance_miles": miles, "estimated_minutes": mins, "road_summary": desc, "source": "google_routes"}
        except Exception:
            result = None

    if result is None:
        # Fallback: compute crow-flies * 1.32 road estimate with waypoint path
        crow = 0.0
        for a, b in zip(points, points[1:]):
            crow += extra_stops_pricing.haversine_miles(a[0], a[1], b[0], b[1]) or 0.0
        result = {
            "path": [{"lat": float(p[0]), "lng": float(p[1])} for p in points],
            "distance_miles": round(crow * 1.32, 2),
            "estimated_minutes": round(crow * 1.32 * 2.8, 1),
            "road_summary": "",
            "source": "estimated",
        }
    if len(_ROUTE_CACHE) > 250:
        _ROUTE_CACHE.clear()
    _ROUTE_CACHE[cache_key] = result
    return result


def _track_distance_miles(path):
    total = 0.0
    for a, b in zip(path, path[1:]):
        seg = extra_stops_pricing.haversine_miles(a["lat"], a["lng"], b["lat"], b["lng"]) or 0.0
        if 0.002 <= seg <= 150.0:
            total += seg
    return round(total, 2)


def _stitch_gps_road_path(raw_pts, start_pt=None, end_pt=None, server_key=""):
    """Keep exact recorded GPS breadcrumbs while road-routing any gap (>0.45 mi) where the phone was locked or in navigation."""
    pts = [{"lat": float(p["lat"]), "lng": float(p["lng"])} for p in (raw_pts or [])]
    if start_pt:
        s = {"lat": float(start_pt[0]), "lng": float(start_pt[1])}
        if not pts or (extra_stops_pricing.haversine_miles(s["lat"], s["lng"], pts[0]["lat"], pts[0]["lng"]) or 0.0) > 0.08:
            pts.insert(0, s)
    if end_pt:
        e = {"lat": float(end_pt[0]), "lng": float(end_pt[1])}
        if not pts or (extra_stops_pricing.haversine_miles(pts[-1]["lat"], pts[-1]["lng"], e["lat"], e["lng"]) or 0.0) > 0.08:
            pts.append(e)
    if len(pts) < 2:
        return pts, 0.0, False

    stitched = [pts[0]]
    total_mi = 0.0
    had_gap_routed = False
    for nxt in pts[1:]:
        prev = stitched[-1]
        seg = extra_stops_pricing.haversine_miles(prev["lat"], prev["lng"], nxt["lat"], nxt["lng"]) or 0.0
        if seg < 0.002:
            continue
        if seg > 0.45:
            routed = _compute_road_route([(prev["lat"], prev["lng"]), (nxt["lat"], nxt["lng"])], server_key=server_key)
            if routed and len(routed.get("path") or []) >= 2 and routed.get("source") == "google_routes":
                stitched.extend(routed["path"][1:])
                total_mi += float(routed.get("distance_miles") or seg * 1.28)
                had_gap_routed = True
            else:
                stitched.append(nxt)
                total_mi += seg * 1.28
                had_gap_routed = True
        else:
            stitched.append(nxt)
            total_mi += seg
    return stitched, round(total_mi, 2), had_gap_routed


def _build_route_tracking(booking, actions, gps_track, stops, server_key=""):
    """Build complete two-leg tracking summary (Approach to Pickup + Passenger A->B) with road polylines & timings."""
    by_action = {}
    for a in actions:
        act = str(a.get("action") or "").upper()
        if act == "EN_ROUTE_PICKUP" and act not in by_action:
            by_action[act] = a
        else:
            by_action[act] = a

    en_route = by_action.get("EN_ROUTE_PICKUP")
    arrived = by_action.get("ARRIVED")
    on_board = by_action.get("ON_BOARD")
    dropped = by_action.get("DROPPED_OFF") or by_action.get("COMPLETED")

    pt_pickup = (float(booking["pickup_lat"]), float(booking["pickup_lng"])) if booking.get("pickup_lat") and booking.get("pickup_lng") else None
    pt_dropoff = (float(booking["dropoff_lat"]), float(booking["dropoff_lng"])) if booking.get("dropoff_lat") and booking.get("dropoff_lng") else None

    def act_pt(act_row):
        if act_row and act_row.get("lat") is not None and act_row.get("lng") is not None:
            return (float(act_row["lat"]), float(act_row["lng"]))
        return None

    def diff_minutes(a_row, b_row):
        if not a_row or not b_row:
            return None
        t0, t1 = _parse_iso_dt(a_row.get("timestamp")), _parse_iso_dt(b_row.get("timestamp"))
        if not t0 or not t1:
            return None
        if (t0.tzinfo is None) != (t1.tzinfo is None):
            t0, t1 = t0.replace(tzinfo=None), t1.replace(tzinfo=None)
        return round(max(0.0, (t1 - t0).total_seconds() / 60.0), 1)

    en_route_bc = [
        {"lat": float(p["latitude"]), "lng": float(p["longitude"])}
        for p in (gps_track or [])
        if str(p.get("status") or "").upper() == "EN_ROUTE"
    ]
    pob_bc = [
        {"lat": float(p["latitude"]), "lng": float(p["longitude"])}
        for p in (gps_track or [])
        if str(p.get("status") or "").upper() in ("ON_BOARD", "NEXT_STOP", "DROPPED_OFF", "COMPLETED")
    ]

    # LEG 1: Approach to Pickup (Chauffeur Departure -> Pickup A)
    approach_leg = None
    start_pt = act_pt(en_route) or ((en_route_bc[0]["lat"], en_route_bc[0]["lng"]) if en_route_bc else None)
    arrive_pt = act_pt(arrived) or pt_pickup
    if start_pt and arrive_pt:
        start_addr = _reverse_geocode_cached(start_pt[0], start_pt[1], server_key=server_key)
        actual_min = diff_minutes(en_route, arrived)
        if len(en_route_bc) >= 2:
            path, dist_mi, gap_routed = _stitch_gps_road_path(en_route_bc, start_pt=start_pt, end_pt=arrive_pt, server_key=server_key)
            road_summary = "Recorded Live GPS + Road-Snapped Gaps" if gap_routed else "Recorded Live GPS Track"
            source = "gps_breadcrumbs"
        else:
            r1 = _compute_road_route([start_pt, arrive_pt], server_key=server_key)
            path = r1["path"] if r1 else [{"lat": start_pt[0], "lng": start_pt[1]}, {"lat": arrive_pt[0], "lng": arrive_pt[1]}]
            dist_mi = r1["distance_miles"] if r1 else 0.0
            road_summary = (f"via {r1['road_summary']}" if r1 and r1.get("road_summary") else "Road route from recorded GPS pins")
            source = r1["source"] if r1 else "estimated"
        approach_leg = {
            "label": "Leg 1 · Chauffeur Approach to Pickup",
            "from_label": start_addr,
            "to_label": booking.get("pickup_address") or "Pickup",
            "start_point": {"lat": start_pt[0], "lng": start_pt[1]},
            "end_point": {"lat": arrive_pt[0], "lng": arrive_pt[1]},
            "started_at": en_route.get("timestamp") if en_route else "",
            "ended_at": arrived.get("timestamp") if arrived else "",
            "started_hhmm": _fmt_hhmm(en_route.get("timestamp")) if en_route else "",
            "ended_hhmm": _fmt_hhmm(arrived.get("timestamp")) if arrived else "",
            "duration_minutes": actual_min,
            "duration_label": _fmt_duration(actual_min),
            "distance_miles": dist_mi,
            "road_summary": road_summary,
            "source": source,
            "path": path,
        }

    # PICKUP WAIT: Arrived -> Passenger On Board
    wait_min = diff_minutes(arrived, on_board)
    pickup_wait = None
    if wait_min is not None:
        pickup_wait = {
            "label": "Waiting Time at Pickup",
            "started_hhmm": _fmt_hhmm(arrived.get("timestamp")),
            "ended_hhmm": _fmt_hhmm(on_board.get("timestamp")),
            "duration_minutes": wait_min,
            "duration_label": _fmt_duration(wait_min),
        }

    # LEG 2: Passenger Journey (Pickup A -> Stops -> Drop-off B)
    journey_leg = None
    pob_pt = act_pt(on_board) or pt_pickup
    drop_pt = act_pt(dropped) or pt_dropoff
    if pob_pt and drop_pt:
        actual_min = diff_minutes(on_board, dropped)
        if len(pob_bc) >= 2:
            path, dist_mi, gap_routed = _stitch_gps_road_path(pob_bc, start_pt=pob_pt, end_pt=drop_pt, server_key=server_key)
            road_summary = "Recorded Live GPS + Road-Snapped Gaps" if gap_routed else "Recorded Live GPS Track"
            source = "gps_breadcrumbs"
        else:
            waypoints = [pob_pt]
            for s in (stops or []):
                s_pt = extra_stops_pricing._approx_coords(s, server_key)
                if s_pt:
                    waypoints.append(s_pt)
            waypoints.append(drop_pt)
            r2 = _compute_road_route(waypoints, server_key=server_key)
            path = r2["path"] if r2 else [{"lat": pob_pt[0], "lng": pob_pt[1]}, {"lat": drop_pt[0], "lng": drop_pt[1]}]
            dist_mi = r2["distance_miles"] if r2 else 0.0
            road_summary = (f"via {r2['road_summary']}" if r2 and r2.get("road_summary") else "Road route from recorded GPS pins")
            source = r2["source"] if r2 else "estimated"
        journey_leg = {
            "label": "Leg 2 · Passenger Journey (Pickup → Drop-off)",
            "from_label": booking.get("pickup_address") or "Pickup",
            "to_label": booking.get("dropoff_address") or "Drop-off",
            "start_point": {"lat": pob_pt[0], "lng": pob_pt[1]},
            "end_point": {"lat": drop_pt[0], "lng": drop_pt[1]},
            "started_at": on_board.get("timestamp") if on_board else "",
            "ended_at": dropped.get("timestamp") if dropped else "",
            "started_hhmm": _fmt_hhmm(on_board.get("timestamp")) if on_board else "",
            "ended_hhmm": _fmt_hhmm(dropped.get("timestamp")) if dropped else "",
            "duration_minutes": actual_min,
            "duration_label": _fmt_duration(actual_min),
            "distance_miles": dist_mi,
            "road_summary": road_summary,
            "source": source,
            "path": path,
        }

    total_min = diff_minutes(en_route or arrived or on_board, dropped)
    total_miles = round(
        (approach_leg["distance_miles"] if approach_leg else 0.0)
        + (journey_leg["distance_miles"] if journey_leg else 0.0),
        2,
    )
    return {
        "approach_leg": approach_leg,
        "pickup_wait": pickup_wait,
        "journey_leg": journey_leg,
        "total_duration_minutes": total_min,
        "total_duration_label": _fmt_duration(total_min),
        "total_distance_miles": total_miles,
        "has_live_breadcrumbs": bool(gps_track and len(gps_track) >= 2),
        "breadcrumbs_count": len(gps_track or []),
    }


def job_audit_detail(conn, booking_id, maps_key=""):
    row = conn.execute(
        """SELECT b.*, c.name AS chauffeur_name, c.call_sign AS chauffeur_call_sign, c.phone AS chauffeur_phone,
                  COALESCE(i.id, cib.invoice_id) AS invoice_id,
                  (SELECT ca.company_name FROM corporate_accounts ca
                   WHERE lower(ca.email) = lower(b.customer_email) AND ca.active = 1 LIMIT 1) AS corporate_company
           FROM bookings b
           LEFT JOIN chauffeurs c ON c.id = b.chauffeur_id
           LEFT JOIN invoices i ON i.booking_id = b.id
           LEFT JOIN corporate_invoice_bookings cib ON cib.booking_id = b.id
           WHERE b.id = ? OR b.confirmation_code = ?""",
        (booking_id, booking_id),
    ).fetchone()
    if not row:
        return None
    booking = dict(row)
    bid = booking["id"]
    server_key = os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip()

    # Verify stored booking pickup/dropoff coordinates against actual addresses.
    # Older manual dispatch bookings used random fallback coordinates (Central London / Heathrow);
    # replace clearly mismatched (>0.5 mi off) or missing coordinates with verified geocoded pins.
    coords_fixed = False
    geo_pickup = _geocode_address_cached(booking.get("pickup_address"), server_key=server_key)
    if geo_pickup:
        p_lat, p_lng = booking.get("pickup_lat"), booking.get("pickup_lng")
        p_err = extra_stops_pricing.haversine_miles(p_lat, p_lng, geo_pickup[0], geo_pickup[1]) if (p_lat is not None and p_lng is not None) else None
        if p_err is None or p_err > 0.5:
            booking["pickup_lat"], booking["pickup_lng"] = geo_pickup[0], geo_pickup[1]
            coords_fixed = True

    geo_dropoff = _geocode_address_cached(booking.get("dropoff_address"), server_key=server_key)
    if geo_dropoff:
        d_lat, d_lng = booking.get("dropoff_lat"), booking.get("dropoff_lng")
        d_err = extra_stops_pricing.haversine_miles(d_lat, d_lng, geo_dropoff[0], geo_dropoff[1]) if (d_lat is not None and d_lng is not None) else None
        if d_err is None or d_err > 0.5:
            booking["dropoff_lat"], booking["dropoff_lng"] = geo_dropoff[0], geo_dropoff[1]
            coords_fixed = True
    elif str(booking.get("dropoff_address") or "").strip().lower() == "as directed":
        booking["dropoff_lat"], booking["dropoff_lng"] = None, None

    actions = [dict(r) for r in conn.execute(
        "SELECT * FROM action_logs WHERE booking_id = ? ORDER BY id ASC", (bid,)
    ).fetchall()]
    # Backfill GPS coordinates embedded in action details text (e.g. "First GPS fix after departure: lat, lng")
    for a in actions:
        if a.get("lat") is None or a.get("lng") is None:
            m = _GPS_IN_TEXT_RE.search(str(a.get("details") or ""))
            if m:
                try:
                    a["lat"] = float(m.group(1))
                    a["lng"] = float(m.group(2))
                except ValueError:
                    pass
        if a.get("lat") is not None and a.get("lng") is not None:
            if coords_fixed or a.get("pickup_dist_mi") is None:
                if booking.get("pickup_lat") is not None and booking.get("pickup_lng") is not None:
                    a["pickup_dist_mi"] = round(extra_stops_pricing.haversine_miles(a["lat"], a["lng"], booking["pickup_lat"], booking["pickup_lng"]) or 0, 2)
                else:
                    a["pickup_dist_mi"] = None
            if coords_fixed or a.get("dropoff_dist_mi") is None:
                if booking.get("dropoff_lat") is not None and booking.get("dropoff_lng") is not None:
                    a["dropoff_dist_mi"] = round(extra_stops_pricing.haversine_miles(a["lat"], a["lng"], booking["dropoff_lat"], booking["dropoff_lng"]) or 0, 2)
                else:
                    a["dropoff_dist_mi"] = None
    driver_msgs = [dict(r) for r in conn.execute(
        "SELECT * FROM driver_messages WHERE booking_id = ? ORDER BY id ASC", (bid,)
    ).fetchall()]
    customer_msgs = [dict(r) for r in conn.execute(
        "SELECT * FROM customer_chat_messages WHERE booking_id = ? ORDER BY id ASC", (bid,)
    ).fetchall()]
    confirmations = [dict(r) for r in conn.execute(
        "SELECT id, channel, recipient, subject, status, sent_at, delivered_at, opened_at, open_count FROM confirmations WHERE booking_id = ? ORDER BY sent_at ASC",
        (bid,),
    ).fetchall()]
    gps_track = []
    try:
        gps_track = [dict(r) for r in conn.execute(
            "SELECT latitude, longitude, accuracy, heading, status, recorded_at FROM job_gps_breadcrumbs WHERE booking_id = ? ORDER BY id ASC",
            (bid,),
        ).fetchall()]
    except Exception:
        gps_track = []
    stops = journey_stops.load(booking.get("stops"))
    route_tracking = _build_route_tracking(booking, actions, gps_track, stops, server_key=server_key)
    # If geocoding was unavailable (e.g. offline) and stored coords were missing, align A/B with actual leg pins
    if booking.get("pickup_lat") is None or booking.get("pickup_lng") is None:
        a_pt = (route_tracking.get("journey_leg") or {}).get("start_point") or (route_tracking.get("approach_leg") or {}).get("end_point")
        if a_pt:
            booking["pickup_lat"], booking["pickup_lng"] = a_pt["lat"], a_pt["lng"]
    if (booking.get("dropoff_lat") is None or booking.get("dropoff_lng") is None) and str(booking.get("dropoff_address") or "").strip().lower() != "as directed":
        b_pt = (route_tracking.get("journey_leg") or {}).get("end_point")
        if b_pt:
            booking["dropoff_lat"], booking["dropoff_lng"] = b_pt["lat"], b_pt["lng"]
    return {
        "booking": booking,
        "stops": stops,
        "actions": actions,
        "actions_count": len(actions),
        "gps_track": gps_track,
        "route_tracking": route_tracking,
        "driver_messages": driver_msgs,
        "customer_messages": customer_msgs,
        "confirmations": confirmations,
        "maps_key": maps_key,
    }


def _downsample_points(points, max_points=65):
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / float(max_points - 1)
    sampled = [points[int(round(i * step))] for i in range(max_points - 1)]
    sampled.append(points[-1])
    return sampled


def _fetch_static_map_png(detail):
    maps_key = (
        os.environ.get("GOOGLE_MAPS_SERVER_KEY", "").strip()
        or str(detail.get("maps_key") or "").strip()
    )
    if not maps_key:
        return _render_tile_map_png(detail)
    b = detail["booking"]
    rt = detail.get("route_tracking") or {}
    approach = rt.get("approach_leg")
    journey = rt.get("journey_leg")
    gps_actions = [a for a in (detail.get("actions") or []) if a.get("lat") is not None and a.get("lng") is not None]

    params = [
        ("size", "640x360"),
        ("scale", "2"),
        ("maptype", "roadmap"),
        ("key", maps_key),
    ]
    if approach and approach.get("start_point"):
        sp = approach["start_point"]
        params.append(("markers", f"color:0xd97706|label:S|{float(sp['lat']):.6f},{float(sp['lng']):.6f}"))
    if b.get("pickup_lat") and b.get("pickup_lng"):
        params.append(("markers", f"color:0x15803d|label:A|{float(b['pickup_lat']):.6f},{float(b['pickup_lng']):.6f}"))
    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        params.append(("markers", f"color:0x1d4ed8|label:B|{float(b['dropoff_lat']):.6f},{float(b['dropoff_lng']):.6f}"))

    if approach and len(approach.get("path") or []) >= 2:
        pts1 = _downsample_points([(float(p["lat"]), float(p["lng"])) for p in approach["path"]], max_points=45)
        params.append(("path", "color:0xd97706ee|weight:5|" + "|".join(f"{lat:.5f},{lng:.5f}" for lat, lng in pts1)))
    if journey and len(journey.get("path") or []) >= 2:
        pts2 = _downsample_points([(float(p["lat"]), float(p["lng"])) for p in journey["path"]], max_points=45)
        params.append(("path", "color:0x2563ebff|weight:5|" + "|".join(f"{lat:.5f},{lng:.5f}" for lat, lng in pts2)))
    elif not approach:
        route_pts = []
        if b.get("pickup_lat") and b.get("pickup_lng"):
            route_pts.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
        for act in gps_actions:
            route_pts.append((float(act["lat"]), float(act["lng"])))
        if b.get("dropoff_lat") and b.get("dropoff_lng"):
            route_pts.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
        if len(route_pts) >= 2:
            sampled = _downsample_points(route_pts, max_points=50)
            params.append(("path", "color:0x2563ebff|weight:5|" + "|".join(f"{lat:.5f},{lng:.5f}" for lat, lng in sampled)))
        elif not any(k == "markers" for k, _ in params):
            params.append(("center", "51.5074,-0.1278"))
            params.append(("zoom", "11"))

    url = "https://maps.googleapis.com/maps/api/staticmap?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "GAChauffeurs-Dispatch/1.0"})
        with urllib.request.urlopen(req, timeout=10, context=_ssl_ctx()) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read()
            if resp.status == 200 and "image" in ctype and len(raw) > 1000:
                return raw
    except Exception:
        pass
    return _render_tile_map_png(detail)


def _render_tile_map_png(detail, width=1024, height=544):
    """Render a real street map PNG using OpenStreetMap tiles + Pillow with route polylines and S/A/B pins."""
    try:
        from PIL import Image as PILImage, ImageDraw, ImageFont
    except Exception:
        return None

    b = detail["booking"]
    rt = detail.get("route_tracking") or {}
    approach = rt.get("approach_leg")
    journey = rt.get("journey_leg")

    pts = []
    if approach and approach.get("start_point"):
        pts.append((float(approach["start_point"]["lat"]), float(approach["start_point"]["lng"])))
    if b.get("pickup_lat") is not None and b.get("pickup_lng") is not None:
        pts.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
    if b.get("dropoff_lat") is not None and b.get("dropoff_lng") is not None:
        pts.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
    for leg in (approach, journey):
        if leg:
            for p in leg.get("path") or []:
                pts.append((float(p["lat"]), float(p["lng"])))
    if not pts:
        pts = [(51.5074, -0.1278)]

    min_lat = min(p[0] for p in pts)
    max_lat = max(p[0] for p in pts)
    min_lng = min(p[1] for p in pts)
    max_lng = max(p[1] for p in pts)

    tile_px = 256

    def world_xy(lat, lng, z):
        n = float(1 << z)
        x = ((lng + 180.0) / 360.0) * n * tile_px
        lat_c = max(-85.0511, min(85.0511, lat))
        rad = math.radians(lat_c)
        y = (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * n * tile_px
        return x, y

    zoom = 14
    for z in range(15, 7, -1):
        x_min, y_max = world_xy(min_lat, min_lng, z)
        x_max, y_min = world_xy(max_lat, max_lng, z)
        if (x_max - x_min) <= width * 0.76 and (y_max - y_min) <= height * 0.72:
            zoom = z
            break
    else:
        zoom = 8

    x_min, y_max = world_xy(min_lat, min_lng, zoom)
    x_max, y_min = world_xy(max_lat, max_lng, zoom)
    cx = (x_min + x_max) / 2.0
    cy = (y_min + y_max) / 2.0
    x0 = cx - width / 2.0
    y0 = cy - height / 2.0

    n_tiles = 1 << zoom
    tx_start = int(math.floor(x0 / tile_px))
    tx_end = int(math.floor((x0 + width - 1) / tile_px))
    ty_start = max(0, int(math.floor(y0 / tile_px)))
    ty_end = min(n_tiles - 1, int(math.floor((y0 + height - 1) / tile_px)))
    coords = [(tx, ty) for tx in range(tx_start, tx_end + 1) for ty in range(ty_start, ty_end + 1)]
    if len(coords) > 30:
        return None

    ctx = _ssl_ctx()

    def fetch_tile(tx_ty):
        tx, ty = tx_ty
        wx = tx % n_tiles
        sub = "abc"[(tx + ty) % 3]
        urls = (
            f"https://tile.openstreetmap.org/{zoom}/{wx}/{ty}.png",
            f"https://{sub}.tile.openstreetmap.fr/osmfr/{zoom}/{wx}/{ty}.png",
        )
        for u in urls:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "GAChauffeurs-Dispatch/1.0 (+https://dispatch.gachauffeurs.co.uk)"})
                with urllib.request.urlopen(req, timeout=7, context=ctx) as resp:
                    raw = resp.read()
                if resp.status == 200 and len(raw) > 200:
                    im = PILImage.open(BytesIO(raw)).convert("RGB")
                    if im.size != (tile_px, tile_px):
                        im = im.resize((tile_px, tile_px), PILImage.Resampling.BILINEAR)
                    return tx, ty, im
            except Exception:
                continue
        return tx, ty, None

    canvas = PILImage.new("RGB", (width, height), (236, 240, 238))
    loaded = 0
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(coords)))) as pool:
        for tx, ty, im in pool.map(fetch_tile, coords):
            if im is not None:
                canvas.paste(im, (int(round(tx * tile_px - x0)), int(round(ty * tile_px - y0))))
                loaded += 1
    if loaded == 0:
        return None

    draw = ImageDraw.Draw(canvas, "RGBA")

    def to_px(lat, lng):
        wx, wy = world_xy(float(lat), float(lng), zoom)
        return (wx - x0, wy - y0)

    def draw_route_line(path_pts, stroke_rgb, line_w=6):
        if not path_pts or len(path_pts) < 2:
            return
        xy = [to_px(p["lat"], p["lng"]) for p in path_pts]
        # White halo casing for clean contrast on street labels
        draw.line(xy, fill=(255, 255, 255, 230), width=line_w + 4, joint="curve")
        draw.line(xy, fill=stroke_rgb + (245,), width=line_w, joint="curve")
        r = (line_w + 1) / 2.0
        for px, py in (xy[0], xy[-1]):
            draw.ellipse((px - r, py - r, px + r, py + r), fill=stroke_rgb + (245,))

    if approach and len(approach.get("path") or []) >= 2:
        draw_route_line(approach["path"], (217, 119, 6), line_w=5)
    if journey and len(journey.get("path") or []) >= 2:
        draw_route_line(journey["path"], (37, 99, 235), line_w=6)

    font = None
    for font_path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        if os.path.exists(font_path):
            try:
                font = ImageFont.truetype(font_path, 18)
                break
            except Exception:
                pass
    if font is None:
        try:
            font = ImageFont.load_default(size=18)
        except TypeError:
            font = ImageFont.load_default()

    small_font = None
    try:
        small_font = ImageFont.load_default(size=12)
    except TypeError:
        small_font = ImageFont.load_default()

    def draw_pin(lat, lng, label, fill_rgb, radius=16):
        px, py = to_px(lat, lng)
        # Subtle drop shadow
        draw.ellipse((px - radius - 2, py - radius + 1, px + radius + 2, py + radius + 4), fill=(15, 23, 42, 70))
        # White outer border + colored circle
        draw.ellipse((px - radius - 2, py - radius - 2, px + radius + 2, py + radius + 2), fill=(255, 255, 255, 255))
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill=fill_rgb + (255,))
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((px - tw / 2.0 - bbox[0], py - th / 2.0 - bbox[1]), label, fill=(255, 255, 255, 255), font=font)

    if approach and approach.get("start_point"):
        sp = approach["start_point"]
        draw_pin(sp["lat"], sp["lng"], "S", (217, 119, 6), radius=15)
    if b.get("pickup_lat") is not None and b.get("pickup_lng") is not None:
        draw_pin(b["pickup_lat"], b["pickup_lng"], "A", (21, 128, 61), radius=17)
    if b.get("dropoff_lat") is not None and b.get("dropoff_lng") is not None:
        draw_pin(b["dropoff_lat"], b["dropoff_lng"], "B", (29, 78, 216), radius=17)

    # Attribution pill
    attr = "Map data © OpenStreetMap contributors"
    ab = draw.textbbox((0, 0), attr, font=small_font)
    aw, ah = ab[2] - ab[0], ab[3] - ab[1]
    draw.rectangle((width - aw - 16, height - ah - 12, width - 4, height - 4), fill=(255, 255, 255, 215))
    draw.text((width - aw - 10, height - ah - 8), attr, fill=(51, 65, 85, 240), font=small_font)

    out = BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _build_vector_route_drawing(detail, width=523, height=230):
    b = detail["booking"]
    rt = detail.get("route_tracking") or {}
    approach = rt.get("approach_leg")
    journey = rt.get("journey_leg")
    gps_actions = [a for a in (detail.get("actions") or []) if a.get("lat") is not None and a.get("lng") is not None]

    all_pts = []
    if b.get("pickup_lat") and b.get("pickup_lng"):
        all_pts.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        all_pts.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
    for leg in (approach, journey):
        if leg:
            for p in leg.get("path") or []:
                all_pts.append((float(p["lat"]), float(p["lng"])))
    for a in gps_actions:
        all_pts.append((float(a["lat"]), float(a["lng"])))

    d = Drawing(width, height)
    d.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#17211c"), strokeColor=colors.HexColor("#c9b894"), strokeWidth=1))
    for gx in range(1, 6):
        x = width * gx / 6.0
        d.add(Line(x, 18, x, height - 24, strokeColor=colors.HexColor("#24332c"), strokeWidth=0.5))
    for gy in range(1, 4):
        y = 18 + (height - 42) * gy / 4.0
        d.add(Line(18, y, width - 18, y, strokeColor=colors.HexColor("#24332c"), strokeWidth=0.5))

    d.add(String(14, height - 16, "GPS ROUTE SNAPSHOT (LEG 1 APPROACH + LEG 2 PASSENGER JOURNEY)", fontName="Helvetica-Bold", fontSize=8.5, fillColor=GOLD))

    if not all_pts:
        d.add(String(width / 2.0, height / 2.0, "No GPS coordinates recorded for this job yet.",
                     textAnchor="middle", fontName="Helvetica", fontSize=10, fillColor=colors.HexColor("#cfd6d1")))
        return d

    lats = [p[0] for p in all_pts]
    lngs = [p[1] for p in all_pts]
    min_lat, max_lat = min(lats), max(lats)
    min_lng, max_lng = min(lngs), max(lngs)
    lat_span = max(max_lat - min_lat, 0.008)
    lng_span = max(max_lng - min_lng, 0.012)
    pad_x, pad_y = 38.0, 34.0
    plot_w, plot_h = width - 2 * pad_x, height - pad_y - 34.0

    def project(lat, lng):
        x = pad_x + ((lng - min_lng) / lng_span) * plot_w
        y = 26.0 + ((lat - min_lat) / lat_span) * plot_h
        return x, y

    if approach and len(approach.get("path") or []) >= 2:
        c1 = []
        for p in _downsample_points(approach["path"], 90):
            c1.extend(project(float(p["lat"]), float(p["lng"])))
        if len(c1) >= 4:
            d.add(PolyLine(c1, strokeColor=colors.HexColor("#f59e0b"), strokeWidth=2.5))

    if journey and len(journey.get("path") or []) >= 2:
        c2 = []
        for p in _downsample_points(journey["path"], 90):
            c2.extend(project(float(p["lat"]), float(p["lng"])))
        if len(c2) >= 4:
            d.add(PolyLine(c2, strokeColor=colors.HexColor("#38bdf8"), strokeWidth=2.8))

    if approach and approach.get("start_point"):
        sx, sy = project(float(approach["start_point"]["lat"]), float(approach["start_point"]["lng"]))
        d.add(Circle(sx, sy, 8, fillColor=colors.HexColor("#d97706"), strokeColor=colors.white, strokeWidth=1.4))
        d.add(String(sx, sy - 2.8, "S", textAnchor="middle", fontName="Helvetica-Bold", fontSize=8, fillColor=colors.white))

    if b.get("pickup_lat") and b.get("pickup_lng"):
        px, py = project(float(b["pickup_lat"]), float(b["pickup_lng"]))
        d.add(Circle(px, py, 8.5, fillColor=colors.HexColor("#15803d"), strokeColor=colors.white, strokeWidth=1.5))
        d.add(String(px, py - 3, "A", textAnchor="middle", fontName="Helvetica-Bold", fontSize=8.5, fillColor=colors.white))

    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        dx, dy = project(float(b["dropoff_lat"]), float(b["dropoff_lng"]))
        d.add(Circle(dx, dy, 8.5, fillColor=colors.HexColor("#1d4ed8"), strokeColor=colors.white, strokeWidth=1.5))
        d.add(String(dx, dy - 3, "B", textAnchor="middle", fontName="Helvetica-Bold", fontSize=8.5, fillColor=colors.white))

    legend = "S = Departure (Amber: Leg 1 Approach)  |  A = Pickup (Blue: Leg 2 Journey)  |  B = Drop-off"
    d.add(String(14, 8, legend, fontName="Helvetica", fontSize=7.3, fillColor=colors.HexColor("#cfd6d1")))
    return d


def build_job_snapshot_pdf(detail):
    """Build a standalone PDF snapshot of a job's GPS route map, actions, and messages."""
    buf = BytesIO()
    b = detail["booking"]
    ref = b.get("confirmation_code") or b.get("id") or "JOB"
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=34, rightMargin=34, topMargin=30, bottomMargin=30,
        title=f"GA Chauffeur Services GPS Tracking Log · {ref}"
    )

    def p(text, size=8.8, colour=INK, font="Helvetica", right=False):
        style = ParagraphStyle("jsnap", fontName=font, fontSize=size, leading=size * 1.35,
                               textColor=colour, alignment=2 if right else 0)
        return Paragraph(escape(str(text or "")).replace("\n", "<br/>"), style)

    def tbl(rows, widths, background=None, header=False):
        t = Table(rows, colWidths=widths, hAlign="LEFT", repeatRows=1 if header else 0)
        styles = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]
        if background:
            styles.append(("BACKGROUND", (0, 0), (-1, -1), background))
        if header:
            styles += [
                ("BACKGROUND", (0, 0), (-1, 0), PAPER),
                ("LINEBELOW", (0, 0), (-1, -1), 0.35, colors.HexColor("#daddd6")),
            ]
        t.setStyle(TableStyle(styles))
        return t

    w = doc.width
    logo = Image(str(ASSETS / "ga-logo.png"), width=142, height=42)
    logo.hAlign = "LEFT"
    banner = tbl(
        [[logo, [p("Job GPS Tracking Log", 19, colors.white, "Times-Roman", True),
                 p(f"{ref} · {b.get('customer_name') or ''}", 10, GOLD, right=True),
                 p(f"Generated {datetime.now().strftime('%d/%m/%Y %H:%M')}", 8, colors.HexColor("#cfd6d1"), right=True)]]],
        [w * 0.42, w * 0.58], INK,
    )

    chauffeur_label = " · ".join(filter(None, [b.get("chauffeur_call_sign"), b.get("chauffeur_name")])) or "Unallocated"
    stops = detail.get("stops") or []
    stops_txt = "\n".join(f"Stop {i}: {s}" for i, s in enumerate(stops, 1)) if stops else "None"
    summary_rows = [
        [p("Booking Reference", 8, font="Helvetica-Bold"), p(ref),
         p("Pickup Date / Time", 8, font="Helvetica-Bold"), p(b.get("pickup_datetime") or "-")],
        [p("Passenger", 8, font="Helvetica-Bold"), p(b.get("customer_name") or "-"),
         p("Email / Phone", 8, font="Helvetica-Bold"), p(" · ".join(filter(None, [b.get("customer_email"), b.get("customer_phone")])) or "-")],
        [p("Chauffeur", 8, font="Helvetica-Bold"), p(chauffeur_label),
         p("Vehicle / Status", 8, font="Helvetica-Bold"), p(f"{str(b.get('vehicle_class') or '').replace('_', ' ').title()} · {b.get('status') or '-'}")],
        [p("Pickup Address", 8, font="Helvetica-Bold"), p(b.get("pickup_address") or "-"),
         p("Drop-off Address", 8, font="Helvetica-Bold"), p(b.get("dropoff_address") or "-")],
        [p("Additional Stops", 8, font="Helvetica-Bold"), p(stops_txt),
         p("Total Fare", 8, font="Helvetica-Bold"), p(f"£{float(b.get('total_fare') or 0):,.2f} GBP")],
    ]

    content = [banner, Spacer(1, 10), tbl(summary_rows, [w * 0.18, w * 0.32, w * 0.18, w * 0.32], PAPER), Spacer(1, 12)]

    # Map Snapshot Image (Google Static Maps or Vector Route fallback)
    content.append(p("CHAUFFEUR ROUTE MAP SNAPSHOT", 9, font="Helvetica-Bold"))
    content.append(Spacer(1, 4))
    map_png = _fetch_static_map_png(detail)
    if map_png:
        map_img = Image(BytesIO(map_png), width=w, height=w * (340.0 / 640.0))
        map_img.hAlign = "LEFT"
        content.append(map_img)
    else:
        content.append(_build_vector_route_drawing(detail, width=w, height=225))
    content.append(Spacer(1, 4))
    rt = detail.get("route_tracking") or {}
    content.append(p(
        f"Map markers: S = Chauffeur Departure (Amber line: Approach to Pickup), A = Pickup, B = Drop-off (Blue line: Passenger Journey). "
        f"Recorded live GPS breadcrumbs: {rt.get('breadcrumbs_count', 0)}.",
        8, colors.HexColor("#52645a")
    ))

    # Full Leg-by-Leg Route & Timing Summary Table
    leg_rows = [[p("Leg / Stage", 8, font="Helvetica-Bold"), p("From → To", 8, font="Helvetica-Bold"),
                 p("Time Window", 8, font="Helvetica-Bold"), p("Duration", 8, font="Helvetica-Bold"),
                 p("Distance & Route", 8, font="Helvetica-Bold")]]
    if rt.get("approach_leg"):
        l1 = rt["approach_leg"]
        win1 = f"{l1.get('started_hhmm') or '—'} → {l1.get('ended_hhmm') or '—'}"
        leg_rows.append([
            p("Leg 1: Approach to Pickup", 8, font="Helvetica-Bold"),
            p(f"{l1.get('from_label', '')} → {l1.get('to_label', '')}", 8),
            p(win1, 8),
            p(l1.get("duration_label") or "—", 8, font="Helvetica-Bold"),
            p(f"{float(l1.get('distance_miles') or 0):.1f} mi · {l1.get('road_summary') or ''}", 8),
        ])
    if rt.get("pickup_wait"):
        pw = rt["pickup_wait"]
        leg_rows.append([
            p("Pickup Waiting Time", 8, font="Helvetica-Bold"),
            p(b.get("pickup_address") or "Pickup location", 8),
            p(f"{pw.get('started_hhmm') or '—'} → {pw.get('ended_hhmm') or '—'}", 8),
            p(pw.get("duration_label") or "—", 8, font="Helvetica-Bold"),
            p("Waiting for passenger to board", 8),
        ])
    if rt.get("journey_leg"):
        l2 = rt["journey_leg"]
        win2 = f"{l2.get('started_hhmm') or '—'} → {l2.get('ended_hhmm') or '—'}"
        leg_rows.append([
            p("Leg 2: Passenger Journey", 8, font="Helvetica-Bold"),
            p(f"{l2.get('from_label', '')} → {l2.get('to_label', '')}", 8),
            p(win2, 8),
            p(l2.get("duration_label") or "—", 8, font="Helvetica-Bold"),
            p(f"{float(l2.get('distance_miles') or 0):.1f} mi · {l2.get('road_summary') or ''}", 8),
        ])
    if len(leg_rows) > 1:
        leg_rows.append([
            p("TOTAL ACTIVE TRIP", 8, font="Helvetica-Bold"),
            p("Departure → Drop-off", 8),
            p("", 8),
            p(rt.get("total_duration_label") or "—", 8, font="Helvetica-Bold"),
            p(f"{float(rt.get('total_distance_miles') or 0):.1f} mi total", 8, font="Helvetica-Bold"),
        ])
        content += [Spacer(1, 10), p("LEG-BY-LEG JOURNEY & ROUTE TRACKING SUMMARY", 9, font="Helvetica-Bold"), Spacer(1, 4),
                    tbl(leg_rows, [w * 0.19, w * 0.31, w * 0.13, w * 0.13, w * 0.24], header=True)]

    # Actions Timeline Table
    actions = detail.get("actions") or []
    content += [Spacer(1, 12), p(f"ACTIONS & GPS AUDIT TRAIL ({len(actions)})", 9, font="Helvetica-Bold"), Spacer(1, 4)]
    if actions:
        a_rows = [[p("#", 8, font="Helvetica-Bold"), p("Timestamp", 8, font="Helvetica-Bold"),
                   p("Action", 8, font="Helvetica-Bold"), p("Actor", 8, font="Helvetica-Bold"),
                   p("Details & GPS Coordinates", 8, font="Helvetica-Bold")]]
        for idx, a in enumerate(actions, 1):
            gps_txt = ""
            if a.get("lat") is not None and a.get("lng") is not None:
                gps_txt = f"\nGPS: {float(a['lat']):.5f}, {float(a['lng']):.5f}"
                if a.get("pickup_dist_mi") is not None:
                    gps_txt += f" ({float(a['pickup_dist_mi']):.2f} mi from pickup"
                    if a.get("dropoff_dist_mi") is not None:
                        gps_txt += f", {float(a['dropoff_dist_mi']):.2f} mi from drop-off)"
                    else:
                        gps_txt += ")"
            a_rows.append([
                p(str(idx), 8),
                p(str(a.get("timestamp") or "")[:19].replace("T", " "), 8),
                p(a.get("action") or "", 8, font="Helvetica-Bold"),
                p(a.get("actor") or "", 8),
                p((a.get("details") or "") + gps_txt, 8),
            ])
        content.append(tbl(a_rows, [w * 0.05, w * 0.17, w * 0.18, w * 0.16, w * 0.44], header=True))
    else:
        content.append(p("No actions logged for this booking.", 8.5, colors.HexColor("#52645a")))

    # Messages & Emails
    comms_rows = []
    for m in detail.get("driver_messages") or []:
        comms_rows.append([p("Driver Chat", 8, font="Helvetica-Bold"), p(m.get("sender_name") or m.get("sender_role") or "", 8),
                           p(m.get("message") or "", 8), p(str(m.get("created_at") or "")[:19], 8)])
    for m in detail.get("customer_messages") or []:
        comms_rows.append([p("Customer Chat", 8, font="Helvetica-Bold"), p(m.get("sender") or m.get("sender_role") or "", 8),
                           p(m.get("message") or "", 8), p(str(m.get("sent_at") or m.get("created_at") or "")[:19], 8)])
    for c in detail.get("confirmations") or []:
        ev = c.get("status") or "SENT"
        if c.get("opened_at"):
            ev += f" · Opened ({c.get('open_count') or 1}x)"
        elif c.get("delivered_at"):
            ev += " · Delivered"
        comms_rows.append([p(f"Email ({ev})", 8, font="Helvetica-Bold"), p(c.get("recipient") or "", 8),
                           p(c.get("subject") or "", 8), p(str(c.get("sent_at") or "")[:19], 8)])
    if comms_rows:
        content += [Spacer(1, 12), p("MESSAGES & EMAIL LOG", 9, font="Helvetica-Bold"), Spacer(1, 4)]
        header_row = [[p("Channel", 8, font="Helvetica-Bold"), p("From / To", 8, font="Helvetica-Bold"),
                       p("Summary", 8, font="Helvetica-Bold"), p("Timestamp", 8, font="Helvetica-Bold")]]
        content.append(tbl(header_row + comms_rows, [w * 0.18, w * 0.22, w * 0.42, w * 0.18], header=True))

    doc.build(content)
    return buf.getvalue()
