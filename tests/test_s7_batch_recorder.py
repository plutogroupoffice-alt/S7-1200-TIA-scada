"""S7 batch recorder: ORD1 done-counter increments from the live snapshot become
COMPLETED ProductionBatch rows (production tables), deduct raw materials and
credit finished stock (inventory), and post the batch-cost journal (accounting).
Gaps and missing weights hold posting for supervisor review; restarts and PLC
counter resets never duplicate a batch.
"""

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from pluto_scada.db.models import (
    Base, BatchWeight, Customer, FinishedProductStock, InventoryTransaction,
    JournalEntry, Material, ProductionBatch, RawMaterialStock, Recipe, RecipeItem,
    RecipeVersion,
    SystemSetting, WorkOrder,
)
from pluto_scada.runtime.batch_recorder import S7BatchRecorder


def _maker():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _seed(maker, *, planned=3, status='RUNNING'):
    s = maker()
    try:
        cust = Customer(code='C1', name='Customer One'); s.add(cust); s.flush()
        mat1 = Material(code='M1', name='Corn', avg_cost_per_kg=8.0); s.add(mat1); s.flush()
        mat2 = Material(code='M2', name='Soy', avg_cost_per_kg=14.0); s.add(mat2); s.flush()
        recipe = Recipe(code='R1', name='Starter'); s.add(recipe); s.flush()
        ver = RecipeVersion(recipe_id=recipe.id, version_no=1); s.add(ver); s.flush()
        s.add_all([
            RawMaterialStock(material_id=mat1.id, current_qty_kg=1000.0, avg_cost_per_kg=8.0),
            RawMaterialStock(material_id=mat2.id, current_qty_kg=1000.0, avg_cost_per_kg=14.0),
            RecipeItem(recipe_version_id=ver.id, material_id=mat1.id, percentage=60.0,
                       qty_per_ton_kg=600.0, target_qty_per_batch_kg=90.0),
            RecipeItem(recipe_version_id=ver.id, material_id=mat2.id, percentage=40.0,
                       qty_per_ton_kg=400.0, target_qty_per_batch_kg=60.0),
        ])
        wo = WorkOrder(
            order_number='WO-1', customer_id=cust.id, recipe_id=recipe.id,
            recipe_version_id=ver.id, total_required_kg=150.0 * planned,
            batch_size_kg=150.0, raw_weight_kg=150.0, planned_batches=planned,
            status=status, plc_dispatched=True)
        s.add(wo); s.commit()
        return wo.id
    finally:
        s.close()


def _dose(net_g=0, actual=None, errors=None, learned=None):
    return {
        'net_g': net_g,
        'actual_g': list(actual or [0] * 10),
        'error_g': list(errors or [0] * 10),
        'flight_g': [2000] * 10,
        'learned_g': list(learned or [0] * 10),
        'medium_g': [0] * 10,
        'slow_g': [0] * 10,
    }


def _monitor(done, dose):
    return {'orderDone': done, 'orderPlanned': 3, 'dose': dose}


def _run(recorder, maker, monitor, wo_id, operator='op1'):
    s = maker()
    try:
        result = recorder.process(s, monitor, wo_id, operator)
        s.commit()
        return result
    finally:
        s.close()


def _batches(maker):
    s = maker()
    try:
        return s.scalars(select(ProductionBatch).order_by(ProductionBatch.id)).all()
    finally:
        s.close()


def test_completed_batch_recorded_posted_and_counted():
    maker = _maker()
    wo_id = _seed(maker)
    rec = S7BatchRecorder()

    empty = _monitor(0, _dose())
    assert rec.pending(empty) is True  # watermark not loaded yet
    assert _run(rec, maker, empty, wo_id) == {}
    assert rec.pending(empty) is False

    partial = _dose(net_g=80000, actual=[80000] + [0] * 9)
    assert _run(rec, maker, _monitor(0, partial), wo_id) == {}

    final = _dose(net_g=150500, actual=[100500, 150500] + [0] * 8,
                  errors=[500] + [0] * 9, learned=[2250] + [0] * 9)
    result = _run(rec, maker, _monitor(1, final), wo_id)
    assert result['recorded'] and result['posted'] is True and result['gap'] == 0

    s = maker()
    try:
        batches = s.scalars(select(ProductionBatch)).all()
        assert len(batches) == 1
        b = batches[0]
        assert b.status == 'COMPLETED' and b.plc_batch_counter == 1
        assert b.target_weight_kg == 150.0 and b.actual_output_weight_kg == 150.5
        assert b.work_order_id == wo_id and b.data_quality_flag is None
        bw = s.scalar(select(BatchWeight).where(BatchWeight.batch_id == b.id))
        assert bw.actual_net_wt_kg == 150.5 and bw.weight_error_kg == 0.5
        assert 100.3 < bw.accuracy_pct < 100.4
        txns = s.scalars(select(InventoryTransaction).where(
            InventoryTransaction.txn_type == 'BATCH_CONSUMPTION')).all()
        assert len(txns) == 2  # both recipe materials deducted
        fstk = s.scalar(select(FinishedProductStock))
        assert fstk.available_qty_kg == 150.5
        assert s.scalar(select(JournalEntry)) is not None  # batch cost posted to ledger
        wo = s.get(WorkOrder, wo_id)
        assert wo.completed_batches == 1 and wo.actual_produced_kg == 150.5
        wm = s.scalar(select(SystemSetting).where(SystemSetting.key == 's7_batch_last_done'))
        assert wm.value == '1'
    finally:
        s.close()

    # Same counter again: no duplicate batch, no double posting.
    assert _run(rec, maker, _monitor(1, final), wo_id) == {}
    assert len(_batches(maker)) == 1


def test_gap_and_missing_weight_hold_inventory_posting():
    maker = _maker()
    wo_id = _seed(maker, planned=5)
    rec = S7BatchRecorder()
    _run(rec, maker, _monitor(0, _dose()), wo_id)

    # Counter jumps 0 -> 2 (SCADA was down for one batch): latest is recorded
    # with its real weight but flagged; posting held for supervisor review.
    _run(rec, maker, _monitor(2, _dose(net_g=151000)), wo_id)
    gap_batch = _batches(maker)[0]
    assert gap_batch.plc_batch_counter == 2
    assert 'COUNTER_GAP' in gap_batch.data_quality_flag
    assert gap_batch.inventory_posted is False

    # Next batch runs with a dead scale frame (actuals stay zero tick after tick),
    # then the counter increments: recorded with zero weight, never fabricated.
    _run(rec, maker, _monitor(2, _dose(net_g=0)), wo_id)
    _run(rec, maker, _monitor(3, _dose(net_g=0)), wo_id)
    missing = _batches(maker)[1]
    assert missing.actual_output_weight_kg == 0.0
    assert 'WEIGHT_MISSING' in missing.data_quality_flag
    assert missing.inventory_posted is False


def test_counter_reset_bumps_epoch_without_duplicates():
    maker = _maker()
    wo_id = _seed(maker, planned=5)
    rec = S7BatchRecorder()
    _run(rec, maker, _monitor(0, _dose()), wo_id)
    _run(rec, maker, _monitor(1, _dose(net_g=150200)), wo_id)
    assert len(_batches(maker)) == 1

    # PLC counter reset (new order send / DB download): resync, then the same
    # counter value records a NEW batch under the next epoch.
    assert _run(rec, maker, _monitor(0, _dose()), wo_id)['resync'] is True
    _run(rec, maker, _monitor(1, _dose(net_g=149800)), wo_id)
    batches = _batches(maker)
    assert len(batches) == 2
    assert batches[0].batch_uid != batches[1].batch_uid
    assert all(b.status == 'COMPLETED' for b in batches)


def test_new_recorder_instance_resumes_from_persisted_watermark():
    maker = _maker()
    wo_id = _seed(maker)
    rec = S7BatchRecorder()
    _run(rec, maker, _monitor(0, _dose()), wo_id)
    _run(rec, maker, _monitor(1, _dose(net_g=150100)), wo_id)
    assert len(_batches(maker)) == 1

    fresh = S7BatchRecorder()
    assert fresh.process(maker(), _monitor(1, _dose(net_g=150100)), wo_id, 'op1') == {}
    assert len(_batches(maker)) == 1


def test_no_linkable_work_order_skips_recording_but_advances():
    maker = _maker()
    rec = S7BatchRecorder()
    s = maker()
    try:
        assert rec.process(s, _monitor(0, _dose()), None, 'op1') == {}
        s.commit()
        result = rec.process(s, _monitor(1, _dose(net_g=150000)), None, 'op1')
        s.commit()
    finally:
        s.close()
    assert result['skipped'] == 'no_linkable_work_order'
    assert _batches(maker) == []
    assert rec.pending(_monitor(1, _dose())) is False


def test_pending_gate_without_order_counter():
    rec = S7BatchRecorder()
    assert rec.pending({'dose': _dose()}) is False
    assert rec.pending({'orderDone': 4}) is True
