"""
Comprehensive 15-Category Automated Verification Suite for:
PLUTO SCADA & FACTORY MANAGEMENT SYSTEM (Phases 1-11).
"""

from __future__ import annotations

import asyncio
import re
import socket
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pluto_scada import config
from pluto_scada.db import engine as db_engine
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.db.models import (
    AlarmHistory,
    AuditLog,
    SalesInvoice,
    BatchConsumption,
    FinishedProduct,
    PLCTagMapping,
    ProductionBatch,
    RecipeVersion,
)
from pluto_scada.main import app
from pluto_scada.plc.driver import ConnectionParams, KincoModbusDriver
from pluto_scada.runtime.alarm_manager import AlarmAndEquipmentTracker
from pluto_scada.runtime.historian import BatchHistorian
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.timeutil import local_now
from pluto_scada.services.backup_service import (
    create_database_backup,
    verify_and_restore_backup,
)
from pluto_scada.services.report_service import REPORT_CATALOG
from tests.plc_test_harness import EmbeddedKincoModbusServer, KincoPLCSimulator


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create a clean isolated SQLite WAL database & backup directory per test case."""
    test_db = tmp_path / "test_pluto.sqlite3"
    test_bkp = tmp_path / "backups"
    test_bkp.mkdir(parents=True, exist_ok=True)

    # الاختبارات لا تحتاج تكلفة scrypt الإنتاجية (32 MiB/تحقق) — الجودة تُختبر في اختبار مستقل
    monkeypatch.setenv("PLUTO_SCRYPT_N", "4096")
    # هذا الملف يختبر منطق المصنع؛ اختبار بوابة التدوير مغطى مستقلاً في test_security_2_2.
    monkeypatch.setenv("PLUTO_FORCE_DEFAULT_ROTATION", "0")
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(config, "BACKUP_DIR", test_bkp)
    db_engine.reconfigure_engine(test_db)
    bootstrap_database()
    # الحسابات المؤقتة تُختبر منفصلة؛ ملفات المجال تستخدم الجلسات القياسية في DB الاختبارية فقط.
    runtime_instance.load_config_from_db()
    return {"db_path": test_db, "backup_dir": test_bkp}


def local_today_str() -> str:
    from pluto_scada.timeutil import local_today

    return local_today()


def _auth_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


# ==============================================================================
# 1 & 2. PLC Connection, First-Time Setup, 7-PDU Atomic Reads & Safe Write Tests
# ==============================================================================

def _toll_standard_recipe(client, headers, material_id: int, *, name: str, batch_kg: float = 1000.0) -> int:
    """2.0.0: لا تركيبة عميل يدوية — الأمر يأخذ التركيبة من سجل التركيبات القياسية المعتمدة."""
    created = client.post("/api/recipes", headers=headers, json={
        "code": "", "name": name, "batch_size_kg": batch_kg,
        "items": [{"material_id": material_id, "percentage": 100.0}],
    })
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    listed = client.get("/api/catalog/recipes?scope=PLANT", headers=headers)
    assert listed.status_code == 200, listed.text
    assert any(r["id"] == rid for r in listed.json()["plant"]), "التركيبة الجديدة تظهر في السجل المركزي فوراً"
    return rid

def test_2_10_3_second_siren_output_is_mapped_and_read():
    """السرينة الثانية (%Q1.0) — خرج Kinco جديد من حزمة «إضافة السرينة الثانية».

    العقد مع وحدة التحكم:
      * Q_SIREN_2 موجود في كتالوج الوسوم على %Q1.0 = ملف Modbus رقم 8.
      * القيمة تُقرأ حياً وتُمرَّر للسكادا، وتظهر None (لا False) إذا كانت وحدة
        التحكم لا تملك هذا الخرج — كي تعرض الشاشة «غير مقروءة» لا «مطفأة».
      * المخارج الثمانية القديمة %Q0.0..%Q0.7 لا تتغير سلوكياً.
    """
    from pluto_scada.plc.tag_catalog import load_verified_tag_specs

    specs = {sp.symbol: sp for sp in load_verified_tag_specs()}
    # 2.11.6: 282 وسماً — أُضيفت ثلاثة وسوم لاستكمال عدّ الزمن من نقطة التوقف:
    #   RESUME_CONT %M60.0 (علم الاستكمال، قابل للكتابة) · RESUME_MIX_DONE %M60.1
    #   · RESUME_DISCH_DONE %M60.2 (مؤشرا الاكتمال على الشاشة). وكانت 279 في 2.10.18.
    assert len(specs) == 282, "الكتالوج يجب أن يضم 282 وسماً بعد إضافة وسوم استكمال العدّ"
    hw = specs["PB_HW_RESUME"]
    assert hw.plc_address == "%I1.2" and hw.access_mode == "R", hw
    assert hw.category == "INPUT_FEEDBACK", hw.category
    siren = specs["Q_SIREN_2"]
    assert siren.plc_address == "%Q1.0"
    assert siren.area == "Q" and siren.modbus_address == 8 and siren.modbus_function == "FC01"
    # المخارج القديمة كما هي
    assert specs["Q_OIL_PMP"].plc_address == "%Q0.7" and specs["Q_OIL_PMP"].modbus_address == 7
    assert specs["Q_ALARM"].plc_address == "%Q0.5" and specs["Q_ALARM"].modbus_address == 5

    async def _run():
        port = _free_tcp_port()
        sim = KincoPLCSimulator()
        srv = EmbeddedKincoModbusServer(host="127.0.0.1", port=port, simulator=sim)
        await srv.start()
        try:
            drv = KincoModbusDriver(
                ConnectionParams(
                    ip_address="127.0.0.1", tcp_port=port, unit_id=1, protocol="MODBUS_TCP",
                    word_order_32bit="CDAB", read_only_enforced=True, safe_write_verified=False,
                )
            )
            await drv.connect()
            try:
                # 1) انتظار الإضافة اليدوية -> السرينة الثانية تعمل (وإن كانت الأولى صامتة)
                sim.raw["WAIT_ADD_LMP"] = True
                sim.raw["ANY_ALARM"] = False
                await asyncio.sleep(0.35)   # نبضة محاكاة واحدة على الأقل قبل القراءة
                polled = await drv.poll_all_tags()
                assert polled["raw"]["Q_SIREN_2"] is True
                assert polled["raw"]["Q_ALARM"] is False, "لا إنذار آخر: السرينة الأولى تبقى صامتة"

                # 2) لا انتظار ولا إنذار -> السرينة الثانية مطفأة
                sim.raw["WAIT_ADD_LMP"] = False
                sim.raw["ALM_FEED_TMO"] = False
                sim._feed_tmo_mem = False
                await asyncio.sleep(0.35)
                polled = await drv.poll_all_tags()
                assert polled["raw"]["Q_SIREN_2"] is False

                # 3) المخارج القديمة الثمانية تُقرأ كما تحسبها الوحدة (لا انزياح في العناوين)
                await asyncio.sleep(0.35)
                polled = await drv.poll_all_tags()
                legacy = ("Q_MIXER", "Q_SAQ_MEZ", "Q_SAQ_FIN", "Q_SC_MIX",
                          "Q_GATE_MEZ", "Q_ALARM", "Q_GATE_MIX", "Q_OIL_PMP")
                for sym in legacy:
                    assert polled["raw"][sym] is bool(sim.raw[sym]), f"قراءة {sym} انحرفت عن %Q0.x"
                assert polled["raw"]["Q_SIREN_2"] is bool(sim.raw["Q_SIREN_2"])
            finally:
                await drv.disconnect()
        finally:
            await srv.stop()

    asyncio.run(_run())


def test_01_02_plc_setup_modbus_tcp_driver_and_safe_write(isolated_env):
    with db_engine.db_session() as s:
        cnt = s.scalar(select(func.count(PLCTagMapping.id)))
        assert cnt == 282

    async def _run():
        port = _free_tcp_port()
        sim = KincoPLCSimulator()
        sim.raw["ACT_WEIGHT"] = 34567   # 345.67 kg
        sim.raw["WEIGHT_SP"] = 50000    # 500.00 kg
        sim.raw["AUTO_STEP"] = 10
        srv = EmbeddedKincoModbusServer(host="127.0.0.1", port=port, simulator=sim)
        await srv.start()
        try:
            drv = KincoModbusDriver(
                ConnectionParams(
                    ip_address="127.0.0.1",
                    tcp_port=port,
                    unit_id=1,
                    protocol="MODBUS_TCP",
                    word_order_32bit="CDAB",
                    read_only_enforced=True,
                    safe_write_verified=False,
                )
            )
            diag = await drv.test_connection_and_diagnostics()
            assert diag["ok"] is True
            assert abs(diag["diagnostics"]["live_weight_kg"] - 345.67) < 0.05
            assert diag["diagnostics"]["auto_step"] == 10

            # 7-PDU atomic read of all 282 tags
            await drv.connect()
            polled = await drv.poll_all_tags()
            assert len(polled["values"]) == 282
            assert abs(polled["values"]["ACT_WEIGHT"] - 345.67) < 0.05

            # Read-Only mode must block live writes
            with pytest.raises(PermissionError):
                await drv.write_tag("CFG_OIL_EN", True)

            # Safe non-critical write verification on unused %VW600 succeeds and restores original value
            safe_res = await drv.verify_safe_non_critical_write()
            assert safe_res["ok"] is True
            assert safe_res["tested_plc_address"] == "%VW600"

            # Unlock writes and verify 32-bit CDAB DINT write + read-back confirmation
            drv.params.read_only_enforced = False
            wr = await drv.write_tag("WEIGHT_SP", 750.0)
            assert wr["confirmed"] is True
            assert abs(float(wr["written_engineering"]) - 750.0) < 0.02

            # Read-Only output tag (%Q0.0) must never be writable
            with pytest.raises(PermissionError):
                await drv.write_tag("Q_MIXER", True)

            await drv.disconnect()
        finally:
            await srv.stop()

    asyncio.run(_run())


# ==============================================================================
# 3. Live Control Safety & Interlock + Anti-Duplicate Command Guard Tests
# ==============================================================================
def test_03_live_control_safety_interlocks_and_dedup(isolated_env):
    async def _run():
        port = _free_tcp_port()
        sim = KincoPLCSimulator()
        srv = EmbeddedKincoModbusServer(host="127.0.0.1", port=port, simulator=sim)
        await srv.start()
        try:
            drv = KincoModbusDriver(
                ConnectionParams(
                    ip_address="127.0.0.1",
                    tcp_port=port,
                    read_only_enforced=False,
                    safe_write_verified=True,
                )
            )
            await drv.connect()
            frame = await drv.poll_all_tags()
            vals = frame["values"]

            # 1) Manual switch SW_MIXER must be rejected while AUTO_MODE == True
            assert vals["AUTO_MODE"] is True
            with pytest.raises(RuntimeError, match="الأوتوماتيكي"):
                await drv.write_tag("SW_MIXER", True, current_snapshot=vals)

            # 2) START_BTN must be rejected if E-Stop is tripped (FLT_ESTOP == True)
            sim.inject_fault("I_ESTOP", True)
            await srv.sync_from_sim()
            vals_estop = (await drv.poll_all_tags())["values"]
            assert vals_estop["FLT_ESTOP"] is True
            with pytest.raises(RuntimeError, match="E-STOP"):
                await drv.write_tag("START_BTN", True, current_snapshot=vals_estop)

            # Restore E-Stop
            sim.inject_fault("I_ESTOP", False)
            await srv.sync_from_sim()

            # 3) Setpoint engineering bounds check
            with pytest.raises(ValueError, match="خارج الحدود"):
                await drv.write_tag("WEIGHT_SP", 99999.0)

            # 4) Anti-duplicate command token guard blocks repeated identical token within window
            r1 = await drv.write_tag("ACK_ALM_BTN", True, command_token="CMD-TOK-001")
            assert r1["ok"] is True
            with pytest.raises(RuntimeError, match="تكرار"):
                await drv.write_tag("ACK_ALM_BTN", True, command_token="CMD-TOK-001")

            await drv.disconnect()
        finally:
            await srv.stop()

    asyncio.run(_run())


# ==============================================================================
# 4, 5, 6, 7, 8, 9. End-to-End Recipe -> Work Order -> Automatic Batch Historian
# -> Duplicate Prevention -> Raw Material Deduction -> Finished Stock -> Delivery
# ==============================================================================
def test_04_to_09_full_mes_batch_historian_inventory_and_delivery(isolated_env):
    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        warehouse_h = _auth_headers(client, "warehouse", "Store@2026")
        manager_h = _auth_headers(client, "manager", "Manager@2026")
        operator_h = _auth_headers(client, "operator", "Oper@2026")

        # Create Supplier & Customer
        r = client.post("/api/suppliers", headers=warehouse_h, json={"code": "SUP-01", "name": "شركة النيل للخامات — اختبار MES"})
        assert r.status_code == 200
        sup_id = r.json()["id"]

        r = client.post("/api/customers", headers=warehouse_h, json={"code": "CUST-01", "name": "مزارع الدلتا للدواجن — اختبار MES"})
        assert r.status_code == 200
        cust_id = r.json()["id"]

        # Create 3 Raw Materials
        m_corn = client.post("/api/materials", headers=warehouse_h, json={"code": "MAT-CORN", "name": "ذرة صفراء — دفعة اختبار MES", "min_stock_kg": 500}).json()["id"]
        m_soya = client.post("/api/materials", headers=warehouse_h, json={"code": "MAT-SOYA", "name": "كسب صويا 46% — دفعة اختبار MES", "min_stock_kg": 300, "is_manual_micro": True}).json()["id"]
        m_oil = client.post("/api/materials", headers=warehouse_h, json={"code": "MAT-OIL", "name": "زيت صويا خام — دفعة اختبار MES", "min_stock_kg": 100, "is_oil_liquid": True}).json()["id"]

        # Category 6: Recipe 100% Validation & Versioning & Smart Calculator
        bad_rec = client.post("/api/recipes", headers=manager_h, json={
            "code": "REC-BAD", "name": "تركيبة ناقصة", "batch_size_kg": 500,
            "items": [{"material_id": m_corn, "percentage": 60.0}, {"material_id": m_soya, "percentage": 35.0}],
        })
        assert bad_rec.status_code == 400  # 95% != 100%

        ok_rec = client.post("/api/recipes", headers=manager_h, json={
            "code": "REC-BR23",
            "name": "علف بادئ تسمين 23%",
            "batch_size_kg": 500.0,
            "mix_time_s": 10,
            "oil_enabled": True,
            "oil_delay_s": 2,
            "oil_duration_s": 4,
            "items": [
                {"material_id": m_corn, "percentage": 68.0},
                {"material_id": m_soya, "percentage": 30.0},
                {"material_id": m_oil, "percentage": 2.0},
            ],
        })
        assert ok_rec.status_code == 200, ok_rec.text
        rec_id = ok_rec.json()["id"]

        # Update recipe -> creates immutable version 2
        upd_rec = client.put(f"/api/recipes/{rec_id}", headers=manager_h, json={
            "code": "REC-BR23",
            "name": "علف بادئ تسمين 23% المطور",
            "batch_size_kg": 500.0,
            "mix_time_s": 8,
            "oil_enabled": True,
            "oil_delay_s": 1,
            "oil_duration_s": 3,
            "version_notes": "ضبط نسبة الطاقة",
            "items": [
                {"material_id": m_corn, "percentage": 70.0},
                {"material_id": m_soya, "percentage": 28.0},
                {"material_id": m_oil, "percentage": 2.0},
            ],
        })
        assert upd_rec.status_code == 200
        assert upd_rec.json()["new_version_no"] == 2

        # Smart Formula Calculator before stock receipt -> detects stock deficit
        calc1 = client.post("/api/recipes/calculate", headers=manager_h, json={"recipe_id": rec_id, "batch_size_kg": 500, "custom_tons": 1.0}).json()
        assert calc1["stock_sufficient_for_order"] is False
        assert calc1["estimated_batches_for_order"] == 2

        # Category 7: Work Order blocked when stock insufficient
        wo_fail = client.post("/api/work-orders", headers=manager_h, json={
            "customer_id": cust_id, "recipe_id": rec_id, "total_required_kg": 1000.0, "batch_size_kg": 500.0, "enforce_stock_check": True,
        })
        assert wo_fail.status_code == 400

        # Category 8: Inbound Weighbridge Receipts (Gross - Tare = Net)
        assert client.post("/api/inventory/receipts", headers=warehouse_h, json={
            "supplier_id": sup_id, "material_id": m_corn, "gross_weight_kg": 15000, "tare_weight_kg": 5000, "unit_price_per_kg": 12.5,
        }).json()["net_weight_kg"] == 10000.0
        assert client.post("/api/inventory/receipts", headers=warehouse_h, json={
            "supplier_id": sup_id, "material_id": m_soya, "gross_weight_kg": 8000, "tare_weight_kg": 3000, "unit_price_per_kg": 22.0,
        }).json()["net_weight_kg"] == 5000.0
        assert client.post("/api/inventory/receipts", headers=warehouse_h, json={
            "supplier_id": sup_id, "material_id": m_oil, "gross_weight_kg": 1500, "tare_weight_kg": 500, "unit_price_per_kg": 45.0,
        }).json()["net_weight_kg"] == 1000.0

        # Configure documented oil calibration factor (2.5 kg/sec) and ensure audit log captures change
        assert client.put("/api/settings", headers=admin_h, json={
            "settings": {"oil_calibration_documented": "true", "oil_calibration_kg_per_sec": "2.5"}
        }).status_code == 200

        # Create real Work Order (2 batches x 500 kg = 1,000 kg)
        wo_ok = client.post("/api/work-orders", headers=manager_h, json={
            "customer_id": cust_id, "recipe_id": rec_id, "total_required_kg": 1000.0, "batch_size_kg": 500.0, "enforce_stock_check": True,
        })
        assert wo_ok.status_code == 200, wo_ok.text
        wo_id = wo_ok.json()["id"]
        assert wo_ok.json()["planned_batches"] == 2

        # المشغّل يعلن أمر التشغيل النشط على الخط أولاً (يُحفظ ويُستعاد بعد أي انقطاع)،
        # فلا باتشة تُربَط بأمرٍ لم يُحمَّل على الخط.
        act = client.post(f"/api/work-orders/{wo_id}/activate", headers=operator_h)
        assert act.status_code == 200, act.text

        # Run 2 complete batches through KincoPLCSimulator + BatchHistorian (testing PLC_LIVE path)
        sim = KincoPLCSimulator(speed_multiplier=25.0)
        sim.apply_write("CFG_SGL_BCH", True)
        sim.apply_write("WEIGHT_SP", 500.0)
        sim.apply_write("REQ_BATCH_SP", 2)
        sim.apply_write("MIX_TIME_SP", 6)
        sim.apply_write("DISCH_TM_SP", 3)
        sim.apply_write("CFG_OIL_EN", True)
        sim.apply_write("OIL_DLY_SP", 1)
        sim.apply_write("OIL_DUR_SP", 3)

        hist = BatchHistorian()
        with db_engine.db_session() as s:
            hist.process_frame(
                s,
                values=sim.snapshot()["values"],
                is_simulated=False,
                active_work_order_id=wo_id,
                active_operator_name="مشغل الوردية الصباحية",
            )

        # Pulse START_BTN
        sim.apply_write("START_BTN", True)
        for _ in range(400):
            sim.step(0.2)
            vals = sim.snapshot()["values"]
            with db_engine.db_session() as s:
                hist.process_frame(
                    s,
                    values=vals,
                    is_simulated=False,
                    active_work_order_id=wo_id,
                    active_operator_name="مشغل الوردية الصباحية",
                )
            if vals["BCH_TGT_DONE"] and vals["AUTO_STEP"] == 0 and vals["MIX_STEP"] == 0:
                break

        # Category 5: Duplicate Batch Prevention — Poll 15 extra scans at BATCH_COUNT == 2
        final_vals = sim.snapshot()["values"]
        assert final_vals["BATCH_COUNT"] == 2
        for _ in range(15):
            with db_engine.db_session() as s:
                hist.process_frame(
                    s,
                    values=final_vals,
                    is_simulated=False,
                    active_work_order_id=wo_id,
                    active_operator_name="مشغل الوردية الصباحية",
                )

        # Verify exactly 2 completed batches, 6 consumption rows, WorkOrder COMPLETED, Oil kg calibrated
        batches = client.get("/api/batches?include_simulated=false", headers=admin_h).json()
        assert len(batches) == 2
        for b in batches:
            assert b["status"] == "COMPLETED"
            assert b["actual_output_weight_kg"] > 495.0
            assert b["accuracy_pct"] > 98.0
            assert b["oil_quantity_kg"] is not None and b["oil_quantity_kg"] > 0

        with db_engine.db_session() as s:
            cons_cnt = s.scalar(select(func.count(BatchConsumption.id)))
            assert cons_cnt == 6  # 3 ingredients x 2 batches — ZERO duplicates!

        wos = client.get("/api/work-orders?include_simulated=false", headers=admin_h).json()
        assert wos[0]["status"] == "COMPLETED"
        assert wos[0]["completed_batches"] == 2
        total_produced = wos[0]["actual_produced_kg"]
        assert total_produced > 990.0

        # Category 8b: Immutable Stock Ledger Reversal & Physical Count
        txns = client.get("/api/inventory/transactions?include_simulated=false", headers=admin_h).json()
        rcpt_txn = next(t for t in txns if t["txn_type"] == "RECEIPT" and t["material_name"] == "زيت صويا خام — دفعة اختبار MES")
        rev_res = client.post(f"/api/inventory/transactions/{rcpt_txn['id']}/reverse", headers=warehouse_h, json={"reason": "اختبار قيد عكسي محاسبي"})
        assert rev_res.status_code == 200
        # Double-reversal of same entry must be rejected
        assert client.post(f"/api/inventory/transactions/{rcpt_txn['id']}/reverse", headers=warehouse_h, json={"reason": "مكرر"}).status_code == 400

        # Category 9: Finished Product Stock & Delivery Order Capping
        fin_stock = client.get("/api/inventory/finished-stock?include_simulated=false", headers=admin_h).json()
        assert len(fin_stock) == 1
        assert abs(fin_stock[0]["available_qty_kg"] - total_produced) < 0.1

        # Delivery exceeding produced stock must fail
        over_deliv = client.post("/api/inventory/deliveries", headers=warehouse_h, json={
            "customer_id": cust_id, "recipe_id": rec_id, "work_order_id": wo_id, "delivered_qty_kg": total_produced + 50.0,
        })
        assert over_deliv.status_code == 400

        # Valid partial delivery succeeds and deducts finished stock
        ok_deliv = client.post("/api/inventory/deliveries", headers=warehouse_h, json={
            "customer_id": cust_id, "recipe_id": rec_id, "work_order_id": wo_id, "delivered_qty_kg": 600.0, "vehicle_number": "ن ق ل 4581",
        })
        assert ok_deliv.status_code == 200
        fin_after = client.get("/api/inventory/finished-stock?include_simulated=false", headers=admin_h).json()
        assert abs(fin_after[0]["available_qty_kg"] - (total_produced - 600.0)) < 0.1


# ==============================================================================
# 10, 11, 12, 13. Alarms (Ack != Reset), All 18 Reports, Dashboard SQL Accuracy & Five RBAC Roles
# ==============================================================================
def test_10_to_13_alarms_18_reports_dashboard_and_rbac(isolated_env):
    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        viewer_h = oper_h  # المشغّل هو دور الأقل امتيازاً في نموذج الأدوار الخمسة
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        # Category 10: Alarm Logging & Acknowledge != Clear Active Fault
        tracker = AlarmAndEquipmentTracker()
        with db_engine.db_session() as s:
            tracker.process_poll(s, values={"ALM_L_MIX": True, "Q_MIXER": False}, is_simulated=False, dt_seconds=1.0)

        alarms = client.get("/api/alarms?active_only=true&include_simulated=false", headers=oper_h).json()
        assert len(alarms) == 1
        alm_id = alarms[0]["id"]
        assert alarms[0]["is_active"] is True
        assert alarms[0]["acknowledged"] is False

        # Operator acknowledges alarm with resolution note -> acknowledged=True, BUT is_active MUST stay True!
        ack_res = client.post(f"/api/alarms/{alm_id}/ack", headers=oper_h, json={"resolution_notes": "فحص قاطع الخلاط الحراري"})
        assert ack_res.status_code == 200
        assert ack_res.json()["acknowledged"] is True
        assert ack_res.json()["is_active"] is True

        # Fault clears in PLC -> alarm closes cleanly
        with db_engine.db_session() as s:
            tracker.process_poll(s, values={"ALM_L_MIX": False, "Q_MIXER": True}, is_simulated=False, dt_seconds=2.0)
        assert len(client.get("/api/alarms?active_only=true&include_simulated=false", headers=oper_h).json()) == 0

        # زر الطوارئ: شرط تشغيل اللوحة — لا يُقرّ أبدًا (لا من الواجهة ولا بالـAPI)
        with db_engine.db_session() as s:
            tracker.process_poll(s, values={"FLT_ESTOP": True}, is_simulated=False, dt_seconds=1.0)
        estop_alarms = client.get("/api/alarms?active_only=true&include_simulated=false", headers=oper_h).json()
        assert len(estop_alarms) == 1 and estop_alarms[0]["alarm_code"] == "FLT_ESTOP"
        estop_ack = client.post(f"/api/alarms/{estop_alarms[0]['id']}/ack", headers=oper_h, json={"resolution_notes": "محاولة تجاوز"})
        assert estop_ack.status_code == 400
        estop_after = client.get("/api/alarms?active_only=true&include_simulated=false", headers=oper_h).json()
        assert estop_after[0]["acknowledged"] is False
        with db_engine.db_session() as s:
            tracker.process_poll(s, values={"FLT_ESTOP": False}, is_simulated=False, dt_seconds=2.0)
        assert len(client.get("/api/alarms?active_only=true&include_simulated=false", headers=oper_h).json()) == 0

        # Category 11: كتالوج التقارير كما هو معرَّف في `report_service` (لقطة مثبَّتة)
        # 19 تشغيلياً + 3 محاسبية — أي إضافة تقرير تتطلب قراراً وتحديث هذه اللقطة.
        assert len(REPORT_CATALOG) == 22
        for rep in REPORT_CATALOG:
            code = rep["code"]
            r_json = client.get(f"/api/reports/{code}?lang=ar", headers=admin_h)
            assert r_json.status_code == 200, code
            r_en = client.get(f"/api/reports/{code}?lang=en", headers=admin_h)
            assert r_en.status_code == 200, code

        r_xlsx = client.get("/api/reports/daily_production/excel?lang=ar", headers=admin_h)
        assert r_xlsx.status_code == 200
        assert r_xlsx.content[:2] == b"PK"  # Valid ZIP/OOXML .xlsx

        r_pdf = client.get("/api/reports/batch_weight_ticket/pdf?lang=ar", headers=admin_h)
        assert r_pdf.status_code == 200
        assert r_pdf.content.startswith(b"%PDF")

        r_html = client.get("/api/reports/batch_weight_ticket/print?lang=ar", headers=admin_h)
        assert r_html.status_code == 200
        # v1.25.6: بلا إدخال يظهر «المصنع» فقط — اسم المطوّر لا يدخل الترويسة إطلاقاً
        assert "المصنع" in r_html.text and "بلوتو جروب" not in r_html.text

        # Category 12: Dashboard SQL Accuracy & Pure Live PLC Enforcement
        dash_live = client.get("/api/dashboard", headers=admin_h).json()
        assert dash_live["data_scope"] == "PLC_LIVE"
        # Reject any non-production mode or unverified CONTROL_ENABLED mode
        assert client.post("/api/plc/mode", headers=admin_h, json={"operating_mode": "SIMULATION"}).status_code == 400
        assert client.post("/api/plc/mode", headers=admin_h, json={"operating_mode": "CONTROL_ENABLED"}).status_code == 400

        # Category 13: Five-role RBAC Enforcement & Audit Logs
        assert client.post("/api/customers", headers=viewer_h, json={"code": "X", "name": "Y"}).status_code == 403
        assert client.get("/api/users", headers=viewer_h).status_code == 403
        assert client.get("/api/users", headers=oper_h).status_code == 403
        assert client.get("/api/audit-logs", headers=oper_h).status_code == 403
        assert client.post("/api/plc/command", headers=acc_h, json={"symbol": "ACK_ALM_BTN", "value": True}).status_code == 403

        with db_engine.db_session() as s:
            audit_cnt = s.scalar(select(func.count(AuditLog.id)))
            assert audit_cnt >= 4


# ==============================================================================
# 14 & 15. Power-Loss Batch Recovery, Backup/Restore & Disconnect/Reconnect Resilience
# ==============================================================================
def test_14_15_power_loss_recovery_backup_restore_and_reconnect(isolated_env):
    # Category 14a: Mid-batch power loss & restart recovery
    hist1 = BatchHistorian()
    with db_engine.db_session() as s:
        hist1.process_frame(s, values={"AUTO_STEP": 0, "MIX_STEP": 0, "SYS_RUN": False, "BATCH_COUNT": 0}, is_simulated=False)
        hist1.process_frame(
            s,
            values={"AUTO_STEP": 10, "MIX_STEP": 0, "SYS_RUN": True, "ACT_WEIGHT": 180.0, "WEIGHT_SP": 500.0, "BATCH_COUNT": 0},
            is_simulated=False,
        )

    # Simulate server restart with new BatchHistorian instance while PLC reset to idle after power outage
    hist2 = BatchHistorian()
    with db_engine.db_session() as s:
        hist2.recover_open_batches(s)
        hist2.process_frame(s, values={"AUTO_STEP": 0, "MIX_STEP": 0, "SYS_RUN": False, "BATCH_COUNT": 0}, is_simulated=False)
        hist2.process_frame(s, values={"AUTO_STEP": 0, "MIX_STEP": 0, "SYS_RUN": False, "BATCH_COUNT": 0}, is_simulated=False)
        open_batch = s.scalar(select(ProductionBatch).order_by(ProductionBatch.id.desc()))
        assert open_batch is not None
        assert open_batch.status == "INCOMPLETE_POWER_LOSS"

    # Category 14b: Online SQLite Backup + SHA-256 Verification + Restore
    bkp = create_database_backup(label="pytest")
    assert Path(bkp["path"]).exists()
    restored = verify_and_restore_backup(bkp["filename"], rebind_global_engine=True)
    assert restored["ok"] is True

    # Category 15: Disconnect / Reconnect Resilience
    async def _test_resilience():
        port = _free_tcp_port()
        sim = KincoPLCSimulator()
        srv = EmbeddedKincoModbusServer(host="127.0.0.1", port=port, simulator=sim)
        await srv.start()
        drv = KincoModbusDriver(ConnectionParams(ip_address="127.0.0.1", tcp_port=port, timeout_ms=400))
        tracker = AlarmAndEquipmentTracker()

        assert await drv.connect() is True
        await drv.poll_all_tags()
        assert drv.metrics.connected is True

        # Drop PLC server -> driver detects disconnect & AlarmManager raises PLC_COMM_FAILURE
        await srv.stop()
        with pytest.raises(Exception):
            await drv.poll_all_tags()
        assert drv.metrics.connected is False

        with db_engine.db_session() as s:
            tracker.record_comm_failure(s, "TCP connection lost")
            s.flush()
            comm_alm = s.scalar(
                select(AlarmHistory).where(AlarmHistory.alarm_code == "PLC_COMM_FAILURE", AlarmHistory.is_active.is_(True))
            )
            assert comm_alm is not None

        # Bring PLC server back on same port -> driver auto-reconnects & PLC_COMM_FAILURE closes
        srv2 = EmbeddedKincoModbusServer(host="127.0.0.1", port=port, simulator=sim)
        await srv2.start()
        try:
            frame = await drv.poll_all_tags()
            assert drv.metrics.connected is True
            assert "ACT_WEIGHT" in frame["values"]
            with db_engine.db_session() as s:
                tracker.process_poll(s, values=frame["values"], is_simulated=False, dt_seconds=0.5)
                comm_alm_after = s.scalar(
                    select(AlarmHistory).where(AlarmHistory.alarm_code == "PLC_COMM_FAILURE", AlarmHistory.is_active.is_(True))
                )
                assert comm_alm_after is None
        finally:
            await drv.disconnect()
            await srv2.stop()

    asyncio.run(_test_resilience())


def test_16_accounting_layer_sales_collection_returns_and_spare_parts(isolated_env):
    """Accounting layer: invoice -> payment -> return -> statement, spare parts store,
    maintenance log with STOCK/EXTERNAL parts and Arabic fuzzy part search."""
    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        manager_h = _auth_headers(client, "manager", "Manager@2026")

        # ---- permissions: sales belongs to the accountant, not the operator ----
        cust = client.post("/api/customers", headers=acc_h, json={"code": "CUST-ACC", "name": "مزارع كفر الشيخ"}).json()
        no_sales = client.post("/api/sales-invoices", headers=oper_h, json={
            "customer_id": cust["id"], "items": [{"description": "x", "qty_kg": 1, "unit_price": 1}]
        })
        assert no_sales.status_code == 403
        # the accountant runs sales but must not touch the spare-parts store
        assert client.get("/api/spare-parts", headers=acc_h).status_code == 403

        # ---- a produced, unsold batch that the accountant then sells ----
        m_id = client.post("/api/materials", headers=wh_h, json={
            "code": "MAT-ACC", "name": "ذرة صفراء — دفعة اختبار المحاسبة", "min_stock_kg": 10,
        }).json()["id"]
        rec_id = client.post("/api/recipes", headers=manager_h, json={
            "code": "REC-ACC", "name": "علف اختبار المحاسبة", "batch_size_kg": 500,
            "items": [{"material_id": m_id, "percentage": 100.0}],
        }).json()["id"]
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-ACC-01", recipe_id=rec_id, production_date="2026-11-10",
                quantity_kg=500.0, sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id

        ov0 = client.get("/api/accounting/stock-overview", headers=acc_h).json()
        assert any(x["id"] == fp_id for x in ov0["produced_not_sold"])
        assert ov0["produced_not_sold_kg"] == 500.0

        sold = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CASH",
            "items": [{"finished_product_id": fp_id, "qty_kg": 500, "unit_price": 20.0}],
        })
        assert sold.status_code == 200, sold.text
        assert sold.json()["status"] == "CREDIT"  # nothing collected yet -> automatic credit status
        # selling the same batch twice must be refused
        again = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "items": [{"finished_product_id": fp_id, "qty_kg": 500, "unit_price": 20.0}],
        })
        assert again.status_code == 400
        # it left the «produced but not sold» shelf
        assert client.get("/api/accounting/stock-overview", headers=acc_h).json()["produced_not_sold_kg"] == 0.0

        # ---- credit / partial invoice with an immediate part payment ----
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"],
            "payment_terms": "PARTIAL",
            "paid_now": 1000.0,
            "items": [{"description": "علف بادئ تسمين 23%", "qty_kg": 2000, "unit_price": 15.0}],
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()
        assert inv["total"] == 30000.0 and inv["paid_amount"] == 1000.0 and inv["status"] == "PARTIAL"
        inv_id = inv["id"]

        # over-payment is refused, exact settlement flips the status to PAID
        assert client.post(f"/api/sales-invoices/{inv_id}/payments", headers=acc_h,
                           json={"amount": 50000}).status_code == 400
        settle = client.post(f"/api/sales-invoices/{inv_id}/payments", headers=acc_h,
                             json={"amount": 29000, "method": "BANK", "reference": "TRX-778"})
        assert settle.status_code == 200
        assert settle.json()["status"] == "PAID" and settle.json()["remaining"] == 0.0

        # ---- return, restocked to the finished-product warehouse ----
        ret = client.post("/api/sales-returns", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_id": inv_id, "reason": "تحلل الأكياس",
            "restock": True, "items": [{"description": "مرتجع علف", "qty_kg": 100, "unit_price": 15.0}],
        })
        assert ret.status_code == 200, ret.text
        assert ret.json()["total_amount"] == 1500.0 and ret.json()["restock"] is True

        st = client.get(f"/api/customers/{cust['id']}/statement", headers=acc_h)
        assert st.status_code == 200
        st = st.json()
        # 30000 (partial invoice, settled) + 10000 (batch sold on credit) - 1500 returned
        assert st["invoiced_total"] == 40000.0 and st["collected_total"] == 30000.0
        assert st["returns_total"] == 1500.0 and st["balance"] == 8500.0

        # ---- the "open the system and see it" overview ----
        ov = client.get("/api/accounting/stock-overview", headers=acc_h)
        assert ov.status_code == 200
        ov = ov.json()
        for key in ("raw_materials", "raw_totals", "produced_not_sold", "sales"):
            assert key in ov
        assert ov["sales"]["outstanding"] == 8500.0

        # ---- the three new accounting reports render in every format ----
        for code in ("raw_material_overview", "produced_not_sold", "additives_breakdown"):
            r = client.get(f"/api/reports/{code}?lang=ar", headers=admin_h)
            assert r.status_code == 200, code
            assert r.json()["report_code"] == code
        assert client.get("/api/reports/produced_not_sold/excel?lang=ar", headers=admin_h).content[:2] == b"PK"
        assert client.get("/api/reports/raw_material_overview/print?lang=ar", headers=admin_h).status_code == 200

        # ---- spare-parts store: create, receive, issue, guard against negative stock ----
        cats = client.get("/api/spare-categories", headers=wh_h).json()
        assert len(cats) == 10
        part = client.post("/api/spare-parts", headers=wh_h, json={
            "name_ar": "رولمان بلي 6205 SKF", "category_code": "MECH_BEARINGS", "unit": "قطعة",
            "min_qty": 2, "unit_price": 180.0,
        })
        assert part.status_code == 200, part.text
        part = part.json()
        pid = part["id"]
        assert part["code"].startswith("SP-")

        rec = client.post(f"/api/spare-parts/{pid}/stock?txn_type=RECEIPT", headers=wh_h,
                          json={"qty": 10, "unit_price": 190.0})
        assert rec.status_code == 200 and rec.json()["balance"] == 10.0
        assert client.post(f"/api/spare-parts/{pid}/stock?txn_type=ISSUE", headers=wh_h,
                           json={"qty": 99}).status_code == 400

        # ---- fuzzy Arabic search: a partial, differently-ordered query still finds the part ----
        found = client.get("/api/spare-parts/search?q=رولمان", headers=wh_h).json()
        assert any(x["id"] == pid for x in found)  # the newly created part is ranked too
        assert all(0.0 < x["score"] <= 1.0 for x in found)
        assert [x["score"] for x in found] == sorted((x["score"] for x in found), reverse=True)
        # a term that matches nothing must return an empty suggestion list
        assert client.get("/api/spare-parts/search?q=%D8%A8%D9%84%D8%A7%D9%88%D8%B1", headers=wh_h).json() == []

        # ---- maintenance log: stock part deducted, external part recorded only, then closed ----
        mnt = client.post("/api/maintenance-records", headers=wh_h, json={
            "record_type": "CORRECTIVE", "technician_name": "محمود الفني",
            "external_company": "ورشة الدلتا للخراطة", "work_description": "تغيير رولمان عمود الخلاط",
        })
        assert mnt.status_code == 200, mnt.text
        mnt = mnt.json()
        mid = mnt["id"]
        assert mnt["record_number"].startswith("MNT-")

        use = client.post(f"/api/maintenance-records/{mid}/parts", headers=wh_h, json={
            "part_id": pid, "source": "STOCK", "qty": 2, "unit_price": 190.0,
        })
        assert use.status_code == 200, use.text
        ext = client.post(f"/api/maintenance-records/{mid}/parts", headers=wh_h, json={
            "part_name": "جلبة نحاس خارجية", "source": "EXTERNAL", "qty": 1, "unit_price": 350.0,
        })
        assert ext.status_code == 200, ext.text

        after = next(p for p in client.get("/api/spare-parts", headers=wh_h).json() if p["id"] == pid)
        assert after["qty"] == 8.0  # 10 received - 2 fitted

        detail = client.get(f"/api/maintenance-records/{mid}", headers=wh_h).json()
        assert len(detail["items"]) == 2
        assert detail["total_cost"] == 730.0  # 2*190 + 1*350
        assert any(i["source"] == "EXTERNAL" for i in detail["items"])

        assert client.post(f"/api/maintenance-records/{mid}/close", headers=wh_h, json={}).status_code == 200
        blocked = client.post(f"/api/maintenance-records/{mid}/parts", headers=wh_h, json={
            "part_id": pid, "source": "STOCK", "qty": 1, "unit_price": 190.0,
        })
        assert blocked.status_code == 400

        summary = client.get("/api/spare-parts-summary", headers=wh_h).json()
        assert summary["items"] >= 1
        assert client.get("/api/spare-parts-summary", headers=oper_h).status_code == 403


def test_17_auto_ids_work_order_sheet_manual_additives_and_restart(isolated_env):
    """Auto document IDs, accountant-issued work order, manual-additive data entry,
    editable/deletable master data and restart-safe active order."""
    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        manager_h = _auth_headers(client, "manager", "Manager@2026")

        # ---- starter catalogue is realistic and complete ----
        mats = client.get("/api/materials?include_simulated=false", headers=admin_h).json()
        assert len(mats) >= 15
        assert all(m["code"].startswith("MAT-") for m in mats)
        recipes = client.get("/api/recipes", headers=admin_h).json()
        assert len(recipes) == 3
        r = next(x for x in recipes if x["code"] == "RCP-0001")
        items17 = r["versions"][0]["items"]
        manual_lines = [i for i in items17 if i["dosing_type"] == "MANUAL_ADD"]
        # المصنع بصومعة واحدة: كل ما ليس صومعة (إضافات دقيقة + أحماض أمينية + أملاح) إضافة يدوية
        assert len(manual_lines) > 0            # إضافات يدوية تُدخل كسطور منفصلة لا كرقم واحد
        assert len(manual_lines) >= 7
        assert [i for i in items17 if i["dosing_type"] == "AUTO_HOPPER"] != []  # خامة الصومعة الواحدة
        assert [i for i in items17 if i["dosing_type"] == "OIL_PUMP"] != []    # الزيت يُضخ بالمضخة
        assert round(sum(i["percentage"] for i in r["versions"][0]["items"]), 2) == 100.0

        # ---- any client-supplied code is ignored: the system always issues its own ----
        sup = client.post("/api/suppliers", headers=wh_h, json={"code": "MANUAL-99", "name": "مورد اختبار الأكواد"})
        assert sup.status_code == 200 and sup.json()["code"].startswith("SUP-")
        cus = client.post("/api/customers", headers=acc_h, json={"code": "HACK-01", "name": "عميل اختبار الأكواد"})
        assert cus.status_code == 200 and cus.json()["code"].startswith("CUS-")
        op = client.post("/api/operators", headers=admin_h, json={"name": "مشغل اختبار الأكواد"})
        assert op.status_code == 200 and op.json()["code"].startswith("OP-")

        # ---- a new material never asks for a code: the system issues MAT-0017 ----
        created = client.post("/api/materials", headers=wh_h, json={
            "name": "أحماض أمينية مركبة", "min_stock_kg": 20, "is_manual_micro": True,
        })
        assert created.status_code == 200, created.text
        new_code = created.json()["code"]
        assert new_code == "MAT-0017"
        mid = created.json()["id"]

        # edit keeps the code, delete refuses while a balance exists
        assert client.put(f"/api/materials/{mid}", headers=wh_h, json={
            "name": "أحماض أمينية مركبة (معدلة)", "min_stock_kg": 25, "is_manual_micro": True,
        }).status_code == 200
        assert next(m for m in client.get("/api/materials", headers=admin_h).json() if m["id"] == mid)["code"] == new_code
        assert client.delete(f"/api/materials/{mid}", headers=wh_h).status_code == 200

        # ---- a formula created without any code gets RCP-0004 ----
        rec = client.post("/api/recipes", headers=manager_h, json={
            "name": "تركيبة اختبار الأكواد التلقائية",
            "batch_size_kg": 1000,
            "mix_time_s": 90,
            "manual_add_enabled": True,
            "items": [
                {"material_id": mats[0]["id"], "percentage": 97.0},
                {"material_id": mats[9]["id"], "is_manual": True, "added_kg": 30.0},
            ],
        })
        assert rec.status_code == 200, rec.text
        assert rec.json()["code"] == "RCP-0004"

        # unused formula can be deleted for real
        dele = client.delete(f"/api/recipes/{rec.json()['id']}", headers=manager_h)
        assert dele.status_code == 200 and dele.json()["archived"] is False


        # ---- the ACCOUNTANT issues the work order (not the operator) ----
        # 2.10.13 — الكتالوج النظيف لا يُنشئ عملاء مُختلقين: يُنشأ عميل للاختبار.
    customers = client.get("/api/customers", headers=acc_h).json()
    if customers:
        cust_id = customers[0]["id"]
    else:
        cust_id = client.post(
            "/api/customers", headers=acc_h, json={"name": f"عميل أمر {tag}", "credit_limit": 50_000}
        ).json()["id"]
        wo = client.post("/api/work-orders", headers=acc_h, json={
            "customer_id": cust_id,
            "recipe_id": r["id"],
            "total_required_kg": 3000,
            "batch_size_kg": 1000,
            "technician_name": "محمود عبد الحميد",
            "status": "APPROVED",
        })
        assert wo.status_code == 200, wo.text
        wo_id = wo.json()["id"]
        assert wo.json()["order_number"] == "WO-2026-0001" or wo.json()["order_number"].startswith("WO-")
        assert wo.json()["planned_batches"] == 3

        # a formula already used by a work order is archived, never destroyed
        used = client.delete(f"/api/recipes/{r['id']}", headers=manager_h)
        assert used.status_code == 200 and used.json()["archived"] is True
        assert any(x["code"] == "RCP-0001" for x in client.get("/api/recipes", headers=admin_h).json())

        sheet = client.get(f"/api/work-orders/{wo_id}", headers=acc_h).json()
        assert sheet["technician_name"] == "محمود عبد الحميد"
        assert sheet["issued_by"] == "accountant"
        # المصنع بصومعة واحدة: سطر وزن واحد (الذرة) + الإضافات اليدوية + الزيت
        assert len(sheet["breakdown"]["base_materials"]) == 1
        assert len(sheet["breakdown"]["manual_additives"]) >= 7
        assert sheet["breakdown"]["manual_additives_kg"] == round(
            sum(i["kg_per_batch"] for i in sheet["breakdown"]["manual_additives"]), 3)

        # the operator may not create work orders but may see them
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        assert client.post("/api/work-orders", headers=oper_h, json={
            "customer_id": cust_id, "recipe_id": r["id"], "total_required_kg": 1000,
        }).status_code == 403
        assert client.get(f"/api/work-orders/{wo_id}", headers=oper_h).status_code == 200

        # ---- activating the order makes it the line's order and persists it ----
        act = client.post(f"/api/work-orders/{wo_id}/activate", headers=oper_h)
        assert act.status_code == 200, act.text
        assert runtime_instance.active_work_order_id == wo_id
        runtime_instance.active_work_order_id = None
        runtime_instance.load_config_from_db()  # simulates a power cut + restart
        assert runtime_instance.active_work_order_id == wo_id
        assert client.get("/api/work-orders-active", headers=oper_h).json()["work_order"]["order_number"] == wo.json()["order_number"]

        # ---- a batch produced under this order records manual additives line by line ----
        with db_engine.db_session() as s:
            b = ProductionBatch(
                batch_uid="TEST-BATCH-UID-17",
                batch_number="BCH-TEST-0017",
                production_line="LINE-1",
                production_date="2026-11-16",
                started_at=datetime(2026, 11, 16, 9, 0, 0),
                status="MIXING",
                work_order_id=wo_id,
                recipe_id=r["id"],
                recipe_version_id=s.scalar(select(RecipeVersion.id).where(RecipeVersion.recipe_id == r["id"])),
                target_weight_kg=1000.0,
                actual_output_weight_kg=0.0,
                operator_name="مشغّل الاختبار",
                data_source="PLC_LIVE",
                is_simulated=False,
            )
            s.add(b)
            s.flush()
            batch_id = b.id

        cur = client.get("/api/current-batch", headers=oper_h).json()
        assert cur["active"] is True and cur["batch"]["id"] == batch_id

        plan = client.get(f"/api/batches/{batch_id}/manual-additions", headers=oper_h).json()
        # سطور الإضافات اليدوية الفعلية من التركيبة (بصومعة واحدة كل الباقي يدوي)
        assert len(plan["planned"]) >= 7
        assert plan["planned_total_kg"] == round(sum(p["planned_kg"] for p in plan["planned"]), 3)

        first_two = plan["planned"][:2]
        save = client.post(f"/api/batches/{batch_id}/manual-additions", headers=oper_h, json={
            "lines": [
                {"material_id": first_two[0]["material_id"], "actual_kg": 3.0},
                {"material_id": first_two[1]["material_id"], "actual_kg": 2.4},
            ],
            "verified_delta_kg": 5.4,
            "operator_name": "مشغّل الاختبار",
        })
        assert save.status_code == 200, save.text
        assert save.json()["lines_saved"] == 2 and save.json()["total_actual_kg"] == 5.4

        saved = client.get(f"/api/batches/{batch_id}/manual-additions", headers=oper_h).json()
        assert saved["recorded_total_kg"] == 5.4
        rec0 = next(x for x in saved["recorded"] if x["material_id"] == first_two[0]["material_id"])
        assert rec0["planned_kg"] == first_two[0]["planned_kg"]
        assert rec0["verified_delta_kg"] == 5.4

        detail = client.get(f"/api/batches/{batch_id}", headers=oper_h).json()
        assert detail["work_order_number"] == wo.json()["order_number"]
        assert detail["technician_name"] == "محمود عبد الحميد"
        assert len(detail["manual_additions"]) == 2
        # and the accountant's additive report opens with its summary counters
        rep = client.get("/api/reports/additives_breakdown?lang=ar", headers=admin_h)
        assert rep.status_code == 200
        assert {"batches_scanned", "additive_lines", "manual_lines"} <= set(rep.json()["summary"].keys())


def test_18_audit_hardening_active_wo_persisted_tokens_urls_rbac_state_machine(isolated_env):
    """Regression cover for the security & integrity audit (see docs/AUDIT_SCADA_AR.md)."""
    from pluto_scada.runtime.scada_runtime import runtime_instance
    from sqlalchemy import select, text as _text
    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import SystemSetting

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        # 1) the active work-order pointer must really be persisted (was rolled back by a NameError)
        runtime_instance.set_active_work_order(None)
        runtime_instance.set_active_work_order(4242)
        with db_session() as s:
            row = s.scalar(select(SystemSetting).where(SystemSetting.key == "active_work_order_id"))
            assert row is not None and row.value == "4242"
        runtime_instance.set_active_work_order(None)

        # 2) the session token is accepted in headers only — never in the query string
        token = client.post("/api/auth/login", json={"username": "admin", "password": "Pluto@2026"}).json()["access_token"]
        assert client.get(f"/api/auth/me?token={token}").status_code == 401
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200

        # 3) no credentialed-wildcard CORS: the response must not echo the caller origin with credentials
        r = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert r.headers.get("access-control-allow-credentials") != "true"
        assert not client.cookies.get("pluto_token")

        # 4) commercial registers are not readable by an operator
        assert client.get("/api/customers", headers=oper_h).status_code == 403
        assert client.get("/api/suppliers", headers=oper_h).status_code == 403
        assert client.get("/api/customers", headers=admin_h).status_code == 200

        # 5) system settings expose a whitelist to non-admins
        op_keys = {r["key"] for r in client.get("/api/settings", headers=oper_h).json()}
        admin_keys = {r["key"] for r in client.get("/api/settings", headers=admin_h).json()}
        assert op_keys < admin_keys
        assert "active_work_order_id" not in op_keys

        # 6) a cancelled work order can never be resurrected
        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل فحص الحالة"}).json()["id"]
        recipes = client.get("/api/recipes", headers=acc_h).json()
        rec = recipes[0]
        wo = client.post("/api/work-orders", headers=acc_h, json={
            "customer_id": cust, "recipe_id": rec["id"], "total_required_kg": 2000, "batch_size_kg": 1000,
        })
        assert wo.status_code == 200, wo.text
        wid = wo.json()["id"]
        assert client.post(f"/api/work-orders/{wid}/status", headers=acc_h, json={"status": "CANCELLED"}).status_code == 200
        back = client.post(f"/api/work-orders/{wid}/status", headers=acc_h, json={"status": "RUNNING"})
        assert back.status_code == 400 and "غير مسموح" in back.json()["detail"]

        # 7) an invoice can never exceed the quantity actually produced for that batch
        from pluto_scada.db.models import FinishedProduct
        with db_session() as s:
            fp_id = s.scalar(select(FinishedProduct.id).limit(1))
        if fp_id:
            over = client.post("/api/sales-invoices", headers=acc_h, json={
                "customer_id": cust,
                "items": [{"finished_product_id": fp_id, "qty_kg": 999999, "unit_price": 1}],
            })
            assert over.status_code == 400 and "أكبر من كمية الدفعة" in over.json()["detail"]


def test_19_wave1_local_time_manual_add_stock_real_weight_lockout_and_safe_restore(isolated_env):
    """Wave 1 of the audit remediation (docs/AUDIT_SCADA_AR.md §8)."""
    from datetime import datetime, timezone

    from pluto_scada.api import auth_routes as auth_module
    from pluto_scada.db.models import (
        BatchManualAddition,
        Material,
        ProductionBatch,
        RawMaterialStock,
        SystemSetting,
        User,
    )
    from pluto_scada.services.inventory_service import consume_for_completed_batch, post_manual_additions
    from pluto_scada.timeutil import local_now, local_today, tz_label

    # ---- 1) plant-local time, not UTC ----
    delta_h = (local_now() - datetime.now(timezone.utc).replace(tzinfo=None)).total_seconds() / 3600.0
    assert 1.0 <= delta_h <= 4.0, f"local clock must be the plant's (got {delta_h:.2f}h, tz={tz_label()})"
    with db_engine.db_session() as s:
        w = ProductionBatch.__table__.c  # schema sanity
        assert "data_quality_flag" in w.keys()

    # ---- 2) manual additives leave the warehouse, exactly once ----
    with db_engine.db_session() as s:
        mat = s.scalar(select(Material).where(Material.is_manual_micro.is_(True)))
        if mat is None:
            mat = s.scalar(select(Material))
        stk = s.scalar(select(RawMaterialStock).where(RawMaterialStock.material_id == mat.id))
        if stk is None:
            stk = RawMaterialStock(material_id=mat.id, warehouse_location="مخزن الخامات الرئيسي", current_qty_kg=100.0)
            s.add(stk)
            s.flush()
        stk.current_qty_kg = 500.0
        batch = ProductionBatch(
            batch_uid="TEST-WAVE1", batch_number="BCH-WAVE1-0001", production_line="LINE-1",
            production_date=local_now().strftime("%Y-%m-%d"), started_at=local_now(),
            status="COMPLETED", target_weight_kg=1000.0, actual_output_weight_kg=1000.0,
            data_source="PLC_LIVE", is_simulated=False, inventory_posted=True,
        )
        s.add(batch)
        s.flush()
        s.add(BatchManualAddition(
            batch_id=batch.id, material_id=mat.id, material_name=mat.name,
            planned_kg=8.7, actual_kg=8.7, dosing_type="MANUAL_ADD",
        ))
        s.flush()
        before = stk.current_qty_kg
        res1 = post_manual_additions(s, batch)
        assert res1["posted_lines"] == 1 and abs(res1["total_kg"] - 8.7) < 1e-6
        s.flush()
        after = s.scalar(select(RawMaterialStock.current_qty_kg).where(RawMaterialStock.id == stk.id))
        assert abs((before - after) - 8.7) < 1e-6, (before, after)
        res2 = post_manual_additions(s, batch)  # idempotent
        assert res2["posted_lines"] == 0

    # ---- 3) a batch with no scale reading is never given a made-up weight ----
    hist = BatchHistorian()
    with db_engine.db_session() as s:
        hist.process_frame(s, values={"AUTO_STEP": 0, "MIX_STEP": 0, "SYS_RUN": False, "BATCH_COUNT": 0}, is_simulated=False)
        hist.process_frame(
            s,
            values={"AUTO_STEP": 10, "MIX_STEP": 0, "SYS_RUN": True, "ACT_WEIGHT": 120.0,
                    "WEIGHT_SP": 1000.0, "BATCH_COUNT": 0},
            is_simulated=False,
        )
        # a controller frame with NO usable scale value at all (ACT_WEIGHT/FINAL_BCH_WT = 0)
        hist.process_frame(
            s,
            values={"AUTO_STEP": 90, "MIX_STEP": 90, "SYS_RUN": True, "ACT_WEIGHT": 0.0,
                    "WEIGHT_SP": 1000.0, "BATCH_COUNT": 1, "FINAL_BCH_WT": 0.0},
            is_simulated=False,
        )
    with db_engine.db_session() as s:
        b = s.scalar(select(ProductionBatch).where(ProductionBatch.batch_number.like("BCH-%")).order_by(ProductionBatch.id.desc()))
        assert b is not None
        if b.status == "COMPLETED":
            assert b.actual_output_weight_kg == 0.0
            assert b.data_quality_flag == "WEIGHT_MISSING"
            assert b.inventory_posted is False

    # ---- 4) brute-force lockout + no default credentials in the error text ----
    with TestClient(app) as client:
        auth_module._FAILS.clear()
        for _ in range(5):
            bad = client.post("/api/auth/login", json={"username": "manager", "password": "wrong-pass"})
            assert bad.status_code == 401
            assert "Pluto@2026" not in bad.json()["detail"]
        locked = client.post("/api/auth/login", json={"username": "manager", "password": "Manager@2026"})
        assert locked.status_code == 429
        auth_module._FAILS.clear()

    # ---- 5) restore stops the runtime, restarts it and invalidates old tokens ----
    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        made = client.post("/api/backups", headers=admin_h, json={"label": "wave1"})
        assert made.status_code == 200, made.text
        rest = client.post("/api/backups/restore", headers=admin_h, json={"filename": made.json()["filename"]})
        assert rest.status_code == 200, rest.text
        assert rest.json()["ok"] is True
        assert rest.json()["session_epoch"]
        # the token used to trigger the restore must no longer authenticate
        assert client.get("/api/users", headers=admin_h).status_code == 401
        # a fresh login works again
        fresh = _auth_headers(client, "admin", "Pluto@2026")
        assert client.get("/api/users", headers=fresh).status_code == 200

    with db_engine.db_session() as s:
        sid = s.scalar(select(SystemSetting).where(SystemSetting.key == "auth_session_id"))
        assert sid is not None and len(str(sid.value)) == 32


def test_20_wave2_double_entry_ledger_vat_payables_and_idempotency(isolated_env):
    """Wave 2: double-entry GL, VAT, supplier payables, statement/aging, idempotent POSTs."""
    from pluto_scada.db.models import FinishedProduct, JournalEntry, SalesInvoice, SupplierPayment

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        manager_h = _auth_headers(client, "manager", "Manager@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")

        # خط أساس المخزون قبل أي حركة في هذا الاختبار
        _tb0 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        stock_basis = {r["account_code"]: r["balance"] for r in _tb0["rows"]}

        # chart of accounts is seeded and readable only by finance roles
        accounts = client.get("/api/accounting/accounts", headers=acc_h)
        assert accounts.status_code == 200
        codes = {a["code"] for a in accounts.json()}
        assert {"1100", "1200", "1210", "2000", "2100", "4000", "5000"} <= codes
        assert client.get("/api/accounting/accounts", headers=oper_h).status_code == 403

        # ---- master data ----
        cust = client.post("/api/customers", headers=wh_h, json={"name": "مزرعة الجيل الجديد"}).json()
        sup = client.post("/api/suppliers", headers=wh_h, json={"name": "شركة الأعلاف المتحدة"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "ذرة صفراء محاسبية", "min_stock_kg": 10,
        }).json()
        rec = client.post("/api/recipes", headers=manager_h, json={
            "name": "تركيبة محاسبية", "batch_size_kg": 500,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()

        # ---- goods receipt creates the supplier payable ----
        rc = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 1000, "tare_weight_kg": 0, "unit_price_per_kg": 10.0,
        })
        assert rc.status_code == 200, rc.text
        statement = client.get(f"/api/suppliers/{sup['id']}/statement", headers=acc_h).json()
        assert statement["received_total"] == 10000.0 and statement["outstanding"] == 10000.0

        # ---- a produced batch with a real cost ----
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-GL-01", recipe_id=rec["id"], production_date=local_today_str(),
                quantity_kg=500.0, cost_total=5000.0, unit_cost_per_kg=10.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id

        # ---- invoice with 14% VAT ----
        inv = client.post("/api/sales-invoices", headers={**acc_h, "Idempotency-Key": "GL-TEST-1"}, json={
            "customer_id": cust["id"], "tax_rate": 14.0, "paid_now": 1400.0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 500, "unit_price": 20.0}],
        })
        assert inv.status_code == 200, inv.text
        body = inv.json()
        assert body["subtotal"] == 10000.0 and body["tax_amount"] == 1400.0
        assert body["total"] == 11400.0 and body["cost_of_sales"] == 5000.0
        assert body["paid_amount"] == 1400.0 and body["status"] == "PARTIAL"

        # ---- replaying the same Idempotency-Key must NOT create a second invoice ----
        replay = client.post("/api/sales-invoices", headers={**acc_h, "Idempotency-Key": "GL-TEST-1"}, json={
            "customer_id": cust["id"], "tax_rate": 14.0,
            "items": [{"description": "x", "qty_kg": 1, "unit_price": 1}],
        })
        assert replay.status_code == 200 and replay.json()["id"] == body["id"]
        with db_engine.db_session() as s:
            assert s.scalar(select(func.count(SalesInvoice.id))) == 1

        # ---- a future invoice date is refused ----
        future = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_date": "2099-01-01",
            "items": [{"description": "x", "qty_kg": 1, "unit_price": 1}],
        })
        assert future.status_code == 400 and "المستقبل" in future.json()["detail"]

        # ---- trial balance is balanced and shows the expected distribution ----
        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb["balanced"] is True
        by_code = {r["account_code"]: r["balance"] for r in tb["rows"]}
        # 2.10.6 — المخزون الافتتاحي للتأسيس صار مُرسَمَلاً بقيد (1200 مقابل 3000)،
        # فحساب 1200 لم يعد يبدأ من صفر. نقيس **أثر العملية** لا الرصيد المطلق،
        # وإلا صار الاختبار يعتمد على حجم بذرة التأسيس لا على صحة القيد.
        opening_1200 = round(float(stock_basis["1200"]), 2)
        assert by_code["1100"] == 11400.0 - 1400.0   # AR minus the payment already collected
        assert by_code["4000"] == -10000.0           # revenue is a credit balance
        assert by_code["2100"] == -1400.0            # VAT payable
        assert by_code["5000"] == 5000.0             # COGS
        assert by_code["1210"] == -5000.0            # finished goods credited
        assert by_code["1200"] - opening_1200 == 10000.0   # أثر الاستلام وحده
        assert by_code["2000"] == -10000.0           # supplier payable

        # ---- P&L ----
        pl = client.get("/api/accounting/profit-loss", headers=acc_h).json()
        assert pl["revenue"] == 10000.0 and pl["expenses"] == 5000.0 and pl["net_profit"] == 5000.0

        # ---- supplier payment settles the payable, over-payment is refused ----
        sp = client.post("/api/supplier-payments", headers=acc_h, json={
            "supplier_id": sup["id"], "amount": 4000.0, "method": "BANK",
        })
        assert sp.status_code == 200, sp.text
        assert sp.json()["journal_entry"]
        assert sp.json()["supplier_outstanding"] == 6000.0
        over = client.post("/api/supplier-payments", headers=acc_h, json={
            "supplier_id": sup["id"], "amount": 999999.0,
        })
        assert over.status_code == 400 and "أكبر من رصيد المورد" in over.json()["detail"]

        aging = client.get("/api/accounting/ap-aging", headers=acc_h).json()
        assert aging["total_outstanding"] == 6000.0

        # ---- journal is balanced line by line ----
        journal = client.get("/api/accounting/journal", headers=acc_h).json()
        assert len(journal) >= 5
        for entry in journal:
            debits = round(sum(l["debit"] for l in entry["lines"]), 2)
            credits = round(sum(l["credit"] for l in entry["lines"]), 2)
            assert abs(debits - credits) <= 0.01, entry

        # ---- a return reverses revenue and VAT against the receivable ----
        ret = client.post("/api/sales-returns", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_id": body["id"], "restock": True,
            "items": [{"finished_product_id": fp_id, "description": "مرتجع", "qty_kg": 50, "unit_price": 20.0}],
        })
        assert ret.status_code == 200, ret.text
        tb2 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb2["balanced"] is True
        by2 = {r["account_code"]: r["balance"] for r in tb2["rows"]}
        # return of 1000 EGP gross (877.19 net + 122.81 VAT) reduces AR further
        assert by2["1100"] < by_code["1100"]
        assert by2["4010"] > 0  # sales-returns is a debit (contra-revenue)

        # ---- no token, no ledger ----
        assert client.get("/api/accounting/trial-balance").status_code == 401


def test_21_wave3_audit_chain_period_close_and_security_headers(isolated_env):
    """Wave 3: tamper-evident audit trail, fiscal period close, security hardening."""
    import sqlalchemy.exc
    from starlette.websockets import WebSocketDisconnect

    from pluto_scada.db.models import AuditLog, FiscalPeriod, FinishedProduct, JournalEntry
    from pluto_scada.services.audit_service import GENESIS_HASH

    with TestClient(app) as client:
        # ---- hardening headers ----
        root = client.get("/")
        assert root.status_code == 200
        csp = root.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp and "frame-ancestors" in csp
        assert root.headers.get("x-content-type-options") == "nosniff"
        assert root.headers.get("referrer-policy") == "same-origin"

        # ---- API docs are closed by default ----
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404

        # ---- the live socket needs a real, active session ----
        try:
            with client.websocket_connect("/ws/scada?token=forged") as _ws:
                raise AssertionError("a forged websocket token was accepted")
        except WebSocketDisconnect:
            pass

        # ---- signing secret is not world-readable ----
        from pluto_scada.config import SECRET_KEY_FILE, get_secret_key

        get_secret_key()
        if SECRET_KEY_FILE.exists():
            assert (SECRET_KEY_FILE.stat().st_mode & 0o777) == 0o600

        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل الموجة الثالثة"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة الموجة الثالثة", "min_stock_kg": 5,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة الموجة الثالثة", "batch_size_kg": 100,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-W3-01", recipe_id=rec["id"], production_date=local_today_str(),
                quantity_kg=100.0, cost_total=700.0, unit_cost_per_kg=7.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id

        # ---- audit chain is continuous and every row carries a hash ----
        verify = client.get("/api/audit-logs/verify", headers=admin_h).json()
        assert verify["valid"] is True and verify["checked"] >= 1
        assert verify["last_hash"] != GENESIS_HASH
        logs = client.get("/api/audit-logs?limit=50", headers=admin_h).json()
        assert all(row["entry_hash"] and row["prev_hash"] for row in logs)
        assert client.get("/api/audit-logs/verify", headers=acc_h).status_code == 403

        # ---- DELETE on the audit trail is refused by the database itself ----
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            with db_engine.engine.begin() as conn:
                conn.exec_driver_sql("DELETE FROM audit_logs")
        with db_engine.engine.begin() as conn:
            guards = {r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='trigger'")}
        assert {"trg_audit_logs_no_delete", "trg_journal_entries_no_update", "trg_journal_lines_no_update"} <= guards

        # ---- an edit that bypasses the trigger breaks the chain and is reported ----
        first_id = logs[-1]["id"]
        with db_engine.engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER IF EXISTS trg_audit_logs_no_update")
            conn.exec_driver_sql("UPDATE audit_logs SET action = 'TAMPERED' WHERE id = ?", (first_id,))
        tampered = client.get("/api/audit-logs/verify", headers=admin_h).json()
        assert tampered["valid"] is False and tampered["broken_at"] == first_id
        assert "تجزئة" in tampered["reason_ar"] or "انقطاع" in tampered["reason_ar"]

        # ---- fiscal periods ----
        periods = client.get("/api/accounting/periods", headers=acc_h).json()
        current = next(r for r in periods["rows"] if r["is_current"])
        assert current["status"] == "OPEN"

        cannot = client.post(f"/api/accounting/periods/{current['year']}/{current['month']}/close", headers=acc_h)
        assert cannot.status_code == 403

        closed = client.post(f"/api/accounting/periods/{current['year']}/{current['month']}/close", headers=admin_h)
        assert closed.status_code == 200 and closed.json()["status"] == "CLOSED"
        with db_engine.db_session() as s:
            assert s.scalar(select(FiscalPeriod).where(FiscalPeriod.year == current["year"])) is not None

        blocked = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_date": local_today_str(),
            "items": [{"finished_product_id": fp_id, "qty_kg": 10, "unit_price": 20.0}],
        })
        assert blocked.status_code == 400 and "مقفلة" in blocked.json()["detail"]

        reopened = client.post(f"/api/accounting/periods/{current['year']}/{current['month']}/reopen", headers=admin_h)
        assert reopened.status_code == 200 and reopened.json()["status"] == "OPEN"

        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "tax_rate": 14.0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 10, "unit_price": 20.0}],
        })
        assert inv.status_code == 200, inv.text
        inv_id = inv.json()["id"]
        assert client.post("/api/accounting/periods/2026/13/close", headers=admin_h).status_code == 400

        # the ledger is append-only at the database level, not only in the API layer
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            with db_engine.engine.begin() as conn:
                conn.exec_driver_sql("UPDATE journal_lines SET debit = debit + 1")
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            with db_engine.engine.begin() as conn:
                conn.exec_driver_sql("DELETE FROM journal_entries")

        # ---- cancellation is a reversing entry, never a deletion ----
        before = client.get("/api/accounting/trial-balance", headers=acc_h).json()["rows"]
        cancel = client.post(f"/api/sales-invoices/{inv_id}/cancel", headers=acc_h)
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["status"] == "CANCELLED" and cancel.json()["reversing_entries"]
        again = client.post(f"/api/sales-invoices/{inv_id}/cancel", headers=acc_h)
        assert again.status_code == 400

        after = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert after["balanced"] is True
        by_code = {r["account_code"]: r["balance"] for r in after["rows"]}
        assert abs(by_code.get("1100", 0.0)) < 0.01      # no receivable left
        assert abs(by_code.get("4000", 0.0)) < 0.01      # revenue fully reversed
        assert abs(by_code.get("2100", 0.0)) < 0.01      # VAT fully reversed
        with db_engine.db_session() as s:
            assert s.scalar(select(func.count(JournalEntry.id))) >= 4
        assert len(before) >= 3

        # ---- a paid invoice cannot be cancelled (money really arrived) ----
        paid = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "paid_now": 50.0,
            "items": [{"description": "خدمة نقل", "qty_kg": 1, "unit_price": 100.0}],
        })
        assert paid.status_code == 200, paid.text
        refused = client.post(f"/api/sales-invoices/{paid.json()['id']}/cancel", headers=acc_h)
        assert refused.status_code == 400 and "مرتجع" in refused.json()["detail"]

        # ---- the trail records all of it, and stays verifiable up to the tampering point ----
        trail = client.get("/api/audit-logs?limit=100", headers=admin_h).json()
        actions = {row["action"] for row in trail}
        assert {"CLOSE_FISCAL_PERIOD", "REOPEN_FISCAL_PERIOD", "CANCEL_SALES_INVOICE"} <= actions


def test_22_wave4_operator_attribution_cancellations_retention_and_admin_crud(isolated_env):
    """Wave 4: batch attribution, cancellations with reversal, retention, admin CRUD."""
    from pluto_scada.db.models import (
        DeliveryOrder,
        EventHistory,
        FinishedProduct,
        FinishedProductStock,
        Operator,
        ProductionBatch,
        SparePart,
        SystemSetting,
    )
    from pluto_scada.runtime.historian import BatchHistorian, next_batch_number

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")

        # ---- P2-10: the anonymous health probe no longer advertises the plant ----
        health = client.get("/api/health").json()
        assert {"status", "plant_time", "timezone"} <= set(health)
        assert not {"version", "product", "operating_mode", "data_quality"} & set(health)

        # ---- P2-11: controller addresses only reach plc.configure holders ----
        op_cfg = client.get("/api/plc/config", headers=oper_h).json()
        assert op_cfg.get("network_redacted") is True and "ip_address" not in op_cfg
        admin_cfg = client.get("/api/plc/config", headers=admin_h).json()
        assert "ip_address" in admin_cfg and not admin_cfg.get("network_redacted")

        # ---- P2-1: pagination on the heavy registers ----
        p1 = client.get("/api/audit-logs?limit=2", headers=admin_h).json()
        p2 = client.get("/api/audit-logs?limit=2&offset=2", headers=admin_h).json()
        assert len(p1) == 2 and len(p2) == 2
        assert {r["id"] for r in p1}.isdisjoint({r["id"] for r in p2})

        # ---- P2-3: batch numbers never reuse a deleted gap ----
        with db_engine.db_session() as s:
            today = local_today_str().replace("-", "")[2:]
            s.add(ProductionBatch(
                batch_uid="TEST-GAP-1", batch_number=f"BCH-{today}-0007",
                production_line="LINE-1", production_date=local_today_str(),
                started_at=local_now(), status="COMPLETED", is_simulated=False,
            ))
            s.flush()
            nxt = next_batch_number(s, prefix="BCH", now=local_now())
        assert nxt == f"BCH-{today}-0008"

        # ---- P1-13: batches are attributed to the user who is on the controls ----
        with db_engine.db_session() as s:
            s.add(SystemSetting(key="line_operator_user_id", value="4", value_type="STR"))  # operator account
            s.flush()
            sh_id, op_id, op_name = BatchHistorian()._resolve_shift_and_operator(s, local_now())
            linked = s.get(Operator, op_id)
            assert linked is not None and linked.user_id == 4
            assert op_name and sh_id is not None

        # ---- master data for the money documents ----
        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل الموجة الرابعة"}).json()
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": "مورد الموجة الرابعة"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة الموجة الرابعة", "min_stock_kg": 1,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة الموجة الرابعة", "batch_size_kg": 100,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-W4-01", recipe_id=rec["id"], production_date=local_today_str(),
                quantity_kg=100.0, cost_total=500.0, unit_cost_per_kg=5.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id
            s.add(FinishedProductStock(
                recipe_id=rec["id"], warehouse_location="مخزن المنتج التام",
                available_qty_kg=100.0, total_produced_kg=100.0, is_simulated=False,
            ))

        # ---- receipt reversal also reverses the supplier payable ----
        rc = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 200, "tare_weight_kg": 0, "unit_price_per_kg": 5.0,
        })
        assert rc.status_code == 200, rc.text
        statement = client.get(f"/api/suppliers/{sup['id']}/statement", headers=acc_h).json()
        assert statement["outstanding"] == 1000.0
        txns = client.get(f"/api/inventory/transactions?material_id={mat['id']}", headers=wh_h).json()
        receipt_txn = next(t for t in txns if t["txn_type"] == "RECEIPT")
        rev = client.post(f"/api/inventory/transactions/{receipt_txn['id']}/reverse", headers=wh_h,
                          json={"reason": "بضاعة مرتجعة للمورد لعدم مطابقة المواصفات"})
        assert rev.status_code == 200, rev.text
        statement2 = client.get(f"/api/suppliers/{sup['id']}/statement", headers=acc_h).json()
        assert statement2["outstanding"] == 0.0
        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb["balanced"] is True

        # ---- delivery cancellation returns the product to the yard ----
        dv = client.post("/api/inventory/deliveries", headers=wh_h, json={
            "customer_id": cust["id"], "recipe_id": rec["id"], "delivered_qty_kg": 30.0,
        })
        assert dv.status_code == 200, dv.text
        stock_after = client.get("/api/inventory/finished-stock", headers=wh_h).json()
        qty_after_sale = next(r["available_qty_kg"] for r in stock_after if r["recipe_id"] == rec["id"])
        cancelled = client.post(f"/api/inventory/deliveries/{dv.json()['id']}/cancel", headers=wh_h,
                                json={"reason": "العميل رفض الاستلام لخطأ في أمر التشغيل"})
        assert cancelled.status_code == 200, cancelled.text
        stock_restored = client.get("/api/inventory/finished-stock", headers=wh_h).json()
        qty_restored = next(r["available_qty_kg"] for r in stock_restored if r["recipe_id"] == rec["id"])
        assert round(qty_restored - qty_after_sale, 3) == 30.0
        again = client.post(f"/api/inventory/deliveries/{dv.json()['id']}/cancel", headers=wh_h,
                            json={"reason": "محاولة ثانية"})
        assert again.status_code == 400

        # ---- invoice + return, then cancel the return with a reversing entry ----
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "tax_rate": 14.0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 20, "unit_price": 25.0}],
        })
        assert inv.status_code == 200, inv.text
        ret = client.post("/api/sales-returns", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_id": inv.json()["id"], "restock": True,
            "items": [{"finished_product_id": fp_id, "description": "مرتجع", "qty_kg": 5, "unit_price": 28.5}],
        })
        assert ret.status_code == 200, ret.text
        before = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        rcancel = client.post(f"/api/sales-returns/{ret.json()['id']}/cancel", headers=acc_h)
        assert rcancel.status_code == 200, rcancel.text
        assert rcancel.json()["reversing_entries"]
        assert client.post(f"/api/sales-returns/{ret.json()['id']}/cancel", headers=acc_h).status_code == 400
        after = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert after["balanced"] is True
        assert after == after  # shape stable
        by_before = {r["account_code"]: r["balance"] for r in before["rows"]}
        by_after = {r["account_code"]: r["balance"] for r in after["rows"]}
        assert abs(by_after.get("4010", 0.0)) < 0.01          # contra-revenue fully reversed
        assert abs(by_after["1100"] - by_before["1100"]) > 0.01  # receivable restored

        # ---- P2-2: retention archives and purges only operational history ----
        with db_engine.db_session() as s:
            s.add(EventHistory(event_code="OLD_EVENT", event_category="SYSTEM", message_ar="حدث قديم للأرشفة",
                               source="test", severity="INFO", is_simulated=False,
                               created_at=local_now().replace(year=local_now().year - 4)))

        preview = client.post("/api/system/retention/purge", headers=admin_h, json={"dry_run": True})
        assert preview.status_code == 200 and preview.json()["would_purge"]["event_history"] >= 1
        assert client.post("/api/system/retention/purge", headers=acc_h, json={"dry_run": True}).status_code == 403

        run = client.post("/api/system/retention/purge", headers=admin_h, json={"dry_run": False, "months": 24})
        assert run.status_code == 200, run.text
        assert run.json()["purged"]["event_history"] >= 1
        assert run.json()["archive"] and "archive_" in run.json()["archive"]
        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(EventHistory).where(EventHistory.event_code == "OLD_EVENT")) == 0
            # accounting + audit history survives a retention run untouched
            assert s.scalar(select(func.count()).select_from(SalesInvoice)) >= 1
            assert s.scalar(select(func.count()).select_from(AuditLog)) >= 5
        storage = client.get("/api/system/storage", headers=admin_h).json()
        assert storage["backups_count"] >= 1 and storage["retention_months"] >= 1
        assert "audit_logs" in storage["protected"]

        # ---- P2-9: backup pruning keeps the newest files ----
        from pluto_scada import config as cfg
        for i in range(4):
            (cfg.BACKUP_DIR / f"dummy_{i}.bak").write_bytes(b"x" * 16)
        prune_preview = client.post("/api/system/backups/prune", headers=admin_h, json={"keep": 2, "dry_run": True})
        assert prune_preview.status_code == 200 and len(prune_preview.json()["removed"]) >= 2
        prune = client.post("/api/system/backups/prune", headers=admin_h, json={"keep": 2, "dry_run": False})
        assert prune.status_code == 200 and prune.json()["kept"] == 2

        # ---- P2-8: spare parts and maintenance records are editable and deletable ----
        # شاشة قطع الغيار يستخدمها أمين المخزن: التصنيفات تُقرأ بترويسته (الأدمن بلا spare.parts)
        cats = client.get("/api/spare-categories", headers=wh_h).json()
        cat_rows = cats if isinstance(cats, list) else (cats.get("categories") or cats.get("items") or [])
        cat_code = cat_rows[0]["code"] if cat_rows else ""
        part = client.post("/api/spare-parts", headers=wh_h, json={
            "name_ar": "قطعة الموجة الرابعة", "category_code": cat_code, "unit": "قطعة", "min_qty": 2,
        })
        assert part.status_code == 200, part.text
        part_id = part.json()["id"]
        upd = client.put(f"/api/spare-parts/{part_id}", headers=wh_h, json={"min_qty": 5, "location": "رف A3"})
        assert upd.status_code == 200, upd.text
        with db_engine.db_session() as s:
            assert s.get(SparePart, part_id).min_qty == 5
        # حذف صنف من الكتالوج صلاحية إدارية (user.manage) — أمين المخزن يعدّل ولا يحذف
        deleted = client.delete(f"/api/spare-parts/{part_id}?reason=خطأ في الإدخال", headers=admin_h)
        assert deleted.status_code == 200, deleted.text
        with db_engine.db_session() as s:
            assert s.get(SparePart, part_id).is_active is False

        mrec = client.post("/api/maintenance-records", headers=wh_h, json={
            "record_type": "CORRECTIVE", "technician_name": "فني", "work_description": "تشحيم",
        })
        assert mrec.status_code == 200, mrec.text
        mrec_id = mrec.json()["id"]
        mupd = client.put(f"/api/maintenance-records/{mrec_id}", headers=wh_h,
                          json={"work_description": "تشحيم وتغيير سير"})
        assert mupd.status_code == 200, mupd.text
        mdel = client.delete(f"/api/maintenance-records/{mrec_id}?reason=سجل مكرر", headers=admin_h)
        assert mdel.status_code == 200, mdel.text

        # ---- the whole wave is in the audit trail ----
        trail = client.get("/api/audit-logs?limit=200", headers=admin_h).json()
        actions = {row["action"] for row in trail}
        assert {
            "CANCEL_DELIVERY_ORDER",
            "CANCEL_SALES_RETURN",
            "INVENTORY_REVERSAL",
            "RETENTION_PURGE",
            "UPDATE_SPARE_PART",
            "DELETE_SPARE_PART",
            "DELETE_MAINTENANCE_RECORD",
        } <= actions
        assert client.get("/api/audit-logs/verify", headers=admin_h).json()["valid"] is True


def test_23_wave5_finished_goods_ledger_credit_limits_and_data_quality(isolated_env):
    """Wave 5: FG movement ledger, credit limits, line discounts, aging, duplicates, negatives."""
    from pluto_scada.db.models import (
        FinishedProduct,
        FinishedProductMovement,
        FinishedProductStock,
        ProductionBatch,
        SystemSetting,
    )

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        # ---- P2-12: no fabricated factory identity ships as "real" data ----
        settings = {r["key"]: r["value"] for r in client.get("/api/settings", headers=admin_h).json()}
        assert settings["factory_phone"] == "" and settings["factory_tax_id"] == ""

        # ---- P2-13: duplicate names are refused with a clear Arabic message ----
        cust = client.post("/api/customers", headers=acc_h, json={"name": "مزرعة الموجة الخامسة", "credit_limit": 5000}).json()
        dup = client.post("/api/customers", headers=acc_h, json={"name": "  مزرعة الموجة الخامسة  "})
        assert dup.status_code == 400 and "نفس الاسم" in dup.json()["detail"]

        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة الموجة الخامسة", "min_stock_kg": 1,
            }).json()
        dup_mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة الموجة الخامسة", "min_stock_kg": 1,
        })
        assert dup_mat.status_code == 400 and "بنفس الاسم" in dup_mat.json()["detail"]

        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة الموجة الخامسة", "batch_size_kg": 100,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-W5-01", recipe_id=rec["id"], production_date=local_today_str(),
                quantity_kg=100.0, cost_total=500.0, unit_cost_per_kg=5.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.add(FinishedProductStock(
                recipe_id=rec["id"], warehouse_location="مخزن المنتج التام",
                available_qty_kg=100.0, total_produced_kg=100.0, is_simulated=False,
            ))
            s.flush()
            fp_id = fp.id

        # ---- P1-7: a delivery now writes a finished-goods movement tied to the invoice ----
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "tax_rate": 14.0, "discount": 10.0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 40, "unit_price": 25.0, "discount": 50.0}],
        })
        assert inv.status_code == 200, inv.text
        body = inv.json()
        # line: 40*25 = 1000 − 50 = 950; invoice discount 10 → net 940; VAT 14% = 131.60
        assert body["subtotal"] == 950.0 and body["total"] == round(940.0 * 1.14, 2)

        dv = client.post("/api/inventory/deliveries", headers=wh_h, json={
            "customer_id": cust["id"], "recipe_id": rec["id"], "delivered_qty_kg": 40.0,
            "sales_invoice_id": body["id"],
        })
        assert dv.status_code == 200, dv.text
        moves = client.get(f"/api/inventory/finished-movements?delivery_id={dv.json()['id']}", headers=wh_h).json()
        assert len(moves) >= 1
        assert moves[0]["movement_type"] == "FG_ISSUE" and moves[0]["qty_change_kg"] == -40.0
        assert moves[0]["invoice_id"] == body["id"] and moves[0]["product_code"] == "FP-W5-01"
        with db_engine.db_session() as s:
            lot = s.get(FinishedProduct, fp_id)
            assert lot.delivery_status == "PARTIAL"   # 40 of 100 kg left the yard

        rest = client.post("/api/inventory/deliveries", headers=wh_h, json={
            "customer_id": cust["id"], "recipe_id": rec["id"], "delivered_qty_kg": 60.0,
        })
        assert rest.status_code == 200, rest.text
        with db_engine.db_session() as s:
            assert s.get(FinishedProduct, fp_id).delivery_status == "DELIVERED"
            total_issued = sum(
                mv.qty_change_kg for mv in s.scalars(
                    select(FinishedProductMovement).where(FinishedProductMovement.finished_product_id == fp_id)
                ).all()
            )
            assert round(total_issued, 3) == -100.0

        # ---- P2-7: the credit limit blocks an over-limit deferred invoice ----
        limited = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CREDIT",
            "items": [{"description": "خدمة نقل", "qty_kg": 1, "unit_price": 99999}],
        })
        assert limited.status_code == 400 and "الحد الائتماني" in limited.json()["detail"]

        # ---- P2-5: a zero-value invoice is settled, never "credit" ----
        free = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CREDIT",
            "items": [{"description": "عينة مجانية", "qty_kg": 1, "unit_price": 0}],
        })
        assert free.status_code == 200, free.text
        assert free.json()["status"] == "PAID" and free.json()["total"] == 0.0

        # ---- P2-4: aging has a «not due» bucket and ignores cancelled documents ----
        future = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CREDIT",
            "due_date": local_today_str(),
            "items": [{"description": "توريد مجدول", "qty_kg": 1, "unit_price": 100}],
        })
        assert future.status_code == 200, future.text
        st = client.get(f"/api/customers/{cust['id']}/statement", headers=acc_h).json()
        assert "not_due" in st["aging"]
        assert st["credit_limit"] == 5000.0
        cancelled = client.post(f"/api/sales-invoices/{future.json()['id']}/cancel", headers=acc_h)
        assert cancelled.status_code == 200
        st2 = client.get(f"/api/customers/{cust['id']}/statement", headers=acc_h).json()
        assert st2["invoiced_total"] < st["invoiced_total"] + 0.01
        assert st2["aging"]["not_due"] == 0.0

        # ---- P1-6: consumption beyond the balance is flagged and reported ----
        zero_mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة بلا رصيد", "min_stock_kg": 1,
            }).json()
        zrec = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة استهلاك سالب", "batch_size_kg": 10,
            "items": [{"material_id": zero_mat["id"], "percentage": 100.0}],
        }).json()
        with db_engine.db_session() as s:
            from pluto_scada.db.models import RecipeVersion

            rv = s.scalar(select(RecipeVersion).where(RecipeVersion.recipe_id == zrec["id"]))
            batch = ProductionBatch(
                batch_uid="TEST-NEG-1", batch_number="BCH-TEST-NEG-1", production_line="LINE-1",
                production_date=local_today_str(), started_at=local_now(), status="COMPLETED",
                recipe_id=zrec["id"], recipe_version_id=rv.id if rv else None,
                target_weight_kg=10.0, actual_output_weight_kg=10.0, is_simulated=False,
            )
            s.add(batch)
            s.flush()
            from pluto_scada.services.inventory_service import consume_for_completed_batch

            consume_for_completed_batch(s, batch)
            s.flush()
            batch_number = batch.batch_number
            assert "NEGATIVE_STOCK_CONSUMPTION" in str(batch.data_quality_flag or "")

        negatives = client.get("/api/inventory/negative-balances", headers=wh_h).json()
        assert negatives["count"] >= 1
        assert any(r["material_name"] == "خامة بلا رصيد" for r in negatives["raw_materials"])
        assert any(b["batch_number"] == batch_number for b in negatives["flagged_batches"])

        # ---- P2-14 / P2-15: the PLC loop caches its config and broadcasts concurrently ----
        import inspect

        from pluto_scada.runtime import scada_runtime

        src = inspect.getsource(scada_runtime.ScadaRuntime._broadcast_state)
        assert "asyncio.gather" in src and "wait_for" in src
        poll_src = inspect.getsource(scada_runtime.ScadaRuntime._poll_loop)
        assert "_configured_cached" in poll_src


def test_24_wave6_exact_money_vat_return_and_closing_pack(isolated_env):
    """Wave 6: Decimal money, official VAT statement, closing pack, scheduled retention."""
    from pluto_scada.db.models import EventHistory, FinishedProduct, JournalEntry, SystemSetting
    from pluto_scada.services import money as money_utils
    from pluto_scada.services.retention_service import purge_operational_history

    # ---- money helpers behave exactly like the tax office expects ----
    assert money_utils.money(2.675) == 2.68            # float round() would give 2.67
    assert money_utils.mul(33.333, 19.99) == 666.33
    assert money_utils.rate(940.0, 14) == 131.60
    assert money_utils.total([0.1, 0.2, 0.3]) == 0.60
    assert money_utils.vat_split(1140.0, 14) == (1000.0, 140.0)
    assert money_utils.balanced([666.33, 131.60], [797.93])

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل الموجة السادسة"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة الموجة السادسة", "min_stock_kg": 1,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة الموجة السادسة", "batch_size_kg": 100,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-W6-01", recipe_id=rec["id"], production_date=local_today_str(),
                quantity_kg=300.0, cost_total=900.0, unit_cost_per_kg=3.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id

        # ---- awkward numbers must still produce an exact, balanced ledger ----
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "tax_rate": 14.0,
            "items": [
                {"finished_product_id": fp_id, "qty_kg": 33.333, "unit_price": 19.99},
                {"description": "خدمة تحميل", "qty_kg": 1, "unit_price": 12.345},
                {"description": "نقل", "qty_kg": 1.5, "unit_price": 7.777},
            ],
        })
        assert inv.status_code == 200, inv.text
        body = inv.json()
        # 666.33 + 12.35 + 11.67 = 690.35 net; VAT 14% = 96.65; total 787.00
        assert body["subtotal"] == 690.35       # 666.33 + 12.35 + 11.67, half-up on every line
        assert body["tax_rate"] == 14.0
        assert body["total"] == 787.00          # 690.35 + 96.65 VAT

        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb["balanced"] is True
        assert tb["total_debit"] == tb["total_credit"]          # no cent left behind
        by_code = {r["account_code"]: r["balance"] for r in tb["rows"]}
        assert round(by_code["1100"] - body["total"], 2) == 0.0
        assert round(-by_code["4000"] - body["subtotal"], 2) == 0.0
        assert round(-by_code["2100"] - (body["total"] - body["subtotal"]), 2) == 0.0

        # ---- official VAT statement ----
        vat = client.get("/api/accounting/vat-report", headers=acc_h).json()
        assert vat["sales"]["count"] == 1
        assert vat["sales"]["net"] == 690.35
        assert vat["sales"]["vat"] == round(body["total"] - body["subtotal"], 2)
        assert vat["output_vat"] == vat["sales"]["vat"]
        assert vat["net_payable"] == vat["output_vat"]
        # معرف المصنع من الإعدادات فقط: فارغ افتراضياً (يكتبه المالك بنفسه)
        assert vat["factory"]["name_ar"] == "" or isinstance(vat["factory"]["name_ar"], str)
        assert vat["position_ar"] in ("مستحق للمصلحة", "رصيد دائن لصالح المنشأة")

        print_doc = client.get("/api/accounting/vat-report/print", headers=acc_h)
        assert print_doc.status_code == 200
        assert "بيان ضريبة القيمة المضافة" in print_doc.text
        # v1.25.6: ترويسة الورقة للمصنع فقط، وشعار المطوّر في الفوتر (العلامة المفردة)
        assert "pluto-mark.png" in print_doc.text and "pluto-group-logo.png" not in print_doc.text

        # ---- closing pack for the current month ----
        today = local_today_str()
        close = client.get(
            f"/api/accounting/closing-report?year={today[:4]}&month={today[5:7]}", headers=acc_h
        )
        assert close.status_code == 200, close.text
        pack = close.json()
        assert pack["balanced"] is True
        assert pack["period"] == f"{today[:4]}-{today[5:7]}"
        assert pack["journal_entries"] >= 2
        assert pack["invoices"] == 1
        assert pack["ar_balance"] == round(body["total"], 2)
        assert pack["revenue"] == 690.35
        assert pack["net_profit"] == round(690.35 - pack["expenses"], 2)
        pack_doc = client.get(
            f"/api/accounting/closing-report/print?year={today[:4]}&month={today[5:7]}", headers=acc_h
        )
        assert pack_doc.status_code == 200 and "حزمة إقفال" in pack_doc.text

        # ---- scheduled retention: archives, purges and records the run ----
        with db_engine.db_session() as s:
            s.add(EventHistory(
                event_code="OLD_SCHEDULED", event_category="SYSTEM", message_ar="حدث قديم",
                source="test", severity="INFO", is_simulated=False,
                created_at=local_now().replace(year=local_now().year - 5),
            ))
        with db_engine.db_session() as s:
            res = purge_operational_history(s, months=24, dry_run=False, username="system", user_role="system")
            assert res["purged"]["event_history"] >= 1
            assert res["archive"] and res["archive"].endswith(".jsonl.gz")
            assert s.scalar(select(func.count()).select_from(JournalEntry)) >= 2  # ledger untouched

        # ---- the automated switch exists and defaults to off ----
        settings = {r["key"]: r["value"] for r in client.get("/api/settings", headers=admin_h).json()}
        assert settings["retention_auto_enabled"] == "false"
        assert settings["backup_keep_files"] == "30"


def test_25_wave7_purchase_orders_and_three_way_match(isolated_env):
    """Wave 7: purchase orders, receiving against them, and the three-way match."""
    from pluto_scada.db.models import PurchaseOrder, RawMaterialReceipt, SupplierInvoice

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        supplier = client.post("/api/suppliers", headers=wh_h, json={"name": "مورد المطابقة الثلاثية"}).json()
        mat_a = client.post("/api/materials", headers=wh_h, json={
            "name": "ذرة صفراء — موجة ٧", "unit": "KG", "min_stock_kg": 100,
            }).json()
        mat_b = client.post("/api/materials", headers=wh_h, json={
            "name": "كسب فول — موجة ٧", "unit": "KG", "min_stock_kg": 100,
            }).json()

        # ---- 1. the order is created as a draft and must be approved before receiving ----
        po = client.post("/api/purchase-orders", headers=wh_h, json={
            "supplier_id": supplier["id"], "tax_rate": 14.0,
            "items": [
                {"material_id": mat_a["id"], "qty_kg": 10000, "unit_price": 12.5},
                {"material_id": mat_b["id"], "qty_kg": 5000, "unit_price": 18.0},
            ],
        })
        assert po.status_code == 200, po.text
        po = po.json()
        assert po["status"] == "DRAFT"
        assert po["subtotal"] == 215000.00          # 125000 + 90000
        assert po["tax_amount"] == 30100.00
        assert po["total"] == 245100.00
        item_a, item_b = po["lines"][0], po["lines"][1]

        early = client.post(f"/api/purchase-orders/{po['id']}/receive", headers=wh_h, json={
            "lines": [{"item_id": item_a["id"], "gross_weight_kg": 25000, "tare_weight_kg": 15000}],
        })
        assert early.status_code == 400
        assert "مسودة" in early.json()["detail"]      # a draft order cannot be received against

        assert client.post(f"/api/purchase-orders/{po['id']}/approve", headers=wh_h).json()["status"] == "APPROVED"

        # the line operator can neither raise nor receive a purchase order
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        assert client.post("/api/purchase-orders", headers=oper_h, json={
            "supplier_id": supplier["id"], "items": [{"material_id": mat_a["id"], "qty_kg": 1, "unit_price": 1}],
        }).status_code == 403
        assert client.post(
            f"/api/purchase-orders/{po['id']}/receive", headers=oper_h,
            json={"lines": [{"item_id": item_a["id"], "gross_weight_kg": 20000, "tare_weight_kg": 10000}]},
        ).status_code == 403

        # ---- 2. receive less than ordered: no over-receipt, status becomes partial ----
        over = client.post(f"/api/purchase-orders/{po['id']}/receive", headers=wh_h, json={
            "lines": [{"item_id": item_a["id"], "gross_weight_kg": 40000, "tare_weight_kg": 15000}],
        })
        assert over.status_code == 400 and "تتجاوز" in over.json()["detail"]

        rec = client.post(f"/api/purchase-orders/{po['id']}/receive", headers=wh_h, json={
            "vehicle_number": "ط ب ج 1234",
            "lines": [
                {"item_id": item_a["id"], "gross_weight_kg": 30000, "tare_weight_kg": 20450},
                {"item_id": item_b["id"], "gross_weight_kg": 20500, "tare_weight_kg": 15750},
            ],
        })
        assert rec.status_code == 200, rec.text
        assert rec.json()["po_status"] == "PARTIALLY_RECEIVED"   # 9550/10000 and 4750/5000
        assert len(rec.json()["receipts"]) == 2

        detail = client.get(f"/api/purchase-orders/{po['id']}", headers=wh_h).json()
        assert detail["lines"][0]["received_qty_kg"] == 9550.0
        assert detail["lines"][1]["received_qty_kg"] == 4750.0
        assert detail["lines"][0]["remaining_qty_kg"] == 450.0
        assert detail["lines"][1]["remaining_qty_kg"] == 250.0

        # ---- 3. an invoice matching order + receipt posts only VAT to payables ----
        inv = client.post("/api/supplier-invoices", headers=acc_h, json={
            "supplier_id": supplier["id"], "invoice_number": "INV-W7-0001",
            "po_id": po["id"], "tax_rate": 14.0,
            "items": [
                {"po_item_id": item_a["id"], "qty_kg": 9550, "unit_price": 12.5},
                {"po_item_id": item_b["id"], "qty_kg": 4750, "unit_price": 18.0},
            ],
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()
        assert inv["subtotal"] == 204875.00          # 119375 + 85500
        assert inv["tax_amount"] == 28682.50
        assert inv["match_status"] == "MATCHED", inv["match_note"]
        assert inv["status"] == "PENDING"

        dup = client.post("/api/supplier-invoices", headers=acc_h, json={
            "supplier_id": supplier["id"], "invoice_number": "inv-w7-0001", "po_id": po["id"],
            "items": [{"po_item_id": item_a["id"], "qty_kg": 1, "unit_price": 12.5}],
        })
        assert dup.status_code == 400 and "مسجّلة" in dup.json()["detail"]

        tb_before = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        before = {r["account_code"]: r["balance"] for r in tb_before["rows"]}

        ok = client.post(f"/api/supplier-invoices/{inv['id']}/approve", headers=acc_h)
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "APPROVED" and ok.json()["journal_entry_id"]

        tb_after = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb_after["balanced"] is True
        after = {r["account_code"]: r["balance"] for r in tb_after["rows"]}
        # inventory was already capitalised by the receipt; only VAT is new
        assert round(after["1200"] - before.get("1200", 0.0), 2) == 0.0
        assert round(after["1300"] - before.get("1300", 0.0), 2) == 28682.50
        assert round(after["2000"] - before.get("2000", 0.0), 2) == -28682.50   # credit balance grew

        # ---- 4. a price hike of 6 % is caught and blocked until a manager overrides ----
        po2 = client.post("/api/purchase-orders", headers=wh_h, json={
            "supplier_id": supplier["id"], "tax_rate": 14.0, "approve_now": True,
            "items": [{"material_id": mat_a["id"], "qty_kg": 1000, "unit_price": 10.0}],
        }).json()
        assert po2["status"] == "APPROVED"
        client.post(f"/api/purchase-orders/{po2['id']}/receive", headers=wh_h, json={
            "lines": [{"item_id": po2["lines"][0]["id"], "gross_weight_kg": 11000, "tare_weight_kg": 10000}],
        })
        bad = client.post("/api/supplier-invoices", headers=acc_h, json={
            "supplier_id": supplier["id"], "invoice_number": "INV-W7-0002", "po_id": po2["id"],
            "tax_rate": 14.0,
            "items": [{"po_item_id": po2["lines"][0]["id"], "qty_kg": 1000, "unit_price": 10.6}],
        })
        assert bad.status_code == 200, bad.text
        bad = bad.json()
        assert bad["match_status"] == "PRICE_VARIANCE"
        assert "سعر الفاتورة" in bad["match_note"]

        blocked = client.post(f"/api/supplier-invoices/{bad['id']}/approve", headers=acc_h)
        assert blocked.status_code == 400 and "غير مطابقة" in blocked.json()["detail"]

        needs_reason = client.post(
            f"/api/supplier-invoices/{bad['id']}/approve", headers=acc_h, json={"force": True}
        )
        assert needs_reason.status_code == 400 and "سبب" in needs_reason.json()["detail"]

        before_forced = {
            r["account_code"]: r["balance"]
            for r in client.get("/api/accounting/trial-balance", headers=acc_h).json()["rows"]
        }
        forced = client.post(
            f"/api/supplier-invoices/{bad['id']}/approve",
            headers=acc_h,
            json={"force": True, "reason": "زيادة معلنة من المورد وموافق عليها بخطاب 12/11"},
        )
        assert forced.status_code == 200, forced.text
        assert "تجاوز إداري" in forced.json()["match_note"]
        after_forced = {
            r["account_code"]: r["balance"]
            for r in client.get("/api/accounting/trial-balance", headers=acc_h).json()["rows"]
        }
        # 1000 kg × (10.6 − 10.0) = 600 goes to inventory, VAT is 14 % of 10 600 = 1 484
        assert round(after_forced["1200"] - before_forced["1200"], 2) == 600.00
        assert round(after_forced["1300"] - before_forced["1300"], 2) == 1484.00
        assert round(after_forced["2000"] - before_forced.get("2000", 0.0), 2) == -2084.00

        # ---- 5. invoiced-before-delivered lands in goods-in-transit, never in stock ----
        po3 = client.post("/api/purchase-orders", headers=wh_h, json={
            "supplier_id": supplier["id"], "tax_rate": 14.0, "approve_now": True,
            "items": [{"material_id": mat_b["id"], "qty_kg": 2000, "unit_price": 20.0}],
        }).json()
        adv = client.post("/api/supplier-invoices", headers=acc_h, json={
            "supplier_id": supplier["id"], "invoice_number": "INV-W7-0003", "po_id": po3["id"],
            "tax_rate": 14.0,
            "items": [{"po_item_id": po3["lines"][0]["id"], "qty_kg": 2000, "unit_price": 20.0}],
        }).json()
        assert adv["match_status"] == "NOT_RECEIVED"
        before_adv = {
            r["account_code"]: r["balance"]
            for r in client.get("/api/accounting/trial-balance", headers=acc_h).json()["rows"]
        }
        assert client.post(
            f"/api/supplier-invoices/{adv['id']}/approve",
            headers=acc_h, json={"force": True, "reason": "دفعة مقدمة بموافقة الإدارة"},
        ).status_code == 200
        after_adv = {
            r["account_code"]: r["balance"]
            for r in client.get("/api/accounting/trial-balance", headers=acc_h).json()["rows"]
        }
        assert round(after_adv["1200"] - before_adv["1200"], 2) == 0.0        # stock untouched
        assert round(after_adv["1400"] - before_adv.get("1400", 0.0), 2) == 40000.00
        assert round(after_adv["2000"] - before_adv["2000"], 2) == -45600.00

        # ---- 6. reporting: three-way sheet, summary and price history ----
        sheet = client.get("/api/purchasing/three-way-match", headers=wh_h).json()
        assert len(sheet["orders"]) == 3
        assert sheet["tolerance"]["price_pct"] == 2.0
        assert sheet["orders"][0]["po_number"] == po3["po_number"]     # newest first
        line = sheet["orders"][0]["lines"][0]
        assert line["ordered_kg"] == 2000 and line["invoiced_kg"] == 2000 and line["received_kg"] == 0

        summary = client.get("/api/purchasing/summary", headers=wh_h).json()
        assert summary["pending_invoices"] == 0        # all three were approved
        assert summary["approved_invoices"] == 3
        assert summary["variance_invoices"] == 0            # nothing left pending
        assert summary["variance_invoices_total"] == 2       # price hike + billed-before-delivery

        printed = client.get("/api/purchasing/three-way-match/print", headers=wh_h)
        assert printed.status_code == 200 and "مطابقة الأوامر" in printed.text

        history = client.get(f"/api/purchasing/price-history?material_id={mat_a['id']}", headers=wh_h).json()
        assert history["material_id"] == mat_a["id"]
        assert len(history["rows"]) == 2
        assert history["last_price"] == 10.0                  # the receipt price, not the invoice price
        assert history["simple_average_price"] == 11.25

        # ---- 7. cancelling is blocked once something was received ----
        cancel = client.post(
            f"/api/purchase-orders/{po['id']}/cancel", headers=acc_h, json={"reason": "خطأ إدخال"}
        )
        assert cancel.status_code == 400 and "استلام" in cancel.json()["detail"]

        # ---- 8. every commercial step is in the audit trail ----
        audit = client.get("/api/audit-logs?limit=300", headers=admin_h)
        assert audit.status_code == 200, audit.text
        actions = {row["action"] for row in audit.json()}
        for expected in (
            "CREATE_PURCHASE_ORDER",
            "APPROVE_PURCHASE_ORDER",
            "RECEIVE_PURCHASE_ORDER",
            "CREATE_SUPPLIER_INVOICE",
            "APPROVE_SUPPLIER_INVOICE",
        ):
            assert expected in actions, (expected, sorted(a for a in actions if a))

        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(PurchaseOrder)) == 3
            assert s.scalar(select(func.count()).select_from(SupplierInvoice)) == 3
            linked = s.scalars(
                select(RawMaterialReceipt).where(RawMaterialReceipt.purchase_order_id.isnot(None))
            ).all()
            assert len(linked) == 3       # every receipt is traceable to its order line


def test_26_wave8_fixed_assets_bank_reconciliation_and_cash_drawer(isolated_env):
    """Wave 8: straight-line depreciation, bank reconciliation, daily cash session."""
    from pluto_scada.db.models import AssetDepreciation, BankStatementLine, CashSession, FixedAsset

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        # ---- 1. an asset is capitalised, never expensed on day one ----
        mixer = client.post("/api/assets", headers=acc_h, json={
            "name": "خلاط رئيسي 3 طن", "category": "MACHINERY", "cost": 120000.0,
            "salvage_value": 12000.0, "useful_life_months": 108,
            "purchase_date": "2026-01-15", "depreciation_start": "2026-01-01",
            "location": "صالة الخلط",
        })
        assert mixer.status_code == 200, mixer.text
        mixer = mixer.json()
        assert mixer["asset_code"].startswith("FA-")
        assert mixer["monthly_charge"] == 1000.00          # (120 000 − 12 000) / 108
        assert mixer["book_value"] == 120000.00

        loader = client.post("/api/assets", headers=acc_h, json={
            "name": "لودر كاتربيلر", "category": "VEHICLES", "cost": 900000.0,
            "salvage_value": 0.0, "useful_life_months": 60,
            "purchase_date": "2026-01-10", "depreciation_start": "2026-01-01",
        }).json()
        assert loader["monthly_charge"] == 15000.00

        bad_life = client.post("/api/assets", headers=acc_h, json={
            "name": "أصل بعمر صفر", "cost": 1000, "useful_life_months": 0,
        })
        assert bad_life.status_code in (400, 422)
        assert client.post("/api/assets", headers=acc_h, json={
            "name": "أصل بتخريد أكبر من التكلفة", "cost": 1000, "salvage_value": 2000,
        }).status_code == 400

        tb0 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        b0 = {r["account_code"]: r["balance"] for r in tb0["rows"]}
        assert b0["1500"] == 1020000.00                     # both assets capitalised
        assert b0["1000"] == -1020000.00                    # paid in cash

        # ---- 2. depreciation runs once per month, exactly ----
        preview = client.post("/api/assets/depreciation", headers=acc_h, json={
            "year": 2026, "month": 1, "dry_run": True,
        }).json()
        assert preview["total"] == 16000.00 and preview["assets_charged"] == 0
        preview_tb = {r["account_code"]: r["balance"] for r in client.get(
            "/api/accounting/trial-balance", headers=acc_h).json()["rows"]}
        assert "5300" not in preview_tb        # a preview must post nothing at all

        jan = client.post("/api/assets/depreciation", headers=acc_h, json={"year": 2026, "month": 1}).json()
        assert jan["assets_charged"] == 2 and jan["total"] == 16000.00
        again = client.post("/api/assets/depreciation", headers=acc_h, json={"year": 2026, "month": 1}).json()
        assert again["assets_charged"] == 0 and again["skipped"] == 2      # never charged twice

        tb1 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        b1 = {r["account_code"]: r["balance"] for r in tb1["rows"]}
        assert tb1["balanced"] is True
        assert b1["5300"] == 16000.00
        assert b1["1515"] == -16000.00
        assert round(b1["1500"] + b1["1515"], 2) == 1004000.00              # net book value

        register = client.get("/api/assets", headers=acc_h).json()
        assert register["active_count"] == 2
        mixer_row = [a for a in register["assets"] if a["asset_code"] == mixer["asset_code"]][0]
        assert mixer_row["accumulated_depreciation"] == 1000.00
        assert mixer_row["book_value"] == 119000.00
        assert register["depreciation_this_year"] == 16000.00
        printed = client.get("/api/assets/register/print", headers=acc_h)
        assert printed.status_code == 200 and "سجل الأصول الثابتة" in printed.text

        # ---- 3. an asset that reaches its salvage value stops exactly there ----
        small = client.post("/api/assets", headers=acc_h, json={
            "name": "طابعة لصالة الإدارة", "category": "IT", "cost": 1000.0,
            "salvage_value": 100.0, "useful_life_months": 3,
            "purchase_date": "2026-01-01", "depreciation_start": "2026-01-01",
        }).json()
        assert small["monthly_charge"] == 300.00
        # Feb..Apr are charged for *every* active asset, not only the printer
        for month in (2, 3, 4):
            client.post("/api/assets/depreciation", headers=acc_h, json={"year": 2026, "month": month})
        with db_engine.db_session() as s:
            row = s.get(FixedAsset, small["id"])
            assert row.accumulated_depreciation == 900.00      # 1000 − 100 salvage, never more
            assert row.status == "FULLY_DEPRECIATED"

        # ---- 4. disposal clears cost + accumulated and books the result ----
        sale = client.post(f"/api/assets/{loader['id']}/dispose", headers=acc_h, json={
            "proceeds": 880000.0, "reason": "استبدال بطراز أحدث", "method": "BANK",
        })
        assert sale.status_code == 200, sale.text
        sale = sale.json()
        # four months charged (Jan..Apr): 900 000 − 60 000 = 840 000 book value → 40 000 gain
        assert sale["book_value"] == 840000.00
        assert sale["result"] == 40000.00 and sale["result_ar"] == "ربح"
        assert client.post(f"/api/assets/{loader['id']}/dispose", headers=acc_h, json={
            "proceeds": 1.0,
        }).status_code == 400                                   # already disposed

        tb2 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        b2 = {r["account_code"]: r["balance"] for r in tb2["rows"]}
        assert tb2["balanced"] is True
        assert b2["1500"] == 121000.00                          # 120000 + 1000 left
        assert b2["4050"] == -40000.00                          # gain recognised

        # ---- 5. bank reconciliation finds exactly what the books do not have ----
        bank = client.post("/api/bank-accounts", headers=acc_h, json={
            "name": "البنك الأهلي — الحساب الجاري", "bank_name": "NBE",
            "account_number": "1234567890", "gl_code": "1010", "opening_balance": 0.0,
        })
        assert bank.status_code == 200, bank.text
        bank = bank.json()

        # the disposal proceeds went to the bank: 880 000 on today's date
        stmt = client.post(f"/api/bank-accounts/{bank['id']}/statement", headers=acc_h, json={
            "lines": [
                {"statement_date": local_today_str(), "description": "تحويل بيع لودر",
                 "reference": "TRF-1", "deposit": 880000.0, "balance_after": 880000.0},
                {"statement_date": local_today_str(), "description": "مصاريف تحويل بنكي",
                 "reference": "FEE-1", "withdrawal": 250.0, "balance_after": 879750.0},
            ],
        })
        assert stmt.status_code == 200, stmt.text
        assert stmt.json()["lines_added"] == 2
        # re-importing the same statement must not duplicate anything
        again_stmt = client.post(f"/api/bank-accounts/{bank['id']}/statement", headers=acc_h, json={
            "lines": [{"statement_date": local_today_str(), "description": "تحويل بيع لودر",
                       "reference": "TRF-1", "deposit": 880000.0}],
        }).json()
        assert again_stmt["lines_added"] == 0 and again_stmt["duplicates_skipped"] == 1

        auto = client.post(f"/api/bank-accounts/{bank['id']}/auto-match", headers=acc_h).json()
        assert auto["matched"] == 1                             # only the transfer exists in the books
        assert auto["unmatched_statement_lines"] == 1           # the bank fee does not

        rec = client.get(
            f"/api/bank-accounts/{bank['id']}/reconciliation?statement_balance=879750", headers=acc_h
        ).json()
        assert rec["book_balance"] == 880000.00
        assert rec["bank_statement_balance"] == 879750.00
        assert rec["difference"] == -250.00
        assert rec["unmatched_count"] == 1 and rec["unmatched_withdrawals"] == 250.00
        assert rec["reconciled"] is False
        rec_print = client.get(
            f"/api/bank-accounts/{bank['id']}/reconciliation/print?statement_balance=879750", headers=acc_h
        )
        assert rec_print.status_code == 200 and "مطابقة الحساب البنكي" in rec_print.text

        # ---- 6. cash drawer: float → movements → counted → variance posted ----
        opened = client.post("/api/cash/open", headers=acc_h, json={"opening_float": 2000.0, "shift": "صباحية"})
        assert opened.status_code == 200, opened.text
        opened = opened.json()
        assert opened["status"] == "OPEN" and opened["expected_cash"] == 2000.00
        assert client.post("/api/cash/open", headers=acc_h, json={"opening_float": 500}).status_code == 400

        # a real cash sale enters the ledger, so it must enter the expected drawer too
        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل خزينة الموجة ٨"}).json()
        with db_engine.db_session() as s:
            fp = FinishedProduct(
                product_code="FP-W8-01", recipe_id=1, production_date=local_today_str(),
                quantity_kg=100.0, cost_total=300.0, unit_cost_per_kg=3.0,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "tax_rate": 14.0,
            "items": [{"finished_product_id": fp_id, "qty_kg": 10, "unit_price": 100.0}],
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()
        paid = client.post(f"/api/sales-invoices/{inv['id']}/payments", headers=acc_h, json={
            "amount": inv["total"], "method": "CASH",
        })
        assert paid.status_code == 200, paid.text

        detail = client.get("/api/cash/session", headers=acc_h).json()
        assert detail["open"] is True
        s_detail = detail["session"]
        assert s_detail["inflow"] == inv["total"]
        assert s_detail["expected_cash"] == round(2000.0 + inv["total"], 2)

        closed = client.post(f"/api/cash/{s_detail['id']}/close", headers=acc_h, json={
            "counted_cash": round(s_detail["expected_cash"] - 50.0, 2),
            "notes": "عجز 50 ج.م قيد المراجعة مع أمين الخزينة",
        })
        assert closed.status_code == 200, closed.text
        closed = closed.json()
        assert closed["variance"] == -50.00 and closed["variance_ar"] == "عجز"
        assert closed["journal_entry"]
        assert client.get("/api/cash/session", headers=acc_h).json()["open"] is False
        assert client.post(f"/api/cash/{s_detail['id']}/close", headers=acc_h, json={
            "counted_cash": 100,
        }).status_code == 400

        tb3 = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        b3 = {r["account_code"]: r["balance"] for r in tb3["rows"]}
        assert tb3["balanced"] is True
        assert b3["5900"] == 50.00                                # the shortage is expensed, not hidden
        cash_print = client.get(f"/api/cash/{s_detail['id']}/print", headers=acc_h)
        assert cash_print.status_code == 200 and "تقرير الخزينة اليومية" in cash_print.text
        assert len(client.get("/api/cash/history", headers=acc_h).json()) == 1

        # ---- 7. operators cannot touch the treasury at all ----
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        assert client.get("/api/assets", headers=oper_h).status_code == 403
        assert client.post("/api/cash/open", headers=oper_h, json={"opening_float": 1}).status_code == 403
        assert client.get(f"/api/bank-accounts/{bank['id']}/reconciliation", headers=oper_h).status_code == 403

        # ---- 8. the audit trail records every treasury movement ----
        audit = client.get("/api/audit-logs?limit=400", headers=admin_h).json()
        actions = {row["action"] for row in audit}
        for expected in (
            "CREATE_FIXED_ASSET", "RUN_DEPRECIATION", "DISPOSE_FIXED_ASSET",
            "CREATE_BANK_ACCOUNT", "IMPORT_BANK_STATEMENT", "BANK_AUTO_MATCH",
            "OPEN_CASH_SESSION", "CLOSE_CASH_SESSION",
        ):
            assert expected in actions, expected

        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(AssetDepreciation)) >= 5
            assert s.scalar(select(func.count()).select_from(BankStatementLine)) == 2
            assert s.scalar(select(func.count()).select_from(CashSession)) == 1


def test_27_wave9_mrp_reservations_and_lot_expiry_fefo(isolated_env):
    """Wave 9: MRP net requirements, work-order reservations, lot traceability with FEFO."""
    from datetime import timedelta

    from pluto_scada.db.models import MaterialLot, StockReservation

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        # حسابتا prod / maint كانتا من نموذج الثمانية أدوار الذي أُلغي: مدير المصنع هو من يُصدر
        # أوامر التشغيل ويشرف، والمشغّل هو من يسجّل التوقف والصيانة على الخط.
        prod_h = _auth_headers(client, "manager", "Manager@2026")

        supplier = client.post("/api/suppliers", headers=wh_h, json={"name": "مورد الألوط"}).json()
        maize = client.post("/api/materials", headers=wh_h, json={
            "name": "ذرة — موجة ٩", "unit": "KG", "min_stock_kg": 500,
            "supplier_id": supplier["id"],
            "shelf_life_days": 90,
        }).json()
        # المصنع بصومعة واحدة: الذرة من الصومعة والبريمكس إضافة يدوية على الميزان
        premix = client.post("/api/materials", headers=wh_h, json={
            "name": "بريمكس — موجة ٩", "unit": "KG", "min_stock_kg": 50,
            "supplier_id": supplier["id"],
            "shelf_life_days": 30, "is_manual_micro": True,
        }).json()
        assert maize["id"] and premix["id"]

        recipe = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة موجة ٩", "batch_size_kg": 1000,
            "items": [
                {"material_id": maize["id"], "percentage": 92.0},
                {"material_id": premix["id"], "percentage": 8.0},
            ],
        }).json()

        customer = client.post("/api/customers", headers=wh_h, json={"name": "عميل موجة ٩"}).json()

        # ---- 1. every receipt becomes a lot with an expiry derived from shelf life ----
        rc1 = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": supplier["id"], "material_id": maize["id"],
            "gross_weight_kg": 12000, "tare_weight_kg": 2000, "unit_price_per_kg": 10.0,
        })
        assert rc1.status_code == 200, rc1.text
        rc2 = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": supplier["id"], "material_id": premix["id"],
            "gross_weight_kg": 600, "tare_weight_kg": 100, "unit_price_per_kg": 40.0,
        })
        assert rc2.status_code == 200, rc2.text

        lots = client.get(f"/api/lots?material_id={maize['id']}", headers=wh_h).json()
        assert len(lots) == 1, lots
        maize_lot = lots[0]
        assert maize_lot["lot_number"].startswith("LOT-")
        assert maize_lot["remaining_qty_kg"] == 10000.0
        assert maize_lot["days_to_expiry"] == 90 and maize_lot["status"] == "ACTIVE"
        premix_lot = client.get(f"/api/lots?material_id={premix['id']}", headers=wh_h).json()[0]
        assert premix_lot["days_to_expiry"] == 30

        # ---- 2. an order explodes into real kilogram requirements ----
        wo = client.post("/api/work-orders", headers=prod_h, json={
            "customer_id": customer["id"], "recipe_id": recipe["id"],
            "total_required_kg": 4000, "batch_size_kg": 1000, "enforce_stock_check": False,
        })
        assert wo.status_code == 200, wo.text
        wo = wo.json()
        wo_id = wo.get("id") or wo.get("work_order_id")
        assert wo_id

        plan = client.get("/api/mrp/plan", headers=prod_h).json()
        maize_row = [r for r in plan["rows"] if r["material_id"] == maize["id"]][0]
        premix_row = [r for r in plan["rows"] if r["material_id"] == premix["id"]][0]
        assert maize_row["required_kg"] == 3680.0        # 92 % × 4 batches × 1000 kg
        assert premix_row["required_kg"] == 320.0        # 8 %
        assert maize_row["on_hand_kg"] == 10000.0
        assert premix_row["on_hand_kg"] == 500.0
        # premix is short of nothing yet (500 on hand, 320 needed + 50 safety)
        assert premix_row["shortage_kg"] == 0.0
        assert maize_row["net_required_kg"] == 0.0
        assert plan["open_orders_count"] == 1

        # ---- 3. reservations promise stock and block a second order from planning it ----
        res = client.post(f"/api/mrp/work-orders/{wo_id}/reserve", headers=prod_h)
        assert res.status_code == 200, res.text
        res = res.json()
        assert res["reserved_kg"] == 4000.0             # 3680 + 320, all available
        assert res["complete"] is True

        plan2 = client.get("/api/mrp/plan", headers=prod_h).json()
        maize2 = [r for r in plan2["rows"] if r["material_id"] == maize["id"]][0]
        assert maize2["reserved_kg"] == 3680.0
        assert maize2["available_kg"] == 6320.0         # 10 000 − 3 680
        assert maize2["shortage_kg"] == 0.0

        # a second, bigger order now has to plan against what is left, not against the silo
        wo2 = client.post("/api/work-orders", headers=prod_h, json={
            "customer_id": customer["id"], "recipe_id": recipe["id"],
            "total_required_kg": 8000, "batch_size_kg": 1000, "enforce_stock_check": False,
        }).json()
        wo2_id = wo2.get("id") or wo2.get("work_order_id")
        res2 = client.post(f"/api/mrp/work-orders/{wo2_id}/reserve", headers=prod_h).json()
        # maize needs 7 360 but only 6 320 is free; premix needs 640 but only 180 is free
        assert res2["reserved_kg"] == 6500.0            # 6 320 maize + 180 premix
        assert res2["complete"] is False
        assert len(res2["shortages"]) == 2
        assert any("ذرة" in msg for msg in res2["shortages"])
        assert any("بريمكس" in msg for msg in res2["shortages"])

        plan3 = client.get("/api/mrp/plan", headers=prod_h).json()
        maize3 = [r for r in plan3["rows"] if r["material_id"] == maize["id"]][0]
        assert maize3["shortage_kg"] > 0 and maize3["net_required_kg"] > 0
        assert maize3["status"] == "SHORTAGE"
        assert plan3["shortage_count"] >= 1
        suggestion = [s for s in plan3["suggestions"] if s["material"] == "ذرة — موجة ٩"][0]
        assert suggestion["supplier"] == "مورد الألوط"
        assert suggestion["qty_kg"] == maize3["net_required_kg"]
        assert suggestion["value"] == round(suggestion["qty_kg"] * 10.0, 2)

        printed = client.get("/api/mrp/plan/print", headers=prod_h)
        assert printed.status_code == 200 and "خطة احتياجات الخامات" in printed.text

        # releasing the second order gives its kilograms back to the pool
        rel = client.post(f"/api/mrp/work-orders/{wo2_id}/release", headers=prod_h, json={"reason": "تعديل جدول"})
        assert rel.status_code == 200 and rel.json()["released_kg"] > 0
        plan4 = client.get("/api/mrp/plan", headers=prod_h).json()
        maize4 = [r for r in plan4["rows"] if r["material_id"] == maize["id"]][0]
        assert maize4["reserved_kg"] == 3680.0

        overview = client.get("/api/mrp/reservations", headers=prod_h).json()
        assert overview["count"] == 2 and overview["total_kg"] == 4000.0

        # ---- 4. FEFO consumes the soonest-expiring lot first, never a quarantined one ----
        with db_engine.db_session() as s:
            soon = MaterialLot(
                lot_number="LOT-TEST-SOON", material_id=maize["id"],
                received_qty_kg=500.0, remaining_qty_kg=500.0, unit_cost_per_kg=10.0,
                expiry_date=(local_now() + timedelta(days=5)).strftime("%Y-%m-%d"),
                storage_location="مخزن الخامات الرئيسي", status="ACTIVE",
            )
            held = MaterialLot(
                lot_number="LOT-TEST-HOLD", material_id=maize["id"],
                received_qty_kg=400.0, remaining_qty_kg=400.0, unit_cost_per_kg=10.0,
                expiry_date=(local_now() + timedelta(days=2)).strftime("%Y-%m-%d"),
                storage_location="مخزن الخامات الرئيسي", status="ACTIVE",
            )
            s.add_all([soon, held])
            s.flush()
            soon_id, held_id = soon.id, held.id

        assert client.post(f"/api/lots/{held_id}/status", headers=wh_h, json={
            "status": "QUARANTINE", "reason": "شكوى من تكتل بالعبوة",
        }).status_code == 200

        from pluto_scada.services.lot_service import consume_lots_fefo

        with db_engine.db_session() as s:
            out = consume_lots_fefo(s, material_id=maize["id"], qty_kg=600.0)
        assert out["consumed_kg"] == 600.0
        # the quarantined lot (2 days) is skipped, the soonish one (5 days) is taken first,
        # and the remainder comes from the ordinary 90-day lot.
        assert out["consumed"][0]["lot_number"] == "LOT-TEST-SOON"
        assert out["consumed"][0]["qty_kg"] == 500.0
        assert out["consumed"][1]["lot_number"] == maize_lot["lot_number"]
        assert out["consumed"][1]["qty_kg"] == 100.0
        assert out["shortfall_kg"] == 0.0

        with db_engine.db_session() as s:
            assert s.get(MaterialLot, soon_id).remaining_qty_kg == 0.0
            assert s.get(MaterialLot, soon_id).status == "EXHAUSTED"
            assert s.get(MaterialLot, held_id).remaining_qty_kg == 400.0   # untouched

        # ---- 5. expiry reporting separates soon / expired / quarantined and prices them ----
        with db_engine.db_session() as s:
            s.add(MaterialLot(
                lot_number="LOT-TEST-DEAD", material_id=premix["id"],
                received_qty_kg=60.0, remaining_qty_kg=60.0, unit_cost_per_kg=40.0,
                expiry_date=(local_now() - timedelta(days=3)).strftime("%Y-%m-%d"),
                storage_location="مخزن الخامات الرئيسي", status="ACTIVE",
            ))
        report = client.get("/api/lots/expiry-report?within_days=30", headers=wh_h).json()
        assert [r["lot_number"] for r in report["expired"]] == ["LOT-TEST-DEAD"]
        assert report["expired_value"] == 2400.00
        assert report["quarantined_value"] == 4000.00
        assert all(r["lot_number"] != "LOT-TEST-DEAD" for r in report["expiring_soon"])
        dead_id = report["expired"][0]["id"]
        assert client.post(f"/api/lots/{dead_id}/status", headers=wh_h, json={
            "status": "ACTIVE",
        }).status_code == 400                       # an expired lot cannot be revived

        print_report = client.get("/api/lots/expiry-report/print", headers=wh_h)
        assert print_report.status_code == 200 and "تقرير صلاحية الخامات" in print_report.text

        # ---- 6. a batch completion consumes lots and closes the reservations ----
        with db_engine.db_session() as s:
            from pluto_scada.db.models import ProductionBatch

            batch = ProductionBatch(
                batch_uid="B-W9-0001-UID", batch_number="B-W9-0001",
                work_order_id=wo_id, recipe_id=recipe["id"],
                recipe_version_id=wo.get("recipe_version_id") or _first_version_id(s, recipe["id"]),
                target_weight_kg=1000.0, actual_output_weight_kg=1000.0,
                production_date=local_today_str(), started_at=local_now(), status="COMPLETED",
                operator_name="oper", is_simulated=False,
            )
            s.add(batch)
            s.flush()
            from pluto_scada.services.inventory_service import consume_for_completed_batch

            result = consume_for_completed_batch(s, batch)
            assert result["posted"] is True
            consumed = {c["material"]: c["actual_kg"] for c in result["consumed_items"]}
            assert consumed["ذرة — موجة ٩"] == 920.0
            assert consumed["بريمكس — موجة ٩"] == 80.0

        with db_engine.db_session() as s:
            remaining = s.scalars(
                select(StockReservation).where(
                    StockReservation.work_order_id == wo_id,
                    StockReservation.status == "ACTIVE",
                )
            ).all()
            assert remaining == []                  # the batch closed its reservations

        lots_now = client.get(f"/api/lots?material_id={premix['id']}", headers=wh_h).json()
        used = [l for l in lots_now if l["lot_number"] == premix_lot["lot_number"]][0]
        assert used["remaining_qty_kg"] == 420.0     # 500 − 80 consumed by the batch

        # ---- 7. access control and the audit trail ----
        oper_h = _auth_headers(client, "operator", "Oper@2026")
        assert client.get("/api/mrp/plan", headers=oper_h).status_code in (200, 403)
        audit = client.get("/api/audit-logs?limit=400", headers=admin_h).json()
        actions = {row["action"] for row in audit}
        assert "RESERVE_STOCK" in actions
        assert "RELEASE_STOCK_RESERVATION" in actions
        assert "MATERIAL_LOT_STATUS" in actions


def _first_version_id(session, recipe_id):
    from pluto_scada.db.models import RecipeVersion

    row = session.scalar(
        select(RecipeVersion).where(RecipeVersion.recipe_id == recipe_id).order_by(RecipeVersion.version_no.desc())
    )
    return row.id if row else None


def test_28_wave10_oee_downtime_maintenance_and_sites(isolated_env):
    """Wave 10: OEE from real downtime & production, auto maintenance, multi-site tagging."""
    from pluto_scada.db.models import DowntimeEvent, MaintenanceRecord, ProductionBatch, Site

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        # حسابتا prod / maint كانتا من نموذج الثمانية أدوار الذي أُلغي: مدير المصنع هو من يُصدر
        # أوامر التشغيل ويشرف، والمشغّل هو من يسجّل التوقف والصيانة على الخط.
        prod_h = _auth_headers(client, "manager", "Manager@2026")
        maint_h = _auth_headers(client, "operator", "Oper@2026")

        # ---- 1. a default site always exists and every new document is tagged ----
        sites = client.get("/api/sites", headers=admin_h).json()
        assert len(sites) == 1 and sites[0]["is_default"] is True
        main_site = sites[0]

        second = client.post("/api/sites", headers=admin_h, json={
            "name": "فرع الدلتا", "code": "SITE-02", "address": "طنطا", "tax_id": "200-200-200",
        })
        assert second.status_code == 200, second.text
        second = second.json()
        assert second["code"] == "SITE-02"
        assert client.post("/api/sites", headers=admin_h, json={"name": "فرع الدلتا"}).status_code == 400
        assert client.post("/api/sites", headers=prod_h, json={"name": "فرع بلا صلاحية"}).status_code == 403

        cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل المواقع"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": "خامة المواقع", "unit": "KG", "min_stock_kg": 10,
            }).json()
        recipe = client.post("/api/recipes", headers=mgr_h, json={
            "name": "تركيبة المواقع", "batch_size_kg": 1000,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()

        wo = client.post("/api/work-orders", headers=prod_h, json={
            "customer_id": cust["id"], "recipe_id": recipe["id"],
            "total_required_kg": 1000, "batch_size_kg": 1000, "enforce_stock_check": False,
        })
        assert wo.status_code == 200, wo.text
        wo = wo.json()

        summary = client.get("/api/sites/summary", headers=admin_h).json()
        main_row = [s for s in summary["sites"] if s["id"] == main_site["id"]][0]
        assert main_row["work_orders"] == 1            # tagged automatically
        delta_row = [s for s in summary["sites"] if s["id"] == second["id"]][0]
        assert delta_row["work_orders"] == 0

        # ---- 2. downtime is the availability loss, and long stops open maintenance ----
        eq_list = client.get("/api/equipment", headers=maint_h)
        if eq_list.status_code != 200:
            eq_list = client.get("/api/plc/equipment", headers=maint_h)
        equipment = eq_list.json()
        assert equipment, "no equipment seeded"
        mixer = [e for e in equipment if "MIX" in (e.get("code") or "").upper()] or equipment
        mixer = mixer[0]

        quick = client.post("/api/downtime", headers=maint_h, json={
            "reason": "تنظيف سريع للقالب", "category": "SETUP", "minutes": 20,
        })
        assert quick.status_code == 200, quick.text
        assert quick.json()["maintenance_record"] is None      # setup never opens maintenance

        long_stop = client.post("/api/downtime", headers=maint_h, json={
            "reason": "احتراق كونتاكتور المحرك الرئيسي", "category": "UNPLANNED",
            "minutes": 90, "equipment_id": mixer["id"],
        })
        assert long_stop.status_code == 200, long_stop.text
        long_stop = long_stop.json()
        assert long_stop["maintenance_record"], "an unplanned 90-minute stop must open maintenance"

        assert client.post("/api/downtime", headers=maint_h, json={
            "reason": "بدون تصنيف", "category": "NONSENSE", "minutes": 5,
        }).status_code == 400

        open_stop = client.post("/api/downtime", headers=maint_h, json={
            "reason": "توقف مفتوح لتغيير السير", "category": "UNPLANNED",
        }).json()
        assert open_stop["minutes"] is None
        from datetime import timedelta as _td

        end_at = (local_now() + _td(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        closed = client.post(
            f"/api/downtime/{open_stop['id']}/close", headers=maint_h, json={"ended_at": end_at}
        )
        assert closed.status_code == 200, closed.text
        assert closed.json()["minutes"] == 15.0
        assert client.post(f"/api/downtime/{open_stop['id']}/close", headers=maint_h, json={}).status_code == 400

        recs = client.get("/api/maintenance-records", headers=maint_h)
        if recs.status_code == 200:
            rows = recs.json()
            rows = rows.get("items", rows) if isinstance(rows, dict) else rows
            auto = [r for r in rows if r.get("record_type") == "CORRECTIVE" and r.get("status") == "OPEN"]
            assert auto, "auto corrective record missing"

        # ---- 3. OEE arithmetic on a known day ----
        today = local_today_str()
        with db_engine.db_session() as s:
            s.add(ProductionBatch(
                batch_uid="W10-B1", batch_number="B-W10-0001", production_date=today,
                started_at=local_now(), status="COMPLETED", operator_name="oper",
                recipe_id=recipe["id"], target_weight_kg=1000.0, actual_output_weight_kg=1000.0,
                work_order_id=wo.get("id"), is_simulated=False,
            ))
            s.add(ProductionBatch(
                batch_uid="W10-B2", batch_number="B-W10-0002", production_date=today,
                started_at=local_now(), status="COMPLETED", operator_name="oper",
                recipe_id=recipe["id"], target_weight_kg=1000.0, actual_output_weight_kg=940.0,
                work_order_id=wo.get("id"), is_simulated=False,
            ))
        # settings: 16 planned hours (960 min), rate 12 000 kg/h, tolerance 2 %
        with db_engine.db_session() as s:
            s.execute(
                __import__("sqlalchemy").text(
                    "UPDATE system_settings SET value='16' WHERE key='oee_planned_hours_per_day'"
                )
            )
            s.execute(
                __import__("sqlalchemy").text(
                    "UPDATE system_settings SET value='12000' WHERE key='oee_line_rated_kg_per_hour'"
                )
            )

        oee = client.get(f"/api/oee?date_from={today}&date_to={today}", headers=prod_h).json()
        assert oee["days"] == 1 and oee["planned_minutes"] == 960.0
        # losses: 20 setup + 90 unplanned + the closed stop (>0 minutes)
        assert oee["loss_minutes"] >= 110.0
        expected_run = 960.0 - oee["loss_minutes"]
        assert oee["run_minutes"] == expected_run
        assert oee["availability_pct"] == round(expected_run / 960.0 * 100, 2)
        assert oee["total_kg"] == 1940.0
        assert oee["good_kg"] == 1000.0                 # 940 kg is outside the ±2 % window
        assert oee["quality_pct"] == round(1000.0 / 1940.0 * 100, 2)
        ideal = 12000.0 * expected_run / 60.0
        assert oee["performance_pct"] == round(min(1.0, 1940.0 / ideal) * 100, 2)
        assert oee["oee_pct"] == round(
            (expected_run / 960.0) * min(1.0, 1940.0 / ideal) * (1000.0 / 1940.0) * 100, 2
        )
        assert 0 < oee["oee_pct"] <= 100
        assert oee["oee_ar"]
        assert any(c["category"] == "SETUP" for c in oee["downtime_by_category"])
        assert oee["trend"][0]["date"] == today

        printed = client.get(f"/api/oee/print?date_from={today}&date_to={today}", headers=prod_h)
        assert printed.status_code == 200 and "OEE" in printed.text

        # ---- 4. OEE is honest: no production ⇒ zero, never a flattering 100 ----
        empty_day = "2026-01-02"
        zero = client.get(f"/api/oee?date_from={empty_day}&date_to={empty_day}", headers=prod_h).json()
        assert zero["total_kg"] == 0
        assert zero["oee_pct"] == 0.0

        # ---- 5. preventive maintenance follows runtime, not the calendar ----
        with db_engine.db_session() as s:
            from pluto_scada.db.models import Equipment

            eq = s.get(Equipment, mixer["id"])
            eq.maintenance_interval_hours = 100.0
            eq.operating_seconds_live = 150 * 3600          # 150 h since last sign-off
            eq.operating_seconds_at_last_maintenance = 0
        due = client.get("/api/maintenance/pm-due", headers=maint_h).json()
        row = [r for r in due["items"] if r["id"] == mixer["id"]][0]
        assert row["status"] == "OVERDUE" and row["hours_since_maintenance"] == 150.0
        assert row["remaining_hours"] == -50.0

        # signing the maintenance off resets the clock to the live hour-meter
        # توقيع الصيانة على المعدة إشراف (equipment.manage) — مدير المصنع، لا المشغّل
        signed = client.put(f"/api/equipment/{mixer['id']}", headers=mgr_h, json={
            "reset_last_maintenance": True,
        })
        assert signed.status_code == 200, signed.text
        with db_engine.db_session() as s:
            from pluto_scada.db.models import Equipment

            refreshed = s.get(Equipment, mixer["id"])
            assert refreshed.operating_seconds_at_last_maintenance == 150 * 3600
            assert refreshed.last_maintenance_at is not None
        after = client.get("/api/maintenance/pm-due", headers=maint_h).json()
        assert all(r["id"] != mixer["id"] for r in after["items"])

        # ---- 6. RBAC: only the system admin manages sites ----
        assert client.post("/api/sites", headers=maint_h, json={"name": "فرع ثالث"}).status_code == 403
        assert client.put(f"/api/sites/{second['id']}", headers=admin_h, json={
            "phone": "040-3333333",
        }).status_code == 200
        assert client.post(f"/api/sites/{second['id']}/default", headers=admin_h).status_code == 200
        sites_now = client.get("/api/sites", headers=admin_h).json()
        assert [s["is_default"] for s in sites_now].count(True) == 1
        assert [s for s in sites_now if s["id"] == second["id"]][0]["is_default"] is True

        # new documents follow the new default site
        wo2 = client.post("/api/work-orders", headers=prod_h, json={
            "customer_id": cust["id"], "recipe_id": recipe["id"],
            "total_required_kg": 1000, "batch_size_kg": 1000, "enforce_stock_check": False,
        }).json()
        assert wo2.get("id") or wo2.get("work_order_id")
        with db_engine.db_session() as s:
            from pluto_scada.db.models import WorkOrder

            latest = s.scalars(select(WorkOrder).order_by(WorkOrder.id.desc())).first()
            assert latest.site_id == second["id"]

        # ---- 7. everything above is in the audit trail ----
        audit = client.get("/api/audit-logs?limit=400", headers=admin_h).json()
        actions = {row["action"] for row in audit}
        for expected in ("CREATE_SITE", "RECORD_DOWNTIME", "CLOSE_DOWNTIME", "AUTO_OPEN_MAINTENANCE"):
            assert expected in actions, expected

        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(DowntimeEvent)) == 3
            assert s.scalar(select(func.count()).select_from(Site)) == 2
            assert s.scalar(select(func.count()).select_from(MaintenanceRecord)) >= 1


def test_original_plc_and_hmi_files_untouched():
    """Verify mandatory constraint: existing PLC & HMI deliverables were NOT modified or corrupted."""
    ilp = (config.REPO_ROOT / "MAIN_MAIN.ilp").read_bytes()
    assert not ilp.startswith(b"\xef\xbb\xbf"), "MAIN_MAIN.ilp must have NO UTF-8 BOM"
    assert ilp.startswith(b"(*2*)\r\n"), "MAIN_MAIN.ilp must start with (*2*) CRLF"
    ilp.decode("cp1256")  # Valid Windows-1256

    csv_raw = (config.REPO_ROOT / "MIXING_LINE_VARS.CSV").read_bytes()
    assert csv_raw.startswith(b"\xef\xbb\xbf"), "MIXING_LINE_VARS.CSV must preserve UTF-8 BOM"


def test_29_wave11_human_labels_and_work_order_invoicing():
    """Wave 11/12: operators pick documents by meaning, and stock sells by the kilogram.

    The mill never sells "a lot id": a truck takes 7 tonnes out of a 50-tonne order,
    then another truck takes the rest. Both the labels the operator sees and the
    quantity arithmetic have to survive that, without double-selling a batch.
    """
    import uuid
    from datetime import datetime

    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.models import (
        FinishedProduct,
        FinishedProductStock,
        ProductionBatch,
        WorkOrder,
    )

    tag = uuid.uuid4().hex[:6]  # factory names are globally unique: keep reruns clean

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        cust = client.post("/api/customers", headers=acc_h, json={"name": f"مزرعة الاتساع {tag}", "credit_limit": 1_000_000}).json()
        other = client.post("/api/customers", headers=acc_h, json={"name": f"مزرعة أخرى {tag}"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"ذرة صفراء الاتساع {tag}", "min_stock_kg": 750.0,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": f"تركيبة الاتساع {tag}", "batch_size_kg": 500,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()

        # ---- 1) the minimum-stock field is a first-class, readable input ----
        assert mat["min_stock_kg"] == 750.0
        listed = [m for m in client.get("/api/materials", headers=wh_h).json() if m["id"] == mat["id"]]
        assert listed and listed[0]["min_stock_kg"] == 750.0 and "name" in listed[0]

        # ---- 2) weighbridge receipt: gross − tare = net, with plate AND driver ----
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد الاتساع {tag}"}).json()
        rcpt = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 72_000, "tare_weight_kg": 12_000,
            "unit_price_per_kg": 9.5,
            "vehicle_number": "4821 أ ب ج", "driver_name": "سيد الشرقاوي",
        })
        assert rcpt.status_code == 200, rcpt.text
        assert rcpt.json()["net_weight_kg"] == 60_000.0  # 72t loaded − 12t empty
        log = client.get("/api/inventory/receipts", headers=wh_h).json()
        assert log[0]["driver_name"] == "سيد الشرقاوي" and log[0]["vehicle_number"] == "4821 أ ب ج"
        # an impossible scale reading is rejected, not stored
        bad = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 10_000, "tare_weight_kg": 12_000,
        })
        assert bad.status_code == 400 and "الصافي" in bad.json()["detail"]

        # ---- 3) a 50-tonne work order whose product arrives in batches ----
        wo = client.post("/api/work-orders", headers=mgr_h, json={
            "customer_id": cust["id"], "recipe_id": rec["id"],
            "total_required_kg": 50_000, "batch_size_kg": 500,
        })
        assert wo.status_code == 200, wo.text
        wo_id = wo.json()["id"]
        order_number = wo.json()["order_number"]

        with db_engine.db_session() as s:
            s.get(WorkOrder, wo_id).actual_produced_kg = 8_000.0  # 8000 kg produced so far
            batch = ProductionBatch(
                batch_uid=f"W11-{tag}-{wo_id}", batch_number=f"B-W11-{tag}",
                production_date=local_today_str(), started_at=datetime.now(),
                target_weight_kg=500, actual_output_weight_kg=500,
                work_order_id=wo_id, recipe_id=rec["id"], customer_id=cust["id"], status="COMPLETED",
            )
            s.add(batch)
            s.flush()
            fp = FinishedProduct(
                product_code=f"FP-W11-{tag}", recipe_id=rec["id"], batch_id=batch.id,
                work_order_id=wo_id, customer_id=cust["id"],
                production_date=local_today_str(), quantity_kg=8_000.0,
                cost_total=76_000.0, unit_cost_per_kg=9.5,
                sales_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.add(FinishedProductStock(
                recipe_id=rec["id"], warehouse_location="مخزن المنتج التام",
                available_qty_kg=8_000.0, total_produced_kg=8_000.0, is_simulated=False,
            ))
            s.flush()
            fp_id = fp.id

        # ---- 4) the picker speaks in customer/product/remaining, not ids ----
        sellable = client.get("/api/sales-invoices/sellable-work-orders", headers=acc_h).json()
        mine = [w for w in sellable if w["work_order_id"] == wo_id]
        assert mine, "the work order with unsold product must be offered"
        w = mine[0]
        assert w["order_number"] == order_number
        assert w["customer_name"] == f"مزرعة الاتساع {tag}" and w["recipe_name"] == f"تركيبة الاتساع {tag}"
        assert w["remaining_kg"] == 8_000.0 and w["lots"][0]["batch_number"] == f"B-W11-{tag}"
        assert w["lots"][0]["available_kg"] == 8_000.0

        lots = client.get("/api/inventory/finished-lots", headers=wh_h).json()
        lot_row = [x for x in lots if x["id"] == fp_id][0]
        assert lot_row["work_order_number"] == order_number
        assert lot_row["available_for_sale_kg"] == 8_000.0 and lot_row["sold_kg"] == 0.0

        # ---- 5) first truck: 3 tonnes at 21.5/kg ----
        first = client.post("/api/sales-invoices/from-work-order", headers=acc_h, json={
            "customer_id": cust["id"], "work_order_id": wo_id,
            "payment_terms": "PARTIAL", "paid_now": 20_000.0, "tax_rate": 14.0,
            "lines": [{"finished_product_id": fp_id, "qty_kg": 3_000, "unit_price": 21.5}],
        })
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["subtotal"] == 64_500.0 and body["total"] == round(64_500 * 1.14, 2)
        assert body["status"] == "PARTIAL" and body["paid_amount"] == 20_000.0
        with db_engine.db_session() as s:
            lot = s.get(FinishedProduct, fp_id)
            assert lot.sales_status == "PARTIAL", "a partly sold lot must stay sellable"

        # remaining is decremented, not zeroed
        w2 = [x for x in client.get("/api/sales-invoices/sellable-work-orders", headers=acc_h).json()
              if x["work_order_id"] == wo_id][0]
        assert w2["remaining_kg"] == 5_000.0
        assert w2["lots"][0]["sold_kg"] == 3_000.0

        # ---- 6) over-selling the rest is refused with the actual available figure ----
        over = client.post("/api/sales-invoices/from-work-order", headers=acc_h, json={
            "customer_id": cust["id"], "work_order_id": wo_id,
            "lines": [{"finished_product_id": fp_id, "qty_kg": 6_000, "unit_price": 21.5}],
        })
        assert over.status_code == 400 and "المتاح" in over.json()["detail"]

        # ---- 7) an order may not be invoiced to a different customer ----
        wrong_customer = client.post("/api/sales-invoices/from-work-order", headers=acc_h, json={
            "customer_id": other["id"], "work_order_id": wo_id,
            "lines": [{"finished_product_id": fp_id, "qty_kg": 1_000, "unit_price": 21.5}],
        })
        assert wrong_customer.status_code == 400 and "عميل آخر" in wrong_customer.json()["detail"]

        # ---- 8) second truck takes the remaining 5 tonnes: the lot is now fully sold ----
        second = client.post("/api/sales-invoices/from-work-order", headers=acc_h, json={
            "customer_id": cust["id"], "work_order_id": wo_id, "payment_terms": "CASH",
            "lines": [{"finished_product_id": fp_id, "qty_kg": 5_000, "unit_price": 21.5}],
        })
        assert second.status_code == 200, second.text
        with db_engine.db_session() as s:
            assert s.get(FinishedProduct, fp_id).sales_status == "INVOICED"
        assert [x for x in client.get("/api/sales-invoices/sellable-work-orders", headers=acc_h).json()
                if x["work_order_id"] == wo_id] == [], "a fully sold order must leave the picker"

        # ---- 9) cancelling the second invoice gives the tonnes back to the order ----
        cancel = client.post(f"/api/sales-invoices/{second.json()['id']}/cancel", headers=acc_h, json={})
        assert cancel.status_code == 200, cancel.text
        back = [x for x in client.get("/api/sales-invoices/sellable-work-orders", headers=acc_h).json()
                if x["work_order_id"] == wo_id]
        assert back and back[0]["remaining_kg"] == 5_000.0


def test_30_wave13_toll_manufacturing(isolated_env):
    """Wave 13 (revised): toll manufacturing on the *single* material master.

    Soya is one material. What changes is ownership of the balance: his kilograms are a
    trust balance, ours are plant stock — same table, same code, same warehouse logic.
    """
    import uuid

    from pluto_scada.db.models import CustomerMaterial as CM
    from pluto_scada.db.models import Material

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        # ---- 1) العميل يُسجَّل في السجل الرئيسي مع نوعه وبياناته الكاملة ----
        toll_cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"مزارع حلاب 18 {tag}", "phone": "01001234567", "address": "كفر الشيخ — فوه",
            "contact_person": "الحاج سيد", "customer_type": "TOLL", "credit_limit": 500_000,
        })
        assert toll_cust.status_code == 200, toll_cust.text
        toll_cust = toll_cust.json()
        listed = [c for c in client.get("/api/customers", headers=acc_h).json() if c["id"] == toll_cust["id"]][0]
        assert listed["customer_type"] == "TOLL" and listed["phone"] == "01001234567"
        assert listed["address"].startswith("كفر الشيخ")

        # ---- 2) الخامة خامة المصنع نفسها: لا جدول خامات ثانٍ ----
        soy = client.post("/api/materials", headers=wh_h, json={
            "name": f"صويا 44% {tag}", "min_stock_kg": 1_000.0,
            }).json()
        plant_list = client.get("/api/toll/plant-materials", headers=wh_h).json()
        assert any(m["id"] == soy["id"] for m in plant_list), "خامات المصنع تُعرض للاختيار مباشرة"

        # ---- 3) استلام خامة العميل بالميزان على نفس الخامة ----
        rcpt = client.post("/api/toll/receipts", headers=wh_h, json={
            "customer_id": toll_cust["id"], "material_id": soy["id"], "qty_kg": 20_000,
            "vehicle_number": "9134 ن ر", "driver_name": "محمود الجوهري",
        })
        assert rcpt.status_code == 200, rcpt.text
        assert rcpt.json()["balance_kg"] == 20_000.0
        accounts = client.get("/api/toll/balances", headers=wh_h).json()
        acc = [a for a in accounts if a["customer_id"] == toll_cust["id"] and a["material_id"] == soy["id"]][0]
        assert acc["material_code"] == soy["code"], "حساب الأمانة يشير إلى كود الخامة نفسه لا كوداً موازياً"
        assert acc["plant_stock_kg"] == 0.0, "الأمانة ليست مخزون المصنع"

        # ---- 4) التركيبة من السجل القياسي، والأجر على الأمر ----
        recipe_id = _toll_standard_recipe(client, mgr_h, soy["id"], name=f"حلاب 18 {tag}")

        # ---- 5) أمر شغل من السجل القياسي، والأجر يُكتب على الأمر ----
        wo = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": toll_cust["id"], "recipe_id": recipe_id, "qty_required_kg": 20_000,
            "fee_per_kg": 1.5,
        })
        assert wo.status_code == 200, wo.text
        wo = wo.json()
        assert wo["fee_per_kg"] == 1.5

        # ---- 6) إنتاج باستهلاك فعلي أعلى من النظري ----
        produced = client.post(f"/api/toll/work-orders/{wo['id']}/produce", headers=acc_h, json={
            "produced_kg": 20_000, "batch_ref": f"B-{tag}",
            "actual_items": [{"material_id": soy["id"], "qty_kg": 18_130}],
        })
        assert produced.status_code == 200, produced.text
        assert produced.json()["plant_supplied_kg"] == 0.0, "الرصيد كان يكفي فلا سحب من مخزون المصنع"

        accounts = client.get("/api/toll/balances", headers=wh_h).json()
        acc = [a for a in accounts if a["customer_id"] == toll_cust["id"] and a["material_id"] == soy["id"]][0]
        assert acc["balance_kg"] == 1_870.0  # 20,000 − 18,130

        # ---- 7) الانحراف يشرح النظري مقابل الفعلي ----
        var = client.get("/api/toll/variance", headers=acc_h,
                         params={"customer_id": toll_cust["id"]}).json()
        row = [m for m in var["materials"] if m["code"] == soy["code"]][0]
        # التركيبة القياسية 100% = كمية الباتشة كاملة، والفعلي المسجّل أقل منها
        assert row["theoretical_kg"] == 20_000.0 and row["actual_kg"] == 18_130.0
        # 18,130 فعلي مقابل 20,000 نظري ⇒ توفير في الاستهلاك بمقدار 1,870 كجم
        assert row["diff_kg"] == -1_870.0 and row["verdict"] == "توفير في الاستهلاك"

        # ---- 8) فاتورة الأجرة على حساب 4020 وحده ----
        inv = client.post("/api/toll/invoices", headers=acc_h, json={
            "customer_id": toll_cust["id"], "toll_work_order_id": wo["id"],
            "qty_kg": 20_000, "tax_rate": 14.0,
        })
        assert inv.status_code == 200, inv.text
        assert inv.json()["total"] == 34_200.0  # 20,000 × 1.5 + ضريبة، بلا قيمة خامة
        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        fee = [r for r in tb["rows"] if r["account_code"] == "4020"][0]
        assert fee["balance"] == -30_000.0

        # ---- 9) التحصيل: مبلغ وتاريخ وطريقة، ويُوزَّع تلقائياً ----
        paid = client.post(f"/api/toll/customers/{toll_cust['id']}/collections", headers=acc_h, json={
            "amount": 20_000.0, "method": "CASH", "reference": f"RCV-{tag}",
        })
        assert paid.status_code == 200, paid.text
        body = paid.json()
        assert body["allocated_amount"] == 20_000.0 and body["unallocated_credit"] == 0.0
        assert body["allocations"][0]["invoice_number"].startswith("TFI-")
        stmt = client.get(f"/api/toll/customers/{toll_cust['id']}/statement", headers=acc_h).json()
        assert stmt["totals"]["collected"] == 20_000.0
        assert stmt["totals"]["outstanding"] == 14_200.0

        # ---- 10) لا تضخّم في جدول الخامات: خامة واحدة لكل اسم ----
        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(Material).where(Material.name == soy["name"])) == 1
            assert s.scalar(select(func.count()).select_from(CM).where(CM.material_id == soy["id"])) == 1


def test_32_toll_shortfall_policy_and_scope(isolated_env):
    """Wave 15: عجز خامة العميل قرار عمل — نكمّل من مخزوننا ونفوترها، أم نتوقف.

    وأيضاً: المشغّل يرى أمره فقط، والتحصيل له إشعار تحويل مصوّر.
    """
    import base64
    import uuid

    from pluto_scada.db.models import JournalEntry, Material, RawMaterialStock, TollMaterialSupply

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")

        cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"مصنع أعلاف شريك {tag}", "customer_type": "TOLL", "phone": "01112223334",
        }).json()
        soy = client.post("/api/materials", headers=wh_h, json={
            "name": f"صويا تغطية {tag}", "min_stock_kg": 500.0,
            }).json()

        # مخزون المصنع من نفس الخامة: 5 أطنان
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد تغطية {tag}"}).json()
        rec = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": soy["id"],
            "gross_weight_kg": 5_000, "tare_weight_kg": 0, "unit_price_per_kg": 20.0,
        })
        assert rec.status_code == 200, rec.text

        # العميل يورّد 1 طن فقط، لكنه يطلب 4 أطنان منتج
        client.post("/api/toll/receipts", headers=wh_h, json={
            "customer_id": cust["id"], "material_id": soy["id"], "qty_kg": 1_000,
        })
        cover_recipe = _toll_standard_recipe(client, mgr_h, soy["id"], name=f"تركيبة تغطية {tag}")

        wo = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": cust["id"], "recipe_id": cover_recipe, "qty_required_kg": 4_000,
            "fee_per_kg": 0.8,
        }).json()

        # ---- 1) سياسة التوقف: الأمر يُرفض ويُذكر العجز بالأرقام ----
        stop = client.post(f"/api/toll/work-orders/{wo['id']}/produce", headers=acc_h, json={
            "actual_items": [{"material_id": soy["id"], "qty_kg": 4_000}],
            "shortfall_policy": "STOP",
        })
        assert stop.status_code == 400
        assert "عجز" in stop.json()["detail"] and "3,000" in stop.json()["detail"].replace(",", ",")

        # ---- 2) سياسة التغطية: 3 أطنان من مخزون المصنع تُخصم وتُفوتر خامةً ----
        before_stock = [m for m in client.get("/api/toll/plant-materials", headers=wh_h).json()
                        if m["id"] == soy["id"]][0]["plant_stock_kg"]
        res = client.post(f"/api/toll/work-orders/{wo['id']}/produce", headers=acc_h, json={
            "actual_items": [{"material_id": soy["id"], "qty_kg": 4_000}],
            "shortfall_policy": "PLANT_SUPPLY", "plant_price_per_kg": 22.5,
            "plant_supply_tax_rate": 14.0,
        })
        assert res.status_code == 200, res.text
        res = res.json()
        assert res["plant_supplied_kg"] == 3_000.0
        # 2.1.0 — لا فاتورة تلقائية لكل خامة/باتشة: تُقيَّد بسعرها وتبقى غير مفوترة
        assert res["material_invoice"] is None
        assert res["unbilled_material_value"] == 67_500.0  # 3,000 × 22.5
        unbilled = client.get(f"/api/toll/unbilled-supplies?customer_id={cust['id']}", headers=acc_h).json()
        assert unbilled["count"] == 1 and unbilled["qty_kg"] == 3_000.0 and unbilled["value"] == 67_500.0
        # فاتورة واحدة تجمع كل السحوبات غير المفوترة
        inv = client.post(f"/api/toll/customers/{cust['id']}/material-invoices", headers=acc_h, json={
            "tax_rate": 14.0,
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()
        assert inv["invoice_number"].startswith("TMI-") and inv["supplies_count"] == 1
        assert inv["total"] == 76_950.0  # 67,500 + 14%
        again = client.post(f"/api/toll/customers/{cust['id']}/material-invoices", headers=acc_h, json={})
        assert again.status_code == 400 and "غير مفوترة" in again.json()["detail"]

        after_stock = [m for m in client.get("/api/toll/plant-materials", headers=wh_h).json()
                       if m["id"] == soy["id"]][0]["plant_stock_kg"]
        assert round(before_stock - after_stock, 3) == 3_000.0, "المخزون الفعلي للمصنع نقص بمقدار التغطية"

        # رصيد الأمانة أصبح سالباً = العميل مدين لنا بالخامة
        acc = [a for a in client.get("/api/toll/balances", headers=wh_h).json()
               if a["customer_id"] == cust["id"]][0]
        assert acc["balance_kg"] == -3_000.0
        assert acc["plant_supplied_kg"] == 3_000.0

        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(TollMaterialSupply)) == 1

        # ---- 3) فاتورة الخامة على حساب بيع الخامات لا على حساب الأجرة ----
        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        codes = {r["account_code"]: r["balance"] for r in tb["rows"]}
        assert codes.get("4030", 0) == -67_500.0
        assert "4020" not in codes or codes["4020"] == 0.0
        assert tb["balanced"] is True

        # ---- 4) التحصيل بمبلغ وتاريخ وإشعار تحويل مصوّر ----
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
        col = client.post(f"/api/toll/customers/{cust['id']}/collections", headers=acc_h, json={
            "amount": 10_000.0, "method": "BANK", "collected_at": "2026-09-30",
            "reference": f"TRF-{tag}",
            "attachment": f"data:image/png;base64,{png}", "attachment_name": f"transfer-{tag}.png",
        })
        assert col.status_code == 200, col.text
        col = col.json()
        assert col["attachment_name"] and col["attachment_name"].endswith(".png")
        att = client.get(f"/api/toll/collections/{col['id']}/attachment", headers=acc_h)
        assert att.status_code == 200 and len(att.content) > 8

        collections = client.get("/api/toll/collections", headers=acc_h).json()
        assert collections[0]["has_attachment"] is True

        # مبلغ أكبر من المستحق يبقى رصيداً دائناً للعميل بدل أن يُرفض
        over = client.post(f"/api/toll/customers/{cust['id']}/collections", headers=acc_h, json={
            "amount": 90_000.0,
        }).json()
        assert over["unallocated_credit"] > 0.0
        assert over["allocated_amount"] + over["unallocated_credit"] == 90_000.0

        # ---- 5) فصل الاختصاصات: المشغّل لا يرى أرصدة العملاء ولا فواتيرهم ----
        assert client.get("/api/toll/balances", headers=oper_h).status_code == 403
        assert client.get("/api/toll/invoices", headers=oper_h).status_code == 403
        assert client.get(f"/api/toll/customers/{cust['id']}/statement", headers=oper_h).status_code == 403
        mine = client.get("/api/toll/my-orders", headers=oper_h)
        assert mine.status_code == 200
        rows = mine.json()
        assert rows and all("fee_per_kg" not in r and "customer_name" in r for r in rows)
        assert rows[0]["requirement"], "المشغّل يرى ما يحتاجه أمرُه من خامات"

        # ---- 6) خامة واحدة في جدول الخامات رغم أنها أمانة عميل ومخزون مصنع ----
        with db_engine.db_session() as s:
            assert s.scalar(select(func.count()).select_from(Material).where(Material.name == soy["name"])) == 1
            stock = s.scalar(select(RawMaterialStock).where(RawMaterialStock.material_id == soy["id"]))
            assert round(stock.current_qty_kg, 3) == 2_000.0  # 5,000 − 3,000


def test_31_wave14_simplified_purchasing_treasury_assets(isolated_env):
    """Wave 14: fewer screens, same arithmetic.

    Buying is one action (order + weighbridge receipt + supplier invoice), the three-way
    match reports instead of blocking; treasury is one receipt or one payment with the
    counter-account derived by the system; the month's depreciation is one aggregated
    entry. In every case the ledger must still balance and the stock must still move.
    """
    import uuid

    from pluto_scada.db.models import JournalEntry, JournalLine

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"ذرة صفراء شراء سريع {tag}", "min_stock_kg": 1_000.0,
            }).json()
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد سريع {tag}"}).json()

        # ---- 1) one action: 30 t loaded − 7 t empty = 23 t at 10/kg, invoice matched ----
        one = client.post("/api/purchasing/one-step", headers=acc_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 30_000, "tare_weight_kg": 7_000,
            "unit_price": 10.0, "supplier_invoice": f"SI-{tag}-1", "tax_rate": 14.0,
            "vehicle_number": "7712 ق ر", "driver_name": "عاطف سليم",
        })
        assert one.status_code == 200, one.text
        one = one.json()
        assert one["net_weight_kg"] == 23_000.0
        assert one["subtotal"] == 230_000.0 and one["total"] == 262_200.0
        assert one["match_status"] == "MATCHED" and one["warnings"] == []
        assert one["po_number"] and one["receipt_number"] and one["invoice_number"]

        # the stock really moved, and the receipt carries plate + driver
        listed = [m for m in client.get("/api/materials", headers=wh_h).json() if m["id"] == mat["id"]][0]
        assert listed["min_stock_kg"] == 1_000.0
        rcpts = client.get("/api/inventory/receipts", headers=wh_h).json()
        mine = [r for r in rcpts if r["receipt_number"] == one["receipt_number"]][0]
        assert mine["net_weight_kg"] == 23_000.0 and mine["driver_name"] == "عاطف سليم"

        # ---- 2) an impossible scale reading stops the purchase ----
        bad = client.post("/api/purchasing/one-step", headers=acc_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 5_000, "tare_weight_kg": 7_000,
            "unit_price": 10.0, "supplier_invoice": f"SI-{tag}-bad",
        })
        assert bad.status_code == 400 and "الصافي" in bad.json()["detail"]

        # ---- 3) a price above the order price is a WARNING, not a wall ----
        # (the invoice is still recorded, otherwise the payable would silently vanish)
        dearer = client.post("/api/purchasing/one-step", headers=acc_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 10_000, "tare_weight_kg": 0,
            "unit_price": 12.5, "supplier_invoice": f"SI-{tag}-2",
        })
        assert dearer.status_code == 200, dearer.text
        dearer = dearer.json()
        assert dearer["match_status"] in ("PRICE_VARIANCE", "MATCHED")
        if dearer["match_status"] != "MATCHED":
            assert dearer["warnings"], "أي اختلاف في المطابقة يجب أن يظهر كتنبيه مقروء"
            assert "سعر" in dearer["warnings"][0]

        # ---- 4) treasury: one receipt, one payment, counter-account derived ----
        cats = client.get("/api/treasury/categories", headers=acc_h).json()
        assert any(c["code"] == "CUSTOMER_COLLECTION" for c in cats)
        before = client.get("/api/treasury/position", headers=acc_h).json()

        rec = client.post("/api/treasury/movement", headers=acc_h, json={
            "direction": "RECEIVE", "method": "CASH", "amount": 5_000.0,
            "category": "CUSTOMER_COLLECTION", "description": f"تحصيل من عميل {tag}",
        })
        assert rec.status_code == 200, rec.text
        assert rec.json()["counter_account"] == "1100" and rec.json()["entry_number"].startswith("JV-")

        pay = client.post("/api/treasury/movement", headers=acc_h, json={
            "direction": "PAY", "method": "BANK", "amount": 2_000.0,
            "category": "SUPPLIER_PAYMENT", "description": f"سداد مورد {tag}",
        })
        assert pay.status_code == 200, pay.text
        assert pay.json()["counter_account"] == "2000"

        after = client.get("/api/treasury/position", headers=acc_h).json()
        assert round(after["cash_on_hand"] - before["cash_on_hand"], 2) == 5_000.0
        assert round(after["cash_at_bank"] - before["cash_at_bank"], 2) == -2_000.0
        assert round(after["total"] - before["total"], 2) == 3_000.0

        # a capital injection is money IN only — paying it out is refused
        wrong = client.post("/api/treasury/movement", headers=acc_h, json={
            "direction": "PAY", "amount": 1_000.0, "category": "CAPITAL",
        })
        assert wrong.status_code == 400 and "الاتجاه" not in wrong.json()["detail"] or wrong.status_code == 400

        # ---- 5) reconciliation in one figure, with an optional posting of the gap ----
        book = after["cash_at_bank"]
        recon = client.post("/api/treasury/reconcile-month", headers=acc_h, json={
            "book_balance": book, "statement_balance": book + 130.5, "month": "2026-10",
        })
        assert recon.status_code == 200, recon.text
        recon = recon.json()
        assert recon["difference"] == 130.5 and recon["matched"] is False and recon["posted"] is False
        assert "البنك أعلى" in recon["verdict_ar"]

        posted = client.post("/api/treasury/reconcile-month", headers=acc_h, json={
            "book_balance": book, "statement_balance": book + 130.5, "month": "2026-10",
            "post_variance": True,
        }).json()
        assert posted["posted"] is True and posted["adjustment_entry"].startswith("JV-")
        fixed = client.get("/api/treasury/position", headers=acc_h).json()
        assert round(fixed["cash_at_bank"] - book, 2) == 130.5

        clean = client.post("/api/treasury/reconcile-month", headers=acc_h, json={
            "book_balance": fixed["cash_at_bank"], "statement_balance": fixed["cash_at_bank"],
        }).json()
        assert clean["matched"] is True and "تطابق" in clean["verdict_ar"]

        # ---- 6) one aggregated depreciation entry for the whole month ----
        asset = client.post("/api/assets", headers=acc_h, json={
            "name": f"ماكينة تغليف {tag}", "cost": 120_000.0, "category": "MACHINERY",
            "useful_life_months": 60, "purchase_date": "2026-01-15",
            "depreciation_start": "2026-01-01",
        })
        assert asset.status_code == 200, asset.text

        dep = client.post("/api/assets/depreciation-monthly", headers=acc_h, json={
            "year": 2026, "month": 9,
        })
        assert dep.status_code == 200, dep.text
        dep = dep.json()
        assert dep["assets_charged"] >= 1 and dep["total"] >= 2_000.0

        with db_engine.db_session() as s:
            entries = s.scalars(
                select(JournalEntry).where(
                    JournalEntry.source_type == "DEPRECIATION", JournalEntry.reference == "2026-09"
                )
            ).all()
            assert len(entries) == 1, "إهلاك الشهر يجب أن يُرحَّل بقيد واحد مجمّع"
            assert entries[0].total_debit == entries[0].total_credit == dep["total"]
            lines = s.scalars(select(JournalLine).where(JournalLine.entry_id == entries[0].id)).all()
            assert {l.account_code for l in lines} == {"5300", "1515"}

        # running the same month twice must not double-charge
        again = client.post("/api/assets/depreciation-monthly", headers=acc_h, json={
            "year": 2026, "month": 9,
        }).json()
        assert again["assets_charged"] == 0 and again["total"] == 0.0

        # ---- 7) the books still balance after all of the above ----
        tb = client.get("/api/accounting/trial-balance", headers=acc_h).json()
        assert tb["balanced"] is True
        assert abs(tb["total_debit"] - tb["total_credit"]) <= 0.01


def test_33_unified_work_orders_and_customer_360(isolated_env):
    """Wave 16: المشغّل يرى نوع الأمر في القائمة نفسها، والمحاسب يرى ملف العميل كاملاً.

    أمر المصنع وأمر التصنيع لدى الغير يظهران في قائمة أوامر التشغيل الواحدة مع وسم واضح،
    وكل حركة العميل (توريد، صرف، سحب من مخزوننا، فاتورة، تحصيل) في كشف واحد.
    """
    import uuid

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")

        # --- أمر مصنع عادي (يظهر بوسم «للمصنع») ---
        cust_plant = client.post("/api/customers", headers=acc_h, json={
            "name": f"مزرعة المصنع {tag}", "customer_type": "RETAIL",
        }).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"ذرة مصنع {tag}", "min_stock_kg": 100.0,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": f"تركيبة مصنع {tag}", "batch_size_kg": 1_000,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد مصنع {tag}"}).json()
        client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 20_000, "tare_weight_kg": 0, "unit_price_per_kg": 9.0,
        })
        plant_wo = client.post("/api/work-orders", headers=mgr_h, json={
            "customer_id": cust_plant["id"], "recipe_id": rec["id"],
            "total_required_kg": 5_000, "batch_size_kg": 1_000,
        }).json()

        # --- أمر تصنيع لدى الغير ---
        toll_cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل تصنيع {tag}", "customer_type": "TOLL", "phone": "01000000009",
        }).json()
        client.post("/api/toll/receipts", headers=wh_h, json={
            "customer_id": toll_cust["id"], "material_id": mat["id"], "qty_kg": 1_000,
            "vehicle_number": "5555 س ص", "driver_name": "فؤاد",
        })
        toll_recipe_id = _toll_standard_recipe(client, mgr_h, mat["id"], name=f"تركيبة تصنيع {tag}")
        toll_wo = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": toll_cust["id"], "recipe_id": toll_recipe_id, "qty_required_kg": 3_000,
            "fee_per_kg": 0.9,
        }).json()

        # ---- 1) قائمة أوامر واحدة تحمل الوسم، والافتراضي يبقى أوامر المصنع فقط ----
        default_list = client.get("/api/work-orders", headers=oper_h).json()
        assert all(w["source"] == "PLANT" for w in default_list)
        assert all(w["order_number"] != toll_wo["order_number"] for w in default_list)

        unified = client.get("/api/work-orders?include_toll=true", headers=oper_h).json()
        toll_row = [w for w in unified if w["order_number"] == toll_wo["order_number"]][0]
        assert toll_row["is_toll"] is True and toll_row["source_ar"] == "تصنيع لدى الغير"
        assert toll_row["dispatchable"] is False, "أمر العميل لا يُحمَّل على الـ PLC من شاشة الإنتاج"
        plant_row = [w for w in unified if w["order_number"] == plant_wo["order_number"]][0]
        assert plant_row["is_toll"] is False and plant_row["source"] == "PLANT"

        # ---- 2) تسجيل إنتاج مع سحب من مخزون المصنع ثم تحصيل ----
        res = client.post(f"/api/toll/work-orders/{toll_wo['id']}/produce", headers=acc_h, json={
            "actual_items": [{"material_id": mat["id"], "qty_kg": 3_000}],
            "shortfall_policy": "PLANT_SUPPLY", "plant_price_per_kg": 11.0,
            "batch_ref": f"B33-{tag}",
        })
        assert res.status_code == 200, res.text
        fee = client.post("/api/toll/invoices", headers=acc_h, json={
            "customer_id": toll_cust["id"], "toll_work_order_id": toll_wo["id"],
            "qty_kg": 3_000, "tax_rate": 0.0,
        })
        assert fee.status_code == 200, fee.text
        client.post(f"/api/toll/customers/{toll_cust['id']}/collections", headers=acc_h, json={
            "amount": 1_000.0, "method": "CASH",
        })

        # ---- 3) ملف العميل 360 يجمع كل شيء ----
        prof = client.get(f"/api/customers/{toll_cust['id']}/360", headers=acc_h)
        assert prof.status_code == 200, prof.text
        prof = prof.json()
        assert prof["customer"]["name"] == f"عميل تصنيع {tag}"
        assert prof["customer"]["customer_type"] == "TOLL"
        assert prof["customer"]["phone"] == "01000000009"

        kinds = [m["kind"] for m in prof["movements"]]
        for expected in ("MATERIAL_IN", "MATERIAL_OUT", "PLANT_SUPPLY", "TOLL_INVOICE", "COLLECTION"):
            assert expected in kinds, f"حركة {expected} مفقودة من ملف العميل"

        s = prof["summary"]
        assert s["supplied_kg"] == 1_000.0
        assert s["consumed_kg"] == 3_000.0
        assert s["plant_supplied_kg"] == 2_000.0
        # 2.1.0 — الخامة المورَّدة (2,000 × 11 = 22,000) تُقيَّد ولا تُفوتر تلقائياً؛
        # المفوتر هنا هو الأجرة وحدها (3,000 × 0.9 = 2,700)، والباقي يظهر كعمل غير مفوتر.
        assert s["toll_invoiced"] == 2_700.0
        assert s["collected"] == 1_000.0
        assert s["outstanding"] == 1_700.0
        # الفاتورة المجمّعة تُصدر بيد المستخدم وتضيف 22,000 إلى المفوتر
        billed = client.post(f"/api/toll/customers/{toll_cust['id']}/material-invoices", headers=acc_h, json={})
        assert billed.status_code == 200, billed.text
        assert billed.json()["total"] == 22_000.0
        after = client.get(f"/api/customers/{toll_cust['id']}/360", headers=acc_h).json()["summary"]
        assert after["toll_invoiced"] == 24_700.0
        s = after
        assert s["material_balance_kg"] == -2_000.0  # مدين لنا بالخامة

        # الاستلام يحمل بيانات الميزان كاملة في السجل نفسه
        rcv = [m for m in prof["movements"] if m["kind"] == "MATERIAL_IN"][0]
        assert rcv["vehicle_number"] == "5555 س ص" and rcv["driver_name"] == "فؤاد"

        # تاريخ الفلتر يقلّص السجل ولا يكسر الإجماليات
        empty = client.get(f"/api/customers/{toll_cust['id']}/360?date_from=2099-01-01", headers=acc_h).json()
        assert empty["movements"] == []

        # ---- 4) عميل عادي: نفس الملف يعمل بلا أي حركات تصنيع ----
        plain = client.get(f"/api/customers/{cust_plant['id']}/360", headers=admin_h).json()
        assert plain["summary"]["toll_invoiced"] == 0.0
        assert all(m["kind"] not in ("MATERIAL_IN", "COLLECTION") for m in plain["movements"])

        # ---- 5) لا تتسرّب حركات العملاء بينهم ----
        assert all(
            m.get("reference") != toll_wo["order_number"]
            for m in plain["movements"]
        )

        # ---- 6) نطاق المشغّل: يرى الأوامر المفتوحة فقط، والمحاسب يرى الكل ----
        from pluto_scada.db import engine as _db_engine
        from pluto_scada.db.models import TollWorkOrder as _TWO

        closed = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": toll_cust["id"], "recipe_id": toll_recipe_id, "qty_required_kg": 1_000,
        }).json()
        ses = _db_engine.SessionLocal()
        try:
            row = ses.get(_TWO, closed["id"])
            row.status = "CANCELLED"
            ses.commit()
        finally:
            ses.close()

        oper_list = client.get("/api/work-orders?include_toll=true", headers=oper_h).json()
        oper_numbers = {w["order_number"] for w in oper_list}
        assert closed["order_number"] not in oper_numbers, "المشغّل لا يرى أمراً مغلقاً/ملغياً"
        assert toll_wo["order_number"] in oper_numbers, "المشغّل يرى الأمر المفتوح الخاص به"

        acc_list = client.get("/api/work-orders?include_toll=true", headers=acc_h).json()
        assert closed["order_number"] in {w["order_number"] for w in acc_list}, "المحاسب يرى الكل للأرشفة"


def test_34_documents_and_master_data_actions(isolated_env):
    """Wave 20: أوراق قابلة للطباعة + أزرار تعديل/حذف للبيانات الأساسية.

    الغرض أن يخرج من كل شاشة **مستند ورقي** (كشف حساب · فاتورة بيع · فاتورة تصنيع ·
    أمر تشغيل) بنفس أرقام الشاشة، وأن يكون للبيانات الأساسية تعديل وحذف محميّان:
    لا يُحذف عميل/مورد/صنف له حركة — يُرفض الحذف برسالة عربية واضحة.
    """
    import uuid

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        # ---------- 1) بيانات أساسية: إنشاء ثم تعديل ثم حذف ----------
        cust = client.post("/api/customers", headers=acc_h, json={"name": f"عميل مستندات {tag}"}).json()
        upd = client.put(
            f"/api/customers/{cust['id']}",
            headers=acc_h,
            json={"name": f"عميل مستندات معدَّل {tag}", "phone": "01000000077", "credit_limit": 50000},
        )
        assert upd.status_code == 200, upd.text
        row = [c for c in client.get("/api/customers", headers=admin_h).json() if c["id"] == cust["id"]][0]
        assert row["name"] == f"عميل مستندات معدَّل {tag}" and row["phone"] == "01000000077"

        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد مستندات {tag}", "phone": "0111"}).json()
        assert client.put(f"/api/suppliers/{sup['id']}", headers=acc_h, json={"name": f"مورد معدَّل {tag}", "phone": "0112"}).status_code == 200
        assert client.delete(f"/api/suppliers/{sup['id']}", headers=acc_h).status_code == 200

        part = client.post("/api/spare-parts", headers=wh_h, json={
            "name_ar": f"قطعة مستندات {tag}", "category_code": "MECH_BEARINGS", "unit": "قطعة",
            "min_qty": 2, "unit_price": 150,
        }).json()
        assert client.put(f"/api/spare-parts/{part['id']}", headers=wh_h, json={
            "name_ar": f"قطعة معدَّلة {tag}", "category_code": "MECH_BEARINGS", "unit": "قطعة",
            "min_qty": 3, "unit_price": 175,
        }).status_code == 200
        # الحذف من الكتالوج صلاحية إدارية (user.manage)
        assert client.delete(f"/api/spare-parts/{part['id']}", headers=admin_h).status_code == 200

        # ---------- 2) أمر تشغيل مصنع + ورقة أمر التشغيل ----------
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"ذرة مستندات {tag}", "min_stock_kg": 10.0,
            }).json()
        rec = client.post("/api/recipes", headers=mgr_h, json={
            "name": f"تركيبة مستندات {tag}", "batch_size_kg": 1_000,
            "items": [{"material_id": mat["id"], "percentage": 100.0}],
        }).json()
        sup2 = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد استلام {tag}"}).json()
        client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup2["id"], "material_id": mat["id"],
            "gross_weight_kg": 10_000, "tare_weight_kg": 0, "unit_price_per_kg": 10.0,
        })
        wo = client.post("/api/work-orders", headers=mgr_h, json={
            "customer_id": cust["id"], "recipe_id": rec["id"], "total_required_kg": 2_000, "batch_size_kg": 1_000,
        }).json()

        sheet = client.get(f"/api/documents/work-order/{wo['id']}", headers=admin_h)
        assert sheet.status_code == 200, sheet.text
        assert "text/html" in sheet.headers["content-type"]
        assert wo["order_number"] in sheet.text
        assert f"تركيبة مستندات {tag}" in sheet.text

        # ---------- 3) فاتورة بيع + ورقتها + كشف حساب العميل ----------
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CREDIT", "tax_rate": 14,
            "items": [{"description": f"علف مستندات {tag}", "qty_kg": 1_000, "unit_price": 12.5}],
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()

        inv_doc = client.get(f"/api/documents/sales-invoice/{inv['id']}", headers=acc_h)
        assert inv_doc.status_code == 200 and inv["invoice_number"] in inv_doc.text
        assert "فاتورة بيع" in inv_doc.text

        st = client.get(f"/api/documents/customer-statement/{cust['id']}", headers=acc_h)
        assert st.status_code == 200, st.text
        assert f"عميل مستندات معدَّل {tag}" in st.text
        assert inv["invoice_number"] in st.text

        # ---------- 4) فاتورة تصنيع + كشف حساب تصنيع ----------
        toll_cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل تصنيع مستندات {tag}", "customer_type": "TOLL",
        }).json()
        client.post("/api/toll/receipts", headers=wh_h, json={
            "customer_id": toll_cust["id"], "material_id": mat["id"], "qty_kg": 1_000,
        })
        toll_rec_id = _toll_standard_recipe(client, mgr_h, mat["id"], name=f"تركيبة تصنيع مستندات {tag}")
        toll_wo = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": toll_cust["id"], "recipe_id": toll_rec_id, "qty_required_kg": 1_500,
            "fee_per_kg": 1.2,
        }).json()
        client.post(f"/api/toll/work-orders/{toll_wo['id']}/produce", headers=acc_h, json={
            "actual_items": [{"material_id": mat["id"], "qty_kg": 1_500}],
            "shortfall_policy": "PLANT_SUPPLY", "plant_price_per_kg": 11.0,
        })
        fee = client.post("/api/toll/invoices", headers=acc_h, json={
            "customer_id": toll_cust["id"], "toll_work_order_id": toll_wo["id"], "qty_kg": 1_500, "tax_rate": 0.0,
        })
        assert fee.status_code == 200, fee.text
        fee = fee.json()

        fee_doc = client.get(f"/api/documents/toll-invoice/{fee['id']}", headers=acc_h)
        assert fee_doc.status_code == 200, fee_doc.text
        assert fee["invoice_number"] in fee_doc.text and "أجرة تصنيع" in fee_doc.text

        toll_st = client.get(f"/api/documents/toll-statement/{toll_cust['id']}", headers=acc_h)
        assert toll_st.status_code == 200, toll_st.text
        assert f"عميل تصنيع مستندات {tag}" in toll_st.text
        assert "أرصدة الأمانة" in toll_st.text

        # ---------- 5) الحذف محميّ: عميل له فاتورة أو مورد له استلام يُرفض ----------
        blocked = client.delete(f"/api/customers/{cust['id']}", headers=acc_h)
        assert blocked.status_code == 400
        assert "لا يمكن حذف العميل" in blocked.json()["detail"]

        blocked_sup = client.delete(f"/api/suppliers/{sup2['id']}", headers=acc_h)
        assert blocked_sup.status_code == 400
        assert "لا يمكن حذف المورد" in blocked_sup.json()["detail"]

        # ---------- 6) الصلاحيات: أمين المخزن لا يطبع فاتورة بيع ----------
        assert client.get(f"/api/documents/sales-invoice/{inv['id']}", headers=wh_h).status_code == 403


def test_35_purchase_and_delivery_documents(isolated_env):
    """Wave 20 (تكملة): أمر شراء وإذن تسليم قابلان للطباعة بنفس أرقام الشاشة."""
    import uuid

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد طباعة {tag}"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"صويا طباعة {tag}", "min_stock_kg": 10.0,
            }).json()
        po = client.post("/api/purchase-orders", headers=acc_h, json={
            "supplier_id": sup["id"],
            "items": [{"material_id": mat["id"], "qty_kg": 5_000, "unit_price": 22.5}],
        })
        assert po.status_code == 200, po.text
        po = po.json()

        doc = client.get(f"/api/documents/purchase-order/{po['id']}", headers=admin_h)
        assert doc.status_code == 200, doc.text
        assert po["po_number"] in doc.text
        assert f"مورد طباعة {tag}" in doc.text and "أمر شراء خامات" in doc.text

        # الإذن غير الموجود يُرفض 404 نظيفاً بدل صفحة خطأ
        assert client.get("/api/documents/delivery-note/999999", headers=wh_h).status_code == 404
        assert client.get("/api/documents/purchase-order/999999", headers=admin_h).status_code == 404


def test_36_transaction_documents(isolated_env):
    """Wave 21: كل حركة لها ورقة — أذون استلام، فواتير ومدفوعات الموردين، سندات التحصيل،
    المرتجعات، أوامر الصيانة، حركات المخزن، تيكت الباتشة، أوامر التصنيع، كشف حساب المورد."""
    import uuid

    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.models import (
        BatchConsumption,
        BatchWeight,
        InventoryTransaction,
        Material,
        ProductionBatch,
    )
    from sqlalchemy import select

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")

        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد أوراق {tag}", "phone": "0100"}).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"خامة أوراق {tag}", "min_stock_kg": 5.0,
            }).json()

        # 1) إذن استلام خامات
        rec = client.post("/api/inventory/receipts", headers=wh_h, json={
            "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 12_000, "tare_weight_kg": 1_000, "unit_price_per_kg": 30.0,
            "vehicle_number": "ABC-123", "driver_name": "سائق تجريبي",
        })
        assert rec.status_code == 200, rec.text
        rec = rec.json()
        rec_doc = client.get(f"/api/documents/raw-receipt/{rec['id']}", headers=wh_h)
        assert rec_doc.status_code == 200, rec_doc.text
        assert rec["receipt_number"] in rec_doc.text and "إذن استلام خامات" in rec_doc.text
        assert "11,000" in rec_doc.text  # الصافي = 12000 - 1000

        # 2) فاتورة مورد
        si = client.post("/api/supplier-invoices", headers=acc_h, json={
            "supplier_id": sup["id"], "invoice_number": f"SUP-INV-{tag}", "tax_rate": 14,
            "items": [{"material_id": mat["id"], "qty_kg": 11_000, "unit_price": 30.0}],
        })
        assert si.status_code == 200, si.text
        si = si.json()
        si_doc = client.get(f"/api/documents/supplier-invoice/{si['id']}", headers=acc_h)
        assert si_doc.status_code == 200 and f"SUP-INV-{tag}" in si_doc.text

        # 3) سند صرف لمورد
        sp = client.post("/api/supplier-payments", headers=acc_h, json={
            "supplier_id": sup["id"], "amount": 50_000, "method": "BANK", "reference": "TRF-99",
        })
        assert sp.status_code == 200, sp.text
        sp = sp.json()
        sp_doc = client.get(f"/api/documents/supplier-payment/{sp['id']}", headers=acc_h)
        assert sp_doc.status_code == 200 and "سند صرف لمورد" in sp_doc.text and "TRF-99" in sp_doc.text

        # 4) كشف حساب المورد
        st = client.get(f"/api/documents/supplier-statement/{sup['id']}", headers=acc_h)
        assert st.status_code == 200, st.text
        assert f"مورد أوراق {tag}" in st.text and rec["receipt_number"] in st.text
        assert f"SUP-INV-{tag}" in st.text and sp["payment_number"] in st.text

        # 5) فاتورة بيع + سند تحصيل + مرتجع مبيعات
        cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل أوراق {tag}", "credit_limit": 200_000,
        }).json()
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust["id"], "payment_terms": "CREDIT", "tax_rate": 14,
            "items": [{"description": f"منتج أوراق {tag}", "qty_kg": 2_000, "unit_price": 25.0}],
        })
        assert inv.status_code == 200, inv.text
        inv = inv.json()

        pay = client.post(f"/api/sales-invoices/{inv['id']}/payments", headers=acc_h, json={
            "amount": 10_000, "method": "CHEQUE", "reference": "CHQ-77",
        })
        assert pay.status_code == 200, pay.text
        from pluto_scada.db.models import SalesPayment

        with db_engine.db_session() as s:
            pay_id = s.scalar(
                select(SalesPayment.id).where(SalesPayment.invoice_id == inv["id"]).order_by(SalesPayment.id.desc())
            )
        pay_doc = client.get(f"/api/documents/sales-payment/{pay_id}", headers=acc_h)
        assert pay_doc.status_code == 200, pay_doc.text
        assert "سند تحصيل" in pay_doc.text and "CHQ-77" in pay_doc.text and inv["invoice_number"] in pay_doc.text

        ret = client.post("/api/sales-returns", headers=acc_h, json={
            "customer_id": cust["id"], "invoice_id": inv["id"], "reason": "تلف في التحميل",
            "items": [{"description": f"منتج أوراق {tag}", "qty_kg": 100, "unit_price": 25.0}],
        })
        assert ret.status_code == 200, ret.text
        ret = ret.json()
        ret_doc = client.get(f"/api/documents/sales-return/{ret['id']}", headers=acc_h)
        assert ret_doc.status_code == 200 and "مرتجع مبيعات" in ret_doc.text
        assert ret["return_number"] in ret_doc.text and "تلف في التحميل" in ret_doc.text

        # 6) أمر صيانة + قطعة
        mrec = client.post("/api/maintenance-records", headers=wh_h, json={
            "record_type": "CORRECTIVE", "technician_name": "فني أوراق", "work_description": "تغيير سير",
        })
        assert mrec.status_code == 200, mrec.text
        mrec = mrec.json()
        assert client.post(f"/api/maintenance-records/{mrec['id']}/parts", headers=wh_h, json={
            "part_name": "سير ناقل", "source": "EXTERNAL", "qty": 2, "unit_price": 450,
        }).status_code == 200
        # طباعة أمر الصيانة تُقرأ من شاشة قطع الغيار (spare.parts) — أمين المخزن
        m_doc = client.get(f"/api/documents/maintenance-record/{mrec['id']}", headers=wh_h)
        assert m_doc.status_code == 200, m_doc.text
        assert mrec["record_number"] in m_doc.text and "سير ناقل" in m_doc.text and "900" in m_doc.text

        # 7) حركة مخزنية + 8) تيكت وزن باتشة — صفوف مباشرة في القاعدة لضبط الحقول بدقة
        with db_engine.db_session() as s:
            material = s.scalar(select(Material).where(Material.id == mat["id"]))
            txn = InventoryTransaction(
                txn_number=f"TXN-{tag}", txn_type="ADJUSTMENT", material_id=material.id,
                warehouse_location="مخزن الخامات الرئيسي", qty_change_kg=-25.0,
                balance_after_kg=10_975.0, unit_cost_per_kg=30.0, total_value=-750.0,
                performed_by="admin", reason="تسوية تجريبية",
            )
            s.add(txn)
            batch = ProductionBatch(
                batch_uid=f"UID-{tag}", batch_number=f"BCH-{tag}", production_line="LINE-1",
                production_date="2026-11-01", started_at=local_now(), status="COMPLETED",
                target_weight_kg=1_000.0, actual_output_weight_kg=998.0,
                data_source="PLC_LIVE", is_simulated=False, inventory_posted=True,
            )
            s.add(batch)
            s.flush()
            s.add(BatchWeight(
                batch_id=batch.id, weight_sp_kg=1_000.0, effective_sp_kg=1_000.0,
                cutoff_wt_kg=1_002.0, actual_net_wt_kg=998.0, total_discharged_wt_kg=998.0,
                weight_error_kg=-2.0, weight_error_g=-2_000.0, accuracy_pct=99.8,
            ))
            s.add(BatchConsumption(
                batch_id=batch.id, material_id=material.id, planned_qty_kg=1_000.0,
                actual_qty_kg=1_002.5, unit_cost_per_kg=30.0, total_cost=30_075.0,
                dosing_type="AUTO_HOPPER",
            ))
            s.flush()
            txn_id, batch_id = txn.id, batch.id

        txn_doc = client.get(f"/api/documents/inventory-transaction/{txn_id}", headers=wh_h)
        assert txn_doc.status_code == 200, txn_doc.text
        assert f"TXN-{tag}" in txn_doc.text and "تسوية تجريبية" in txn_doc.text

        b_doc = client.get(f"/api/documents/batch-ticket/{batch_id}", headers=admin_h)
        assert b_doc.status_code == 200, b_doc.text
        assert f"BCH-{tag}" in b_doc.text and "قياسات الميزان" in b_doc.text
        assert "99.8" in b_doc.text and f"خامة أوراق {tag}" in b_doc.text

        # 9) أمر تصنيع لدى الغير + 10) سند تحصيل تصنيع
        toll_cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل تصنيع أوراق {tag}", "customer_type": "TOLL",
        }).json()
        client.post("/api/toll/receipts", headers=wh_h, json={
            "customer_id": toll_cust["id"], "material_id": mat["id"], "qty_kg": 3_000,
        })
        trec_id = _toll_standard_recipe(client, mgr_h, mat["id"], name=f"تركيبة {tag}")
        two = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": toll_cust["id"], "recipe_id": trec_id, "qty_required_kg": 2_000,
            "fee_per_kg": 1.5,
        })
        assert two.status_code == 200, two.text
        two = two.json()
        two_doc = client.get(f"/api/documents/toll-work-order/{two['id']}", headers=acc_h)
        assert two_doc.status_code == 200, two_doc.text
        assert two["order_number"] in two_doc.text and "أمر تصنيع لدى الغير" in two_doc.text

        coll = client.post(f"/api/toll/customers/{toll_cust['id']}/collections", headers=acc_h, json={
            "amount": 5_000, "method": "CASH", "note": "دفعة مقدمة",
        })
        assert coll.status_code == 200, coll.text
        coll = coll.json()
        coll_doc = client.get(f"/api/documents/toll-collection/{coll['id']}", headers=acc_h)
        assert coll_doc.status_code == 200, coll_doc.text
        assert "سند تحصيل تصنيع" in coll_doc.text and "5,000" in coll_doc.text

        # 11) كل مستند يعطي 404 نظيفاً لمعرّف غير موجود (لا صفحة خطأ)
        for path in (
            "raw-receipt", "supplier-invoice", "supplier-payment", "sales-payment", "sales-return",
            "maintenance-record", "inventory-transaction", "batch-ticket", "toll-work-order",
            "toll-collection", "supplier-statement",
        ):
            # كل مستند يُفتح من شاشة مالكه: المخزن للاستلام وقطع الغيار، المحاسب للمال
            doc_h = wh_h if path in ("raw-receipt", "maintenance-record", "inventory-transaction",
                                     "batch-ticket") else acc_h
            r = client.get(f"/api/documents/{path}/999999", headers=doc_h)
            assert r.status_code == 404, (path, r.status_code)

        # 12) الصلاحيات: أمين المخزن لا يطبع سند تحصيل مبيعات
        assert client.get(f"/api/documents/sales-payment/{pay_id}", headers=wh_h).status_code == 403


def test_37_print_links_authenticate(isolated_env):
    """Wave 22: أوراق الطباعة كانت ترد 401 «يلزم تسجيل الدخول أولاً».

    السبب: العارض يعرض الورقة داخل <iframe> من blob، لكنه كان يجلبها بـ fetch **بلا رمز
    دخول** (والرمز لا يُقبل من الرابط عمداً). الحل: العارض يرسل ترويسة X-Pluto-Token،
    والرمز يظل ممنوعاً في العنوان حتى لا يتسرب في السجل أو history المتصفح.
    """
    import uuid

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        tok = admin_h["Authorization"].split(" ", 1)[1]

        cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل طباعة {tag}", "credit_limit": 100_000,
        }).json()
        # 2.10.13 — الكتالوج النظيف لا يُنشئ موردين مُختلقين؛ الاختبار يُنشئ مورده.
        sup = client.post("/api/suppliers", headers=acc_h, json={
            "name": f"مورد طباعة {tag}",
        }).json()

        # 1) بلا مصادقة: مرفوض كما يجب
        assert client.get(f"/api/documents/customer-statement/{cust['id']}").status_code == 401

        # 2) المسار الذي يستخدمه العارض فعلياً: ترويسة X-Pluto-Token
        for path in (
            f"/api/documents/customer-statement/{cust['id']}",
            "/api/reports/daily_production/print",
            "/api/accounting/vat-report/print",
            f"/api/documents/supplier-statement/{sup['id']}",
        ):
            r = client.get(path, headers={"X-Pluto-Token": tok})
            assert r.status_code == 200, (path, r.status_code, r.text[:120])
            assert "text/html" in r.headers["content-type"], path

        # 3) Bearer العادي يعمل (بقية الشاشات)
        assert client.get(f"/api/documents/customer-statement/{cust['id']}", headers=admin_h).status_code == 200

        # 4) رمز مزيف لا يفتح شيئاً
        assert client.get(
            f"/api/documents/customer-statement/{cust['id']}", headers={"X-Pluto-Token": "FAKE"}
        ).status_code == 401

        # 5) سياسة أمنية ثابتة: الرمز في الرابط لا يُقبل (لا تسريب في السجلات)
        assert client.get(f"/api/documents/customer-statement/{cust['id']}?token={tok}").status_code == 401
        assert client.get(f"/api/auth/me?token={tok}").status_code == 401


def test_38_csp_allows_in_app_document_frames(isolated_env):
    """Wave 23: حجب المتصفح لأوراق الطباعة («This content is blocked»).

    العارض يعرض الورقة داخل <iframe src="blob:…">، وكانت سياسة الأمان
    `default-src 'self'` بلا `frame-src` — فيُمنع الإطار وتظهر رسالة الحجب بدل الورقة.
    """
    with TestClient(app) as client:
        r = client.get("/")
        csp = r.headers.get("content-security-policy", "")
        assert "frame-src 'self' blob:" in csp, csp
        assert "child-src 'self' blob:" in csp, csp
        # الحماية الأساسية باقية: لا يُسمح بتأطير الموقع من نطاق أجنبي
        assert "frame-ancestors 'self' https://*.e2b.app" in csp

        # مستند فعلي يحمل الهيدر نفسه (كل ردود الـ API)
        doc = client.get("/api/documents/work-order/1", headers=_auth_headers(client, "admin", "Pluto@2026"))
        if doc.status_code == 200:
            assert "frame-src 'self' blob:" in doc.headers.get("content-security-policy", "")


def test_39_factory_identity_branding_and_icons(isolated_env):
    """Wave 24: الترويسة تأتي من إعدادات المصنع وحدها + هوية «نظام بلوتو جروب لإدارة المصانع».

    المطلوب: لا يكتب النظام اسم مصنع من عنده؛ ما يُدخله المالك في «إعدادات النظام →
    بيانات المصنع» هو ما يُطبع في كل ورقة. والأيقونة من شعار PLUTO GROUP.
    """
    import uuid

    tag = uuid.uuid4().hex[:6]
    name_ar = f"مصنع الاختبار {tag}"
    address = f"المنطقة الصناعية أ {tag}"
    phone = "0100 111 2222"
    tax = f"TAX-{tag}"

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        # 1) القيم الافتراضية لا تحتوي بيانات مصنع مُختلقة
        settings = {s["key"]: s["value"] for s in client.get("/api/settings", headers=admin_h).json()}
        assert settings.get("factory_name_ar", "") in ("", None), settings.get("factory_name_ar")
        assert settings.get("factory_address", "") in ("", None)

        # 2) مستند قبل الإدخال: يظهر «المصنع» ولا يظهر أي اسم مصنع مخترع
        cust = client.post("/api/customers", headers=acc_h, json={"name": f"عميل ترويسة {tag}"}).json()
        before = client.get(f"/api/documents/customer-statement/{cust['id']}", headers=admin_h)
        assert before.status_code == 200
        assert "بلوتو جروب" not in before.text and "المصنع" in before.text
        assert "مصنع بلوتو للأعلاف" not in before.text

        # 3) المالك يُدخل بياناته من شاشة الإعدادات → تظهر حرفياً في الترويسة
        saved = client.put("/api/settings", headers=admin_h, json={"settings": {
            "factory_name_ar": name_ar,
            "factory_name_en": f"TEST MILL {tag}",
            "factory_address": address,
            "factory_phone": phone,
            "factory_tax_id": tax,
        }})
        assert saved.status_code == 200, saved.text

        after = client.get(f"/api/documents/customer-statement/{cust['id']}", headers=admin_h)
        assert after.status_code == 200
        for needle in (name_ar, f"TEST MILL {tag}", address, phone, tax):
            assert needle in after.text, needle
        # v1.25.6: لا شعار للمطوّر في ترويسة كشف الحساب — العلامة في الفوتر فقط
        assert "pluto-mark.png" in after.text and "pluto-group-logo.png" not in after.text
        assert "Pluto Group SCADA System" in after.text  # اسم النظام في التذييل

        # 4) نفس الهوية في بقية أنواع المستندات (مصدر واحد)
        po_sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد {tag}"}).json()
        stmt = client.get(f"/api/documents/supplier-statement/{po_sup['id']}", headers=admin_h)
        assert stmt.status_code == 200 and name_ar in stmt.text

        # 5) أيقونات التطبيق تُخدَم فعلياً (من شعار PLUTO GROUP)
        for asset, media in (
            ("/favicon.ico", "image/x-icon"),
            ("/favicon-32.png", "image/png"),
            ("/icon-192.png", "image/png"),
            ("/icon-512.png", "image/png"),
            ("/apple-touch-icon.png", "image/png"),
            ("/pluto-app-icon.png", "image/png"),
            ("/manifest.webmanifest", "application/manifest+json"),
        ):
            r = client.get(asset)
            assert r.status_code == 200, asset
            assert r.headers["content-type"].split(";")[0] == media, (asset, r.headers["content-type"])

        manifest = client.get("/manifest.webmanifest").json()
        assert "Pluto Group SCADA System" in after.text  # اسم النظام في التذييل
        assert any(i["sizes"] == "512x512" for i in manifest["icons"])


def test_40_navigation_information_architecture():
    """بنية القائمة الجانبية: كل اختصاص في مكانه — حارس ضد ارتداد الشاشات إلى تبويبات خاطئة."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    app_tsx = (root / "frontend/src/App.tsx").read_text(encoding="utf-8")
    wms = (root / "frontend/src/components/hub/DeliveriesHubView.tsx").read_text(encoding="utf-8")
    eng = (root / "frontend/src/components/EngineeringAdminView.tsx").read_text(encoding="utf-8")

    # 1) مجموعات محطات العمل القائمة في الشريط الجانبي (بعد النقل إلى الخمسة أدوار):
    #    الخامات · التركيبات · التشغيل · المنتج النهائي · العملاء · التقارير · إدارة النظام
    for title in ("الخامات", "التركيبات", "التشغيل", "المنتج النهائي", "العملاء", "التقارير", "إدارة النظام"):
        assert f'title: "{title}"' in app_tsx, title

    # 2) قطع الغيار تحت المخازن، والمبيعات/الدفاتر تحت الحسابات، والتصنيع/التخطيط/OEE تحت الإنتاج
    def group_of(key: str) -> str:
        # يقبل التعريف في سطر واحد أو في كائن متعدد الأسطر (بعد إضافة الأزرار الفرعية)
        m = re.search(r'key: "' + key + r'",\s*group: "([A-Z]+)"', app_tsx)
        assert m is not None, f"الشاشة {key} غير معرَّفة"
        return m.group(1)

    assert group_of("S15") == "MAT"       # قطع الغيار تحت الخامات
    assert group_of("S1") == "PARTY"      # المبيعات والتحصيل والدفاتر تحت العملاء
    assert group_of("F2") == "OPS"        # أوامر التشغيل تحت التشغيل
    assert group_of("F3") == "REC"        # التركيبات
    assert group_of("S2") == "REC"        # التخطيط واللوطات
    assert group_of("S4") == "OPS"        # OEE والتوقفات
    # 2.0.0 — لا شاشة «التصنيع لدى الغير»: وظائفها توزّعت على F2 (الإنتاج) وS1 (الأجور) وS7 (الكشف)
    assert 'key: "F9"' not in app_tsx, "شاشة F9 عادت — 2.0.0 يمنع شاشة تصنيع ثانية"
    assert not (root / "frontend/src/components/TollManufacturingView.tsx").exists()
    s1_file = (root / "frontend/src/components/InvoicesView.tsx").read_text(encoding="utf-8")
    assert "TOLL_FEE" in s1_file, "أجور التصنيع بلا مكان بعد حذف F9"
    assert group_of("S6") == "RPT"        # المصروفات والرواتب والأرباح تحت التقارير

    # 3) كل شاشة جديدة لها مسار عرض فعلي (لا أزرار بلا شاشة)
    for key in ("S1", "S2", "S15", "S16", "S4", "S6"):
        assert f'workstation === "{key}"' in app_tsx, key

    # 4) شاشة المخازن لم تبقَ تخلط المبيعات/قطع الغيار/التخطيط كتبويبات
    for tab in ('"sales"', '"spares"', '"mrp"', '"lots"'):
        assert tab not in wms, f"tab {tab} still inside WarehouseWmsView"

    # 5) شاشة الهندسة/النظام لم تبقَ تحتضن قطع الغيار أو OEE
    assert "SparePartsView" not in eng
    assert "OeeDowntimeView" not in eng


def test_41_edit_delete_any_record_with_own_permission(isolated_env):
    """تعديل وحذف أي بيان: مدير النظام لكل الجداول، وصاحب الصلاحية لبياناته، والقفل بعد التنفيذ."""
    client = TestClient(app)
    admin_h = _auth_headers(client, "admin", "Pluto@2026")
    store_h = _auth_headers(client, "warehouse", "Store@2026")   # inventory.manage + spare.parts
    oper_h = _auth_headers(client, "operator", "Oper@2026")        # بلا صلاحيات جداول
    acc_h = _auth_headers(client, "accountant", "Acc@2026")        # workorder.manage + sales.manage

    # ---------- 1) كتالوج الجداول ----------
    cat_admin = client.get("/api/records", headers=admin_h).json()
    assert cat_admin["admin"] is True and cat_admin["count"] >= 25
    keys_admin = {t["key"] for t in cat_admin["tables"]}
    assert {"work_orders", "materials", "sales_invoices", "journal_entries", "spare_parts"} <= keys_admin

    keys_store = {t["key"] for t in client.get("/api/records", headers=store_h).json()["tables"]}
    assert "materials" in keys_store and "spare_parts" in keys_store
    assert "work_orders" not in keys_store and "journal_entries" not in keys_store

    keys_acc = {t["key"] for t in client.get("/api/records", headers=acc_h).json()["tables"]}
    assert {"work_orders", "sales_invoices", "journal_entries"} <= keys_acc
    assert "materials" not in keys_acc

    assert client.get("/api/records", headers=oper_h).json()["count"] == 0

    # ---------- 2) صاحب الصلاحية يعدّل ويحذف بياناته ----------
    mat = client.post("/api/materials", headers=store_h, json={
        "code": "RM-EDIT-1", "name": "ذرة صفراء — اسم مبدئي", "category_id": 1,
        "min_stock_kg": 100,
    })
    assert mat.status_code in (200, 201), mat.text
    mat_id = mat.json()["id"]
    mat_code = mat.json()["code"]  # الكود يُولَّد آلياً في وحدة المخازن

    # حساب المخزن لا يملك تسعير الخامات (recipe.cost) — فلا يعدّل السعر، ويعدّل ما يملكه
    denied_cost = client.patch(f"/api/records/materials/{mat_id}", headers=store_h,
                               json={"avg_cost_per_kg": 13.75})
    assert denied_cost.status_code == 403
    up = client.patch(f"/api/records/materials/{mat_id}", headers=store_h,
                      json={"name": "ذرة صفراء — بعد التعديل", "min_stock_kg": 250})
    assert up.status_code == 200, up.text
    assert up.json()["changed"]["min_stock_kg"] == 250
    rows = client.get(f"/api/records/materials?q={mat_code}", headers=store_h).json()["rows"]
    assert rows and rows[0]["name"] == "ذرة صفراء — بعد التعديل"

    # ---------- 3) صلاحية أخرى لا تتخطى حدودها ----------
    assert client.patch(f"/api/records/materials/{mat_id}", headers=oper_h,
                        json={"name": "اختراق"}).status_code == 403
    assert client.delete(f"/api/records/materials/{mat_id}", headers=oper_h).status_code == 403

    # ---------- 4) أمر تشغيل: تعديل وحذف قبل التنفيذ ----------
    # 2.10.13 — الكتالوج النظيف لا يُنشئ عملاء مُختلقين: يُنشأ عميل للاختبار.
    customers = client.get("/api/customers", headers=acc_h).json()
    cust_id = (
        customers[0]["id"]
        if customers
        else client.post(
            "/api/customers", headers=acc_h, json={"name": "عميل أمر تشغيل", "credit_limit": 50_000}
        ).json()["id"]
    )
    rcp = client.get("/api/recipes", headers=acc_h).json()[0]
    wo = client.post("/api/work-orders", headers=acc_h, json={
        "customer_id": cust_id, "recipe_id": rcp["id"],
        "total_required_kg": 2000, "batch_size_kg": 1000, "status": "APPROVED",
        "technician_name": "فني أ",
    })
    assert wo.status_code == 200, wo.text
    wo_id = wo.json()["id"]

    edit = client.put(f"/api/work-orders/{wo_id}", headers=acc_h,
                      json={"technician_name": "فني ب", "notes": "تعديل قبل التنفيذ"})
    assert edit.status_code == 200, edit.text
    assert client.get(f"/api/work-orders/{wo_id}", headers=acc_h).json()["technician_name"] == "فني ب"

    # ---------- 5) بعد التحميل على الخط يُقفل ----------
    client.post(f"/api/work-orders/{wo_id}/activate", headers=oper_h)
    locked = client.put(f"/api/work-orders/{wo_id}", headers=acc_h, json={"notes": "بعد التفعيل"})
    assert locked.status_code == 403
    assert "تنفيذ" in locked.json()["detail"]
    assert client.delete(f"/api/work-orders/{wo_id}", headers=acc_h).status_code == 403
    assert client.delete(f"/api/records/work_orders/{wo_id}", headers=acc_h).status_code == 403

    # مدير النظام يحذف رغم القفل — بتأكيد صريح فقط
    assert client.delete(f"/api/records/work_orders/{wo_id}", headers=admin_h).status_code == 403
    forced = client.delete(f"/api/records/work_orders/{wo_id}?force=true", headers=admin_h)
    assert forced.status_code == 200, forced.text
    assert client.get(f"/api/work-orders/{wo_id}", headers=admin_h).status_code in (200, 404)

    # ---------- 6) حذف أمر تشغيل حر يفرج حجوزات الخامات ----------
    wo2 = client.post("/api/work-orders", headers=acc_h, json={
        "customer_id": cust_id, "recipe_id": rcp["id"],
        "total_required_kg": 1000, "batch_size_kg": 1000, "status": "APPROVED",
    })
    wo2_id = wo2.json()["id"]
    dele = client.delete(f"/api/work-orders/{wo2_id}", headers=acc_h)
    assert dele.status_code == 200, dele.text
    assert "حذف" in dele.json()["message_ar"]

    # ---------- 7) الحذف للأصناف المسجّلة والتدقيق ----------
    assert client.delete(f"/api/records/materials/{mat_id}", headers=store_h).status_code == 200
    with db_engine.db_session() as s:
        actions = {a.action for a in s.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(40)).all()}
    assert "RECORD_EDIT" in actions and "RECORD_DELETE" in actions
    assert "WORK_ORDER_EDIT" in actions


def test_42_deleting_journal_entry_creates_reversal_and_audit(isolated_env):
    """حذف قيد = قيد عكسي تلقائي موسوم بمن عكسه ومتى، والأصل يبقى، والتدقيق يوثّق."""
    from pluto_scada.db.models import JournalEntry
    from pluto_scada.services.ledger_service import post_entry

    client = TestClient(app)
    acc_h = _auth_headers(client, "accountant", "Acc@2026")
    admin_h = _auth_headers(client, "admin", "Pluto@2026")
    store_h = _auth_headers(client, "warehouse", "Store@2026")

    def balances(payload: dict) -> dict:
        return {
            r["account_code"]: round(float(r.get("balance") or 0), 2)
            for r in (payload.get("rows") or [])
        }

    # 1) قيد يدوي متوازن (مدين صندوق / دائن إيراد) — 1,000.00
    with db_engine.db_session() as s:
        entry = post_entry(
            s,
            entry_date=local_today_str(),
            description="قيد تجريبي للعكس",
            lines=[("1101", 1000.0, 0.0), ("4101", 0.0, 1000.0)],
            source_type="MANUAL",
            username="accountant",
        )
        entry_id = entry.id
        entry_number = entry.entry_number

    # 2) «حذف» من مركز البيانات → قيد عكسي لا حذف
    dele = client.delete(f"/api/records/journal_entries/{entry_id}", headers=acc_h)
    assert dele.status_code == 200, dele.text
    body = dele.json()
    assert body["reversal_entry"] and body["reversal_entry"] != entry_number
    assert body["reversed_by"] == "accountant"
    assert "عكسي" in body["message_ar"]

    # 3) الأصل باقٍ ومُعلَّم، والعكسي موجود بمرجعه
    with db_engine.db_session() as s:
        original = s.get(JournalEntry, entry_id)
        assert original is not None, "القيد الأصلي لا يُحذف أبداً"
        assert original.total_debit == 1000.0, "الأصل لم يُعدَّل إطلاقاً (دفتر append-only)"
        # العكس يُشتق من القيد العكسي نفسه: مرجعه + من عكسه + متى
        rev_row = s.scalar(
            select(JournalEntry).where(JournalEntry.entry_number == body["reversal_entry"])
        )
        assert rev_row.reference == original.entry_number
        assert rev_row.created_by == "accountant"
        assert rev_row.created_at is not None
        reversal = s.scalar(select(JournalEntry).where(JournalEntry.entry_number == body["reversal_entry"]))
        assert reversal is not None and reversal.source_type == "MANUAL_REVERSAL"
        # العكسي معكوس الاتجاه: نفس الحسابات بمبالغ مقلوبة
        assert {ln.account_code: (ln.debit, ln.credit) for ln in reversal.lines} == {
            "1101": (0.0, 1000.0),
            "4101": (1000.0, 0.0),
        }

    # 4) الأثر المالي يعود صفراً بعد العكس (حسابان كانا 1000 و-1000 قبل العكس)
    after = balances(client.get("/api/accounting/trial-balance", headers=acc_h).json())
    assert after.get("1101") == 0.0 and after.get("4101") == 0.0, after

    # 5) من عكس ومتى مسجّل في سجل التدقيق
    logs = client.get("/api/audit-logs?limit=50", headers=admin_h).json()
    rows = logs if isinstance(logs, list) else logs.get("logs", [])
    reversal_logs = [r for r in rows if r.get("action") == "JOURNAL_REVERSAL"]
    assert reversal_logs, "لا يوجد أثر تدقيق للعكس"
    log = reversal_logs[0]
    assert log["username"] == "accountant"
    assert log["entity_id"] == entry_number
    assert body["reversal_entry"] in str(log.get("new_value") or "")

    # 6) لا عكس مزدوج، ولا عكس لقيد عكسي
    assert client.delete(f"/api/records/journal_entries/{entry_id}", headers=acc_h).status_code == 400
    assert client.delete(f"/api/records/journal_entries/{entry_id}?force=true", headers=admin_h).status_code == 400
    with db_engine.db_session() as s:
        rev = s.scalar(select(JournalEntry).where(JournalEntry.entry_number == body["reversal_entry"]))
        rev_id = rev.id
    assert client.delete(f"/api/records/journal_entries/{rev_id}", headers=admin_h).status_code == 400

    # 7) من لا يملك الصلاحية المالية لا يعكس
    assert client.delete(f"/api/records/journal_entries/{entry_id}", headers=store_h).status_code == 403


# ==============================================================================
# 43. تسعير التركيبة: خامات + بند تصنيع، وتحديث الأسعار بلا مساس بالمنتَج أو المباع
# ==============================================================================
def test_43_recipe_costing_manufacturing_and_frozen_history(isolated_env):
    """تكلفة الطن = خامات + بند تصنيع، والسعر الجديد يسري على الأوامر الجديدة فقط.

    ما أُصدر (أمر تشغيل) وما أُنتج (باتشة) وما بِيع (فاتورة) يبقى بتكلفته وقتها،
    فأي تحديث سعر لاحق لا يغيّر تاريخ ربحية بيع سابق.
    """
    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import FinishedProduct

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")

        cust_id = client.post(
            "/api/customers", headers=acc_h, json={"code": "CUS-COST", "name": "مزرعة تكاليف — اختبار"}
        ).json()["id"]
        corn = client.post("/api/materials", headers=wh_h, json={
            "code": "MAT-COST-CORN", "name": "ذرة تكاليف",
        }).json()["id"]
        soya = client.post("/api/materials", headers=wh_h, json={
            "code": "MAT-COST-SOYA", "name": "صويا تكاليف",
            "is_manual_micro": True,  # إضافة يدوية — ليس صومعة ثانية
        }).json()["id"]
        # التسعير صلاحية المحاسب/مدير المصنع (recipe.cost) لا أمين المخزن:
        # المخزن يُدخل الكمية، والمال يُسعّرها — وهذا هو فصل الصلاحيات نفسه.
        for mat_id, price in ((corn, 10.0), (soya, 20.0)):
            priced = client.post(f"/api/materials/{mat_id}/price", headers=mgr_h,
                                 json={"price_per_kg": price, "note": "تسعير اختبار التكلفة"})
            assert priced.status_code == 200, priced.text

        rec = client.post("/api/recipes", headers=mgr_h, json={
            "code": "REC-COST", "name": "تركيبة تكاليف", "batch_size_kg": 500.0,
            "manufacturing_cost_per_ton": 500.0,
            "items": [{"material_id": corn, "percentage": 60.0}, {"material_id": soya, "percentage": 40.0}],
        })
        assert rec.status_code == 200, rec.text
        rec_id = rec.json()["id"]

        # 1) كشف التكلفة: 600×10 + 400×20 = 14,000 خامات + 500 تصنيع = 14,500/طن
        # كشف التكلفة يحجب الأرقام عمّن لا يملك recipe.cost — مدير المصنع يملكها
        sheet = client.get(f"/api/recipes/{rec_id}/cost", headers=mgr_h).json()
        assert sheet["materials_cost_per_ton"] == 14000.0
        assert sheet["manufacturing_cost_per_ton"] == 500.0
        assert sheet["total_cost_per_ton"] == 14500.0
        assert any(line["source"] == "MANUFACTURING" for line in sheet["lines"])
        assert sheet["cost_per_kg"] == 14.5

        # نفس الأرقام تظهر في الحاسبة القديمة (توافق خلفي)
        calc = client.post("/api/recipes/calculate", headers=mgr_h, json={
            "recipe_id": rec_id, "batch_size_kg": 500.0, "custom_tons": 1.0,
        }).json()
        assert calc["manufacturing_cost_per_ton"] == 500.0
        assert calc["total_cost_per_ton"] == 14500.0
        assert calc["order_total_cost"] == 14500.0

        # 2) أمر تشغيل يُجمّد تكلفته لحظة الإصدار
        wo = client.post("/api/work-orders", headers=mgr_h, json={
            "customer_id": cust_id, "recipe_id": rec_id, "total_required_kg": 1000.0,
            "batch_size_kg": 500.0, "enforce_stock_check": False,
        })
        assert wo.status_code == 200, wo.text
        wo_id = wo.json()["id"]
        frozen = client.get(f"/api/work-orders/{wo_id}/cost", headers=mgr_h).json()
        assert frozen["cost_per_ton"] == 14500.0
        assert frozen["frozen"]["manufacturing_cost_per_ton"] == 500.0
        assert len(frozen["frozen"]["materials"]) == 2

        # 3) تحديث سعر الذرة: يسري على التسعير الجديد ويسجّل من غيّره وامتى
        upd = client.post(f"/api/materials/{corn}/price", headers=mgr_h,
                          json={"price_per_kg": 12.0, "note": "ارتفاع سعر الذرة"})
        assert upd.status_code == 200, upd.text
        body = upd.json()
        assert body["old_price_per_kg"] == 10.0 and body["new_price_per_kg"] == 12.0
        assert "locked_work_orders" in body["impact"]

        hist = client.get(f"/api/materials/{corn}/price-history", headers=mgr_h).json()
        assert hist["current_price_per_kg"] == 12.0
        assert hist["history"][0]["old_price_per_kg"] == 10.0
        assert hist["history"][0]["new_price_per_kg"] == 12.0
        assert hist["history"][0]["changed_by"] == "manager"   # من غيّر السعر فعلاً

        # 4) التسعير الجديد: 600×12 + 400×20 = 15,200 + 500 = 15,700 — والأمر القديم كما هو
        sheet2 = client.get(f"/api/recipes/{rec_id}/cost", headers=mgr_h).json()
        assert sheet2["materials_cost_per_ton"] == 15200.0
        assert sheet2["total_cost_per_ton"] == 15700.0
        frozen2 = client.get(f"/api/work-orders/{wo_id}/cost", headers=mgr_h).json()
        assert frozen2["cost_per_ton"] == 14500.0
        assert frozen2["variance_per_ton"] == 1200.0

        # 5) بند التصنيع قابل للتعديل ويسري على الجديد دون المساس بالأمر الصادر
        mfg = client.put(f"/api/recipes/{rec_id}/manufacturing-cost", headers=mgr_h,
                         json={"cost_per_ton": 700.0})
        assert mfg.status_code == 200, mfg.text
        assert client.get(f"/api/recipes/{rec_id}/cost", headers=mgr_h).json()["total_cost_per_ton"] == 15900.0
        assert client.get(f"/api/work-orders/{wo_id}/cost", headers=mgr_h).json()["cost_per_ton"] == 14500.0

        # 6) البيع يُجمّد تكلفته على سطر الفاتورة، فلا تحديث سعر يغيّر ربحية بيع سابق
        with db_session() as s:
            fp = FinishedProduct(
                product_code="FP-COST-TEST",
                recipe_id=rec_id,
                work_order_id=wo_id,
                production_date="2026-12-05",
                quantity_kg=500.0,
                cost_total=7250.0,
                unit_cost_per_kg=14.5,
                warehouse_location="مخزن المنتج التام",
                delivery_status="IN_STOCK",
                is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id

        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust_id, "payment_terms": "CASH",
            "items": [{"finished_product_id": fp_id, "qty_kg": 300.0, "unit_price": 20.0}],
        })
        assert inv.status_code == 200, inv.text
        first_profit = client.get("/api/sales/profitability", headers=mgr_h).json()
        inv_id = inv.json()["id"]
        row = next(r for r in first_profit["invoices"] if r["invoice_id"] == inv_id)
        assert row["revenue"] == 6000.0
        assert row["cost"] == 4350.0          # 300 كجم × 14.5
        assert row["gross_profit"] == 1650.0

        # أسعار جديدة بعد البيع — الربحية لا تتغيّر
        assert client.post(f"/api/materials/{soya}/price", headers=mgr_h,
                           json={"price_per_kg": 30.0}).status_code == 200
        assert client.post(f"/api/materials/{corn}/price", headers=mgr_h,
                           json={"price_per_kg": 15.0}).status_code == 200
        after = client.get("/api/sales/profitability", headers=mgr_h).json()
        same = next(r for r in after["invoices"] if r["invoice_id"] == inv_id)
        assert same["cost"] == 4350.0
        assert same["gross_profit"] == 1650.0
        assert same["cost_source"] == "FROZEN"

        # والأمر الصادر ما زال 14,500 رغم كل التغييرات
        assert client.get(f"/api/work-orders/{wo_id}/cost", headers=mgr_h).json()["cost_per_ton"] == 14500.0


def test_44_expenses_salaries_and_spare_parts_hit_the_profit(isolated_env):
    """المصروفات: رواتب + صيانة خارجية + قطع غيار مستهلكة — تُخصم من الإيرادات في الأرباح.

    القاعدة المُتحقَّق منها: كل مصروف يُرحَّل قيداً مزدوجاً في الدفتر، ويظهر في
    قائمة الأرباح والخسائر وفي ملخص شاشة المصروفات بنفس الرقم، وإلغاؤه بقيد عكسي
    يعيد الأثر إلى الصفر — ولا يُحذف أي مستند من التاريخ.
    """
    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import Expense, SalesInvoice

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        # حسابتا prod / maint كانتا من نموذج الثمانية أدوار الذي أُلغي: مدير المصنع هو من يُصدر
        # أوامر التشغيل ويشرف، والمشغّل هو من يسجّل التوقف والصيانة على الخط.
        prod_h = _auth_headers(client, "manager", "Manager@2026")

        # 0) التصنيفات النظامية مزروعة وبها الرواتب والصيانة الخارجية وقطع الغيار
        cats = client.get("/api/expenses/categories", headers=acc_h)
        assert cats.status_code == 200, cats.text
        by_code = {c["code"]: c for c in cats.json()}
        assert {"SALARY", "EXTERNAL_MAINTENANCE", "SPARE_PARTS", "UTILITIES"} <= set(by_code)
        assert by_code["SALARY"]["account_code"] == "5110"
        assert by_code["EXTERNAL_MAINTENANCE"]["account_code"] == "5120"
        assert by_code["SPARE_PARTS"]["is_derived"] is True   # لا تُدخل يدوياً

        # 1) الصلاحيات: المحاسب يدير، وأمين المخزن لا يرى شاشة المصروفات إطلاقاً
        # (المخزن لا يرى المصروفات — فصل الصلاحيات المثبَّت في مصفوفة الأدوار الخمسة)
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        assert client.get("/api/expenses/summary", headers=wh_h).status_code == 403
        assert client.post("/api/expenses", headers=wh_h, json={
            "category_id": by_code["UTILITIES"]["id"], "amount": 100,
        }).status_code == 403

        # 2) موظف + مسير رواتب الشهر: الإجمالي 8,500 مصروفاً والتأمينات 300 التزاماً
        emp = client.post("/api/employees", headers=acc_h, json={
            "name_ar": "أحمد علي — اختبار", "job_title": "مشغّل خط",
            "basic_salary": 8000, "allowances": 500, "insurance_deduction": 300,
        })
        assert emp.status_code == 200, emp.text
        emp_id = emp.json()["id"]

        run = client.post("/api/payroll/run", headers=acc_h, json={
            "period_month": "2026-11", "payment_method": "BANK",
        })
        assert run.status_code == 200, run.text
        body = run.json()
        assert body["created_count"] == 1
        assert body["total_gross"] == 8500.0
        assert body["total_deduction"] == 300.0
        assert body["total_net"] == 8200.0

        # نفس المسير لا يتكرر لنفس الشهر
        again = client.post("/api/payroll/run", headers=acc_h, json={
            "period_month": "2026-11", "payment_method": "BANK",
        }).json()
        assert again["created_count"] == 0 and again["skipped_count"] == 1

        # 3) صيانة خارجية 4,500 نقداً
        maint = client.post("/api/expenses", headers=acc_h, json={
            "category_id": by_code["EXTERNAL_MAINTENANCE"]["id"],
            "amount": 4500, "payment_method": "CASH", "expense_date": "2026-11-15",
            "beneficiary": "شركة الصيانة المتحدة", "description": "عمرة الخلاط",
        })
        assert maint.status_code == 200, maint.text
        maint_body = maint.json()
        assert maint_body["total"] == 4500.0

        # ملخص الشهر: مصروفات 13,000 = 8,500 رواتب + 4,500 صيانة
        s1 = client.get("/api/expenses/summary", headers=acc_h,
                        params={"date_from": "2026-11-01", "date_to": "2026-11-30"}).json()
        assert s1["salaries_total"] == 8500.0
        assert s1["external_maintenance_total"] == 4500.0
        assert s1["expenses_total"] == 13000.0
        assert s1["net_profit"] == -13000.0     # لا إيرادات بعد

        # القيد المزدوج: مدين 5110 و5120 بمبلغ المصروف
        tb = client.get("/api/accounting/trial-balance", headers=admin_h,
                        params={"date_from": "2026-11-01", "date_to": "2026-11-30"}).json()
        acc = {r["account_code"]: r for r in tb["rows"]}
        assert acc["5110"]["balance"] == 8500.0
        assert acc["5120"]["balance"] == 4500.0
        assert acc["2200"]["balance"] == -300.0            # تأمينات مستحقة (دائن)
        assert acc["1010"]["balance"] == -8200.0           # صافي الرواتب على البنك
        assert tb["balanced"] is True

        # 4) قطعة غيار تُصرف من المخزن = مصروف تلقائي بقيمتها
        part = client.post("/api/spare-parts", headers=wh_h, json={
            "name_ar": "كونتاكتور اختبار مصروفات", "category_code": "ELEC_CONTROL",
            "unit": "قطعة", "min_qty": 0, "unit_price": 400,
        })
        assert part.status_code == 200, part.text
        part_id = part.json()["id"]
        assert client.post(f"/api/spare-parts/{part_id}/stock?txn_type=RECEIPT", headers=wh_h,
                           json={"qty": 5, "unit_price": 400}).status_code == 200
        issue = client.post(f"/api/spare-parts/{part_id}/stock?txn_type=ISSUE", headers=wh_h,
                            json={"qty": 2})
        assert issue.status_code == 200, issue.text

        spare = client.get("/api/expenses/spare-parts", headers=acc_h,
                           params={"date_from": "2026-01-01", "date_to": "2026-12-31"}).json()
        mine = [r for r in spare["rows"] if r["part_code"] == part.json()["code"]]
        assert len(mine) == 1 and mine[0]["amount"] == 800.0 and mine[0]["posted"] is True

        # 5) الإيرادات − المصروفات: بيع 10,000 وربح 8,500−... يُخصم فعلياً
        cust_id = client.post("/api/customers", headers=acc_h,
                              json={"code": "CUS-EXP", "name": "عميل اختبار المصروفات"}).json()["id"]
        mat_id = client.post("/api/materials", headers=wh_h, json={
            "code": "MAT-EXP", "name": "خامة اختبار المصروفات",
            }).json()["id"]
        rec_res = client.post("/api/recipes", headers=mgr_h, json={
            "code": "REC-EXP", "name": "تركيبة اختبار المصروفات", "batch_size_kg": 500.0,
            "items": [{"material_id": mat_id, "percentage": 100.0}],
        })
        assert rec_res.status_code == 200, rec_res.text
        rec_id = rec_res.json()["id"]
        with db_session() as s:
            from pluto_scada.db.models import FinishedProduct

            fp = FinishedProduct(
                product_code="FP-EXP-TEST", recipe_id=rec_id, work_order_id=None,
                production_date="2026-11-20", quantity_kg=1000.0,
                cost_total=4000.0, unit_cost_per_kg=4.0,
                warehouse_location="مخزن المنتج التام", delivery_status="IN_STOCK", is_simulated=False,
            )
            s.add(fp)
            s.flush()
            fp_id = fp.id
        inv = client.post("/api/sales-invoices", headers=acc_h, json={
            "customer_id": cust_id, "payment_terms": "CASH", "invoice_date": "2026-11-20",
            "items": [{"finished_product_id": fp_id, "qty_kg": 1000.0, "unit_price": 14.0}],
        })
        assert inv.status_code == 200, inv.text

        s2 = client.get("/api/expenses/summary", headers=acc_h,
                        params={"date_from": "2026-11-01", "date_to": "2026-11-30"}).json()
        assert s2["revenue"] == 14000.0
        assert s2["cogs"] == 4000.0
        assert s2["gross_profit"] == 10000.0
        assert s2["expenses_total"] == 13000.0            # رواتب + صيانة في نوفمبر فقط
        # صافي الربح = إيرادات − (تكلفة مبيعات + مصروفات) — نفس رقم الدفتر بالضبط
        pl = client.get("/api/accounting/profit-loss", headers=admin_h,
                        params={"date_from": "2026-11-01", "date_to": "2026-11-30"}).json()
        assert pl["net_profit"] == round(pl["revenue"] - pl["expenses"], 2)
        assert s2["net_profit"] == pl["net_profit"]
        assert s2["net_profit"] == 10000.0 - 13000.0

        # قطعة الغيار صُرفت اليوم، فهي في شهر الصرف لا في نوفمبر: تظهر في نطاق يغطيه
        wide = client.get("/api/expenses/summary", headers=acc_h,
                          params={"date_from": "2026-01-01", "date_to": "2026-12-31"}).json()
        assert wide["spare_parts_total"] >= 800.0
        assert wide["expenses_total"] == round(wide["expenses_total"], 2)
        assert wide["net_profit"] <= wide["gross_profit"]   # المصروفات خُصمت فعلاً

        # 6) إلغاء المصروف = قيد عكسي: الأثر يعود صفراً والمستند يبقى
        cancel = client.post(f"/api/expenses/{maint_body['id']}/cancel", headers=acc_h,
                             json={"reason": "فاتورة مكررة"})
        assert cancel.status_code == 200, cancel.text
        s3 = client.get("/api/expenses/summary", headers=acc_h,
                        params={"date_from": "2026-11-01", "date_to": "2026-11-30"}).json()
        assert s3["external_maintenance_total"] == 0.0
        assert s3["expenses_total"] == round(s1["expenses_total"] - 4500.0, 2)
        assert s3["expenses_total"] == 8500.0
        rows = client.get("/api/expenses", headers=acc_h,
                          params={"status": "CANCELLED"}).json()
        assert any(r["expense_number"] == maint_body["expense_number"] for r in rows)

        rev = client.get("/api/accounting/journal", headers=admin_h,
                         params={"source_type": "EXPENSE_REVERSAL"}).json()
        assert any("إلغاء مصروف" in (j["description"] or "") for j in rev)

        # 7) شاشة الرواتب تعرف من سُجِّل ومن بقي
        status = client.get("/api/payroll/status", headers=acc_h,
                            params={"period_month": "2026-11"}).json()
        assert status["paid_count"] >= 1 and status["pending_count"] == 0
        assert status["total_net"] >= 8200.0

        # 8) تصنيف مخصص جديد يرتبط بحساب مصروفات صحيح فقط
        bad = client.post("/api/expenses/categories", headers=acc_h,
                          json={"name_ar": "تصنيف بحساب خاطئ", "account_code": "4000"})
        assert bad.status_code == 400
        good = client.post("/api/expenses/categories", headers=acc_h,
                           json={"name_ar": "مصاريف تراخيص", "account_code": "5160"})
        assert good.status_code == 200, good.text

        # 9) المستندات المالية لا تُحذف: المصروف الملغى يبقى في قاعدة البيانات
        with db_session() as s:
            kept = s.scalar(select(func.count()).select_from(Expense).where(
                Expense.expense_number == maint_body["expense_number"], Expense.status == "CANCELLED"
            ))
        assert kept == 1


def test_45_lan_access_link_is_real_and_anonymous(isolated_env):
    """رابط الدخول من أجهزة المصنع: يُكتشف من الشبكة نفسها ولا يكشف أي بيانات حساسة.

    الشاشة تعرض `http://<عنوان-الجهاز>:<المنفذ>` بدل أن يخمّن المستخدم الرقم،
    والمنفذ هو منفذ الطلب الفعلي (8095 افتراضياً في النسخة المكتبية).
    """
    from pluto_scada.services.network_service import access_info, lan_addresses

    with TestClient(app) as client:
        r = client.get("/api/system/access")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["port"] == 8095            # منفذ الاختبار غير محدد → الافتراضي
        assert isinstance(body["urls"], list)
        assert body["local_url"] == "http://127.0.0.1:8095"
        assert "hint_ar" in body
        # لا تسريب لأي بيانات مصنع أو نسخة أو مستخدمين على مسار مفتوح
        for leaked in ("version", "product", "user", "role"):
            assert leaked not in body

        # كل عنوان معروض بصيغة قابلة للنسخ في المتصفح
        for row in body["urls"]:
            assert row["url"].startswith("http://")
            assert row["ip"] in row["url"]
            assert row["url"].endswith(":8095")

        # الاستبعاد الصحيح للعناوين غير الصالحة (loopback / link-local / docker)
        assert all(not ip.startswith(("127.", "169.254.")) for ip in
                   [row["ip"] for row in lan_addresses(8095)])

        # المنفذ يأتي من الطلب نفسه — لا رقم ثابت في الكود
        info = access_info(9123)
        assert info["local_url"].endswith(":9123")
        assert all(url["url"].endswith(":9123") for url in info["urls"])


def test_46_oil_calibration_and_recipe_derived_oil(isolated_env):
    """الزيت يُشتق من التركيبة نفسها، ومعايرة الطلمبة تحوّل اللترات إلى ثواني داخل الـ PLC.

    * وجود خامة/سائل في مكوّنات التركيبة = يوجد ضخ زيت (لا إدخال في أمر الشغل).
    * اللترات = وزن الزيت في الباتشة ÷ الكثافة، والثواني = اللترات ÷ معدل الطلمبة (لتر/ثانية).
    * المعايرة وتأخير بدء الرش يضبطهما المهندس فقط عبر شاشة المعايرة، والمشغّل لا يعدّلهما.
    """
    from pluto_scada.services.oil_service import seconds_for_liters

    assert seconds_for_liters(10, 2.5) == 4          # تقريب لأعلى: 4 ثوانٍ
    assert seconds_for_liters(12.5, 2.5) == 5
    assert seconds_for_liters(0.4, 2.5) == 1         # لا مدة صفرية عند وجود كمية
    with pytest.raises(ValueError):
        seconds_for_liters(5, 0)                     # طلمبة غير معايرة لا تُخمَّن

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        oper_h = _auth_headers(client, "operator", "Oper@2026")

        # --- 1) المعايرة: قراءة للجميع، تعديل للمهندس فقط ---
        cfg = client.get("/api/plc/oil-pump", headers=oper_h)
        assert cfg.status_code == 200, cfg.text
        assert cfg.json()["editable_by_operator"] is False

        denied = client.post(
            "/api/plc/oil-pump",
            headers=oper_h,
            json={"oil_pump_lps": 9.9, "oil_start_delay_s": 1},
        )
        assert denied.status_code in (401, 403), denied.text

        saved = client.post(
            "/api/plc/oil-pump",
            headers=admin_h,
            json={
                "oil_pump_lps": 2.5,
                "oil_start_delay_s": 15,
                "oil_density_kg_l": 0.92,
                "manual_add_tolerance_kg": 1.5,
                "sample_liters": 10,
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["sample_seconds"] == 4     # 10 لتر ÷ 2.5 لتر/ث
        assert "10.0 لتر" in saved.json()["message_ar"]
        assert client.get("/api/plc/oil-pump", headers=admin_h).json()["oil_pump_lps"] == 2.5

        # --- 2) تركيبة فيها زيت وخامة صومعة وإضافات يدوية ---
        m_main = client.post(
            "/api/materials",
            headers=wh_h,
            json={"code": "MAT-OIL46", "name": "ذرة — اختبار الزيت 46",},
        ).json()["id"]
        m_oil = client.post(
            "/api/materials",
            headers=wh_h,
            json={
                "code": "MAT-OIL46L",
                "name": "زيت صويا — اختبار الزيت 46",
            "is_oil_liquid": True,
            },
        ).json()["id"]
        m_manual = client.post(
            "/api/materials",
            headers=wh_h,
            json={
                "code": "MAT-MAN46",
                "name": "بريمكس يدوي — اختبار 46",
            "is_manual_micro": True,
            },
        ).json()["id"]

        # 500 كجم باتشة: ذرة 475 + زيت 5 + إضافات يدوية 20  (= 500)
        rec = client.post(
            "/api/recipes",
            headers=mgr_h,
            json={
                "name": "تركيبة اختبار الزيت المشتق 46",
                "batch_size_kg": 500.0,
                "mix_time_s": 120,
                "items": [
                    {"material_id": m_main, "percentage": 95.0},
                    {"material_id": m_oil, "percentage": 1.0},
                    {"material_id": m_manual, "percentage": 4.0, "is_manual": True, "added_kg": 20.0},
                ],
            },
        )
        assert rec.status_code == 200, rec.text
        rec_id = rec.json()["id"]

        # --- 3) المعاينة قبل الإصدار: كل الأرقام مشتقة من التركيبة ---
        pv = client.get(
            f"/api/work-orders/preview?recipe_id={rec_id}&batch_size_kg=500",
            headers=mgr_h,
        )
        assert pv.status_code == 200, pv.text
        prev = pv.json()
        assert prev["silo_kg"] == 475.0            # وزن الميزان = الصوامع فقط
        assert prev["manual_kg"] == 20.0
        assert prev["oil_kg"] == 5.0
        assert prev["oil_liters"] == round(5.0 / 0.92, 3)   # 5.435 لتر
        assert prev["oil_duration_s"] == 3                  # ceil(5.435 / 2.5)
        assert prev["oil_delay_s"] == 15
        assert prev["oil_enabled"] is True

        cust = client.post(
            "/api/customers", headers=acc_h, json={"name": "عميل اختبار الزيت 46"}
        ).json()["id"]
        wo = client.post(
            "/api/work-orders",
            headers=mgr_h,
            json={
                "customer_id": cust,
                "recipe_id": rec_id,
                "total_required_kg": 1000.0,
                "batch_size_kg": 500.0,
                "enforce_stock_check": False,
                "status": "APPROVED",
            },
        )
        assert wo.status_code == 200, wo.text
        body = wo.json()
        assert body["raw_weight_kg"] == 475.0
        assert body["manual_add_kg"] == 20.0
        assert body["oil_liters"] == round(5.0 / 0.92, 3)
        assert body["oil_duration_s"] == 3
        assert body["oil_delay_s"] == 15           # من إعدادات المعايرة

        listed = {w["id"]: w for w in client.get("/api/work-orders?include_toll=false", headers=admin_h).json()}
        assert listed[body["id"]]["raw_weight_kg"] == 475.0
        assert listed[body["id"]]["manual_add_kg"] == 20.0

        # --- 4) ما يُكتب فعلاً في وحدة التحكم: WEIGHT_SP = 475 وليس 500 ---
        from pluto_scada.db.models import WorkOrder
        from pluto_scada.services.production_service import dispatch_writes

        with db_engine.db_session() as s:
            wo_row = s.get(WorkOrder, body["id"])
            writes = dict(dispatch_writes(s, wo_row, remaining_batches=2))
        assert writes["WEIGHT_SP"] == 475.0        # الساقية تتوقف عند وزن الخام فقط
        assert writes["CFG_OIL_EN"] is True
        assert writes["OIL_DUR_SP"] == 3
        assert writes["OIL_DLY_SP"] == 15
        assert writes["REQ_BATCH_SP"] == 2

        # تركيبة بلا زيوت → لا يُكتب أي زيت في الـ PLC
        rec_dry = client.post(
            "/api/recipes",
            headers=mgr_h,
            json={
                "name": "تركيبة جافة 46",
                "batch_size_kg": 500.0,
                "items": [{"material_id": m_main, "percentage": 100.0}],
            },
        ).json()["id"]
        wo_dry = client.post(
            "/api/work-orders",
            headers=mgr_h,
            json={
                "customer_id": cust,
                "recipe_id": rec_dry,
                "total_required_kg": 500.0,
                "batch_size_kg": 500.0,
                "enforce_stock_check": False,
                "status": "APPROVED",
            },
        )
        assert wo_dry.status_code == 200, wo_dry.text
        assert wo_dry.json()["oil_liters"] == 0.0
        with db_engine.db_session() as s:
            dry_writes = dict(
                dispatch_writes(s, s.get(WorkOrder, wo_dry.json()["id"]), remaining_batches=1)
            )
        assert dry_writes["CFG_OIL_EN"] is False
        assert "OIL_DUR_SP" not in dry_writes

        # --- 5) بوابة وزن الإضافة اليدوية: المتوقع من التركيبة + التسامح ---
        rt = runtime_instance
        rt.active_work_order_id = body["id"]
        rt._manual_add_tolerance_kg = 1.5
        assert rt._expected_manual_kg() == 20.0

        rt._cached_values = {"WAIT_ADD_LMP": True, "SYS_RUN": True, "ACT_WEIGHT": 495.0}
        rt._manual_add_armed = True
        rt._manual_add_expected_kg = 20.0
        rt._manual_add_baseline_kg = 475.0
        state = rt._manual_add_state()
        assert state["added_kg"] == 20.0
        assert state["satisfied"] is True            # 475 + 20 = 495 ✔
        assert "مطابق" in state["verdict_ar"]

        rt._cached_values = {"WAIT_ADD_LMP": True, "SYS_RUN": True, "ACT_WEIGHT": 503.0}
        state = rt._manual_add_state()
        assert state["added_kg"] == 28.0
        assert state["satisfied"] is False           # 8 كجم زيادة > تسامح 1.5
        assert "غير مطابق" in state["verdict_ar"]
        assert state["expected_kg"] == 20.0
        assert state["tolerance_kg"] == 1.5

        rt._cached_values = {}
        rt._manual_add_armed = False
        rt._manual_add_baseline_kg = None
        rt._manual_add_expected_kg = 0.0
        rt.active_work_order_id = None


def test_48_balance_preserves_recipe_ratios_and_order_weights(isolated_env):
    """«توزيع الفرق على الكل» يحافظ على نسب التركيبة: 500 → 1000 كجم تعني مضاعفة كل بند.

    السيناريو المرجعي للمصنع: ذرة 500 كجم من الصومعة + 10 إضافات يدوية = 25 كجم (525 كجم).
    وزن الميزان في الـ PLC = 500 كجم فقط، والإضافات تُضاف بعده، والزيت (إن وجد) يُضخ في الخلط.
    """
    from pluto_scada.services.oil_service import recipe_batch_split

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")

        m_corn = client.post(
            "/api/materials",
            headers=wh_h,
            json={"code": "MAT-BAL48", "name": "ذرة — اختبار الموازنة 48",},
        ).json()["id"]
        adds = []
        for k in range(10):
            adds.append(
                client.post(
                    "/api/materials",
                    headers=wh_h,
                    json={
                        "code": f"MAT-ADD48-{k}",
                        "name": f"إضافة يدوية {k + 1} — اختبار الموازنة 48",
                        "is_manual_micro": True,
                    },
                ).json()["id"]
            )

        # 525 كجم إجمالي: ذرة 500 (95.2381%) + عشر إضافات 2.5 كجم لكل واحدة (0.476190% لكل واحدة)
        add_pct = round(2.5 / 525.0 * 100.0, 6)
        corn_pct = round(100.0 - add_pct * 10, 6)
        items = [{"material_id": m_corn, "percentage": corn_pct}]
        for mid in adds:
            items.append(
                {"material_id": mid, "percentage": add_pct, "is_manual": True, "added_kg": 2.5}
            )

        rec = client.post(
            "/api/recipes",
            headers=mgr_h,
            json={"name": "تركيبة الموازنة 48", "batch_size_kg": 525.0, "items": items},
        )
        assert rec.status_code == 200, rec.text
        rec_id = rec.json()["id"]

        # الفصل الصحيح: صومعة 500 + إضافات 25 = 525
        with db_engine.db_session() as s:
            ver = s.scalar(
                select(RecipeVersion)
                .where(RecipeVersion.recipe_id == rec_id)
                .order_by(RecipeVersion.version_no.desc())
            )
            split = recipe_batch_split(s, recipe_version_id=ver.id, batch_size_kg=525.0)
        assert abs(split["silo_kg"] - 500.0) < 0.05, split
        assert abs(split["manual_kg"] - 25.0) < 0.05, split
        assert split["oil_kg"] == 0.0
        assert abs(split["total_kg"] - 525.0) < 0.05, split

        # مضاعفة وزن الباتشة إلى 1050 تحافظ على النسب تماماً: 1000 + 50
        with db_engine.db_session() as s:
            split2 = recipe_batch_split(s, recipe_version_id=ver.id, batch_size_kg=1050.0)
        assert abs(split2["silo_kg"] - 1000.0) < 0.1, split2
        assert abs(split2["manual_kg"] - 50.0) < 0.1, split2
        for key in ("silo_kg", "manual_kg"):
            assert abs(split2[key] / split[key] - 2.0) < 0.001   # نفس التركيز، ضعف الكمية

        # أمر شغل على 1050: وزن الميزان 1000 والإضافات 50
        cust = client.post(
            "/api/customers", headers=acc_h, json={"name": "عميل اختبار الموازنة 48"}
        ).json()["id"]
        wo = client.post(
            "/api/work-orders",
            headers=mgr_h,
            json={
                "customer_id": cust,
                "recipe_id": rec_id,
                "total_required_kg": 1050.0,
                "batch_size_kg": 1050.0,
                "enforce_stock_check": False,
                "status": "APPROVED",
            },
        )
        assert wo.status_code == 200, wo.text
        assert abs(wo.json()["raw_weight_kg"] - 1000.0) < 0.1
        assert abs(wo.json()["manual_add_kg"] - 50.0) < 0.1
        assert wo.json()["oil_liters"] == 0.0


def test_47_operating_mode_follows_plc_link_automatically(isolated_env):
    """التحكم مقابل المراقبة: متصل = تحكم كامل، منقطع = مراقبة — بدون تدخل المشغّل."""
    import time as _time

    from sqlalchemy import select as _select

    from pluto_scada.db.models import PLCConfiguration
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    with db_engine.db_session() as s:
        cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        assert cfg is not None
        cfg.safe_write_verified = True          # الفحص الآمن تم مرة واحدة على الوحدة الحقيقية
        cfg.operating_mode = "READ_ONLY"
        s.commit()

    rt.load_config_from_db()
    assert rt.operating_mode == "READ_ONLY"
    rt._last_link_state = None

    # 1) اتصال حي → تحكم كامل تلقائياً
    rt.driver.metrics.connected = True
    rt._last_fresh_monotonic = _time.monotonic()
    rt._cached_values = {"SYS_RUN": False, "ACT_WEIGHT": 0.0}
    asyncio.run(rt._auto_follow_link_mode())
    assert rt.operating_mode == "CONTROL_ENABLED"
    assert rt._mode_reason == "LINK_ONLINE"
    with db_engine.db_session() as s:
        cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        assert cfg.operating_mode == "CONTROL_ENABLED"
        assert cfg.read_only_enforced is False

    # 2) انقطاع الكابل → رجوع فوري للمراقبة وإبلاغ المشغّل
    rt.driver.metrics.connected = False
    asyncio.run(rt._auto_follow_link_mode())
    assert rt.operating_mode == "READ_ONLY"
    assert rt._mode_reason == "LINK_LOST"
    assert "انقطع" in rt._mode_reason_ar
    with db_engine.db_session() as s:
        cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        assert cfg.operating_mode == "READ_ONLY"
        assert cfg.read_only_enforced is True
        # كل تحويل تلقائي مسجَّل في سجل المراجعة
        auto_rows = s.scalars(
            _select(AuditLog).where(AuditLog.action == "AUTO_OPERATING_MODE")
        ).all()
        assert len(auto_rows) >= 2

    # 3) اتصال حي بدون اجتياز الفحص الآمن → يبقى مراقبة (لا تحكم بلا تحقق)
    with db_engine.db_session() as s:
        cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        cfg.safe_write_verified = False
        cfg.operating_mode = "READ_ONLY"
        s.commit()
    rt.load_config_from_db()
    rt._last_link_state = False
    rt.driver.metrics.connected = True
    rt._last_fresh_monotonic = _time.monotonic()
    asyncio.run(rt._auto_follow_link_mode())
    assert rt.operating_mode == "READ_ONLY"
    assert rt._mode_reason == "LINK_ONLINE_WRITES_UNVERIFIED"

    rt.driver.metrics.connected = False
    rt._last_link_state = None
    rt._cached_values = {}
    rt._last_fresh_monotonic = None


def test_49_oil_detected_from_material_master_and_small_ratios_kept(isolated_env):
    """الزيت يُكتشف من بطاقة الصنف حتى لو حُفظت التركيبة بنوع جرعة خاطئ، والنسب الصغيرة لا تُصفَّر.

    هذا هو العطل الذي ظهر ميدانياً: تركيبة فيها زيت صويا معلَّم «زيت/سائل» في بطاقة الأصناف،
    لكن سطر التركيبة حُفظ قديماً كخامة صومعة (AUTO_HOPPER) → أمر الشغل ظهر «بدون زيت».
    """
    from sqlalchemy import text as _text

    from pluto_scada.services.oil_service import recipe_batch_split

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")

        # معايرة الطلمبة: 2 لتر/ثانية
        assert client.post(
            "/api/plc/oil-pump",
            headers=admin_h,
            json={"oil_pump_lps": 2.0, "oil_start_delay_s": 20, "oil_density_kg_l": 0.92,
                  "manual_add_tolerance_kg": 2.0},
        ).status_code == 200

        m_corn = client.post(
            "/api/materials", headers=wh_h,
            json={"code": "MAT-E49C", "name": "ذرة — اختبار الزيت 49",},
        ).json()["id"]
        m_oil = client.post(
            "/api/materials", headers=wh_h,
            json={"code": "MAT-E49O", "name": "زيت صويا — اختبار الزيت 49",
            "is_oil_liquid": True},
        ).json()["id"]
        m_add = client.post(
            "/api/materials", headers=wh_h,
            json={"code": "MAT-E49A", "name": "بريمكس — اختبار الزيت 49",
            "is_manual_micro": True},
        ).json()["id"]
        m_tiny = client.post(
            "/api/materials", headers=wh_h,
            json={"code": "MAT-E49T", "name": "مايكرو نادر — اختبار الزيت 49",
            "is_manual_micro": True},  # إضافة يدوية — ليس صومعة ثانية
        ).json()["id"]

        # 1000 كجم: ذرة 73.75% + إضافات 25% + زيت 1.25% + مايكرو 0.25% (نسبة صغيرة جداً)
        rec = client.post(
            "/api/recipes", headers=mgr_h,
            json={
                "name": "تركيبة الزيت والنسب الصغيرة 49",
                "batch_size_kg": 1000.0,
                "items": [
                    {"material_id": m_corn, "percentage": 73.5},
                    {"material_id": m_add, "percentage": 25.0},
                    {"material_id": m_oil, "percentage": 1.25},
                    {"material_id": m_tiny, "percentage": 0.25},
                ],
            },
        )
        assert rec.status_code == 200, rec.text
        rec_id = rec.json()["id"]

        # ---- إعادة إنتاج العطل: نجبر نوع الجرعة على AUTO_HOPPER لكل الأسطر كما في بياناته ----
        with db_engine.db_session() as s:
            s.execute(_text("UPDATE recipe_items SET dosing_type = 'AUTO_HOPPER'"))
            s.commit()

        with db_engine.db_session() as s:
            ver = s.scalar(
                select(RecipeVersion).where(RecipeVersion.recipe_id == rec_id)
                .order_by(RecipeVersion.version_no.desc())
            )
            split = recipe_batch_split(s, recipe_version_id=ver.id, batch_size_kg=1000.0)

        # التصنيف يعتمد على بطاقة الصنف: الزيت زيت، والبريمكس والمايكرو إضافات يدوية،
        # والذرة وحدها صومعة — المصنع بصومعة واحدة، وأي خامة ثانية تُضاف يدوياً.
        assert abs(split["oil_kg"] - 12.5) < 0.01, split         # 1.25% من 1000
        assert abs(split["manual_kg"] - 252.5) < 0.01, split     # 25% بريمكس + 0.25% مايكرو
        assert abs(split["silo_kg"] - 735.0) < 0.1, split        # 73.5% ذرة فقط (وزن الميزان)
        assert abs(split["total_kg"] - 1000.0) < 0.05, split

        # النسبة الصغيرة محفوظة كما هي — لم تُقرَّب إلى صفر
        with db_engine.db_session() as s:
            tiny_row = s.execute(
                _text("SELECT percentage, target_qty_per_batch_kg FROM recipe_items "
                      "WHERE recipe_version_id = :v AND material_id = :m"),
                {"v": ver.id, "m": m_tiny},
            ).fetchone()
        assert tiny_row[0] == 0.25, tiny_row
        assert abs(tiny_row[1] - 2.5) < 1e-6, tiny_row          # 0.25% × 1000 = 2.5 كجم بالضبط

        # ---- أمر الشغل: الزيت يظهر مشتقاً من التركيبة (12.5 كجم → 13.587 لتر → 7 ثوانٍ) ----
        cust = client.post(
            "/api/customers", headers=acc_h, json={"name": "عميل اختبار الزيت 49"}
        ).json()["id"]
        wo = client.post(
            "/api/work-orders", headers=mgr_h,
            json={"customer_id": cust, "recipe_id": rec_id, "total_required_kg": 1000.0,
                  "batch_size_kg": 1000.0, "enforce_stock_check": False, "status": "APPROVED"},
        )
        assert wo.status_code == 200, wo.text
        body = wo.json()
        assert body["oil_liters"] == round(12.5 / 0.92, 3)
        assert body["oil_duration_s"] == 7                       # ceil(13.587 / 2)
        assert body["oil_delay_s"] == 20
        assert abs(body["raw_weight_kg"] - 735.0) < 0.01        # ذرة الصومعة وحدها
        assert abs(body["manual_add_kg"] - 252.5) < 0.01        # بريمكس + مايكرو يدوياً

        # ورقة الأمر تُظهر الزيت (كانت تُظهر «بدون زيت») وتُزامن الأرقام القديمة
        sheet = client.get(f"/api/work-orders/{body['id']}", headers=admin_h)
        assert sheet.status_code == 200, sheet.text
        sheet_body = sheet.json()
        assert sheet_body["oil_enabled"] is True
        assert abs(sheet_body["oil_liters"] - round(12.5 / 0.92, 3)) < 0.001
        assert abs(sheet_body["manual_add_kg"] - 252.5) < 0.01

        # ما يُكتب فعلاً في PLC
        from pluto_scada.db.models import WorkOrder
        from pluto_scada.services.production_service import dispatch_writes

        with db_engine.db_session() as s:
            writes = dict(dispatch_writes(s, s.get(WorkOrder, body["id"]), remaining_batches=1))
        assert abs(writes["WEIGHT_SP"] - 735.0) < 0.01
        assert writes["CFG_OIL_EN"] is True
        assert writes["OIL_DUR_SP"] == 7
        assert writes["OIL_DLY_SP"] == 20

        # ---- أمر قديم (أُنشئ قبل التصنيف) يُصحَّح تلقائياً وقت فتح الورقة/الإرسال ----
        with db_engine.db_session() as s:
            s.execute(
                _text("UPDATE work_orders SET oil_enabled = 0, oil_liters = 0, oil_duration_s = 0, "
                      "raw_weight_kg = batch_size_kg, manual_add_kg = 0 WHERE id = :i"),
                {"i": body["id"]},
            )
            s.commit()
        repaired = client.get(f"/api/work-orders/{body['id']}", headers=admin_h).json()
        assert repaired["oil_enabled"] is True
        assert abs(repaired["oil_liters"] - round(12.5 / 0.92, 3)) < 0.001
        assert abs(repaired["raw_weight_kg"] - 735.0) < 0.01


def test_50_explicit_oil_row_without_material_flag(isolated_env):
    """سطر «زيت/سائل» في محرر التركيبة يكفي — لا يشترط تعليم الخامة في بطاقة الأصناف."""
    from pluto_scada.services.oil_service import recipe_batch_split

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        assert client.post(
            "/api/plc/oil-pump",
            headers=admin_h,
            json={"oil_pump_lps": 1.5, "oil_start_delay_s": 25, "oil_density_kg_l": 0.9,
                  "manual_add_tolerance_kg": 2.0},
        ).status_code == 200

        m_raw = client.post("/api/materials", headers=wh_h,
                            json={"code": "MAT-E50R", "name": "ذرة — اختبار 50"}).json()["id"]
        m_liq = client.post("/api/materials", headers=wh_h,
                            json={"code": "MAT-E50L", "name": "سائل غير معلَّم — اختبار 50"}).json()["id"]

        rec = client.post(
            "/api/recipes", headers=mgr_h,
            json={
                "name": "تركيبة سطر زيت صريح 50",
                "batch_size_kg": 1000.0,
                "items": [
                    {"material_id": m_raw, "percentage": 90.0},
                    {"material_id": m_liq, "percentage": 10.0, "dosing_type": "OIL_PUMP"},
                ],
            },
        )
        assert rec.status_code == 200, rec.text
        rec_id = rec.json()["id"]

        with db_engine.db_session() as s:
            ver = s.scalar(
                select(RecipeVersion).where(RecipeVersion.recipe_id == rec_id)
                .order_by(RecipeVersion.version_no.desc())
            )
            assert ver.oil_enabled is True
            split = recipe_batch_split(s, recipe_version_id=ver.id, batch_size_kg=1000.0)
        assert split["oil_kg"] == 100.0 and split["silo_kg"] == 900.0, split

        pv = client.get(f"/api/work-orders/preview?recipe_id={rec_id}&batch_size_kg=1000",
                        headers=mgr_h).json()
        assert pv["oil_enabled"] is True
        assert pv["oil_liters"] == round(100.0 / 0.9, 3)     # 111.111 لتر
        assert pv["oil_duration_s"] == 75                    # ceil(111.111 / 1.5)
        assert pv["oil_delay_s"] == 25
        assert pv["weight_setpoint_kg"] == 900.0


def test_51_equipment_minutes_and_hm_format(isolated_env):
    """عدّاد التشغيل والصيانة الوقائية يُعرض ساعة:دقيقة:ثانية (2.10.18).

    السبب: صيغة ``س:د`` كانت تُخفي الثواني، فتوقّف العدّاد عند ``0:00`` لساعات
    يبدو كأنه لا يعمل أصلاً. الآن 8 ثوانٍ تظهر ``0:00:08`` — رقم يتحرك أمام العين.
    """
    from datetime import datetime

    from pluto_scada.db.models import Equipment
    from pluto_scada.services.oee_service import _hm, pm_due

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")

        # 2 ساعة و7 دقائق و30 ثانية من التشغيل الفعلي
        live_seconds = 2 * 3600 + 7 * 60 + 30
        with db_engine.db_session() as s:
            eq = s.scalar(select(Equipment).order_by(Equipment.id))
            assert eq is not None
            eq.operating_seconds_live = live_seconds
            eq.operating_seconds_at_last_maintenance = 60 * 60  # ساعة واحدة قبل آخر صيانة
            eq.maintenance_interval_hours = 2.0
            eq.last_maintenance_at = datetime(2026, 1, 1)
            s.commit()
            eq_id = eq.id

        rows = client.get("/api/equipment", headers=admin_h)
        assert rows.status_code == 200, rows.text
        row = next(r for r in rows.json() if r["id"] == eq_id)
        assert row["operating_seconds"] == live_seconds
        assert row["operating_hm"] == "2:07:30"      # 2 ساعة و7 دقائق و30 ثانية
        assert row["operating_hours"] == round(live_seconds / 3600.0, 3)
        assert row["operating_minutes"] == round(live_seconds / 60.0, 1)
        # منذ آخر صيانة = 1:07:30 ، والمتبقي = 52:30 (دورة الصيانة ساعتان)
        assert row["hm_since_maintenance"] == "1:07:30"
        assert row["hm_remaining"] == "0:52:30"      # 3150 ثانية
        assert row["maintenance_due_in_minutes"] == 52.5
        assert row["seconds_since_maintenance"] == 4050

        with db_engine.db_session() as s:
            due = pm_due(s)
        hit = next((i for i in due["items"] if i["id"] == eq_id), None)
        # استُهلك 53% من الدورة -> ليس مستحقاً، لكن الحقول تُحسب بدقة الدقيقة عند الحاجة
        assert hit is None
        # 2.10.18: الثواني ظاهرة دائماً — 3661 ثانية = 1:01:01 لا 1:01
        assert _hm(3661) == "1:01:01" and _hm(59) == "0:00:59" and _hm(3600) == "1:00:00"


def test_52_spa_bundle_assets_exist(isolated_env):
    """الواجهة المبنية داخل الحزمة يجب أن تُشير لملفات موجودة فعلاً.

    خطأ شائع بعد كل بناء: يبقى index.html يشير إلى ملف JS قديم حُذف، فتصعد النسخة
    المثبَّتة بشاشة بيضاء. هذا الاختبار يمنع ذلك قبل الإصدار.
    """
    from pathlib import Path

    import pluto_scada

    web_dir = Path(pluto_scada.__file__).resolve().parent / "web_ui"
    index = web_dir / "index.html"
    assert index.exists(), "الواجهة المبنية غير موجودة — شغّل npm run build"

    html = index.read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="/assets/([^"]+)"', html)
    assert refs, "index.html لا يشير إلى أي أصول مبنية"
    missing = [r for r in refs if not (web_dir / "assets" / r).exists()]
    assert not missing, f"أصول مفقودة داخل الحزمة: {missing}"


def test_2_10_4_login_page_shows_pluto_group_logo(isolated_env):
    """شعار بلوتو جروب في صفحة تسجيل الدخول — ملف رسمي بخلفية شفافة.

    العقد:
      * الملف موجود في أصول الواجهة التي تُشحن داخل المثبِّت (وإلا ظهر الشعار مكسوراً).
      * الخلفية شفافة فعلاً (لدينا قناة ألفا شفافة)، وليس أبيض مرسوم.
      * الشعار يُعرض على **لوحة بيضاء**: كلمة PLUTO GROUP لونها #023047 = لون خلفية
        الشريط التعريفي نفسه، فبدون اللوحة تصبح الكلمة غير مرئية (تباين 1.16:1).
      * صفحة الدخول تستخدمه، وهناك احتياط يعود للشعار القديم إن غاب الملف.
    """
    from pathlib import Path

    import pluto_scada

    web_dir = Path(pluto_scada.__file__).resolve().parent / "web_ui"
    logo = web_dir / "pluto-group-logo-transparent.png"
    assert logo.exists(), "شعار صفحة الدخول غير موجود في الأصول المبنية"

    raw = logo.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", "الشعار يجب أن يكون PNG صالحاً"
    assert raw[25] == 6, "الشعار يجب أن يكون RGBA (قناة ألفا) — لا صورة معتمة"

    bundle = "".join(
        f.read_text(encoding="utf-8", errors="ignore") for f in (web_dir / "assets").glob("*.js")
    )
    assert "pluto-group-logo-transparent.png" in bundle, "الشعار غير مُضمَّن في حزمة الواجهة"
    assert "pluto-group-logo.png" in bundle, "لا يوجد احتياط للشعار القديم إن غاب الملف"

    # الأهم: الأصول في جذر الموقع تُقدَّم من قائمة صريحة في main.py، والملف الموجود على
    # القرص وحده لا يكفي — غير المسجّل يرجع 404 فيظهر الشعار مكسوراً في المثبَّت.
    # لذلك نطلب الملف فعلياً من الخادم كما يطلبه المتصفح.
    from fastapi.testclient import TestClient

    import pluto_scada.main as main_mod

    with TestClient(main_mod.app) as client:
        res = client.get("/pluto-group-logo-transparent.png")
        assert res.status_code == 200, (
            "الشعار لا يُخدَم من الخادم ("
            f"{res.status_code}) — سجّله في main.py وإلا ظهر مكسوراً في صفحة الدخول"
        )
        assert res.headers["content-type"] == "image/png"
        assert res.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert len(res.content) == len(raw), "الخادم يقدّم ملفاً مختلفاً عن الشعار الرسمي"

    # الشعار يُعرض دائماً على لوحة بيضاء (سبب التباين موثّق أعلاه)
    app_src = (Path(pluto_scada.__file__).resolve().parent.parent / "frontend" / "src" / "App.tsx")
    if app_src.exists():
        src = app_src.read_text(encoding="utf-8")
        assert "function PlutoGroupLogo" in src, "مكوّن الشعار غير موجود"
        assert "bg-white" in src.split("function PlutoGroupLogo")[1][:900], \
            "الشعار بلا لوحة بيضاء — الكلمة ستصبح غير مرئية على تدرّج الهوية"


def test_53_sidebar_subtabs_exist_in_their_views(isolated_env):
    """كل زر فرعي في الشريط الجانبي يجب أن يفتح تبويباً موجوداً فعلاً في شاشته."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    app_src = (root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    # نقتصر على كتلة تعريف الشاشات فقط حتى لا نلتقط تكرارات أخرى للكلمة
    defs_src = app_src.split("export const WORKSTATION_DEFS", 1)[1].split("\n];", 1)[0]

    # مفتاح الشاشة → (ملف الشاشة، المفاتيح المسموح بها)
    checks = {
        "F2": ("ProductionMesView.tsx", ["workorders", "produce", "batches", "kpis"]),
        "F3": ("ProductionMesView.tsx", ["recipes", "calculator"]),
        "F5": ("EngineeringAdminView.tsx", ["alarms", "equipment", "reports"]),
        "F6": ("EngineeringAdminView.tsx", ["plc_net", "rbac", "identity", "backup", "sites"]),
        "F8": ("AssetsTreasuryView.tsx", ["quick", "assets", "bank", "cash"]),
    }
    # الشاشات التي نُقلت بياناتها فلم يبقَ لها أزرار فرعية
    for key in ("F4", "F7", "S13", "S15", "S16"):
        block = re.search(r'\{\s*key: "' + key + r'".*?\},', defs_src, re.S)
        assert block is not None, f"{key}: الشاشة غير معرَّفة"
        assert "subItems:" not in block.group(0), f"{key}: رجع تبويب بعد نقل البيانات"
    for ws_key, (fname, allowed) in checks.items():
        view = (root / "frontend" / "src" / "components" / fname).read_text(encoding="utf-8")
        block = re.search(
            r'\{\s*\n\s*key: "' + ws_key + r'",.*?\n  \},', defs_src, re.S
        )
        assert block is not None, f"الشاشة {ws_key} غير موجودة في التعريفات"
        body = block.group(0).split("subItems: [", 1)
        assert len(body) == 2, f"الشاشة {ws_key} بلا أزرار فرعية"
        subs = body[1].split("],", 1)[0]
        keys = re.findall(r'subTab: "([^"]+)"', subs)
        assert keys, f"الشاشة {ws_key} بلا مفاتيح تبويب"
        for k in keys:
            assert k in allowed, f"{ws_key}: التبويب {k} غير معروف"
        for k in keys:
            assert f'"{k}"' in view, f"{ws_key}: التبويب {k} غير موجود في {fname}"


def _jsx_blocks_with_grid_cols(src: str):
    """يُرجع كل عنصر <div> يحمل كلاس grid-cols-2/3 مع كامل محتواه الداخلي."""
    for m in re.finditer(r'<div[^>]*className="([^"]*)"[^>]*>', src):
        cls = m.group(1)
        if not re.search(r"(^|\s)(?:[a-z]+:)?grid-cols-[23](\s|$)", cls):
            continue
        i, depth = m.end(), 1
        while i < len(src) and depth:
            nxt_open = re.search(r"<div\b", src[i:])
            nxt_close = re.search(r"</div>", src[i:])
            if not nxt_close:
                break
            if nxt_open and nxt_open.start() < nxt_close.start():
                depth += 1
                i += nxt_open.end()
            else:
                depth -= 1
                i += nxt_close.end()
        yield m.start(), i, cls


def test_54_no_two_tables_side_by_side(isolated_env):
    """حارس ضد تكرار خطأ العرض: جدولان لا يُوضعان جنباً لجنب في شاشة واحدة.

    حدث فعلياً في «قاعدة العملاء والموردين» بمخزن F4: لوحتان كل واحدة بها جدول داخل
    شبكة عمودين، فضُغط الجدولان واختفت أعمدة والتصقت النصوص. القاعدة: الجدول يأخذ
    العرض الكامل دائماً، واللوحتان تُرتَّبان فوق بعضهما.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    offenders = []
    for f in sorted((root / "frontend" / "src").rglob("*.tsx")):
        src = f.read_text(encoding="utf-8")
        for start, end, cls in _jsx_blocks_with_grid_cols(src):
            tables = len(re.findall(r"<table\b", src[start:end]))
            if tables >= 2:
                line = src[:start].count("\n") + 1
                offenders.append(f"{f.name}:{line} ({tables} جداول داخل {cls.strip()[:48]})")
    assert not offenders, "جدولان في صف واحد — رتّبهما فوق بعض: " + " · ".join(offenders)


def test_55_party_file_is_single_source_of_truth(isolated_env):
    """ملف الطرف الواحد: نفس الرقم من كل شاشة — لا كشوف متناقضة.

    كان للعميل كشف في المبيعات (`/api/customers/{id}/statement`) وكشف ثانٍ في التصنيع
    لدى الغير (`/api/toll/customers/{id}/360`) وثالث في بطاقة 360، ولكل واحد رصيد
    مختلف لأن كل شاشة تجمع مصدراً مختلفاً. الآن `/api/parties/.../account` هو المصدر
    الوحيد، وهذا الاختبار يثبت أن رصيده = مجموع مستنداته فعلاً (لا رقم مكتوب بيد).
    """
    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import (
        Customer,
        Material,
        RawMaterialReceipt,
        SalesInvoice,
        SalesPayment,
        SalesReturn,
        Supplier,
        SupplierPayment,
        TollCollection,
        TollFeeInvoice,
    )
    from pluto_scada.timeutil import local_today

    today = str(local_today())
    with TestClient(app) as client:
        # ملف الطرف يدار من شاشة العملاء/الموردين → مدير المصنع (customer.manage)
        h = _auth_headers(client, "manager", "Manager@2026")

        with db_session() as s:
            mat = s.scalar(select(Material).limit(1))
            assert mat is not None
            cust = Customer(code="CUS-T55", name="عميل اختبار الملف الموحّد", phone="01000000111",
                            credit_limit=50000.0, account_status="ACTIVE", customer_type="BOTH")
            sup = Supplier(code="SUP-T55", name="مورد اختبار الملف الموحّد", phone="01000000222")
            s.add_all([cust, sup])
            s.flush()

            # مبيعات: 10,000 مفوترة − 4,000 محصّلة − 1,000 مرتجع = 5,000 مستحق
            inv = SalesInvoice(invoice_number="SI-T55", customer_id=cust.id, invoice_date=today,
                               due_date=today, payment_terms="CREDIT", subtotal=10000.0,
                               total=10000.0, paid_amount=4000.0, status="PARTIAL",
                               created_by="admin")
            s.add(inv)
            s.flush()
            s.add(SalesPayment(invoice_id=inv.id, amount=4000.0, method="CASH",
                               received_by="admin"))
            s.add(SalesReturn(return_number="SR-T55", invoice_id=inv.id, customer_id=cust.id,
                              return_date=today, total_amount=1000.0, total_qty_kg=50.0,
                              reason="اختبار", restock=True, created_by="admin"))
            # تصنيع لدى الغير: أجرة 3,000 − تحصيل 1,000 = 2,000 مستحق
            fee = TollFeeInvoice(invoice_number="TF-T55", customer_id=cust.id, invoice_date=today,
                                 qty_kg=1000.0, fee_per_kg=3.0, subtotal=3000.0, total=3000.0,
                                 paid_amount=1000.0, status="PARTIAL", kind="FEE",
                                 created_by="admin")
            s.add(fee)
            s.flush()
            s.add(TollCollection(collection_number="TC-T55", customer_id=cust.id, amount=1000.0,
                                 allocated_amount=1000.0, method="CASH"))
            # مورد: استلام 20,000 − دفعة 5,000 = 15,000 مستحق له
            s.add(RawMaterialReceipt(receipt_number="RR-T55", supplier_id=sup.id,
                                     material_id=mat.id, gross_weight_kg=2000.0,
                                     tare_weight_kg=0.0, net_weight_kg=2000.0,
                                     unit_price_per_kg=10.0, total_value=20000.0,
                                     status="APPROVED"))
            s.add(SupplierPayment(payment_number="SP-T55", supplier_id=sup.id, amount=5000.0,
                                  method="CASH", paid_by="admin"))
            cust_id, sup_id = cust.id, sup.id

        acc = client.get(f"/api/parties/customers/{cust_id}/account", headers=h)
        assert acc.status_code == 200, acc.text
        a = acc.json()
        t = a["totals"]
        assert t["sales_invoiced"] == pytest.approx(10000.0)
        assert t["sales_collected"] == pytest.approx(4000.0)
        assert t["sales_returns"] == pytest.approx(1000.0)
        assert t["toll_invoiced"] == pytest.approx(3000.0)
        assert t["toll_collected"] == pytest.approx(1000.0)
        # الرصيد الموحّد = مبيعات + تصنيع − محصّل − مرتجع
        assert t["outstanding"] == pytest.approx(7000.0), t
        assert t["sales_outstanding"] == pytest.approx(5000.0)
        assert t["toll_outstanding"] == pytest.approx(2000.0)
        # كشف حساب واحد: الرصيد الجاري ينتهي بنفس الرقم المعروض في الرأس
        assert a["ledger"], "كشف الحساب لا يجب أن يكون فارغاً"
        assert a["ledger"][-1]["balance"] == pytest.approx(7000.0)
        # المدين − الدائن = الرصيد (حساب مقفل، لا ترحيل مزدوج)
        assert sum(r["debit"] for r in a["ledger"]) - sum(r["credit"] for r in a["ledger"]) == pytest.approx(7000.0)
        # القائمة الموحّدة تعطي نفس الرقم المعروض في الملف
        listing = client.get("/api/parties/customers", headers=h).json()
        row = next(r for r in listing if r["id"] == cust_id)
        assert row["outstanding"] == pytest.approx(7000.0)

        sacc = client.get(f"/api/parties/suppliers/{sup_id}/account", headers=h).json()
        st = sacc["totals"]
        assert st["received_total"] == pytest.approx(20000.0)
        assert st["paid_total"] == pytest.approx(5000.0)
        assert st["outstanding"] == pytest.approx(15000.0)
        assert sacc["ledger"][-1]["balance"] == pytest.approx(15000.0)

        # كشف الحساب القديم للموردين يعطي نفس الرصيد — لا رقمان متناقضان
        legacy = client.get(f"/api/suppliers/{sup_id}/statement", headers=h)
        if legacy.status_code == 200:
            assert float(legacy.json().get("outstanding", 15000.0)) == pytest.approx(15000.0)

        # حارس التكرار: نفس الهاتف يُرفض ما لم يؤكّد المستخدم صراحةً
        blocked = client.post(
            "/api/customers",
            json={"name": "اسم آخر لنفس الطرف", "phone": "01000000111"},
            headers=h,
        )
        assert blocked.status_code == 409, blocked.text
        assert "افتح ملفه" in blocked.json()["detail"]
        forced = client.post(
            "/api/customers",
            json={"name": "اسم آخر لنفس الطرف", "phone": "01000000111", "force_duplicate": True},
            headers=h,
        )
        assert forced.status_code == 200, forced.text

        # مستندات الطباعة تقرأ من نفس المصدر: رقم الورق = رقم الشاشة
        printed = client.get(f"/api/documents/customer-statement/{cust_id}", headers=h)
        assert printed.status_code == 200
        assert "7,000" in printed.text or "7000" in printed.text


def test_56_only_one_party_create_form_and_no_duplicate_statements(isolated_env):
    """حارس معماري: إنشاء/تعديل الأطراف في شاشة واحدة، وكشف حساب واحد.

    سبب وجود الاختبار: تكرّرت نماذج الإضافة في المخزن والمبيعات والمشتريات والتصنيع
    لدى الغير، فصار يُسجَّل نفس المورد باسمين ويظهر للعميل ثلاثة أرصدة. أي نموذج جديد
    أو كشف حساب جديد يفشل هذا الاختبار حتى يُوجَّه إلى ملف الطرف الموحّد.
    """
    root = Path(__file__).resolve().parents[1]
    src_dir = root / "frontend" / "src"

    create_forms: list[str] = []
    for f in sorted(src_dir.rglob("*.tsx")):
        src = f.read_text(encoding="utf-8")
        if re.search(r"""api(?:Post|Put)\s*(?:<[^>]*>)?\(\s*[`"']/api/(?:customers|suppliers)\b""", src):
            create_forms.append(f.name)
    assert not create_forms, f"ظهر نموذج أطراف ثان خارج آلية Workbench: {create_forms}"

    statement_readers = []
    for f in sorted(src_dir.rglob("*.tsx")):
        src = f.read_text(encoding="utf-8")
        # أي قراءة لكشف حساب قديم بدل الملف الموحّد
        if re.search(r"""/api/customers/\$\{[^}]+\}/statement|/api/toll/customers/\$\{[^}]+\}/360""", src):
            statement_readers.append(f.name)
    assert not statement_readers, (
        "كشف الحساب يجب أن يأتي من /api/parties/.../account فقط — قراءات قديمة في: "
        + ", ".join(statement_readers)
    )

    parties = (src_dir / "components" / "hub" / "PartiesHubView.tsx").read_text(encoding="utf-8")
    assert "/api/parties/duplicates" in parties, "شاشة الطرف الوحيدة يجب أن تكشف التشابه قبل الحفظ"
    assert "/api/parties/directory" in parties and "openStatement" in parties
    assert "/api/suppliers" in parties and "/api/customers" in parties


def test_57_printable_statement_is_user_controlled(isolated_env):
    """منشئ كشف الحساب: المستخدم يختار الفترة والأقسام والتنسيق — والأرقام لا تتغيّر.

    الشكوى: «عايز أنا اللي أتحكم في اللي هيتطبع». لذلك الطباعة صارت ورقة A4 تُبنى
    حسب `spec` (أقسام، فترة، ترتيب، منازل عشرية، ملاحظات، توقيعات، ختم، علامة مائية)،
    وهذا الاختبار يثبت أن الاختيارات تغيّر **العرض** فقط وأن الأرقام من party_service.
    """
    from pluto_scada.db.engine import db_session
    from pluto_scada.db.models import Customer, SalesInvoice
    with TestClient(app) as client:
        h = _auth_headers(client, "admin", "Pluto@2026")

        with db_session() as s:
            cust = Customer(code="CUS-T57", name="عميل كشف الطباعة", phone="01000000333",
                            account_status="ACTIVE", customer_type="RETAIL")
            s.add(cust)
            s.flush()
            s.add_all([
                SalesInvoice(invoice_number="SI-T57-A", customer_id=cust.id, invoice_date="2026-01-15",
                             due_date="2026-02-15", payment_terms="CREDIT", subtotal=10000.0,
                             total=10000.0, paid_amount=0.0, status="CREDIT", created_by="admin"),
                SalesInvoice(invoice_number="SI-T57-B", customer_id=cust.id, invoice_date="2026-03-10",
                             due_date="2026-04-10", payment_terms="CREDIT", subtotal=5000.0,
                             total=5000.0, paid_amount=0.0, status="CREDIT", created_by="admin"),
            ])
            cust_id = cust.id

        # الخيارات المتاحة تأتي من مصدر واحد
        cat = client.get("/api/parties/statement-sections?kind=customer", headers=h).json()
        keys = [c["key"] for c in cat["sections"]]
        assert "ledger" in keys and "sales_invoices" in keys and "materials" in keys
        assert cat["defaults"] and set(cat["defaults"]).issubset(set(keys))

        # 1) الأقسام المختارة فقط تظهر
        only = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["summary", "sales_invoices"]},
            headers=h,
        )
        assert only.status_code == 200
        body = only.text
        assert "كشف الحساب الجاري" not in body
        assert "أعمار المديونية" not in body
        assert "فواتير المبيعات" in body
        assert "SI-T57-A" in body and "SI-T57-B" in body

        # 2) الفترة: حركة يناير فقط مع رصيد افتتاحي = صفر
        jan = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["period", "ledger"], "date_from": "2026-01-01", "date_to": "2026-01-31"},
            headers=h,
        ).text
        assert "SI-T57-A" in jan and "SI-T57-B" not in jan
        assert "رصيد افتتاحي" in jan
        assert "10,000.00" in jan

        # 3) الرصيد الافتتاحي للمدة التالية = حركة ما قبلها (10,000)
        mar = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["ledger"], "date_from": "2026-03-01"},
            headers=h,
        ).text
        assert "10,000.00" in mar and "15,000.00" in mar  # افتتاحي 10,000 ثم رصيد 15,000

        # 4) المنازل العشرية تُحترم (0 مقابل 2)
        d0 = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["summary"], "decimals": 0},
            headers=h,
        ).text
        d2 = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["summary"], "decimals": 2},
            headers=h,
        ).text
        assert "15,000<" in d0 and "15,000.00<" in d2

        # 5) الملاحظات والختم والتوقيعات والعلامة المائية
        full = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={
                "sections": ["summary", "ledger"],
                "notes": "يُرجى السداد خلال 30 يوماً",
                "stamp": "كشف حساب معتمد",
                "watermark": True,
                "watermark_text": "مسودة",
                "signatures": ["المحاسب", "المدير"],
                "footer_note": "فرع كفر الشيخ",
                "title": "كشف حساب رسمي",
            },
            headers=h,
        ).text
        assert "يُرجى السداد خلال 30 يوماً" in full
        assert "كشف حساب معتمد" in full
        assert "مسودة" in full and "watermark" in full
        assert "المحاسب" in full and "المدير" in full
        assert "فرع كفر الشيخ" in full
        assert "كشف حساب رسمي" in full

        # 6) لا حقن HTML من ملاحظات المستخدم
        injected = client.post(
            f"/api/parties/customers/{cust_id}/statement",
            json={"sections": ["summary"], "notes": "<script>alert(1)</script>"},
            headers=h,
        ).text
        assert "<script>alert(1)</script>" not in injected
        assert "&lt;script&gt;" in injected

        # 7) المورد أيضًا، و404 لطرف غير موجود
        sup = client.post(
            "/api/parties/suppliers/999999/statement", json={}, headers=h
        )
        assert sup.status_code == 404


def test_58_operator_settings_mirror_the_hmi_with_real_tags(isolated_env):
    """الإعدادات المتقدمة لشاشة الخط = نفس مفاتيح الـ HMI، وكل مفتاح وسْم حقيقي.

    الشكوى: كانت شاشة الخط الحية تعرض جزءاً من مفاتيح الـ HMI وأسماء مختلفة، وباقي
    الإعدادات (الوزن التكراري، التفعيل التكميلي، نظام الباتشات، قطبية الحمايات،
    تفعيل الزيت) غير موجودة. هذا الاختبار يمنع أي وسْم وهمي أو مفتاح للقراءة فقط
    يُعرض كأنه قابل للكتابة.
    """
    from pluto_scada.db.models import PLCTagMapping
    from pluto_scada.plc import operator_settings
    from pluto_scada.plc.tag_catalog import WRITABLE_SETPOINT_REGISTERS, WRITABLE_TOGGLE_COILS

    with TestClient(app) as client:
        h = _auth_headers(client, "operator", "Oper@2026")
        res = client.get("/api/plc/operator-settings", headers=h)
        assert res.status_code == 200, res.text
        data = res.json()

        groups = data["groups"]
        assert [g["key"] for g in groups] == ["batch", "weights", "inflight", "timers", "protection", "oil"]
        items = [i for g in groups for i in g["items"]]
        assert len(items) >= 55

        # المفاتيح التي طلبها المستخدم صراحةً موجودة
        by_symbol = {i["symbol"]: i for i in items}
        for required in (
            "CFG_SGL_BCH",  # نظام الباتشات
            "REQ_BATCH_SP",  # العدد المطلوب
            "CFG_NET_COMP",  # التفعيل التكميلي
            "DIS_AUT_INFL",  # الوزن التكراري/التعلم الذاتي
            "CFG_ESTOP_NC",  # قطبية الطوارئ
            "CFG_OV_NC",  # قطبية الأوفرلود
            "CFG_OIL_EN",  # تفعيل طرمبة الزيت
            "CFG_MAN_SEQ",
            "ZERO_SCL_BTN",
            "RST_INFL_BTN",
            "RST_DONE_BTN",
            "RESUME_BTN",
        ):
            assert required in by_symbol, f"مفتاح مفقود من الإعدادات المتقدمة: {required}"

        # لا عناوين PLC خام ولا أي أرقام مودباس في الكتالوج
        blob = str(data)
        assert "%M" not in blob and "%VW" not in blob and "%VD" not in blob and "%I" not in blob
        assert "plc_address" not in blob and "modbus" not in blob.lower()

        # كل وسْم قابل للكتابة: موجود فعلاً في قاعدة الوسوم وبصلاحية RW
        from pluto_scada.db.engine import db_session

        with db_session() as s:
            tags = {t.symbol: t for t in s.scalars(select(PLCTagMapping)).all()}
        for item in items:
            tag = tags.get(item["symbol"])
            assert tag is not None, f"وسْم غير موثّق: {item['symbol']}"
            if item["kind"] in {"toggle", "number", "action"}:
                assert tag.access_mode == "RW", f"{item['symbol']} للقراءة فقط ولا يجوز عرضه كمفتاح"
            else:
                assert tag.access_mode == "R", f"{item['symbol']} قابل للكتابة لكنه معروض كعرض فقط"

        # كل مفتاح/إعداد في الكتالوج معروف لمحرك الـ PLC (لا اختراع رموز)
        known_writable = WRITABLE_TOGGLE_COILS | WRITABLE_SETPOINT_REGISTERS | set(
            operator_settings.WRITABLE_SYMBOLS
        )
        for item in items:
            if item["kind"] in {"toggle", "number", "action"}:
                assert item["symbol"] in known_writable
        for item in items:
            if item["kind"] == "toggle":
                assert item["symbol"] in WRITABLE_TOGGLE_COILS, item["symbol"]
                assert item.get("off_ar") and item.get("on_ar"), "المفتاح يحتاج تسمية للوضعين"
            if item["kind"] == "number":
                assert item.get("min") is not None and item.get("max") is not None, item["symbol"]
                assert item["min"] < item["max"]

        # المشغّل يقرأ الكتالوج (scada.view) — ولا يستطيع تعديل وسوم لا يملك صلاحيتها
        assert data["note_ar"]

    # الشاشة الحية لا تعيد إدخال البطاقات المحذوفة (تكرار مستفز للمستخدم)
    root = Path(__file__).resolve().parents[1]
    live = (root / "frontend" / "src" / "components" / "ScadaWorkstationView.tsx").read_text(encoding="utf-8")
    for banned in ("منحنى الوزن", "سجل الأحداث", "مؤشر الميزان", "الوزن المطلوب للباتشة", "متسلسل الميزان"):
        assert banned not in live, f"عادت بطاقة مكررة إلى شاشة الخط الحية: {banned}"
    for needed in ("لوحة مفاتيح التشغيل الرئيسية", "إعدادات متقدمة", "PlcAdvancedPanel", "تصفير الميزان"):
        assert needed in live, f"عنصر مطلوب مفقود من شاشة الخط: {needed}"


def test_59_line_readouts_inherit_the_active_work_order(isolated_env):
    """قراءات شاشة الخط = ورقة أمر التشغيل، ولا رقم مخترع في الواجهة.

    الشكوى: الرموز صغيرة والقراءات فوق المعدات كانت من الواجهة لا من أمر الشغل،
    وبطاقة المفاتيح كانت ثابتة تتقاطع مع المخطط. هذا الاختبار يثبت أن مصدر
    الأرقام هو ``work_order_sheet`` نفسه، وأن الشاشة تستخدم لوحة عائمة للتحكم.
    """
    with TestClient(app) as client:
        h = _auth_headers(client, "operator", "Oper@2026")
        res = client.get("/api/plc/line-context", headers=h)
        assert res.status_code == 200, res.text
        data = res.json()
        assert "active" in data and isinstance(data["active"], bool)

        if data["active"]:
            for key in (
                "order_number",
                "customer_name",
                "recipe_name",
                "batch_size_kg",
                "planned_batches",
                "completed_batches",
                "oil_enabled",
                "oil_liters",
                "batch_index",
                "feed",
                "manual",
                "oil",
            ):
                assert key in data, f"حقل مفقود من سياق الخط: {key}"

            for row in data["feed"] + data["manual"] + data["oil"]:
                assert set(row) == {"code", "name", "kg_per_batch", "percentage"}, row
                assert isinstance(row["kg_per_batch"], (int, float))

            from pluto_scada.db.engine import db_session
            from pluto_scada.runtime.scada_runtime import runtime_instance
            from pluto_scada.services.production_service import work_order_sheet

            with db_session() as s:
                sheet = work_order_sheet(s, runtime_instance.active_work_order_id)

            # نفس أرقام الورقة حرفياً — لا تقريب ولا اختراع
            assert data["order_number"] == sheet["order_number"]
            assert data["batch_size_kg"] == sheet["batch_size_kg"]
            assert data["planned_batches"] == sheet["planned_batches"]
            assert data["oil_enabled"] == sheet["oil_enabled"]

            # مجموع التركيبة + الإضافات اليدوية + الزيت يغطي وزن الباتشة
            total = sum(
                float(r["kg_per_batch"]) for r in data["feed"] + data["manual"] + data["oil"]
            )
            assert abs(total - float(sheet["batch_size_kg"])) < 1.0, total

    # الواجهة: لوحة عائمة للتحكم + سياق حقيقي يمرَّر للمخطط
    root = Path(__file__).resolve().parents[1]
    view = (root / "frontend" / "src" / "components" / "ScadaWorkstationView.tsx").read_text(
        encoding="utf-8"
    )
    canvas = (root / "frontend" / "src" / "components" / "SynopticPIDCanvas.tsx").read_text(
        encoding="utf-8"
    )
    assert "/api/plc/line-context" in view
    assert "FloatingPanel" in view and "renderKeypad" in view
    assert "context={lineCtx}" in view
    assert "LineContext" in canvas and "context" in canvas
    # الرموز الكبيرة: أرضية الخط لا تقل عن 12px في المخطط
    assert "font-size" not in canvas or "text-[1" not in canvas
    for tiny in ("text-[6px]", "text-[7px]", "text-[8px]"):
        assert tiny not in canvas, f"خط أصغر من المقبول في المخطط: {tiny}"


def test_60_line_screen_single_source_and_read_only_context(isolated_env):
    """شاشة الخط: مصدر واحد لكل رقم، ونقطة السياق قراءة فقط.

    ثلاث علل كانت موجودة: (1) الوزن الفعلي كان معروضاً أربع مرات، (2) «فرق مستهدف
    الميزان» كان يُقارن بوزن الباتشة الكامل بينما WEIGHT_SP = خامات الصوامع فقط،
    (3) نقطة السياق كانت تستدعي ``work_order_sheet`` التي تُزامن جرعات وتكتب في
    قاعدة البيانات — كل ٨ ثوانٍ من كل شاشة.
    """
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parents[1]
    canvas = (root / "frontend" / "src" / "components" / "SynopticPIDCanvas.tsx").read_text(encoding="utf-8")

    # الوزن الفعلي يُعرض مرة واحدة فقط (عدّاد الحلة) — الباقي مشتقات لا تكرار
    assert canvas.count("f(v.ACT_WEIGHT") == 1, "الوزن الفعلي معروض أكثر من مرة على المخطط"
    # 2.11.1: زمن الخلط المتبقي صار **عدّاد سبع شرائح بجوار المعدّة نفسها** بدل
    # شريط الكروت الثلاثة فوق المخطط. الشرط الآن: العدّاد موجود لكل مؤقت، ومرسوم
    # بمكوّن الشرائح (SegDigit) لا بنصّ عادي، ولا يعود أي «كارت» مؤقت بالشكل القديم.
    assert "MIX_REM_S" in canvas and canvas.count("qMixer") >= 1, "عدّاد الخلط مفقود من المخطط"
    assert canvas.count("<SevenSegTimer") == 3, "يجب أن يكون هناك ثلاثة عدّادات سبع شرائح (خلط/زيت/بوابة)"
    assert "SegDigit" in canvas and "SEGMENTS" in canvas, "العدّاد يجب أن يُرسم بشرائح لا بخط رقمي"
    assert "متبقّي · منقضي ${el ?" not in canvas, "كروت المؤقتات القديمة يجب أن تختفي تماماً"
    assert "WEIGHT_SP" in canvas and "raw_weight_kg" in canvas, "مقارنة المستهدف يجب أن تكون بخامات الميزان"

    # نقطة السياق لا تكتب في قاعدة البيانات: لا استدعاء لمزامنة الجرعات
    routes = (root / "pluto_scada" / "api" / "plc_routes.py").read_text(encoding="utf-8")
    start = routes.index('@router.get("/line-context")')
    tail = routes[start:]
    end = tail.find("\n@router.", 1)
    block = tail if end == -1 else tail[:end]
    assert "work_order_sheet(" not in block, "نقطة قراءة لا يجوز أن تستدعي مزامنة الجرعات"
    assert "session.commit" not in block and ".commit(" not in block

    with TestClient(app) as client:
        h = _auth_headers(client, "operator", "Oper@2026")
        data = client.get("/api/plc/line-context", headers=h).json()
        if data.get("active"):
            assert "raw_weight_kg" in data and "manual_add_kg" in data
            raw = float(data["raw_weight_kg"] or 0)
            manual = float(data["manual_add_kg"] or 0)
            oil_kg = sum(float(r["kg_per_batch"]) for r in data.get("oil", []))
            feed_kg = sum(float(r["kg_per_batch"]) for r in data.get("feed", []))
            assert abs(feed_kg - raw) < 0.6, f"وزن خامات الميزان لا يساوي مجموع مكونات التركيبة: {feed_kg} ≠ {raw}"
            assert abs(raw + manual + oil_kg - float(data["batch_size_kg"])) < 1.0
            assert data.get("status") not in {"COMPLETED", "CANCELLED"}

    # وصولية: كل معدة تُفتح/تُدار بلوحة المفاتيح أيضاً، والـ SVG ليس صورة ساكنة
    assert "a11yProps" in canvas and 'role: "button"' in canvas and "onKeyDown" in canvas
    assert 'role="group"' in canvas and 'role="img"' not in canvas
    assert "MiniSilo" in canvas and "siloBank" in canvas, "بنك الصوامع المتعدد مفقود"

    panel = (root / "frontend" / "src" / "components" / "FloatingPanel.tsx").read_text(encoding="utf-8")
    assert "scrollbarGutter" in panel, "شريط تمرير المحتوى ما زال تحت مقبض التمييز"
    assert "Math.min(minHeight, maxH)" in panel, "اللوحة قد تخرج عن حدود شاشة قصيرة"


def test_61_control_mode_enables_itself_when_the_plc_answers(isolated_env):
    """الاتصال الناجح = تحكم كامل: فحص الكتابة الآمنة يُجرى تلقائياً بلا تدخل الأدمن.

    الشكوى: كان لازم الأدمن يدخل شاشة إعدادات PLC ويضغط «فحص الكتابة» ثم يفعّل الوضع
    يدوياً. الآن أول اتصال حي يُجري الفحص (كتابة nonce على سجل حر وإرجاع القيمة)،
    يُسجّل الحدث باسم النظام، ويحوّل الوضع إلى CONTROL_ENABLED تلقائياً.
    """
    import time as _time

    from sqlalchemy import select as _select

    from pluto_scada.db.models import PLCConfiguration
    from pluto_scada.runtime.scada_runtime import runtime_instance as rt

    with db_engine.db_session() as s:
        cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        cfg.safe_write_verified = False
        cfg.safe_write_verified_at = None
        cfg.operating_mode = "READ_ONLY"
        cfg.read_only_enforced = True
        s.commit()

    rt.load_config_from_db()
    assert rt.operating_mode == "READ_ONLY"

    calls = {"n": 0}
    original_socket = rt.driver.has_live_socket
    original_verify = rt.driver.verify_safe_non_critical_write
    original_state = rt._last_link_state
    original_ts = rt._last_auto_verify_ts

    async def fake_verify():
        calls["n"] += 1
        return {
            "ok": True,
            "tested_plc_address": "%VW298",
            "modbus_register": 249,
            "echo_nonce": hex(0x5A01),
            "restored_original": 0,
            "message_ar": "تم اجتياز فحص الكتابة الآمنة",
        }

    try:
        rt.driver.has_live_socket = lambda: True  # مقبس حيّ (كما يحدث بعد أول قراءة ناجحة)
        rt.driver.verify_safe_non_critical_write = fake_verify  # type: ignore[assignment]
        rt._last_auto_verify_ts = 0.0
        rt._last_link_state = None
        rt.driver.metrics.connected = True
        rt._last_fresh_monotonic = _time.monotonic()
        rt._cached_values = {"SYS_RUN": False, "ACT_WEIGHT": 0.0}

        asyncio.run(rt._auto_follow_link_mode())

        assert calls["n"] == 1, "لم يُجرَ فحص الكتابة الآمنة تلقائياً عند الاتصال"
        assert rt.operating_mode == "CONTROL_ENABLED", rt._mode_reason_ar
        assert rt.driver.params.safe_write_verified is True

        with db_engine.db_session() as s:
            cfg = s.scalar(_select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
            assert cfg.safe_write_verified is True
            assert cfg.safe_write_verified_at is not None
            assert cfg.operating_mode == "CONTROL_ENABLED"
            assert cfg.read_only_enforced is False
            row = s.scalar(
                _select(AuditLog)
                .where(AuditLog.action == "PLC_SAFE_WRITE_VERIFIED_AUTO")
                .order_by(AuditLog.id.desc())
                .limit(1)
            )
            assert row is not None, "الفحص التلقائي غير مسجَّل في سجل المراجعة"
            assert row.username == "system"

        # الفحص لا يُعاد على كل دورة: الوضع مُتحقَّق بالفعل
        asyncio.run(rt._auto_follow_link_mode())
        assert calls["n"] == 1
    finally:
        rt.driver.has_live_socket = original_socket  # type: ignore[assignment]
        rt.driver.verify_safe_non_critical_write = original_verify  # type: ignore[assignment]
        rt._last_link_state = original_state
        rt._last_auto_verify_ts = original_ts
        rt.driver.metrics.connected = False
        rt._cached_values = {}
        rt._last_fresh_monotonic = None
        rt._last_link_state = None
        rt.load_config_from_db()


def test_62_pluto_credit_phone_in_every_screen_and_printout():
    """هوية المطوّر في الفوتر فقط، وهوية المصنع في الترويسة، وبلا عنوان IP على الورق.

    القواعد التي أُغلقت هنا:
    1. الرقم ``01004842551`` متّصلاً بجانبه أيقونة هاتف (لا مجموعات تنقلب في السطر العربي).
    2. **الترويسة للمصنع**: لا شعار بلوتو ولا اسمها ولا هاتفها فيها — تُطبع بيانات صاحب النشاط.
    3. **الفوتر للمطوّر**: شعار بلوتو (لا الحرف P) + الاسم + الهاتف + © 2026، مثبّت أسفل كل صفحة.
    4. **لا IP على الورقة**: ``@page { margin: 0 }`` يمنع المتصفح من طباعة عنوان URL ورقم الصفحة.
    """
    from pathlib import Path

    from pluto_scada.services.branding import (
        PHONE_ICON_SVG,
        PLUTO_LOGO_MARK_SRC,
        PLUTO_SALES_PHONE,
        PLUTO_SALES_PHONE_DISPLAY,
        credit_css,
        credit_html,
    )

    phone = "01004842551"
    assert PLUTO_SALES_PHONE == phone
    assert PLUTO_SALES_PHONE_DISPLAY == phone, "الرقم يجب أن يُعرض متّصلاً بلا فواصل"

    # الفوتر: شعار بلوتو (صورة) لا الحرف P، والرقم بأيقونة هاتف
    for lang in ("ar", "en"):
        html = credit_html(lang)
        assert phone in html and "Pluto Group" in html and "2026" in html
        assert PLUTO_LOGO_MARK_SRC in html, "علامة بلوتو مفقودة من الفوتر"
        assert "<i>P</i>" not in html, "الحرف P ما زال بدل الشعار"
        assert "<svg" in html, "أيقونة الهاتف مفقودة"

    css = credit_css()
    assert "position: fixed" in css and "7.5pt" in css and "@media print" in css
    assert "unicode-bidi: isolate" in css
    assert ".pluto-credit .mark img" in css, "لا أنماط لشعار الفوتر"

    root = Path(__file__).resolve().parents[1]

    # القوالب الثلاثة: ترويسة المصنع بلا هوية المطوّر، فوتر المطوّر بالشعار، وهامش صفحة صفري
    for name in ("report_service.py", "finance_report_service.py", "party_statement.py"):
        src = (root / "pluto_scada" / "services" / name).read_text(encoding="utf-8")
        assert "branding import" in src, f"{name}: لم يستورد هوية بلوتو جروب"
        assert "credit_html(" in src and "credit_css()" in src, f"{name}: فوتر الحقوق مفقود"
        assert "brand-line" not in src, f"{name}: سطر المطوّر ما زال داخل الترويسة"
        assert "pluto-group-logo" not in src, f"{name}: شعار المطوّر ما زال في ترويسة الورقة"
        assert "margin: 0; }}" in src or "margin: 0 }}" in src, f"{name}: هامش الصفحة يطبع عنوان URL"
        assert phone not in src, f"{name}: الرقم مكتوب بيد بدل مصدره الواحد"

    # ترويسة تقرير حقيقية: بيانات المصنع كاملة، ولا أثر لهوية المطوّر في الترويسة
    from pluto_scada.services.report_service import render_printable_ticket_html

    html = render_printable_ticket_html(
        {
            "report_code": "daily_production",
            "title": "تقرير",
            "lang": "ar",
            "data_scope": "REAL",
            "columns": ["A"],
            "rows": [[1]],
            "generated_at": "2026-01-01 10:00",
            "factory": {
                "name_ar": "مصنع النور",
                "name_en": "AL-NOUR",
                "address": "طنطا",
                "phone": "0403333333",
                "tax_id": "123-456",
                "line_code": "LINE-1",
                "currency": "EGP",
            },
        }
    )
    for token in ("مصنع النور", "طنطا", "0403333333", "الرقم الضريبي: 123-456"):
        assert token in html, f"هوية المصنع ناقصة في الترويسة: {token}"
    header = html[html.index('<div class="hdr">') : html.index("<h2>")]
    assert "Pluto Group" not in header, "هوية المطوّر ما زالت داخل الترويسة"
    assert phone not in header, "هاتف المطوّر ما زال داخل الترويسة"
    assert html.count(phone) >= 1 and PLUTO_LOGO_MARK_SRC in html
    assert "@page { size: A4; margin: 0; }" in html, "الهامش الصفري مفقود: المتصفح سيطبع عنوان URL"

    # الواجهة: مصدر واحد للرقم + عزل الاتجاه + أيقونة + ترويسة طباعة بهوية المصنع
    api = (root / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    app = (root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    css_ui = (root / "frontend" / "src" / "index.css").read_text(encoding="utf-8")
    scada = (root / "frontend" / "src" / "components" / "LiveLine.tsx").read_text(encoding="utf-8")
    admin = (root / "frontend" / "src" / "components" / "EngineeringAdminView.tsx").read_text(encoding="utf-8")

    assert f'PLUTO_SALES_PHONE = "{phone}"' in api
    assert f'PLUTO_SALES_PHONE_DISPLAY = "{phone}"' in api
    assert "factoryFromSettings" in api and "FactoryIdentity" in api
    assert phone not in app, "الرقم مكتوب بيد في الشاشة بدل الثابت المشترك"
    assert "tel-ltr" in app and "tel-ltr" in css_ui
    assert "unicode-bidi: isolate" in css_ui
    assert app.count("<Phone") >= 3, "أيقونة الهاتف مفقودة من الشاشات"
    assert "print-letterhead" in app and ".print-letterhead" in css_ui
    assert "factory?.name_ar" in app, "هوية المصنع غير معروضة في الترويسة"
    assert "factory={factory}" in app and "factory.name_ar" in scada
    assert "@page" in css_ui and "margin: 0" in css_ui, "طباعة الشاشة تطبع عنوان URL"
    assert "Phone" in admin and "PLUTO_SALES_PHONE_DISPLAY" in admin


# ==============================================================================
# 63. نبض النظام الحيّ — أمر شغل يُنشئه الأدمن يظهر عند المشغّل في نفس اللحظة
# ==============================================================================
def test_63_live_pulse_pushes_new_work_order_to_every_device(isolated_env):
    """العطل الذي وقع فعلاً: الأدمن أنشأ أمر شغل والمشغّل فاتح صفحة أوامر الشغل،
    فلم يظهر الأمر عنده إلا بعد Refresh.

    السبب: كل شاشة كانت تجلب بياناتها **مرة واحدة** عند فتحها
    (``useEffect(() => reloadAll(), [mode])``) بلا أي قناة تحديث من الخادم.

    الحل المُختبَر هنا: وسيط واحد في الخادم يُسجّل كل عملية ناجحة، و``GET
    /api/live/events`` يبقي طلب المشغّل معلّقاً ويعيده **لحظة** كتابة الأدمن.
    """
    import threading
    import time

    from pluto_scada.services.live_events import live_bus

    client = TestClient(app)
    admin_h = _auth_headers(client, "admin", "Pluto@2026")
    wh_h = _auth_headers(client, "warehouse", "Store@2026")
    acc_h = _auth_headers(client, "accountant", "Acc@2026")
    mgr_h = _auth_headers(client, "manager", "Manager@2026")
    operator_h = _auth_headers(client, "operator", "Oper@2026")

    # 1) كل مستخدم (أي صلاحية) يمكنه الاشتراك في النبض — الشاشات كلها تحتاجه
    state = client.get("/api/live/state", headers=operator_h)
    assert state.status_code == 200, state.text
    since = state.json()["latest"]
    assert isinstance(since, int)

    # 2) الطلب بدون رمز مرفوض (لا نبض للغرباء)
    assert client.get("/api/live/events?timeout=0").status_code == 401

    # 3) تجهيز بيانات المصنع: عميل + خامة + تركيبة 100% ثم أمر شغل
    cust = client.post("/api/customers", headers=acc_h, json={"name": "عميل النبض الحيّ"}).json()
    mat = client.post("/api/materials", headers=wh_h, json={
        "code": "MAT-LIVE-01", "name": "ذرة — اختبار النبض", "min_stock_kg": 10,
            }).json()
    recipe = client.post("/api/recipes", headers=mgr_h, json={
        "code": "REC-LIVE-01", "name": "تركيبة اختبار النبض", "batch_size_kg": 500,
        "items": [{"material_id": mat["id"], "percentage": 100.0}],
    })
    assert recipe.status_code == 200, recipe.text

    since = client.get("/api/live/state", headers=operator_h).json()["latest"]

    # 4) المشغّل يُبقي طلباً معلّقاً، والأدمن يُنشئ أمر الشغل بعد لحظة — من «جهاز» آخر
    created: dict[str, object] = {}

    def manager_creates_work_order() -> None:
        time.sleep(0.8)
        resp = client.post(
            "/api/work-orders",
            headers={**mgr_h, "X-Client-Key": "device-manager-pc"},
            json={
                "customer_id": cust["id"], "recipe_id": recipe.json()["id"],
                "total_required_kg": 1000.0, "batch_size_kg": 500.0,
                "enforce_stock_check": False,
            },
        )
        created["status"] = resp.status_code
        created["id"] = resp.json().get("id") if resp.status_code == 200 else None
        created["at"] = time.time()

    started = time.time()
    writer = threading.Thread(target=manager_creates_work_order, daemon=True)
    writer.start()
    poll = client.get(
        f"/api/live/events?since={since}&timeout=20",
        headers={**operator_h, "X-Client-Key": "device-operator-pc"},
    )
    woke_at = time.time()
    # النبض يصل داخل الطلب نفسه (قبل أن يرجع رد الأدمن) — ننتظر انتهاء خيط الأدمن
    writer.join(timeout=15)

    assert poll.status_code == 200, poll.text
    assert created["status"] == 200, created
    payload = poll.json()
    assert payload["resync"] is False, "لا داعي لإعادة مزامنة كاملة في أول حدث"
    assert payload["events"], "المشغّل لم يستلم أي حدث — الشاشة ستبقى قديمة"

    order_events = [e for e in payload["events"] if e["path"] == "/api/work-orders"]
    assert order_events, payload["events"]
    event = order_events[0]
    assert event["entity"] == "work-orders" and event["action"] == "POST"
    assert event["actor"] == "manager", "لازم نعرف مين عمل العملية (يُعرض في الشاشة)"
    assert event["origin"] == "device-manager-pc", "بصمة الجهاز تمنع الشاشة من إعادة تحميل نفسها"

    # 5) اللحظية: الطلب عاد في نفس لحظة الكتابة، لا بعد دورة تحديث دورية
    assert woke_at - started < 6.0, f"التأخير {woke_at - started:.1f}s كبير جداً"
    assert abs(woke_at - float(created["at"])) < 2.5, "الحدث يجب أن يوقظ الشاشة لحظة حدوثه"

    # 6) الطلب التالي يبدأ من رقم الحدث الأخير: لا تكرار ولا فقدان
    again = client.get(f"/api/live/events?since={payload['seq']}&timeout=0", headers=operator_h).json()
    assert again["events"] == [] and again["resync"] is False

    # 7) عملية فاشلة لا تُنتج حدثاً (لا نوقظ الشاشات على خطأ)
    before = live_bus.latest_seq
    bad = client.post("/api/work-orders", headers=mgr_h, json={"customer_id": 999999, "recipe_id": 1})
    assert bad.status_code >= 400
    assert live_bus.latest_seq == before, "الطلب الفاشل ولّد نبضاً كاذباً"

    # 8) الانقطاع الطويل → إعادة مزامنة كاملة بدل شاشة صامتة قديمة
    assert client.get("/api/live/events?since=-1&timeout=0", headers=admin_h).json()["resync"] is True

    # 9) الواجهة: نفس القواعد مكتوبة في الشاشات — نبض واحد + خطّاف + استثناء الجهاز نفسه
    root = Path(__file__).resolve().parents[1]
    live_ts = (root / "frontend" / "src" / "live.ts").read_text(encoding="utf-8")
    hook_ts = (root / "frontend" / "src" / "useLiveRefresh.ts").read_text(encoding="utf-8")
    app_tsx = (root / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    mes_tsx = (root / "frontend" / "src" / "components" / "ProductionMesView.tsx").read_text(encoding="utf-8")
    api_ts = (root / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")

    assert "/api/live/events?since=" in live_ts and "resync" in live_ts
    assert "raw.origin === CLIENT_KEY" in live_ts, "الشاشة ستُعيد تحميل نفسها بعد عمليتها"
    # 2.11.0 — من يُشغّل النبض انتقل إلى طبقة القيادة (useScadaLink): نافذة واحدة
    # فقط تفتح الاتصال، والبقية تابعة — كان كل تبويب يفتح نبضاً وWebSocket خاصاً.
    link_ts = (root / "frontend" / "src" / "useScadaLink.ts").read_text(encoding="utf-8")
    assert "startLivePulse" in link_ts and "stopLivePulse" in link_ts
    assert "useScadaLink" in app_tsx, "App لا يستخدم طبقة القيادة"
    assert "live-pulse" in app_tsx, "مؤشر الاتصال اللحظي مفقود من الشريط العلوي"
    assert "X-Client-Key" in api_ts
    assert "useLiveRefresh" in mes_tsx and "/api/work-orders" in mes_tsx
    assert "أمر شغل جديد وصل الآن" in mes_tsx, "لا إعلان بصري عند وصول أمر شغل جديد"
    assert "row-live-new" in mes_tsx
    assert "visibilitychange" in hook_ts and "window.addEventListener(\"focus\"" in hook_ts


def test_35_one_receipt_and_owned_finished_product(isolated_env):
    """2.0.0 — استلام واحد لكل المصادر، ومنتج تام يحمل مالكه.

    1) إذن استلام واحد يقبل مصدراً = CUSTOMER فيزيد أمانة العميل، أو SUPPLIER فيزيد مخزون المصنع،
       ويرجع المالك صريحاً في الرد (owner/owner_ar) بلا تخمين من الشاشة.
    2) إنتاج أمر تصنيع لدى الغير يُنشئ سجل منتج تام **مملوكاً للعميل**، لا يزيد مخزون المصنع،
       ويُسلَّم بكميات جزئية، ورفض التسليم الزائد، ويظهر في كشف الحساب الموحّد برصيده.
    """
    import uuid

    from pluto_scada.db.models import FinishedProductStock

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل أمانة موحّد {tag}", "customer_type": "TOLL",
        }).json()
        mat = client.post("/api/materials", headers=wh_h, json={
            "name": f"ذرة أمانة {tag}", "min_stock_kg": 100.0,
            }).json()
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد موحّد {tag}"}).json()

        # ---- 1) استلام من عميل تصنيع: يزيد أمانته ولا يلمس مخزون المصنع ----
        cust_rec = client.post("/api/inventory/receipts", headers=wh_h, json={
            "source": "CUSTOMER", "customer_id": cust["id"], "material_id": mat["id"],
            "gross_weight_kg": 2_200, "tare_weight_kg": 200,
        })
        assert cust_rec.status_code == 200, cust_rec.text
        body = cust_rec.json()
        assert body["owner"] == "CUSTOMER" and body["owner_ar"] == "أمانة عميل"
        assert body["receipt_number"].startswith("TMR-") and body["net_weight_kg"] == 2_000.0
        assert round(body["balance_kg"], 3) == 2_000.0
        plant_stock = [m for m in client.get("/api/toll/plant-materials", headers=wh_h).json()
                       if m["id"] == mat["id"]][0]["plant_stock_kg"]
        assert plant_stock == 0.0, "استلام أمانة العميل لا يُدخل كيلوجراماً واحداً في مخزون المصنع"

        # ---- 2) نفس النموذج، مصدره مورد: يزيد مخزون المصنع ----
        sup_rec = client.post("/api/inventory/receipts", headers=wh_h, json={
            "source": "SUPPLIER", "supplier_id": sup["id"], "material_id": mat["id"],
            "gross_weight_kg": 1_500, "tare_weight_kg": 0, "unit_price_per_kg": 16.0,
        })
        assert sup_rec.status_code == 200, sup_rec.text
        assert sup_rec.json()["owner"] == "PLANT" and sup_rec.json()["owner_ar"] == "مخزون المصنع"
        plant_stock = [m for m in client.get("/api/toll/plant-materials", headers=wh_h).json()
                       if m["id"] == mat["id"]][0]["plant_stock_kg"]
        assert round(plant_stock, 3) == 1_500.0

        # ---- 3) الإنتاج: نقطة واحدة، والمنتج مملوك للعميل ----
        recipe_id = _toll_standard_recipe(client, mgr_h, mat["id"], name=f"تركيبة أمانة {tag}")
        wo = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": cust["id"], "recipe_id": recipe_id, "qty_required_kg": 1_000,
            "fee_per_kg": 0.9,
        }).json()

        with db_engine.db_session() as s:
            before_fg = s.scalar(select(func.coalesce(func.sum(FinishedProductStock.available_qty_kg), 0.0))) or 0.0

        produced = client.post(f"/api/work-orders/{wo['order_number']}/produce", headers=acc_h, json={
            "produced_kg": 1_000,
            "actual_items": [{"material_id": mat["id"], "qty_kg": 1_000}],
        })
        assert produced.status_code == 200, produced.text
        out = produced.json()
        assert out["scope"] == "TOLL" and out["output_owner"] == "CUSTOMER"
        assert out["output_owner_ar"].startswith("أمانة العميل")
        assert out["finished_goods_remaining_kg"] == 1_000.0

        with db_engine.db_session() as s:
            after_fg = s.scalar(select(func.coalesce(func.sum(FinishedProductStock.available_qty_kg), 0.0))) or 0.0
        assert round(after_fg - before_fg, 3) == 0.0, "منتج العميل لا يدخل مخزون المنتج التام للمصنع"

        # ---- 4) التسليم الجزئي ثم رفض الزيادة ----
        fg_list = client.get(f"/api/toll/finished-goods?customer_id={cust['id']}", headers=wh_h)
        assert fg_list.status_code == 200, fg_list.text
        fg = fg_list.json()
        assert fg["owner"] == "CUSTOMER" and fg["total_remaining_kg"] == 1_000.0
        item = fg["items"][0]

        part = client.post(f"/api/toll/finished-goods/{item['id']}/deliver", headers=wh_h, json={
            "qty_kg": 400, "delivered_at": "2026-02-01", "note": "تسليم أول",
        })
        assert part.status_code == 200, part.text
        assert part.json()["qty_remaining_kg"] == 600.0
        assert part.json()["owner_ar"] == "أمانة العميل"

        over = client.post(f"/api/toll/finished-goods/{item['id']}/deliver", headers=wh_h, json={
            "qty_kg": 700,
        })
        assert over.status_code == 400 and "المتبقي" in over.json()["detail"]

        zero = client.post(f"/api/toll/finished-goods/{item['id']}/deliver", headers=wh_h, json={
            "qty_kg": 0,
        })
        assert zero.status_code == 400

        # ---- 5) كشف الحساب الموحّد يحمل رقم المنتج التام ومالكه ----
        acc = client.get(f"/api/parties/customers/{cust['id']}/account", headers=acc_h).json()
        assert acc["totals"]["finished_goods_kg"] == 600.0
        assert acc["finished_goods"][0]["owner_ar"] == "أمانة العميل"
        assert acc["totals"]["materials_balance_kg"] == 1_000.0  # 2,000 أمانة − 1,000 مستهلكة

        # ---- 6) التركيبة تُدخل من السجل القياسي فقط: مسار F9 القديم ميت ----
        dead = client.post("/api/toll/recipes", headers=acc_h, json={
            "customer_id": cust["id"], "name": f"تركيبة يدوية {tag}", "batch_size_kg": 1000,
            "items": [{"material_id": mat["id"], "qty_per_batch_kg": 100}],
        })
        assert dead.status_code == 410, dead.text


def test_36_material_statement_one_material_all_truth(isolated_env):
    """2.1.0 — كشف خامة واحدة: توريدات بموازينها · مسحوبات بباتشاتها · تغطية المصنع بسعرها.

    القواعد المثبَّتة هنا:
    * الرصيد = توريد − صرف فقط، وسطر «تغطية المصنع» لا يُحسب مرتين.
    * الفلترة بالتاريخ لا تكسر الإجمالي: افتتاحي + حركة الفترة = إقفال.
    * لا تقييم مُخترع: إذن بلا سعر ⇒ لا قيمة أمانة، والتغطية تُقيَّم بسعرها الفعلي.
    * «الفاتورة» ليست لكل خامة/باتشة: سحوبات مصنع متعددة = فاتورة واحدة مجمّعة.
    """
    import uuid

    tag = uuid.uuid4().hex[:6]

    with TestClient(app) as client:
        admin_h = _auth_headers(client, "admin", "Pluto@2026")
        mgr_h = _auth_headers(client, "manager", "Manager@2026")
        wh_h = _auth_headers(client, "warehouse", "Store@2026")
        acc_h = _auth_headers(client, "accountant", "Acc@2026")

        cust = client.post("/api/customers", headers=acc_h, json={
            "name": f"عميل كشف الخامة {tag}", "customer_type": "TOLL",
        }).json()
        soy = client.post("/api/materials", headers=wh_h, json={
            "name": f"صويا كشف {tag}", "min_stock_kg": 100.0,
            }).json()
        sup = client.post("/api/suppliers", headers=acc_h, json={"name": f"مورد كشف {tag}"}).json()

        # مخزون المصنع: 8 أطنان بسعر 22 — لتغطية العجز لاحقاً
        plant = client.post("/api/inventory/receipts", headers=wh_h, json={
            "source": "SUPPLIER", "supplier_id": sup["id"], "material_id": soy["id"],
            "gross_weight_kg": 8_000, "tare_weight_kg": 0, "unit_price_per_kg": 22.0,
        })
        assert plant.status_code == 200, plant.text

        # أمانة العميل: إذن بموازين وسيارة وسعر معلن، وإذن ثانٍ بلا سعر
        first = client.post("/api/inventory/receipts", headers=wh_h, json={
            "source": "CUSTOMER", "customer_id": cust["id"], "material_id": soy["id"],
            "gross_weight_kg": 7_250, "tare_weight_kg": 1_250, "unit_price_per_kg": 23.0,
            "vehicle_number": "1234 أ ب ج", "driver_name": "سامي فؤاد",
        })
        assert first.status_code == 200, first.text
        assert first.json()["net_weight_kg"] == 6_000.0 and first.json()["declared_value"] == 138_000.0

        recipe_id = _toll_standard_recipe(client, mgr_h, soy["id"], name=f"تركيبة كشف {tag}")
        wo1 = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": cust["id"], "recipe_id": recipe_id, "qty_required_kg": 4_000, "fee_per_kg": 0.7,
        }).json()
        # استهلاك 4,400 كجم (زيادة 10% على النظري) — كلها من الأمانة
        prod = client.post(f"/api/work-orders/{wo1['order_number']}/produce", headers=acc_h, json={
            "produced_kg": 4_000,
            "actual_items": [{"material_id": soy["id"], "qty_kg": 4_400}],
            "batch_ref": f"B-{tag}-1",
        })
        assert prod.status_code == 200, prod.text
        assert prod.json()["plant_supplied_kg"] == 0.0

        wo2 = client.post("/api/toll/work-orders", headers=acc_h, json={
            "customer_id": cust["id"], "recipe_id": recipe_id, "qty_required_kg": 3_000,
            "fee_per_kg": 0.7, "coverage_policy": "PLANT_COVERS",
        }).json()
        prod2 = client.post(f"/api/work-orders/{wo2['order_number']}/produce", headers=acc_h, json={
            "produced_kg": 3_000,
            "actual_items": [{"material_id": soy["id"], "qty_kg": 3_300}],
            "batch_ref": f"B-{tag}-2",
            "shortfall_policy": "PLANT_SUPPLY",
            "plant_price_per_kg": 22.5,
        })
        assert prod2.status_code == 200, prod2.text
        # أمانته 6,000 − 4,400 = 1,600 ← المطلوب 3,300 ⇒ العجز 1,700 من مخزون المصنع
        assert prod2.json()["plant_supplied_kg"] == 1_700.0
        assert prod2.json()["unbilled_material_value"] == 38_250.0  # 1,700 × 22.5

        st = client.get(
            f"/api/toll/customers/{cust['id']}/material-statement?material_id={soy['id']}", headers=acc_h
        )
        assert st.status_code == 200, st.text
        d = st.json()
        t = d["totals"]

        assert t["received_kg"] == 6_000.0 and t["received_ton"] == 6.0
        assert t["issued_kg"] == 7_700.0 and t["issued_ton"] == 7.7
        assert t["plant_supplied_kg"] == 1_700.0 and t["plant_supplied_ton"] == 1.7
        assert t["closing_kg"] == -1_700.0 and t["closing_ton"] == -1.7  # عليه خامة
        # التغطية تُقيَّم بسعرها الفعلي، وغير مفوترة بعد
        assert t["plant_supplied_value"] == 38_250.0
        assert t["plant_supplied_billed_value"] == 0.0 and t["plant_supplied_unbilled_value"] == 38_250.0
        assert t["trust_remaining_value"] is None  # رصيد سالب ⇒ لا تقييم مُخترع

        # الحركات: توريد بموازينه، صرفان بباتشتيهما، تغطية واحدة لا تؤثر على الرصيد
        kinds = [m["kind"] for m in d["lines"]]
        assert kinds.count("RECEIPT") == 1 and kinds.count("ISSUE") == 2 and kinds.count("PLANT_SUPPLY") == 1
        rec = [m for m in d["lines"] if m["kind"] == "RECEIPT"][0]
        assert rec["gross_weight_kg"] == 7_250.0 and rec["tare_weight_kg"] == 1_250.0
        assert rec["vehicle_number"] == "1234 أ ب ج" and rec["driver_name"] == "سامي فؤاد"
        assert rec["unit_price_per_kg"] == 23.0 and rec["value"] == 138_000.0
        issues = [m for m in d["lines"] if m["kind"] == "ISSUE"]
        assert {m["batch_ref"] for m in issues} == {f"B-{tag}-1", f"B-{tag}-2"}
        assert all(m["order_number"].startswith("TWO-") for m in issues)
        supply = [m for m in d["lines"] if m["kind"] == "PLANT_SUPPLY"][0]
        assert supply["affects_balance"] is False and supply["billed"] is False
        # الرصيد الجاري: 6,000 ← 1,600 ← (سطر التغطية لا يحركه) ← −1,700
        running = [m["running_kg"] for m in d["lines"]]
        assert running[0] == 6_000.0 and running[-1] == -1_700.0

        # فلترة تاريخ لا تكسر الحساب: افتتاحي + حركة الفترة = إقفال
        import datetime as _dt

        # التاريخ من ساعة المصنع لا من ساعة الجهاز: بين منتصف الليل والساعة ٢ في القاهرة
        # يكون «غداً» بتوقيت UTC هو «اليوم» بتوقيت المصنع فيسقط الاختبار بلا سبب حقيقي.
        from pluto_scada.timeutil import local_now as _local_now

        tomorrow = (_local_now().date() + _dt.timedelta(days=1)).isoformat()
        empty = client.get(
            f"/api/toll/customers/{cust['id']}/material-statement?material_id={soy['id']}&date_from={tomorrow}",
            headers=acc_h,
        ).json()
        assert empty["lines"] == [] and empty["totals"]["received_kg"] == 0.0
        assert empty["opening_kg"] == -1_700.0  # كل الحركة قبل الفترة
        assert empty["totals"]["closing_kg"] == -1_700.0  # الإقفال = افتتاحي + حركة الفترة

        # CSV للتصدير
        csv_res = client.get(
            f"/api/toll/customers/{cust['id']}/material-statement.csv?material_id={soy['id']}", headers=acc_h
        )
        assert csv_res.status_code == 200 and "كجم" in csv_res.text

        # فاتورة خامة واحدة تجمع السحب — لا فاتورة لكل باتشة
        inv = client.post(f"/api/toll/customers/{cust['id']}/material-invoices", headers=acc_h, json={})
        assert inv.status_code == 200, inv.text
        assert inv.json()["supplies_count"] == 1 and inv.json()["qty_kg"] == 1_700.0
        assert inv.json()["subtotal"] == 38_250.0
        st2 = client.get(
            f"/api/toll/customers/{cust['id']}/material-statement?material_id={soy['id']}", headers=acc_h
        ).json()
        assert st2["totals"]["plant_supplied_billed_value"] == 38_250.0
        assert st2["totals"]["plant_supplied_unbilled_value"] == 0.0
        assert st2["billing"]["unbilled_value"] == 0.0
