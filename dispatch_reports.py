"""Admin financial reports, VAT/Non-VAT logs, PDF export, and Job GPS/Audit details."""
from collections import defaultdict
from datetime import date, datetime
from io import BytesIO
from html import escape
import json

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from booking_pdf import ASSETS, GOLD, INK, PAPER
import dispatch_invoices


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
        "SELECT id, channel, recipient, subject, status, sent_at FROM confirmations WHERE booking_id = ? ORDER BY sent_at ASC",
        (bid,),
    ).fetchall()]
    return {
        "booking": booking,
        "actions": actions,
        "actions_count": len(actions),
        "driver_messages": driver_msgs,
        "customer_messages": customer_msgs,
        "confirmations": confirmations,
        "maps_key": maps_key,
    }
