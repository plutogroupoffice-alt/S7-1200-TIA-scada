import React, { useEffect, useMemo, useState } from "react";
import { Boxes, Wrench, FileText, Check, ArrowDownUp, Printer } from "lucide-react";
import { showInAppDocument } from "../../inAppDocs";
import { apiGet, apiPost } from "../../api";
import { numLocale } from "../../format";
import { ColumnDef, FieldDef, FilterDef, Workbench } from "../workbench/Workbench";

/**
 * «قطع الغيار ومستلزمات الإنتاج» (2.10.0) — **جدول واحد وفورم واحد**.
 *
 * الشكاير والخيوط ومواد التعبئة ليست جداول منفصلة: هي **فئات** في نفس الجدول، والفلتر
 * (الفئة/القسم) هو ما يفصلها. بدل خمس شاشات متشابهة، شاشة واحدة وفلتر واحد.
 */

const fmt = (v: unknown, digits = 2) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString(numLocale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });

interface Part {
  id: number;
  code: string;
  name_ar: string;
  category_code: string;
  category_name_ar: string;
  section: string;
  unit: string;
  qty: number;
  min_qty: number;
  unit_price: number;
  value: number;
  location: string;
  notes: string;
  low: boolean;
}

export const SparesHubView: React.FC<{ hasPerm?: (c: string) => boolean }> = ({ hasPerm }) => {
  const [parts, setParts] = useState<Part[]>([]),
    [history, setHistory] = useState<Part | null>(null);
  const [cats, setCats] = useState<Array<{ code: string; name_ar: string; section: string }>>([]);

  useEffect(() => {
    apiGet<any>("/api/spare-categories")
      .then((r) => setCats(Array.isArray(r) ? r : []))
      .catch(() => setCats([]));
  }, []);

  const filters: FilterDef[] = useMemo(
    () => [
      { key: "q", label: "بحث (اسم / كود)", kind: "text", serverParam: "q", width: "w-[180px]" },
      {
        key: "category",
        label: "الفئة (شكاير · خيوط · مستلزمات · قطع غيار)",
        kind: "select",
        serverParam: "category",
        width: "w-[230px]",
        options: cats.map((c) => ({ value: c.code, label: `${c.name_ar} — ${c.section}` })),
      },
      { key: "low_only", label: "تحت الحد فقط", kind: "checkbox", serverParam: "low_only" },
    ],
    [cats],
  );

  const columns: ColumnDef<Part>[] = [
    {
      key: "code",
      label: "الكود",
      mono: true,
      render: (p) => <span className="text-amber-400">{p.code}</span>,
    },
    { key: "name_ar", label: "الصنف", className: "font-bold" },
    { key: "category_name_ar", label: "الفئة" },
    { key: "section", label: "القسم" },
    { key: "unit", label: "الوحدة" },
    {
      key: "qty",
      label: "الرصيد",
      mono: true,
      render: (p) => (
        <span className={p.low ? "text-rose-300 font-bold" : "text-emerald-300"}>{fmt(p.qty, 3)}</span>
      ),
    },
    { key: "min_qty", label: "الحد", numeric: true, mono: true, render: (p) => fmt(p.min_qty, 3) },
    { key: "unit_price", label: "السعر", numeric: true, mono: true, render: (p) => fmt(p.unit_price) },
    { key: "value", label: "القيمة", numeric: true, mono: true, render: (p) => fmt(p.value) },
    { key: "location", label: "الموقع" },
  ];

  const fields: FieldDef[] = [
    { key: "name_ar", label: "اسم الصنف", kind: "text", required: true, span: 2 },
    {
      key: "category_code",
      label: "الفئة",
      kind: "select",
      required: true,
      options: cats.map((c) => ({ value: c.code, label: `${c.name_ar} (${c.section})` })),
    },
    { key: "unit", label: "الوحدة", kind: "text", placeholder: "قطعة / كيس / بكرة" },
    { key: "min_qty", label: "حد الطلب", kind: "number" },
    { key: "unit_price", label: "سعر الوحدة", kind: "number" },
    { key: "location", label: "موقع التخزين", kind: "text", span: 2 },
    { key: "notes", label: "ملاحظات", kind: "textarea", span: 3 },
  ];

  const cardFields = fields.map((f) => ({
    ...f,
    visible: (v: Record<string, string>, editing: boolean) =>
      editing || !v.move || ["notes", "unit_price"].includes(f.key),
  }));
  const moveFields: FieldDef[] = [
    {
      key: "move",
      label: "حركة المخزون (اتركها فارغة لبطاقة صنف)",
      kind: "select",
      options: [
        { value: "RECEIPT", label: "وارد" },
        { value: "ISSUE", label: "صرف" },
        { value: "ADJUST", label: "جرد فعلي" },
        { value: "RETURN", label: "مرتجع" },
      ],
      visible: (_, e) => !e,
    },
    {
      key: "part_id",
      label: "الصنف للحركة",
      kind: "select",
      required: true,
      options: parts.map((p) => ({ value: String(p.id), label: `${p.code} · ${p.name_ar}` })),
      visible: (v, e) => !e && !!v.move,
    },
    { key: "qty", label: "كمية الحركة", kind: "number", required: true, visible: (v, e) => !e && !!v.move },
    { key: "reference", label: "مرجع الحركة", kind: "text", visible: (v, e) => !e && !!v.move },
  ];
  if (history)
    return (
      <Workbench
        title={`حركة ${history.name_ar}`}
        pageSize={500}
        endpoint={`/api/spare-parts/${history.id}/movements`}
        tools={
          <button className="hmi-btn hmi-btn-neutral" onClick={() => setHistory(null)}>
            رجوع للأصناف
          </button>
        }
        columns={[
          { key: "created_at", label: "التاريخ" },
          { key: "txn_type", label: "الحركة" },
          { key: "qty_change", label: "الكمية", numeric: true },
          { key: "balance_after", label: "الرصيد بعدها", numeric: true },
          { key: "reference_type", label: "المرجع" },
          { key: "notes", label: "ملاحظات" },
        ]}
      />
    );
  const total = (rows: Part[]) => (
    <>
      <span className="text-slate-400">مجاميع ما تراه:</span>
      <span>
        أصناف <b className="font-mono">{rows.length}</b>
      </span>
      <span>
        قيمة المخزون{" "}
        <b className="font-mono text-sky-300">{fmt(rows.reduce((s, r) => s + (Number(r.value) || 0), 0))}</b>
      </span>
      <span>
        تحت الحد <b className="font-mono text-rose-300">{rows.filter((r) => r.low).length}</b>
      </span>
    </>
  );

  return (
    <Workbench<Part>
      title="قطع الغيار ومستلزمات الإنتاج"
      subtitle="جدول واحد لكل الأصناف — والفئة تفصل الشكاير والخيوط وقطع الغيار"
      endpoint="/api/spare-parts"
      columns={columns}
      filters={filters}
      fields={[...moveFields, ...cardFields]}
      onLoaded={setParts}
      createEndpoint={(v) =>
        v.move
          ? `/api/spare-parts/${Number(v.part_id)}/stock?txn_type=${encodeURIComponent(v.move)}`
          : "/api/spare-parts"
      }
      deleteEndpoint={hasPerm?.("user.manage") ? (p) => `/api/spare-parts/${p.id}` : undefined}
      rowActions={[
        {
          key: "move",
          label: "تسجيل حركة",
          icon: ArrowDownUp,
          onClick: (p, a) => a.create({ move: "RECEIPT", part_id: String(p.id) }),
        },
        { key: "history", label: "كشف حركة", icon: FileText, onClick: (p) => setHistory(p) },
      ]}
      beforeCreate={async (v, fromFile) => {
        if (fromFile && v.move && v.move !== "RECEIPT")
          throw new Error("الاستيراد للبطاقات والوارد الافتتاحي فقط");
      }}
      updateEndpoint={(p) => `/api/spare-parts/${p.id}`}
      canWrite={!!hasPerm?.("spare.parts")}
      importable
      toPayload={(v, edit) =>
        !edit && v.move
          ? {
              qty: Number(v.qty),
              unit_price: v.unit_price ? Number(v.unit_price) : null,
              notes: v.notes,
              reference: v.reference,
            }
          : {
              name_ar: v.name_ar,
              category_code: v.category_code,
              unit: v.unit || "قطعة",
              min_qty: v.min_qty === "" ? 0 : Number(v.min_qty),
              unit_price: v.unit_price === "" ? 0 : Number(v.unit_price),
              location: v.location || null,
              notes: v.notes || null,
            }
      }
      toForm={(p) => ({
        name_ar: p.name_ar,
        category_code: p.category_code,
        unit: p.unit,
        min_qty: String(p.min_qty ?? ""),
        unit_price: String(p.unit_price ?? ""),
        location: p.location || "",
        notes: p.notes || "",
      })}
      totalLine={total}
      emptyHint="لا أصناف بهذه الفلاتر"
    />
  );
};

// ------------------------------------------------------------------------- //
interface MaintRecord {
  id: number;
  record_number: string;
  equipment_code: string | null;
  equipment_name_ar: string | null;
  record_type: string;
  technician_name: string | null;
  external_company: string | null;
  work_description: string | null;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  parts_count: number;
}

const TYPE_AR: Record<string, string> = { PREVENTIVE: "وقائية", CORRECTIVE: "علاجية", EXTERNAL: "خارجية" };
const STATUS_AR: Record<string, string> = { OPEN: "مفتوحة", IN_PROGRESS: "جارية", CLOSED: "مغلقة" };

export const MaintenanceHubView: React.FC<{ hasPerm?: (c: string) => boolean }> = ({ hasPerm }) => {
  const [records, setRecords] = useState<MaintRecord[]>([]),
    [parts, setParts] = useState<Part[]>([]);
  const [equipment, setEquipment] = useState<Array<{ id: number; code: string; name_ar: string }>>([]);

  useEffect(() => {
    apiGet<Part[]>("/api/spare-parts")
      .then(setParts)
      .catch(() => setParts([]));
    apiGet<any>("/api/equipment")
      .then((r) => setEquipment(Array.isArray(r) ? r : []))
      .catch(() => setEquipment([]));
  }, []);

  const filters: FilterDef[] = useMemo(
    () => [
      {
        key: "equipment_id",
        label: "المعدة",
        kind: "select",
        serverParam: "equipment_id",
        width: "w-[210px]",
        options: equipment.map((e) => ({ value: String(e.id), label: `${e.code} — ${e.name_ar}` })),
      },
      {
        key: "record_type",
        label: "نوع الصيانة",
        kind: "select",
        options: Object.entries(TYPE_AR).map(([value, label]) => ({ value, label })),
      },
      {
        key: "status",
        label: "الحالة",
        kind: "select",
        options: Object.entries(STATUS_AR).map(([value, label]) => ({ value, label })),
      },
      { key: "q", label: "بحث (رقم / فني / وصف)", kind: "text", width: "w-[190px]" },
    ],
    [equipment],
  );

  const clientFilter = (r: MaintRecord, v: Record<string, string>) => {
    if ((v.status && v.status !== r.status) || (v.record_type && v.record_type !== r.record_type))
      return false;
    const q = (v.q || "").trim().toLowerCase();
    if (!q) return true;
    return `${r.record_number} ${r.technician_name || ""} ${r.work_description || ""} ${r.equipment_code || ""}`
      .toLowerCase()
      .includes(q);
  };

  const columns: ColumnDef<MaintRecord>[] = [
    {
      key: "record_number",
      label: "رقم السجل",
      mono: true,
      render: (r) => <span className="text-amber-400">{r.record_number}</span>,
    },
    { key: "equipment_code", label: "المعدة", mono: true },
    { key: "equipment_name_ar", label: "اسم المعدة" },
    {
      key: "record_type",
      label: "النوع",
      render: (r) => <span className="ui-chip text-[10px]">{TYPE_AR[r.record_type] || r.record_type}</span>,
    },
    { key: "technician_name", label: "الفني" },
    { key: "external_company", label: "الشركة الخارجية" },
    { key: "work_description", label: "وصف العمل" },
    { key: "parts_count", label: "قطع", numeric: true, mono: true },
    {
      key: "status",
      label: "الحالة",
      render: (r) => <span className="text-[10.5px]">{STATUS_AR[r.status] || r.status}</span>,
    },
    { key: "started_at", label: "البداية", mono: true },
    { key: "finished_at", label: "النهاية", mono: true },
  ];

  const fields: FieldDef[] = [
    {
      key: "equipment_id",
      label: "المعدة",
      kind: "select",
      options: equipment.map((e) => ({ value: String(e.id), label: `${e.code} — ${e.name_ar}` })),
    },
    {
      key: "record_type",
      label: "نوع الصيانة",
      kind: "select",
      options: Object.entries(TYPE_AR).map(([value, label]) => ({ value, label: String(label) })),
    },
    { key: "technician_name", label: "الفني", kind: "text" },
    { key: "external_company", label: "شركة خارجية", kind: "text" },
    { key: "work_description", label: "وصف العمل", kind: "textarea", span: 3 },
  ];

  const recordFields = fields.map((f) => ({
    ...f,
    visible: (v: Record<string, string>, edit: boolean) => !v.attach && !(edit && f.key === "equipment_id"),
  }));
  const attach: FieldDef[] = [
    {
      key: "attach",
      label: "إضافة قطعة لسجل قائم",
      kind: "select",
      options: records
        .filter((r) => r.status !== "CLOSED")
        .map((r) => ({ value: String(r.id), label: r.record_number })),
      visible: (_, e) => !e,
    },
    {
      key: "source",
      label: "المصدر",
      kind: "select",
      defaultValue: "STOCK",
      options: [
        { value: "STOCK", label: "من المخزن" },
        { value: "EXTERNAL", label: "قطعة خارجية" },
      ],
      visible: (v) => !!v.attach,
    },
    {
      key: "part_id",
      label: "قطعة الغيار",
      kind: "select",
      required: true,
      options: parts.map((p) => ({ value: String(p.id), label: `${p.code} · ${p.name_ar}` })),
      visible: (v) => !!v.attach && v.source !== "EXTERNAL",
    },
    {
      key: "part_name",
      label: "اسم القطعة الخارجية",
      kind: "text",
      required: true,
      visible: (v) => !!v.attach && v.source === "EXTERNAL",
    },
    { key: "qty", label: "الكمية", kind: "number", required: true, visible: (v) => !!v.attach },
    { key: "unit_price", label: "سعر الوحدة", kind: "number", visible: (v) => !!v.attach },
    { key: "notes", label: "ملاحظات القطعة", kind: "text", visible: (v) => !!v.attach },
  ];
  return (
    <Workbench<MaintRecord>
      title="الصيانة"
      subtitle="جدول واحد لكل سجلات الصيانة — والفلاتر تختار المعدة والنوع والفني"
      endpoint="/api/maintenance-records"
      pageSize={300}
      columns={columns}
      filters={filters}
      clientFilter={clientFilter}
      fields={[...attach, ...recordFields]}
      onLoaded={setRecords}
      createEndpoint={(v) =>
        v.attach ? `/api/maintenance-records/${Number(v.attach)}/parts` : "/api/maintenance-records"
      }
      deleteEndpoint={hasPerm?.("user.manage") ? (r) => `/api/maintenance-records/${r.id}` : undefined}
      rowActions={[
        {
          key: "attach",
          icon: Wrench,
          label: "قطعة مستخدمة",
          visible: (r) => r.status !== "CLOSED",
          onClick: (r, a) => a.create({ attach: String(r.id) }),
        },
        {
          key: "print",
          icon: Printer,
          label: "سجل الصيانة وقطعه",
          onClick: (r) =>
            showInAppDocument({ title: r.record_number, url: `/api/documents/maintenance-record/${r.id}` }),
        },
        {
          key: "close",
          icon: Check,
          label: "إغلاق السجل",
          visible: (r) => r.status !== "CLOSED",
          onClick: async (r, a) => {
            if (!confirm(`إغلاق ${r.record_number}؟`)) return;
            try {
              await apiPost(`/api/maintenance-records/${r.id}/close`, {});
              await a.reload();
            } catch (e: any) {
              window.alert(e.message);
            }
          },
        },
      ]}
      updateEndpoint={(r) => `/api/maintenance-records/${r.id}`}
      canWrite={!!hasPerm?.("spare.parts")}
      toPayload={(v, edit) =>
        !edit && v.attach
          ? {
              source: v.source,
              part_id: Number(v.part_id) || null,
              part_name: v.part_name,
              qty: Number(v.qty),
              unit_price: Number(v.unit_price) || 0,
              notes: v.notes,
            }
          : {
              equipment_id: v.equipment_id ? Number(v.equipment_id) : null,
              record_type: v.record_type || "CORRECTIVE",
              technician_name: v.technician_name || null,
              external_company: v.external_company || null,
              work_description: v.work_description || null,
            }
      }
      toForm={(r) => ({
        equipment_id: "",
        record_type: r.record_type,
        technician_name: r.technician_name || "",
        external_company: r.external_company || "",
        work_description: r.work_description || "",
      })}
      emptyHint="لا سجلات صيانة بهذه الفلاتر"
    />
  );
};
