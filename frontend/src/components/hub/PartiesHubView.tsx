import React, { useEffect, useState } from "react";
import { FileSearch, FileText, Printer } from "lucide-react";
import { statementHtml } from "../../partyStatement";
import { apiGet, getAuthToken } from "../../api";
import { fmtMoney, fmtNum } from "../../format";
import { showInAppDocument } from "../../inAppDocs";
import { FieldDef, Workbench } from "../workbench/Workbench";
import { HelpButton } from "../TodayView";
import { TableTotalsRow } from "../TableTotals";

type Kind = "customer" | "supplier";
interface Party {
  id: number;
  party_key: string;
  kind: Kind;
  code: string;
  name: string;
  outstanding: number;
  phone?: string;
  address?: string;
  contact_person?: string;
  tax_info?: string;
  notes?: string;
  customer_type?: string;
  account_status: string;
  credit_limit?: number;
  payment_terms_days?: number;
  last_document?: string;
}
const kinds = [
  { value: "customer", label: "عميل" },
  { value: "supplier", label: "مورد" },
];
const types = [
  { value: "RETAIL", label: "قطاعي" },
  { value: "WHOLESALE", label: "جملة" },
  { value: "TOLL", label: "تصنيع لدى الغير" },
  { value: "BOTH", label: "جملة وتصنيع" },
];
const statuses = [
  { value: "ACTIVE", label: "نشط" },
  { value: "ON_HOLD", label: "موقوف مؤقتاً" },
  { value: "CLOSED", label: "مغلق" },
];
const nameOf = (list: typeof kinds, value?: string) =>
  list.find((o) => o.value === value)?.label || value || "—";
const entity = (kind: string) => (kind === "supplier" ? "/api/suppliers" : "/api/customers");
const isCustomer = (v: Record<string, string>) => v.kind === "customer";
const fields: FieldDef[] = [
  {
    key: "kind",
    label: "نوع الطرف",
    kind: "select",
    options: kinds,
    defaultValue: "customer",
    required: true,
    visible: (_, edit) => !edit,
  },
  { key: "name", label: "اسم الطرف", kind: "text", required: true, span: 2 },
  { key: "phone", label: "الهاتف", kind: "text" },
  { key: "contact_person", label: "مسؤول التواصل", kind: "text" },
  { key: "address", label: "العنوان", kind: "text", span: 2 },
  { key: "tax_info", label: "الملف الضريبي", kind: "text" },
  {
    key: "customer_type",
    label: "نوع التعامل",
    kind: "select",
    options: types,
    defaultValue: "RETAIL",
    visible: isCustomer,
    hint: "قطاعي: بيع تجزئة · جملة: بيع بكميات · تصنيع لدى الغير: خامات وأمانات · جملة وتصنيع: الاثنان",
  },
  {
    key: "account_status",
    label: "حالة الحساب",
    kind: "select",
    options: statuses,
    defaultValue: "ACTIVE",
    visible: isCustomer,
    hint: "نشط: يعمل طبيعياً · موقوف مؤقتاً: لا فواتير جديدة · مغلق: حساب منتهي",
  },
  {
    key: "credit_limit",
    label: "الحد الائتماني",
    kind: "number",
    visible: isCustomer,
    hint: "أقصى رصيد مستحق مسموح للعميل قبل إيقاف البيع الآجل",
  },
  {
    key: "payment_terms_days",
    label: "مدة السداد (يوم)",
    kind: "number",
    visible: isCustomer,
    hint: "عدد الأيام المتاحة للعميل لسداد الفاتورة قبل اعتبارها متأخرة",
  },
  { key: "notes", label: "ملاحظات", kind: "textarea", span: 3 },
];
interface Withdrawal {
  row_key: string;
  customer_id: number;
  customer_name: string;
  material_id: number | null;
  material_name: string;
  material_code: string;
  plant_kg: number;
  customer_kg: number;
  unknown_kg: number;
  total_kg: number;
  batches: number;
}
const deliveryOptions = [
  { value: "IN_STOCK", label: "في المخزن" },
  { value: "PARTIAL", label: "تسليم جزئي" },
  { value: "DELIVERED", label: "مسلم" },
];


type PartyView = "directory" | "withdrawals" | "balances" | "rates" | "recon";

export const PartiesHubView: React.FC<{
  hasPerm?: (code: string) => boolean;
  openStatement: (p: { id: number; kind: Kind; name: string }) => void;
  initialView?: "directory" | "withdrawals";
}> = ({ hasPerm, openStatement, initialView = "directory" }) => {
  const [view, setView] = useState<PartyView>(initialView === "withdrawals" ? "withdrawals" : "directory"),
    [parties, setParties] = useState<Party[]>([]);
  const withdrawals = view === "withdrawals";
  const canPartyRead = ["party.view", "customer.manage", "sales.manage", "toll.invoice", "report.financial"].some((p) =>
    hasPerm?.(p),
  );
  const canToll = !!hasPerm?.("toll.view") || !!hasPerm?.("toll.manage");
  const [materials, setMaterials] = useState<{ id: number; code: string; name: string }[]>([]),
    [lookupError, setLookupError] = useState("");
  useEffect(() => {
    // قائمة الخامات تُجلب عند أي عرض يحتاج فلتر خامة أو ملكية
    if (view === "directory") return;
    let active = true;
    setLookupError("");
    apiGet<typeof materials>("/api/materials")
      .then((r) => active && setMaterials(r))
      .catch((e) => active && setLookupError(e.message));
    return () => {
      active = false;
    };
  }, [view]);
  useEffect(() => {
    // فلاتر «العميل» في التبويبات الفرعية تحتاج دليل الأطراف حتى دون فتح تبويب الدليل
    if (view === "directory" || parties.length) return;
    let active = true;
    apiGet<Party[]>("/api/parties/directory")
      .then((r) => active && setParties(r))
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [view, parties.length]);
  const [detail, setDetail] = useState<Withdrawal | null>(null),
    [account, setAccount] = useState<MaterialAccountKey | null>(null),
    [savedFilters, setSavedFilters] = useState<Record<string, string>>({});
  useEffect(() => {
    setView(initialView === "withdrawals" ? "withdrawals" : "directory");
    setDetail(null);
    setAccount(null);
  }, [initialView]);
  const print = async (p: Party) => {
    try {
      showInAppDocument({ title: `كشف حساب — ${p.name}`, html: await statementHtml(p.kind, p.id) });
    } catch (e: any) {
      setLookupError(e.message);
    }
  };
  if (account) return <MaterialAccount row={account} initial={savedFilters} back={() => setAccount(null)} />;
  if (detail) return <ConsumptionDetail row={detail} initial={savedFilters} back={() => setDetail(null)}
    openAccount={detail.material_id != null && (!!hasPerm?.("toll.view") || !!hasPerm?.("toll.manage"))
      ? () => setAccount(detail as MaterialAccountKey) : undefined} />;
  return (
    <div className="space-y-2" dir="rtl">
      {lookupError && <p role="alert">{lookupError}</p>}
      {canPartyRead && (
        <div className="scada-panel p-2 text-xs">
          <div className="ui-tabs">
            <button type="button" className={`ui-tab ${view === "directory" ? "ui-tab-active" : ""}`} onClick={() => setView("directory")}>
              دليل العملاء والموردين
            </button>
            <button type="button" className={`ui-tab ${view === "withdrawals" ? "ui-tab-active" : ""}`} onClick={() => setView("withdrawals")}>
              استهلاك خامات العملاء (الأمانات)
            </button>
            <button type="button" className={`ui-tab ${view === "rates" ? "ui-tab-active" : ""}`} onClick={() => setView("rates")}>
              معدلات الاستهلاك (يومي/أسبوعي/شهري)
            </button>
            {canToll && (
              <>
                <button type="button" className={`ui-tab ${view === "balances" ? "ui-tab-active" : ""}`} onClick={() => setView("balances")}>
                  أرصدة العملاء الموحّدة
                </button>
                <button type="button" className={`ui-tab ${view === "recon" ? "ui-tab-active" : ""}`} onClick={() => setView("recon")}>
                  تسوية ما بعد التصنيع
                </button>
              </>
            )}
            {/* زر إرشاد للمحاسب المبتدئ: يشرح التبويبات وكيفية استخدامهما */}
            <HelpButton
              className="ms-auto"
              text="دليل العملاء والموردين: أنشئ بطاقة لكل عميل أو مورد، ثم راقب «الرصيد المستحق» واطبع كشف الحساب من زر الصف. استهلاك خامات العملاء (الأمانات): يعرض الخامات التي سحبها العميل للتصنيع — عمود «أمانة العميل» هو ما يملكه العميل من خامته، و«المصنع» خامات المصنع المستهلكة. معدلات الاستهلاك: تجميع يومي/أسبوعي/شهري لكل عميل وخامة مع الفرق بين المخطط والفعلي. أرصدة العملاء الموحّدة: سطر واحد لكل عميل تصنيع يجمع أجور التصنيع وخامات المصنع المغطاة وأمانات الخامات والمنتج التام المتبقي وإجمالي المستحق. تسوية ما بعد التصنيع: مطابقة المتوقع بالتركيبة مقابل المستهلك فعلياً لكل أمر تصنيع وباتشة."
            />
          </div>
        </div>
      )}
      {view === "rates" && canPartyRead && (
        <ConsumptionRatesView
          parties={parties.filter((p) => p.kind === "customer")}
          materials={materials}
        />
      )}
      {view === "balances" && canToll && (
        <CustomerBalancesView
          parties={parties.filter((p) => p.kind === "customer")}
          openStatement={openStatement}
        />
      )}
      {view === "recon" && canToll && (
        <ReconciliationView
          parties={parties.filter((p) => p.kind === "customer")}
        />
      )}
      {withdrawals ? (
        <>
          <p className="scada-panel p-2 text-xs">يعرض هذا السجل كميات الخامات المستخدمة لكل عميل، ويفصل بين خامات المصنع وخامات العميل (الأمانة). استخدم الفلاتر لتحديد العميل أو الخامة أو الفترة، وافتح تفاصيل الباتش عند الحاجة.</p>
          <Workbench<Withdrawal>
            key="issues"
            initialFilters={savedFilters}
            title="استهلاك خامات العملاء (الأمانات)"
            endpoint="/api/parties/customers/material-consumption"
            idKey="row_key"
            filters={[
              { key: "customer_id", label: "العميل", kind: "select", serverParam: "customer_id", options: parties.filter((p) => p.kind === "customer").map((p) => ({ value: String(p.id), label: p.name })) },
              { key: "material_id", label: "الخامة", kind: "select", serverParam: "material_id", options: materials.map((m) => ({ value: String(m.id), label: `${m.code} · ${m.name}` })) },
              { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
              { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
              { key: "delivery_status", label: "حالة تسليم المنتج", kind: "select", serverParam: "delivery_status", options: deliveryOptions },
            ]}
            columns={[
              { key: "customer_name", label: "العميل" },
              { key: "material_code", label: "كود الخامة" },
              { key: "material_name", label: "الخامة" },
              { key: "plant_kg", label: "المصنع (كجم)", numeric: true, render: (r) => <span title="خامة مملوكة للمصنع استُهلكت في إنتاج العميل">{fmtNum(r.plant_kg, 3)}</span> },
              { key: "customer_kg", label: "أمانة العميل (كجم)", numeric: true, render: (r) => <span title="خامة يملكها العميل (أمانة) استُهلكت في تصنيعه — تُحاسَب عليها أو تُسوَّى لاحقاً">{fmtNum(r.customer_kg, 3)}</span> },
              { key: "unknown_kg", label: "ملكية غير محددة (كجم)", numeric: true, render: (r) => <span title="كمية استُهلكت بدون تحديد هل هي من خامة المصنع أم أمانة العميل — تحتاج مراجعة">{fmtNum(r.unknown_kg, 3)}</span> },
              { key: "total_kg", label: "الإجمالي (كجم)", numeric: true, render: (r) => fmtNum(r.total_kg, 3) },
              { key: "batches", label: "باتشات مسجلة", numeric: true },
            ]}
            rowActions={[
              { key: "details", label: "تفاصيل الباتشات والملكية", icon: FileSearch, onClick: (r, a) => { setSavedFilters(a.filters); setDetail(r); } },
              { key: "statement", label: "كشف حساب العميل", icon: FileText, onClick: (r) => openStatement({ id: r.customer_id, kind: "customer", name: r.customer_name }) },
            ]}
            totalLine={(rows) => `الإجمالي — المصنع: ${fmtNum(rows.reduce((s, r) => s + r.plant_kg, 0), 3)} كجم | أمانة العميل: ${fmtNum(rows.reduce((s, r) => s + r.customer_kg, 0), 3)} كجم | غير محدد: ${fmtNum(rows.reduce((s, r) => s + r.unknown_kg, 0), 3)} كجم`}
            emptyHint="لا يوجد استهلاك مسجل مطابق للفلاتر؛ غياب السجل لا يعني عدم وجود إنتاج"
          />
        </>
      ) : view === "directory" ? (
        <Workbench<Party>
          key="parties"
          title="العملاء والموردون"
          endpoint="/api/parties/directory"
          countLabel={(v) => (v.kind === "supplier" ? "عدد الموردين" : "عدد العملاء")}
          idKey="party_key"
          onLoaded={setParties}
          filters={[
            { key: "kind", label: "نوع الطرف", kind: "select", options: kinds },
            { key: "q", label: "اسم / كود / هاتف", kind: "text" },
            { key: "customer_type", label: "نوع التعامل", kind: "select", options: types },
            { key: "status", label: "حالة الحساب", kind: "select", options: statuses },
            { key: "debt", label: "له مستحقات فقط", kind: "checkbox" },
          ]}
          clientFilter={(p, v) =>
            (!v.q ||
              `${p.name} ${p.code} ${p.phone || ""}`.toLowerCase().includes(v.q.trim().toLowerCase())) &&
            (!v.kind || p.kind === v.kind) &&
            (!v.customer_type || p.customer_type === v.customer_type) &&
            (!v.status || p.account_status === v.status) &&
            (v.debt !== "true" || p.outstanding > 0)
          }
          totalLine={(rows) => {
            const customers = rows.filter((p) => p.kind === "customer").reduce((sum, p) => sum + Number(p.outstanding || 0), 0);
            const suppliers = rows.filter((p) => p.kind === "supplier").reduce((sum, p) => sum + Number(p.outstanding || 0), 0);
            return `إجمالي الأرصدة للنتائج المفلترة: ${fmtMoney(customers + suppliers)} | العملاء: ${fmtMoney(customers)} | الموردون: ${fmtMoney(suppliers)}`;
          }}
          columns={[
            { key: "code", label: "الكود", mono: true },
            { key: "name", label: "الاسم" },
            {
              key: "kind",
              label: "نوع الطرف",
              render: (p) => nameOf(kinds, p.kind),
              sheetValue: (p) => nameOf(kinds, p.kind),
            },
            {
              key: "customer_type",
              label: "نوع التعامل",
              render: (p) => nameOf(types, p.customer_type),
              sheetValue: (p) => nameOf(types, p.customer_type),
            },
            { key: "phone", label: "الهاتف" },
            {
              key: "outstanding",
              label: "الرصيد المستحق",
              numeric: true,
              // عمود مالي: تلميح يشرح للمحاسب المبتدئ ماذا يعني الرصيد
              render: (p) => (
                <span title="المبلغ المستحق على العميل (دين له) أو للمورد (دين علينا) حتى تاريخه">
                  {fmtMoney(p.outstanding)}
                </span>
              ),
            },
            {
              key: "account_status",
              label: "الحالة",
              render: (p) => nameOf(statuses, p.account_status),
              sheetValue: (p) => nameOf(statuses, p.account_status),
            },
            { key: "last_document", label: "آخر مستند" },
            { key: "address", label: "العنوان" },
          ]}
          fields={fields}
          createEndpoint={(v) => entity(v.kind)}
          updateEndpoint={(p) => `${entity(p.kind)}/${p.id}`}
          deleteEndpoint={(p) => `${entity(p.kind)}/${p.id}`}
          canWrite={!!hasPerm?.("customer.manage")}
          importable
          beforeCreate={async (v, fromFile) => {
            const q = new URLSearchParams({
              kind: v.kind,
              name: v.name.trim(),
              phone: v.phone || "",
              tax_info: v.tax_info || "",
            });
            const matches = await apiGet<{ code: string; name: string; reasons_ar: string }[]>(
              `/api/parties/duplicates?${q}`,
            );
            if (!matches.length) return;
            const reason = matches.map((m) => `${m.code} · ${m.name} (${m.reasons_ar})`).join("، ");
            if (fromFile || !window.confirm(`طرف مشابه: ${reason}. هل تؤكد إنشاء بطاقة مستقلة؟`))
              throw new Error(`لم تُنشأ البطاقة. طرف مشابه: ${reason}`);
            v.force_duplicate = "true";
          }}
          toForm={(p) => Object.fromEntries(Object.entries(p).map(([k, v]) => [k, String(v ?? "")]))}
          toPayload={(v) => ({
            name: v.name.trim(),
            force_duplicate: v.force_duplicate === "true",
            phone: v.phone || null,
            address: v.address || null,
            contact_person: v.contact_person || null,
            tax_info: v.tax_info || null,
            notes: v.notes || null,
            ...(isCustomer(v)
              ? {
                  account_status: v.account_status || "ACTIVE",
                  customer_type: v.customer_type || "RETAIL",
                  credit_limit: Number(v.credit_limit) || 0,
                  payment_terms_days: Number(v.payment_terms_days) || 0,
                }
              : {}),
          })}
          rowActions={[
            { key: "statement", icon: FileText, label: "كشف حساب", onClick: (p) => openStatement(p) },
            { key: "print", icon: Printer, label: "طباعة كشف الحساب", onClick: print },
          ]}
        />
      ) : null}
    </div>
  );
};

type MaterialAccountKey = Pick<
  Withdrawal,
  "customer_id" | "customer_name" | "material_name" | "material_code"
> & { material_id: number };

function ConsumptionDetail({ row, initial, back, openAccount }: {
  row: Withdrawal; initial: Record<string, string>; back: () => void; openAccount?: () => void;
}) {
  const q = new URLSearchParams({ customer_id: String(row.customer_id), detail: "true" });
  if (row.material_id != null) q.set("material_id", String(row.material_id));
  else q.set("material_code", row.material_code);
  return <Workbench<Record<string, any>>
    title={`تفاصيل الباتشات — ${row.customer_name} · ${row.material_name}`}
    endpoint={`/api/parties/customers/material-consumption?${q}`} idKey="row_key"
    initialFilters={{ date_from: initial.date_from || "", date_to: initial.date_to || "", delivery_status: initial.delivery_status || "" }}
              tools={<><button className="hmi-btn hmi-btn-neutral" onClick={back}>رجوع لاستهلاك العميل</button>
      {openAccount && <button className="hmi-btn hmi-btn-neutral" onClick={openAccount}>كشف حركات الأمانة</button>}</>}
    filters={[
      { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
      { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
      { key: "delivery_status", label: "حالة تسليم المنتج", kind: "select", serverParam: "delivery_status", options: deliveryOptions },
      { key: "source", label: "الملكية", kind: "select", options: [{value:"PLANT",label:"المصنع"},{value:"CUSTOMER",label:"أمانة العميل"},{value:"UNKNOWN",label:"غير محدد"}] },
    ]}
    clientFilter={(r, v) => !v.source || r.source === v.source}
    columns={[
      {key:"date",label:"تاريخ الإنتاج / الصرف"}, {key:"batch_ref",label:"الباتشة"},
      {key:"order_number",label:"أمر التشغيل"}, {key:"source_ar",label:"الملكية"},
      {key:"qty_kg",label:"الكمية المسجلة (كجم)",render:(r) => fmtNum(r.qty_kg,3)}, {key:"note",label:"ملاحظات"},
    ]}
    totalLine={(rows) => `إجمالي الكمية المعروضة: ${fmtNum(rows.reduce((s, r) => s + r.qty_kg, 0), 3)} كجم`}
    emptyHint="لا توجد سجلات مطابقة"
  />;
}

function MaterialAccount({
  row,
  initial,
  back,
}: {
  row: MaterialAccountKey;
  initial: Record<string, string>;
  back: () => void;
}) {
  const [data, setData] = useState<any>(null),
    [error, setError] = useState("");
  const path = `/api/toll/customers/${row.customer_id}/material-statement`,
    q = `material_id=${row.material_id}`;
  async function csv() {
    try {
      const qs = new URLSearchParams(q);
      if (data.period.from) qs.set("date_from", data.period.from);
      if (data.period.to) qs.set("date_to", data.period.to);
      const r = await fetch(`${path}.csv?${qs}`, { headers: { "X-Pluto-Token": getAuthToken() || "" } });
      if (!r.ok) throw new Error(`تعذّر تنزيل كشف الخامة (${r.status})`);
      const a = document.createElement("a"),
        url = URL.createObjectURL(await r.blob());
      a.href = url;
      a.download = `${row.material_code}.csv`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e: any) {
      setError(e.message);
    }
  }
  return (
    <>
      {error && <p role="alert">{error}</p>}
      <Workbench<Record<string, any>>
        title={`كشف ${row.customer_name} · ${row.material_name}`}
        endpoint={`${path}?${q}`}
        rowsKey="movements"
        idKey="row_key"
        onResponse={setData}
        initialFilters={{ date_from: initial.date_from || "", date_to: initial.date_to || "" }}
        tools={
          <>
            <button className="hmi-btn hmi-btn-neutral" onClick={back}>
              رجوع لاستهلاك العميل
            </button>
            <button className="hmi-btn hmi-btn-neutral" disabled={!data} onClick={csv}>
              CSV للفترة
            </button>
          </>
        }
        filters={[
          { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
          { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
          {
            key: "kind",
            label: "نوع الحركة",
            kind: "select",
            options: [
              { value: "RECEIPT", label: "توريد" },
              { value: "ISSUE", label: "صرف" },
              { value: "PLANT_SUPPLY", label: "تغطية من المصنع" },
            ],
          },
        ]}
        clientFilter={(r, v) => !v.kind || r.kind === v.kind}
        columns={[
          { key: "at", label: "التوقيت" },
          { key: "kind_ar", label: "الحركة" },
          { key: "document", label: "المستند" },
          { key: "qty_kg", label: "كجم", numeric: true },
          { key: "running_kg", label: "الرصيد بعدها", numeric: true },
          { key: "gross_weight_kg", label: "قائم", numeric: true },
          { key: "tare_weight_kg", label: "فارغ", numeric: true },
          { key: "vehicle_number", label: "السيارة" },
          { key: "driver_name", label: "السائق" },
          { key: "unit_price_per_kg", label: "سعر الكيلو", numeric: true },
          { key: "value", label: "القيمة", numeric: true },
          { key: "note", label: "ملاحظات" },
        ]}
        totalLine={() =>
          data &&
          `حصيلة الفترة: افتتاحي ${fmtNum(data.opening_kg, 3)} + وارد ${fmtNum(data.totals.received_kg, 3)} − صرف ${fmtNum(data.totals.issued_kg, 3)} = ${fmtNum(data.totals.closing_kg, 3)} كجم`
        }
      />
    </>
  );
}


// --------------------------------------------------------------------------- //
// معدلات الاستهلاك عبر الزمن — يومي / أسبوعي / شهري لكل عميل وخامة وملكية
// --------------------------------------------------------------------------- //
function ConsumptionRatesView({
  parties,
  materials,
}: {
  parties: Party[];
  materials: { id: number; code: string; name: string }[];
}) {
  return (
    <Workbench<Record<string, any>>
      title="معدلات الاستهلاك عبر الزمن"
      subtitle="يومي / أسبوعي / شهري — المخطط مقابل الفعلي مع فرق النسبة لكل عميل وخامة وملكية"
      endpoint="/api/parties/customers/consumption-timeseries"
      rowsKey="rows"
      filters={[
        {
          key: "period",
          label: "الفترة",
          kind: "select",
          serverParam: "period",
          options: [
            { value: "day", label: "يومي" },
            { value: "week", label: "أسبوعي" },
            { value: "month", label: "شهري" },
          ],
        },
        {
          key: "customer_id",
          label: "العميل",
          kind: "select",
          serverParam: "customer_id",
          options: parties.map((p) => ({ value: String(p.id), label: p.name })),
        },
        {
          key: "material_id",
          label: "الخامة",
          kind: "select",
          serverParam: "material_id",
          options: materials.map((m) => ({ value: String(m.id), label: `${m.code} · ${m.name}` })),
        },
        {
          key: "source",
          label: "الملكية",
          kind: "select",
          serverParam: "source",
          options: [
            { value: "PLANT", label: "المصنع" },
            { value: "CUSTOMER", label: "أمانة العميل" },
            { value: "UNKNOWN", label: "غير محدد" },
          ],
        },
        { key: "recipe", label: "التركيبة (جزء من الاسم)", kind: "text" },
        { key: "date_from", label: "من", kind: "date", serverParam: "date_from", primary: true },
        { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to", primary: true },
        {
          key: "delivery_status",
          label: "حالة تسليم المنتج",
          kind: "select",
          serverParam: "delivery_status",
          options: deliveryOptions,
        },
      ]}
      clientFilter={(r, v) => !v.recipe || (r.recipe_name || "").includes(v.recipe)}
      columns={[
        { key: "period", label: "الفترة", mono: true },
        { key: "customer_name", label: "العميل" },
        { key: "material_code", label: "كود الخامة" },
        { key: "material_name", label: "الخامة" },
        { key: "source_ar", label: "الملكية" },
        { key: "recipe_name", label: "التركيبة" },
        { key: "entries", label: "حركات", numeric: true },
        { key: "batches", label: "باتشات", numeric: true },
        { key: "planned_kg", label: "المخطط (كجم)", numeric: true, render: (r) => fmtNum(r.planned_kg, 3) },
        { key: "qty_kg", label: "الفعلي (كجم)", numeric: true, render: (r) => fmtNum(r.qty_kg, 3) },
        {
          key: "diff_kg",
          label: "الفرق (كجم)",
          render: (r) => (
            <span className={r.diff_kg > 0 ? "text-amber-400" : r.diff_kg < 0 ? "text-emerald-400" : ""}>
              {fmtNum(r.diff_kg, 3)}
            </span>
          ),
        },
        { key: "diff_pct", label: "الفرق %", noTotal: true },
      ]}
      totalLine={(rows) =>
        `الإجمالي المعروض — مخطط: ${fmtNum(rows.reduce((s, r) => s + r.planned_kg, 0), 3)} كجم | فعلي: ${fmtNum(
          rows.reduce((s, r) => s + r.qty_kg, 0),
          3,
        )} كجم | فرق: ${fmtNum(rows.reduce((s, r) => s + r.diff_kg, 0), 3)} كجم`
      }
      emptyHint="لا استهلاك مطابق للفلاتر في هذه الفترة"
    />
  );
}

// --------------------------------------------------------------------------- //
// أرصدة العملاء الموحّدة — سطر واحد لكل عميل تصنيع (المرحلة 7)
// --------------------------------------------------------------------------- //
function CustomerBalancesView({
  parties,
  openStatement,
}: {
  parties: Party[];
  openStatement: (p: { id: number; kind: Kind; name: string }) => void;
}) {
  return (
    <Workbench<Record<string, any>>
      title="أرصدة العملاء الموحّدة — تصنيع لدى الغير"
      subtitle="أجور التصنيع + خامات المصنع المغطاة + أرصدة أمانة الخامات + المنتج التام المتبقي + إجمالي المستحق"
      endpoint="/api/toll/customer-balances"
      idKey="customer_id"
      filters={[
        {
          key: "customer_id",
          label: "العميل",
          kind: "select",
          serverParam: "customer_id",
          options: parties.map((p) => ({ value: String(p.id), label: p.name })),
        },
        { key: "debt", label: "له مستحقات فقط", kind: "checkbox" },
        { key: "trust", label: "له حركة أمانة فقط", kind: "checkbox" },
      ]}
      clientFilter={(r, v) =>
        (v.debt !== "true" || Number(r.total_outstanding) > 0) &&
        (v.trust !== "true" || Number(r.trust_balance_kg) !== 0 || Number(r.finished_remaining_kg) > 0)
      }
      columns={[
        { key: "customer_code", label: "الكود", mono: true },
        { key: "customer_name", label: "العميل" },
        { key: "open_orders", label: "أوامر مفتوحة", numeric: true },
        {
          key: "fees_accrued",
          label: "أجور مستحقة (إنتاج × أجر)",
          render: (r) => <span title="إجمالي أجور التصنيع عن الكميات المنتَجة">{fmtMoney(r.fees_accrued)}</span>,
        },
        {
          key: "fees_outstanding",
          label: "أجور غير مسددة",
          render: (r) => fmtMoney(r.fees_outstanding),
        },
        {
          key: "plant_supplies_kg",
          label: "خامات مغطاة من المصنع (كجم)",
          render: (r) => fmtNum(r.plant_supplies_kg, 3),
        },
        {
          key: "plant_supplies_value",
          label: "قيمة التغطية",
          render: (r) => fmtMoney(r.plant_supplies_value),
        },
        {
          key: "plant_supplies_unbilled_value",
          label: "تغطية غير مفوترة",
          render: (r) => fmtMoney(r.plant_supplies_unbilled_value),
        },
        {
          key: "trust_balance_kg",
          label: "رصيد الأمانة (كجم)",
          render: (r) => (
            <span title="موجب: خامات للعميل · سالب: خامات مستحقة عليه">
              {fmtNum(r.trust_balance_kg, 3)}
            </span>
          ),
        },
        { key: "trust_debt_kg", label: "أمانة مدينة (كجم)", numeric: true, render: (r) => fmtNum(r.trust_debt_kg, 3) },
        {
          key: "finished_remaining_kg",
          label: "منتج تام متبقٍ (كجم)",
          render: (r) => (
            <span title={`منتج ${fmtNum(r.finished_produced_kg, 3)} · سُلِّم ${fmtNum(r.finished_delivered_kg, 3)}`}>
              {fmtNum(r.finished_remaining_kg, 3)}
            </span>
          ),
        },
        {
          key: "total_outstanding",
          label: "إجمالي المستحق",
          render: (r) => <b className={Number(r.total_outstanding) > 0 ? "text-amber-400" : ""}>{fmtMoney(r.total_outstanding)}</b>,
        },
      ]}
      rowActions={[
        {
          key: "statement",
          icon: FileText,
          label: "كشف حساب العميل",
          onClick: (r) => openStatement({ id: r.customer_id, kind: "customer", name: r.customer_name }),
        },
      ]}
      totalLine={(rows) =>
        `الإجمالي — مستحق: ${fmtMoney(rows.reduce((s, r) => s + Number(r.total_outstanding || 0), 0))} | ` +
        `أجور غير مسددة: ${fmtMoney(rows.reduce((s, r) => s + Number(r.fees_outstanding || 0), 0))} | ` +
        `تغطية غير مفوترة: ${fmtMoney(rows.reduce((s, r) => s + Number(r.plant_supplies_unbilled_value || 0), 0))} | ` +
        `منتج تام متبقٍ: ${fmtNum(rows.reduce((s, r) => s + Number(r.finished_remaining_kg || 0), 0), 3)} كجم`
      }
      emptyHint="لا يوجد عملاء بتصنيع لدى الغير بعد"
    />
  );
}

// --------------------------------------------------------------------------- //
// تسوية ما بعد التصنيع — متوقع بالتركيبة مقابل المستهلك فعلياً + منتج تام
// --------------------------------------------------------------------------- //
function ReconciliationView({ parties }: { parties: Party[] }) {
  const [data, setData] = useState<any>(null);
  return (
    <div className="space-y-2">
      <Workbench<Record<string, any>>
        title="تسوية ما بعد التصنيع لدى الغير"
        subtitle="المتوقع حسب التركيبة مقابل المسحوب من الأمانة وتغطية المصنع — مع فروقات الاستهلاك والمنتج التام"
        endpoint="/api/toll/reconciliation"
        rowsKey="lines"
        idKey="row_key"
        onResponse={setData}
        filters={[
          {
            key: "customer_id",
            label: "العميل",
            kind: "select",
            serverParam: "customer_id",
            options: parties.map((p) => ({ value: String(p.id), label: p.name })),
          },
          { key: "work_order_id", label: "رقم أمر التصنيع", kind: "text", serverParam: "work_order_id" },
          { key: "date_from", label: "من", kind: "date", serverParam: "date_from" },
          { key: "date_to", label: "إلى", kind: "date", serverParam: "date_to" },
          {
            key: "scope",
            label: "النطاق",
            kind: "select",
            options: [
              { value: "TOLL", label: "أوامر التصنيع" },
              { value: "PLANT", label: "باتشات المصنع" },
            ],
          },
        ]}
        clientFilter={(r, v) => !v.scope || r.scope === v.scope}
        columns={[
          { key: "scope_ar", label: "النطاق" },
          { key: "date", label: "التاريخ" },
          { key: "order_number", label: "أمر التصنيع / الشغل", mono: true },
          { key: "customer_name", label: "العميل" },
          { key: "recipe_name", label: "التركيبة" },
          { key: "batch_ref", label: "الباتشة" },
          { key: "material_code", label: "كود الخامة" },
          { key: "material_name", label: "الخامة" },
          { key: "expected_kg", label: "متوقع (كجم)", numeric: true, render: (r) => fmtNum(r.expected_kg, 3) },
          { key: "theoretical_kg", label: "نظري (كجم)", numeric: true, render: (r) => fmtNum(r.theoretical_kg, 3) },
          { key: "actual_kg", label: "فعلي (كجم)", numeric: true, render: (r) => fmtNum(r.actual_kg, 3) },
          { key: "plant_supplied_kg", label: "تغطية مصنع (كجم)", numeric: true, render: (r) => fmtNum(r.plant_supplied_kg, 3) },
          {
            key: "diff_vs_expected_kg",
            label: "فرق عن المتوقع (كجم)",
            render: (r) => (
              <span className={r.diff_vs_expected_kg > 0 ? "text-amber-400" : r.diff_vs_expected_kg < 0 ? "text-emerald-400" : ""}>
                {fmtNum(r.diff_vs_expected_kg, 3)}
              </span>
            ),
          },
          { key: "diff_pct", label: "الفرق %", noTotal: true },
        ]}
        totalLine={() =>
          data?.summary &&
          `الإجمالي — متوقع: ${fmtNum(data.summary.expected_kg, 3)} | فعلي: ${fmtNum(data.summary.actual_kg, 3)} | ` +
          `تغطية مصنع: ${fmtNum(data.summary.plant_supplied_kg, 3)} | منتج: ${fmtNum(data.summary.produced_kg, 3)} | ` +
          `مسلم: ${fmtNum(data.summary.delivered_kg, 3)} | متبقٍ: ${fmtNum(data.summary.remaining_kg, 3)} كجم`
        }
        emptyHint="لا توجد أوامر تصنيع أو باتشات مطابقة للفلاتر"
      />
      {data?.finished_goods?.length > 0 && (
        <div className="scada-panel p-2 text-xs">
          <div className="font-extrabold mb-1">المنتج التام المملوك للعملاء (أمانة) — ${data.finished_goods.length} سجل</div>
          <table className="w-full">
            <thead>
              <tr className="text-slate-400">
                <th className="text-right py-1">أمر التصنيع</th>
                <th className="text-right">العميل</th>
                <th className="text-right">المنتج</th>
                <th className="text-right">منتج (كجم)</th>
                <th className="text-right">مسلم (كجم)</th>
                <th className="text-right">متبقٍ (كجم)</th>
              </tr>
            </thead>
            <tbody>
              {data.finished_goods.map((f: any) => (
                <tr key={f.row_key} className="border-t border-slate-700/40">
                  <td className="py-1 font-mono">{f.order_number}</td>
                  <td>{f.customer_name}</td>
                  <td>{f.product_name}</td>
                  <td>{fmtNum(f.produced_kg, 3)}</td>
                  <td>{fmtNum(f.delivered_kg, 3)}</td>
                  <td>{fmtNum(f.remaining_kg, 3)}</td>
                </tr>
              ))}
            </tbody>
            <TableTotalsRow
              rows={data.finished_goods}
              cells={[null, null, null, { sum: "produced_kg", format: (n) => fmtNum(n, 3) }, { sum: "delivered_kg", format: (n) => fmtNum(n, 3) }, { sum: "remaining_kg", format: (n) => fmtNum(n, 3) }]}
            />
          </table>
        </div>
      )}
      {data?.materials?.length > 0 && (
        <div className="scada-panel p-2 text-xs">
          <div className="font-extrabold mb-1">أرصدة أمانة الخامات للعملاء في النطاق</div>
          <table className="w-full">
            <thead>
              <tr className="text-slate-400">
                <th className="text-right py-1">العميل</th>
                <th className="text-right">الخامة</th>
                <th className="text-right">مستلم (كجم)</th>
                <th className="text-right">مصروف (كجم)</th>
                <th className="text-right">الرصيد (كجم)</th>
              </tr>
            </thead>
            <tbody>
              {data.materials.map((m: any) => (
                <tr key={m.id} className="border-t border-slate-700/40">
                  <td className="py-1">{m.customer_name}</td>
                  <td>{m.name}</td>
                  <td>{fmtNum(m.received_kg, 3)}</td>
                  <td>{fmtNum(m.issued_kg, 3)}</td>
                  <td className={m.balance_kg < 0 ? "text-amber-400" : ""}>{fmtNum(m.balance_kg, 3)}</td>
                </tr>
              ))}
            </tbody>
            <TableTotalsRow
              rows={data.materials}
              cells={[null, null, { sum: "received_kg", format: (n) => fmtNum(n, 3) }, { sum: "issued_kg", format: (n) => fmtNum(n, 3) }, { sum: "balance_kg", format: (n) => fmtNum(n, 3) }]}
            />
          </table>
        </div>
      )}
    </div>
  );
}
