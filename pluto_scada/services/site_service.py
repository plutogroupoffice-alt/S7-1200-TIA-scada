"""Sites: one database, several plants.

A second plant must not mean a second installation. This module keeps a small registry of
sites and tags every operational document with the site it belongs to, so a manager can ask
"what did the Delta branch produce and sell this month?" without a data warehouse.

Scope, stated plainly: this is **single-database multi-site**. There is one chart of
accounts, one ledger, one audit hash chain and one spare-parts store. Documents are tagged
and filterable by site; they are not cryptographically separated. True multi-tenant
isolation (a database per tenant) is a different project and is deliberately not attempted
here — pretending otherwise would be worse than saying so.
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import Site
from pluto_scada.services.audit_service import log_audit
from pluto_scada.timeutil import local_now


def ensure_default_site(session: Session) -> Site:
    """Guarantee that a default site exists — called on every boot."""
    site = session.scalar(select(Site).where(Site.is_default.is_(True)))
    if site is not None:
        return site
    any_site = session.scalar(select(Site).order_by(Site.id))
    if any_site is not None:
        any_site.is_default = True
        session.flush()
        return any_site
    site = Site(
        code="SITE-01",
        name="المصنع الرئيسي",
        address=None,
        timezone="Africa/Cairo",
        currency="EGP",
        is_default=True,
        is_active=True,
    )
    session.add(site)
    session.flush()
    return site


def default_site_id(session: Session) -> Optional[int]:
    """The id every new operational document defaults to."""
    try:
        site = ensure_default_site(session)
        return site.id
    except Exception:
        return None


def list_sites(session: Session) -> list[dict[str, Any]]:
    ensure_default_site(session)
    rows = session.scalars(select(Site).order_by(Site.is_default.desc(), Site.id)).all()
    return [
        {
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "address": s.address,
            "phone": s.phone,
            "tax_id": s.tax_id,
            "timezone": s.timezone,
            "currency": s.currency,
            "is_default": s.is_default,
            "is_active": s.is_active,
            "created_at": s.created_at.strftime("%Y-%m-%d"),
        }
        for s in rows
    ]


def create_site(
    session: Session,
    *,
    name: str,
    code: Optional[str] = None,
    address: Optional[str] = None,
    phone: Optional[str] = None,
    tax_id: Optional[str] = None,
    username: str = "system",
    user_role: str = "admin",
) -> Site:
    name = (name or "").strip()
    if not name:
        raise ValueError("اسم الموقع مطلوب")
    code = (code or "").strip() or f"SITE-{len(list_sites(session)) + 1:02d}"
    if session.scalar(select(Site).where(Site.code == code)) is not None:
        raise ValueError(f"كود الموقع «{code}» مستخدم بالفعل")
    if session.scalar(select(Site).where(Site.name == name)) is not None:
        raise ValueError("يوجد موقع بنفس الاسم")
    site = Site(code=code, name=name, address=address, phone=phone, tax_id=tax_id, is_active=True)
    session.add(site)
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_SITE",
        entity_type="Site",
        entity_id=site.code,
        new_value={"name": name, "address": address},
    )
    return site


def set_default_site(
    session: Session, *, site_id: int, username: str = "system", user_role: str = "admin"
) -> Site:
    site = session.get(Site, site_id)
    if site is None:
        raise ValueError("الموقع غير موجود")
    for row in session.scalars(select(Site).where(Site.is_default.is_(True))).all():
        row.is_default = False
    site.is_default = True
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="SET_DEFAULT_SITE",
        entity_type="Site",
        entity_id=site.code,
        new_value={"name": site.name},
    )
    return site


def update_site(
    session: Session,
    *,
    site_id: int,
    changes: dict[str, Any],
    username: str = "system",
    user_role: str = "admin",
) -> Site:
    site = session.get(Site, site_id)
    if site is None:
        raise ValueError("الموقع غير موجود")
    allowed = {"name", "address", "phone", "tax_id", "timezone", "currency", "is_active"}
    changed: dict[str, Any] = {}
    for key, value in changes.items():
        if key not in allowed or value is None:
            continue
        setattr(site, key, value)
        changed[key] = value
    if not changed:
        raise ValueError("لا توجد تغييرات صالحة")
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="UPDATE_SITE",
        entity_type="Site",
        entity_id=site.code,
        new_value=changed,
    )
    return site


def stamp(session: Session, obj: Any) -> Any:
    """Tag a new operational document with the default site (no-op if already set)."""
    if getattr(obj, "site_id", None):
        return obj
    try:
        obj.site_id = default_site_id(session)
    except Exception:
        pass
    return obj


def current_label(session: Session) -> str:
    site = ensure_default_site(session)
    return site.name
