"""
orders/order_pdf_report.py

Core PDF builder for SoundWaveAudio order receipts.
Used by:
  - Admin single-order download  (/admin/orders/order/<id>/pdf/)
  - Admin bulk-export ZIP action
  - Celery task that emails the PDF to the customer on order confirmation

Dependencies:
    pip install reportlab Pillow requests qrcode[pil]
"""

from io import BytesIO
from datetime import datetime, timedelta

import qrcode
import qrcode.image.svg

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    HRFlowable, KeepTogether, Image,
)
from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER

# ── Brand colours (Maroon / Red-Soil theme) ───────────────────────────────────
BRAND_DARK   = colors.HexColor("#1A0505")   # Near-black with warm maroon tint
BRAND_ACCENT = colors.HexColor("#8B1A1A")   # Deep maroon (red soil)
BRAND_MID    = colors.HexColor("#6B1010")   # Darker maroon – table headers
BRAND_LIGHT  = colors.HexColor("#FDF7F7")   # Warm near-white tint
BRAND_RULE   = colors.HexColor("#C0524A")   # Mid maroon for dividers
WHITE        = colors.white
MUTED        = colors.HexColor("#888888")
SUCCESS      = colors.HexColor("#28A745")
BLUE         = colors.HexColor("#007BFF")

LOGO_URL = "https://www.soundwaveaudio.co.ke/assets/png/logo-CS1FUwtB.png"


def _fetch_logo() -> ImageReader | None:
    """Download the brand logo once and return an ImageReader (or None on failure)."""
    try:
        import urllib.request
        with urllib.request.urlopen(LOGO_URL, timeout=5) as resp:
            data = resp.read()
        return ImageReader(BytesIO(data))
    except Exception:
        return None


# Cache logo at import time so repeated PDF builds don't re-download it.
_LOGO_IMAGE: ImageReader | None = _fetch_logo()

# ── Order tracking base URL  ──────────────────────────────────────────────────
TRACKING_BASE_URL = "https://www.soundwaveaudio.co.ke/track"


def _build_qr_image(data: str, size_mm: float = 28) -> ImageReader:
    """Generate a QR code for *data* and return it as an ImageReader."""
    qr = qrcode.QRCode(
        version=2,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#1A0505", back_color="white")
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


# ─────────────────────────────────────────────────────────────────────────────
#  Page header / footer drawn on every page
# ─────────────────────────────────────────────────────────────────────────────
def _page_template(canvas, doc, order):
    canvas.saveState()
    W, H = A4
    HEADER_H = 26 * mm   # taller header so logo + text breathe

    # ── Top bar background ────────────────────────────────────────────────────
    canvas.setFillColor(BRAND_DARK)
    canvas.rect(0, H - HEADER_H, W, HEADER_H, fill=True, stroke=False)

    # Thin maroon accent stripe at the very bottom of the header bar
    canvas.setFillColor(BRAND_ACCENT)
    canvas.rect(0, H - HEADER_H, W, 1.5 * mm, fill=True, stroke=False)

    # ── Logo (if fetched) ─────────────────────────────────────────────────────
    LOGO_H = 14 * mm
    LOGO_W = 44 * mm   # maintain reasonable aspect ratio
    LOGO_X = 12 * mm
    LOGO_Y = H - HEADER_H + (HEADER_H - LOGO_H) / 2 + 1 * mm  # vertically centred

    if _LOGO_IMAGE:
        canvas.drawImage(
            _LOGO_IMAGE,
            LOGO_X, LOGO_Y,
            width=LOGO_W, height=LOGO_H,
            preserveAspectRatio=True, anchor="w",
            mask="auto",
        )
    else:
        # Fallback: text logo
        canvas.setFillColor(BRAND_ACCENT)
        canvas.setFont("Helvetica-Bold", 14)
        canvas.drawString(LOGO_X, H - 15 * mm, "SOUNDWAVEAUDIO")

    # ── Right-side order meta ─────────────────────────────────────────────────
    canvas.setFillColor(WHITE)
    canvas.setFont("Helvetica-Bold", 8)
    canvas.drawRightString(W - 12 * mm, H - 10 * mm,
                           f"Order #{order.order_number}")
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7.5)
    canvas.drawRightString(W - 12 * mm, H - 16 * mm,
                           f"Generated: {datetime.now().strftime('%d %b %Y  %H:%M')}")

    # ── Bottom bar ────────────────────────────────────────────────────────────
    FOOTER_H = 11 * mm
    canvas.setFillColor(BRAND_DARK)
    canvas.rect(0, 0, W, FOOTER_H, fill=True, stroke=False)

    # Thin accent stripe at top of footer
    canvas.setFillColor(BRAND_ACCENT)
    canvas.rect(0, FOOTER_H - 1 * mm, W, 1 * mm, fill=True, stroke=False)

    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(12 * mm, 3.5 * mm,
                      "SOUNDWAVEAUDIO  •  Confidential Order Receipt")
    canvas.drawRightString(W - 12 * mm, 3.5 * mm, f"Page {doc.page}")

    canvas.restoreState()


# ─────────────────────────────────────────────────────────────────────────────
#  Core builder
# ─────────────────────────────────────────────────────────────────────────────
def build_order_pdf(order) -> BytesIO:
    """
    Build a complete order receipt PDF and return it as a BytesIO.

    Args:
        order: An Order model instance (should be prefetched with
               customer__user, billing_address, shipping_address,
               items__product, status_history__changed_by).

    Returns:
        BytesIO positioned at offset 0.
    """
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=34 * mm,    # extra room for taller header
        bottomMargin=18 * mm,
        title=f"Order {order.order_number}",
        author="SOUNDWAVEAUDIO",
    )

    # ── Style helpers ─────────────────────────────────────────────────────────
    base = getSampleStyleSheet()

    def s(name, **kw):
        return ParagraphStyle(name, parent=base["Normal"], **kw)

    H1         = s("H1",        fontSize=20, textColor=BRAND_DARK,   fontName="Helvetica-Bold",  spaceAfter=3*mm)
    H2         = s("H2",        fontSize=11, textColor=BRAND_ACCENT, fontName="Helvetica-Bold",  spaceBefore=5*mm, spaceAfter=2*mm)
    LABEL      = s("Label",     fontSize=8,  textColor=MUTED,        fontName="Helvetica",       spaceAfter=0.5*mm)
    VALUE      = s("Value",     fontSize=9,  textColor=BRAND_DARK,   fontName="Helvetica",       spaceAfter=2*mm)
    VALUE_BOLD = s("ValueBold", fontSize=9,  textColor=BRAND_DARK,   fontName="Helvetica-Bold",  spaceAfter=2*mm)
    SMALL      = s("Small",     fontSize=8,  textColor=BRAND_DARK)
    SMALL_MUTE = s("SmallMute", fontSize=8,  textColor=MUTED)
    RIGHT      = s("Right",     fontSize=9,  textColor=BRAND_DARK,   fontName="Helvetica",       alignment=TA_RIGHT)
    RIGHT_BOLD = s("RightBold", fontSize=9,  textColor=BRAND_DARK,   fontName="Helvetica-Bold",  alignment=TA_RIGHT)
    ACCENT     = s("Accent",    fontSize=11, textColor=BRAND_ACCENT, fontName="Helvetica-Bold",  alignment=TA_RIGHT)
    FOOTER_S   = s("Footer",    fontSize=7,  textColor=MUTED,        alignment=TA_CENTER)
    CENTER     = s("Center",    fontSize=9,  textColor=BRAND_DARK,   alignment=TA_CENTER)

    story = []

    # ── Title & status badges ─────────────────────────────────────────────────
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Order Receipt", H1))
    story.append(Spacer(1, 4 * mm))

    _status_colors = {
        "pending":          "#FFC107",
        "confirmed":        "#17A2B8",
        "processing":       "#007BFF",
        "ready_to_ship":    "#6F42C1",
        "shipped":          "#20C997",
        "out_for_delivery": "#FD7E14",
        "delivered":        "#28A745",
        "cancelled":        "#DC3545",
        "refunded":         "#6C757D",
        "on_hold":          "#868E96",
    }
    _pay_colors = {
        "pending":        "#FFC107",
        "authorized":     "#17A2B8",
        "paid":           "#28A745",
        "partially_paid": "#FD7E14",
        "failed":         "#DC3545",
        "refunded":       "#6C757D",
        "cancelled":      "#868E96",
    }

    sc = _status_colors.get(order.status, "#6C757D")
    pc = _pay_colors.get(order.payment_status, "#6C757D")

    badges = [[
        Paragraph(f'<font color="{sc}"><b>● {order.get_status_display().upper()}</b></font>', VALUE),
        Paragraph(f'<font color="{pc}"><b>● Payment: {order.get_payment_status_display().upper()}</b></font>', VALUE),
        Paragraph(f'<b>#{order.order_number}</b>', VALUE_BOLD),
    ]]
    badge_tbl = Table(badges, colWidths=["35%", "40%", "25%"])
    badge_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), BRAND_LIGHT),
        ("BOX",        (0, 0), (-1, -1), 0.8, BRAND_RULE),
        ("ROWPADDING", (0, 0), (-1, -1), 7),
        ("VALIGN",     (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING",  (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(badge_tbl)
    story.append(Spacer(1, 5 * mm))
    story.append(HRFlowable(width="100%", thickness=1.5, color=BRAND_ACCENT))
    story.append(Spacer(1, 4 * mm))

    # ── Key-value helpers ─────────────────────────────────────────────────────
    def kv(label, value, bold=False):
        return [Paragraph(label, LABEL),
                Paragraph(str(value) if value else "—", VALUE_BOLD if bold else VALUE)]

    def section_tbl(rows, col_widths=("40%", "60%")):
        t = Table(rows, colWidths=list(col_widths))
        t.setStyle(TableStyle([
            ("VALIGN",        (0, 0), (-1, -1), "TOP"),
            ("ROWPADDING",    (0, 0), (-1, -1), 4),
            ("LEFTPADDING",   (0, 0), (-1, -1), 4),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 4),
            ("LINEBELOW",     (0, 0), (-1, -1), 0.3, colors.HexColor("#E8CECE")),
        ]))
        return t

    # ── Two-column layout: Order Info | Customer Info ─────────────────────────
    story.append(Paragraph("Order Details", H2))

    created = order.created_at.strftime("%d %b %Y  %H:%M") if order.created_at else "—"

    order_rows = [
        kv("Order Number",   order.order_number, bold=True),
        kv("Order Date",     created),
        kv("Payment Method", order.get_payment_method_display() if order.payment_method else "—"),
        kv("Payment ID",     order.payment_id or "—"),
        kv("Currency",       order.currency),
    ]

    # ── COD: payment due date (3 days after order) ────────────────────────────
    is_cod = (getattr(order, "payment_method", None) or "").lower() in (
        "cod", "cash_on_delivery", "cash on delivery",
    )
    if is_cod and order.created_at:
        payment_due = order.created_at + timedelta(days=3)
        order_rows.append(kv(
            "Payment Due (COD)",
            payment_due.strftime("%d %b %Y"),
            bold=True,
        ))

    if order.tracking_number:
        order_rows.append(kv("Tracking #",    order.tracking_number))
    if order.carrier:
        order_rows.append(kv("Carrier",        order.carrier))
    if order.shipped_date:
        order_rows.append(kv("Shipped",        order.shipped_date.strftime("%d %b %Y")))
    if order.delivered_date:
        order_rows.append(kv("Delivered",      order.delivered_date.strftime("%d %b %Y")))
    if order.estimated_delivery:
        order_rows.append(kv("Est. Delivery",  order.estimated_delivery.strftime("%d %b %Y")))
    elif is_cod and order.created_at:
        # Default estimated pickup: 2 business days after order
        est_pickup = order.created_at + timedelta(days=2)
        order_rows.append(kv("Est. Pickup Date", est_pickup.strftime("%d %b %Y")))

    # Customer info
    if order.is_guest:
        name  = f"{order.guest_first_name} {order.guest_last_name}".strip() or "Guest"
        email = order.guest_email
        phone = order.guest_phone or "—"
    elif order.customer:
        u     = order.customer.user
        name  = f"{u.first_name} {u.last_name}".strip() or u.username
        email = u.email
        phone = getattr(order.customer, "phone", "—") or "—"
    else:
        name = email = phone = "—"

    cust_rows = [
        kv("Customer",    name,  bold=True),
        kv("Email",       email),
        kv("Phone",       phone),
        kv("Account Type", "Guest" if order.is_guest else "Registered"),
    ]

    two_col = Table(
        [[section_tbl(order_rows), section_tbl(cust_rows)]],
        colWidths=["50%", "50%"],
    )
    two_col.setStyle(TableStyle([
        ("VALIGN",     (0, 0), (-1, -1), "TOP"),
        ("ROWPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(two_col)
    story.append(Spacer(1, 4 * mm))

    # ── Addresses ─────────────────────────────────────────────────────────────
    def fmt_address(addr):
        """
        Build an HTML-safe address string from the actual model fields:
          street_address, apartment, ward, subcounty, county, city,
          state, postal_code, country
        Returns a <br/>-joined string ready for a ReportLab Paragraph.
        """
        if not addr:
            return "—"
        lines = []
 
        # Street + apartment on one line when both present
        street = getattr(addr, "street_address", None) or ""
        apartment = getattr(addr, "apartment", None) or ""
        if street and apartment:
            lines.append(f"{street}, {apartment}")
        elif street:
            lines.append(street)
        elif apartment:
            lines.append(apartment)
 
        # Sub-location detail (ward → subcounty → county), skip blanks
        locality = ", ".join(filter(None, [
            getattr(addr, "ward", None) or "",
            getattr(addr, "subcounty", None) or "",
            getattr(addr, "county", None) or "",
        ]))
        if locality:
            lines.append(locality)
 
        # City / state / postal on one line
        city_line = ", ".join(filter(None, [
            getattr(addr, "city", None) or "",
            getattr(addr, "state", None) or "",
            getattr(addr, "postal_code", None) or "",
        ]))
        if city_line:
            lines.append(city_line)
 
        country = getattr(addr, "country", None)
        if country:
            lines.append(str(country))
 
        return "<br/>".join(lines) if lines else "—"
 
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
    story.append(Paragraph("Shipping Address", H2))
 
    addr = order.shipping_address
    ship_text = fmt_address(addr)
 
    addr_tbl = Table(
        [[Paragraph("SHIP TO", LABEL), Paragraph(ship_text, VALUE)]],
        colWidths=["18%", "82%"],
    )
    addr_tbl.setStyle(TableStyle([
        ("VALIGN",        (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND",    (0, 0), (-1, -1), BRAND_LIGHT),
        ("BOX",           (0, 0), (-1, -1), 0.5, BRAND_RULE),
        ("LINEAFTER",     (0, 0), (0, -1), 0.5, BRAND_RULE),
        ("LEFTPADDING",   (0, 0), (-1, -1), 10),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 10),
        ("TOPPADDING",    (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    story.append(addr_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Line items ────────────────────────────────────────────────────────────
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
    story.append(Paragraph("Order Items", H2))

    def ih(text, align=TA_LEFT):
        return Paragraph(text, s(f"IH_{text}", fontSize=8, textColor=WHITE,
                                 fontName="Helvetica-Bold", alignment=align))

    item_header = [
        ih("Product"),
        ih("SKU",        TA_CENTER),
        ih("Qty",        TA_CENTER),
        ih("Unit Price", TA_RIGHT),
        ih("Discount",   TA_RIGHT),
        ih("Total",      TA_RIGHT),
        ih("Weight",     TA_CENTER),
        ih("Dimensions", TA_CENTER),
    ]
    item_rows = [item_header]

    for item in order.items.all():
        prod_name = item.product.name if item.product else "—"
        sku       = getattr(item.product, "sku", "—") or "—"
        variant_info = ""
        if item.variant:
            variant_info = ", ".join(f"{k}: {v}" for k, v in item.variant.items())

        name_para = Paragraph(
            f"<b>{prod_name}</b>" + (
                f"<br/><font size='7' color='#888888'>{variant_info}</font>"
                if variant_info else ""
            ),
            SMALL,
        )
        # ── Weight & dimensions (optional product fields) ──────────────────────
        weight = getattr(item.product, "weight", None)
        weight_str = f"{weight} kg" if weight else "—"

        dims = None
        for attr in ("dimensions", "size"):
            dims = getattr(item.product, attr, None)
            if dims:
                break
        if dims is None:
            # Try individual L/W/H fields
            l = getattr(item.product, "length", None)
            w = getattr(item.product, "width",  None)
            h = getattr(item.product, "height", None)
            if any((l, w, h)):
                dims = f"{l or '?'}×{w or '?'}×{h or '?'} cm"
        dims_str = str(dims) if dims else "—"

        item_rows.append([
            name_para,
            Paragraph(sku,  s(f"C_{sku}",  fontSize=8, alignment=TA_CENTER)),
            Paragraph(str(item.quantity), s("Qty_c", fontSize=8, alignment=TA_CENTER)),
            Paragraph(f"{order.currency} {item.price:,.2f}",
                      s("R_price",  fontSize=8, alignment=TA_RIGHT)),
            Paragraph(f"{order.currency} {item.discount:,.2f}",
                      s("R_disc",   fontSize=8, alignment=TA_RIGHT, textColor=MUTED)),
            Paragraph(f"{order.currency} {item.total:,.2f}",
                      s("R_total",  fontSize=8, fontName="Helvetica-Bold", alignment=TA_RIGHT)),
            Paragraph(weight_str, s("W_c", fontSize=8, alignment=TA_CENTER)),
            Paragraph(dims_str,   s("D_c", fontSize=8, alignment=TA_CENTER, textColor=MUTED)),
        ])

    item_tbl = Table(
        item_rows,
        colWidths=["24%", "10%", "6%", "12%", "10%", "13%", "10%", "15%"],
    )
    item_tbl.setStyle(TableStyle([
        ("BACKGROUND",     (0, 0), (-1, 0), BRAND_MID),
        ("TOPPADDING",     (0, 0), (-1, 0), 7),
        ("BOTTOMPADDING",  (0, 0), (-1, 0), 7),
        ("LEFTPADDING",    (0, 0), (-1, 0), 8),
        ("RIGHTPADDING",   (0, 0), (-1, 0), 8),
        ("ROWPADDING",     (0, 1), (-1, -1), 6),
        ("LEFTPADDING",    (0, 1), (-1, -1), 8),
        ("RIGHTPADDING",   (0, 1), (-1, -1), 8),
        ("VALIGN",         (0, 0), (-1, -1), "MIDDLE"),
        ("GRID",           (0, 0), (-1, -1), 0.3, colors.HexColor("#E8CECE")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, BRAND_LIGHT]),
        # Accent left border on header
        ("LINEAFTER",      (0, 0), (-2, 0), 0.5, BRAND_ACCENT),
    ]))
    story.append(item_tbl)
    story.append(Spacer(1, 4 * mm))

    # ── Financial summary ─────────────────────────────────────────────────────
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
    story.append(Paragraph("Financial Summary", H2))

    cur = order.currency
    summary_rows = [
        [Paragraph("Subtotal",                  LABEL), Paragraph(f"{cur} {order.subtotal:,.2f}", RIGHT)],
        [Paragraph("Shipping",                  LABEL), Paragraph(f"{cur} {order.shipping_cost:,.2f}", RIGHT)],
        [Paragraph(f"Tax ({order.tax_rate}%)",  LABEL), Paragraph(f"{cur} {order.tax_amount:,.2f}", RIGHT)],
    ]
    if order.discount_amount:
        summary_rows.append([
            Paragraph(f"Discount ({order.discount_code or ''})", LABEL),
            Paragraph(f"- {cur} {order.discount_amount:,.2f}",
                      s("Disc", fontSize=9, textColor=SUCCESS, alignment=TA_RIGHT)),
        ])
    summary_rows.append([
        Paragraph("<b>TOTAL</b>",
                  s("TL", fontSize=11, fontName="Helvetica-Bold", textColor=BRAND_DARK)),
        Paragraph(f"<b>{cur} {order.total:,.2f}</b>",
                  s("TR", fontSize=13, fontName="Helvetica-Bold",
                    textColor=BRAND_ACCENT, alignment=TA_RIGHT)),
    ])

    summary_tbl = Table(summary_rows, colWidths=["60%", "40%"])
    summary_tbl.setStyle(TableStyle([
        ("TOPPADDING",    (0, 0), (-1, -2), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -2), 5),
        ("LEFTPADDING",   (0, 0), (-1, -1), 8),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
        ("LINEBELOW",     (0, 0), (-1, -2), 0.3, colors.HexColor("#E8CECE")),
        ("LINEABOVE",     (0, -1), (-1, -1), 1.5, BRAND_ACCENT),
        ("BACKGROUND",    (0, -1), (-1, -1), BRAND_LIGHT),
        ("TOPPADDING",    (0, -1), (-1, -1), 9),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 9),
    ]))

    # Right-align summary block
    summary_wrapper = Table([[Paragraph(""), summary_tbl]], colWidths=["38%", "62%"])
    summary_wrapper.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(summary_wrapper)
    story.append(Spacer(1, 4 * mm))

    # ── QR code & COD section ─────────────────────────────────────────────────
    story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
    story.append(Paragraph("Tracking &amp; Delivery Confirmation", H2))

    # Build the tracking URL / QR data
    tracking_url = (
        f"{TRACKING_BASE_URL}/{order.order_number}"
        if not order.tracking_number
        else f"{TRACKING_BASE_URL}/{order.tracking_number}"
    )
    qr_img_reader = _build_qr_image(tracking_url)

    # -- QR code as an Image flowable (28 × 28 mm) ----------------------------
    QR_SIZE = 28 * mm
    qr_image_buf = BytesIO()

    import qrcode as _qrcode
    _qr = _qrcode.QRCode(version=2, error_correction=_qrcode.constants.ERROR_CORRECT_M,
                          box_size=10, border=2)
    _qr.add_data(tracking_url)
    _qr.make(fit=True)
    _qr_pil = _qr.make_image(fill_color="#1A0505", back_color="white")
    _qr_pil.save(qr_image_buf, format="PNG")
    qr_image_buf.seek(0)
    qr_flowable = Image(qr_image_buf, width=QR_SIZE, height=QR_SIZE)

    qr_label = Paragraph(
        f"<b>Scan to track order</b><br/>"
        f"<font size='7' color='#888888'>{tracking_url}</font>",
        s("QRLabel", fontSize=8, textColor=BRAND_DARK, spaceAfter=2*mm),
    )

    # -- COD signature block (only for COD orders) ----------------------------
    if is_cod:
        sig_label = Paragraph("<b>Customer Signature (COD Pickup Confirmation)</b>", LABEL)
        sig_line_row = Table(
            [[
                Paragraph("Received by:", s("SigBy", fontSize=8, textColor=MUTED)),
                Paragraph("", VALUE),   # name written by hand
                Paragraph("Date:", s("SigDate", fontSize=8, textColor=MUTED)),
                Paragraph("", VALUE),   # date written by hand
            ]],
            colWidths=["15%", "40%", "10%", "35%"],
        )
        sig_line_row.setStyle(TableStyle([
            ("LINEBELOW",    (1, 0), (1, 0), 0.8, BRAND_RULE),   # name underline
            ("LINEBELOW",    (3, 0), (3, 0), 0.8, BRAND_RULE),   # date underline
            ("TOPPADDING",   (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING",(0, 0), (-1, -1), 2),
        ]))

        sig_box_row = Table(
            [[
                Paragraph("Signature:", s("SigBox", fontSize=8, textColor=MUTED)),
                Paragraph("", VALUE),
            ]],
            colWidths=["15%", "85%"],
        )
        sig_box_row.setStyle(TableStyle([
            ("LINEBELOW", (1, 0), (1, 0), 0.8, BRAND_RULE),
            ("TOPPADDING",    (0, 0), (-1, -1), 18),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))

        cod_notice = Paragraph(
            f"<font color='#8B1A1A'><b>COD NOTICE:</b></font> "
            f"Full payment of <b>{order.currency} {order.total:,.2f}</b> is due upon pickup. "
            f"Payment must be settled by "
            f"<b>{(order.created_at + timedelta(days=3)).strftime('%d %b %Y') if order.created_at else '—'}</b>.",
            s("CodNotice", fontSize=8, textColor=BRAND_DARK,
              borderPad=4, backColor=colors.HexColor("#FFF8F8"),
              borderColor=BRAND_RULE, borderWidth=0.5),
        )

        sig_section = Table(
            [[
                # Left: QR + tracking label
                Table(
                    [[qr_flowable], [qr_label]],
                    colWidths=["100%"],
                ),
                # Right: signature fields + COD notice
                Table(
                    [[sig_label], [sig_line_row], [sig_box_row], [Spacer(1, 3*mm)], [cod_notice]],
                    colWidths=["100%"],
                ),
            ]],
            colWidths=["25%", "75%"],
        )
    else:
        # Non-COD: just QR code + label side by side
        sig_section = Table(
            [[qr_flowable, qr_label]],
            colWidths=["20%", "80%"],
        )

    sig_section.setStyle(TableStyle([
        ("VALIGN",       (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND",   (0, 0), (-1, -1), BRAND_LIGHT),
        ("BOX",          (0, 0), (-1, -1), 0.5, BRAND_RULE),
        ("LEFTPADDING",  (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING",   (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 6),
    ]))
    story.append(sig_section)
    story.append(Spacer(1, 4 * mm))

    # ── Notes ─────────────────────────────────────────────────────────────────
    if order.customer_notes or order.admin_notes or order.gift_message:
        story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
        story.append(Paragraph("Notes", H2))
        if order.customer_notes:
            story.append(Paragraph("Customer Note:", LABEL))
            story.append(Paragraph(order.customer_notes, VALUE))
        if order.gift_message:
            story.append(Paragraph("Gift Message:", LABEL))
            story.append(Paragraph(order.gift_message, VALUE))
        if order.admin_notes:
            story.append(Paragraph("Admin Note:", LABEL))
            story.append(Paragraph(order.admin_notes, VALUE))
        story.append(Spacer(1, 4 * mm))

    # ── Status history ────────────────────────────────────────────────────────
    history = list(order.status_history.order_by("created_at"))
    if history:
        story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#E8CECE")))
        story.append(Paragraph("Status History", H2))

        def hh(text):
            return Paragraph(text, s(f"HH_{text}", fontSize=8, textColor=WHITE,
                                     fontName="Helvetica-Bold"))

        hist_hdr  = [hh("Date / Time"), hh("From"), hh("To"), hh("Changed By"), hh("Notes")]
        hist_rows = [hist_hdr]

        for h in history:
            ts = h.created_at.strftime("%d %b %Y %H:%M") if h.created_at else "—"
            by = str(h.changed_by) if h.changed_by else "System"
            hist_rows.append([
                Paragraph(ts,                    SMALL_MUTE),
                Paragraph(h.old_status or "—",   SMALL_MUTE),
                Paragraph(h.new_status,           SMALL),
                Paragraph(by,                     SMALL_MUTE),
                Paragraph(h.notes or "—",         SMALL_MUTE),
            ])

        hist_tbl = Table(hist_rows, colWidths=["22%", "15%", "15%", "18%", "30%"])
        hist_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), BRAND_MID),
            ("TOPPADDING",    (0, 0), (-1, 0), 7),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 7),
            ("ROWPADDING",    (0, 1), (-1, -1), 6),
            ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("GRID",          (0, 0), (-1, -1), 0.3, colors.HexColor("#E8CECE")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, BRAND_LIGHT]),
        ]))
        story.append(hist_tbl)

    # ── Footer note ───────────────────────────────────────────────────────────
    story.append(Spacer(1, 7 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=BRAND_ACCENT))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(
        "This document is auto-generated by SOUNDWAVEAUDIO's order management system. "
        "For queries contact <u>support@soundwaveaudio.com</u>",
        FOOTER_S,
    ))

    # ── Build ─────────────────────────────────────────────────────────────────
    doc.build(
        story,
        onFirstPage=lambda c, d: _page_template(c, d, order),
        onLaterPages=lambda c, d: _page_template(c, d, order),
    )

    buffer.seek(0)
    return buffer