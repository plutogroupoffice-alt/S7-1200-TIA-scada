"""2.10.0 — شاشات «جدول واحد + فورم واحد»: ما تحتاجه الواجهة من الخادم.

الشاشات الجديدة لا تحسب شيئاً بنفسها: تتصل بمسارات قائمة. هذا الملف يثبت أن
الخادم يعطيها ما تحتاجه بالضبط:

1. **المنتج النهائي**: فلاتر التركيبة/العميل/الفترة/حالة البيع/المتاح، ونموذج واحد
   لتعديل بيان الدفعة (PATCH) بلا مسار إنشاء يدوي مكرر.
2. **الخامات**: كتالوج واحد + حركة خامة (دخول/خروج) من سجل المخزون القائم.
3. **الأطراف**: عملاء وموردون من مسارين قائمين بنفس شكل الصف.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.main import app
from pluto_scada.runtime.scada_runtime import runtime_instance


def _seed(session):
    from datetime import datetime

    from pluto_scada.db.models import (
        Customer,
        FinishedProduct,
        Material,
        ProductionBatch,
        RawMaterialStock,
        Recipe,
        RecipeVersion,
        Supplier,
        WorkOrder,
    )

    mat = Material(code="M-HUB", name="خامة الشاشة", unit="KG")
    sup = Supplier(code="S-HUB", name="مورد الشاشة")
    cust = Customer(code="C-HUB", name="عميل الشاشة", customer_type="WHOLESALE")
    toll = Customer(code="C-HUB-T", name="عميل تصنيع الشاشة", customer_type="TOLL")
    session.add_all([mat, sup, cust, toll])
    session.flush()

    recipe = Recipe(
        code="R-HUB",
        name="تركيبة الشاشة",
        default_batch_size_kg=1000,
        status="APPROVED",
    )
    session.add(recipe)
    session.flush()
    version = RecipeVersion(
        recipe_id=recipe.id, version_no=1, status="APPROVED", batch_size_kg=1000
    )
    session.add(version)
    session.flush()

    wo = WorkOrder(
        order_number="WO-HUB-1",
        customer_id=cust.id,
        recipe_id=recipe.id,
        recipe_version_id=version.id,
        total_required_kg=2000,
        batch_size_kg=1000,
        planned_batches=2,
        actual_produced_kg=2000,
        status="PRODUCED",
    )
    session.add(wo)
    session.flush()

    batch = ProductionBatch(
        batch_uid="HUB-BATCH-1",
        batch_number="B-HUB-1",
        work_order_id=wo.id,
        recipe_id=recipe.id,
        production_date="2026-05-04",
        started_at=datetime(2026, 5, 4, 8, 0),
        status="COMPLETED",
        is_simulated=False,
    )
    session.add(batch)
    session.flush()

    lot_a = FinishedProduct(
        product_code="FP-HUB-A",
        batch_id=batch.id,
        work_order_id=wo.id,
        recipe_id=recipe.id,
        customer_id=cust.id,
        production_date="2026-05-04",
        quantity_kg=1000,
        unit_cost_per_kg=10,
        cost_total=10000,
        sales_status="IN_STOCK",
        delivery_status="IN_STOCK",
        warehouse_location="مخزن المنتج التام",
    )
    lot_b = FinishedProduct(
        product_code="FP-HUB-B",
        batch_id=batch.id,
        work_order_id=wo.id,
        recipe_id=recipe.id,
        customer_id=None,
        production_date="2026-02-01",
        quantity_kg=500,
        unit_cost_per_kg=11,
        cost_total=5500,
        sales_status="INVOICED",
        delivery_status="DELIVERED",
        warehouse_location="مخزن المنتج التام",
    )
    session.add_all([lot_a, lot_b])
    session.flush()

    session.add(
        RawMaterialStock(
            material_id=mat.id,
            warehouse_location="مخزن الخامات الرئيسي",
            current_qty_kg=1200,
            avg_cost_per_kg=12.5,
        )
    )
    session.commit()
    return {
        "material": mat.id,
        "customer": cust.id,
        "toll_customer": toll.id,
        "supplier": sup.id,
        "recipe": recipe.id,
        "work_order": wo.id,
        "lot_a": lot_a.id,
        "lot_b": lot_b.id,
    }


@pytest.fixture()
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    db_path = tmp_path / "screens.sqlite3"
    bkp = tmp_path / "backups"
    bkp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "BACKUP_DIR", bkp)
    db_engine.reconfigure_engine(db_path)
    bootstrap_database()
    runtime_instance.load_config_from_db()
    with db_engine.SessionLocal() as s:
        ids = _seed(s)
    client = TestClient(app)
    tok = client.post(
        "/api/auth/login", json={"username": "admin", "password": "Pluto@2026"}
    ).json()["access_token"]
    wh = client.post("/api/auth/login", json={"username": "warehouse", "password": "Store@2026"}).json()["access_token"]
    acc = client.post("/api/auth/login", json={"username": "accountant", "password": "Acc@2026"}).json()["access_token"]
    return {
        "c": client,
        "h": {"Authorization": f"Bearer {tok}"},
        "wh": {"Authorization": f"Bearer {wh}"},
        "acc": {"Authorization": f"Bearer {acc}"},
        **ids,
    }


# ---------------------------------------------------------------- المنتج النهائي
def test_finished_lots_filters_do_the_narrowing(hub) -> None:
    c, h = hub["c"], hub["h"]
    all_rows = c.get("/api/inventory/finished-lots", headers=h).json()
    assert {r["product_code"] for r in all_rows} >= {"FP-HUB-A", "FP-HUB-B"}

    by_recipe = c.get(
        "/api/inventory/finished-lots", headers=h, params={"recipe_id": hub["recipe"]}
    ).json()
    assert {r["product_code"] for r in by_recipe} == {"FP-HUB-A", "FP-HUB-B"}

    by_wo = c.get(
        "/api/inventory/finished-lots",
        headers=h,
        params={"work_order_id": hub["work_order"]},
    ).json()
    assert len(by_wo) == 2

    by_customer = c.get(
        "/api/inventory/finished-lots",
        headers=h,
        params={"customer_id": hub["customer"]},
    ).json()
    assert [r["product_code"] for r in by_customer] == ["FP-HUB-A"]

    by_period = c.get(
        "/api/inventory/finished-lots",
        headers=h,
        params={"date_from": "2026-05-01", "date_to": "2026-05-31"},
    ).json()
    assert [r["product_code"] for r in by_period] == ["FP-HUB-A"]

    by_status = c.get(
        "/api/inventory/finished-lots", headers=h, params={"sales_status": "INVOICED"}
    ).json()
    assert [r["product_code"] for r in by_status] == ["FP-HUB-B"]

    searched = c.get(
        "/api/inventory/finished-lots", headers=h, params={"q": "FP-HUB-B"}
    ).json()
    assert [r["product_code"] for r in searched] == ["FP-HUB-B"]


def test_single_form_updates_a_lot_and_leaves_a_trace(hub) -> None:
    c, h = hub["c"], hub["wh"]
    res = c.patch(
        f"/api/inventory/finished-lots/{hub['lot_a']}",
        headers=h,
        json={"warehouse_location": "مخزن أ", "delivery_status": "PARTIAL"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["warehouse_location"] == "مخزن أ"
    assert res.json()["delivery_status"] == "PARTIAL"

    rows = c.get(
        "/api/inventory/finished-lots", headers=h, params={"q": "FP-HUB-A"}
    ).json()
    assert rows[0]["warehouse_location"] == "مخزن أ"

    bad = c.patch(
        f"/api/inventory/finished-lots/{hub['lot_a']}",
        headers=h,
        json={"delivery_status": "WHATEVER"},
    )
    assert bad.status_code == 400


def test_there_is_no_manual_creation_of_finished_goods(hub) -> None:
    """الدفعة تُنشأ من الإنتاج فقط — لا مسار POST يُدخل منتجاً إلى المخزن يدوياً."""
    res = hub["c"].post(
        "/api/inventory/finished-lots", headers=hub["h"], json={"product_code": "X"}
    )
    assert res.status_code in (404, 405), res.text


# ---------------------------------------------------------------------- الخامات
def test_material_catalog_and_its_ledger(hub) -> None:
    c, h = hub["c"], hub["h"]
    mats = c.get("/api/materials", headers=h).json()
    row = next(m for m in mats if m["code"] == "M-HUB")
    assert row["current_stock_kg"] == pytest.approx(1200.0, abs=0.01)

    txns = c.get(
        "/api/inventory/transactions",
        headers=h,
        params={"material_id": hub["material"]},
    ).json()
    assert isinstance(txns, list)


def test_material_is_created_through_the_same_single_form(hub) -> None:
    c, h = hub["c"], hub["wh"]
    res = c.post(
        "/api/materials",
        headers=h,
        json={
            "name": "خامة جديدة من الفورم",
            "unit": "KG",
            "min_stock_kg": 100,
        },
    )
    assert res.status_code == 200, res.text
    new_id = res.json()["id"]
    mats = c.get("/api/materials", headers=h).json()
    assert any(m["id"] == new_id and m["name"] == "خامة جديدة من الفورم" for m in mats)


# ---------------------------------------------------------------------- الأطراف
def test_parties_are_one_shape_and_split_by_type(hub) -> None:
    c, h = hub["c"], hub["h"]
    customers = c.get("/api/customers", headers=h).json()
    suppliers = c.get("/api/suppliers", headers=h).json()
    toll = next(x for x in customers if x["code"] == "C-HUB-T")
    assert toll["customer_type"] == "TOLL"
    assert any(x["code"] == "S-HUB" for x in suppliers)
    # نفس مفاتيح الهوية في النوعين حتى يعرضهما جدول واحد
    for key in ("id", "code", "name"):
        assert key in customers[0] and key in suppliers[0]


def test_purchase_register_writes_matches_filters_prints_and_exports(hub):
    from io import BytesIO
    from openpyxl import load_workbook

    c, h, sid, mid = hub["c"], hub["wh"], hub["supplier"], hub["material"]
    doc = dict(
        supplier_id=sid,
        items=[dict(material_id=mid, qty_kg=20, unit_price=4)],
        tax_rate=14,
        date="2026-05-10",
    )
    created = c.post(
        "/api/purchases", headers=h, json=dict(doc, doc_type="PO", approve_now=True)
    )
    assert created.status_code == 200, created.text
    po_id = created.json()["id"]
    (line,) = [
        l
        for l in c.get("/api/purchases/order-lines", headers=h).json()
        if l["po_id"] == po_id
    ]
    receipt = c.post(
        "/api/inventory/intake",
        headers=h,
        json=dict(
            material_id=mid,
            po_item_id=line["id"],
            receipt=dict(
                source="SUPPLIER",
                supplier_id=sid,
                gross_weight_kg=30,
                tare_weight_kg=10,
                unit_price_per_kg=4,
            ),
        ),
    )
    assert receipt.status_code == 200, receipt.text
    inv = dict(
        doc,
        doc_type="SUPPLIER_INVOICE",
        invoice_number="=REF-001",
        po_id=po_id,
        items=[dict(doc["items"][0], po_item_id=line["id"])],
    )
    posted = c.post("/api/purchases", headers=h, json=inv)
    assert posted.status_code == 200 and posted.json()["match"] == "MATCHED", (
        posted.text
    )
    assert (
        c.post("/api/purchases", headers=h, json=inv).status_code == 400
    )  # duplicate does not post again
    f = dict(supplier_id=sid, date_from="2026-05-10", date_to="2026-05-10")
    report = c.get("/api/purchases", params=f, headers=h).json()
    assert report["count"] == 2 and len({r["row_key"] for r in report["rows"]}) == 2
    assert report["summary"]["ordered"] == report["summary"]["invoiced"] == 91.2
    for row in report["rows"]:
        assert row["tax"] == pytest.approx(11.2)
        assert row["supplier_name"] in c.get(row["print_url"], headers=h).text
    only_invoice = dict(f, doc_type="SUPPLIER_INVOICE", q="ref-001", status="PENDING")
    assert c.get("/api/purchases", params=only_invoice, headers=h).json()["count"] == 1
    assert (
        c.get("/api/purchases", params=dict(f, unmatched=True), headers=h).json()[
            "count"
        ]
        == 0
    )
    assert (
        c.get(
            "/api/purchases", params=dict(f, date_to="2026-05-09"), headers=h
        ).status_code
        == 400
    )
    excel = c.get("/api/purchases/export.xlsx", params=only_invoice, headers=h)
    sheet = load_workbook(BytesIO(excel.content)).active
    assert (sheet["A2"].value, sheet["A2"].data_type, sheet["E2"].value) == (
        "=REF-001",
        "s",
        91.2,
    )
    assert created.json()["number"] not in [cell.value for cell in sheet["A"]]
    suppliers = c.get("/api/purchases/suppliers", headers=h).json()
    assert any(s["id"] == sid for s in suppliers)
    # No silently dropped PO lines and no residual partial order.
    assert (
        c.post(
            "/api/purchases",
            headers=h,
            json=dict(
                doc,
                doc_type="PO",
                items=doc["items"] + [{"qty_kg": 1, "unit_price": 2}],
            ),
        ).status_code
        == 400
    )
    assert c.get("/api/purchases", params=f, headers=h).json()["count"] == 2


def test_intake_same_form_supplier_and_entrusted_stock_are_atomic(hub):
    c, h = hub["c"], hub["wh"]
    new = {"name": "اختبار وارد مترابط"}
    receipt = dict(
        source="SUPPLIER",
        supplier_id=hub["supplier"],
        vehicle_number="CAR-7",
        driver_name="سائق",
        gross_weight_kg=150,
        tare_weight_kg=50,
        unit_price_per_kg=8,
        supplier_invoice="RC-7",
    )
    bad = c.post(
        "/api/inventory/intake",
        headers=h,
        json=dict(new_material=new, receipt=dict(receipt, tare_weight_kg=150)),
    )
    assert bad.status_code == 400
    assert not any(
        m["name"] == new["name"] for m in c.get("/api/materials", headers=h).json()
    )
    posted = c.post(
        "/api/inventory/intake", headers=h, json=dict(new_material=new, receipt=receipt)
    )
    assert posted.status_code == 200, posted.text
    mid = posted.json()["material_id"]
    trust = dict(
        source="CUSTOMER",
        customer_id=hub["toll_customer"],
        gross_weight_kg=50,
        tare_weight_kg=5,
        unit_price_per_kg=6,
    )
    assert (
        c.post(
            "/api/inventory/intake",
            headers=h,
            json=dict(material_id=mid, receipt=trust),
        ).json()["balance_kg"]
        == 45
    )
    t = c.get("/api/catalog/trace", headers=h, params=dict(material_id=mid)).json()
    assert (
        t["material"]["plant_stock_kg"] == 100
        and t["material"]["customer_balance_kg"] == 45
    )
    assert {r["owner"] for r in t["movements"]} == {"PLANT", "CUSTOMER"}
    a = c.get(
        "/api/catalog/trace", headers=h, params=dict(material_id=mid, owner="CUSTOMER")
    ).json()
    assert len(a["movements"]) == 1 and a["movements"][0]["qty_kg"] == 45
    assert (
        c.get(
            "/api/catalog/trace",
            headers=h,
            params=dict(material_id=mid, date_to="2001-01-01"),
        ).json()["movements"]
        == []
    )
    d = c.get("/api/inventory/receipts", headers=h).json()[0]
    assert (
        d["vehicle_number"],
        d["driver_name"],
        d["supplier_invoice"],
        d["total_value"],
    ) == ("CAR-7", "سائق", "RC-7", 800)


def test_quick_purchase_and_duplicate_rollback(hub):
    c, h = hub["c"], hub["wh"]
    req = dict(
        material_id=hub["material"],
        quick_purchase=True,
        receipt=dict(
            supplier_id=hub["supplier"],
            gross_weight_kg=10,
            tare_weight_kg=2,
            unit_price_per_kg=4,
            supplier_invoice="FAST-A",
        ),
    )
    first = c.post("/api/inventory/intake", headers=h, json=req)
    assert first.status_code == 200 and first.json()["match_status"] == "MATCHED", (
        first.text
    )
    assert c.post("/api/inventory/intake", headers=h, json=req).status_code == 400
    assert (
        c.get(
            "/api/purchases", params={"supplier_id": hub["supplier"]}, headers=h
        ).json()["count"]
        == 2
    )
    assert (
        next(
            m
            for m in c.get("/api/materials", headers=h).json()
            if m["id"] == hub["material"]
        )["current_stock_kg"]
        == 1208
    )


def test_hub_role_boundaries(hub):
    c = hub["c"]
    purchase = dict(
        supplier_id=hub["supplier"],
        doc_type="PO",
        items=[dict(material_id=hub["material"], qty_kg=1, unit_price=3)],
    )

    def login(user, password):
        t = c.post(
            "/api/auth/login", json=dict(username=user, password=password)
        ).json()["access_token"]
        return {"Authorization": f"Bearer {t}"}

    wh = login("warehouse", "Store@2026")
    acc = login("accountant", "Acc@2026")
    op = login("operator", "Oper@2026")
    assert c.get("/api/invoices", headers=wh).status_code == 403
    assert c.post("/api/purchases", headers=wh, json=purchase).status_code == 200
    assert c.get("/api/purchases", headers=op).status_code == 403
    assert c.post("/api/purchases", headers=op, json=purchase).status_code == 403
    assert (
        c.post(
            "/api/inventory/intake",
            headers=acc,
            json={"new_material": {"name": "للقراءة فقط"}},
        ).status_code
        == 403
    )
    assert (
        c.patch(
            f"/api/inventory/finished-lots/{hub['lot_a']}",
            headers=acc,
            json={"delivery_status": "DELIVERED"},
        ).status_code
        == 403
    )
    directory = c.get("/api/parties/directory", headers=acc).json()
    assert len({p["party_key"] for p in directory}) == len(directory)
    assert {p["kind"] for p in directory} == {"supplier", "customer"}


def test_operator_trust_receipt_cannot_be_used_as_plant_purchase(hub):
    c = hub["c"]
    token = c.post(
        "/api/auth/login", json={"username": "operator", "password": "Oper@2026"}
    ).json()["access_token"]
    op = {"Authorization": f"Bearer {token}"}
    mid = hub["material"]
    trust = dict(
        source="CUSTOMER",
        customer_id=hub["toll_customer"],
        gross_weight_kg=18,
        tare_weight_kg=8,
    )
    assert c.get("/api/parties/directory", headers=op).status_code == 403
    assert c.get("/api/inventory/intake/customers", headers=op).status_code == 200
    assert (
        c.post(
            "/api/inventory/intake",
            headers=op,
            json=dict(material_id=mid, receipt=trust),
        ).json()["balance_kg"]
        == 10
    )
    plant = dict(source="SUPPLIER", supplier_id=hub["supplier"], gross_weight_kg=1)
    for url, payload in [
        ("/api/inventory/intake", dict(material_id=mid, receipt=plant)),
        ("/api/inventory/receipts", dict(material_id=mid, **plant)),
        (
            "/api/inventory/intake",
            dict(new_material={"name": "forbidden"}, receipt=trust),
        ),
    ]:
        assert c.post(url, headers=op, json=payload).status_code == 403
    acc = {
        "Authorization": "Bearer "
        + c.post(
            "/api/auth/login", json=dict(username="accountant", password="Acc@2026")
        ).json()["access_token"]
    }
    assert (
        c.post(
            "/api/inventory/intake",
            headers=acc,
            json=dict(material_id=mid, receipt=plant),
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/api/inventory/intake",
            headers=acc,
            json=dict(
                material_id=mid,
                quick_purchase=True,
                receipt=dict(plant, supplier_invoice="QA", unit_price_per_kg=5),
            ),
        ).status_code
        == 200
    )


def test_unlinked_invoice_and_over_receipt_do_not_change_stock(hub):
    c, h = hub["c"], hub["wh"]
    sid, mid = hub["supplier"], hub["material"]
    doc = dict(supplier_id=sid, items=[dict(qty_kg=2, unit_price=5, material_id=mid)])
    unlinked = c.post(
        "/api/purchases",
        headers=h,
        json=dict(
            doc,
            doc_type="SUPPLIER_INVOICE",
            invoice_number="EXTERNAL",
            items=[dict(description="نقل", qty_kg=2, unit_price=7)],
        ),
    )
    assert unlinked.status_code == 200 and unlinked.json()["match"] != "MATCHED"
    order = c.post(
        "/api/purchases", headers=h, json=dict(doc, doc_type="PO", approve_now=True)
    ).json()
    line = next(
        l
        for l in c.get("/api/purchases/order-lines", headers=h).json()
        if l["po_id"] == order["id"]
    )
    bad = c.post(
        "/api/inventory/intake",
        headers=h,
        json=dict(
            material_id=mid,
            po_item_id=line["id"],
            receipt=dict(supplier_id=sid, gross_weight_kg=100),
        ),
    )
    assert bad.status_code == 400 and "تتجاوز" in bad.text
    assert not c.get("/api/inventory/receipts", headers=h).json()
    assert (
        c.get("/api/purchases", headers=h, params={"unmatched": True}).json()["count"]
        == 1
    )
    good = c.post(
        "/api/inventory/intake",
        headers=h,
        json=dict(
            material_id=mid,
            po_item_id=line["id"],
            receipt=dict(supplier_id=sid, gross_weight_kg=2),
        ),
    )
    assert (
        good.status_code == 200
        and c.get("/api/inventory/receipts", headers=h).json()[0]["total_value"] == 10
    )


def test_old_dates_before_pagination_and_lot_specific_movements(hub):
    from datetime import datetime
    from pluto_scada.db.models import (
        FinishedProduct,
        FinishedProductMovement,
        InventoryTransaction,
    )

    c, h = hub["c"], hub["h"]
    mid = hub["material"]
    with db_engine.db_session() as s:
        for i in range(405):
            s.add(
                FinishedProduct(
                    product_code=f"PAGE-{i}",
                    recipe_id=hub["recipe"],
                    production_date="2026-01-02",
                    quantity_kg=1,
                )
            )
        for i in range(125):
            s.add(
                InventoryTransaction(
                    txn_number=f"HISTORY-{i:03d}",
                    txn_type="ADJUSTMENT",
                    material_id=mid,
                    warehouse_location="Main",
                    qty_change_kg=1,
                    balance_after_kg=i + 1,
                    created_at=datetime(2020 if i < 3 else 2026, 1, 2),
                )
            )
        for key in ("lot_a", "lot_b"):
            s.add(
                FinishedProductMovement(
                    finished_product_id=hub[key],
                    recipe_id=hub["recipe"],
                    movement_number=f"M-{key}",
                    movement_type="FG_ISSUE",
                    warehouse_location="FG",
                    qty_change_kg=-1,
                    balance_after_kg=9,
                )
            )
    all_lots = c.get("/api/inventory/product-register", headers=h).json()
    assert {"FP-HUB-A", "FP-HUB-B"} <= {r["product_code"] for r in all_lots} and len(
        all_lots
    ) >= 407
    moves = c.get(
        "/api/inventory/finished-movements",
        params={"finished_product_id": hub["lot_a"]},
        headers=h,
    ).json()
    assert [m["movement_number"] for m in moves] == ["M-lot_a"]
    old = c.get(
        "/api/catalog/trace",
        params=dict(material_id=mid, date_to="2020-12-31", offset=1, limit=1),
        headers=h,
    ).json()
    assert [r["ref"] for r in old["movements"]] == ["HISTORY-001"] and old["counts"][
        "total"
    ] == 3


def test_single_invoice_form_links_and_caps_the_sold_lot(hub):
    c, h = hub["c"], hub["acc"]
    doc = dict(
        customer_id=hub["customer"], doc_type="SALES", payment_mode="CREDIT", tax_rate=0
    )
    line = dict(
        finished_product_id=hub["lot_a"],
        description="من الباتشة",
        qty_kg=400,
        unit_price=6,
    )
    placed = c.post("/api/invoices", headers=h, json=dict(doc, lines=[line]))
    assert placed.status_code == 200, placed.text
    options = c.get(
        "/api/sales-invoices/sellable-work-orders",
        headers=h,
        params=dict(customer_id=hub["customer"]),
    ).json()
    assert (
        next(
            l
            for w in options
            for l in w["lots"]
            if l["finished_product_id"] == hub["lot_a"]
        )["available_kg"]
        == 600
    )
    assert (
        c.post(
            "/api/invoices", headers=h, json=dict(doc, lines=[dict(line, qty_kg=601)])
        ).status_code
        == 400
    )
    detail = c.get("/api/sales-invoices/" + str(placed.json()["id"]), headers=h)
    assert (
        detail.status_code == 200
        and detail.json()["items"][0]["finished_product_id"] == hub["lot_a"]
    )


def test_linked_return_restores_only_the_restocked_kg(hub):
    c, h, lot = hub["c"], hub["acc"], hub["lot_a"]
    base = dict(customer_id=hub["customer"], payment_mode="CREDIT", tax_rate=0)
    line = dict(finished_product_id=lot, description="الدفعة", qty_kg=400, unit_price=2)
    sale = c.post(
        "/api/invoices", headers=h, json=dict(base, doc_type="SALES", lines=[line])
    ).json()
    ret = dict(base, doc_type="RETURN", invoice_id=sale["id"], restock=True)

    def post(qty, **over):
        return c.post(
            "/api/invoices",
            headers=h,
            json={**ret, "lines": [dict(line, qty_kg=qty)], **over},
        )

    def available():
        row = next(
            r
            for r in c.get("/api/inventory/product-register", headers=h).json()
            if r["row_key"] == f"plant:{lot}"
        )
        return row["available_for_sale_kg"]

    assert available() == 600
    assert post(1, customer_id=hub["toll_customer"]).status_code == 400
    assert (
        post(1, lines=[dict(line, finished_product_id=hub["lot_b"])]).status_code == 400
    )
    saved = post(100)
    assert saved.status_code == 200, saved.text
    assert available() == 700
    assert post(30, restock=False).status_code == 200 and available() == 700
    assert post(271).status_code == 400
    assert c.get(saved.json()["print_url"], headers=h).status_code == 200
    assert (
        c.post(
            f"/api/sales-returns/{saved.json()['id']}/cancel",
            headers=h,
            json={"reason": "مراجعة"},
        ).status_code
        == 200
    )
    assert available() == 600


def test_invoice_collection_credit_voucher_and_statement_reconcile(
    hub, tmp_path, monkeypatch
):
    from pluto_scada.services import toll_service

    monkeypatch.setattr(toll_service, "ATTACH_DIR", tmp_path / "receipts")
    c, h, cid = hub["c"], hub["acc"], hub["toll_customer"]
    invoice = c.post(
        "/api/invoices",
        headers=h,
        json=dict(
            customer_id=cid,
            doc_type="TOLL_FEE",
            payment_mode="PARTIAL",
            payment_method="BANK",
            paid_now=10,
            fee_per_kg=2,
            lines=[dict(qty_kg=50, unit_price=2)],
        ),
    ).json()
    assert (invoice["total"], invoice["collected"], invoice["remaining"]) == (
        100,
        10,
        90,
    )
    url = f"/api/toll/customers/{cid}/collections"
    assert (
        c.post(
            url, headers=h, json=dict(invoice_id=invoice["id"], amount=91)
        ).status_code
        == 400
    )
    assert (
        c.post(
            url,
            headers=h,
            json=dict(invoice_id=invoice["id"], amount=30, method="BANK"),
        ).json()["allocated_amount"]
        == 30
    )
    # 60 settles the remaining invoice. The other 10 must appear exactly once as credit, including in the ledger.
    on_account = c.post(
        url,
        headers=h,
        json=dict(
            amount=70,
            method="CHEQUE",
            reference="CH-52",
            attachment="data:application/pdf;base64,JVBERi0xLjQK",
            attachment_name="receipt.pdf",
        ),
    ).json()
    assert (on_account["allocated_amount"], on_account["unallocated_credit"]) == (
        60,
        10,
    )
    doc = c.get(f"/api/documents/toll-collection/{on_account['id']}", headers=h)
    assert doc.status_code == 200 and on_account["collection_number"] in doc.text
    assert (
        c.get(f"/api/toll/collections/{on_account['id']}/attachment", headers=h).content
        == b"%PDF-1.4\n"
    )
    listing = c.get("/api/parties/directory", headers=h).json()
    balance = next(
        r["outstanding"] for r in listing if r["kind"] == "customer" and r["id"] == cid
    )
    account = c.get(f"/api/parties/customers/{cid}/account", headers=h).json()
    ledger = c.get("/api/accounting/ledger/1100", headers=h).json()
    assert (
        balance
        == account["totals"]["outstanding"]
        == account["ledger"][-1]["balance"]
        == ledger["closing_balance"]
        == -10
    )
    empty_period = c.get(
        "/api/accounting/ledger/1100", params={"date_from": "2099-01-01"}, headers=h
    ).json()
    assert (
        not empty_period["rows"]
        and empty_period["opening_balance"] == empty_period["closing_balance"] == -10
    )


def test_trust_delivery_cannot_consume_a_plant_lot(hub):
    from pluto_scada.db.models import (
        CustomerRecipe,
        CustomerFinishedGoods,
        TollWorkOrder,
    )

    c, h, cid = hub["c"], hub["wh"], hub["toll_customer"]
    with db_engine.db_session() as s:
        recipe = CustomerRecipe(customer_id=cid, code="TRST", name="تركيبة العميل")
        s.add(recipe)
        s.flush()
        order = TollWorkOrder(
            customer_id=cid,
            order_number="T-HUB",
            customer_recipe_id=recipe.id,
            qty_required_kg=50,
            qty_produced_kg=50,
        )
        s.add(order)
        s.flush()
        goods = CustomerFinishedGoods(
            toll_work_order_id=order.id,
            customer_id=cid,
            product_name="أمانة العميل",
            qty_produced_kg=50,
        )
        s.add(goods)
        s.flush()
        gid = goods.id

    def register():
        return {
            r["row_key"]: r
            for r in c.get("/api/inventory/product-register", headers=h).json()
        }

    before = register()
    assert before[f"customer:{gid}"]["available_for_sale_kg"] is None
    path = f"/api/toll/finished-goods/{gid}/deliver"
    assert c.post(path, headers=h, json={"qty_kg": 17}).json()["qty_remaining_kg"] == 33
    assert c.post(path, headers=h, json={"qty_kg": 34}).status_code == 400
    assert register()[f"customer:{gid}"]["delivery_status"] == "PARTIAL"
    assert c.post(path, headers=h, json={"qty_kg": 33}).json()["qty_remaining_kg"] == 0
    after = register()
    assert after[f"customer:{gid}"]["delivery_status"] == "DELIVERED"
    assert all(after[k] == r for k, r in before.items() if k.startswith("plant:"))


def test_partial_plant_delivery_and_reversal_keep_the_lot_and_actual_running_balance(
    hub,
):
    from pluto_scada.services.inventory_service import get_or_create_finished_stock
    from pluto_scada.db.models import FinishedProduct

    c, h = hub["c"], hub["wh"]
    with db_engine.db_session() as s:
        s.get(FinishedProduct, hub["lot_b"]).warehouse_location = "مخزن منفصل"
        stock = get_or_create_finished_stock(s, hub["recipe"], "مخزن المنتج التام")
        stock.available_qty_kg = stock.total_produced_kg = 1000
    order = dict(
        customer_id=hub["customer"],
        recipe_id=hub["recipe"],
        work_order_id=hub["work_order"],
    )
    first = c.post(
        "/api/inventory/deliveries", headers=h, json=dict(order, delivered_qty_kg=300)
    ).json()
    second = c.post(
        "/api/inventory/deliveries", headers=h, json=dict(order, delivered_qty_kg=100)
    ).json()

    def moves():
        return sorted(
            c.get(
                "/api/inventory/finished-movements",
                headers=h,
                params={"finished_product_id": hub["lot_a"]},
            ).json(),
            key=lambda r: r["id"],
        )

    assert [r["balance_after_kg"] for r in moves()] == [700, 600]
    assert (
        c.post(
            f"/api/inventory/deliveries/{first['id']}/cancel",
            headers=h,
            json={"reason": "تصحيح الوزن"},
        ).status_code
        == 200
    )
    assert moves()[-1]["balance_after_kg"] == 900
    new = c.post(
        "/api/inventory/deliveries", headers=h, json=dict(order, delivered_qty_kg=900)
    )
    assert (
        new.status_code == 200
        and moves()[-1]["qty_change_kg"] == -900
        and moves()[-1]["balance_after_kg"] == 0
    )
    assert (
        c.post(
            f"/api/inventory/deliveries/{second['id']}/cancel",
            headers=h,
            json={"reason": "تصحيح الإذن"},
        ).status_code
        == 200
    )
    row = next(
        r
        for r in c.get("/api/inventory/product-register", headers=h).json()
        if r["row_key"] == f"plant:{hub['lot_a']}"
    )
    assert (
        row["delivery_status"] == "PARTIAL" and row["available_for_sale_kg"] == 1000
    )  # physical delivery does not sell it


def test_customer_material_consumption_distinguishes_ownership_and_ambiguous_batches(hub):
    from datetime import datetime
    from sqlalchemy import select
    from pluto_scada.db.models import (BatchConsumption, CustomerMaterial, CustomerMaterialIssue, CustomerRecipe,
                                      FinishedProduct, ProductionBatch, TollMaterialSupply, TollWorkOrder)

    with db_engine.SessionLocal() as s:
        batch = s.scalar(select(ProductionBatch).where(ProductionBatch.work_order_id == hub["work_order"]))
        s.add(BatchConsumption(batch_id=batch.id, material_id=hub["material"], planned_qty_kg=100, actual_qty_kg=102))
        lot = s.get(FinishedProduct, hub["lot_a"])
        lot.delivery_status = "DELIVERED"
        # A second lot must not multiply the production consumption.
        s.add(FinishedProduct(product_code="FP-HUB-DUP", recipe_id=hub["recipe"], batch_id=batch.id,
                              customer_id=hub["customer"], production_date="2026-05-04", quantity_kg=5,
                              delivery_status="DELIVERED"))
        cm = CustomerMaterial(customer_id=hub["customer"], material_id=hub["material"], code="CM-X", name="خامة الشاشة", unit="KG")
        recipe = CustomerRecipe(customer_id=hub["customer"], code="CR-X", name="تركيبة", batch_size_kg=1000, fee_per_ton=0, is_active=True)
        s.add_all([cm, recipe]); s.flush()
        wo = TollWorkOrder(order_number="TWO-X", customer_id=hub["customer"], customer_recipe_id=recipe.id,
                           qty_required_kg=100, status="PRODUCED")
        s.add(wo); s.flush()
        s.add(CustomerMaterialIssue(toll_work_order_id=wo.id, customer_material_id=cm.id, batch_ref="TRUST-1",
                                    qty_theoretical_kg=50, qty_actual_kg=50, issued_at=datetime(2026, 5, 4)))
        s.add(TollMaterialSupply(toll_work_order_id=wo.id, customer_material_id=cm.id, material_id=hub["material"], qty_kg=20))
        s.commit(); wo_id, cm_id = wo.id, cm.id
    url = "/api/parties/customers/material-consumption"
    params = {"customer_id": hub["customer"], "material_id": hub["material"]}
    c, h = hub["c"], hub["h"]
    row = c.get(url, headers=h, params=params).json()["rows"][0]
    assert (row["plant_kg"], row["customer_kg"], row["unknown_kg"], row["total_kg"]) == (122, 30, 0, 152)
    details = c.get(url, headers=h, params={**params, "detail": "true"}).json()["rows"]
    assert {(r["batch_ref"], r["source"], r["qty_kg"]) for r in details} == {("B-HUB-1", "PLANT", 102), ("TRUST-1", "PLANT", 20), ("TRUST-1", "CUSTOMER", 30)}
    delivered = c.get(url, headers=h, params={**params, "delivery_status": "DELIVERED"}).json()["rows"]
    assert len(delivered) == 1 and delivered[0]["plant_kg"] == 102
    assert c.get(url, headers=h, params={**params, "date_from": "2027-01-01"}).json()["rows"] == []
    assert c.get(url, headers=h, params={"date_from": "2026-06-01", "date_to": "2026-05-01"}).status_code == 400
    assert c.get(url).status_code == 401
    with db_engine.SessionLocal() as s:
        s.add(CustomerMaterialIssue(toll_work_order_id=wo_id, customer_material_id=cm_id, batch_ref="TRUST-2",
                                    qty_theoretical_kg=10, qty_actual_kg=10, issued_at=datetime(2026, 5, 5)))
        s.commit()
    row = c.get(url, headers=h, params=params).json()["rows"][0]
    assert (row["plant_kg"], row["customer_kg"], row["unknown_kg"]) == (102, 0, 60)
    details = c.get(url, headers=h, params={**params, "detail": "true", "date_from": "2026-05-04", "date_to": "2026-05-04"}).json()["rows"]
    assert any(r["source"] == "UNKNOWN" and r["qty_kg"] == 50 for r in details)
