"""OEE and downtime — the three losses of a plant, measured instead of guessed.

OEE = Availability × Performance × Quality, on the same period and the same population:

* **Availability** — the planned minutes minus the minutes the line was stopped, from
  ``downtime_events``. A stop that is not logged does not exist, so the event is the record.
* **Performance** — kilograms actually produced against what the line's rated capacity says
  it should have produced in the minutes it did run.
* **Quality** — kilograms produced inside the weight tolerance against everything produced.
  Weight is the specification this plant actually controls batch by batch.

Every unplanned stop longer than ``downtime_auto_maintenance_min`` opens a **corrective
maintenance record** automatically and links the two, so a 45-minute breakdown stops being a
number in a report and becomes a work order with parts and a technician.

Preventive maintenance is driven by real runtime hours since the last sign-off
(``equipment.operating_seconds_live − operating_seconds_at_last_maintenance``), not by the
calendar.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    DowntimeEvent,
    Equipment,
    MaintenanceRecord,
    ProductionBatch,
    SystemSetting,
)
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.site_service import default_site_id
from pluto_scada.timeutil import local_now

DOWNTIME_CATEGORIES = {
    "PLANNED": "توقف مخطط",
    "UNPLANNED": "توقف غير مخطط (أعطال)",
    "SETUP": "تغيير تركيبة/ضبط",
    "MATERIAL": "انتظار خامات",
    "QUALITY": "توقف جودة",
    "NO_DEMAND": "لا يوجد طلب/تشغيل",
}
LOSS_CATEGORIES = ("UNPLANNED", "SETUP", "MATERIAL", "QUALITY")

DEFAULT_PLANNED_HOURS = 16.0
DEFAULT_RATED_KG_H = 12000.0
DEFAULT_WEIGHT_TOLERANCE = 2.0
DEFAULT_AUTO_MAINTENANCE_MIN = 30.0


def _settings(session: Session) -> dict[str, str]:
    return {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}


def _num(rows: dict[str, str], key: str, fallback: float) -> float:
    try:
        return float(rows.get(key, fallback))
    except (TypeError, ValueError):
        return fallback


def _today() -> str:
    return local_now().strftime("%Y-%m-%d")


def _parse(value) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[: len(fmt) + 2], fmt)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# Downtime
# --------------------------------------------------------------------------- #
def record_downtime(
    session: Session,
    *,
    reason: str,
    category: str = "UNPLANNED",
    started_at: Optional[str] = None,
    ended_at: Optional[str] = None,
    minutes: Optional[float] = None,
    equipment_id: Optional[int] = None,
    batch_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    source: str = "MANUAL",
    notes: Optional[str] = None,
    username: str = "operator",
    user_role: str = "operator",
) -> dict[str, Any]:
    category = (category or "UNPLANNED").upper()
    if category not in DOWNTIME_CATEGORIES:
        raise ValueError(f"تصنيف التوقف «{category}» غير معروف")
    if not (reason or "").strip():
        raise ValueError("سبب التوقف مطلوب — توقف بلا سبب لا يُحتسب في OEE")

    start = _parse(started_at) or local_now()
    end = _parse(ended_at)
    duration = None
    if minutes is not None:
        duration = max(0.0, float(minutes))
    elif end is not None:
        duration = max(0.0, round((end - start).total_seconds() / 60.0, 1))
    if duration is not None and duration <= 0:
        raise ValueError("مدة التوقف يجب أن تكون أكبر من صفر")

    event = DowntimeEvent(
        event_number=next_serial_code(session, DowntimeEvent, "event_number", "DT", width=5, with_year=True),
        site_id=default_site_id(session),
        equipment_id=equipment_id,
        line_code=None,
        category=category,
        reason=reason.strip()[:255],
        started_at=start,
        ended_at=end,
        minutes=duration,
        batch_id=batch_id,
        work_order_id=work_order_id,
        source=source,
        recorded_by=username,
        notes=notes,
    )
    session.add(event)
    session.flush()

    maintenance = None
    threshold = _num(_settings(session), "downtime_auto_maintenance_min", DEFAULT_AUTO_MAINTENANCE_MIN)
    if category == "UNPLANNED" and duration and duration >= threshold and equipment_id:
        maintenance = _open_maintenance_for(session, event, username=username)

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RECORD_DOWNTIME",
        entity_type="DowntimeEvent",
        entity_id=event.event_number,
        new_value={
            "category": category,
            "minutes": duration,
            "reason": event.reason,
            "maintenance_record": maintenance.record_number if maintenance else None,
        },
    )
    return {
        "id": event.id,
        "event_number": event.event_number,
        "category": category,
        "category_ar": DOWNTIME_CATEGORIES[category],
        "minutes": duration,
        "maintenance_record": maintenance.record_number if maintenance else None,
        "message_ar": (
            f"سُجّل توقف {duration:,.1f} دقيقة ({DOWNTIME_CATEGORIES[category]})"
            if duration
            else "سُجّل بدء توقف مفتوح — يُغلق بتسجيل وقت النهاية"
        ),
    }


def _open_maintenance_for(session: Session, event: DowntimeEvent, *, username: str) -> Optional[MaintenanceRecord]:
    """Turn a long unplanned stop into a corrective maintenance record (idempotent)."""
    if event.maintenance_record_id:
        rec = session.get(MaintenanceRecord, event.maintenance_record_id)
        if rec is not None:
            return rec
    equipment = session.get(Equipment, event.equipment_id) if event.equipment_id else None
    already = session.scalar(
        select(MaintenanceRecord).where(
            MaintenanceRecord.equipment_id == event.equipment_id,
            MaintenanceRecord.status == "OPEN",
            MaintenanceRecord.record_type == "CORRECTIVE",
        )
    )
    if already is not None:
        event.maintenance_record_id = already.id
        session.flush()
        return already
    rec = MaintenanceRecord(
        record_number=next_serial_code(
            session, MaintenanceRecord, "record_number", "MNT", width=5, with_year=True
        ),
        equipment_id=event.equipment_id,
        record_type="CORRECTIVE",
        work_description=(
            f"توقف غير مخطط {event.minutes:,.0f} دقيقة — {event.reason}"
            + (f" (معدة {equipment.name_ar})" if equipment else "")
            + f" · مُولَّد آلياً من التوقف {event.event_number}"
        ),
        started_at=event.started_at,
        status="OPEN",
        created_by="system_auto",
    )
    session.add(rec)
    session.flush()
    event.maintenance_record_id = rec.id
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="system_auto",
        action="AUTO_OPEN_MAINTENANCE",
        entity_type="MaintenanceRecord",
        entity_id=rec.record_number,
        new_value={"equipment_id": event.equipment_id, "downtime": event.event_number},
    )
    return rec


def close_downtime(
    session: Session,
    *,
    event_id: int,
    ended_at: Optional[str] = None,
    username: str = "operator",
    user_role: str = "operator",
) -> dict[str, Any]:
    event = session.get(DowntimeEvent, event_id)
    if event is None:
        raise ValueError("حدث التوقف غير موجود")
    if event.ended_at is not None:
        raise ValueError("التوقف مغلق بالفعل")
    end = _parse(ended_at) or local_now()
    if end < event.started_at:
        raise ValueError("وقت النهاية أسبق من البداية")
    if (end - event.started_at).total_seconds() < 1:
        raise ValueError("مدة التوقف صفر — أدخل وقت النهاية الفعلي أو الدقائق مباشرة")
    event.ended_at = end
    event.minutes = round((end - event.started_at).total_seconds() / 60.0, 1)
    session.flush()

    maintenance = None
    threshold = _num(_settings(session), "downtime_auto_maintenance_min", DEFAULT_AUTO_MAINTENANCE_MIN)
    if event.category == "UNPLANNED" and event.minutes >= threshold and event.equipment_id:
        maintenance = _open_maintenance_for(session, event, username=username)
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CLOSE_DOWNTIME",
        entity_type="DowntimeEvent",
        entity_id=event.event_number,
        new_value={"minutes": event.minutes},
    )
    return {
        "id": event.id,
        "event_number": event.event_number,
        "minutes": event.minutes,
        "maintenance_record": maintenance.record_number if maintenance else None,
    }


def list_downtime(
    session: Session,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    q = select(DowntimeEvent).order_by(DowntimeEvent.started_at.desc())
    if date_from:
        q = q.where(DowntimeEvent.started_at >= _parse(date_from))
    if date_to:
        q = q.where(DowntimeEvent.started_at < _parse(date_to) + timedelta(days=1))
    if category:
        q = q.where(DowntimeEvent.category == category.upper())
    rows = session.scalars(q.limit(max(1, min(500, limit)))).all()
    return [
        {
            "id": r.id,
            "event_number": r.event_number,
            "category": r.category,
            "category_ar": DOWNTIME_CATEGORIES.get(r.category, r.category),
            "reason": r.reason,
            "started_at": r.started_at.strftime("%Y-%m-%d %H:%M"),
            "ended_at": r.ended_at.strftime("%Y-%m-%d %H:%M") if r.ended_at else None,
            "minutes": r.minutes,
            "equipment": r.equipment.name_ar if r.equipment else None,
            "maintenance_record_id": r.maintenance_record_id,
            "recorded_by": r.recorded_by,
            "open": r.ended_at is None,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# OEE
# --------------------------------------------------------------------------- #
def oee_summary(
    session: Session,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    equipment_id: Optional[int] = None,
) -> dict[str, Any]:
    rows_cfg = _settings(session)
    planned_hours = _num(rows_cfg, "oee_planned_hours_per_day", DEFAULT_PLANNED_HOURS)
    rated_kg_h = _num(rows_cfg, "oee_line_rated_kg_per_hour", DEFAULT_RATED_KG_H)
    tolerance = _num(rows_cfg, "oee_weight_tolerance_pct", DEFAULT_WEIGHT_TOLERANCE)

    end = _parse(date_to) or _parse(_today())
    start = _parse(date_from) or (end - timedelta(days=6))
    days = max(1, (end.date() - start.date()).days + 1)
    planned_minutes = round(planned_hours * 60 * days, 1)

    dq = select(func.coalesce(func.sum(DowntimeEvent.minutes), 0.0)).where(
        DowntimeEvent.started_at >= start,
        DowntimeEvent.started_at < end + timedelta(days=1),
        DowntimeEvent.category.in_(LOSS_CATEGORIES),
    )
    if equipment_id:
        dq = dq.where(DowntimeEvent.equipment_id == equipment_id)
    loss_minutes = float(session.scalar(dq) or 0.0)
    loss_minutes = min(loss_minutes, planned_minutes)
    run_minutes = max(0.0, planned_minutes - loss_minutes)
    availability = round(run_minutes / planned_minutes, 4) if planned_minutes else 0.0

    bq = select(ProductionBatch).where(
        ProductionBatch.production_date >= start.strftime("%Y-%m-%d"),
        ProductionBatch.production_date <= end.strftime("%Y-%m-%d"),
        ProductionBatch.status == "COMPLETED",
        ProductionBatch.is_simulated.is_(False),
    )
    batches = session.scalars(bq).all()
    total_kg = round(sum(float(b.actual_output_weight_kg or 0.0) for b in batches), 3)
    good_kg = 0.0
    for b in batches:
        target = float(b.target_weight_kg or 0.0)
        actual = float(b.actual_output_weight_kg or 0.0)
        if target <= 0 or abs(actual - target) <= target * tolerance / 100.0:
            good_kg += actual
    good_kg = round(good_kg, 3)

    ideal_kg = round(rated_kg_h * run_minutes / 60.0, 3)
    performance_raw = round(total_kg / ideal_kg, 4) if ideal_kg > 0 else 0.0
    performance = min(1.0, performance_raw)
    quality = round(good_kg / total_kg, 4) if total_kg > 0 else 0.0
    oee = round(availability * performance * quality, 4)

    # per-category minutes for the loss tree
    cat_rows = session.execute(
        select(DowntimeEvent.category, func.coalesce(func.sum(DowntimeEvent.minutes), 0.0))
        .where(
            DowntimeEvent.started_at >= start,
            DowntimeEvent.started_at < end + timedelta(days=1),
            DowntimeEvent.category.in_(LOSS_CATEGORIES),
        )
        .group_by(DowntimeEvent.category)
    ).all()
    by_category = [
        {
            "category": c,
            "category_ar": DOWNTIME_CATEGORIES.get(c, c),
            "minutes": round(float(m or 0.0), 1),
            "share_pct": round(float(m or 0.0) / loss_minutes * 100, 1) if loss_minutes else 0.0,
        }
        for c, m in sorted(cat_rows, key=lambda x: -float(x[1] or 0))
    ]

    return {
        "date_from": start.strftime("%Y-%m-%d"),
        "date_to": end.strftime("%Y-%m-%d"),
        "days": days,
        "planned_minutes": planned_minutes,
        "loss_minutes": round(loss_minutes, 1),
        "run_minutes": round(run_minutes, 1),
        "availability_pct": round(availability * 100, 2),
        "performance_pct": round(performance * 100, 2),
        "performance_raw_pct": round(performance_raw * 100, 2),
        "quality_pct": round(quality * 100, 2),
        "oee_pct": round(oee * 100, 2),
        "oee_ar": _grade(oee),
        "total_kg": total_kg,
        "good_kg": good_kg,
        "reject_kg": round(total_kg - good_kg, 3),
        "ideal_kg": ideal_kg,
        "batches": len(batches),
        "rated_kg_per_hour": rated_kg_h,
        "planned_hours_per_day": planned_hours,
        "weight_tolerance_pct": tolerance,
        "downtime_by_category": by_category,
        "trend": _daily_trend(session, start, end, planned_hours, rated_kg_h, tolerance),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _grade(ratio: float) -> str:
    if ratio >= 0.85:
        return "ممتاز (عالمي)"
    if ratio >= 0.70:
        return "جيد"
    if ratio >= 0.50:
        return "مقبول — يحتاج تحسيناً"
    return "ضعيف — تدخّل فوري"


def _daily_trend(session, start, end, planned_hours, rated_kg_h, tolerance) -> list[dict[str, Any]]:
    trend: list[dict[str, Any]] = []
    day = start
    while day.date() <= end.date():
        day_str = day.strftime("%Y-%m-%d")
        loss = float(
            session.scalar(
                select(func.coalesce(func.sum(DowntimeEvent.minutes), 0.0)).where(
                    DowntimeEvent.started_at >= day,
                    DowntimeEvent.started_at < day + timedelta(days=1),
                    DowntimeEvent.category.in_(LOSS_CATEGORIES),
                )
            )
            or 0.0
        )
        batches = session.scalars(
            select(ProductionBatch).where(
                ProductionBatch.production_date == day_str,
                ProductionBatch.status == "COMPLETED",
                ProductionBatch.is_simulated.is_(False),
            )
        ).all()
        total = round(sum(float(b.actual_output_weight_kg or 0.0) for b in batches), 3)
        good = sum(
            float(b.actual_output_weight_kg or 0.0)
            for b in batches
            if float(b.target_weight_kg or 0) <= 0
            or abs(float(b.actual_output_weight_kg or 0) - float(b.target_weight_kg)) 
            <= float(b.target_weight_kg) * tolerance / 100.0
        )
        planned = planned_hours * 60
        run = max(0.0, planned - min(loss, planned))
        availability = run / planned if planned else 0.0
        ideal = rated_kg_h * run / 60.0
        performance = min(1.0, total / ideal) if ideal else 0.0
        quality = good / total if total else 0.0
        trend.append(
            {
                "date": day_str,
                "kg": total,
                "availability_pct": round(availability * 100, 1),
                "performance_pct": round(performance * 100, 1),
                "quality_pct": round(quality * 100, 1),
                "oee_pct": round(availability * performance * quality * 100, 1),
            }
        )
        day = day + timedelta(days=1)
    return trend


# --------------------------------------------------------------------------- #
# Preventive maintenance driven by real runtime
# --------------------------------------------------------------------------- #
def _hm(total_seconds: int) -> str:
    """ساعات:دقائق:ثوانٍ (HH:MM:SS) — عدّاد التشغيل والصيانة بدقة الثانية.

    2.10.18 — كان `HH:MM`. على معدة تعمل دورات قصيرة (بوابة تُفتح 8 ثوانٍ، مضخة زيت
    40 ثانية) يُظهر العدّاد «0:00» بعد دورة كاملة: الدقيقة تُقطع بلا تقريب فيضيع
    العمل الفعلي. الثانية هي الوحدة التي تُقاس بها دورة الخط، فتظهر صراحةً.
    """
    sign = "-" if total_seconds < 0 else ""
    secs = abs(int(total_seconds))
    h, rem = divmod(secs, 3600)
    m, sec = divmod(rem, 60)
    return f"{sign}{h}:{m:02d}:{sec:02d}"


def pm_due(session: Session) -> dict[str, Any]:
    """Machines whose runtime hours since the last sign-off exceed their interval."""
    equipment = session.scalars(select(Equipment).order_by(Equipment.id)).all()
    rows = []
    for eq in equipment:
        interval = float(eq.maintenance_interval_hours or 0.0)
        if interval <= 0:
            continue
        baseline = int(eq.operating_seconds_at_last_maintenance or 0)
        live = int(eq.operating_seconds_live or 0)
        hours_since = max(0.0, (live - baseline) / 3600.0)
        pct = round(hours_since / interval * 100, 1) if interval else 0.0
        status = "OVERDUE" if hours_since >= interval else ("DUE_SOON" if pct >= 85 else "OK")
        if status == "OK":
            continue
        rows.append(
            {
                "id": eq.id,
                "code": eq.code,
                "name": eq.name_ar,
                "equipment_type": eq.equipment_type,
                "interval_hours": interval,
                "hours_since_maintenance": round(hours_since, 3),
                # بالدقيقة أيضاً: مضخات الزيت والمعدات ذات التشغيل المتقطع تحتاج دقة الدقيقة
                "seconds_since_maintenance": max(0, live - baseline),
                "minutes_since_maintenance": round(max(0, live - baseline) / 60.0, 1),
                "hm_since_maintenance": _hm(max(0, live - baseline)),
                "remaining_minutes": round((interval * 3600 - max(0, live - baseline)) / 60.0, 1),
                "hm_remaining": _hm(int(interval * 3600) - max(0, live - baseline)),
                "remaining_hours": round(interval - hours_since, 3),
                "usage_pct": pct,
                "last_maintenance_at": eq.last_maintenance_at.strftime("%Y-%m-%d") if eq.last_maintenance_at else None,
                "status": status,
                "status_ar": "متجاوز للميعاد" if status == "OVERDUE" else "قريب من الميعاد",
            }
        )
    rows.sort(key=lambda r: -r["usage_pct"])
    return {
        "count": len(rows),
        "overdue": sum(1 for r in rows if r["status"] == "OVERDUE"),
        "items": rows,
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def reset_pm_baseline(session: Session, equipment: Equipment) -> None:
    """Called when a maintenance is signed off: the runtime clock starts again from here."""
    equipment.operating_seconds_at_last_maintenance = int(equipment.operating_seconds_live or 0)
    equipment.last_maintenance_at = local_now()
    session.flush()
