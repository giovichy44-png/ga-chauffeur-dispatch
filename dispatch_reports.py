"""Admin financial reports, VAT/Non-VAT logs, PDF export, and Job GPS/Audit details."""
from collections import defaultdict
from datetime import date, datetime
from io import BytesIO
from html import escape
import json
import os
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
    actions = [dict(r) for r in conn.execute(
        "SELECT * FROM action_logs WHERE booking_id = ? ORDER BY id ASC", (bid,)
    ).fetchall()]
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
    return {
        "booking": booking,
        "stops": stops,
        "actions": actions,
        "actions_count": len(actions),
        "gps_track": gps_track,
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
        return None
    b = detail["booking"]
    gps_track = detail.get("gps_track") or []
    gps_actions = [a for a in (detail.get("actions") or []) if a.get("lat") is not None and a.get("lng") is not None]

    params = [
        ("size", "640x340"),
        ("scale", "2"),
        ("maptype", "roadmap"),
        ("key", maps_key),
    ]
    if b.get("pickup_lat") and b.get("pickup_lng"):
        params.append(("markers", f"color:0x15803d|label:A|{float(b['pickup_lat']):.6f},{float(b['pickup_lng']):.6f}"))
    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        params.append(("markers", f"color:0x1d4ed8|label:B|{float(b['dropoff_lat']):.6f},{float(b['dropoff_lng']):.6f}"))
    for idx, act in enumerate(gps_actions[:9], 1):
        params.append(("markers", f"color:0xc9b894|label:{idx}|{float(act['lat']):.6f},{float(act['lng']):.6f}"))

    route_pts = []
    if len(gps_track) >= 2:
        route_pts = [(float(p["latitude"]), float(p["longitude"])) for p in gps_track]
    else:
        if b.get("pickup_lat") and b.get("pickup_lng"):
            route_pts.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
        for act in gps_actions:
            route_pts.append((float(act["lat"]), float(act["lng"])))
        if b.get("dropoff_lat") and b.get("dropoff_lng"):
            route_pts.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
    if len(route_pts) >= 2:
        sampled = _downsample_points(route_pts, max_points=60)
        path_str = "color:0x2563ebff|weight:5|" + "|".join(f"{lat:.5f},{lng:.5f}" for lat, lng in sampled)
        params.append(("path", path_str))
    elif not any(k == "markers" for k, _ in params):
        params.append(("center", "51.5074,-0.1278"))
        params.append(("zoom", "11"))

    url = "https://maps.googleapis.com/maps/api/staticmap?" + urllib.parse.urlencode(params)
    try:
        ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if os.path.exists("/etc/ssl/cert.pem") else ssl.create_default_context()
        req = urllib.request.Request(url, headers={"User-Agent": "GAChauffeurs-Dispatch/1.0"})
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read()
            if resp.status == 200 and "image" in ctype and len(raw) > 1000:
                return raw
    except Exception:
        return None
    return None


def _build_vector_route_drawing(detail, width=523, height=230):
    b = detail["booking"]
    gps_track = detail.get("gps_track") or []
    gps_actions = [a for a in (detail.get("actions") or []) if a.get("lat") is not None and a.get("lng") is not None]

    all_pts = []
    if b.get("pickup_lat") and b.get("pickup_lng"):
        all_pts.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        all_pts.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
    for p in gps_track:
        all_pts.append((float(p["latitude"]), float(p["longitude"])))
    for a in gps_actions:
        all_pts.append((float(a["lat"]), float(a["lng"])))

    d = Drawing(width, height)
    d.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#17211c"), strokeColor=colors.HexColor("#c9b894"), strokeWidth=1))
    # Subtle coordinate grid
    for gx in range(1, 6):
        x = width * gx / 6.0
        d.add(Line(x, 18, x, height - 24, strokeColor=colors.HexColor("#24332c"), strokeWidth=0.5))
    for gy in range(1, 4):
        y = 18 + (height - 42) * gy / 4.0
        d.add(Line(18, y, width - 18, y, strokeColor=colors.HexColor("#24332c"), strokeWidth=0.5))

    d.add(String(14, height - 16, "GPS ROUTE SNAPSHOT (CHAUFFEUR TRACK)", fontName="Helvetica-Bold", fontSize=8.5, fillColor=GOLD))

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

    route_coords = []
    if len(gps_track) >= 2:
        for p in _downsample_points(gps_track, 120):
            route_coords.extend(project(float(p["latitude"]), float(p["longitude"])))
    else:
        seq = []
        if b.get("pickup_lat") and b.get("pickup_lng"):
            seq.append((float(b["pickup_lat"]), float(b["pickup_lng"])))
        for a in gps_actions:
            seq.append((float(a["lat"]), float(a["lng"])))
        if b.get("dropoff_lat") and b.get("dropoff_lng"):
            seq.append((float(b["dropoff_lat"]), float(b["dropoff_lng"])))
        for lat, lng in seq:
            route_coords.extend(project(lat, lng))

    if len(route_coords) >= 4:
        d.add(PolyLine(route_coords, strokeColor=colors.HexColor("#38bdf8"), strokeWidth=2.6))

    for idx, act in enumerate(gps_actions[:12], 1):
        ax, ay = project(float(act["lat"]), float(act["lng"]))
        d.add(Circle(ax, ay, 6.5, fillColor=GOLD, strokeColor=INK, strokeWidth=1.2))
        d.add(String(ax, ay - 2.5, str(idx), textAnchor="middle", fontName="Helvetica-Bold", fontSize=7, fillColor=INK))

    if b.get("pickup_lat") and b.get("pickup_lng"):
        px, py = project(float(b["pickup_lat"]), float(b["pickup_lng"]))
        d.add(Circle(px, py, 8.5, fillColor=colors.HexColor("#15803d"), strokeColor=colors.white, strokeWidth=1.5))
        d.add(String(px, py - 3, "A", textAnchor="middle", fontName="Helvetica-Bold", fontSize=8.5, fillColor=colors.white))

    if b.get("dropoff_lat") and b.get("dropoff_lng"):
        dx, dy = project(float(b["dropoff_lat"]), float(b["dropoff_lng"]))
        d.add(Circle(dx, dy, 8.5, fillColor=colors.HexColor("#1d4ed8"), strokeColor=colors.white, strokeWidth=1.5))
        d.add(String(dx, dy - 3, "B", textAnchor="middle", fontName="Helvetica-Bold", fontSize=8.5, fillColor=colors.white))

    legend = f"A = Pickup  |  B = Drop-off  |  Track points: {len(gps_track)}  |  GPS actions: {len(gps_actions)}"
    d.add(String(14, 8, legend, fontName="Helvetica", fontSize=7.5, fillColor=colors.HexColor("#cfd6d1")))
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
    gps_count = len(detail.get("gps_track") or [])
    gps_act_count = sum(1 for a in (detail.get("actions") or []) if a.get("lat") is not None and a.get("lng") is not None)
    content.append(Spacer(1, 4))
    content.append(p(
        f"Map markers: A = Pickup, B = Drop-off, numbered pins = Chauffeur GPS actions ({gps_act_count}). "
        f"Recorded live route GPS points: {gps_count}.",
        8, colors.HexColor("#52645a")
    ))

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
