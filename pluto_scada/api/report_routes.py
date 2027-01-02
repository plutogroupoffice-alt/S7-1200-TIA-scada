"""Dashboard KPIs, 21 Reports (JSON, PDF, Excel, Print HTML), System Settings, Oil Calibration & Backups."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db import engine as db_engine
from pluto_scada.db.engine import db_session
from pluto_scada.services.session_service import bump_session_id
from pluto_scada.db.models import SystemSetting
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services.analytics_service import get_dashboard_analytics
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.backup_service import (
    create_database_backup,
    list_backups,
    verify_and_restore_backup,
)
from pluto_scada.services.retention_service import (
    prune_backups,
    purge_operational_history,
    storage_report as storage_report_service,
)
from pluto_scada.services.report_service import (
    REPORT_CATALOG,
    build_report_dataset,
    export_report_excel,
    export_report_pdf,
    render_printable_ticket_html,
)

router = APIRouter(prefix="/api", tags=["Dashboard, Reports, Settings & Backup"])

# ---------------------------------------------------------------------------
# Functional scope of every report: a user only ever sees the reports that
# belong to his job. Permissions inside a tuple are OR-ed.
# ---------------------------------------------------------------------------
REPORT_PERMISSION_SCOPE: dict[str, tuple[str, ...]] = {
    "batch_production": ("report.production",),
    "batch_weight_ticket": ("report.production", "batch.view"),
    "daily_production": ("report.production",),
    "monthly_production": ("report.production",),
    "shift_production": ("report.production",),
    "customer_production": ("report.production",),
    "customer_delivery": ("report.inventory",),
    "raw_material_receiving": ("report.inventory",),
    "raw_material_consumption": ("report.production",),
    "inventory_balance": ("report.inventory",),
    "finished_product": ("report.inventory",),
    "recipe_cost": ("report.financial",),
    "weight_accuracy": ("report.production",),
    "oil_consumption": ("report.production",),
    "alarm_event": ("report.production",),
    "machine_operating_hours": ("report.production", "equipment.manage"),
    "production_downtime": ("report.production",),
    "work_order_completion": ("report.production",),
    "raw_material_overview": ("report.inventory", "report.financial"),
    "produced_not_sold": ("report.inventory", "report.financial"),
    "additives_breakdown": ("report.production", "report.financial"),
    "finished_valuation": ("report.financial", "recipe.cost"),
}


# ---------------------------------------------------------------------------
# Printing is a separate privilege from viewing: a role may open a report on
# screen and still be denied Excel / PDF / printable output. Permissions are
# OR-ed, exactly like the viewing scopes above.
# ---------------------------------------------------------------------------
PRINT_PERMISSION_SCOPE: dict[str, tuple[str, ...]] = {
    "batch_production": ("print.production",),
    "batch_weight_ticket": ("print.batch_ticket",),
    "daily_production": ("print.production",),
    "monthly_production": ("print.production",),
    "shift_production": ("print.production",),
    "customer_production": ("print.production",),
    "customer_delivery": ("print.inventory",),
    "raw_material_receiving": ("print.inventory",),
    "raw_material_consumption": ("print.production",),
    "inventory_balance": ("print.inventory",),
    "finished_product": ("print.inventory",),
    "recipe_cost": ("print.financial",),
    "weight_accuracy": ("print.production",),
    "oil_consumption": ("print.production",),
    "alarm_event": ("print.production",),
    "machine_operating_hours": ("print.production",),
    "production_downtime": ("print.production",),
    "work_order_completion": ("print.production",),
    "raw_material_overview": ("print.inventory", "print.financial"),
    "produced_not_sold": ("print.inventory", "print.financial"),
    "additives_breakdown": ("print.production", "print.financial"),
    "finished_valuation": ("print.financial",),
}


def _print_allowed(ctx: AuthContext, report_code: str) -> bool:
    perms = PRINT_PERMISSION_SCOPE.get(report_code) or ()
    return any(p in ctx.permissions for p in perms)


def _assert_print_allowed(ctx: AuthContext, report_code: str) -> None:
    if not _print_allowed(ctx, report_code):
        raise HTTPException(
            status_code=403,
            detail=(
                f"عرض التقرير ({report_code}) مسموح، لكن الطباعة والتصدير غير مصرّحين لدورك — "
                "اطلب صلاحية الطباعة من مدير النظام"
            ),
        )


def _allowed_report_codes(ctx: AuthContext) -> set[str]:
    """Report codes the current role is functionally allowed to open."""
    return {
        code
        for code, perms in REPORT_PERMISSION_SCOPE.items()
        if any(p in ctx.permissions for p in perms)
    }


def _assert_report_allowed(ctx: AuthContext, report_code: str) -> None:
    perms = REPORT_PERMISSION_SCOPE.get(report_code)
    if perms is None:
        raise HTTPException(status_code=404, detail="التقرير المطلوب غير موجود")
    if not any(p in ctx.permissions for p in perms):
        raise HTTPException(
            status_code=403,
            detail=f"التقرير ({report_code}) خارج نطاق اختصاصك الوظيفي الحالي — راجع مدير النظام",
        )


class SettingsUpdateIn(BaseModel):
    settings: dict[str, str]


class BackupCreateIn(BaseModel):
    label: str = "manual"


class BackupRestoreIn(BaseModel):
    filename: str


@router.get("/dashboard")
def dashboard_kpis(
    _ctx: AuthContext = Depends(require_perm("scada.view")),
    session: Session = Depends(get_db),
):
    quality = runtime_instance.compute_data_quality()
    live = {
        "active_work_order_id": runtime_instance.active_work_order_id,
        "connected": quality == "LIVE",
        "data_quality": quality,
        "operating_mode": runtime_instance.operating_mode,
        # Live PLC tag values are shown on the line screen (F1) from S7 reads;
        # the dashboard keeps its zero-fake-data policy with an empty value set.
        "values": {},
    }
    return get_dashboard_analytics(session, live_state=live, include_simulated=False)


@router.get("/reports/catalog")
def get_report_catalog(ctx: AuthContext = Depends(require_perm("report.view"))):
    """Only the reports owned by the caller's role are ever listed."""
    allowed = _allowed_report_codes(ctx)
    return [
        {**rep, "can_print": _print_allowed(ctx, rep["code"])}
        for rep in REPORT_CATALOG
        if rep["code"] in allowed
    ]


@router.get("/reports/{report_code}")
def get_report_json(
    report_code: str,
    lang: str = "ar",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    batch_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_perm("report.view")),
    session: Session = Depends(get_db),
):
    _assert_report_allowed(ctx, report_code)
    try:
        return build_report_dataset(
            session,
            report_code,
            lang=lang,
            date_from=date_from,
            date_to=date_to,
            customer_id=customer_id,
            recipe_id=recipe_id,
            batch_id=batch_id,
            work_order_id=work_order_id,
            include_simulated=include_simulated,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/reports/{report_code}/excel")
def download_report_excel(
    report_code: str,
    lang: str = "ar",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    batch_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_any_perm("report.view", "batch.view")),
    session: Session = Depends(get_db),
):
    _assert_report_allowed(ctx, report_code)
    _assert_print_allowed(ctx, report_code)
    ds = build_report_dataset(
        session, report_code, lang=lang, date_from=date_from, date_to=date_to,
        customer_id=customer_id, recipe_id=recipe_id, batch_id=batch_id,
        work_order_id=work_order_id, include_simulated=include_simulated,
    )
    xlsx_bytes = export_report_excel(ds)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="PLUTO_{report_code}.xlsx"'},
    )


@router.get("/reports/{report_code}/pdf")
def download_report_pdf(
    report_code: str,
    lang: str = "ar",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    batch_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_any_perm("report.view", "batch.view")),
    session: Session = Depends(get_db),
):
    _assert_report_allowed(ctx, report_code)
    _assert_print_allowed(ctx, report_code)
    ds = build_report_dataset(
        session, report_code, lang=lang, date_from=date_from, date_to=date_to,
        customer_id=customer_id, recipe_id=recipe_id, batch_id=batch_id,
        work_order_id=work_order_id, include_simulated=include_simulated,
    )
    pdf_bytes = export_report_pdf(ds)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="PLUTO_{report_code}.pdf"'},
    )


@router.get("/reports/{report_code}/print", response_class=HTMLResponse)
def print_report_html(
    report_code: str,
    lang: str = "ar",
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    batch_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_any_perm("report.view", "batch.view")),
    session: Session = Depends(get_db),
):
    _assert_report_allowed(ctx, report_code)
    _assert_print_allowed(ctx, report_code)
    ds = build_report_dataset(
        session, report_code, lang=lang, date_from=date_from, date_to=date_to,
        customer_id=customer_id, recipe_id=recipe_id, batch_id=batch_id,
        work_order_id=work_order_id, include_simulated=include_simulated,
    )
    return HTMLResponse(content=render_printable_ticket_html(ds))


# ---- System Settings & Documented Oil Calibration ----
# Settings an ordinary workstation screen legitimately needs (factory identity + display
# thresholds). Everything else — pointers, seed versions, calibration, backup flags — is
# configuration data that only a system administrator may read.
PUBLIC_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "factory_name_ar",
        "factory_name_en",
        "factory_address",
        "factory_phone",
        "production_line_code",
        "currency_symbol",
        "stale_data_threshold_ms",
        "manual_add_min_kg",
        "raw_silo_count",
        "raw_silo_materials",
        "approved_batch_weight_kg",
    }
)


@router.get("/settings")
def get_system_settings(ctx: AuthContext = Depends(require_perm("scada.view")), session: Session = Depends(get_db)):
    rows = session.scalars(select(SystemSetting).order_by(SystemSetting.id)).all()
    if "system.settings" not in ctx.permissions:
        rows = [r for r in rows if r.key in PUBLIC_SETTING_KEYS]
    return [
        {
            "key": r.key,
            "value": r.value,
            "value_type": r.value_type,
            "description_ar": r.description_ar,
            "updated_by": r.updated_by,
            "updated_at": r.updated_at.strftime("%Y-%m-%d %H:%M:%S") if r.updated_at else None,
        }
        for r in rows
    ]


@router.put("/settings")
def update_system_settings(
    req: SettingsUpdateIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    for k, v in req.settings.items():
        row = session.scalar(select(SystemSetting).where(SystemSetting.key == k))
        if row is None:
            continue
        old_v = row.value
        if old_v != str(v):
            row.value = str(v)
            row.updated_by = ctx.username
            log_audit(
                session,
                username=ctx.username,
                user_role=ctx.role_code,
                action="UPDATE_SYSTEM_SETTING",
                entity_type="SystemSetting",
                entity_id=k,
                old_value=old_v,
                new_value=str(v),
            )
    return {"ok": True}


# ---- Backup & Restore ----
@router.get("/backups")
def get_backups(_ctx: AuthContext = Depends(require_perm("system.settings"))):
    return list_backups()


@router.post("/backups")
def trigger_backup(
    req: BackupCreateIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    res = create_database_backup(label=req.label)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_DB_BACKUP",
        entity_type="Backup",
        entity_id=res["filename"],
        new_value={"sha256": res["sha256"], "size_bytes": res["size_bytes"]},
    )
    return res


# ---- Storage & retention ----
class RetentionIn(BaseModel):
    months: Optional[int] = Field(default=None, ge=1, le=120)
    dry_run: bool = True


class PruneBackupsIn(BaseModel):
    keep: int = Field(default=30, ge=1, le=500)
    dry_run: bool = True


@router.get("/system/storage")
def storage_report(ctx: AuthContext = Depends(require_perm("system.settings")), session: Session = Depends(get_db)):
    return storage_report_service(session)


@router.post("/system/retention/purge")
def purge_history(
    req: RetentionIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    """Archive then purge old operational history. Accounting and audit rows are never touched."""
    res = purge_operational_history(
        session,
        months=req.months,
        dry_run=req.dry_run,
        username=ctx.username,
        user_role=ctx.role_code,
    )
    if res["dry_run"]:
        res["message_ar"] = (
            f"معاينة فقط: {sum(res['would_purge'].values())} صفاً أقدم من {res['cutoff']} — لم يُحذف شيء"
        )
    else:
        res["message_ar"] = (
            f"أُرشف {sum(res['purged'].values())} صفاً إلى {res['archive'] or '—'} ثم أُزيل من قاعدة التشغيل"
        )
    return res


@router.post("/system/backups/prune")
def prune_backups_endpoint(
    req: PruneBackupsIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    res = prune_backups(req.keep, dry_run=req.dry_run)
    if not req.dry_run and res["removed"]:
        log_audit(
            session,
            username=ctx.username,
            user_role=ctx.role_code,
            action="PRUNE_BACKUPS",
            entity_type="Backup",
            entity_id="retention",
            new_value={"removed": res["removed"], "freed_bytes": res["freed_bytes"], "kept": res["kept"]},
        )
    res["message_ar"] = (
        f"معاينة: سيُحذف {len(res['removed'])} ملفاً قديماً"
        if req.dry_run
        else f"حُذف {len(res['removed'])} ملفاً قديماً وتحرّر {res['freed_bytes'] / 1048576:.1f} ميجابايت"
    )
    return res


@router.post("/backups/restore")
async def trigger_restore(
    req: BackupRestoreIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    """Restore a verified backup without racing the live PLC poll loop.

    The runtime is stopped first (no writer touches the file), the schema/WAL is rebuilt,
    the runtime is restarted on the restored data, and every previously issued token is
    invalidated: after a restore the same user id may belong to a different person, so all
    sessions must be re-established explicitly.
    """
    await runtime_instance.stop()
    # Release every open handle on the live file (this request's own session included)
    # before the WAL sidecars are replaced — otherwise SQLite reports a disk I/O error.
    try:
        session.close()
    except Exception:
        pass
    db_engine.engine.dispose()
    try:
        res = verify_and_restore_backup(req.filename, rebind_global_engine=True)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        await runtime_instance.start()
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        db_engine.engine.dispose()

    # Fresh session on the restored database: audit the restore and invalidate old tokens.
    with db_session() as s:
        epoch = bump_session_id(s, reason=f"restore {req.filename}")
        log_audit(
            s,
            username=ctx.username,
            user_role=ctx.role_code,
            action="RESTORE_DB_BACKUP",
            entity_type="Backup",
            entity_id=req.filename,
            new_value={"sha256": res.get("sha256"), "session_id": epoch},
        )

    await runtime_instance.start()
    res["session_epoch"] = epoch  # kept for backwards compatible clients
    res["message_ar"] = (
        "تمت استعادة النسخة الاحتياطية بنجاح، وأُعيد تشغيل الاتصال بالخط — "
        "يجب على كل المستخدمين تسجيل الدخول من جديد"
    )
    return res


# --------------------------------------------------------------------------- #
# 2.10.14 — تنظيف البيانات المُختلقة: معاينة أولاً، وتأكيد صريح للحذف
# --------------------------------------------------------------------------- #
class DataCleanupIn(BaseModel):
    """معاينة أو حذف المستندات التي لا مستند حقيقي لها.

    `confirm` ليس زينة: لا يُحذف صف واحد إلا بكتابة الرقم الذي عرضته المعاينة
    نفسها. طلب الحذف بلا تأكيد مطابق يُرفض بـ 409 ويعيد المعاينة — فلا يمكن
    أن يمحو شيء بيانات المستخدم بضغطة واحدة أو بطلب مُعاد بالخطأ.
    """

    dry_run: bool = True
    confirm: Optional[int] = None


@router.get("/system/data-cleanup/preview")
def data_cleanup_preview(
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    """ما سيُحذف بالتفصيل: كل صف باسمه وتاريخه ومبلغه — قبل أي حذف."""
    from pluto_scada.services.data_cleanup_service import preview_untraceable

    return preview_untraceable(session)


@router.post("/system/data-cleanup/apply")
def data_cleanup_apply(
    req: DataCleanupIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    from pluto_scada.services.data_cleanup_service import (
        apply_untraceable_cleanup,
        preview_untraceable,
    )

    preview = preview_untraceable(session)
    if req.dry_run:
        return {"applied": False, "preview": preview, "message_ar": "معاينة فقط — لم يُحذف شيء"}

    if req.confirm is None or int(req.confirm) != int(preview["total_removable"]):
        raise HTTPException(
            status_code=409,
            detail=(
                "التأكيد غير مطابق: اكتب عدد الصفوف المعروض في المعاينة "
                f"({preview['total_removable']}) في خانة التأكيد — لم يُحذف شيء"
            ),
        )

    result = apply_untraceable_cleanup(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        expected_total=int(req.confirm),
    )
    if not result.get("applied"):
        raise HTTPException(status_code=409, detail=result.get("message_ar", "لم يُحذف شيء"))
    return result
