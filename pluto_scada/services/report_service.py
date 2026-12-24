"""
Industrial Reporting & Printing Engine:
Supports all 18 required factory reports with Date/Customer/Recipe/Batch/WorkOrder filtering,
Arabic RTL & English LTR, A4 PDF generation (ReportLab + BiDi), Excel (.xlsx), and Printable A4 HTML Ticket.
"""

from __future__ import annotations

import html
import io
from datetime import datetime, timezone
from typing import Any

import arabic_reshaper
from bidi.algorithm import get_display
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.services.oee_service import _hm
from pluto_scada.timeutil import local_now
from pluto_scada.config import resolve_arabic_fonts
from pluto_scada.db.models import (
    AlarmHistory,
    BatchConsumption,
    Customer,
    DeliveryOrder,
    Equipment,
    EventHistory,
    FinishedProduct,
    FinishedProductStock,
    Material,
    ProductionBatch,
    RawMaterialReceipt,
    RawMaterialStock,
    Recipe,
    Shift,
    SystemSetting,
    WorkOrder,
)
from pathlib import Path as _Path

WEB_DIR = _Path(__file__).resolve().parents[1] / "web_ui"

from pluto_scada.services.branding import (
    PLUTO_LOGO_MARK_SRC,
    PLUTO_SALES_PHONE,
    PLUTO_COPYRIGHT_YEAR,
    credit_css,
    credit_html,
)

REPORT_CATALOG: list[dict[str, str]] = [
    {"code": "batch_production", "ar": "1. تقرير إنتاج الباتشات التفصيلي", "en": "1. Batch Production Report"},
    {"code": "batch_weight_ticket", "ar": "2. شهادة / تيكت وزن الباتشة (Batch Weight Ticket)", "en": "2. Detailed Batch Weight Ticket"},
    {"code": "daily_production", "ar": "3. تقرير الإنتاج اليومي", "en": "3. Daily Production Report"},
    {"code": "monthly_production", "ar": "4. تقرير الإنتاج الشهري", "en": "4. Monthly Production Report"},
    {"code": "shift_production", "ar": "5. تقرير إنتاج الورديات", "en": "5. Shift Production Report"},
    {"code": "customer_production", "ar": "6. كشف إنتاج عميل", "en": "6. Customer Production Statement"},
    {"code": "customer_delivery", "ar": "7. كشف تسليمات ومسحوبات عميل", "en": "7. Customer Delivery Statement"},
    {"code": "raw_material_receiving", "ar": "8. تقرير استلام الخامات الواردة", "en": "8. Raw Material Receiving Report"},
    {"code": "raw_material_consumption", "ar": "9. تقرير استهلاك الخامات الفعلي", "en": "9. Raw Material Consumption Report"},
    {"code": "inventory_balance", "ar": "10. تقرير أرصدة وتقييم مخازن الخامات", "en": "10. Inventory Balance Report"},
    {"code": "finished_product", "ar": "11. تقرير مخزون وحركة المنتج التام", "en": "11. Finished Product Report"},
    {"code": "recipe_cost", "ar": "12. تقرير تكاليف التركيبات", "en": "12. Recipe Cost Report"},
    {"code": "weight_accuracy", "ar": "13. تقرير دقة الميزان وانحراف الأوزان", "en": "13. Weight Accuracy Report"},
    {"code": "oil_consumption", "ar": "14. تقرير استهلاك وتشغيل مضخة الزيت", "en": "14. Oil Consumption Report"},
    {"code": "alarm_event", "ar": "15. تقرير الإنذارات وسجل الأحداث", "en": "15. Alarm & Event Report"},
    {"code": "machine_operating_hours", "ar": "16. تقرير ساعات تشغيل المعدات", "en": "16. Machine Operating Hours Report"},
    {"code": "production_downtime", "ar": "17. تقرير التوقفات والأعطال", "en": "17. Production Downtime Report"},
    {"code": "work_order_completion", "ar": "18. تقرير إنجاز أوامر التشغيل", "en": "18. Work Order Completion Report"},
    {"code": "raw_material_overview", "ar": "19. أرصدة الخامات والإضافات وقيمة المخزون", "en": "19. Raw Material & Additives Overview"},
    {"code": "produced_not_sold", "ar": "20. المُنتج ولم يُبع (الرصيد بالمخزن)", "en": "20. Produced but Not Sold"},
    {"code": "additives_breakdown", "ar": "21. تفصيل الإضافات اليدوية لكل باتشة", "en": "21. Manual Additives Breakdown"},
    {"code": "finished_valuation", "ar": "22. تقييم مخزون المنتج التام (دفترية / سوقية)", "en": "22. Finished Goods Valuation (Book vs Market)"},
]

_FONTS_REGISTERED = False


def _ensure_pdf_fonts() -> tuple[str, str]:
    global _FONTS_REGISTERED
    reg_path, bold_path = resolve_arabic_fonts()
    if not reg_path:
        return "Helvetica", "Helvetica-Bold"
    if not _FONTS_REGISTERED:
        pdfmetrics.registerFont(TTFont("PlutoArabic", reg_path))
        pdfmetrics.registerFont(TTFont("PlutoArabicBold", bold_path or reg_path))
        _FONTS_REGISTERED = True
    return "PlutoArabic", "PlutoArabicBold"


def _rtl_line(parts: list[Any], sep: str = " · ") -> str:
    """سطر عربي/أرقام مختلط: كل جزء يُعالج وحده ثم تُعكس الأجزاء لترتيبها البصري.

    ``get_display`` يعكس أي مجموعة أرقام تحتوي شُرَطة (مثل ``123-456``) فتُطبع
    ``456-123``؛ لذلك نُخرج الأرقام والشيفرات كأجزاء مستقلة لا تُمَس.
    """
    rendered = [
        _rtl(str(part)) if any("\u0600" <= ch <= "\u06FF" for ch in str(part)) else str(part)
        for part in parts
        if str(part or "").strip()
    ]
    return sep.join(reversed(rendered))


def _rtl(text: Any) -> str:
    s = "" if text is None else str(text)
    if not s:
        return ""
    # Reshape & reorder only if string contains Arabic letters
    if any("\u0600" <= ch <= "\u06FF" for ch in s):
        try:
            reshaped = arabic_reshaper.reshape(s)
            return get_display(reshaped)
        except Exception:
            return s
    return s


def _get_factory_header(session: Session) -> dict[str, str]:
    """هوية المصنع من الإعدادات فقط — لا نكتب اسم مصنع لم يكتبه صاحب المصنع.

    عند ترك الحقول فارغة يظهر «المصنع» فقط — اسم المطوّر لا يدخل الترويسة أبداً، ويأتي كل ما عداه من
    شاشة «إعدادات النظام → بيانات المصنع والترويسة».
    """
    rows = {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}
    return {
        "name_ar": (rows.get("factory_name_ar") or "").strip() or "المصنع",
        "name_en": (rows.get("factory_name_en") or "").strip(),
        "address": rows.get("factory_address", ""),
        "phone": rows.get("factory_phone", ""),
        "tax_id": rows.get("factory_tax_id", ""),
        "line_code": rows.get("production_line_code", "LINE-1"),
        "currency": rows.get("currency_symbol", "EGP"),
    }


def build_report_dataset(
    session: Session,
    report_code: str,
    *,
    lang: str = "ar",
    date_from: str | None = None,
    date_to: str | None = None,
    customer_id: int | None = None,
    recipe_id: int | None = None,
    batch_id: int | None = None,
    work_order_id: int | None = None,
    include_simulated: bool = False,
) -> dict[str, Any]:
    """Query live relational database to assemble structured columns, rows & summary for any of the 21 reports."""
    ar = lang.lower() != "en"
    meta_map = {m["code"]: m for m in REPORT_CATALOG}
    if report_code not in meta_map:
        raise ValueError(f"Unknown report code: {report_code}")

    title = meta_map[report_code]["ar" if ar else "en"]
    factory = _get_factory_header(session)
    sim_val = bool(include_simulated)

    def _batch_query():
        q = select(ProductionBatch).where(ProductionBatch.is_simulated == sim_val)
        if date_from:
            q = q.where(ProductionBatch.production_date >= date_from[:10])
        if date_to:
            q = q.where(ProductionBatch.production_date <= date_to[:10])
        if customer_id:
            q = q.where(ProductionBatch.customer_id == customer_id)
        if recipe_id:
            q = q.where(ProductionBatch.recipe_id == recipe_id)
        if batch_id:
            q = q.where(ProductionBatch.id == batch_id)
        if work_order_id:
            q = q.where(ProductionBatch.work_order_id == work_order_id)
        return q.order_by(ProductionBatch.id.desc())

    columns: list[str] = []
    rows: list[list[Any]] = []
    summary: dict[str, Any] = {}
    ticket_payload: dict[str, Any] | None = None

    if report_code in ("batch_production", "batch_weight_ticket"):
        batches = session.scalars(_batch_query()).all()
        columns = (
            ["رقم الباتشة", "التاريخ", "البدء", "الانتهاء", "العميل", "أمر الشغل", "التركيبة", "المطلوب (كجم)", "الفعلي (كجم)", "الفرق (كجم)", "الزيت (ث/كجم)", "الخلط (ث)", "الحالة"]
            if ar
            else ["Batch #", "Date", "Start", "End", "Customer", "Work Order", "Recipe", "Target (kg)", "Actual (kg)", "Diff (kg)", "Oil (s/kg)", "Mix (s)", "Status"]
        )
        tot_t, tot_a = 0.0, 0.0
        for b in batches:
            diff = round(b.weights.weight_error_kg, 2) if b.weights else round(b.actual_output_weight_kg - b.target_weight_kg, 2)
            oil_str = (
                f"{b.actual_oil_duration_s}s" + (f" / {round(b.oil_quantity_kg, 2)}kg" if b.oil_quantity_kg is not None else "")
                if b.oil_enabled
                else ("بدون" if ar else "OFF")
            )
            rows.append([
                b.batch_number,
                b.production_date,
                b.started_at.strftime("%H:%M:%S") if b.started_at else "-",
                b.ended_at.strftime("%H:%M:%S") if b.ended_at else "-",
                b.customer.name if b.customer else "-",
                b.work_order.order_number if b.work_order else "-",
                b.recipe.name if b.recipe else "-",
                round(b.target_weight_kg, 2),
                round(b.actual_output_weight_kg, 2),
                diff,
                oil_str,
                b.actual_mix_time_s,
                b.status,
            ])
            if b.status == "COMPLETED":
                tot_t += b.target_weight_kg
                tot_a += b.actual_output_weight_kg

        summary = {
            "total_batches": len(batches),
            "total_target_kg": round(tot_t, 2),
            "total_actual_kg": round(tot_a, 2),
        }

        if report_code == "batch_weight_ticket" and batches:
            b0 = batches[0]
            w0 = b0.weights
            ticket_payload = {
                "factory": factory,
                "is_simulated": b0.is_simulated,
                "batch_number": b0.batch_number,
                "batch_uid": b0.batch_uid,
                "production_line": b0.production_line,
                "date": b0.production_date,
                "start_time": b0.started_at.strftime("%H:%M:%S") if b0.started_at else "-",
                "end_time": b0.ended_at.strftime("%H:%M:%S") if b0.ended_at else "-",
                "duration_s": b0.duration_s or 0,
                "customer": b0.customer.name if b0.customer else ("إنتاج مخزني عام" if ar else "Stock Production"),
                "work_order": b0.work_order.order_number if b0.work_order else "-",
                "recipe": f"{b0.recipe.code} - {b0.recipe.name}" if b0.recipe else "-",
                "operator": b0.operator_name or ("مشغّل الوردية" if ar else "Line Operator"),
                "shift": b0.shift.name_ar if b0.shift else "-",
                "target_weight_kg": round(w0.weight_sp_kg if w0 else b0.target_weight_kg, 2),
                "effective_sp_kg": round(w0.effective_sp_kg, 2) if w0 else round(b0.target_weight_kg, 2),
                "cutoff_wt_kg": round(w0.cutoff_wt_kg, 2) if w0 else 0.0,
                "actual_net_wt_kg": round(w0.actual_net_wt_kg, 2) if w0 else round(b0.actual_output_weight_kg, 2),
                "manual_added_wt_kg": round(w0.manual_added_wt_kg, 2) if w0 else 0.0,
                "actual_weight_kg": round(b0.actual_output_weight_kg, 2),
                "weight_diff_kg": round(w0.weight_error_kg, 2) if w0 else round(b0.actual_output_weight_kg - b0.target_weight_kg, 2),
                "weight_diff_g": round(w0.weight_error_g, 0) if w0 else round((b0.actual_output_weight_kg - b0.target_weight_kg) * 1000, 0),
                "accuracy_pct": round(w0.accuracy_pct, 2) if w0 else 100.0,
                "oil_enabled": b0.oil_enabled,
                "oil_duration_s": b0.actual_oil_duration_s,
                "oil_quantity_kg": round(b0.oil_quantity_kg, 3) if b0.oil_quantity_kg is not None else None,
                "mix_time_s": b0.actual_mix_time_s,
                "status": b0.status,
            }

    elif report_code == "daily_production":
        q = (
            select(
                ProductionBatch.production_date,
                func.count(ProductionBatch.id),
                func.coalesce(func.sum(ProductionBatch.target_weight_kg), 0.0),
                func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0),
                func.coalesce(func.avg(ProductionBatch.duration_s), 0.0),
                func.coalesce(func.sum(ProductionBatch.actual_oil_duration_s), 0),
            )
            .where(ProductionBatch.status == "COMPLETED", ProductionBatch.is_simulated == sim_val)
            .group_by(ProductionBatch.production_date)
            .order_by(ProductionBatch.production_date.desc())
        )
        if date_from:
            q = q.where(ProductionBatch.production_date >= date_from[:10])
        if date_to:
            q = q.where(ProductionBatch.production_date <= date_to[:10])
        columns = (
            ["التاريخ", "عدد الباتشات", "المطلوب (كجم)", "الفعلي (كجم)", "الإجمالي (طن)", "متوسط زمن الباتشة (ث)", "ثواني ضخ الزيت"]
            if ar
            else ["Date", "Batches", "Target (kg)", "Actual (kg)", "Total (Tons)", "Avg Duration (s)", "Oil Seconds"]
        )
        for d, cnt, t_kg, a_kg, avg_s, oil_s in session.execute(q).all():
            rows.append([d, int(cnt), round(float(t_kg), 2), round(float(a_kg), 2), round(float(a_kg) / 1000.0, 3), round(float(avg_s), 1), int(oil_s)])

    elif report_code == "monthly_production":
        m_expr = func.substr(ProductionBatch.production_date, 1, 7)
        q = (
            select(
                m_expr,
                func.count(ProductionBatch.id),
                func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0),
                func.coalesce(func.avg(ProductionBatch.actual_mix_time_s), 0.0),
            )
            .where(ProductionBatch.status == "COMPLETED", ProductionBatch.is_simulated == sim_val)
            .group_by(m_expr)
            .order_by(m_expr.desc())
        )
        columns = ["الشهر", "عدد الباتشات", "الإنتاج الفعلي (كجم)", "الإنتاج (طن)", "متوسط زمن الخلط (ث)"] if ar else ["Month", "Batches", "Actual (kg)", "Actual (Tons)", "Avg Mix (s)"]
        for ym, cnt, a_kg, mix_s in session.execute(q).all():
            rows.append([ym, int(cnt), round(float(a_kg), 2), round(float(a_kg) / 1000.0, 3), round(float(mix_s), 1)])

    elif report_code == "shift_production":
        q = (
            select(
                Shift.name_ar,
                Shift.name_en,
                func.count(ProductionBatch.id),
                func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0),
                func.coalesce(func.avg(ProductionBatch.duration_s), 0.0),
            )
            .outerjoin(Shift, Shift.id == ProductionBatch.shift_id)
            .where(ProductionBatch.status == "COMPLETED", ProductionBatch.is_simulated == sim_val)
            .group_by(Shift.id)
        )
        columns = ["الوردية", "عدد الباتشات", "الإنتاج (كجم)", "الإنتاج (طن)", "متوسط زمن الباتشة (ث)"] if ar else ["Shift", "Batches", "Actual (kg)", "Tons", "Avg Batch (s)"]
        for s_ar, s_en, cnt, a_kg, avg_s in session.execute(q).all():
            rows.append([(s_ar if ar else s_en) or "-", int(cnt), round(float(a_kg), 2), round(float(a_kg) / 1000.0, 3), round(float(avg_s), 1)])

    elif report_code == "customer_production":
        q = select(ProductionBatch).where(ProductionBatch.status == "COMPLETED", ProductionBatch.is_simulated == sim_val)
        if customer_id:
            q = q.where(ProductionBatch.customer_id == customer_id)
        if date_from:
            q = q.where(ProductionBatch.production_date >= date_from[:10])
        if date_to:
            q = q.where(ProductionBatch.production_date <= date_to[:10])
        columns = ["العميل", "أمر الشغل", "رقم الباتشة", "التاريخ", "التركيبة", "الوزن الفعلي (كجم)"] if ar else ["Customer", "Work Order", "Batch #", "Date", "Recipe", "Actual Weight (kg)"]
        for b in session.scalars(q.order_by(ProductionBatch.id.desc())).all():
            rows.append([
                b.customer.name if b.customer else "-",
                b.work_order.order_number if b.work_order else "-",
                b.batch_number,
                b.production_date,
                b.recipe.name if b.recipe else "-",
                round(b.actual_output_weight_kg, 2),
            ])

    elif report_code == "customer_delivery":
        q = select(DeliveryOrder).where(DeliveryOrder.is_simulated == sim_val)
        if customer_id:
            q = q.where(DeliveryOrder.customer_id == customer_id)
        columns = ["رقم إذن التسليم", "التاريخ", "العميل", "أمر الشغل", "السيارة", "السائق", "الكمية المسلمة (كجم)", "المتبقي بالطلبية (كجم)"] if ar else ["Delivery #", "Date", "Customer", "Work Order", "Vehicle", "Driver", "Delivered (kg)", "Remaining (kg)"]
        for d in session.scalars(q.order_by(DeliveryOrder.id.desc())).all():
            rows.append([
                d.delivery_number,
                d.delivery_date.strftime("%Y-%m-%d %H:%M"),
                d.customer.name if d.customer else "-",
                d.work_order.order_number if d.work_order else "-",
                d.vehicle_number or "-",
                d.driver_name or "-",
                round(d.total_delivered_kg, 2),
                round(d.remaining_order_kg, 2) if d.remaining_order_kg is not None else "-",
            ])

    elif report_code == "raw_material_receiving":
        q = select(RawMaterialReceipt).where(RawMaterialReceipt.is_simulated == sim_val)
        columns = ["رقم الإذن", "التاريخ", "المورد", "الخامة", "السيارة", "القائم (كجم)", "الفارغ (كجم)", "الصافي (كجم)", "سعر الكيلو", "الإجمالي", "الحالة"] if ar else ["Receipt #", "Date", "Supplier", "Material", "Vehicle", "Gross", "Tare", "Net (kg)", "Unit Price", "Total Value", "Status"]
        for r in session.scalars(q.order_by(RawMaterialReceipt.id.desc())).all():
            rows.append([
                r.receipt_number,
                r.received_at.strftime("%Y-%m-%d %H:%M"),
                r.supplier.name if r.supplier else "-",
                r.material.name if r.material else "-",
                r.vehicle_number or "-",
                round(r.gross_weight_kg, 2),
                round(r.tare_weight_kg, 2),
                round(r.net_weight_kg, 2),
                round(r.unit_price_per_kg, 3),
                round(r.total_value, 2),
                r.status,
            ])

    elif report_code == "raw_material_consumption":
        q = (
            select(
                Material.code,
                Material.name,
                func.count(BatchConsumption.id),
                func.coalesce(func.sum(BatchConsumption.planned_qty_kg), 0.0),
                func.coalesce(func.sum(BatchConsumption.actual_qty_kg), 0.0),
                func.coalesce(func.sum(BatchConsumption.total_cost), 0.0),
            )
            .join(Material, Material.id == BatchConsumption.material_id)
            .join(ProductionBatch, ProductionBatch.id == BatchConsumption.batch_id)
            .where(ProductionBatch.is_simulated == sim_val)
            .group_by(Material.id, Material.code, Material.name)
        )
        columns = ["كود الخامة", "اسم الخامة", "عدد الباتشات", "المخطط (كجم)", "المستهلك الفعلي (كجم)", "إجمالي التكلفة"] if ar else ["Code", "Material", "Batches", "Planned (kg)", "Actual Consumed (kg)", "Total Cost"]
        for mc, mn, cnt, pl, ac, cst in session.execute(q).all():
            rows.append([mc, mn, int(cnt), round(float(pl), 2), round(float(ac), 2), round(float(cst), 2)])

    elif report_code == "inventory_balance":
        stocks = session.scalars(select(RawMaterialStock).where(RawMaterialStock.is_simulated == sim_val)).all()
        columns = ["كود الخامة", "اسم الخامة", "المخزن / الصومعة", "الرصيد الحالي (كجم)", "الحد الأدنى (كجم)", "متوسط التكلفة", "قيمة المخزون", "التنبيه"] if ar else ["Code", "Material", "Location", "Balance (kg)", "Min Stock", "Avg Cost", "Valuation", "Alert"]
        for s in stocks:
            m = s.material
            low = m and m.min_stock_kg > 0 and s.current_qty_kg <= m.min_stock_kg
            rows.append([
                m.code if m else "-",
                m.name if m else "-",
                s.warehouse_location,
                round(s.current_qty_kg, 2),
                round(m.min_stock_kg, 2) if m else 0,
                round(s.avg_cost_per_kg, 3),
                round(max(0.0, s.current_qty_kg) * s.avg_cost_per_kg, 2),
                ("منخفض!" if ar else "LOW!") if low else ("آمن" if ar else "OK"),
            ])

    elif report_code == "finished_product":
        fstocks = session.scalars(select(FinishedProductStock).where(FinishedProductStock.is_simulated == sim_val)).all()
        columns = ["كود التركيبة", "المنتج التام", "المخزن", "إجمالي المنتج (كجم)", "إجمالي المسلّم (كجم)", "الرصيد المتاح (كجم)"] if ar else ["Code", "Product", "Warehouse", "Produced (kg)", "Delivered (kg)", "Available (kg)"]
        for fs in fstocks:
            rows.append([
                fs.recipe.code if fs.recipe else "-",
                fs.recipe.name if fs.recipe else "-",
                fs.warehouse_location,
                round(fs.total_produced_kg, 2),
                round(fs.total_delivered_kg, 2),
                round(fs.available_qty_kg, 2),
            ])

    elif report_code == "recipe_cost":
        recipes = session.scalars(select(Recipe)).all()
        columns = ["كود التركيبة", "اسم التركيبة", "الإصدار", "حجم الباتشة (كجم)", "عدد الخامات", "تكلفة الطن", "تكلفة الباتشة", "الحالة"] if ar else ["Code", "Recipe", "Ver", "Batch (kg)", "Items", "Cost/Ton", "Cost/Batch", "Status"]
        for rec in recipes:
            ver = rec.versions[0] if rec.versions else None
            c_ton = 0.0
            if ver:
                for it in ver.items:
                    uc = it.material.avg_cost_per_kg if (it.material and it.material.avg_cost_per_kg > 0) else it.unit_cost_snapshot
                    c_ton += (1000.0 * (it.percentage / 100.0)) * uc
            c_batch = c_ton * (rec.default_batch_size_kg / 1000.0)
            rows.append([
                rec.code,
                rec.name,
                rec.current_version_no,
                round(rec.default_batch_size_kg, 2),
                len(ver.items) if ver else 0,
                round(c_ton, 2),
                round(c_batch, 2),
                rec.status,
            ])

    elif report_code == "weight_accuracy":
        batches = session.scalars(_batch_query()).all()
        columns = ["رقم الباتشة", "التاريخ", "الهدف الفعلي (كجم)", "وزن الفصل (كجم)", "الوزن المستقر (كجم)", "الطائر المقاس (كجم)", "الخطأ (كجم)", "الخطأ (جم)", "الدقة %", "نبضات التكميل"] if ar else ["Batch #", "Date", "Eff SP (kg)", "Cutoff (kg)", "Actual Net (kg)", "Inflight (kg)", "Error (kg)", "Error (g)", "Accuracy %", "Jog Pulses"]
        for b in batches:
            if not b.weights:
                continue
            w = b.weights
            rows.append([
                b.batch_number,
                b.production_date,
                round(w.effective_sp_kg, 2),
                round(w.cutoff_wt_kg, 2),
                round(w.actual_net_wt_kg, 2),
                round(w.measured_inflight_wt_kg or 0.0, 2),
                round(w.weight_error_kg, 3),
                round(w.weight_error_g, 0),
                round(w.accuracy_pct, 2),
                w.jog_pulses_count,
            ])

    elif report_code == "oil_consumption":
        batches = session.scalars(_batch_query().where(ProductionBatch.oil_enabled.is_(True))).all()
        columns = ["رقم الباتشة", "التاريخ", "التركيبة", "تأخير البدء (ث)", "المدة المطلوبة (ث)", "المدة الفعلية (ث)", "كمية الزيت الموثقة (كجم)", "معامل المعايرة"] if ar else ["Batch #", "Date", "Recipe", "Delay SP (s)", "Dur SP (s)", "Actual (s)", "Calibrated Oil (kg)", "Factor (kg/s)"]
        for b in batches:
            rows.append([
                b.batch_number,
                b.production_date,
                b.recipe.name if b.recipe else "-",
                b.oil_delay_sp_s,
                b.oil_duration_sp_s,
                b.actual_oil_duration_s,
                round(b.oil_quantity_kg, 3) if b.oil_quantity_kg is not None else ("غير معايَر" if ar else "Uncalibrated"),
                b.oil_calibration_factor if b.oil_calibration_factor else "-",
            ])

    elif report_code == "alarm_event":
        alms = session.scalars(
            select(AlarmHistory).where(AlarmHistory.is_simulated == sim_val).order_by(AlarmHistory.id.desc()).limit(300)
        ).all()
        columns = ["كود الإنذار", "التصنيف", "الخطورة", "الوصف", "وقت البدء", "وقت الانتهاء", "تم التأكيد بواسطة", "ملاحظات الحل"] if ar else ["Code", "Category", "Severity", "Description", "Start", "End", "Ack By", "Resolution"]
        for a in alms:
            rows.append([
                a.alarm_code,
                a.category,
                a.severity,
                a.description_ar,
                a.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                a.ended_at.strftime("%Y-%m-%d %H:%M:%S") if a.ended_at else ("نشط" if ar else "ACTIVE"),
                a.acknowledged_by or "-",
                a.resolution_notes or "-",
            ])

    elif report_code == "machine_operating_hours":
        eqs = session.scalars(select(Equipment)).all()
        columns = (
            ["كود المعدة", "اسم المعدة", "النوع", "متغير الـ PLC", "ساعات التشغيل", "ساعات التشغيل (س:د)",
             "منذ آخر صيانة (س:د)", "دورة الصيانة (س:د)", "نسبة الاستحقاق %"]
            if ar
            else ["Code", "Equipment", "Type", "PLC Tag", "Operating Hours", "Operating (h:m)",
                  "Since Maint (h:m)", "Maint Interval (h:m)", "Wear %"]
        )
        for e in eqs:
            sec = int(e.operating_seconds_sim if sim_val else e.operating_seconds_live or 0)
            hrs = round(sec / 3600.0, 3)
            since = max(0, sec - int(e.operating_seconds_at_last_maintenance or 0))
            interval_s = int(float(e.maintenance_interval_hours or 0.0) * 3600)
            pct = round((hrs / max(1.0, e.maintenance_interval_hours)) * 100.0, 1)
            rows.append([
                e.code, e.name_ar if ar else e.name_en, e.equipment_type, e.plc_run_tag or "-",
                hrs, _hm(sec), _hm(since), _hm(interval_s), pct,
            ])

    elif report_code == "production_downtime":
        alms = session.scalars(
            select(AlarmHistory).where(AlarmHistory.is_simulated == sim_val).order_by(AlarmHistory.id.desc()).limit(300)
        ).all()
        columns = ["سبب التوقف", "المصدر", "وقت البدء", "وقت العودة", "مدة التوقف (ثانية)", "ملاحظات الصيانة"] if ar else ["Cause", "Source", "Start", "End", "Downtime (s)", "Notes"]
        now = local_now()
        for a in alms:
            end_t = a.ended_at or now
            dur_s = max(0, int((end_t - a.started_at).total_seconds()))
            rows.append([
                a.description_ar,
                a.source_tag,
                a.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                a.ended_at.strftime("%Y-%m-%d %H:%M:%S") if a.ended_at else ("مستمر" if ar else "Ongoing"),
                dur_s,
                a.resolution_notes or "-",
            ])

    elif report_code == "work_order_completion":
        q = select(WorkOrder).where(WorkOrder.is_simulated == sim_val)
        if customer_id:
            q = q.where(WorkOrder.customer_id == customer_id)
        if recipe_id:
            q = q.where(WorkOrder.recipe_id == recipe_id)
        if work_order_id:
            q = q.where(WorkOrder.id == work_order_id)
        columns = ["رقم الأمر", "العميل", "التركيبة", "الباتشات المخططة", "المنفذة", "المطلوب (كجم)", "المنتج الفعلي (كجم)", "المسلّم (كجم)", "الإنجاز %", "الحالة"] if ar else ["Order #", "Customer", "Recipe", "Planned Batches", "Done", "Required (kg)", "Produced (kg)", "Delivered (kg)", "Progress %", "Status"]
        for wo in session.scalars(q.order_by(WorkOrder.id.desc())).all():
            pct = round((wo.completed_batches / max(1, wo.planned_batches)) * 100.0, 1)
            rows.append([
                wo.order_number,
                wo.customer.name if wo.customer else "-",
                wo.recipe.name if wo.recipe else "-",
                wo.planned_batches,
                wo.completed_batches,
                round(wo.total_required_kg, 2),
                round(wo.actual_produced_kg, 2),
                round(wo.delivered_kg, 2),
                pct,
                wo.status,
            ])

    elif report_code == "raw_material_overview":
        mats = session.scalars(select(Material).where(Material.is_active.is_(True)).order_by(Material.code)).all()
        stocks = session.scalars(select(RawMaterialStock).where(RawMaterialStock.is_simulated == sim_val)).all()
        balance: dict[int, float] = {}
        for st in stocks:
            balance[st.material_id] = balance.get(st.material_id, 0.0) + st.current_qty_kg

        def _kind(m: Material) -> str:
            if m.is_oil_liquid:
                return "زيت" if ar else "OIL"
            if m.is_manual_micro:
                return "إضافة يدوية" if ar else "MANUAL ADDITIVE"
            return "خامة أساسية" if ar else "BASE"

        columns = (
            ["الكود", "اسم الخامة", "النوع", "طريقة الجرعات", "الرصيد الحالي (كجم)", "الحد الأدنى (كجم)", "متوسط التكلفة", "قيمة الرصيد", "الحالة"]
            if ar
            else ["Code", "Material", "Kind", "Dosing", "Balance (kg)", "Min (kg)", "Avg Cost", "Value", "Status"]
        )
        val_base = val_add = val_oil = 0.0
        low_count = 0
        for m in mats:
            qty = round(balance.get(m.id, 0.0), 3)
            price = m.avg_cost_per_kg or 0.0
            value = round(max(0.0, qty) * price, 2)
            if m.is_oil_liquid:
                val_oil += value
            elif m.is_manual_micro:
                val_add += value
            else:
                val_base += value
            low = bool(m.min_stock_kg and qty <= m.min_stock_kg)
            low_count += 1 if low else 0
            dosing = "مضخة زيت" if m.is_oil_liquid else ("يدوي بالوزن" if m.is_manual_micro else "هوبر أوتوماتيك")
            if not ar:
                dosing = "OIL PUMP" if m.is_oil_liquid else ("MANUAL WEIGH" if m.is_manual_micro else "AUTO HOPPER")
            rows.append([
                m.code,
                m.name,
                _kind(m),
                dosing,
                qty,
                round(m.min_stock_kg or 0, 2),
                round(price, 3),
                value,
                ("منخفض!" if ar else "LOW!") if low else ("آمن" if ar else "OK"),
            ])
        summary = {
            "base_material_value": round(val_base, 2),
            "additives_value": round(val_add, 2),
            "oil_value": round(val_oil, 2),
            "total_stock_value": round(val_base + val_add + val_oil, 2),
            "material_count": len(mats),
            "low_stock_count": low_count,
        }

    elif report_code == "produced_not_sold":
        fps = session.scalars(
            select(FinishedProduct)
            .where(FinishedProduct.is_simulated == sim_val, FinishedProduct.sales_status == "IN_STOCK")
            .order_by(FinishedProduct.id.desc())
        ).all()
        columns = (
            ["كود المنتج", "الباتشة", "التركيبة / الصنف", "العميل", "تاريخ الإنتاج", "الكمية (كجم)", "حالة التسليم", "الحالة البيعية"]
            if ar
            else ["Product Code", "Batch", "Recipe", "Customer", "Date", "Qty (kg)", "Delivery", "Sales Status"]
        )
        total_kg = 0.0
        for f in fps:
            total_kg += f.quantity_kg or 0.0
            batch_no = "-"
            if f.batch_id:
                b = session.get(ProductionBatch, f.batch_id)
                batch_no = b.batch_number if b else "-"
            rows.append([
                f.product_code,
                batch_no,
                f.recipe.name if f.recipe else "-",
                f.customer.name if f.customer else ("بدون عميل / مخزون" if ar else "NO CUSTOMER"),
                f.production_date,
                round(f.quantity_kg or 0.0, 2),
                f.delivery_status,
                "لم يُبع" if ar else "IN STOCK",
            ])
        summary = {
            "items_count": len(fps),
            "not_sold_kg": round(total_kg, 2),
        }

    elif report_code == "additives_breakdown":
        batches = session.scalars(_batch_query().limit(300)).all()
        columns = (
            ["رقم الباتشة", "التاريخ", "العميل", "التركيبة", "الخامة / الإضافة", "طريقة الجرعات", "المخطط (كجم)", "الفعلي (كجم)", "الفرق (كجم)", "التكلفة"]
            if ar
            else ["Batch #", "Date", "Customer", "Recipe", "Additive", "Dosing", "Planned (kg)", "Actual (kg)", "Diff (kg)", "Cost"]
        )
        dosing_ar = {"MANUAL_ADD": "يدوي بالوزن", "OIL_PUMP": "مضخة زيت", "AUTO_HOPPER": "هوبر أوتوماتيك"}
        n_lines = 0
        n_manual = 0
        sum_manual_kg = 0.0
        for b in batches:
            cons = session.scalars(
                select(BatchConsumption).where(BatchConsumption.batch_id == b.id)
            ).all()
            for c in cons:
                if (c.dosing_type or "AUTO_HOPPER") == "AUTO_HOPPER":
                    continue
                planned = c.planned_qty_kg or 0.0
                actual = c.actual_qty_kg or 0.0
                n_lines += 1
                if (c.dosing_type or "") == "MANUAL_ADD":
                    n_manual += 1
                    sum_manual_kg += actual
                rows.append([
                    b.batch_number,
                    b.production_date,
                    b.customer.name if b.customer else "-",
                    b.recipe.name if b.recipe else "-",
                    c.material.name if c.material else "-",
                    dosing_ar.get(c.dosing_type or "", c.dosing_type or "-") if ar else (c.dosing_type or "-"),
                    round(planned, 3),
                    round(actual, 3),
                    round(actual - planned, 3),
                    round(c.total_cost or 0.0, 2),
                ])
        summary = {
            "batches_scanned": len(batches),
            "additive_lines": n_lines,
            "manual_lines": n_manual,
            "manual_additives_kg": round(sum_manual_kg, 3),
        }

    elif report_code == "finished_valuation":
        # القيمة الدفترية مجمّدة على الدفعة (لا تتغيّر) والسوقية بأسعار خامات اليوم
        from pluto_scada.services.costing_service import finished_goods_valuation

        val = finished_goods_valuation(session, include_simulated=sim_val)
        columns = (
            ["كود المنتج", "الباتشة", "أمر التشغيل", "التركيبة", "تاريخ الإنتاج", "المتبقي (كجم)",
             "تكلفة الإنتاج/كجم", "القيمة الدفترية", "تكلفة اليوم/كجم", "القيمة السوقية", "الفرق", "فرق %"]
            if ar
            else ["Product", "Batch", "Work Order", "Recipe", "Date", "Remaining (kg)",
                  "Prod Cost/kg", "Book Value", "Today Cost/kg", "Market Value", "Variance", "Var %"]
        )
        for lot in val["lots"]:
            rows.append([
                lot["product_code"],
                lot["batch_number"] or "-",
                lot["work_order_number"] or "-",
                lot["recipe_name"],
                lot["production_date"],
                lot["remaining_kg"],
                lot["book_unit_cost"],
                lot["book_value"],
                lot["market_unit_cost"] if lot["market_unit_cost"] is not None else "—",
                lot["market_value"] if lot["market_value"] is not None else "—",
                lot["variance"] if lot["variance"] is not None else "—",
                lot["variance_pct"] if lot["variance_pct"] is not None else "—",
            ])
        t = val["totals"]
        summary = {
            "items_count": t["items_count"],
            "remaining_kg": t["remaining_kg"],
            "book_value": t["book_value"],
            "market_value": t["market_value"],
            "variance": t["variance"],
            "recipes_count": len(val["recipes"]),
        }

    return {
        "report_code": report_code,
        "title": title,
        "lang": lang,
        "data_scope": "SIMULATION" if sim_val else "PLC_LIVE",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "factory": factory,
        "columns": columns,
        "rows": rows,
        "summary": summary,
        "ticket": ticket_payload,
    }


def export_report_excel(dataset: dict[str, Any]) -> bytes:
    """Export any of the 21 reports to a professionally styled Excel (.xlsx) workbook."""
    wb = Workbook()
    ws = wb.active
    ar = dataset["lang"].lower() != "en"
    ws.title = "PLUTO_Report"
    ws.views.sheetView[0].rightToLeft = ar

    navy_fill = PatternFill("solid", fgColor="032E47")
    gold_fill = PatternFill("solid", fgColor="FFB703")
    zebra_fill = PatternFill("solid", fgColor="F4F7FA")
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ncols = max(4, len(dataset["columns"]))
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    c1 = ws.cell(1, 1, dataset["factory"]["name_ar" if ar else "name_en"])
    c1.font = Font(name="Arial", size=14, bold=True, color="FFFFFF")
    c1.fill = navy_fill
    c1.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    scope_tag = " [SIMULATION]" if dataset["data_scope"] == "SIMULATION" else ""
    c2 = ws.cell(2, 1, f"{dataset['title']}{scope_tag}  |  {dataset['generated_at']}")
    c2.font = Font(name="Arial", size=11, bold=True, color="032E47")
    c2.fill = gold_fill
    c2.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 22

    # Headers on Row 4
    for idx, col_name in enumerate(dataset["columns"], start=1):
        cell = ws.cell(4, idx, col_name)
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = navy_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[4].height = 24

    for r_idx, row_vals in enumerate(dataset["rows"], start=5):
        for c_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(r_idx, c_idx, val)
            cell.font = Font(name="Arial", size=10, color="1F2937")
            if r_idx % 2 == 0:
                cell.fill = zebra_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = border

    for idx in range(1, ncols + 1):
        col_letter = get_column_letter(idx)
        max_len = max(
            [len(str(ws.cell(r, idx).value or "")) for r in range(4, len(dataset["rows"]) + 5)] + [12]
        )
        ws.column_dimensions[col_letter].width = min(38, max_len + 5)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_report_pdf(dataset: dict[str, Any]) -> bytes:
    """Export any of the 21 reports (including Batch Weight Ticket) as a crisp A4 PDF."""
    font_reg, font_bold = _ensure_pdf_fonts()
    ar = dataset["lang"].lower() != "en"
    is_ticket = dataset["report_code"] == "batch_weight_ticket" and dataset.get("ticket") is not None
    page_size = A4 if is_ticket or len(dataset["columns"]) <= 7 else landscape(A4)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=22 * mm,
        title=dataset["title"],
    )

    h_style = ParagraphStyle("Hdr", fontName=font_bold, fontSize=14, textColor=colors.HexColor("#032E47"), alignment=1, leading=18)
    sub_style = ParagraphStyle("Sub", fontName=font_reg, fontSize=9.5, textColor=colors.HexColor("#64748B"), alignment=1, leading=13)
    meta_style = ParagraphStyle("Meta", fontName=font_reg, fontSize=8.5, textColor=colors.HexColor("#475569"), alignment=1, leading=12)
    story: list[Any] = []

    fac_title = dataset["factory"]["name_ar" if ar else "name_en"]
    sim_banner = " [SIMULATION DATA]" if dataset["data_scope"] == "SIMULATION" else ""
    story.append(Paragraph(_rtl(fac_title + sim_banner), h_style))
    # بيانات المصنع (صاحب النشاط) في ترويسة كل ورقة PDF — لا هوية المطوّر هنا إطلاقاً
    fac = dataset["factory"]
    meta_parts: list[Any] = [fac.get("address"), fac.get("phone"), fac.get("line_code")]
    if fac.get("tax_id"):
        meta_parts.append("الرقم الضريبي:" if ar else "Tax ID:")
        meta_parts.append(fac["tax_id"])
    meta_txt = _rtl_line(meta_parts) if ar else " · ".join(str(v) for v in meta_parts if v)
    if meta_txt:
        story.append(Paragraph(meta_txt, meta_style))
    # التاريخ/الوقت يُعرض كوحدة LTR مستقلة كي لا ينقلب 2026-01-01 10:00
    stamp = str(dataset["generated_at"])
    story.append(Paragraph(_rtl(dataset["title"]) + "  —  " + stamp, sub_style))
    story.append(HRFlowable(width="100%", thickness=1.2, color=colors.HexColor("#FFB703"),
                            spaceBefore=2.5 * mm, spaceAfter=4 * mm))

    if is_ticket and dataset["ticket"]:
        tk = dataset["ticket"]
        pairs = [
            ("رقم الباتشة / Batch #", tk["batch_number"], "التاريخ / Date", tk["date"]),
            ("خط الإنتاج / Line", tk["production_line"], "العميل / Customer", tk["customer"]),
            ("أمر التشغيل / Work Order", tk["work_order"], "التركيبة / Recipe", tk["recipe"]),
            ("وقت البدء / Start", tk["start_time"], "وقت الانتهاء / End", tk["end_time"]),
            ("الوزن المقرر / Target (kg)", f"{tk['target_weight_kg']:.2f} kg", "الوزن الفعلي / Actual (kg)", f"{tk['actual_weight_kg']:.2f} kg"),
            ("الفرق / Diff", f"{tk['weight_diff_kg']:+.2f} kg ({tk['weight_diff_g']:+.0f} g)", "الدقة / Accuracy", f"{tk['accuracy_pct']:.2f}%"),
            ("زمن الخلط / Mixing Time", f"{tk['mix_time_s']} s", "الزيت / Oil", f"{tk['oil_duration_s']} s" + (f" ({tk['oil_quantity_kg']} kg)" if tk["oil_quantity_kg"] else "")),
            ("المشغّل / Operator", tk["operator"], "توقيع الاعتماد / Signature", "____________________"),
        ]
        tdata = [[_rtl(a), _rtl(b), _rtl(c), _rtl(d)] for a, b, c, d in pairs]
        tbl = Table(tdata, colWidths=[42 * mm, 48 * mm, 42 * mm, 48 * mm])
        tbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), font_reg),
                    ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F4F7FA")),
                    ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#F4F7FA")),
                    ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1F2937")),
                    ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.append(tbl)
    else:
        cols = dataset["columns"]
        if ar:
            cols_disp = [_rtl(c) for c in reversed(cols)]
            body_disp = [[_rtl(v) for v in reversed(r)] for r in dataset["rows"]]
        else:
            cols_disp = [str(c) for c in cols]
            body_disp = [[str(v) for v in r] for r in dataset["rows"]]

        if not body_disp:
            body_disp = [[_rtl("لا توجد سجلات مطابقة للفلاتر المحددة" if ar else "No matching records")] + [""] * (len(cols_disp) - 1)]

        usable_w = page_size[0] - 24 * mm
        col_w = usable_w / max(1, len(cols_disp))
        tbl = Table([cols_disp] + body_disp, colWidths=[col_w] * len(cols_disp), repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, 0), font_bold),
                    ("FONTNAME", (0, 1), (-1, -1), font_reg),
                    ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                    ("FONTSIZE", (0, 1), (-1, -1), 8),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#032E47")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F7FA")]),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(tbl)

    def _credit_footer(canvas, doc_) -> None:
        """سطر المطوّر أسفل كل صفحة في PDF أيضاً — الشعار بدل الحرف."""
        canvas.saveState()
        w, _h = doc_.pagesize
        y = 10 * mm
        canvas.setStrokeColor(colors.HexColor("#CBD5E1"))
        canvas.setLineWidth(0.4)
        canvas.line(12 * mm, y + 6 * mm, w - 12 * mm, y + 6 * mm)
        # العلامة المفردة (PG) تُقرأ عند 7mm، بخلاف الشعار الكامل الذي يصبح نقطة غير مفهومة
        logo_file = WEB_DIR / PLUTO_LOGO_MARK_SRC.lstrip("/")
        try:
            from reportlab.lib.utils import ImageReader

            canvas.drawImage(
                ImageReader(str(logo_file)), 12 * mm, y + 0.4 * mm, width=6.2 * mm, height=6.2 * mm,
                mask="auto", preserveAspectRatio=True,
            )
            text_x = 21 * mm
        except Exception:
            text_x = 12 * mm
        canvas.setFont(font_reg, 7.5)
        canvas.setFillColor(colors.HexColor("#475569"))
        canvas.drawString(text_x, y + 2.2 * mm, f"Developed by Pluto Group  ·  {PLUTO_SALES_PHONE}  ·  © {PLUTO_COPYRIGHT_YEAR}")
        canvas.drawRightString(w - 12 * mm, y + 2.2 * mm, _rtl(f"للدعم والمبيعات: {PLUTO_SALES_PHONE}"))
        canvas.restoreState()

    doc.build(story, onFirstPage=_credit_footer, onLaterPages=_credit_footer)
    return buf.getvalue()


def render_printable_ticket_html(dataset: dict[str, Any]) -> str:
    """Render an A4 Print-Ready HTML Batch Weight Ticket or Full Report with PLUTO corporate branding."""
    ar = dataset["lang"].lower() != "en"
    dir_attr = "rtl" if ar else "ltr"
    fac = dataset["factory"]
    sim_badge = (
        '<span style="background:#DC2626;color:#fff;padding:3px 10px;border-radius:4px;font-size:12px;margin:0 8px;">SIMULATION</span>'
        if dataset["data_scope"] == "SIMULATION"
        else ""
    )

    if dataset["report_code"] == "batch_weight_ticket" and dataset.get("ticket"):
        tk = dataset["ticket"]
        oil_txt = (
            f"{tk['oil_duration_s']} ثانية" + (f" ({tk['oil_quantity_kg']} كجم)" if tk["oil_quantity_kg"] is not None else " (غير معايَر وزناً)")
            if tk["oil_enabled"]
            else ("غير مفعّل (جاف)" if ar else "Disabled (Dry)")
        )
        body_html = f"""
        <div class="ticket-grid">
          <div class="kv"><span>{'رقم الباتشة' if ar else 'Batch Number'}</span><strong>{tk['batch_number']}</strong></div>
          <div class="kv"><span>{'التاريخ' if ar else 'Date'}</span><strong>{tk['date']}</strong></div>
          <div class="kv"><span>{'وقت البدء' if ar else 'Start Time'}</span><strong>{tk['start_time']}</strong></div>
          <div class="kv"><span>{'وقت الانتهاء' if ar else 'End Time'}</span><strong>{tk['end_time']}</strong></div>
          <div class="kv"><span>{'العميل' if ar else 'Customer'}</span><strong>{tk['customer']}</strong></div>
          <div class="kv"><span>{'أمر التشغيل' if ar else 'Work Order'}</span><strong>{tk['work_order']}</strong></div>
          <div class="kv"><span>{'التركيبة المعتمدة' if ar else 'Recipe'}</span><strong>{tk['recipe']}</strong></div>
          <div class="kv"><span>{'خط الإنتاج' if ar else 'Production Line'}</span><strong>{tk['production_line']}</strong></div>
        </div>
        <table class="wt-table">
          <thead>
            <tr>
              <th>{'الوزن المقرر (Target)' if ar else 'Target Weight'}</th>
              <th>{'الوزن الفعلي (Actual)' if ar else 'Actual Weight'}</th>
              <th>{'مقدار الفرق (Difference)' if ar else 'Difference'}</th>
              <th>{'نسبة الدقة (Accuracy)' if ar else 'Accuracy %'}</th>
              <th>{'زمن الخلط (Mix Time)' if ar else 'Mixing Time'}</th>
              <th>{'إضافة الزيت (Oil)' if ar else 'Oil Dosing'}</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>{tk['target_weight_kg']:.2f} kg</td>
              <td style="font-size:17px;font-weight:800;color:#032E47;">{tk['actual_weight_kg']:.2f} kg</td>
              <td>{tk['weight_diff_kg']:+.2f} kg ({tk['weight_diff_g']:+.0f} g)</td>
              <td>{tk['accuracy_pct']:.2f}%</td>
              <td>{tk['mix_time_s']} s</td>
              <td>{oil_txt}</td>
            </tr>
          </tbody>
        </table>
        <div class="sig-row">
          <div>{'المشغّل المسؤول' if ar else 'Operator'}: <strong>{tk['operator']}</strong></div>
          <div>{'مراقب الجودة' if ar else 'QC Inspector'}: ______________________</div>
          <div>{'توقيع الاعتماد والختم' if ar else 'Approval Signature'}: ______________________</div>
        </div>
        """
    else:
        ths = "".join(f"<th>{html.escape(str(c))}</th>" for c in dataset["columns"])
        trs = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in r) + "</tr>"
            for r in dataset["rows"]
        ) or f"<tr><td colspan='{len(dataset['columns'])}'>{'لا توجد بيانات' if ar else 'No Data'}</td></tr>"
        body_html = f"<table class='wt-table'><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>"

    return f"""<!DOCTYPE html>
<html lang="{dataset['lang']}" dir="{dir_attr}">
<head>
<meta charset="utf-8"/>
<title>{dataset['title']}</title>
<style>
  @page {{ size: A4; margin: 0; }}
  body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; color:#1F2937; margin:0;
          padding:12mm 12mm 20mm; background:#fff; --credit-inset:12mm; }}
  .hdr {{ display:flex; align-items:center; justify-content:space-between; border-bottom:4px solid #FFB703; background:#032E47; color:#fff; padding:16px 22px; border-radius:8px; }}
  .logo-box {{ display:flex; align-items:center; gap:12px; }}
  .logo-mark {{ width:44px; height:44px; background:#FFB703; color:#032E47; font-weight:900; font-size:22px; display:flex; align-items:center; justify-content:center; border-radius:8px; }}
  h1 {{ margin:0; font-size:19px; }}
  .meta {{ font-size:12px; opacity:0.9; }}

  h2 {{ color:#032E47; margin:16px 0 12px; font-size:17px; }}
  .ticket-grid {{ display:grid; grid-template-columns: repeat(2, 1fr); gap:10px; margin-bottom:16px; }}
  .kv {{ background:#F4F7FA; border:1px solid #CBD5E1; padding:9px 12px; border-radius:6px; display:flex; justify-content:space-between; }}
  .kv span {{ color:#64748B; font-size:13px; }}
  .wt-table {{ width:100%; border-collapse:collapse; margin-top:10px; font-size:12.5px; }}
  .wt-table th {{ background:#032E47; color:#fff; padding:9px; border:1px solid #CBD5E1; }}
  .wt-table td {{ padding:8px; border:1px solid #CBD5E1; text-align:center; }}
  .wt-table tr:nth-child(even) td {{ background:#F4F7FA; }}
  .sig-row {{ display:flex; justify-content:space-between; margin-top:34px; padding-top:16px; border-top:1px dashed #94A3B8; font-size:13px; }}
  .no-print {{ margin-bottom:14px; }}
  @media print {{ .no-print {{ display:none; }} }}
{credit_css()}
</style>
</head>
<body>
  <div class="no-print">
    <button onclick="window.print()" style="background:#032E47;color:#FFB703;border:none;padding:9px 20px;border-radius:6px;font-weight:700;cursor:pointer;">🖨️ {'طباعة التقرير A4' if ar else 'Print A4'}</button>
  </div>
  <div class="hdr">
    <div class="logo-box">
      <div>
        <h1>{fac['name_ar' if ar else 'name_en']} {sim_badge}</h1>
        <div class="meta">{' | '.join(v for v in (fac['address'], fac['phone'], (f"الرقم الضريبي: {fac['tax_id']}" if fac['tax_id'] else "")) if v)}</div>
      </div>
    </div>
    <div class="meta" style="text-align:end;">
      <div>{dataset['generated_at']}</div>
      <div>{fac['line_code']}</div>
    </div>
  </div>
  <h2>{dataset['title']}</h2>
  {body_html}
  {credit_html(dataset['lang'])}
</body>
</html>"""