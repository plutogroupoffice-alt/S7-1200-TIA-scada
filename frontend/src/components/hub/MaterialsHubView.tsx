import React, { useEffect, useState } from "react";
import { ArchiveRestore, History, Printer, RotateCcw } from "lucide-react";
import { apiGet, apiPost } from "../../api";
import { fmtNum } from "../../format";
import { showInAppDocument } from "../../inAppDocs";
import { ColumnDef, FieldDef, Workbench } from "../workbench/Workbench";
import type { Values } from "../workbench/sheet";

interface Option {
  id: number;
  name: string;
  code: string;
}
interface Material extends Option {
  category_id: number | null;
  category_name: string;
  supplier_id: number | null;
  supplier_name: string;
  unit: string;
  min_stock_kg: number;
  current_stock_kg: number;
  avg_cost_per_kg: number | null;
  storage_location: string;
  shelf_life_days: number;
  is_low_stock: boolean;
  is_oil_liquid: boolean;
  is_manual_micro: boolean;
}
export interface OrderLine {
  id: number;
  po_id: number;
  po_number: string;
  status: string;
  supplier_id: number;
  material_id: number;
  material: string;
  qty_kg: number;
  unit_price: number;
  received_qty_kg: number;
}
const options = (rows: Option[]) =>
  rows.map((r) => ({ value: String(r.id), label: `${r.code} · ${r.name}` }));
const mainStore = "مخزن الخامات الرئيسي";
const isNew = (v: Values) =>
  v.op === "CARD" || (["RECEIVE", "QUICK"].includes(v.op) && v.material_id === "NEW");
const isCatalog = (v: Values, edit: boolean) => edit || isNew(v);
const receipt = (v: Values, edit: boolean) => !edit && ["RECEIVE", "QUICK", "PO"].includes(v.op);
const adjustment = (v: Values, edit: boolean) => !edit && ["ADJUSTMENT", "PHYSICAL_COUNT"].includes(v.op);
const cardPayload = (v: Values, canCost: boolean) => ({
  name: v.name.trim(),
  unit: v.unit || "KG",
  category_id: Number(v.category_id) || null,
  supplier_id: Number(v.usual_supplier) || null,
  min_stock_kg: Number(v.min_stock_kg) || 0,
  storage_location: v.location || mainStore,
  shelf_life_days: Number(v.shelf_life_days) || 0,
  is_oil_liquid: v.is_oil_liquid === "true",
  is_manual_micro: v.is_manual_micro === "true",
  ...(canCost ? { avg_cost_per_kg: Number(v.avg_cost_per_kg) || 0 } : {}),
});

export const MaterialsHubView: React.FC<{ hasPerm?: (p: string) => boolean; initialCreate?: Values; initialView?: "catalog" | "ledger" }> = ({
  hasPerm,
  initialCreate,
  initialView = "catalog",
}) => {
  const canWrite = !!hasPerm?.("inventory.manage"),
    canCost = !!hasPerm?.("recipe.cost"),
    canPurchase = !!hasPerm?.("purchase.manage");
  const trust = canWrite || !!hasPerm?.("toll.execute") || !!hasPerm?.("toll.manage");
  const [history, setHistory] = useState<Material | null>(null);
  const preset = React.useRef(initialCreate);
  useEffect(() => {
    preset.current = undefined;
  }, []);
  const [all, setAll] = useState<Material[]>([]),
    [suppliers, setSuppliers] = useState<Option[]>([]),
    [customers, setCustomers] = useState<Option[]>([]);
  const [cats, setCats] = useState<{ id: number; name_ar: string }[]>([]),
    [poLines, setPoLines] = useState<OrderLine[]>([]);
  const [ledger, setLedger] = useState(initialView === "ledger"),
    [mid, setMid] = useState("");
  const [lookupError, setLookupError] = useState("");
  useEffect(() => {
    setLedger(initialView === "ledger");
    setMid("");
  }, [initialView]);
  useEffect(() => {
    let active = true;
    const fail = (e: Error) => active && setLookupError(e.message);
    apiGet<typeof cats>("/api/materials/categories")
      .then((r) => active && setCats(r))
      .catch(fail);
    if (hasPerm?.("inventory.view"))
      apiGet<Option[]>("/api/suppliers")
        .then((r) => active && setSuppliers(r))
        .catch(fail);
    if (trust)
      apiGet<Option[]>("/api/inventory/intake/customers")
        .then((r) => active && setCustomers(r))
        .catch(fail);
    return () => {
      active = false;
    };
  }, [trust, hasPerm]);
  useEffect(() => {
    let active = true;
    if (canWrite)
      apiGet<OrderLine[]>("/api/purchases/order-lines")
        .then(
          (r) =>
            active && setPoLines(r.filter((l) => l.qty_kg > l.received_qty_kg && l.status !== "RECEIVED")),
        )
        .catch((e) => active && setLookupError(e.message));
    return () => {
      active = false;
    };
  }, [canPurchase, canWrite, all]);
  const categories = cats.map((c) => ({ value: String(c.id), label: c.name_ar }));
  const operations = [
    ...(trust ? [{ value: "RECEIVE", label: "استلام خامة" }] : []),
    ...(canWrite
      ? [
          { value: "CARD", label: "بطاقة خامة بلا وارد" },
          { value: "PO", label: "استلام على أمر شراء" },
          { value: "ADJUSTMENT", label: "تسوية رصيد" },
          { value: "PHYSICAL_COUNT", label: "جرد فعلي" },
        ]
      : []),
    ...(canPurchase ? [{ value: "QUICK", label: "شراء سريع — أمر + استلام + فاتورة" }] : []),
    ...(canCost ? [{ value: "PRICE", label: "تسعير الخامة" }] : []),
  ];
  const fields: FieldDef[] = [
    {
      key: "op",
      label: "العملية",
      kind: "select",
      defaultValue: operations[0]?.value,
      required: true,
      options: operations,
      visible: (_, e) => !e,
    },
    {
      key: "material_id",
      label: "الخامة المسجّلة أو جديدة",
      kind: "select",
      required: true,
      choices: (v) => [
        ...(canWrite && ["RECEIVE", "QUICK"].includes(v.op) ? [{ value: "NEW", label: "خامة جديدة" }] : []),
        ...options(all),
      ],
      visible: (v, e) => !e && !["CARD", "PO"].includes(v.op),
    },
    {
      key: "po_item_id",
      label: "بند أمر الشراء",
      kind: "select",
      required: true,
      options: poLines.map((l) => ({
        value: String(l.id),
        label: `${l.po_number} · ${l.material} · متبقٍ ${fmtNum(l.qty_kg - l.received_qty_kg, 3)} كجم · ${fmtNum(l.unit_price, 4)} / كجم`,
      })),
      span: 2,
      visible: (v, e) => !e && v.op === "PO",
    },
    { key: "name", label: "اسم الخامة الجديدة", kind: "text", required: true, span: 2, visible: isCatalog },
    { key: "category_id", label: "الفئة", kind: "select", options: categories, visible: isCatalog },
    {
      key: "unit",
      label: "الوحدة",
      kind: "select",
      defaultValue: "KG",
      options: [
        { value: "KG", label: "كجم" },
        { value: "TON", label: "طن" },
        { value: "LITER", label: "لتر" },
        { value: "PIECE", label: "قطعة" },
      ],
      visible: isCatalog,
    },
    {
      key: "usual_supplier",
      label: "المورد المعتاد للبطاقة",
      kind: "select",
      options: options(suppliers),
      visible: isCatalog,
    },
    { key: "min_stock_kg", label: "حد الطلب (كجم)", kind: "number", visible: isCatalog },
    ...(canCost
      ? [{ key: "avg_cost_per_kg", label: "التكلفة التقديرية", kind: "number" as const, visible: isCatalog }]
      : []),
    { key: "shelf_life_days", label: "مدة الصلاحية (يوم)", kind: "number", visible: isCatalog },
    { key: "is_oil_liquid", label: "زيت سائل", kind: "checkbox", visible: isCatalog },
    { key: "is_manual_micro", label: "إضافة يدوية", kind: "checkbox", visible: isCatalog },
    {
      key: "source",
      label: "ملكية الوارد",
      kind: "select",
      defaultValue: canWrite ? "SUPPLIER" : "CUSTOMER",
      options: [
        ...(canWrite ? [{ value: "SUPPLIER", label: "شراء من مورد" }] : []),
        { value: "CUSTOMER", label: "أمانة من عميل" },
      ],
      visible: (v, e) => !e && v.op === "RECEIVE",
    },
    {
      key: "supplier_id",
      label: "مورد الشحنة",
      kind: "select",
      options: options(suppliers),
      required: true,
      visible: (v, e) =>
        receipt(v, e) && (v.op === "QUICK" || (v.op === "RECEIVE" && v.source !== "CUSTOMER")),
    },
    {
      key: "customer_id",
      label: "صاحب الأمانة",
      kind: "select",
      options: options(customers),
      required: true,
      visible: (v, e) => !e && v.op === "RECEIVE" && v.source === "CUSTOMER",
    },
    { key: "gross_weight_kg", label: "الوزن القائم (كجم)", kind: "number", required: true, visible: receipt },
    { key: "tare_weight_kg", label: "وزن الفارغ (كجم)", kind: "number", visible: receipt },
    {
      key: "unit_price_per_kg",
      label: "سعر الكيلو",
      kind: "number",
      hint: "لأمر الشراء: الفراغ يعني سعر البند. للأمانة: السعر المعلن اختياري.",
      visible: receipt,
    },
    {
      key: "reference_price_action",
      label: "قرار السعر المرجعي",
      kind: "select",
      defaultValue: "ASK",
      options: [
        { value: "ASK", label: "اسأل عند اختلاف السعر" },
        { value: "KEEP", label: "حفظ بدون تحديث السعر المرجعي" },
        { value: "UPDATE", label: "حفظ وتحديث السعر المرجعي" },
      ],
      hint: "السعر المرجعي هو ما تُسعَّر به التركيبات الجديدة — سعر الاستلام الفعلي يُحفظ في الإذن دائماً",
      visible: (v, e) =>
        receipt(v, e) && !(v.op === "RECEIVE" && v.source === "CUSTOMER"),
    },
    { key: "vehicle_number", label: "رقم السيارة", kind: "text", visible: receipt },
    { key: "driver_name", label: "اسم السائق", kind: "text", visible: receipt },
    {
      key: "supplier_invoice",
      label: "رقم فاتورة المورد",
      kind: "text",
      visible: (v, e) => receipt(v, e) && !(v.op === "RECEIVE" && v.source === "CUSTOMER"),
    },
    { key: "tax_rate", label: "الضريبة %", kind: "number", visible: (v, e) => !e && v.op === "QUICK" },
    {
      key: "invoice_date",
      label: "تاريخ فاتورة الشراء",
      kind: "date",
      visible: (v, e) => !e && v.op === "QUICK",
    },
    {
      key: "qty_value_kg",
      label: "كمية التسوية (+/−) أو الرصيد المعدود (كجم)",
      kind: "number",
      required: true,
      visible: adjustment,
    },
    {
      key: "location",
      label: "موقع التخزين",
      kind: "text",
      placeholder: mainStore,
      visible: (v, e) => e || v.op !== "PRICE",
    },
    {
      key: "price",
      label: "السعر الجديد للكيلو",
      kind: "number",
      required: true,
      visible: (v, e) => !e && v.op === "PRICE",
    },
    { key: "note", label: "سبب التسعير", kind: "text", visible: (v, e) => !e && v.op === "PRICE" },
    { key: "notes", label: "ملاحظات الاستلام", kind: "text", span: 2, visible: receipt },
    {
      key: "reason",
      label: "سبب الجرد أو التسوية",
      kind: "text",
      span: 2,
      required: true,
      visible: adjustment,
    },
  ];
  const payload = (v: Values, edit: boolean) => {
    if (edit) return cardPayload(v, canCost);
    if (v.op === "PRICE") return { price_per_kg: Number(v.price), note: v.note || null };
    if (adjustment(v, false))
      return {
        material_id: Number(v.material_id),
        mode: v.op,
        qty_value_kg: Number(v.qty_value_kg),
        reason: v.reason,
        warehouse_location:
          v.location || all.find((m) => String(m.id) === v.material_id)?.storage_location || mainStore,
      };
    const line = v.op === "PO" ? poLines.find((l) => String(l.id) === v.po_item_id) : undefined;
    const source = v.op === "RECEIVE" ? v.source : "SUPPLIER";
    if (v.op !== "CARD" && Number(v.gross_weight_kg) <= Number(v.tare_weight_kg || 0))
      throw new Error("الوزن القائم يجب أن يتجاوز الفارغ");
    if (v.op !== "CARD" && source !== "CUSTOMER" && !line && !v.unit_price_per_kg)
      throw new Error("أدخل سعر الكيلو (أو 0 صراحةً)");
    return {
      material_id: isNew(v) ? null : line?.material_id || Number(v.material_id),
      new_material: isNew(v) ? cardPayload(v, canCost) : null,
      po_item_id: line?.id,
      quick_purchase: v.op === "QUICK",
      tax_rate: v.op === "QUICK" ? Number(v.tax_rate) || 0 : 0,
      invoice_date: v.op === "QUICK" ? v.invoice_date || null : null,
      receipt:
        v.op === "CARD"
          ? null
          : {
              source,
              supplier_id: source === "SUPPLIER" ? line?.supplier_id || Number(v.supplier_id) : null,
              customer_id: source === "CUSTOMER" ? Number(v.customer_id) : null,
              gross_weight_kg: Number(v.gross_weight_kg),
              tare_weight_kg: Number(v.tare_weight_kg) || 0,
              unit_price_per_kg: v.unit_price_per_kg ? Number(v.unit_price_per_kg) : line?.unit_price || 0,
              vehicle_number: v.vehicle_number || null,
              driver_name: v.driver_name || null,
              supplier_invoice: source === "SUPPLIER" ? v.supplier_invoice || null : null,
              warehouse_location:
                v.location ||
                all.find((m) => m.id === (line?.material_id || Number(v.material_id)))?.storage_location ||
                mainStore,
              notes: v.notes || null,
              update_reference_price:
                v.update_reference_price === "true"
                  ? true
                  : v.update_reference_price === "false"
                    ? false
                    : null,
            },
    };
  };
  const columns: ColumnDef<Material>[] = [
    { key: "code", label: "الكود", mono: true },
    { key: "name", label: "الخامة" },
    { key: "category_name", label: "الفئة" },
    {
      key: "current_stock_kg",
      label: "رصيد المصنع (كجم)",
      render: (m) => (
        <b className={m.is_low_stock ? "text-rose-300" : "text-emerald-300"}>
          {fmtNum(m.current_stock_kg, 3)}
        </b>
      ),
    },
    { key: "min_stock_kg", label: "حد الطلب", numeric: true },
    ...(canCost ? [{ key: "avg_cost_per_kg", label: "متوسط التكلفة", numeric: true }] : []),
    { key: "supplier_name", label: "المورد المعتاد" },
    { key: "storage_location", label: "الموقع" },
  ];
  if (history)
    return (
      <Workbench
        key="prices"
        title={`سجل أسعار ${history.name}`}
        endpoint={`/api/materials/${history.id}/price-history`}
        pageSize={200}
        rowsKey="history"
        tools={
          <button className="hmi-btn hmi-btn-neutral" onClick={() => setHistory(null)}>
            رجوع للخامات
          </button>
        }
        columns={[
          { key: "changed_at", label: "التاريخ" },
          { key: "old_price_per_kg", label: "السعر السابق", numeric: true },
          { key: "new_price_per_kg", label: "السعر الجديد", numeric: true },
          { key: "source", label: "المصدر" },
          { key: "changed_by", label: "بواسطة" },
          { key: "note", label: "السبب" },
        ]}
      />
    );
  return (
    <div className="space-y-2" dir="rtl">
      {lookupError && (
        <p role="alert" className="text-rose-300">
          {lookupError}
        </p>
      )}
      <div className="scada-panel flex flex-wrap items-center gap-3 p-2 text-xs">
        {hasPerm?.("inventory.view") && (
          <div className="ui-tabs">
            <button type="button" className={`ui-tab ${!ledger ? "ui-tab-active" : ""}`} onClick={() => setLedger(false)}>
              رصيد الخامات والجرد
            </button>
            <button type="button" className={`ui-tab ${ledger ? "ui-tab-active" : ""}`} onClick={() => setLedger(true)}>
              كشف حركة خامة
            </button>
          </div>
        )}
        {ledger && (
          <label>
            الخامة{" "}
            <select className="field-input w-56" value={mid} onChange={(e) => setMid(e.target.value)}>
              <option value="">— اختر —</option>
              {options(all).map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {ledger ? (
        <MaterialLedger key="ledger" mid={mid} canWrite={canWrite} />
      ) : (
        <Workbench<Material>
          key="catalog"
          title="الخامات"
          endpoint="/api/materials"
          onLoaded={setAll}
          fields={fields}
          columns={columns}
          filters={[
            { key: "q", label: "اسم / كود / موقع", kind: "text" },
            { key: "category_id", label: "الفئة", kind: "select", options: categories },
            { key: "supplier_id", label: "المورد المعتاد", kind: "select", options: options(suppliers) },
            { key: "low", label: "تحت حد الطلب", kind: "checkbox" },
            { key: "liquid", label: "زيوت سائلة", kind: "checkbox" },
          ]}
          clientFilter={(m, v) =>
            (!v.q || `${m.code} ${m.name} ${m.storage_location}`.toLowerCase().includes(v.q.toLowerCase())) &&
            (!v.category_id || String(m.category_id) === v.category_id) &&
            (!v.supplier_id || String(m.supplier_id) === v.supplier_id) &&
            (v.low !== "true" || m.is_low_stock) &&
            (v.liquid !== "true" || m.is_oil_liquid)
          }
          createEndpoint={(v) =>
            v.op === "PRICE"
              ? `/api/materials/${v.material_id}/price`
              : adjustment(v, false)
                ? "/api/inventory/adjust"
                : "/api/inventory/intake"
          }
          createLabel="استلام / بطاقة خامة"
          initialCreate={preset.current}
          updateEndpoint={canWrite ? (m) => `/api/materials/${m.id}` : undefined}
          deleteEndpoint={canWrite ? (m) => `/api/materials/${m.id}` : undefined}
          canWrite={operations.length > 0}
          importable={canWrite}
          beforeCreate={async (v, file) => {
            if (file && !["CARD", "RECEIVE"].includes(v.op))
              throw new Error("الاستيراد لبطاقة الخامة والوارد الافتتاحي فقط");
            // مقارنة سعر الإذن بالسعر المرجعي — قرار المحاسب قبل الحفظ (المحاسب = recipe.cost)
            const supplierReceipt =
              ["RECEIVE", "QUICK", "PO"].includes(v.op) &&
              !(v.op === "RECEIVE" && v.source === "CUSTOMER");
            if (canCost && supplierReceipt && !isNew(v)) {
              const line = poLines.find((l) => String(l.id) === v.po_item_id);
              const matId = line?.material_id || Number(v.material_id);
              const price = Number(v.unit_price_per_kg) || line?.unit_price || 0;
              if (matId && price > 0) {
                let chk: any = null;
                try {
                  chk = await apiPost<any>("/api/inventory/receipts/price-check", {
                    material_id: matId,
                    unit_price_per_kg: price,
                    gross_weight_kg: Number(v.gross_weight_kg) || 0,
                    tare_weight_kg: Number(v.tare_weight_kg) || 0,
                  });
                } catch {
                  chk = null; // تعذّر الفحص لا يمنع الاستلام — يُترك القرار على الافتراضي
                }
                if (chk?.price_differs) {
                  const action = v.reference_price_action || "ASK";
                  let upd: boolean | null = null;
                  if (action === "KEEP") upd = false;
                  else if (action === "UPDATE") upd = true;
                  else {
                    const msg =
                      `تنبيه فرق السعر: سعر الاستلام ${fmtNum(chk.receipt_price_per_kg, 4)} ج.م/كجم يختلف عن ` +
                      `السعر المرجعي ${fmtNum(chk.reference_price_per_kg, 4)} ج.م/كجم ` +
                      `بفرق ${fmtNum(chk.diff_per_kg, 4)} (${chk.diff_pct}%).\n` +
                      `السعر المرجعي يُستخدم لتسعير ${chk.recipes_using_material} تركيبة — ` +
                      `تحديثه يخص أوامر التشغيل الجديدة فقط ولا يمس الأوامر المجمّدة أو الباتشات أو الفواتير.\n\n` +
                      `سعر الإذن الفعلي سيُحفظ في الإذن في كل الأحوال.\n\n` +
                      `اضغط «موافق» = حفظ الإذن وتحديث السعر المرجعي بالمتوسط الجديد.`;
                    if (window.confirm(msg)) upd = true;
                    else if (
                      window.confirm(
                        "هل تريد حفظ الإذن بدون تحديث السعر المرجعي؟\n\n(إلغاء مرة أخرى لإيقاف الحفظ)",
                      )
                    )
                      upd = false;
                    else throw new Error("أُلغي حفظ الإذن بقرار المحاسب بسبب فرق السعر");
                  }
                  v.update_reference_price = upd === null ? "" : String(upd);
                }
              }
            }
          }}
          toPayload={payload}
          toForm={(m) => ({
            ...Object.fromEntries(Object.entries(m).map(([k, v]) => [k, String(v ?? "")])),
            usual_supplier: String(m.supplier_id ?? ""),
            location: m.storage_location,
          })}
          rowActions={[
            {
              key: "receive",
              icon: ArchiveRestore,
              label: "استلام شحنة لهذه الخامة",
              visible: () => trust,
              onClick: (m, a) =>
                a.create({
                  material_id: String(m.id),
                  supplier_id: String(m.supplier_id ?? ""),
                  location: m.storage_location,
                }),
            },
            {
              key: "price-history",
              icon: History,
              label: "سجل أسعار الخامة",
              visible: () => canCost,
              onClick: (m) => setHistory(m),
            },
          ]}
          totalLine={(rows) =>
            `رصيد الخامات المعروضة: ${fmtNum(
              rows.reduce((s, m) => s + m.current_stock_kg, 0),
              3,
            )} كجم`
          }
        />
      )}
    </div>
  );
};

interface Movement {
  row_key: string;
  qty_kg: number;
  kind: string;
  reference_id: number | null;
  ref: string;
  owner: string;
  is_reversed: boolean;
  reversal_of_id: number | null;
  id: number;
}
function MaterialLedger({ mid, canWrite }: { mid: string; canWrite: boolean }) {
  const [err, setErr] = useState("");
  const [balances, setBalances] = useState<{ plant_stock_kg: number; customer_balance_kg: number } | null>(
    null,
  );
  const onResponse = React.useCallback((data: any) => setBalances(data.material), []);
  return (
    <>
      <Workbench<Movement>
        title="كشف حركة الخامة"
        endpoint={mid ? `/api/catalog/trace?material_id=${mid}` : ""}
        pageSize={500}
        rowsKey="movements"
        idKey="row_key"
        onResponse={onResponse}
        subtitle={
          mid && balances
            ? `رصيد المصنع: ${fmtNum(balances.plant_stock_kg, 3)} كجم · أمانات العملاء: ${fmtNum(balances.customer_balance_kg, 3)} كجم`
            : undefined
        }
        filters={[
          {
            key: "owner",
            label: "الملكية",
            kind: "select",
            serverParam: "owner",
            options: [
              { value: "PLANT", label: "المصنع" },
              { value: "CUSTOMER", label: "أمانة العميل" },
            ],
          },
          { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
          { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
        ]}
        columns={[
          { key: "at", label: "التاريخ" },
          { key: "owner_name", label: "صاحب الرصيد" },
          { key: "ref", label: "المرجع" },
          { key: "kind", label: "الحركة" },
          {
            key: "in",
            label: "وارد (كجم)",
            render: (r) => fmtNum(Math.max(r.qty_kg, 0), 3),
            sheetValue: (r) => Math.max(r.qty_kg, 0),
          },
          {
            key: "out",
            label: "منصرف (كجم)",
            render: (r) => fmtNum(Math.max(-r.qty_kg, 0), 3),
            sheetValue: (r) => Math.max(-r.qty_kg, 0),
          },
          { key: "balance_kg", label: "رصيد الموقع بعدها", numeric: true },
          { key: "note", label: "البيان" },
          { key: "by", label: "بواسطة" },
        ]}
        rowActions={[
          {
            key: "print",
            label: "طباعة إذن الاستلام",
            icon: Printer,
            visible: (r) => r.kind === "RECEIPT" && !!r.reference_id,
            onClick: (r) =>
              showInAppDocument({ title: r.ref, url: `/api/documents/raw-receipt/${r.reference_id}` }),
          },
          {
            key: "reverse",
            label: "عكس الحركة",
            icon: RotateCcw,
            visible: (r) => canWrite && r.owner === "PLANT" && !r.is_reversed && !r.reversal_of_id,
            onClick: async (r, a) => {
              const reason = window.prompt(`سبب عكس الحركة ${r.ref}`)?.trim();
              if (!reason) return;
              try {
                await apiPost(`/api/inventory/transactions/${r.id}/reverse`, { reason });
                setErr("");
                await a.reload();
              } catch (e: any) {
                setErr(e.message);
              }
            },
          },
        ]}
        emptyHint={mid ? "لا حركة في هذه الفترة" : "اختر خامة لعرض حركتها"}
      />
      {err && <p role="alert">{err}</p>}
    </>
  );
}
