"""Fixed assets and straight-line depreciation.

A feed mill owns mixers, loaders, weighbridges and buildings. Booking them as a single
month's expense destroys both the profit figure and the balance sheet, so each asset is
capitalised here once and then depreciated one month at a time:

    Dr 5300 depreciation expense   /   Cr 1515 accumulated depreciation

Rules enforced
--------------
* Monthly charge = (cost − salvage) / useful life, in **cents**, and the *last* month
  absorbs the rounding residue, so the asset lands exactly on its salvage value.
* A month is charged **once** per asset — a unique (asset, period) row is the guard, so
  re-running the closing routine can never double the year's depreciation.
* Nothing is charged before the asset's depreciation start month, and nothing after it
  is fully depreciated.
* Disposal posts the accumulated depreciation and the book value out of the books and
  recognises the gain (4050) or the loss (5050) against what was actually received.
"""

from __future__ import annotations

import calendar
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import AssetDepreciation, FixedAsset
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now

CATEGORIES_AR = {
    "MACHINERY": "آلات ومعدات",
    "VEHICLES": "سيارات ومركبات",
    "BUILDINGS": "مباني وإنشاءات",
    "FURNITURE": "أثاث ومفروشات",
    "IT": "حاسبات وشبكات",
    "TOOLS": "عدد وأدوات",
    "OTHER": "أخرى",
}

DEFAULT_LIFE_MONTHS = {
    "MACHINERY": 120,
    "VEHICLES": 60,
    "BUILDINGS": 300,
    "FURNITURE": 96,
    "IT": 36,
    "TOOLS": 60,
    "OTHER": 60,
}

STATUS_AR = {
    "IN_SERVICE": "قيد الاستخدام",
    "FULLY_DEPRECIATED": "مُستهلك بالكامل",
    "DISPOSED": "مستبعد/مُباع",
}


def _period(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _first_of(period: str) -> str:
    return f"{period}-01"


def monthly_charge(asset: FixedAsset) -> float:
    """The steady monthly charge, in cents."""
    base = money_utils.money(asset.depreciable_base)
    if asset.useful_life_months <= 0:
        return 0.0
    return money_utils.money(money_utils.dec(base) / money_utils.dec(asset.useful_life_months))


def create_asset(
    session: Session,
    *,
    name: str,
    cost: float,
    category: str = "MACHINERY",
    salvage_value: float = 0.0,
    useful_life_months: Optional[int] = None,
    purchase_date: Optional[str] = None,
    depreciation_start: Optional[str] = None,
    location: Optional[str] = None,
    serial_number: Optional[str] = None,
    notes: Optional[str] = None,
    username: str = "system",
    user_role: str = "accountant",
) -> FixedAsset:
    category = (category or "MACHINERY").upper()
    if category not in CATEGORIES_AR:
        raise ValueError(f"تصنيف الأصل «{category}» غير معروف")
    if float(cost or 0) <= 0:
        raise ValueError("تكلفة الأصل يجب أن تكون أكبر من صفر")
    if float(salvage_value or 0) < 0:
        raise ValueError("القيمة التخريدية لا يمكن أن تكون سالبة")
    if float(salvage_value or 0) > float(cost):
        raise ValueError("القيمة التخريدية لا يمكن أن تتجاوز تكلفة الأصل")
    life = int(useful_life_months or DEFAULT_LIFE_MONTHS.get(category, 60))
    if life <= 0:
        raise ValueError("العمر الإنتاجي بالأشهر يجب أن يكون أكبر من صفر")

    purchased = _parse_date(purchase_date) or local_now()
    start = (depreciation_start or purchased.strftime("%Y-%m-%d"))[:10]

    asset = FixedAsset(
        asset_code=next_serial_code(session, FixedAsset, "asset_code", "FA", width=4, with_year=True),
        name=name.strip()[:160],
        category=category,
        cost=money_utils.money(cost),
        salvage_value=money_utils.money(salvage_value),
        useful_life_months=life,
        purchase_date=purchased,
        depreciation_start=start,
        accumulated_depreciation=0.0,
        status="IN_SERVICE",
        location=location,
        serial_number=serial_number,
        notes=notes,
        created_by=username,
    )
    session.add(asset)
    session.flush()

    entry = ledger.post_entry(
        session,
        entry_date=purchased.strftime("%Y-%m-%d"),
        description=f"شراء أصل ثابت — {asset.name} ({asset.asset_code})",
        lines=[(ledger.FIXED_ASSETS, asset.cost, 0.0), (ledger.CASH, 0.0, asset.cost)],
        source_type="ASSET_PURCHASE",
        source_id=asset.id,
        reference=asset.asset_code,
        username=username,
    )
    asset.journal_entry_id = entry.id if entry else None
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_FIXED_ASSET",
        entity_type="FixedAsset",
        entity_id=asset.asset_code,
        new_value={
            "name": asset.name,
            "cost": asset.cost,
            "life_months": asset.useful_life_months,
            "monthly_charge": monthly_charge(asset),
        },
    )
    return asset


def run_depreciation(
    session: Session,
    *,
    year: int,
    month: int,
    username: str = "system",
    user_role: str = "accountant",
    dry_run: bool = False,
    aggregate_entry: bool = False,
) -> dict[str, Any]:
    """Charge one month of depreciation for every eligible asset (idempotent).

    ``aggregate_entry=True`` books the whole month as **one** journal entry instead of one
    entry per machine: the accountant sees a single "إهلاك يوليو" line, which is what the
    monthly closing actually needs, while each asset still keeps its own depreciation row.
    """
    if not 1 <= int(month) <= 12:
        raise ValueError("الشهر يجب أن يكون بين 1 و 12")
    period = _period(int(year), int(month))
    last_day = calendar.monthrange(int(year), int(month))[1]
    entry_date = f"{period}-{last_day:02d}"

    assets = session.scalars(
        select(FixedAsset).where(FixedAsset.status.in_(("IN_SERVICE", "FULLY_DEPRECIATED")))
    ).all()
    rows: list[dict[str, Any]] = []
    pending: list[tuple[FixedAsset, float, float]] = []
    total = 0.0
    posted = 0
    skipped = 0

    for asset in assets:
        existing = session.scalar(
            select(AssetDepreciation).where(
                AssetDepreciation.asset_id == asset.id, AssetDepreciation.period == period
            )
        )
        if existing is not None:
            skipped += 1
            rows.append(
                {
                    "asset_code": asset.asset_code,
                    "name": asset.name,
                    "amount": existing.amount,
                    "status": "ALREADY_POSTED",
                    "status_ar": "مُحمَّل مسبقاً",
                }
            )
            continue
        if asset.status == "DISPOSED":
            continue
        start = (asset.depreciation_start or "")[:10]
        if start and start > entry_date:
            skipped += 1
            rows.append(
                {
                    "asset_code": asset.asset_code,
                    "name": asset.name,
                    "amount": 0.0,
                    "status": "NOT_STARTED",
                    "status_ar": "لم يبدأ إهلاكه بعد",
                }
            )
            continue

        remaining = money_utils.sub(asset.depreciable_base, asset.accumulated_depreciation)
        if remaining <= 0:
            if asset.status != "FULLY_DEPRECIATED":
                asset.status = "FULLY_DEPRECIATED"
            skipped += 1
            rows.append(
                {
                    "asset_code": asset.asset_code,
                    "name": asset.name,
                    "amount": 0.0,
                    "status": "FULLY_DEPRECIATED",
                    "status_ar": "مُستهلك بالكامل",
                }
            )
            continue

        charge = min(monthly_charge(asset), remaining)
        charge = money_utils.money(charge)
        if charge <= 0:
            continue

        if not dry_run:
            acc = money_utils.money(money_utils.dec(asset.accumulated_depreciation) + money_utils.dec(charge))
            asset.accumulated_depreciation = acc
            if money_utils.sub(asset.depreciable_base, acc) <= 0:
                asset.status = "FULLY_DEPRECIATED"
            pending.append((asset, charge, acc))
            posted += 1
        total = money_utils.money(money_utils.dec(total) + money_utils.dec(charge))
        rows.append(
            {
                "asset_code": asset.asset_code,
                "name": asset.name,
                "amount": charge,
                "accumulated": money_utils.money(asset.accumulated_depreciation),
                "book_value": money_utils.sub(asset.cost, asset.accumulated_depreciation),
                "status": "POSTED",
                "status_ar": "مُحمَّل",
            }
        )

    if pending and not dry_run:
        if aggregate_entry:
            # One entry for the whole month — the figure the closing actually needs.
            entry = ledger.post_entry(
                session,
                entry_date=entry_date,
                description=f"إهلاك {period} — إجمالي {len(pending)} أصلاً",
                lines=[
                    (ledger.DEPRECIATION_EXPENSE, money_utils.money(sum(c for _, c, _ in pending)), 0.0),
                    (ledger.ACCUM_DEPRECIATION, 0.0, money_utils.money(sum(c for _, c, _ in pending))),
                ],
                source_type="DEPRECIATION",
                source_id=None,
                reference=period,
                username=username,
            )
            for asset, charge, acc in pending:
                session.add(
                    AssetDepreciation(
                        asset_id=asset.id,
                        period=period,
                        amount=charge,
                        accumulated_after=acc,
                        book_value_after=money_utils.sub(asset.cost, acc),
                        journal_entry_id=entry.id if entry else None,
                        posted_by=username,
                    )
                )
        else:
            for asset, charge, acc in pending:
                entry = ledger.post_entry(
                    session,
                    entry_date=entry_date,
                    description=f"إهلاك {period} — {asset.name} ({asset.asset_code})",
                    lines=[
                        (ledger.DEPRECIATION_EXPENSE, charge, 0.0),
                        (ledger.ACCUM_DEPRECIATION, 0.0, charge),
                    ],
                    source_type="DEPRECIATION",
                    source_id=asset.id,
                    reference=asset.asset_code,
                    username=username,
                )
                session.add(
                    AssetDepreciation(
                        asset_id=asset.id,
                        period=period,
                        amount=charge,
                        accumulated_after=acc,
                        book_value_after=money_utils.sub(asset.cost, acc),
                        journal_entry_id=entry.id if entry else None,
                        posted_by=username,
                    )
                )

    if not dry_run:
        session.flush()
        log_audit(
            session,
            username=username,
            user_role=user_role,
            action="RUN_DEPRECIATION",
            entity_type="AssetDepreciation",
            entity_id=period,
            new_value={"assets_charged": posted, "total": total, "skipped": skipped},
        )
    return {
        "period": period,
        "entry_date": entry_date,
        "dry_run": dry_run,
        "assets_charged": 0 if dry_run else posted,
        "would_charge": posted if dry_run else posted,
        "skipped": skipped,
        "total": total,
        "rows": rows,
        "message_ar": (
            f"معاينة: إهلاك {period} = {total:,.2f} ج.م على {posted} أصلاً — لم يُرحَّل شيء"
            if dry_run
            else f"تم تحميل إهلاك {period}: {total:,.2f} ج.م على {posted} أصلاً"
        ),
    }


def dispose_asset(
    session: Session,
    *,
    asset_id: int,
    proceeds: float = 0.0,
    reason: str = "",
    method: str = "CASH",
    username: str = "system",
    user_role: str = "accountant",
) -> dict[str, Any]:
    """Sell/scrap an asset: remove cost and accumulated depreciation, book the result."""
    asset = session.get(FixedAsset, asset_id)
    if asset is None:
        raise ValueError("الأصل غير موجود")
    if asset.status == "DISPOSED":
        raise ValueError("الأصل مستبعد بالفعل")
    proceeds = money_utils.money(max(0.0, float(proceeds or 0)))
    book_value = money_utils.sub(asset.cost, asset.accumulated_depreciation)
    result = money_utils.sub(proceeds, book_value)   # + gain, − loss
    cash_account = ledger.BANK if str(method).upper() == "BANK" else ledger.CASH

    lines = [
        (ledger.ACCUM_DEPRECIATION, asset.accumulated_depreciation, 0.0),
        (ledger.FIXED_ASSETS, 0.0, asset.cost),
        (cash_account, proceeds, 0.0),
    ]
    if result > 0:
        lines.append((ledger.GAIN_ON_DISPOSAL, 0.0, result))
    elif result < 0:
        lines.append((ledger.LOSS_ON_DISPOSAL, -result, 0.0))

    entry = ledger.post_entry(
        session,
        entry_date=local_now().strftime("%Y-%m-%d"),
        description=f"استبعاد/بيع أصل — {asset.name} ({asset.asset_code})",
        lines=lines,
        source_type="ASSET_DISPOSAL",
        source_id=asset.id,
        reference=asset.asset_code,
        username=username,
    )
    asset.status = "DISPOSED"
    asset.disposed_at = local_now()
    asset.disposal_proceeds = proceeds
    asset.disposal_reason = (reason or "")[:255]
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="DISPOSE_FIXED_ASSET",
        entity_type="FixedAsset",
        entity_id=asset.asset_code,
        old_value={"book_value": book_value, "accumulated": asset.accumulated_depreciation},
        new_value={"proceeds": proceeds, "result": result, "method": method, "reason": reason},
    )
    return {
        "asset_code": asset.asset_code,
        "book_value": book_value,
        "proceeds": proceeds,
        "result": result,
        "result_ar": "ربح" if result > 0 else ("خسارة" if result < 0 else "تعادل"),
        "journal_entry": entry.entry_number if entry else None,
    }


def asset_register(session: Session) -> dict[str, Any]:
    """The register an auditor asks for: cost, accumulated, book value per asset."""
    assets = session.scalars(select(FixedAsset).order_by(FixedAsset.id)).all()
    rows = []
    for a in assets:
        rows.append(
            {
                "id": a.id,
                "asset_code": a.asset_code,
                "name": a.name,
                "category": a.category,
                "category_ar": CATEGORIES_AR.get(a.category, a.category),
                "purchase_date": a.purchase_date.strftime("%Y-%m-%d"),
                "cost": a.cost,
                "salvage_value": a.salvage_value,
                "useful_life_months": a.useful_life_months,
                "monthly_charge": monthly_charge(a),
                "accumulated_depreciation": a.accumulated_depreciation,
                "book_value": a.book_value,
                "status": a.status,
                "status_ar": STATUS_AR.get(a.status, a.status),
                "location": a.location,
            }
        )
    active = [r for r in rows if r["status"] != "DISPOSED"]
    charged_this_year = session.scalar(
        select(func.coalesce(func.sum(AssetDepreciation.amount), 0.0)).where(
            AssetDepreciation.period.like(f"{local_now().year}-%")
        )
    ) or 0.0
    return {
        "assets": rows,
        "count": len(rows),
        "active_count": len(active),
        "total_cost": money_utils.total(r["cost"] for r in active),
        "total_accumulated": money_utils.total(r["accumulated_depreciation"] for r in active),
        "total_book_value": money_utils.total(r["book_value"] for r in active),
        "depreciation_this_year": money_utils.money(charged_this_year),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[: len(fmt) + 4], fmt)
        except ValueError:
            continue
    return None
