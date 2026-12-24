"""Central Alarm & Event Engine with Equipment Runtime Hour Tracking."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.db.models import AlarmHistory, Equipment, EventHistory, Material, RawMaterialStock
from pluto_scada.plc.tag_catalog import PLC_ALARM_DEFINITIONS


class AlarmAndEquipmentTracker:
    """Synchronizes PLC hardware/process alarms, comm failures, low-stock alarms & equipment hours."""

    def __init__(self) -> None:
        self._last_comm_ok: bool | None = None
        self._low_stock_check_counter: int = 0

    def process_poll(
        self,
        session: Session,
        *,
        values: dict[str, Any],
        is_simulated: bool,
        dt_seconds: float,
    ) -> list[dict[str, Any]]:
        now = local_now()

        # 1. Accumulate Equipment Operating Hours
        #
        # 2.10.18 — قاعدة التراكم كانت: «فيه plc_run_tag ومش SCALE». أي معدة بلا وسم
        # تشغيل تظل على 0:00 للأبد، والجدولة الوقائية تصبح رقماً كاذباً: تقرير
        # "نسبة الاستحقاق %" يقرأ صفراً وخطة الصيانة تبدو مكتملة دائماً.
        # القاعدة الصحيحة: نعدّ **وقت التشغيل الفعلي** لأي معدة، وإذا كان لها وسم
        # تشغيل من الـ PLC فذلك الوسم هو الحقيقة؛ وإلا فالمعدة لا تُعدّ إلا إذا
        # كانت جزءاً من خط يعمل فعلاً (SYS_RUN) — ملاحظة صريحة لا صفر صامت.
        dt_int = max(0, int(round(dt_seconds)))
        if dt_int > 0:
            eqs = session.scalars(select(Equipment)).all()
            line_running = bool(values.get("SYS_RUN"))
            for eq in eqs:
                if eq.plc_run_tag and eq.plc_run_tag in values:
                    running = bool(values.get(eq.plc_run_tag))
                else:
                    # بلا وسم مقروء: لا نخترع له قراءة، نربطه بدورة الخط نفسها.
                    running = line_running
                if not running:
                    continue
                if is_simulated:
                    eq.operating_seconds_sim += dt_int
                else:
                    eq.operating_seconds_live += dt_int

        # 2. Reconcile Active Alarms in DB for current mode (LIVE vs SIMULATION)
        open_alarms = {
            a.alarm_code: a
            for a in session.scalars(
                select(AlarmHistory).where(
                    AlarmHistory.is_active.is_(True),
                    AlarmHistory.is_simulated == is_simulated,
                )
            ).all()
        }

        # Clear any open PLC_COMM_FAILURE once valid poll arrives
        if "PLC_COMM_FAILURE" in open_alarms:
            ca = open_alarms.pop("PLC_COMM_FAILURE")
            ca.is_active = False
            ca.ended_at = now
            session.add(
                EventHistory(
                    event_code="COMM_RESTORED",
                    event_category="COMM",
                    message_ar="تمت استعادة اتصال الإيثرنت مع وحدة الـ PLC بنجاح",
                    source="MODBUS_TCP",
                    severity="INFO",
                    is_simulated=is_simulated,
                )
            )

        # Check all 13 verified PLC alarms
        for adef in PLC_ALARM_DEFINITIONS:
            code = adef["code"]
            active_now = bool(values.get(adef["tag"], False))
            existing = open_alarms.get(code)
            if active_now and existing is None:
                new_alm = AlarmHistory(
                    alarm_code=code,
                    category=adef["category"],
                    description_ar=adef["desc"],
                    source_tag=adef["tag"],
                    severity=adef["severity"],
                    is_active=True,
                    started_at=now,
                    is_simulated=is_simulated,
                )
                session.add(new_alm)
                open_alarms[code] = new_alm
                session.add(
                    EventHistory(
                        event_code=f"ALM_ON_{code}",
                        event_category="PLC",
                        message_ar=adef["desc"],
                        source=adef["tag"],
                        severity=adef["severity"],
                        is_simulated=is_simulated,
                    )
                )
            elif (not active_now) and existing is not None:
                existing.is_active = False
                existing.ended_at = now
                open_alarms.pop(code, None)
                session.add(
                    EventHistory(
                        event_code=f"ALM_CLR_{code}",
                        event_category="PLC",
                        message_ar=f"زوال العطل وعودة الحالة الطبيعية: {code}",
                        source=adef["tag"],
                        severity="INFO",
                        is_simulated=is_simulated,
                    )
                )

        # Periodic Low-Stock Check (every ~20 polls)
        self._low_stock_check_counter += 1
        if self._low_stock_check_counter >= 20:
            self._low_stock_check_counter = 0
            self._sync_low_stock_alarms(session, open_alarms, is_simulated=is_simulated, now=now)

        session.flush()
        return [
            {
                "id": a.id,
                "alarm_code": a.alarm_code,
                "category": a.category,
                "severity": a.severity,
                "description_ar": a.description_ar,
                "source_tag": a.source_tag,
                "started_at": a.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "acknowledged": a.acknowledged,
                "acknowledged_by": a.acknowledged_by,
            }
            for a in open_alarms.values()
        ]

    def record_comm_failure(self, session: Session, error_msg: str) -> None:
        now = local_now()
        existing = session.scalar(
            select(AlarmHistory).where(
                AlarmHistory.alarm_code == "PLC_COMM_FAILURE",
                AlarmHistory.is_active.is_(True),
                AlarmHistory.is_simulated.is_(False),
            )
        )
        if existing is None:
            session.add(
                AlarmHistory(
                    alarm_code="PLC_COMM_FAILURE",
                    category="PLC_COMM_FAILURE",
                    description_ar=f"انقطاع اتصال الإيثرنت مع الـ PLC: {error_msg} (دوائر الأمان الهاردوير باللوحة مستمرة في العمل المستقل)",
                    source_tag="ETHERNET_TCP",
                    severity="CRITICAL",
                    is_active=True,
                    started_at=now,
                    is_simulated=False,
                )
            )
            session.add(
                EventHistory(
                    event_code="COMM_LOST",
                    event_category="COMM",
                    message_ar=f"فقد الاتصال بالـ PLC: {error_msg}",
                    source="MODBUS_TCP",
                    severity="CRITICAL",
                    is_simulated=False,
                )
            )

    def _sync_low_stock_alarms(
        self,
        session: Session,
        open_alarms: dict[str, AlarmHistory],
        *,
        is_simulated: bool,
        now: datetime,
    ) -> None:
        mats = session.scalars(select(Material).where(Material.is_active.is_(True), Material.min_stock_kg > 0)).all()
        stocks = session.scalars(
            select(RawMaterialStock).where(RawMaterialStock.is_simulated == is_simulated)
        ).all()
        totals: dict[int, float] = {}
        for st in stocks:
            totals[st.material_id] = totals.get(st.material_id, 0.0) + st.current_qty_kg

        for m in mats:
            code = f"LOW_STOCK_{m.code}"
            cur = totals.get(m.id, 0.0)
            is_low = cur <= m.min_stock_kg
            ex = open_alarms.get(code)
            if is_low and ex is None:
                alm = AlarmHistory(
                    alarm_code=code,
                    category="LOW_MATERIAL_STOCK",
                    description_ar=f"انخفاض رصيد الخامة ({m.name}) إلى {cur:.1f} كجم (الحد الأدنى {m.min_stock_kg:.1f} كجم)",
                    source_tag=m.code,
                    severity="WARNING",
                    is_active=True,
                    started_at=now,
                    is_simulated=is_simulated,
                )
                session.add(alm)
                open_alarms[code] = alm
            elif (not is_low) and ex is not None:
                ex.is_active = False
                ex.ended_at = now
                open_alarms.pop(code, None)