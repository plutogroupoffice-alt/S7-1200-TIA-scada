import React, { useCallback, useEffect, useState } from "react";
import { ArchiveRestore, Check, FileCheck, Plus, Printer, RefreshCw, Trash2, X } from "lucide-react";
import { apiGet, apiPost } from "../../api";
import { fmtMoney, fmtNum } from "../../format";
import { showInAppDocument } from "../../inAppDocs";
import { useLiveRefresh } from "../../useLiveRefresh";
import { Workbench } from "../workbench/Workbench";
import { HelpButton } from "../TodayView";
import type { Values } from "../workbench/sheet";
import type { OrderLine } from "./MaterialsHubView";

type DocType = "PO" | "SUPPLIER_INVOICE";
interface Purchase {
  row_key: string;
  id: number;
  doc_type: DocType;
  number: string;
  doc_type_ar: string;
  supplier_name: string;
  supplier_id: number;
  date: string;
  total: number;
  tax: number;
  status: string;
  status_ar: string;
  match_status: string | null;
  match_ar: string | null;
  print_url: string;
}
interface Summary {
  ordered: number;
  invoiced: number;
  pending_approval: number;
  unmatched: number;
}
interface Option {
  id: number;
  name: string;
  code: string;
  is_active?: boolean;
}
const types = [
  { value: "PO", label: "أمر شراء" },
  { value: "SUPPLIER_INVOICE", label: "فاتورة مورد" },
];
const states = [
  { value: "DRAFT", label: "مسودة" },
  { value: "PENDING", label: "قيد المراجعة" },
  { value: "APPROVED", label: "معتمد" },
  { value: "PARTIALLY_RECEIVED", label: "مستلم جزئياً" },
  { value: "RECEIVED", label: "مستلم بالكامل" },
  { value: "REJECTED", label: "مرفوض" },
  { value: "CANCELLED", label: "ملغى" },
];
const btn = "hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]";

type Props = {
  hasPerm: (code: string) => boolean;
  notify: (m: string, k?: "success" | "error" | "info") => void;
  openStatement: (p: { kind: "supplier"; id: number; name: string }) => void;
  receive: (v: Values) => void;
};
export function PurchasesHubView({ hasPerm, notify, receive, openStatement }: Props) {
  const [refresh, setRefresh] = useState(0),
    [open, setOpen] = useState(false),
    [summary, setSummary] = useState<Summary | null>(null);
  const [suppliers, setSuppliers] = useState<Option[]>([]),
    [materials, setMaterials] = useState<Option[]>([]),
    [lines, setLines] = useState<OrderLine[]>([]);
  const [today, setToday] = useState(""),
    [error, setError] = useState("");
  const write = hasPerm("purchase.manage"),
    stock = hasPerm("inventory.manage"),
    approve = write || hasPerm("report.financial") || hasPerm("system.settings");
  const loaded = useCallback((r: { summary: Summary; today: string }) => {
    setSummary(r.summary);
    setToday(r.today);
  }, []);
  const reload = () => setRefresh((n) => n + 1);
  useLiveRefresh(reload, [
    "/api/purchases",
    "/api/purchase-orders",
    "/api/supplier-invoices",
    "/api/inventory/intake",
    "/api/parties",
  ]);
  useEffect(() => {
    let active = true;
    Promise.all([
      apiGet<Option[]>("/api/purchases/suppliers"),
      write ? apiGet<Option[]>("/api/materials") : [],
      write || stock ? apiGet<OrderLine[]>("/api/purchases/order-lines") : [],
    ])
      .then(([s, m, l]) => {
        if (active) {
          setSuppliers(s);
          setMaterials(m);
          setLines(l);
          setError("");
        }
      })
      .catch((e) => active && setError(e.message));
    return () => {
      active = false;
    };
  }, [refresh, write, stock, open]);
  const doAction = async (r: Purchase, action: "approve" | "reject" | "cancel" | "match") => {
    const force = action === "approve" && r.doc_type === "SUPPLIER_INVOICE" && r.match_status !== "MATCHED";
    let reason: string | undefined;
    if (force || action === "reject" || action === "cancel") {
      reason = window
        .prompt(`${r.number} — ${force ? "سبب تجاوز فرق المطابقة" : "سبب الرفض أو الإلغاء"}`)
        ?.trim();
      if (!reason) return;
    } else if (action === "approve" && !window.confirm(`اعتماد ${r.number}؟`)) return;
    try {
      const res = await apiPost(
        `/api/${r.doc_type === "PO" ? "purchase-orders" : "supplier-invoices"}/${r.id}/${action}`,
        { reason, force },
      );
      notify(action === "match" ? res.note_ar || "حُدّثت المطابقة" : `حُدّث ${r.number}`, "success");
      reload();
    } catch (e: any) {
      notify(e.message, "error");
    }
  };
  return (
    <div className="space-y-2" dir="rtl">
      {error && (
        <p role="alert" className="text-rose-300">
          {error}
        </p>
      )}
      <Workbench<Purchase>
        title="المشتريات"
        subtitle="أوامر الشراء وفواتير الموردين"
        endpoint="/api/purchases"
        exportEndpoint="/api/purchases/export.xlsx"
        idKey="row_key"
        refreshKey={refresh}
        onResponse={loaded}
        tools={
          <>
            {/* زر إرشاد للمحاسب المبتدئ: يشرح دورة الشراء من الأمر حتى السداد */}
            <HelpButton
              text="دورة الشراء: 1) «مستند شراء جديد» = أمر شراء من المورد أو فاتورة واردة ← 2) اعتمد الأمر حتى يصبح «معتمد» ← 3) استلم البضاعة بزر «استلام على الأمر» أو بـ«شراء سريع واستلام» ← 4) سجّل فاتورة المورد واربطها بالأمر لمراجعة المطابقة ← 5) ادفع عبر كشف حساب المورد. «تقرير المطابقة» يقارن الأمر بالفاتورة بالاستلام."
            />
            {write && (
              <button
                className="hmi-btn hmi-btn-start"
                title="إنشاء أمر شراء من المورد أو تسجيل فاتورة مورد واردة"
                onClick={() => setOpen(true)}
              >
                <Plus className="w-3 h-3" /> مستند شراء جديد
              </button>
            )}
            {write && (
              <button
                className={btn}
                title="شراء مباشر مع الاستلام في خطوة واحدة — بدون أمر شراء مسبق"
                onClick={() => receive({ op: "QUICK" })}
              >
                شراء سريع واستلام
              </button>
            )}
            <button
              className={btn}
              title="طباعة تقرير يقارن أمر الشراء بفاتورة المورد والكميات المستلمة فعلياً"
              onClick={() =>
                showInAppDocument({
                  title: "تقرير المطابقة الثلاثية",
                  url: "/api/purchasing/three-way-match/print",
                })
              }
            >
              تقرير المطابقة
            </button>
          </>
        }
        filters={[
          { key: "doc_type", label: "نوع المستند", kind: "select", options: types, serverParam: "doc_type" },
          {
            key: "supplier_id",
            label: "المورد",
            kind: "select",
            serverParam: "supplier_id",
            options: suppliers.map((s) => ({ value: String(s.id), label: s.name })),
          },
          { key: "status", label: "الحالة", kind: "select", options: states, serverParam: "status" },
          { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
          { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
          { key: "q", label: "رقم المستند أو اسم المورد", kind: "text", serverParam: "q", primary: true },
          { key: "unmatched", label: "غير مطابق فقط", kind: "checkbox", serverParam: "unmatched" },
        ]}
        columns={[
          { key: "number", label: "رقم المستند", mono: true },
          { key: "doc_type_ar", label: "النوع" },
          { key: "supplier_name", label: "المورد" },
          { key: "date", label: "التاريخ" },
          {
            key: "total",
            label: "الإجمالي شامل الضريبة",
            render: (r) => (
              <span title="إجمالي المستند شاملاً ضريبة القيمة المضافة">{fmtMoney(r.total)}</span>
            ),
          },
          {
            key: "status_ar",
            label: "الحالة",
            render: (r) => (
              <span title="دورة المستند: مسودة ← قيد المراجعة ← معتمد ← مستلم (كلياً أو جزئياً) أو مرفوض/ملغى">
                {r.status_ar}
              </span>
            ),
          },
          {
            key: "match_ar",
            label: "المطابقة",
            render: (r) => (
              <span title="مقارنة فاتورة المورد بأمر الشراء والكميات المستلمة — غير مطابق يعني فرقاً يحتاج مراجعة قبل الاعتماد">
                {r.match_ar || "—"}
              </span>
            ),
          },
        ]}
        rowActions={[
          {
            key: "print",
            label: "طباعة المستند",
            icon: Printer,
            onClick: (r) => showInAppDocument({ title: `${r.doc_type_ar} ${r.number}`, url: r.print_url }),
          },
          {
            key: "accept",
            label: "اعتماد",
            icon: Check,
            visible: (r) => approve && ["PENDING", "DRAFT"].includes(r.status),
            onClick: (r) => doAction(r, "approve"),
          },
          {
            key: "reject",
            label: "رفض / إلغاء",
            icon: X,
            visible: (r) =>
              approve &&
              (r.doc_type === "PO" ? ["DRAFT", "APPROVED"].includes(r.status) : r.status === "PENDING"),
            onClick: (r) => doAction(r, r.doc_type === "PO" ? "cancel" : "reject"),
          },
          {
            key: "match",
            label: "مراجعة المطابقة",
            icon: RefreshCw,
            visible: (r) => r.doc_type === "SUPPLIER_INVOICE" && r.status === "PENDING",
            onClick: (r) => doAction(r, "match"),
          },
          {
            key: "receive",
            label: "استلام على الأمر في شاشة الخامات",
            icon: ArchiveRestore,
            visible: (r) =>
              stock && r.doc_type === "PO" && ["APPROVED", "PARTIALLY_RECEIVED"].includes(r.status),
            onClick: (r) => {
              const first = lines.find((l) => l.po_id === r.id && l.qty_kg > l.received_qty_kg);
              if (!first) return notify("لا يوجد بند متاح للاستلام؛ حدّث الجدول", "info");
              receive({ op: "PO", po_item_id: String(first.id) });
            },
          },
          {
            key: "statement",
            label: "كشف المورد",
            icon: FileCheck,
            onClick: (r) => openStatement({ kind: "supplier", id: r.supplier_id, name: r.supplier_name }),
          },
        ]}
        totalLine={() =>
          summary &&
          `الأوامر السارية: ${fmtMoney(summary.ordered)} · الفواتير غير المرفوضة: ${fmtMoney(summary.invoiced)} · قيد المراجعة: ${fmtNum(summary.pending_approval)} · غير مطابقة: ${fmtNum(summary.unmatched)}`
        }
      />
      {open && write && (
        <PurchaseForm
          suppliers={suppliers}
          materials={materials}
          orderLines={lines}
          today={today}
          close={() => setOpen(false)}
          saved={(m) => {
            notify(m, "success");
            setOpen(false);
            reload();
          }}
        />
      )}
    </div>
  );
}

type Line = { material: string; item: string; description: string; qty: string; price: string };
const empty = (): Line => ({ material: "", item: "", description: "", qty: "", price: "" });
function PurchaseForm({
  suppliers,
  materials,
  orderLines,
  today,
  close,
  saved,
}: {
  suppliers: Option[];
  materials: Option[];
  orderLines: OrderLine[];
  today: string;
  close: () => void;
  saved: (m: string) => void;
}) {
  const [type, setType] = useState<DocType>("PO"),
    [supplier, setSupplier] = useState(""),
    [po, setPo] = useState("");
  const [day, setDay] = useState(today),
    [expected, setExpected] = useState(""),
    [invoice, setInvoice] = useState(""),
    [tax, setTax] = useState("0"),
    [notes, setNotes] = useState(""),
    [approve, setApprove] = useState(false);
  const [lines, setLines] = useState<Line[]>([empty()]),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const isPO = type === "PO",
    forSupplier = orderLines.filter((l) => String(l.supplier_id) === supplier),
    linked = !isPO && !!po;
  const update = (i: number, patch: Partial<Line>) =>
    setLines((prev) => prev.map((l, j) => (i === j ? { ...l, ...patch } : l)));
  const resetLink = () => {
    setPo("");
    setLines([empty()]);
  };
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await apiPost("/api/purchases", {
        doc_type: type,
        supplier_id: Number(supplier),
        tax_rate: Number(tax),
        date: day || null,
        expected_date: isPO ? expected || null : null,
        invoice_number: isPO ? null : invoice,
        po_id: linked ? Number(po) : null,
        approve_now: isPO && approve,
        notes: isPO ? notes : null,
        items: lines.map((l) => ({
          material_id: Number(l.material) || null,
          po_item_id: linked ? Number(l.item) : null,
          description: l.description || null,
          qty_kg: Number(l.qty),
          unit_price: Number(l.price),
        })),
      });
      saved(`${r.message_ar} — ${r.number}`);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="fixed inset-0 z-[85] overflow-y-auto bg-black/70 p-4">
      <form className="scada-panel max-w-3xl mx-auto p-4 space-y-3 text-xs" onSubmit={submit}>
        <div className="flex items-center justify-between">
          <b>مستند شراء جديد</b>
          <button type="button" disabled={busy} onClick={close} aria-label="إغلاق" className={btn}>
            <X className="w-4 h-4" />
          </button>
        </div>
        {error && (
          <p role="alert" className="text-rose-300">
            {error}
          </p>
        )}
        <fieldset disabled={busy} className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          <label title="أمر شراء: طلب شراء من المورد قبل الاستلام · فاتورة مورد: فاتورة وصلتنا فعلاً">
            نوع المستند
            <select
              className="field-input"
              value={type}
              onChange={(e) => {
                setType(e.target.value as DocType);
                resetLink();
              }}
            >
              {types.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
          <label title="المورد الذي ستُشترى منه البضاعة أو صدرت فاتورته">
            المورد
            <select
              required
              className="field-input"
              value={supplier}
              onChange={(e) => {
                setSupplier(e.target.value);
                resetLink();
              }}
            >
              <option value="">— اختر —</option>
              {suppliers
                .filter((s) => s.is_active !== false)
                .map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            التاريخ
            <input className="field-input" type="date" value={day} onChange={(e) => setDay(e.target.value)} />
          </label>
          {isPO ? (
            <label title="التاريخ المتوقع لوصول البضاعة من المورد">
              التوريد المتوقع
              <input
                className="field-input"
                type="date"
                value={expected}
                onChange={(e) => setExpected(e.target.value)}
              />
            </label>
          ) : (
            <>
              <label title="رقم الفاتورة كما وردت من المورد — إلزامي للتتبع والمطابقة">
                رقم الفاتورة
                <input
                  className="field-input"
                  required
                  value={invoice}
                  onChange={(e) => setInvoice(e.target.value)}
                />
              </label>
              <label title="اربط الفاتورة بأمر شراء قائم لمقارنة الكميات والأسعار تلقائياً — أو اتركها بلا أمر">
                أمر الشراء
                <select
                  className="field-input"
                  value={po}
                  onChange={(e) => {
                    setPo(e.target.value);
                    setLines([empty()]);
                  }}
                >
                  <option value="">بلا أمر شراء</option>
                  {Array.from(new Map(forSupplier.map((l) => [l.po_id, l.po_number])).entries()).map(
                    ([id, n]) => (
                      <option key={id} value={id}>
                        {n}
                      </option>
                    ),
                  )}
                </select>
              </label>
            </>
          )}
          <label title="نسبة ضريبة القيمة المضافة على إجمالي البنود">
            ضريبة %
            <input
              type="number"
              min="0"
              max="100"
              step="any"
              className="field-input"
              value={tax}
              onChange={(e) => setTax(e.target.value)}
            />
          </label>
          {isPO && (
            <>
              <label>
                ملاحظات
                <input className="field-input" value={notes} onChange={(e) => setNotes(e.target.value)} />
              </label>
              <label title="فعّلها ليصبح الأمر معتمداً فور إصداره — وإلا يبقى مسودة/قيد المراجعة">
                <input type="checkbox" checked={approve} onChange={(e) => setApprove(e.target.checked)} />{" "}
                اعتماد الأمر الآن
              </label>
            </>
          )}
        </fieldset>
        <fieldset disabled={busy} className="space-y-2">
          <legend className="font-bold">بنود المستند</legend>
          {lines.map((l, i) => (
            <div key={i} className="grid grid-cols-2 sm:grid-cols-4 gap-2 border-b border-slate-700 pb-2">
              {linked ? (
                <label>
                  بند الأمر
                  <select
                    required
                    className="field-input"
                    value={l.item}
                    onChange={(e) => {
                      const line = forSupplier.find((x) => String(x.id) === e.target.value);
                      update(
                        i,
                        line
                          ? {
                              item: String(line.id),
                              material: String(line.material_id),
                              qty: String(line.received_qty_kg || line.qty_kg),
                              price: String(line.unit_price),
                            }
                          : empty(),
                      );
                    }}
                  >
                    <option value="">— اختر —</option>
                    {forSupplier
                      .filter((x) => String(x.po_id) === po)
                      .map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.material} · #{x.id}
                        </option>
                      ))}
                  </select>
                </label>
              ) : (
                <label>
                  الخامة
                  <select
                    className="field-input"
                    required={isPO}
                    value={l.material}
                    onChange={(e) => update(i, { material: e.target.value })}
                  >
                    <option value="">{isPO ? "— اختر —" : "بند بالوصف"}</option>
                    {materials.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.code} · {m.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {!isPO && !linked && !l.material && (
                <label>
                  وصف البند
                  <input
                    required
                    className="field-input"
                    value={l.description}
                    onChange={(e) => update(i, { description: e.target.value })}
                  />
                </label>
              )}
              <label>
                الكمية (كجم)
                <input
                  required
                  type="number"
                  min="0.001"
                  step="0.001"
                  className="field-input"
                  value={l.qty}
                  onChange={(e) => update(i, { qty: e.target.value })}
                />
              </label>
              <label>
                سعر الكيلو
                <input
                  required
                  type="number"
                  min="0"
                  step="any"
                  className="field-input"
                  value={l.price}
                  onChange={(e) => update(i, { price: e.target.value })}
                />
              </label>
              <button
                type="button"
                disabled={lines.length === 1}
                className={btn}
                onClick={() => setLines((prev) => prev.filter((_, j) => i !== j))}
              >
                <Trash2 className="w-3 h-3" /> حذف البند
              </button>
            </div>
          ))}
          <button type="button" className={btn} onClick={() => setLines((prev) => [...prev, empty()])}>
            + إضافة بند
          </button>
        </fieldset>
        <div className="flex items-center justify-between">
          <span title="المجموع التقديري = مجموع (كمية × سعر) لكل البنود + الضريبة">
            إجمالي تقديري شامل الضريبة:{" "}
            {fmtMoney(
              lines.reduce((s, l) => s + Number(l.qty) * Number(l.price), 0) * (1 + Number(tax) / 100),
            )}
          </span>
          <button type="submit" className="hmi-btn hmi-btn-start" disabled={busy} title="يحفظ المستند — الأمر يبقى مسودة حتى تعتمده">
            إصدار المستند
          </button>
        </div>
      </form>
    </div>
  );
}
