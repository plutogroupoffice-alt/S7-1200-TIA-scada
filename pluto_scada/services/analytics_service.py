"""Real-Time & Historical SQL Analytics Service for Executive Dashboard (Zero Hardcoded Numbers)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.db.models import (
    AlarmHistory,
    BatchWeight,
    Customer,
    DeliveryOrder,
    Equipment,
    FinishedProductStock,
    Material,
    ProductionBatch,
    RawMaterialStock,
    WorkOrder,
)


def get_dashboard_analytics(
    session: Session,
    *,
    live_state: dict[str, Any],
    include_simulated: bool = False,
) -> dict[str, Any]:
    """Compute all Executive Dashboard KPIs directly from SQLite WAL database & live runtime state."""
    now = local_now()
    today_str = now.strftime("%Y-%m-%d")
    week_ago_str = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    month_prefix = now.strftime("%Y-%m")

    sim_filter = ProductionBatch.is_simulated == bool(include_simulated)

    # Completed batches aggregations
    def _prod_sum(extra_cond=None) -> tuple[int, float, float, float]:
        q = select(
            func.count(ProductionBatch.id),
            func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0),
            func.coalesce(func.avg(ProductionBatch.duration_s), 0.0),
            func.coalesce(func.sum(ProductionBatch.actual_mix_time_s), 0.0),
        ).where(ProductionBatch.status == "COMPLETED", sim_filter)
        if extra_cond is not None:
            q = q.where(extra_cond)
        cnt, tot_kg, avg_dur, tot_mix = session.execute(q).one()
        return int(cnt or 0), float(tot_kg or 0.0), float(avg_dur or 0.0), float(tot_mix or 0.0)

    daily_cnt, daily_kg, daily_avg_s, _ = _prod_sum(ProductionBatch.production_date == today_str)
    weekly_cnt, weekly_kg, _, _ = _prod_sum(ProductionBatch.production_date >= week_ago_str)
    monthly_cnt, monthly_kg, _, _ = _prod_sum(ProductionBatch.production_date.like(f"{month_prefix}%"))
    total_cnt, total_kg, avg_batch_s, _ = _prod_sum()

    # Tons/hour rate based on actual batch durations (or active window)
    tons_per_hour = round((3600.0 / avg_batch_s) * ((total_kg / max(1, total_cnt)) / 1000.0), 2) if avg_batch_s > 0 and total_cnt > 0 else 0.0

    # Planned vs Actual across Work Orders
    wo_sim_filter = WorkOrder.is_simulated == bool(include_simulated)
    planned_kg, actual_wo_kg = session.execute(
        select(
            func.coalesce(func.sum(WorkOrder.total_required_kg), 0.0),
            func.coalesce(func.sum(WorkOrder.actual_produced_kg), 0.0),
        ).where(WorkOrder.status != "CANCELLED", wo_sim_filter)
    ).one()
    efficiency_pct = round((float(actual_wo_kg) / float(planned_kg)) * 100.0, 1) if float(planned_kg) > 0 else 0.0

    # Quality Metrics from BatchWeight
    q_row = session.execute(
        select(
            func.coalesce(func.avg(BatchWeight.weight_sp_kg), 0.0),
            func.coalesce(func.avg(BatchWeight.actual_net_wt_kg), 0.0),
            func.coalesce(func.avg(func.abs(BatchWeight.weight_error_kg)), 0.0),
            func.coalesce(func.max(func.abs(BatchWeight.weight_error_kg)), 0.0),
            func.coalesce(func.avg(BatchWeight.accuracy_pct), 0.0),
        )
        .join(ProductionBatch, ProductionBatch.id == BatchWeight.batch_id)
        .where(ProductionBatch.status == "COMPLETED", sim_filter)
    ).one()

    oil_row = session.execute(
        select(
            func.coalesce(func.sum(ProductionBatch.actual_oil_duration_s), 0),
            func.coalesce(func.sum(ProductionBatch.oil_quantity_kg), 0.0),
            func.coalesce(func.avg(ProductionBatch.actual_mix_time_s), 0.0),
        ).where(ProductionBatch.status == "COMPLETED", sim_filter)
    ).one()

    # Inventory Metrics
    raw_stocks = session.scalars(
        select(RawMaterialStock).where(RawMaterialStock.is_simulated == bool(include_simulated))
    ).all()
    all_mats = {m.id: m for m in session.scalars(select(Material).where(Material.is_active.is_(True))).all()}

    mat_totals: dict[int, float] = {mid: 0.0 for mid in all_mats}
    inventory_value = 0.0
    for rs in raw_stocks:
        mat_totals[rs.material_id] = mat_totals.get(rs.material_id, 0.0) + rs.current_qty_kg
        inventory_value += max(0.0, rs.current_qty_kg) * rs.avg_cost_per_kg

    total_raw_stock_kg = sum(mat_totals.values())
    low_stock_list = [
        {
            "material_id": m.id,
            "code": m.code,
            "name": m.name,
            "current_kg": round(mat_totals.get(m.id, 0.0), 2),
            "min_stock_kg": m.min_stock_kg,
        }
        for m in all_mats.values()
        if m.min_stock_kg > 0 and mat_totals.get(m.id, 0.0) <= m.min_stock_kg
    ]

    fin_stock_kg = float(
        session.scalar(
            select(func.coalesce(func.sum(FinishedProductStock.available_qty_kg), 0.0)).where(
                FinishedProductStock.is_simulated == bool(include_simulated)
            )
        )
        or 0.0
    )

    # Top Customers & Remaining Orders
    top_cust_rows = session.execute(
        select(
            Customer.id,
            Customer.name,
            func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0).label("produced_kg"),
        )
        .join(ProductionBatch, ProductionBatch.customer_id == Customer.id)
        .where(ProductionBatch.status == "COMPLETED", sim_filter)
        .group_by(Customer.id, Customer.name)
        .order_by(func.sum(ProductionBatch.actual_output_weight_kg).desc())
        .limit(5)
    ).all()

    delivered_total_kg = float(
        session.scalar(
            select(func.coalesce(func.sum(DeliveryOrder.total_delivered_kg), 0.0)).where(
                DeliveryOrder.is_simulated == bool(include_simulated)
            )
        )
        or 0.0
    )

    rem_orders_cnt = int(
        session.scalar(
            select(func.count(WorkOrder.id)).where(
                WorkOrder.status.in_(("APPROVED", "WAITING", "RUNNING", "PAUSED")),
                wo_sim_filter,
            )
        )
        or 0
    )

    # Recent Batch Weight Trend (last 15 completed batches for live chart)
    recent_batches = session.scalars(
        select(ProductionBatch)
        .where(ProductionBatch.status == "COMPLETED", sim_filter)
        .order_by(ProductionBatch.id.desc())
        .limit(15)
    ).all()
    weight_trend = [
        {
            "batch_number": b.batch_number,
            "target_kg": round(b.target_weight_kg, 2),
            "actual_kg": round(b.actual_output_weight_kg, 2),
            "error_kg": round(b.weights.weight_error_kg, 2) if b.weights else 0.0,
            "accuracy_pct": round(b.weights.accuracy_pct, 2) if b.weights else 100.0,
        }
        for b in reversed(recent_batches)
    ]

    # Daily Production Trend (last 7 days)
    daily_rows = session.execute(
        select(
            ProductionBatch.production_date,
            func.count(ProductionBatch.id),
            func.coalesce(func.sum(ProductionBatch.actual_output_weight_kg), 0.0),
        )
        .where(ProductionBatch.status == "COMPLETED", sim_filter, ProductionBatch.production_date >= week_ago_str)
        .group_by(ProductionBatch.production_date)
        .order_by(ProductionBatch.production_date)
    ).all()
    daily_trend = [
        {"date": d, "batches": int(c), "tons": round(float(kg) / 1000.0, 3)}
        for d, c, kg in daily_rows
    ]

    active_alarms_cnt = int(
        session.scalar(
            select(func.count(AlarmHistory.id)).where(
                AlarmHistory.is_active.is_(True),
                AlarmHistory.is_simulated == bool(include_simulated),
            )
        )
        or 0
    )

    active_wo = None
    if live_state.get("active_work_order_id"):
        wo_obj = session.get(WorkOrder, live_state["active_work_order_id"])
        if wo_obj:
            active_wo = {
                "id": wo_obj.id,
                "order_number": wo_obj.order_number,
                "customer_name": wo_obj.customer.name if wo_obj.customer else "",
                "recipe_name": wo_obj.recipe.name if wo_obj.recipe else "",
                "planned_batches": wo_obj.planned_batches,
                "completed_batches": wo_obj.completed_batches,
                "progress_pct": round((wo_obj.completed_batches / max(1, wo_obj.planned_batches)) * 100.0, 1),
            }

    equip_hours = [
        {
            "code": e.code,
            "name_ar": e.name_ar,
            "hours": round(
                (e.operating_seconds_sim if include_simulated else e.operating_seconds_live) / 3600.0, 3
            ),
            # بالدقيقة أيضاً — المضخات تعمل دفعات قصيرة كثيرة فالساعة وحدها تُخفي الاستهلاك
            "minutes": round(
                (e.operating_seconds_sim if include_simulated else e.operating_seconds_live) / 60.0, 1
            ),
            "hm": f"{int((e.operating_seconds_sim if include_simulated else e.operating_seconds_live) // 3600)}:"
            f"{int(((e.operating_seconds_sim if include_simulated else e.operating_seconds_live) % 3600) // 60):02d}",
            "maint_interval_h": e.maintenance_interval_hours,
        }
        for e in session.scalars(select(Equipment)).all()
    ]

    vals = live_state.get("values") or {}
    # Zero-fake-data policy: when the PLC link is not LIVE every plant value is null
    # so the workstation renders "---" (غير متصل) and never a stale or default number.
    def _live_num(key: str, cast=float):
        v = vals.get(key)
        if v is None:
            return None
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None

    def _live_bool(key: str) -> bool | None:
        v = vals.get(key)
        return None if v is None else bool(v)

    return {
        "data_scope": "SIMULATION" if include_simulated else "PLC_LIVE",
        "live": {
            "plc_connected": live_state.get("connected", False),
            "data_quality": live_state.get("data_quality", "DISCONNECTED"),
            "operating_mode": live_state.get("operating_mode", "READ_ONLY"),
            "sys_run": _live_bool("SYS_RUN"),
            "auto_mode": _live_bool("AUTO_MODE"),
            "auto_step": _live_num("AUTO_STEP", int),
            "auto_step_label": live_state.get("auto_step_label", "") if vals else "",
            "mix_step": _live_num("MIX_STEP", int),
            "mix_step_label": live_state.get("mix_step_label", "") if vals else "",
            "current_weight_kg": _live_num("ACT_WEIGHT"),
            "weight_setpoint_kg": _live_num("WEIGHT_SP"),
            "plc_batch_counter": _live_num("BATCH_COUNT", int),
            "active_work_order": active_wo,
            "active_alarms_count": active_alarms_cnt,
            "production_rate_tph": tons_per_hour,
        },
        "production": {
            "daily_batches": daily_cnt,
            "daily_tons": round(daily_kg / 1000.0, 3),
            "weekly_batches": weekly_cnt,
            "weekly_tons": round(weekly_kg / 1000.0, 3),
            "monthly_batches": monthly_cnt,
            "monthly_tons": round(monthly_kg / 1000.0, 3),
            "total_batches": total_cnt,
            "total_tons": round(total_kg / 1000.0, 3),
            "avg_batch_time_s": round(avg_batch_s, 1),
            "production_rate_tph": tons_per_hour,
            "planned_tons": round(float(planned_kg) / 1000.0, 3),
            "actual_order_tons": round(float(actual_wo_kg) / 1000.0, 3),
            "efficiency_pct": efficiency_pct,
        },
        "quality": {
            "avg_target_wt_kg": round(float(q_row[0] or 0.0), 2),
            "avg_actual_wt_kg": round(float(q_row[1] or 0.0), 2),
            "avg_abs_error_kg": round(float(q_row[2] or 0.0), 3),
            "max_deviation_kg": round(float(q_row[3] or 0.0), 3),
            "avg_accuracy_pct": round(float(q_row[4] or 0.0), 2),
            "total_oil_seconds": int(oil_row[0] or 0),
            "total_oil_kg": round(float(oil_row[1] or 0.0), 2),
            "avg_mix_time_s": round(float(oil_row[2] or 0.0), 1),
        },
        "inventory": {
            "total_raw_stock_kg": round(total_raw_stock_kg, 2),
            "total_raw_stock_tons": round(total_raw_stock_kg / 1000.0, 3),
            "finished_stock_kg": round(fin_stock_kg, 2),
            "finished_stock_tons": round(fin_stock_kg / 1000.0, 3),
            "low_stock_count": len(low_stock_list),
            "low_stock_materials": low_stock_list,
            "inventory_value": round(inventory_value, 2),
        },
        "customers": {
            "top_customers": [
                {"id": r[0], "name": r[1], "produced_tons": round(float(r[2]) / 1000.0, 3)}
                for r in top_cust_rows
            ],
            "total_delivered_tons": round(delivered_total_kg / 1000.0, 3),
            "remaining_open_orders": rem_orders_cnt,
        },
        "trends": {
            "weight_trend": weight_trend,
            "daily_production": daily_trend,
            "equipment_hours": equip_hours,
        },
    }