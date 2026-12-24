import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, Pencil, Plus, Printer, RefreshCw, Trash2, Upload, X } from "lucide-react";
import { apiDelete, apiGet, apiPatch, apiPost, apiPut, getAuthToken } from "../../api";
import {
  available,
  choices,
  defaults,
  downloadSheet,
  importColumns,
  importValues,
  printSheet,
  readImport,
  validate,
} from "./sheet";
import type { SheetValue, Values } from "./sheet";
import { fmtNum, numLocale } from "../../format";
import {
  FilterBar,
  countActiveFilters,
  isActiveFilterValue,
  loadSavedFilters,
  saveFilters,
  useFilters,
} from "./filters";
import type { FilterDef } from "./filters";

export type { FilterDef } from "./filters";

/**
 * محرّك الشاشة الواحدة (2.10.0) — **جدول واحد + فورم واحد + فلاتر** لأي بيان.
 *
 * لماذا مكوّن واحد لكل الشاشات؟ لأن التكرار هو أصل الخطأ: كل شاشة كانت تبني جدولها
 * وفورمها وفلاترها بيدها، فتختلف السلوكيات (شاشة تعدّل، وأخرى لا؛ شاشة تصدّر، وأخرى
 * لا). هنا السلوك مكتوب **مرة واحدة**، وكل شاشة تُعرَّف بوصف بيانات فقط (أعمدة ·
 * فلاتر · حقول). أي تحسين (تصدير، فلاتر، تعديل) يسري على كل الشاشات فوراً.
 *
 * حدود مقصودة: لا حساب هنا. المكوّن يقرأ من مسار قائم ويكتب إلى مسار قائم؛ إن لم
 * يوجد مسار كتابة للبيان فلا يُعرض زر إضافة/تعديل أصلاً بدل زر لا يعمل.
 */

/**
 * مفاتيح معرّفات لا تُجمع مهما كان شكلها: هواتف، ملفات ضريبية، أكواد، أرقام مستندات،
 * أرقام سيارات، تواريخ… قيمة مثل `01223456789` تُقرأ كرقم لكنها ليست مبلغاً.
 */
const IDENTIFIER_KEY = /(phone|mobile|tel|fax|whatsapp|tax|national|identity|code|sku|barcode|plate|serial|^no$|number|num$|_no$|date|_at$|id$|uuid)/i;

/** هل هذا العمود معرّف/رمز لا يُجمع؟ */
export function isIdentifierColumn(key: string): boolean {
  return IDENTIFIER_KEY.test(String(key));
}

/**
 * قيمة صالحة للجمع أو null.
 *
 * ترفض:null/فراغ، والقيم النصية غير الرقمية، والأرقام المكتوبة بصيغة معرّف
 * (أصفار بادئة مثل `0122…`، أو طول ٩ أرقام فأكثر بلا فاصلة عشرية) — لأنها أرقام
 * هواتف/مستندات لا مبالغ. الأعداد السالبة والمبالغ العشرية تمر طبيعياً.
 */
export function toSummableNumber(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v !== "string") return null;
  const t = v.trim();
  if (t === "") return null;
  // أصفار بادئة = رمز (هاتف/كود)، وليس مبلغاً
  if (/^[-+]?0\d/.test(t)) return null;
  const n = Number(t);
  if (!Number.isFinite(n)) return null;
  // ٩ خانات فأكثر بلا كسر = معرّف (هاتف ١١ رقماً، رقم ضريبي…)، لا مبلغ
  if (Number.isInteger(n) && Math.abs(n) >= 100_000_000) return null;
  return n;
}

export interface ColumnDef<T> {
  key: string;
  label: string;
  render?: (row: T) => React.ReactNode;
  sheetValue?: (row: T) => SheetValue;
  mono?: boolean;
  className?: string;
  /** استبعاد العمود من سطر المجاميع (نسب مئوية، أكواد رقمية… إلخ) */
  noTotal?: boolean;
  /**
   * العمود **مبلغ/كمية/وزن** يُجمع فعلاً. افتراضياً لا يُجمع أي عمود إلا بإعلانه هنا.
   *
   * لماذا إعلان صريح: كان المجموع يُحسب لكل قيمة تُقرأ كرقم، فكان عمود الهاتف
   * (`01223456789`) يُجمع ويظهر «إجمالي هواتف» بمليارات — كارثة في ورقة تُسلَّم للعميل.
   * رقم الهاتف والملف الضريبي وكود الصنف **معرّفات**، وجمعها بلا معنى أصلاً.
   */
  numeric?: boolean;
  /**
   * العمود **مبلغ مالي** لا كمية: يُطبع بمنزلتين عشريتين دائماً (100.00 لا 100).
   *
   * الكميات (كجم/طن) تحتفظ بمنازلها لأن 2,388.967 كجم رقم حقيقي، أما المال فلا
   * يحتمل شكلين لنفس القيمة في مستند محاسبي — 100 و100.00 و1,234.5 في ورقة واحدة
   * تُقرأ كأنها ثلاث دقّات مختلفة.
   */
  money?: boolean;
}

export interface FieldDef {
  key: string;
  label: string;
  kind: "text" | "number" | "select" | "date" | "checkbox" | "textarea";
  options?: Array<{ value: string; label: string }>;
  required?: boolean;
  hint?: string;
  span?: 1 | 2 | 3;
  placeholder?: string;
  defaultValue?: string;
  visible?: (values: Values, editing: boolean) => boolean;
  choices?: (values: Values) => Array<{ value: string; label: string }>;
}

export interface RowAction<T> {
  key: string;
  label: string;
  icon: React.FC<{ className?: string }>;
  onClick: (
    row: T,
    actions: { filters: Values; create: (values: Values) => void; reload: () => Promise<void> },
  ) => void;
  visible?: (row: T) => boolean;
}

export interface WorkbenchProps<T> {
  title: string;
  subtitle?: string;
  endpoint: string;
  idKey?: keyof T & string;
  columns: ColumnDef<T>[];
  filters?: FilterDef[];
  /** تصفية في المتصفح للفلاتر التي لا يقبلها الخادم */
  clientFilter?: (row: T, values: Record<string, string>) => boolean;
  fields?: FieldDef[];
  /** مسار الإنشاء (POST) — غيابه = لا يوجد زر إضافة */
  createEndpoint?: string | ((v: Values) => string);
  createLabel?: string;
  refreshKey?: number;
  exportEndpoint?: string;
  onResponse?: (data: any) => void;
  pageSize?: number;
  initialFilters?: Values;
  afterSave?: () => void;
  rowsKey?: string;
  initialCreate?: Values;
  tools?: React.ReactNode | ((filters: Values) => React.ReactNode);
  /** مسار التعديل (PUT/PATCH) مبني على الصف */
  updateEndpoint?: (row: T) => string;
  editable?: (row: T) => boolean;
  updateMethod?: "PUT" | "PATCH";
  /** مسار الحذف (DELETE) مبني على الصف */
  deleteEndpoint?: (row: T) => string;
  toPayload?: (values: Values, editing: boolean) => unknown;
  toForm?: (row: T) => Record<string, string>;
  rowActions?: RowAction<T>[];
  canWrite?: boolean;
  /** سطر مجاميع أسفل الجدول */
  totalLine?: (rows: T[]) => React.ReactNode;
  /** تسمية تُسبق عدد الصفوف المفلترة في رأس الجدول — نص ثابت أو دالة على قيم الفلاتر */
  countLabel?: string | ((values: Values) => string);
  emptyHint?: string;
  onLoaded?: (rows: T[]) => void;
  importable?: boolean;
  beforeCreate?: (v: Values, fromFile: boolean) => Promise<void>;
}

const cell = (v: unknown) =>
  v === null || v === undefined || v === "" ? "—" : typeof v === "number" ? fmtNum(v, 4) : String(v);

export function Workbench<T extends Record<string, any>>({
  title,
  subtitle,
  endpoint,
  idKey = "id" as keyof T & string,
  columns,
  filters = [],
  clientFilter,
  fields = [],
  createEndpoint,
  updateEndpoint,
  updateMethod = "PUT",
  editable,
  deleteEndpoint,
  toPayload,
  toForm,
  rowActions = [],
  canWrite = true,
  totalLine,
  countLabel,
  emptyHint = "لا صفوف بهذه الفلاتر",
  onLoaded,
  createLabel = "جديد",
  initialFilters,
  pageSize,
  initialCreate,
  tools,
  refreshKey,
  onResponse,
  exportEndpoint,
  afterSave,
  rowsKey = "rows",
  importable = false,
  beforeCreate,
}: WorkbenchProps<T>) {
  const [rows, setRows] = useState<T[]>([]);
  // الفلاتر: قيم معتمدة + مسودات نصوص مُهذّبة + حفظ آخر استخدام لكل شاشة في localStorage.
  // مفتاح الحفظ = المسار الأساسي + العنوان حتى لا تختلط فلاتر شاشتين تتشاركان مساراً.
  const persistKey = `pluto.wb.filters.${String(endpoint).split("?")[0]}::${title}`;
  const { values, drafts, commit: commitFilter, clear: clearFilters } = useFilters(() => {
    const merged = loadSavedFilters(persistKey);
    // initialFilters سياق صريح (مثل تاريخ منقول من شاشة أم) — يتقدّم على المحفوظ
    for (const [k, v] of Object.entries(initialFilters || {})) if (v) merged[k] = v;
    return merged;
  });
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [formOpen, setFormOpen] = useState(Boolean(initialCreate && canWrite));
  const [editing, setEditing] = useState<T | null>(null);
  const [formValues, setFormValues] = useState<Values>(() => ({ ...defaults(fields), ...initialCreate }));
  const seq = useRef(0);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const serverQuery = useMemo(() => {
    const p = new URLSearchParams();
    for (const f of filters) {
      if (!f.serverParam) continue;
      const v = values[f.key];
      if (v && v !== "" && v !== "false") p.set(f.serverParam, v);
    }
    return p.toString();
  }, [filters, values]);

  const load = useCallback(async () => {
    const request = ++seq.current;
    setBusy(true);
    setError(null);
    try {
      const p = new URLSearchParams(serverQuery);
      const list: T[] = [];
      if (endpoint)
        for (;;) {
          if (pageSize) {
            p.set("offset", String(list.length));
            p.set("limit", String(pageSize));
          }
          const qs = p.toString();
          const data = await apiGet<any>(
            qs ? `${endpoint}${endpoint.includes("?") ? "&" : "?"}${qs}` : endpoint,
          );
          if (seq.current !== request) return;
          onResponse?.(data);
          const page: T[] = Array.isArray(data) ? data : data[rowsKey] || data.items || [];
          list.push(...page);
          if (!pageSize || page.length < pageSize) break;
        }
      setRows(list);
      onLoaded?.(list);
    } catch (e: any) {
      if (request === seq.current) {
        setError(e.message);
        setRows([]);
      }
    } finally {
      if (request === seq.current) {
        setBusy(false);
        setLoading(false);
      }
    }
  }, [endpoint, serverQuery, onLoaded, pageSize, onResponse, refreshKey, rowsKey]);

  useEffect(() => {
    setLoading(true);
    setRows([]);
    void load();
    return () => {
      seq.current++;
    };
  }, [load]);

  const shown = useMemo(() => {
    if (!clientFilter) return rows;
    return rows.filter((r) => clientFilter(r, values));
  }, [rows, values, clientFilter]);

  // حفظ الفلاتر المعتمدة لكل شاشة — المفاتيح المجهولة (قديمة) لا تُحفظ
  const filterKeysSig = filters.map((f) => f.key).join("|");
  useEffect(() => {
    const allowed = new Set(filterKeysSig.split("|").filter(Boolean));
    const clean: Record<string, string> = {};
    for (const [k, v] of Object.entries(values))
      if (allowed.has(k) && isActiveFilterValue(v)) clean[k] = v;
    saveFilters(persistKey, clean);
  }, [values, persistKey, filterKeysSig]);

  // «عرض X من Y»: Y تظهر فقط حين يوجد تصفية في المتصفح (clientFilter) تضيّق ما جلبه الخادم
  const activeFilterTotal = countActiveFilters(filters, values);
  const hasClientActive = filters.some((f) => !f.serverParam && isActiveFilterValue(values[f.key]));
  const resultText =
    filters.length > 0 && activeFilterTotal > 0 && !loading
      ? hasClientActive
        ? `عرض ${shown.length.toLocaleString(numLocale())} من ${rows.length.toLocaleString(numLocale())}`
        : `عرض ${shown.length.toLocaleString(numLocale())}`
      : undefined;

  // مجاميع الأعمدة — تُحسب على الصفوف المفلترة فتتحدث فوراً مع أي فلتر.
  //
  // قاعدة صارمة: **لا يُجمع إلا عمود مُعلَن `numeric`**. الاعتماد على «هل القيمة رقم؟»
  // كان يجمع أرقام الهواتف والملفات الضريبية والأكواد الرقمية — وهي معرّفات لا مبالغ،
  // فتظهر في الورقة مجاميع بمليارات بلا معنى (كارثة موثّقة في 2.10.5).
  const totals = useMemo(() => {
    const idKeyStr = String(idKey);
    return columns.map((c) => {
      if (!c.numeric) return null;
      if (c.noTotal || c.key === idKeyStr || isIdentifierColumn(c.key)) return null;
      let sum = 0;
      let any = false;
      for (const r of shown) {
        const n = toSummableNumber(r?.[c.key]);
        if (n !== null) {
          sum += n;
          any = true;
        }
      }
      return any ? sum : null;
    });
  }, [columns, shown, idKey]);

  // سطر المجاميع للورق: نفس ترتيب أعمدة الجدول — التسمية في أول خلية والباقي مبالغ أو فارغ
  const totalsSheet = useMemo<SheetValue[]>(
    () =>
      columns.map((c, i) =>
        i === 0 ? `الإجمالي — ${shown.length.toLocaleString(numLocale())} سجل` : (totals[i] ?? ""),
      ),
    [columns, shown.length, totals],
  );

  const openCreate = (preset: Values = {}) => {
    setEditing(null);
    setFormValues({ ...defaults(fields), ...preset });
    setFormOpen(true);
    setError(null);
  };

  const openEdit = (row: T) => {
    setEditing(row);
    const init: Record<string, string> = {};
    const source = toForm?.(row) ?? row;
    for (const f of fields) {
      const raw = source[f.key];
      init[f.key] = raw === null || raw === undefined ? "" : String(raw);
    }
    setFormValues(init);
    setFormOpen(true);
    setError(null);
  };

  const payloadFor = (v: Values, edit: boolean) =>
    toPayload
      ? toPayload(v, edit)
      : Object.fromEntries(
          fields
            .filter((f) => available(f, v, edit))
            .map((f) => [
              f.key,
              f.kind === "checkbox"
                ? v[f.key] === "true"
                : !v[f.key]
                  ? null
                  : f.kind === "number"
                    ? Number(v[f.key])
                    : v[f.key],
            ]),
        );
  const insert = async (v: Values, fromFile = false) => {
    if (beforeCreate) await beforeCreate(v, fromFile);
    return apiPost<any>(
      typeof createEndpoint === "function" ? createEndpoint(v) : createEndpoint!,
      payloadFor(v, false),
    );
  };
  const submit = async () => {
    if (writing || !canWrite) return;
    setWriting(true);
    setError(null);
    try {
      validate(fields, formValues, !!editing);
      if (editing && updateEndpoint) {
        const write = updateMethod === "PATCH" ? apiPatch : apiPut;
        await write(updateEndpoint(editing), payloadFor(formValues, true));
        setNotice("حُدِّث البيان");
      } else if (createEndpoint) {
        const res = await insert(formValues);
        setNotice(res?.message_ar || "أُضيف البيان");
      }
      setFormOpen(false);
      afterSave?.();
      await load();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setWriting(false);
    }
  };
  const remove = async (row: T) => {
    if (!deleteEndpoint || !canWrite || writing) return;
    const label = row.name || row.code || row[idKey];
    if (!window.confirm(`حذف «${label}»؟ لا يمكن التراجع عنه.`)) return;
    setWriting(true);
    try {
      await apiDelete(deleteEndpoint(row));
      setNotice("حُذف البيان");
      await load();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setWriting(false);
    }
  };
  const sheetRows = () =>
    shown.map((r) => columns.map((c) => (c.sheetValue ? c.sheetValue(r) : (r[c.key] ?? null))));
  const headers = columns.map((c) => c.label);
  const exportExcel = async () => {
    try {
      if (!exportEndpoint) return await downloadSheet(title, headers, sheetRows());
      const token = getAuthToken();
      const r = await fetch(`${exportEndpoint}?${serverQuery}`, {
        headers: token ? { "X-Pluto-Token": token } : {},
        credentials: "same-origin",
      });
      if (!r.ok) throw new Error(`تعذر التصدير (${r.status})`);
      const url = URL.createObjectURL(await r.blob()),
        a = document.createElement("a");
      a.href = url;
      a.download = `${title}.xlsx`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e: any) {
      setError(e.message);
    }
  };
  const [importReport, setImportReport] = useState<{
    ok: number;
    failed: { row: number; reason: string }[];
  } | null>(null);
  const importFile = async (file: File) => {
    if (!createEndpoint || !canWrite || writing) return;
    setWriting(true);
    setImportReport(null);
    setError(null);
    setNotice(null);
    try {
      const [head, ...data] = await readImport(file);
      if (!head || !data.some((cells) => cells.some(Boolean))) throw new Error("الملف بلا بيانات");
      const cols = importColumns(fields, head);
      const report = { ok: 0, failed: [] as { row: number; reason: string }[] };
      if (
        !window.confirm(
          `استيراد ${data.filter((r) => r.some(Boolean)).length} سطراً إلى «${title}»؟ سيُحفظ كل سطر صالح مرة واحدة.`,
        )
      )
        return;
      for (const [i, cells] of data.entries()) {
        if (!cells.some(Boolean)) continue;
        try {
          await insert(importValues(fields, cols, cells), true);
          report.ok++;
        } catch (e: any) {
          report.failed.push({ row: i + 2, reason: e.message });
        }
      }
      setImportReport(report);
      if (report.ok) afterSave?.();
      await load();
    } catch (e: any) {
      setError(e.message || "تعذر قراءة ملف إكسل");
    } finally {
      setWriting(false);
    }
  };

  const canCreate = !!createEndpoint && canWrite;
  const canEdit = !!updateEndpoint && canWrite && fields.length > 0;
  const canDelete = !!deleteEndpoint && canWrite;
  const hasActions = canEdit || canDelete || rowActions.length > 0;

  return (
    <div className="space-y-2 text-xs" dir="rtl">
      {/* ------- الرأس: عنوان + عدد + أدوات ------- */}
      <div className="scada-panel p-2 flex flex-wrap items-center gap-2">
        <div className="font-extrabold text-[12.5px]">{title}</div>
        {subtitle && <div className="text-[10.5px] text-slate-500">{subtitle}</div>}
        <span className="ui-chip">
          {countLabel ? `${typeof countLabel === "function" ? countLabel(values) : countLabel}: ` : ""}
          {shown.length.toLocaleString(numLocale())}
        </span>
        <div className="flex flex-wrap items-center gap-1 mr-auto">
          <button disabled={writing} onClick={load} className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]">
            <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} /> تحديث
          </button>
          {typeof tools === "function" ? tools(values) : tools}
          <button
            onClick={() =>
              void printSheet(
                title,
                headers,
                sheetRows(),
                totalsSheet,
                columns.map((c) => !!c.money),
              )
            }
            className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
          >
            <Printer className="w-3 h-3" /> طباعة
          </button>
          <button
            onClick={exportExcel}
            className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
            title="تصدير ما تراه الآن"
          >
            <Download className="w-3 h-3" /> تصدير إكسل
          </button>
          {importable && canCreate && (
            <>
              <button
                disabled={writing}
                className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
                onClick={() =>
                  downloadSheet(
                    `قالب ${title}`,
                    fields.map((f) => f.label),
                    [],
                  ).catch((e) => setError(e.message))
                }
              >
                قالب الاستيراد
              </button>
              <label
                className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px] cursor-pointer"
                title="الورقة الأولى من ملف xlsx أو ملف CSV بترميز UTF-8"
              >
                <Upload className="w-3 h-3" /> {writing ? "جارٍ الحفظ…" : "استيراد إكسل"}
                <input
                  type="file"
                  accept=".xlsx,.csv"
                  disabled={writing}
                  className="hidden"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) void importFile(file);
                    e.currentTarget.value = "";
                  }}
                />
              </label>
            </>
          )}
          {canCreate && (
            <button
              disabled={writing}
              onClick={() => openCreate()}
              className="hmi-btn hmi-btn-start py-1 px-2.5 text-[11px]"
            >
              <Plus className="w-3.5 h-3.5" /> {createLabel}
            </button>
          )}
        </div>
      </div>

      {/* ------- الفلاتر (الشريط الموحّد) ------- */}
      {filters.length > 0 && (
        <div className="scada-panel p-2">
          <FilterBar
            filters={filters}
            values={values}
            drafts={drafts}
            onChange={commitFilter}
            onClear={clearFilters}
            resultText={resultText}
          />
        </div>
      )}
      {error && !formOpen && (
        <div className="scada-panel p-2 text-[11.5px] text-rose-300 border border-rose-500/40">
          ⚠ {error}
        </div>
      )}
      {importReport && (
        <div className="scada-panel p-2 text-[11.5px] border border-sky-500/40">
          <b className="text-emerald-300">استُورد {importReport.ok} سطراً</b>
          {importReport.failed.length > 0 && (
            <div className="mt-1 text-rose-300">
              فشل {importReport.failed.length}:
              <ul className="list-disc mr-4 max-h-32 overflow-auto">
                {importReport.failed.map((f) => (
                  <li key={f.row}>
                    سطر {f.row}: {f.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <button onClick={() => setImportReport(null)} className="mr-2 text-slate-400 underline">
            إخفاء
          </button>
        </div>
      )}
      {notice && (
        <div className="scada-panel p-2 text-[11.5px] text-emerald-300 border border-emerald-500/40">
          ✓ {notice}
          <button onClick={() => setNotice(null)} className="mr-2 text-slate-400 underline">
            إخفاء
          </button>
        </div>
      )}

      {/* ------- الجدول الواحد ------- */}
      <div className="scada-panel overflow-hidden">
        <div className="overflow-auto max-h-[60vh]">
          <table className="ui-table w-full">
            <thead className="sticky top-0 z-10">
              <tr>
                {columns.map((c) => (
                  <th key={c.key}>{c.label}</th>
                ))}
                {hasActions && <th>إجراءات</th>}
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td
                    colSpan={columns.length + (hasActions ? 1 : 0)}
                    className="text-center py-6 text-slate-500"
                  >
                    جارٍ التحميل…
                  </td>
                </tr>
              ) : shown.length === 0 ? (
                <tr>
                  <td
                    colSpan={columns.length + (hasActions ? 1 : 0)}
                    className="text-center py-6 text-slate-500"
                  >
                    {emptyHint}
                  </td>
                </tr>
              ) : (
                shown.map((row, idx) => (
                  <tr key={String(row[idKey] ?? idx)}>
                    {columns.map((c) => (
                      <td key={c.key} className={`${c.mono ? "font-mono" : ""} ${c.className || ""}`}>
                        {c.render ? c.render(row) : cell(row[c.key])}
                      </td>
                    ))}
                    {hasActions && (
                      <td>
                        <div className="flex items-center gap-1">
                          {rowActions
                            .filter((a) => (a.visible ? a.visible(row) : true))
                            .map((a) => {
                              const Icon = a.icon;
                              return (
                                <button
                                  key={a.key}
                                  title={a.label}
                                  className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px]"
                                  disabled={writing}
                                  onClick={() =>
                                    a.onClick(row, { create: openCreate, reload: load, filters: values })
                                  }
                                >
                                  <Icon className="w-3 h-3" />
                                </button>
                              );
                            })}
                          {canEdit && (!editable || editable(row)) && (
                            <button
                              title="تعديل"
                              className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px]"
                              disabled={writing}
                              onClick={() => openEdit(row)}
                            >
                              <Pencil className="w-3 h-3" />
                            </button>
                          )}
                          {canDelete && (
                            <button
                              title="حذف"
                              className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px] text-rose-300"
                              onClick={() => remove(row)}
                            >
                              <Trash2 className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      </td>
                    )}
                  </tr>
                ))
              )}
            </tbody>
            {!loading && !error && (
              <tfoot>
                <tr>
                  {columns.map((c, i) => (
                    <td key={c.key} className="font-extrabold whitespace-nowrap">
                      {i === 0
                        ? `الإجمالي — ${shown.length.toLocaleString(numLocale())} سجل`
                        : totals[i] !== null
                          ? fmtNum(totals[i]!, 4)
                          : ""}
                    </td>
                  ))}
                  {hasActions && <td />}
                </tr>
              </tfoot>
            )}
          </table>
        </div>
        {totalLine && !loading && !error && (
          <div className="flex flex-wrap items-center gap-3 px-2 py-1.5 border-t border-slate-700/50 text-[11px]">
            {totalLine(shown)}
          </div>
        )}
      </div>

      {/* ------- الفورم الواحد ------- */}
      {formOpen && (
        <div
          className="fixed inset-0 z-[85] bg-black/70 flex items-start justify-center p-2 sm:p-4 overflow-y-auto"
          onClick={() => !writing && setFormOpen(false)}
        >
          <div
            className="scada-panel w-full max-w-2xl p-3 space-y-2 my-6"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="font-extrabold text-sm">
                {editing ? `تعديل — ${title}` : `إضافة — ${title}`}
              </div>
              <button onClick={() => !writing && setFormOpen(false)} className="hmi-btn hmi-btn-neutral p-1">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
            {error && (
              <p role="alert" className="text-rose-300">
                {error}
              </p>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              {fields
                .filter((f) => available(f, formValues, !!editing))
                .map((f) => (
                  <label
                    key={f.key}
                    className={`form-field ${f.span === 3 ? "sm:col-span-3" : f.span === 2 ? "sm:col-span-2" : ""}`}
                  >
                    <span className="form-label">
                      {f.label}
                      {f.required ? " *" : ""}
                    </span>
                    {f.kind === "select" ? (
                      <select
                        className="field-input"
                        value={formValues[f.key] ?? ""}
                        onChange={(e) => setFormValues((v) => ({ ...v, [f.key]: e.target.value }))}
                      >
                        <option value="">— اختر —</option>
                        {choices(f, formValues).map((o) => (
                          <option key={o.value} value={o.value}>
                            {o.label}
                          </option>
                        ))}
                      </select>
                    ) : f.kind === "checkbox" ? (
                      <input
                        type="checkbox"
                        className="mt-1.5"
                        checked={formValues[f.key] === "true"}
                        onChange={(e) =>
                          setFormValues((v) => ({ ...v, [f.key]: e.target.checked ? "true" : "false" }))
                        }
                      />
                    ) : f.kind === "textarea" ? (
                      <textarea
                        className="field-input"
                        rows={2}
                        value={formValues[f.key] ?? ""}
                        onChange={(e) => setFormValues((v) => ({ ...v, [f.key]: e.target.value }))}
                      />
                    ) : (
                      <input
                        className="field-input"
                        type={f.kind === "date" ? "date" : f.kind === "number" ? "number" : "text"}
                        placeholder={f.placeholder}
                        value={formValues[f.key] ?? ""}
                        onChange={(e) => setFormValues((v) => ({ ...v, [f.key]: e.target.value }))}
                      />
                    )}
                    {f.hint && <span className="text-[10px] text-slate-500">{f.hint}</span>}
                  </label>
                ))}
            </div>
            <div className="flex items-center justify-end gap-1.5 border-t border-slate-700/50 pt-2">
              <button
                onClick={() => !writing && setFormOpen(false)}
                className="hmi-btn hmi-btn-neutral py-1 px-3"
              >
                تراجع
              </button>
              <button onClick={submit} disabled={writing} className="hmi-btn hmi-btn-start py-1 px-3">
                {editing ? "حفظ" : "إضافة"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
