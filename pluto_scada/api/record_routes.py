"""مركز البيانات — تعديل وحذف أي بيان في أي جدول وفق الصلاحيات والقفل الزمني."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_current_user, get_db
from pluto_scada.services import record_admin

router = APIRouter(prefix="/api/records", tags=["مركز البيانات — تعديل وحذف"])


@router.get("")
def list_record_tables(ctx: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    """الجداول التي يملك المستخدم تعديلها وحذفها بنفس صلاحية إنشائها."""
    catalog = record_admin.catalog(ctx)
    return {
        "admin": record_admin.is_admin(ctx),
        "count": len(catalog),
        "tables": catalog,
        "message_ar": (
            "أنت مدير النظام: تملك تعديل وحذف أي بيان في أي جدول، والمقفول منها يحتاج تأكيداً صريحاً"
            if record_admin.is_admin(ctx)
            else "تعديل وحذف بياناتك متاح بنفس صلاحية إدخالها — عدا ما دخل حيّز التنفيذ الفعلي"
        ),
    }


def _spec_or_404(key: str) -> record_admin.RecordSpec:
    spec = record_admin.SPECS_BY_KEY.get(key)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"جدول غير معروف: {key}")
    return spec


def _row_or_404(session: Session, spec: record_admin.RecordSpec, row_id: int):
    row = session.get(spec.model, row_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"لا يوجد بيان بالمعرّف {row_id} في {spec.label_ar}")
    return row


@router.get("/{key}")
def list_rows(
    key: str,
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    spec = _spec_or_404(key)
    if not record_admin.may_manage(spec, ctx):
        raise HTTPException(
            status_code=403,
            detail=f"ليس لديك صلاحية ({spec.perm}) للوصول إلى {spec.label_ar}",
        )
    rows, total = record_admin.fetch_rows(session, spec, query=q, limit=limit, offset=offset)
    return {
        "key": spec.key,
        "label_ar": spec.label_ar,
        "perm": spec.perm,
        "note_ar": spec.note_ar,
        "admin": record_admin.is_admin(ctx),
        "columns": record_admin.editable_columns(spec),
        "total": total,
        "rows": rows,
    }


@router.patch("/{key}/{row_id}")
def patch_row(
    key: str,
    row_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    force: bool = Query(default=False),
    ctx: AuthContext = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    spec = _spec_or_404(key)
    row = _row_or_404(session, spec, row_id)
    changes = {k: v for k, v in (payload or {}).items() if not k.startswith("_")}
    try:
        return record_admin.update_record(session, spec, row, changes, ctx, force=force)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="التعديل يخالف ارتباطاً قائماً (مفتاح خارجي أو قيد فريد) — راجع القيمة المدخلة",
        )


@router.delete("/{key}/{row_id}")
def remove_row(
    key: str,
    row_id: int,
    force: bool = Query(default=False),
    ctx: AuthContext = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    spec = _spec_or_404(key)
    row = _row_or_404(session, spec, row_id)
    try:
        return record_admin.delete_record(session, spec, row, ctx, force=force)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"لا يمكن حذف البيان من {spec.label_ar}: مرتبط بحركات أو سجلات أخرى. "
                "احذف الحركات التابعة له أولاً أو استخدم الإلغاء/العكس من شاشته."
            ),
        )
