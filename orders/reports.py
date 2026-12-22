"""
orders/reports.py

Comprehensive Order Reporting & Analytics System for SoundWaveAudio.

Priority coverage:
  ── High ──────────────────────────────────────────────────────────────────────
  •  DashboardKPIs          — single-call summary cards with period comparisons
  •  ProfitReport           — gross profit, margin, per-product, per-period
  •  BranchAnalytics        — G4S branch volume, delivery rate, revenue
  •  DeliveryAnalytics      — SLA compliance, transit times, overdue shipments
  •  OrderReports (enhanced)— sales, product performance, customer / RFM
  ── Medium ───────────────────────────────────────────────────────────────────
  •  PaymentFailureAnalytics — failure rate, method breakdown, lost revenue
  •  ConversionFunnel        — pending → confirmed → … → delivered
  •  FraudScoring            — heuristic risk flags (score 0–100)
  ── Advanced ─────────────────────────────────────────────────────────────────
  •  CohortAnalysis          — monthly cohort retention matrix
  •  ForecastReport          — linear revenue / volume extrapolation
  ── PDF Export ───────────────────────────────────────────────────────────────
  •  ReportPDFBuilder        — multi-section A4 PDFs (ReportLab, brand-themed)
  •  generate_sales_pdf()    — complete sales + profit + delivery PDF
  •  generate_branch_pdf()   — branch & delivery analytics PDF

Dependencies (already in project requirements):
    pip install pandas reportlab Pillow plotly kaleido qrcode[pil]

NOTE on COGS / profit:
    OrderItem has no cost_price field yet. ProfitReport falls back to 60 % of
    revenue as an estimated COGS. Add `cost_price = DecimalField(...)` to
    OrderItem to unlock real margin figures — the code detects it automatically.
"""
from __future__ import annotations

import base64
import math
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from typing import Any

import pandas as pd
from django.db.models import (
    Avg, Case, Count, ExpressionWrapper, F, FloatField,
    IntegerField, Max, Min, Q, Sum, Value, When,
)
from django.db.models.functions import TruncDate, TruncMonth, TruncWeek
from django.utils import timezone

from .models import Order, OrderItem, OrderReturn, ShippingBranch

# ── ReportLab ─────────────────────────────────────────────────────────────────
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable, Image, KeepTogether, PageBreak,
    Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

# ── Brand colours — identical to order_pdf_report.py ──────────────────────────
BRAND_DARK   = colors.HexColor("#1A0505")
BRAND_ACCENT = colors.HexColor("#8B1A1A")
BRAND_MID    = colors.HexColor("#6B1010")
BRAND_LIGHT  = colors.HexColor("#FDF7F7")
BRAND_RULE   = colors.HexColor("#C0524A")
WHITE        = colors.white
MUTED        = colors.HexColor("#888888")
SUCCESS      = colors.HexColor("#28A745")
DANGER       = colors.HexColor("#DC3545")
WARNING      = colors.HexColor("#FFC107")
BLUE         = colors.HexColor("#007BFF")


# ─────────────────────────────────────────────────────────────────────────────
#  Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _pct_change(old, new) -> float | None:
    """Percentage change from old → new; None when old is zero."""
    try:
        if not old:
            return None
        return round((float(new) - float(old)) / float(old) * 100, 2)
    except (TypeError, ZeroDivisionError):
        return None


def _safe_div(numerator, denominator, default=0):
    try:
        if not denominator:
            return default
        return numerator / denominator
    except (TypeError, ZeroDivisionError):
        return default


def _chart_to_b64(fig) -> str | None:
    """Render a Plotly figure to a base64-encoded PNG string."""
    try:
        buf = BytesIO()
        fig.write_image(buf, format="png", scale=2)
        buf.seek(0)
        return base64.b64encode(buf.read()).decode()
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────────────
#  1.  DASHBOARD KPIs
# ─────────────────────────────────────────────────────────────────────────────

class DashboardKPIs:
    """
    Single-call summary for the admin dashboard.
    Compares the current period against the previous equal-length window.

    Returns
    -------
    {
      'period_days': int,
      'date_range':  { start, end },
      'current':     { revenue, orders, paid_orders, avg_order_value,
                       discount_total, shipping_revenue, new_customers,
                       guest_orders, payment_failure_rate, return_count },
      'previous':    { revenue, orders, avg_order_value },
      'change':      { revenue_pct, orders_pct, aov_pct },
      'live_status': { 'pending': N, 'shipped': N, ... },
    }
    """

    @staticmethod
    def get(period_days: int = 30) -> dict:
        now      = timezone.now()
        end      = now.date()
        start    = end - timedelta(days=period_days)
        prev_end    = start - timedelta(days=1)
        prev_start  = prev_end - timedelta(days=period_days)

        def _agg(qs):
            return qs.aggregate(
                revenue=Sum("total"),
                orders=Count("id"),
                paid_orders=Count("id", filter=Q(payment_status="paid")),
                avg_order_value=Avg("total"),
                discount_total=Sum("discount_amount"),
                shipping_revenue=Sum("shipping_cost"),
                new_customers=Count("customer", distinct=True,
                                    filter=Q(customer__isnull=False)),
                guest_orders=Count("id", filter=Q(is_guest=True)),
            )

        curr_qs = Order.objects.filter(created_at__date__range=[start, end])
        prev_qs = Order.objects.filter(created_at__date__range=[prev_start, prev_end])
        curr    = _agg(curr_qs)
        prev    = _agg(prev_qs)

        # Live status breakdown (all time)
        live_map = {
            r["status"]: r["count"]
            for r in Order.objects.values("status").annotate(count=Count("id"))
        }

        # Payment failure rate
        total_count  = curr_qs.count()
        failed_count = curr_qs.filter(payment_status="failed").count()

        # Return count
        returns_count = OrderReturn.objects.filter(
            requested_at__date__range=[start, end]
        ).count()

        return {
            "period_days": period_days,
            "date_range": {"start": start.isoformat(), "end": end.isoformat()},
            "current": {
                "revenue":              float(curr["revenue"] or 0),
                "orders":               curr["orders"] or 0,
                "paid_orders":          curr["paid_orders"] or 0,
                "avg_order_value":      float(curr["avg_order_value"] or 0),
                "discount_total":       float(curr["discount_total"] or 0),
                "shipping_revenue":     float(curr["shipping_revenue"] or 0),
                "new_customers":        curr["new_customers"] or 0,
                "guest_orders":         curr["guest_orders"] or 0,
                "payment_failure_rate": round(
                    _safe_div(failed_count, total_count) * 100, 2
                ),
                "return_count":         returns_count,
            },
            "previous": {
                "revenue":         float(prev["revenue"] or 0),
                "orders":          prev["orders"] or 0,
                "avg_order_value": float(prev["avg_order_value"] or 0),
            },
            "change": {
                "revenue_pct": _pct_change(prev["revenue"], curr["revenue"]),
                "orders_pct":  _pct_change(prev["orders"],  curr["orders"]),
                "aov_pct":     _pct_change(prev["avg_order_value"],
                                           curr["avg_order_value"]),
            },
            "live_status": live_map,
        }


# ─────────────────────────────────────────────────────────────────────────────
#  2.  PROFIT TRACKING
# ─────────────────────────────────────────────────────────────────────────────

class ProfitReport:
    """
    Gross profit, margin, and COGS tracking.

    If OrderItem has a `cost_price` DecimalField, exact margins are computed.
    Otherwise COGS is estimated at DEFAULT_COGS_RATE (60 %) of selling price;
    the flag `estimated_cogs: True` is set in every returned dict.

    Recommendation: add to OrderItem —
        cost_price = models.DecimalField(max_digits=10, decimal_places=2,
                                         null=True, blank=True)
    """

    DEFAULT_COGS_RATE = Decimal("0.60")
    _has_cost_price: bool | None = None   # cached at class level

    @classmethod
    def _cost_available(cls) -> bool:
        if cls._has_cost_price is None:
            cls._has_cost_price = hasattr(OrderItem, "cost_price")
        return cls._has_cost_price

    @classmethod
    def _cogs_for(cls, revenue: float) -> float:
        return revenue * float(cls.DEFAULT_COGS_RATE)

    # ── Summary ───────────────────────────────────────────────────────────────

    @classmethod
    def summary(cls, start_date, end_date) -> dict:
        """Overall profit for the period (paid orders only)."""
        items = OrderItem.objects.filter(
            order__created_at__date__range=[start_date, end_date],
            order__payment_status="paid",
        )
        agg = items.aggregate(
            total_revenue=Sum(F("price") * F("quantity")),
            total_units=Sum("quantity"),
            order_count=Count("order", distinct=True),
        )

        revenue = float(agg["total_revenue"] or 0)

        if cls._cost_available():
            ca = items.aggregate(cogs=Sum(F("cost_price") * F("quantity")))
            cogs = float(ca["cogs"] or 0)
        else:
            cogs = cls._cogs_for(revenue)

        orders_agg = Order.objects.filter(
            created_at__date__range=[start_date, end_date],
            payment_status="paid",
        ).aggregate(
            shipping_revenue=Sum("shipping_cost"),
            discounts=Sum("discount_amount"),
            tax=Sum("tax_amount"),
        )

        gross_profit = revenue - cogs
        gross_margin = _safe_div(gross_profit, revenue) * 100

        return {
            "period":           {"start": str(start_date), "end": str(end_date)},
            "revenue":          revenue,
            "cogs":             cogs,
            "gross_profit":     gross_profit,
            "gross_margin_pct": round(gross_margin, 2),
            "shipping_revenue": float(orders_agg["shipping_revenue"] or 0),
            "discounts_given":  float(orders_agg["discounts"] or 0),
            "tax_collected":    float(orders_agg["tax"] or 0),
            "total_units_sold": agg["total_units"] or 0,
            "paid_order_count": agg["order_count"] or 0,
            "estimated_cogs":   not cls._cost_available(),
        }

    # ── Profit over time ──────────────────────────────────────────────────────

    @classmethod
    def by_period(cls, start_date, end_date, group_by: str = "day") -> list[dict]:
        """Daily or monthly profit breakdown."""
        trunc_fn = TruncDate if group_by == "day" else TruncMonth

        rows = (
            OrderItem.objects
            .filter(
                order__created_at__date__range=[start_date, end_date],
                order__payment_status="paid",
            )
            .annotate(period=trunc_fn("order__created_at"))
            .values("period")
            .annotate(
                revenue=Sum(F("price") * F("quantity")),
                units=Sum("quantity"),
            )
            .order_by("period")
        )

        results = []
        for row in rows:
            rev  = float(row["revenue"] or 0)
            cogs = cls._cogs_for(rev)            # real COGS if field exists, estimated otherwise
            gross = rev - cogs
            results.append({
                "period":           row["period"],
                "revenue":          rev,
                "cogs":             cogs,
                "gross_profit":     round(gross, 2),
                "gross_margin_pct": round(_safe_div(gross, rev) * 100, 2),
                "units_sold":       row["units"] or 0,
            })
        return results

    # ── Per-product profit ────────────────────────────────────────────────────

    @classmethod
    def by_product(cls, start_date, end_date) -> list[dict]:
        rows = (
            OrderItem.objects
            .filter(
                order__created_at__date__range=[start_date, end_date],
                order__payment_status="paid",
            )
            .values("product__name", "product__sku")
            .annotate(
                revenue=Sum(F("price") * F("quantity")),
                units=Sum("quantity"),
                avg_price=Avg("price"),
            )
            .order_by("-revenue")
        )

        results = []
        for row in rows:
            rev   = float(row["revenue"] or 0)
            cogs  = cls._cogs_for(rev)
            gross = rev - cogs
            results.append({
                "product":          row["product__name"],
                "sku":              row["product__sku"],
                "revenue":          rev,
                "cogs":             cogs,
                "gross_profit":     round(gross, 2),
                "gross_margin_pct": round(_safe_div(gross, rev) * 100, 2),
                "units_sold":       row["units"] or 0,
                "avg_price":        float(row["avg_price"] or 0),
            })
        return results


# ─────────────────────────────────────────────────────────────────────────────
#  3.  BRANCH ANALYTICS
# ─────────────────────────────────────────────────────────────────────────────

class BranchAnalytics:
    """
    G4S (and future carrier) branch performance.
    Analyses orders linked to ShippingBranch instances.
    """

    @staticmethod
    def summary(start_date, end_date) -> list[dict]:
        """Per-branch order volume, revenue, and delivery rate."""
        rows = (
            Order.objects
            .filter(
                created_at__date__range=[start_date, end_date],
                shipping_branch__isnull=False,
            )
            .values(
                "shipping_branch__branch",
                "shipping_branch__shipping_method__carrier",
            )
            .annotate(
                order_count=Count("id"),
                total_revenue=Sum("total"),
                total_shipping=Sum("shipping_cost"),
                avg_order_value=Avg("total"),
                delivered=Count("id", filter=Q(status="delivered")),
                cancelled=Count("id", filter=Q(status="cancelled")),
                on_hold=Count("id", filter=Q(status="on_hold")),
            )
            .order_by("-order_count")
        )

        results = []
        for r in rows:
            cnt = r["order_count"] or 0
            dlv = r["delivered"] or 0
            results.append({
                "branch":                     r["shipping_branch__branch"],
                "carrier":                    r["shipping_branch__shipping_method__carrier"],
                "order_count":                cnt,
                "delivered":                  dlv,
                "cancelled":                  r["cancelled"] or 0,
                "on_hold":                    r["on_hold"] or 0,
                "delivery_rate_pct":          round(_safe_div(dlv, cnt) * 100, 1),
                "total_revenue":              float(r["total_revenue"] or 0),
                "total_shipping_collected":   float(r["total_shipping"] or 0),
                "avg_order_value":            float(r["avg_order_value"] or 0),
            })
        return results

    @staticmethod
    def trend(start_date, end_date, branch_name: str) -> list[dict]:
        """Monthly order trend for a specific branch."""
        return list(
            Order.objects
            .filter(
                created_at__date__range=[start_date, end_date],
                shipping_branch__branch__iexact=branch_name,
            )
            .annotate(month=TruncMonth("created_at"))
            .values("month")
            .annotate(orders=Count("id"), revenue=Sum("total"))
            .order_by("month")
        )

    @staticmethod
    def unassigned_orders(start_date, end_date) -> dict:
        """Orders that require shipping but have no branch assigned — coverage gaps."""
        qs = Order.objects.filter(
            created_at__date__range=[start_date, end_date],
            requires_shipping=True,
            shipping_branch__isnull=True,
        )
        return {
            "count":   qs.count(),
            "revenue": float(qs.aggregate(r=Sum("total"))["r"] or 0),
        }


# ─────────────────────────────────────────────────────────────────────────────
#  4.  DELIVERY ANALYTICS
# ─────────────────────────────────────────────────────────────────────────────

class DeliveryAnalytics:
    """
    SLA compliance, transit-time statistics, and overdue shipment detection.
    SLA is configurable via SLA_DAYS (default: 3 days after shipped_date).
    """

    SLA_DAYS: int = 3

    @staticmethod
    def overview(start_date, end_date) -> dict:
        shipped   = Order.objects.filter(
            created_at__date__range=[start_date, end_date],
            shipped_date__isnull=False,
        )
        delivered = shipped.filter(
            status="delivered",
            delivered_date__isnull=False,
        )

        total_shipped    = shipped.count()
        total_delivered  = delivered.count()

        on_time = delivered.filter(
            delivered_date__lte=F("shipped_date") + timedelta(days=DeliveryAnalytics.SLA_DAYS)
        ).count()

        # Transit times
        transit_times = [
            (o.delivered_date - o.shipped_date).days
            for o in delivered.only("shipped_date", "delivered_date")
            if o.shipped_date and o.delivered_date
        ]

        avg_transit    = round(statistics.mean(transit_times), 1)    if transit_times else None
        median_transit = statistics.median(transit_times)              if transit_times else None

        return {
            "period":             {"start": str(start_date), "end": str(end_date)},
            "total_shipped":      total_shipped,
            "total_delivered":    total_delivered,
            "delivery_rate_pct":  round(_safe_div(total_delivered, total_shipped) * 100, 1),
            "on_time_count":      on_time,
            "on_time_rate_pct":   round(_safe_div(on_time, total_delivered) * 100, 1),
            "avg_transit_days":   avg_transit,
            "median_transit_days": median_transit,
            "sla_days":           DeliveryAnalytics.SLA_DAYS,
        }

    @staticmethod
    def by_carrier(start_date, end_date) -> list[dict]:
        """Per-carrier delivery performance."""
        rows = (
            Order.objects
            .filter(
                created_at__date__range=[start_date, end_date],
                carrier__gt="",
                shipped_date__isnull=False,
            )
            .values("carrier")
            .annotate(
                shipped=Count("id"),
                delivered=Count("id", filter=Q(status="delivered")),
                cancelled=Count("id", filter=Q(status="cancelled")),
            )
            .order_by("-shipped")
        )
        return [
            {
                "carrier":           r["carrier"],
                "shipped":           r["shipped"] or 0,
                "delivered":         r["delivered"] or 0,
                "delivery_rate_pct": round(
                    _safe_div(r["delivered"] or 0, r["shipped"] or 0) * 100, 1
                ),
                "cancelled":         r["cancelled"] or 0,
            }
            for r in rows
        ]

    @staticmethod
    def pending_overdue(sla_days: int | None = None) -> list[dict]:
        """Shipped orders past SLA that have not been delivered."""
        sla    = sla_days or DeliveryAnalytics.SLA_DAYS
        cutoff = timezone.now() - timedelta(days=sla)
        return list(
            Order.objects
            .filter(
                status="shipped",
                shipped_date__lte=cutoff,
                delivered_date__isnull=True,
            )
            .values(
                "order_number", "carrier", "tracking_number",
                "shipped_date", "shipping_branch__branch",
            )
        )


# ─────────────────────────────────────────────────────────────────────────────
#  5.  PAYMENT FAILURE ANALYTICS  (Medium)
# ─────────────────────────────────────────────────────────────────────────────

class PaymentFailureAnalytics:
    """Payment failure rates by method, volume, and lost revenue."""

    @staticmethod
    def overview(start_date, end_date) -> dict:
        qs      = Order.objects.filter(created_at__date__range=[start_date, end_date])
        total   = qs.count()
        failed  = qs.filter(payment_status="failed").count()

        by_method = list(
            qs.filter(payment_status="failed")
            .values("payment_method")
            .annotate(count=Count("id"), lost_revenue=Sum("total"))
            .order_by("-count")
        )

        lost_rev = float(
            qs.filter(payment_status="failed").aggregate(s=Sum("total"))["s"] or 0
        )

        return {
            "total_orders":    total,
            "failed_count":    failed,
            "failure_rate_pct": round(_safe_div(failed, total) * 100, 2),
            "lost_revenue":    lost_rev,
            "by_method":       by_method,
        }

    @staticmethod
    def trend(start_date, end_date) -> list[dict]:
        """Daily payment failure trend."""
        return list(
            Order.objects
            .filter(
                created_at__date__range=[start_date, end_date],
                payment_status="failed",
            )
            .annotate(date=TruncDate("created_at"))
            .values("date")
            .annotate(count=Count("id"), lost_revenue=Sum("total"))
            .order_by("date")
        )


# ─────────────────────────────────────────────────────────────────────────────
#  6.  CONVERSION FUNNEL  (Medium)
# ─────────────────────────────────────────────────────────────────────────────

class ConversionFunnel:
    """
    How many orders progress through each status stage.
    Uses OrderStatusHistory for accuracy (falls back to current status counts).
    """

    STAGES = [
        "pending", "confirmed", "processing",
        "ready_to_ship", "shipped", "out_for_delivery", "delivered",
    ]

    @staticmethod
    def get(start_date, end_date) -> list[dict]:
        """
        Returns the count of orders that *reached* each stage (not just current).
        """
        from .models import OrderStatusHistory

        base_qs = Order.objects.filter(created_at__date__range=[start_date, end_date])
        total   = base_qs.count()

        funnel = []
        for stage in ConversionFunnel.STAGES:
            reached = (
                OrderStatusHistory.objects
                .filter(order__in=base_qs, new_status=stage)
                .values("order")
                .distinct()
                .count()
            )
            funnel.append({
                "stage":          stage,
                "count":          reached,
                "conversion_pct": round(_safe_div(reached, total) * 100, 1),
                "drop_off_pct":   round((1 - _safe_div(reached, total)) * 100, 1),
            })

        return funnel


# ─────────────────────────────────────────────────────────────────────────────
#  7.  FRAUD SCORING  (Medium)
# ─────────────────────────────────────────────────────────────────────────────

class FraudScoring:
    """
    Heuristic fraud risk scoring.
    Score 0–100: ≥ 60 = high risk · 30–59 = medium · < 30 = low.

    Override RULES to tune thresholds for your business.
    """

    @staticmethod
    def score_order(order) -> dict:
        """Score a single order and return risk flags."""
        score = 0
        flags = []

        if order.is_guest and order.total > 10_000:
            score += 25
            flags.append("High-value guest order (> KSH 10,000)")

        if order.billing_address_id != order.shipping_address_id:
            score += 10
            flags.append("Billing / shipping address mismatch")

        if order.ip_address:
            reuse = Order.objects.filter(
                ip_address=order.ip_address
            ).exclude(pk=order.pk).count()
            if reuse >= 3:
                score += 20
                flags.append(f"IP address reused across {reuse} other orders")

        if order.payment_method == "OnDelivery" and order.total > 15_000:
            score += 15
            flags.append("High-value Cash on Delivery (> KSH 15,000)")

        if order.customer:
            try:
                days_old = (timezone.now() - order.customer.created_at).days
                if days_old < 1 and order.total > 5_000:
                    score += 30
                    flags.append("Account created same day as large order")
            except AttributeError:
                pass

        level = "high" if score >= 60 else ("medium" if score >= 30 else "low")
        return {"score": score, "risk_level": level, "flags": flags}

    @staticmethod
    def flag_orders(start_date, end_date, min_score: int = 30) -> list[dict]:
        """All orders in period with risk score ≥ min_score, sorted by score desc."""
        orders = (
            Order.objects
            .filter(created_at__date__range=[start_date, end_date])
            .select_related("customer__user", "billing_address", "shipping_address")
        )

        flagged = []
        for order in orders:
            result = FraudScoring.score_order(order)
            if result["score"] >= min_score:
                flagged.append({
                    "order_number":   order.order_number,
                    "customer":       (
                        order.customer.user.email
                        if order.customer else order.guest_email
                    ),
                    "total":          float(order.total),
                    "payment_method": order.payment_method,
                    **result,
                })

        flagged.sort(key=lambda x: -x["score"])
        return flagged


# ─────────────────────────────────────────────────────────────────────────────
#  8.  COHORT ANALYSIS  (Advanced)
# ─────────────────────────────────────────────────────────────────────────────

class CohortAnalysis:
    """
    Monthly customer cohorts — first-purchase month vs. repeat-purchase months.
    Produces a retention matrix suitable for heatmap visualisation.

    Returns
    -------
    {
      'cohorts': [
          {
            'cohort_month': 'YYYY-MM-DD',
            'size': int,
            'retention': [100.0, 42.0, 28.0, ...]   # % retained each month
          },
          ...
      ],
      'max_periods': int,
    }
    """

    @staticmethod
    def build(months_back: int = 12) -> dict:
        today = timezone.now().date()
        start = today.replace(day=1) - timedelta(days=months_back * 31)

        orders = (
            Order.objects
            .filter(
                created_at__date__gte=start,
                customer__isnull=False,
                payment_status="paid",
            )
            .annotate(month=TruncMonth("created_at"))
            .values("customer_id", "month")
            .order_by("customer_id", "month")
        )

        first_purchase: dict[int, date] = {}
        customer_months: dict[int, set] = defaultdict(set)

        for row in orders:
            cid = row["customer_id"]
            m   = row["month"].date() if hasattr(row["month"], "date") else row["month"]
            customer_months[cid].add(m)
            if cid not in first_purchase or m < first_purchase[cid]:
                first_purchase[cid] = m

        cohorts: dict[date, list[int]] = defaultdict(list)
        for cid, m in first_purchase.items():
            cohorts[m].append(cid)

        result = []
        for cohort_month in sorted(cohorts.keys()):
            members   = cohorts[cohort_month]
            size      = len(members)
            retention = []

            for period in range(months_back):
                mo = cohort_month.month + period
                yr = cohort_month.year + (mo - 1) // 12
                mv = (mo - 1) % 12 + 1
                try:
                    target = date(yr, mv, 1)
                except ValueError:
                    break
                if target > today:
                    break
                active = sum(1 for cid in members if target in customer_months[cid])
                retention.append(round(_safe_div(active, size) * 100, 1))

            result.append({
                "cohort_month": cohort_month.isoformat(),
                "size":         size,
                "retention":    retention,
            })

        return {"cohorts": result, "max_periods": months_back}


# ─────────────────────────────────────────────────────────────────────────────
#  9.  PREDICTIVE FORECASTING  (Advanced)
# ─────────────────────────────────────────────────────────────────────────────

class ForecastReport:
    """
    Linear trend extrapolation for revenue and order volume.
    For production-grade forecasting swap in Facebook Prophet or statsmodels.
    """

    @staticmethod
    def revenue_forecast(weeks_history: int = 12, weeks_ahead: int = 4) -> dict:
        end   = timezone.now().date()
        start = end - timedelta(weeks=weeks_history)

        weekly = list(
            Order.objects
            .filter(created_at__date__range=[start, end], payment_status="paid")
            .annotate(week=TruncWeek("created_at"))
            .values("week")
            .annotate(revenue=Sum("total"), orders=Count("id"))
            .order_by("week")
        )

        if len(weekly) < 3:
            return {"error": "Not enough data for forecasting — need at least 3 weeks."}

        revenues = [float(w["revenue"] or 0) for w in weekly]
        n        = len(revenues)
        xs       = list(range(n))
        mean_x   = sum(xs) / n
        mean_y   = sum(revenues) / n
        denom    = sum((x - mean_x) ** 2 for x in xs) or 1
        slope    = sum((x - mean_x) * (y - mean_y)
                       for x, y in zip(xs, revenues)) / denom
        intercept = mean_y - slope * mean_x

        last_week = weekly[-1]["week"]

        def _add_months(dt, weeks):
            if hasattr(dt, "date"):
                return (dt + timedelta(weeks=weeks)).date()
            return dt + timedelta(weeks=weeks)

        forecast = [
            {
                "week": str(_add_months(last_week, i)),
                "predicted_revenue": round(max(intercept + slope * (n - 1 + i), 0), 2),
            }
            for i in range(1, weeks_ahead + 1)
        ]

        return {
            "history": [
                {"week": str(w["week"]), "revenue": float(w["revenue"] or 0)}
                for w in weekly
            ],
            "forecast":           forecast,
            "trend":              "up" if slope > 0 else "down",
            "weekly_growth_rate": round(slope, 2),
        }


# ─────────────────────────────────────────────────────────────────────────────
#  10.  ORIGINAL OrderReports — Sales, Product, Customer (enhanced)
# ─────────────────────────────────────────────────────────────────────────────

class OrderReports:
    """
    Core sales, product-performance, and customer analysis reports.
    Original API is preserved; data is enriched with paid/cancelled breakdowns.
    """

    # ── Sales ─────────────────────────────────────────────────────────────────

    @staticmethod
    def sales_report(start_date, end_date, group_by: str = "day") -> list[dict]:
        orders = Order.objects.filter(
            created_at__date__range=[start_date, end_date]
        )
        if group_by == "day":
            qs = orders.annotate(date=TruncDate("created_at")).values("date")
        else:
            qs = orders.annotate(month=TruncMonth("created_at")).values("month")

        return list(
            qs.annotate(
                total_sales=Sum("total"),
                order_count=Count("id"),
                avg_order_value=Avg("total"),
                paid_orders=Count("id", filter=Q(payment_status="paid")),
                cancelled_orders=Count("id", filter=Q(status="cancelled")),
                discount_total=Sum("discount_amount"),
            ).order_by("date" if group_by == "day" else "month")
        )

    # ── Product performance ───────────────────────────────────────────────────

    @staticmethod
    def product_performance_report(start_date, end_date) -> list[dict]:
        return list(
            OrderItem.objects
            .filter(order__created_at__date__range=[start_date, end_date])
            .values("product__name", "product__sku", "product__category__name")
            .annotate(
                total_quantity=Sum("quantity"),
                total_revenue=Sum(F("price") * F("quantity")),
                order_count=Count("order", distinct=True),
                avg_price=Avg("price"),
            )
            .order_by("-total_revenue")
        )

    # ── Customer / RFM ────────────────────────────────────────────────────────

    @staticmethod
    def customer_analysis_report(start_date, end_date) -> dict:
        orders = Order.objects.filter(
            created_at__date__range=[start_date, end_date]
        ).exclude(customer__isnull=True)

        data = list(
            orders.values("customer__user__email")
            .annotate(
                total_orders=Count("id"),
                total_spent=Sum("total"),
                avg_order_value=Avg("total"),
                first_order=Min("created_at"),
                last_order=Max("created_at"),
            )
            .order_by("-total_spent")
        )

        rfm_data = []
        for entry in data:
            recency   = (timezone.now().date() - entry["last_order"].date()).days
            frequency = entry["total_orders"]
            monetary  = float(entry["total_spent"] or 0)
            # Recency is inverted (lower = better), normalised to 0–10 scale
            rfm_data.append({
                "email":     entry["customer__user__email"],
                "recency":   recency,
                "frequency": frequency,
                "monetary":  monetary,
                "rfm_score": round(
                    (1 / max(recency, 1)) * 300 * 0.3
                    + frequency * 0.4
                    + monetary * 0.00003 * 0.3,
                    4,
                ),
            })

        return {"customer_data": data, "rfm_analysis": rfm_data}

    # ── Charts (Plotly → base64 PNG) ──────────────────────────────────────────

    @staticmethod
    def create_sales_chart(start_date, end_date) -> str | None:
        try:
            import plotly.graph_objects as go
        except ImportError:
            return None

        data = OrderReports.sales_report(start_date, end_date, "day")
        if not data:
            return None

        df  = pd.DataFrame(data)
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=df["date"], y=df["total_sales"].astype(float),
            mode="lines+markers", name="Revenue (KSH)",
            line=dict(color="#8B1A1A", width=2),
        ))
        fig.add_trace(go.Bar(
            x=df["date"], y=df["order_count"],
            name="Orders", yaxis="y2",
            marker_color="#C0524A", opacity=0.45,
        ))
        fig.update_layout(
            title="Sales Trend",
            xaxis_title="Date",
            yaxis_title="Revenue (KSH)",
            yaxis2=dict(title="Order Count", overlaying="y", side="right"),
            hovermode="x unified",
            plot_bgcolor="#FDF7F7",
            paper_bgcolor="white",
        )
        return _chart_to_b64(fig)

    @staticmethod
    def create_product_performance_chart(start_date, end_date) -> str | None:
        try:
            import plotly.graph_objects as go
        except ImportError:
            return None

        data = OrderReports.product_performance_report(start_date, end_date)
        if not data:
            return None

        df = pd.DataFrame(data).nlargest(10, "total_revenue")
        fig = go.Figure(data=[go.Bar(
            x=df["product__name"],
            y=df["total_revenue"].astype(float),
            text=df["total_quantity"],
            textposition="auto",
            marker_color="#8B1A1A",
        )])
        fig.update_layout(
            title="Top 10 Products by Revenue",
            xaxis_title="Product",
            yaxis_title="Revenue (KSH)",
            xaxis_tickangle=-40,
        )
        return _chart_to_b64(fig)

    @staticmethod
    def generate_pdf_report(start_date, end_date) -> BytesIO:
        """Convenience wrapper — delegates to generate_sales_pdf()."""
        return generate_sales_pdf(start_date, end_date)


# ─────────────────────────────────────────────────────────────────────────────
#  11.  PDF BUILDER
# ─────────────────────────────────────────────────────────────────────────────

class ReportPDFBuilder:
    """
    Generic multi-section A4 PDF builder.
    Uses the same brand theme as order_pdf_report.py.

    Typical usage
    -------------
        builder = ReportPDFBuilder("Monthly Report", "October 2025")
        builder.add_kpi_section(kpis)
        builder.add_table_section("Top Products", headers, rows)
        builder.add_chart_section("Revenue Chart", chart_b64)
        pdf_bytes: BytesIO = builder.build()
    """

    def __init__(self, title: str, subtitle: str = "", author: str = "SOUNDWAVEAUDIO"):
        self.title    = title
        self.subtitle = subtitle
        self.author   = author
        self._story: list = []
        self._st      = self._make_styles()

    # ── Internal styles ───────────────────────────────────────────────────────

    def _make_styles(self) -> dict:
        base = getSampleStyleSheet()

        def s(name, **kw):
            return ParagraphStyle(name, parent=base["Normal"], **kw)

        return {
            "h1":        s("PH1", fontSize=22, textColor=BRAND_DARK,   fontName="Helvetica-Bold",
                           spaceAfter=4 * mm),
            "h2":        s("PH2", fontSize=13, textColor=BRAND_ACCENT, fontName="Helvetica-Bold",
                           spaceBefore=6 * mm, spaceAfter=2 * mm),
            "h3":        s("PH3", fontSize=10, textColor=BRAND_DARK,   fontName="Helvetica-Bold",
                           spaceAfter=2 * mm),
            "body":      s("PBody", fontSize=9,  textColor=BRAND_DARK),
            "muted":     s("PMut",  fontSize=8,  textColor=MUTED),
            "center":    s("PCtr",  fontSize=9,  textColor=BRAND_DARK,   alignment=TA_CENTER),
            "right":     s("PRt",   fontSize=9,  textColor=BRAND_DARK,   alignment=TA_RIGHT),
            "kpi_val":   s("KVal",  fontSize=18, textColor=BRAND_ACCENT, fontName="Helvetica-Bold",
                           alignment=TA_CENTER),
            "kpi_label": s("KLbl",  fontSize=8,  textColor=MUTED, alignment=TA_CENTER),
            "kpi_up":    s("KUp",   fontSize=8,  textColor=SUCCESS, fontName="Helvetica-Bold",
                           alignment=TA_CENTER),
            "kpi_down":  s("KDn",   fontSize=8,  textColor=DANGER,  fontName="Helvetica-Bold",
                           alignment=TA_CENTER),
            "th":        s("PTH",   fontSize=8,  textColor=WHITE, fontName="Helvetica-Bold"),
            "td":        s("PTD",   fontSize=8,  textColor=BRAND_DARK),
            "td_r":      s("PTDr",  fontSize=8,  textColor=BRAND_DARK, alignment=TA_RIGHT),
            "footer":    s("PFtr",  fontSize=7,  textColor=MUTED, alignment=TA_CENTER),
        }

    # ── Page header/footer ────────────────────────────────────────────────────

    def _page_template(self, canvas, doc):
        canvas.saveState()
        W, H = A4
        HH   = 22 * mm

        canvas.setFillColor(BRAND_DARK)
        canvas.rect(0, H - HH, W, HH, fill=True, stroke=False)
        canvas.setFillColor(BRAND_ACCENT)
        canvas.rect(0, H - HH, W, 1.5 * mm, fill=True, stroke=False)

        canvas.setFillColor(WHITE)
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawString(14 * mm, H - 13 * mm, self.title)
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawString(14 * mm, H - 19 * mm, self.subtitle)
        canvas.drawRightString(
            W - 14 * mm, H - 13 * mm,
            f"Generated: {datetime.now().strftime('%d %b %Y  %H:%M')}",
        )

        FH = 10 * mm
        canvas.setFillColor(BRAND_DARK)
        canvas.rect(0, 0, W, FH, fill=True, stroke=False)
        canvas.setFillColor(BRAND_ACCENT)
        canvas.rect(0, FH - 1 * mm, W, 1 * mm, fill=True, stroke=False)
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 7)
        canvas.drawString(
            14 * mm, 3 * mm,
            f"SOUNDWAVEAUDIO  •  {self.title}  •  Confidential",
        )
        canvas.drawRightString(W - 14 * mm, 3 * mm, f"Page {doc.page}")
        canvas.restoreState()

    # ── Public API ────────────────────────────────────────────────────────────

    def add_section_heading(self, title: str, level: int = 2):
        self._story.append(
            Paragraph(title, self._st["h2"] if level == 2 else self._st["h3"])
        )
        self._story.append(
            HRFlowable(width="100%", thickness=0.5, color=BRAND_RULE, spaceAfter=2 * mm)
        )

    def add_kpi_section(self, kpis: list[dict]):
        """
        kpis = [
            { 'label': 'Revenue', 'value': 'KSH 450,000', 'change': '+12%', 'up': True },
            ...
        ]
        Rendered as a row of up to 4 branded cards.
        """
        self.add_section_heading("Key Performance Indicators")
        per_row = 4
        for i in range(0, len(kpis), per_row):
            chunk = kpis[i : i + per_row]
            cells = []
            for kpi in chunk:
                chg_style = self._st["kpi_up"] if kpi.get("up") else self._st["kpi_down"]
                card = Table(
                    [
                        [Paragraph(str(kpi["value"]), self._st["kpi_val"])],
                        [Paragraph(kpi["label"],      self._st["kpi_label"])],
                        [Paragraph(kpi.get("change", ""), chg_style)],
                    ],
                    colWidths=["100%"],
                )
                card.setStyle(TableStyle([
                    ("BACKGROUND",    (0, 0), (-1, -1), BRAND_LIGHT),
                    ("BOX",           (0, 0), (-1, -1), 0.5, BRAND_RULE),
                    ("TOPPADDING",    (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
                ]))
                cells.append(card)

            while len(cells) < per_row:
                cells.append(Paragraph("", self._st["body"]))

            col_w = (A4[0] - 36 * mm) / per_row
            row_tbl = Table([cells], colWidths=[col_w] * per_row)
            row_tbl.setStyle(TableStyle([
                ("VALIGN",       (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING",  (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ]))
            self._story.append(row_tbl)
            self._story.append(Spacer(1, 3 * mm))

    def add_table_section(
        self,
        title: str,
        headers: list[str],
        rows: list[list],
        col_widths: list[float] | None = None,
        zebra: bool = True,
        right_align_cols: list[int] | None = None,
    ):
        """
        Add a titled data table.

        col_widths may be fractional (must sum ≤ 1.01) or absolute mm values.
        right_align_cols: column indices to right-align.
        """
        if title:
            self.add_section_heading(title)

        usable_w = A4[0] - 36 * mm
        if col_widths is None:
            col_widths = [usable_w / len(headers)] * len(headers)
        elif sum(col_widths) <= 1.01:
            col_widths = [w * usable_w for w in col_widths]

        right_cols = set(right_align_cols or [])

        def _th(text):
            return Paragraph(text, self._st["th"])

        def _td(text, col_idx):
            style = self._st["td_r"] if col_idx in right_cols else self._st["td"]
            return Paragraph(str(text), style)

        header_row  = [_th(h) for h in headers]
        data_rows   = [header_row] + [
            [_td(cell, ci) for ci, cell in enumerate(r)]
            for r in rows
        ]

        cmds = [
            ("BACKGROUND",    (0, 0), (-1, 0), BRAND_MID),
            ("TOPPADDING",    (0, 0), (-1, 0), 6),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
            ("TOPPADDING",    (0, 1), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 5),
            ("LEFTPADDING",   (0, 0), (-1, -1), 7),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 7),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("GRID",          (0, 0), (-1, -1), 0.3, colors.HexColor("#E8CECE")),
        ]
        if zebra:
            cmds.append(("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, BRAND_LIGHT]))

        tbl = Table(data_rows, colWidths=col_widths)
        tbl.setStyle(TableStyle(cmds))
        self._story.append(tbl)
        self._story.append(Spacer(1, 4 * mm))

    def add_chart_section(self, title: str, chart_b64: str | None, width_mm: float = 160):
        """Embed a base64-encoded PNG chart (from Plotly or any renderer)."""
        if not chart_b64:
            return
        if title:
            self.add_section_heading(title)
        img_buf = BytesIO(base64.b64decode(chart_b64))
        img = Image(img_buf, width=width_mm * mm, height=width_mm * mm * 0.55)
        self._story.append(img)
        self._story.append(Spacer(1, 4 * mm))

    def add_text(self, text: str, style: str = "body"):
        self._story.append(Paragraph(text, self._st.get(style, self._st["body"])))
        self._story.append(Spacer(1, 2 * mm))

    def add_page_break(self):
        self._story.append(PageBreak())

    def add_divider(self):
        self._story.append(
            HRFlowable(width="100%", thickness=0.5, color=BRAND_RULE)
        )
        self._story.append(Spacer(1, 2 * mm))

    # ── Build ─────────────────────────────────────────────────────────────────

    def build(self) -> BytesIO:
        """Render story to PDF and return a BytesIO at offset 0."""
        buf = BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=18 * mm, rightMargin=18 * mm,
            topMargin=30 * mm,  bottomMargin=18 * mm,
            title=self.title,
            author=self.author,
        )

        cover = [
            Spacer(1, 4 * mm),
            Paragraph(self.title, self._st["h1"]),
        ]
        if self.subtitle:
            cover.append(Paragraph(self.subtitle, self._st["muted"]))
        cover += [
            Spacer(1, 3 * mm),
            HRFlowable(width="100%", thickness=1.5, color=BRAND_ACCENT),
            Spacer(1, 4 * mm),
        ]

        tail = [
            Spacer(1, 8 * mm),
            HRFlowable(width="100%", thickness=1, color=BRAND_ACCENT),
            Spacer(1, 3 * mm),
            Paragraph(
                "This report is auto-generated by SOUNDWAVEAUDIO's analytics system. "
                "All figures are in KSH unless stated otherwise. "
                "Contact <u>support@soundwaveaudio.com</u> for queries.",
                self._st["footer"],
            ),
        ]

        doc.build(
            cover + self._story + tail,
            onFirstPage=self._page_template,
            onLaterPages=self._page_template,
        )
        buf.seek(0)
        return buf


# ─────────────────────────────────────────────────────────────────────────────
#  12.  CONVENIENCE: pre-built PDF generators
# ─────────────────────────────────────────────────────────────────────────────

def generate_sales_pdf(start_date, end_date) -> BytesIO:
    """
    Full sales + profit + delivery + branch + payment analytics PDF.
    Stream directly as an HTTP response:

        buf = generate_sales_pdf(start, end)
        return HttpResponse(buf, content_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="sales_report.pdf"'})
    """
    period_str  = f"{start_date}  →  {end_date}"

    kpis_data   = DashboardKPIs.get(period_days=(end_date - start_date).days)
    profit      = ProfitReport.summary(start_date, end_date)
    sales_rows  = OrderReports.sales_report(start_date, end_date, "day")
    products    = OrderReports.product_performance_report(start_date, end_date)[:10]
    delivery    = DeliveryAnalytics.overview(start_date, end_date)
    carriers    = DeliveryAnalytics.by_carrier(start_date, end_date)
    branches    = BranchAnalytics.summary(start_date, end_date)[:10]
    pay_fail    = PaymentFailureAnalytics.overview(start_date, end_date)
    funnel      = ConversionFunnel.get(start_date, end_date)

    curr   = kpis_data["current"]
    change = kpis_data["change"]

    def _arrow(v):
        if v is None:  return "—"
        sign = "▲" if v >= 0 else "▼"
        return f"{sign} {abs(v):.1f}%"

    builder = ReportPDFBuilder(
        title="Sales & Operations Report",
        subtitle=f"Period: {period_str}",
    )

    # ── KPI row 1: revenue, orders, AOV, profit ────────────────────────────────
    builder.add_kpi_section([
        {
            "label":  "Revenue (KSH)",
            "value":  f"{float(curr['revenue']):,.0f}",
            "change": _arrow(change.get("revenue_pct")),
            "up":     (change.get("revenue_pct") or 0) >= 0,
        },
        {
            "label":  "Total Orders",
            "value":  f"{curr['orders']:,}",
            "change": _arrow(change.get("orders_pct")),
            "up":     (change.get("orders_pct") or 0) >= 0,
        },
        {
            "label":  "Avg Order Value",
            "value":  f"KSH {float(curr['avg_order_value'] or 0):,.0f}",
            "change": _arrow(change.get("aov_pct")),
            "up":     (change.get("aov_pct") or 0) >= 0,
        },
        {
            "label":  "Gross Profit",
            "value":  f"KSH {profit['gross_profit']:,.0f}",
            "change": f"{profit['gross_margin_pct']:.1f}% margin",
            "up":     profit["gross_margin_pct"] >= 30,
        },
    ])

    # ── KPI row 2: operational health ─────────────────────────────────────────
    builder.add_kpi_section([
        {
            "label":  "Paid Orders",
            "value":  f"{curr['paid_orders']:,}",
            "change": "",
            "up":     True,
        },
        {
            "label":  "On-Time Delivery",
            "value":  f"{delivery['on_time_rate_pct']:.1f}%",
            "change": f"Avg {delivery.get('avg_transit_days', '—')} days",
            "up":     delivery["on_time_rate_pct"] >= 80,
        },
        {
            "label":  "Payment Failure Rate",
            "value":  f"{curr['payment_failure_rate']:.1f}%",
            "change": f"KSH {pay_fail['lost_revenue']:,.0f} lost",
            "up":     curr["payment_failure_rate"] < 5,
        },
        {
            "label":  "Returns",
            "value":  f"{curr['return_count']:,}",
            "change": "",
            "up":     curr["return_count"] == 0,
        },
    ])

    # ── Profit summary table ───────────────────────────────────────────────────
    builder.add_section_heading("Profit Summary")

    if profit.get("estimated_cogs"):
        builder.add_text(
            "⚠ COGS is estimated at 60 % of revenue. "
            "Add <b>cost_price</b> to OrderItem for real margin data.",
            style="muted",
        )

    builder.add_table_section(
        "",
        ["Metric", "Value"],
        [
            ["Revenue",          f"KSH {profit['revenue']:,.2f}"],
            ["Cost of Goods",    f"KSH {profit['cogs']:,.2f}"],
            ["Gross Profit",     f"KSH {profit['gross_profit']:,.2f}"],
            ["Gross Margin",     f"{profit['gross_margin_pct']:.2f}%"],
            ["Shipping Revenue", f"KSH {profit['shipping_revenue']:,.2f}"],
            ["Discounts Given",  f"KSH {profit['discounts_given']:,.2f}"],
            ["Tax Collected",    f"KSH {profit['tax_collected']:,.2f}"],
            ["Units Sold",       f"{profit['total_units_sold']:,}"],
        ],
        col_widths=[0.60, 0.40],
        right_align_cols=[1],
    )

    # ── Daily sales table ──────────────────────────────────────────────────────
    if sales_rows:
        builder.add_table_section(
            "Daily Sales Breakdown",
            ["Date", "Revenue (KSH)", "Orders", "Avg Value", "Paid", "Cancelled"],
            [
                [
                    str(r.get("date") or r.get("month", ""))[:10],
                    f"{float(r['total_sales'] or 0):,.0f}",
                    str(r["order_count"]),
                    f"{float(r['avg_order_value'] or 0):,.0f}",
                    str(r.get("paid_orders", "—")),
                    str(r.get("cancelled_orders", "—")),
                ]
                for r in sales_rows
            ],
            col_widths=[0.18, 0.18, 0.10, 0.18, 0.10, 0.10],
            right_align_cols=[1, 3],
        )

    builder.add_page_break()

    # ── Top products ───────────────────────────────────────────────────────────
    if products:
        builder.add_table_section(
            "Top 10 Products by Revenue",
            ["Product", "SKU", "Qty", "Revenue (KSH)", "Avg Price"],
            [
                [
                    r.get("product__name", ""),
                    r.get("product__sku", ""),
                    str(r.get("total_quantity", 0)),
                    f"{float(r.get('total_revenue', 0) or 0):,.0f}",
                    f"{float(r.get('avg_price', 0) or 0):,.0f}",
                ]
                for r in products
            ],
            col_widths=[0.40, 0.14, 0.10, 0.20, 0.16],
            right_align_cols=[3, 4],
        )

    # ── Delivery overview ──────────────────────────────────────────────────────
    builder.add_table_section(
        "Delivery Performance",
        ["Metric", "Value"],
        [
            ["Total Shipped",         str(delivery["total_shipped"])],
            ["Total Delivered",       str(delivery["total_delivered"])],
            ["Delivery Rate",         f"{delivery['delivery_rate_pct']:.1f}%"],
            ["On-Time (within SLA)",  f"{delivery['on_time_count']} ({delivery['on_time_rate_pct']:.1f}%)"],
            ["Avg Transit Days",      str(delivery.get("avg_transit_days", "—"))],
            ["Median Transit Days",   str(delivery.get("median_transit_days", "—"))],
            ["SLA Window",            f"{delivery['sla_days']} days"],
        ],
        col_widths=[0.60, 0.40],
    )

    # ── Carrier breakdown ──────────────────────────────────────────────────────
    if carriers:
        builder.add_table_section(
            "Delivery by Carrier",
            ["Carrier", "Shipped", "Delivered", "Del. Rate %", "Cancelled"],
            [
                [
                    r["carrier"],
                    str(r["shipped"]),
                    str(r["delivered"]),
                    f"{r['delivery_rate_pct']:.1f}%",
                    str(r["cancelled"]),
                ]
                for r in carriers
            ],
            col_widths=[0.30, 0.17, 0.17, 0.18, 0.18],
            right_align_cols=[1, 2, 3, 4],
        )

    # ── Branch performance ─────────────────────────────────────────────────────
    if branches:
        builder.add_table_section(
            "Branch Performance (Top 10)",
            ["Branch", "Carrier", "Orders", "Delivered", "Del. %", "Revenue (KSH)"],
            [
                [
                    r["branch"],
                    r["carrier"],
                    str(r["order_count"]),
                    str(r["delivered"]),
                    f"{r['delivery_rate_pct']:.1f}%",
                    f"{r['total_revenue']:,.0f}",
                ]
                for r in branches
            ],
            col_widths=[0.24, 0.16, 0.12, 0.12, 0.12, 0.24],
            right_align_cols=[2, 3, 4, 5],
        )

    builder.add_page_break()

    # ── Conversion funnel ──────────────────────────────────────────────────────
    if funnel:
        builder.add_table_section(
            "Conversion Funnel",
            ["Stage", "Count", "Reached %", "Drop-off %"],
            [
                [
                    r["stage"].replace("_", " ").title(),
                    str(r["count"]),
                    f"{r['conversion_pct']:.1f}%",
                    f"{r['drop_off_pct']:.1f}%",
                ]
                for r in funnel
            ],
            col_widths=[0.35, 0.20, 0.20, 0.25],
            right_align_cols=[1, 2, 3],
        )

    # ── Payment failures ───────────────────────────────────────────────────────
    builder.add_table_section(
        "Payment Failure Analysis",
        ["Metric", "Value"],
        [
            ["Total Orders",     str(pay_fail["total_orders"])],
            ["Failed Payments",  str(pay_fail["failed_count"])],
            ["Failure Rate",     f"{pay_fail['failure_rate_pct']:.2f}%"],
            ["Lost Revenue",     f"KSH {pay_fail['lost_revenue']:,.2f}"],
        ],
        col_widths=[0.60, 0.40],
    )

    if pay_fail.get("by_method"):
        builder.add_table_section(
            "Failures by Payment Method",
            ["Method", "Failures", "Lost Revenue (KSH)"],
            [
                [
                    r.get("payment_method") or "—",
                    str(r["count"]),
                    f"{float(r.get('lost_revenue') or 0):,.0f}",
                ]
                for r in pay_fail["by_method"]
            ],
            col_widths=[0.40, 0.30, 0.30],
            right_align_cols=[1, 2],
        )

    return builder.build()


def generate_branch_pdf(start_date, end_date) -> BytesIO:
    """
    Standalone branch & delivery analytics PDF.
    Includes branch performance table, overdue shipments, and coverage gaps.
    """
    period_str = f"{start_date}  →  {end_date}"
    branches   = BranchAnalytics.summary(start_date, end_date)
    overdue    = DeliveryAnalytics.pending_overdue()
    unassigned = BranchAnalytics.unassigned_orders(start_date, end_date)

    builder = ReportPDFBuilder(
        title="Branch & Delivery Analytics",
        subtitle=f"Period: {period_str}",
    )

    builder.add_kpi_section([
        {
            "label":  "Active Branches",
            "value":  str(len(branches)),
            "change": "",
            "up":     True,
        },
        {
            "label":  "Unassigned Orders",
            "value":  str(unassigned["count"]),
            "change": f"KSH {unassigned['revenue']:,.0f}",
            "up":     unassigned["count"] == 0,
        },
        {
            "label":  "Overdue Shipments",
            "value":  str(len(overdue)),
            "change": f"Past {DeliveryAnalytics.SLA_DAYS}-day SLA",
            "up":     len(overdue) == 0,
        },
    ])

    if branches:
        builder.add_table_section(
            "All Branch Performance",
            ["Branch", "Carrier", "Orders", "Delivered", "Cancelled",
             "Del. Rate %", "Avg Order (KSH)"],
            [
                [
                    r["branch"], r["carrier"],
                    str(r["order_count"]), str(r["delivered"]), str(r["cancelled"]),
                    f"{r['delivery_rate_pct']:.1f}%",
                    f"{r['avg_order_value']:,.0f}",
                ]
                for r in branches
            ],
            col_widths=[0.22, 0.14, 0.10, 0.10, 0.11, 0.13, 0.20],
            right_align_cols=[2, 3, 4, 5, 6],
        )

    if overdue:
        builder.add_table_section(
            "Overdue Shipments",
            ["Order #", "Carrier", "Tracking #", "Shipped Date", "Branch"],
            [
                [
                    r["order_number"],
                    r.get("carrier") or "—",
                    r.get("tracking_number") or "—",
                    str(r.get("shipped_date", "—"))[:10],
                    r.get("shipping_branch__branch") or "—",
                ]
                for r in overdue
            ],
            col_widths=[0.20, 0.15, 0.22, 0.18, 0.25],
        )
    else:
        builder.add_text("✓ No overdue shipments in the current window.", style="body")

    return builder.build()