"""Consumption by customer and material, keeping plant and entrusted stock distinct."""
from collections import defaultdict
from datetime import date

from sqlalchemy import func, select

from pluto_scada.db.models import (
    BatchConsumption, Customer, CustomerFinishedGoods, CustomerMaterial, CustomerMaterialIssue,
    FinishedProduct, Material, ProductionBatch, Recipe,
    TollMaterialSupply, TollWorkOrder, WorkOrder,
)


def consumption_details(session, customer_id=None, material_id=None, date_from=None, date_to=None, delivery_status=None):
    """Return source records. No proportioning of a batch for partial deliveries is implied."""
    owner = func.coalesce(ProductionBatch.customer_id, WorkOrder.customer_id)
    stmt = (select(BatchConsumption, ProductionBatch, Customer, Material, WorkOrder.order_number, Recipe.name)
            .join(ProductionBatch, ProductionBatch.id == BatchConsumption.batch_id)
            .outerjoin(WorkOrder, WorkOrder.id == ProductionBatch.work_order_id)
            .join(Customer, Customer.id == owner)
            .join(Material, Material.id == BatchConsumption.material_id)
            .outerjoin(Recipe, Recipe.id == ProductionBatch.recipe_id)
            .where(ProductionBatch.status == "COMPLETED"))
    if customer_id is not None:
        stmt = stmt.where(owner == customer_id)
    if material_id is not None:
        stmt = stmt.where(Material.id == material_id)
    if date_from:
        stmt = stmt.where(ProductionBatch.production_date >= date_from)
    if date_to:
        stmt = stmt.where(ProductionBatch.production_date <= date_to)
    if delivery_status:
        stmt = stmt.where(select(FinishedProduct.id).where(
            FinishedProduct.batch_id == ProductionBatch.id, FinishedProduct.customer_id == owner,
            FinishedProduct.delivery_status == delivery_status).exists())
    result = []
    for item, batch, customer, material, order, recipe_name in session.execute(stmt):
        result.append(dict(row_key=f"plant:{item.id}", customer_id=customer.id, customer_name=customer.name,
                           material_id=material.id, material_code=material.code, material_name=material.name,
                           recipe_name=recipe_name or "", date=batch.production_date, batch_ref=batch.batch_number,
                           order_number=order or "", source="PLANT", source_ar="المصنع",
                           planned_kg=float(item.planned_qty_kg),
                           qty_kg=float(item.actual_qty_kg), note="سجل إنتاج المصنع؛ قد تكون الكمية محسوبة"))

    # Load all issues for each selected order/material before attribution, even outside the
    # requested dates: old supply rows do not identify an issue or batch.
    issues_stmt = (select(CustomerMaterialIssue, CustomerMaterial, Customer, Material, TollWorkOrder, CustomerFinishedGoods)
                   .join(CustomerMaterial, CustomerMaterial.id == CustomerMaterialIssue.customer_material_id)
                   .join(Customer, Customer.id == CustomerMaterial.customer_id)
                   .outerjoin(Material, Material.id == CustomerMaterial.material_id)
                   .join(TollWorkOrder, TollWorkOrder.id == CustomerMaterialIssue.toll_work_order_id)
                   .outerjoin(CustomerFinishedGoods, CustomerFinishedGoods.toll_work_order_id == TollWorkOrder.id))
    if customer_id is not None:
        issues_stmt = issues_stmt.where(CustomerMaterial.customer_id == customer_id)
    if material_id is not None:
        issues_stmt = issues_stmt.where(CustomerMaterial.material_id == material_id)
    issues = session.execute(issues_stmt).all()
    groups = defaultdict(list)
    for record in issues:
        issue, cm, *_ = record
        groups[(issue.toll_work_order_id, cm.id)].append(record)
    supplies = defaultdict(float)
    for wo_id, cm_id, qty in session.execute(select(TollMaterialSupply.toll_work_order_id,
                                                      TollMaterialSupply.customer_material_id,
                                                      TollMaterialSupply.qty_kg)):
        supplies[(wo_id, cm_id)] += float(qty or 0)
    for key, records in groups.items():
        supply = supplies[key]
        # Supply has no batch reference. Only a single issue in the order can be
        # safely split; otherwise expose the whole quantity as unallocated.
        ambiguous = supply > 0 and (len(records) != 1 or supply > float(records[0][0].qty_actual_kg) + 0.001)
        for issue, cm, customer, mat, wo, finished in records:
            day = str(issue.issued_at or "")[:10]
            if date_from and day < date_from or date_to and day > date_to:
                continue
            if delivery_status:
                if finished is None:
                    continue
                status = ("DELIVERED" if finished.qty_remaining_kg <= 0 else
                          "PARTIAL" if float(finished.qty_delivered_kg or 0) > 0 else "IN_STOCK")
                if status != delivery_status:
                    continue
            base = dict(customer_id=customer.id, customer_name=customer.name, material_id=cm.material_id,
                        material_code=(mat.code if mat else cm.code), material_name=(mat.name if mat else cm.name),
                        recipe_name=(wo.recipe.name if wo.recipe else ""),
                        date=day, batch_ref=issue.batch_ref or "", order_number=wo.order_number,
                        planned_kg=float(issue.qty_theoretical_kg or 0))
            qty = float(issue.qty_actual_kg or 0)
            if ambiguous:
                result.append(dict(**base, row_key=f"unknown:{issue.id}", source="UNKNOWN", source_ar="غير محدد",
                                   qty_kg=qty, note="تغطية المصنع غير مرتبطة بباتشة؛ يلزم مراجعة توزيع الملكية"))
            else:
                customer_qty = max(0, qty - supply)
                if customer_qty or not supply:
                    result.append(dict(**base, row_key=f"trust:{issue.id}", source="CUSTOMER", source_ar="أمانة العميل",
                                       qty_kg=customer_qty, note="مسحوب من أمانة العميل"))
                if supply:
                    result.append(dict(**base, row_key=f"supply:{issue.id}", source="PLANT", source_ar="المصنع",
                                       qty_kg=supply, note="تغطية من المصنع لأمر تصنيع العميل"))
    return sorted(result, key=lambda r: (r["date"], r["row_key"]), reverse=True)


def consumption_summary(details):
    groups = {}
    for row in details:
        key = (row["customer_id"], row["material_id"], row["material_code"])
        group = groups.setdefault(key, dict(row_key=f"{key[0]}:{key[1]}:{key[2]}", customer_id=key[0],
            customer_name=row["customer_name"], material_id=key[1], material_code=key[2], material_name=row["material_name"],
            plant_kg=0., customer_kg=0., unknown_kg=0., batches=set()))
        group[{"PLANT": "plant_kg", "CUSTOMER": "customer_kg", "UNKNOWN": "unknown_kg"}[row["source"]]] += row["qty_kg"]
        if row["batch_ref"]:
            group["batches"].add((row["order_number"], row["batch_ref"]))
    rows = []
    for group in groups.values():
        group["batches"] = len(group["batches"])
        for field in ("plant_kg", "customer_kg", "unknown_kg"):
            group[field] = round(group[field], 3)
        group["total_kg"] = round(group["plant_kg"] + group["customer_kg"] + group["unknown_kg"], 3)
        rows.append(group)
    return sorted(rows, key=lambda r: (-r["total_kg"], r["customer_name"], r["material_name"]))


# --------------------------------------------------------------------------- #
# معدلات الاستهلاك عبر الزمن — تجميع يومي / أسبوعي / شهري
# --------------------------------------------------------------------------- #
def _period_key(day: str, period: str) -> str:
    """يحوّل تاريخاً (YYYY-MM-DD) إلى مفتاح الفترة: يوم كامل، أسبوع ISO، أو شهر."""
    d = (day or "")[:10]
    try:
        dt = date.fromisoformat(d)
    except ValueError:
        return d or "—"
    if period == "month":
        return d[:7]
    if period == "week":
        iso = dt.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    return d


def consumption_timeseries(details, period: str = "day") -> list[dict]:
    """يسلسل صفوف consumption_details إلى فترات زمنية لكل عميل/خامة/ملكية/تركيبة.

    كل صف ناتج يجمع: عدد الحركات، الكمية الفعلية، الكمية المخططة (النظرية)،
    والفرق والنسبة — فيُقرأ الانحراف مباشرة من الجدول.
    """
    period = (period or "day").lower()
    if period not in ("day", "week", "month"):
        period = "day"
    groups: dict[tuple, dict] = {}
    for row in details:
        key = (
            _period_key(row.get("date", ""), period),
            row.get("customer_id"),
            row.get("material_id"),
            row.get("source", ""),
            row.get("recipe_name", ""),
        )
        g = groups.get(key)
        if g is None:
            g = groups[key] = dict(
                period=key[0],
                customer_id=row.get("customer_id"),
                customer_name=row.get("customer_name", ""),
                material_id=row.get("material_id"),
                material_code=row.get("material_code", ""),
                material_name=row.get("material_name", ""),
                source=row.get("source", ""),
                source_ar=row.get("source_ar", ""),
                recipe_name=row.get("recipe_name", ""),
                entries=0,
                qty_kg=0.0,
                planned_kg=0.0,
                batches=set(),
            )
        g["entries"] += 1
        g["qty_kg"] += float(row.get("qty_kg") or 0.0)
        g["planned_kg"] += float(row.get("planned_kg") or 0.0)
        if row.get("batch_ref"):
            g["batches"].add(row.get("batch_ref"))
    out = []
    for g in groups.values():
        planned = round(g["planned_kg"], 3)
        actual = round(g["qty_kg"], 3)
        diff = round(actual - planned, 3)
        out.append({
            "period": g["period"],
            "customer_id": g["customer_id"],
            "customer_name": g["customer_name"],
            "material_id": g["material_id"],
            "material_code": g["material_code"],
            "material_name": g["material_name"],
            "source": g["source"],
            "source_ar": g["source_ar"],
            "recipe_name": g["recipe_name"],
            "entries": g["entries"],
            "batches": len(g["batches"]),
            "planned_kg": planned,
            "qty_kg": actual,
            "diff_kg": diff,
            "diff_pct": round(diff / planned * 100.0, 2) if planned else 0.0,
        })
    return sorted(out, key=lambda r: (r["period"], r["customer_name"], r["material_name"]), reverse=True)


# --------------------------------------------------------------------------- #
# تسوية ما بعد التصنيع لدى الغير — متوقع بالتركيبة × مستهلك فعلي × منتج تام
# --------------------------------------------------------------------------- #
def reconciliation(session, customer_id=None, work_order_id=None, date_from=None, date_to=None):
    """مطابقة ما بعد التصنيع: متوقع حسب التركيبة مقابل الفعلي المسجّل لكل أمر.

    ثلاثة أقسام:
      * ``lines``     — سطر لكل (أمر تصنيع × خامة): متوقع من التركيبة، المسحوب
                        من أمانة العميل، وتغطية المصنع، مع فرق الاستهلاك.
      * ``plant_lines`` — سطر لكل (باتشة مصنع × خامة) لعملاء التصنيع: مخطط
                        مقابل فعلي من BatchConsumption.
      * ``finished_goods`` / ``materials`` — المنتج التام المتبقي وأرصدة الأمانة.
    """
    from pluto_scada.services import toll_service

    def _in(d) -> bool:
        day = (d or "")[:10]
        if date_from and day and day < date_from:
            return False
        if date_to and day and day > date_to:
            return False
        return True

    stmt = select(TollWorkOrder).order_by(TollWorkOrder.id.desc())
    if customer_id:
        stmt = stmt.where(TollWorkOrder.customer_id == customer_id)
    if work_order_id:
        stmt = stmt.where(TollWorkOrder.id == work_order_id)
    orders = [wo for wo in session.scalars(stmt).all() if wo.status != "CANCELLED"]

    lines: list[dict] = []
    finished_rows: list[dict] = []
    totals = {"expected_kg": 0.0, "theoretical_kg": 0.0, "actual_kg": 0.0,
              "plant_supplied_kg": 0.0, "produced_kg": 0.0, "delivered_kg": 0.0,
              "remaining_kg": 0.0}

    for wo in orders:
        day = (wo.released_at.strftime("%Y-%m-%d") if wo.released_at else "")
        if not _in(day):
            continue
        batches = float(wo.qty_required_kg or 0.0) / max(1e-9, float(wo.recipe.batch_size_kg or 1.0))

        # المتوقع من تركيبة العميل المرجعية (نسخة سنترال أو قديمة)
        expected: dict[int, dict] = {}
        for it in (wo.recipe.items or []):
            acct = session.get(CustomerMaterial, it.customer_material_id)
            if acct is None:
                continue
            mat = session.get(Material, acct.material_id) if acct.material_id else None
            expected[it.customer_material_id] = {
                "material_id": acct.material_id,
                "material_code": mat.code if mat else acct.code,
                "material_name": mat.name if mat else acct.name,
                "expected_kg": round(float(it.qty_per_batch_kg or 0.0) * batches, 3),
            }

        # الفعلي: مسحوبات أمانة العميل + تغطية المصنع (تُسجَّل على نفس الخامة)
        issues = session.scalars(
            select(CustomerMaterialIssue).where(CustomerMaterialIssue.toll_work_order_id == wo.id)
        ).all()
        actual: dict[int, dict] = {}
        for issue in issues:
            if not _in(issue.issued_at.strftime("%Y-%m-%d") if issue.issued_at else ""):
                continue
            acct = session.get(CustomerMaterial, issue.customer_material_id)
            if acct is None:
                continue
            mat = session.get(Material, acct.material_id) if acct.material_id else None
            slot = actual.setdefault(issue.customer_material_id, {
                "material_id": acct.material_id,
                "material_code": mat.code if mat else acct.code,
                "material_name": mat.name if mat else acct.name,
                "theoretical_kg": 0.0, "actual_kg": 0.0, "batches": set(),
            })
            slot["theoretical_kg"] += float(issue.qty_theoretical_kg or 0.0)
            slot["actual_kg"] += float(issue.qty_actual_kg or 0.0)
            if issue.batch_ref:
                slot["batches"].add(issue.batch_ref)

        supplies = session.execute(
            select(TollMaterialSupply.material_id, func.coalesce(func.sum(TollMaterialSupply.qty_kg), 0.0))
            .where(TollMaterialSupply.toll_work_order_id == wo.id)
            .group_by(TollMaterialSupply.material_id)
        ).all()
        supplied = {mid: round(float(q or 0.0), 3) for mid, q in supplies}

        fg = session.scalar(
            select(CustomerFinishedGoods).where(CustomerFinishedGoods.toll_work_order_id == wo.id)
        )

        keys = set(expected) | set(actual)
        for key in sorted(keys):
            exp = expected.get(key, {})
            act = actual.get(key, {})
            # التغطية تُنسب لخامة المصنع نفسها — نطابقها على material_id
            plant_kg = 0.0
            mid = exp.get("material_id") or act.get("material_id")
            if mid is not None:
                plant_kg = supplied.get(mid, 0.0)
            expected_kg = exp.get("expected_kg", 0.0)
            actual_kg = round(act.get("actual_kg", 0.0), 3)
            theoretical_kg = round(act.get("theoretical_kg", 0.0), 3)
            diff = round(actual_kg - expected_kg, 3)
            lines.append({
                "row_key": f"wo:{wo.id}:{key}",
                "scope": "TOLL",
                "scope_ar": "تصنيع لدى الغير",
                "order_number": wo.order_number,
                "customer_id": wo.customer_id,
                "customer_name": wo.customer.name if wo.customer else "",
                "recipe_name": wo.recipe.name if wo.recipe else "",
                "batch_ref": ", ".join(sorted(act.get("batches") or set())) or "-",
                "material_id": mid,
                "material_code": exp.get("material_code") or act.get("material_code") or "",
                "material_name": exp.get("material_name") or act.get("material_name") or "",
                "expected_kg": expected_kg,
                "theoretical_kg": theoretical_kg,
                "actual_kg": actual_kg,
                "plant_supplied_kg": plant_kg,
                "diff_vs_expected_kg": diff,
                "diff_pct": round(diff / expected_kg * 100.0, 2) if expected_kg else 0.0,
                "theory_vs_actual_kg": round(actual_kg - theoretical_kg, 3),
                "status": wo.status,
                "date": day,
            })
            totals["expected_kg"] += expected_kg
            totals["theoretical_kg"] += theoretical_kg
            totals["actual_kg"] += actual_kg
            totals["plant_supplied_kg"] += plant_kg

        if fg is not None:
            produced = round(float(fg.qty_produced_kg or 0.0), 3)
            delivered = round(float(fg.qty_delivered_kg or 0.0), 3)
            remaining = round(fg.qty_remaining_kg, 3)
            finished_rows.append({
                "row_key": f"fg:{fg.id}",
                "order_number": wo.order_number,
                "customer_id": wo.customer_id,
                "customer_name": fg.customer.name if fg.customer else "",
                "product_name": fg.product_name,
                "produced_kg": produced,
                "delivered_kg": delivered,
                "remaining_kg": remaining,
            })
            totals["produced_kg"] += produced
            totals["delivered_kg"] += delivered
            totals["remaining_kg"] += remaining

    # باتشات المصنع لعملاء التصنيع: مخطط مقابل فعلي من BatchConsumption
    owner = func.coalesce(ProductionBatch.customer_id, WorkOrder.customer_id)
    pb_stmt = (select(BatchConsumption, ProductionBatch, Customer, Material, WorkOrder.order_number)
               .join(ProductionBatch, ProductionBatch.id == BatchConsumption.batch_id)
               .outerjoin(WorkOrder, WorkOrder.id == ProductionBatch.work_order_id)
               .join(Customer, Customer.id == owner)
               .join(Material, Material.id == BatchConsumption.material_id)
               .where(ProductionBatch.status == "COMPLETED"))
    if customer_id:
        pb_stmt = pb_stmt.where(owner == customer_id)
    if date_from:
        pb_stmt = pb_stmt.where(ProductionBatch.production_date >= date_from)
    if date_to:
        pb_stmt = pb_stmt.where(ProductionBatch.production_date <= date_to)

    plant_groups: dict[tuple, dict] = {}
    for item, batch, customer, material, order in session.execute(pb_stmt).all():
        key = (batch.batch_number, material.id)
        g = plant_groups.get(key)
        if g is None:
            g = plant_groups[key] = dict(
                row_key=f"pb:{batch.id}:{material.id}",
                scope="PLANT", scope_ar="باتشة المصنع",
                order_number=order or "", batch_ref=batch.batch_number,
                customer_id=customer.id, customer_name=customer.name,
                material_id=material.id, material_code=material.code, material_name=material.name,
                planned_kg=0.0, actual_kg=0.0, date=batch.production_date,
            )
        g["planned_kg"] += float(item.planned_qty_kg or 0.0)
        g["actual_kg"] += float(item.actual_qty_kg or 0.0)
    plant_lines = []
    for g in plant_groups.values():
        planned = round(g["planned_kg"], 3)
        actual = round(g["actual_kg"], 3)
        diff = round(actual - planned, 3)
        plant_lines.append({
            **{k: g[k] for k in ("row_key", "scope", "scope_ar", "order_number", "batch_ref",
                                 "customer_id", "customer_name", "material_id", "material_code",
                                 "material_name", "date")},
            "expected_kg": planned, "theoretical_kg": planned, "actual_kg": actual,
            "plant_supplied_kg": 0.0, "diff_vs_expected_kg": diff,
            "diff_pct": round(diff / planned * 100.0, 2) if planned else 0.0,
            "theory_vs_actual_kg": diff,
            "status": "COMPLETED",
        })

    # أرصدة أمانة الخامات لكل عميل له حركة تصنيع
    cust_ids = {ln["customer_id"] for ln in lines} | {ln["customer_id"] for ln in plant_lines}
    if customer_id:
        cust_ids.add(customer_id)
    materials = []
    for cid in sorted(c for c in cust_ids if c):
        materials.extend(toll_service.balances(session, cid))

    for k in totals:
        totals[k] = round(totals[k], 3)
    totals["lines_count"] = len(lines) + len(plant_lines)
    totals["toll_lines_count"] = len(lines)
    totals["plant_lines_count"] = len(plant_lines)
    totals["finished_goods_count"] = len(finished_rows)

    return {
        # «lines» موحّدة (أوامر التصنيع + باتشات المصنع) حتى تعرضها الشاشة بجدول واحد؛
        # والتفصيل الأصلي يبقى متاحاً في plant_lines.
        "lines": lines + plant_lines,
        "toll_lines": lines,
        "finished_goods": finished_rows,
        "materials": materials,
        "summary": totals,
        "filters": {"customer_id": customer_id, "work_order_id": work_order_id,
                    "date_from": date_from, "date_to": date_to},
    }
