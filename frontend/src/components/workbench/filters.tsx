import React, { useCallback, useEffect, useMemo, useState } from "react";
import { CalendarDays, ChevronDown, ChevronUp, Filter, Search, X } from "lucide-react";

/**
 * مكوّن الفلاتر الموحّد (2.10.2) — **شريط فلترة واحد** لكل الشاشات التي تعرض بيانات.
 *
 * الهدف: كانت كل شاشة ترتّب فلاترها بشكل مختلف (بعضها بلا عدّاد، بعضها يعيد الجلب مع
 * كل حرف بحث). هنا السلوك مكتوب مرة واحدة:
 *  - عدّاد «فلاتر نشطة» يضيء فوراً ويُحسب من القيم المُرسلة فعلاً.
 *  - الفلاتر الثانوية تنطوي تلقائياً تحت «فلاتر إضافية» عند كثرتها (أو بوسم `advanced`).
 *  - حقول النص تُهذّب (debounce) قبل إرسالها — لا جلب مع كل حرف.
 *  - أزواج التاريخ (من/إلى) تحصل على اختصارات جاهزة: اليوم · آخر 7 أيام · هذا الشهر · الشهر الماضي.
 *  - «مسح الفلاتر» لا يظهر إلا عندما يوجد فلتر نشط.
 *  - `useFilters` يدير الحالة ويُمكّن الحفظ في localStorage لكل شاشة.
 */

export interface FilterDef {
  key: string;
  label: string;
  kind: "select" | "text" | "date" | "checkbox" | "number";
  options?: Array<{ value: string; label: string }>;
  /** يُرسل للخادم بهذا الاسم بدل التصفية في المتصفح */
  serverParam?: string;
  width?: string;
  placeholder?: string;
  /** تلميح يظهر عند الوقوف على التسمية */
  hint?: string;
  /** فلتر ثانوي — يُعرض داخل قسم «فلاتر إضافية» القابل للطيّ */
  advanced?: boolean;
  /** يبقي الفلتر ظاهراً حتى عندما تنطوي الفلاتر الزائدة تلقائياً */
  primary?: boolean;
}

/** قيمة «فارغة» للفلتر — تُستثنى من العدّ والحفظ */
export const isActiveFilterValue = (v: string | undefined | null): boolean =>
  v !== undefined && v !== null && v !== "" && v !== "false";

export const countActiveFilters = (
  filters: FilterDef[],
  values: Record<string, string>,
): number => filters.reduce((n, f) => n + (isActiveFilterValue(values[f.key]) ? 1 : 0), 0);

/** قيمة تتأخر `ms` ملّي ثانية بعد آخر تغيير — لحقول البحث حتى لا يُعاد الجلب مع كل حرف */
export function useDebouncedValue<T>(value: T, ms = 350): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

/**
 * حالة الفلاتر الموحّدة: `values` = القيم المعتمدة (تُرسل للخادم/المتصفح)،
 * `drafts` = ما يكتبه المستخدم في حقول النص قبل اعتماده بعد فترة تهذيب.
 */
export function useFilters(
  initial: Record<string, string> | (() => Record<string, string>) = {},
): {
  values: Record<string, string>;
  drafts: Record<string, string>;
  commit: (key: string, value: string, kind: FilterDef["kind"]) => void;
  clear: () => void;
  setValues: React.Dispatch<React.SetStateAction<Record<string, string>>>;
} {
  const [values, setValues] = useState<Record<string, string>>(() =>
    typeof initial === "function" ? initial() : { ...initial },
  );
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const commit = useCallback((key: string, value: string, kind: FilterDef["kind"]) => {
    if (kind === "text") setDrafts((d) => ({ ...d, [key]: value }));
    else setValues((v) => ({ ...v, [key]: value }));
  }, []);
  useEffect(() => {
    if (!Object.keys(drafts).length) return;
    const t = window.setTimeout(() => {
      setValues((v) => ({ ...v, ...drafts }));
      setDrafts({});
    }, 350);
    return () => window.clearTimeout(t);
  }, [drafts]);
  const clear = useCallback(() => {
    setValues({});
    setDrafts({});
  }, []);
  return { values, drafts, commit, clear, setValues };
}

/** قراءة فلاتر محفوظة من localStorage — تتجاهل أي بيانات تالفة */
export function loadSavedFilters(key: string): Record<string, string> {
  try {
    const v = JSON.parse(localStorage.getItem(key) || "null");
    if (v && typeof v === "object" && !Array.isArray(v)) {
      const out: Record<string, string> = {};
      for (const [k, x] of Object.entries(v)) if (typeof x === "string") out[k] = x;
      return out;
    }
  } catch {
    /* localStorage غير متاح أو القيمة تالفة — نبدأ بلا فلاتر */
  }
  return {};
}

/** حفظ الفلاتر — تُحذف القيم الفارغة/«false»، ويُمحى المفتاح كلياً عند عدم وجود فلاتر */
export function saveFilters(key: string, values: Record<string, string>): void {
  try {
    const clean = Object.fromEntries(
      Object.entries(values).filter(([, v]) => isActiveFilterValue(v)),
    );
    if (Object.keys(clean).length) localStorage.setItem(key, JSON.stringify(clean));
    else localStorage.removeItem(key);
  } catch {
    /* تجاهل أخطاء التخزين */
  }
}

const pad2 = (n: number) => String(n).padStart(2, "0");
const isoDay = (d: Date) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;

const isFromFilter = (f: FilterDef) => {
  const p = f.serverParam || f.key;
  return f.kind === "date" && (p === "from" || p === "date_from" || p.endsWith("_from"));
};
const isToFilter = (f: FilterDef) => {
  const p = f.serverParam || f.key;
  return f.kind === "date" && (p === "to" || p === "date_to" || p.endsWith("_to"));
};

interface DatePreset {
  label: string;
  from: string;
  to: string;
}

const datePresets = (): DatePreset[] => {
  const now = new Date();
  const today = isoDay(now);
  const weekAgo = new Date(now);
  weekAgo.setDate(now.getDate() - 6);
  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1);
  const prevMonthStart = new Date(now.getFullYear(), now.getMonth() - 1, 1);
  const prevMonthEnd = new Date(now.getFullYear(), now.getMonth(), 0);
  return [
    { label: "اليوم", from: today, to: today },
    { label: "آخر 7 أيام", from: isoDay(weekAgo), to: today },
    { label: "هذا الشهر", from: isoDay(monthStart), to: today },
    { label: "الشهر الماضي", from: isoDay(prevMonthStart), to: isoDay(prevMonthEnd) },
  ];
};

export function FilterBar({
  filters,
  values,
  drafts,
  onChange,
  onClear,
  resultText,
  headerExtra,
  trailing,
}: {
  filters: FilterDef[];
  values: Record<string, string>;
  drafts?: Record<string, string>;
  onChange: (key: string, value: string, kind: FilterDef["kind"]) => void;
  onClear?: () => void;
  /** نص يعرض نتيجة التصفية قرب الفلاتر — مثل «عرض 12 من 45» */
  resultText?: string;
  /** عنصر إضافي بجانب تسمية «فلترة» (زر إرشاد مثلاً) */
  headerExtra?: React.ReactNode;
  /** أزرار إجراءات تُلحق بنهاية الصف الأول (تحديث/طباعة/إضافة…) */
  trailing?: React.ReactNode;
}) {
  const active = (f: FilterDef) => isActiveFilterValue(values[f.key]);
  const activeCount = countActiveFilters(filters, values);

  // التقسيم: `advanced` صريح أولاً، وإلا طيّ تلقائي لما بعد خامس فلتر عند كثرة الفلاتر.
  // `primary: true` يُبقي الفلتر ظاهراً دائماً.
  const { visible, extra } = useMemo(() => {
    if (filters.some((f) => f.advanced))
      return {
        visible: filters.filter((f) => !f.advanced),
        extra: filters.filter((f) => f.advanced),
      };
    if (filters.length > 6)
      return {
        visible: filters.filter((f, i) => i < 5 || f.primary),
        extra: filters.filter((f, i) => i >= 5 && !f.primary),
      };
    return { visible: filters, extra: [] as FilterDef[] };
  }, [filters]);

  const [open, setOpen] = useState(() => extra.some((f) => isActiveFilterValue(values[f.key])));
  const extraActive = extra.reduce((n, f) => n + (active(f) ? 1 : 0), 0);

  // زوج من/إلى — أيّاً كان اسمه (date_from/from … date_to/to) — تظهر له الاختصارات
  const fromF = filters.find(isFromFilter);
  const toF = filters.find(isToFilter);
  const presets = useMemo(() => (fromF && toF ? datePresets() : []), [fromF, toF]);

  const setDate = (f: FilterDef, v: string) => onChange(f.key, v, "date");

  const control = (f: FilterDef) => {
    const w = f.width || "w-[150px]";
    if (f.kind === "select")
      return (
        <select
          className={`field-input py-1 ${w}`}
          value={values[f.key] ?? ""}
          onChange={(e) => onChange(f.key, e.target.value, "select")}
          title={f.hint}
        >
          <option value="">الكل</option>
          {(f.options || []).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      );
    if (f.kind === "checkbox")
      return (
        <span className="flex items-center gap-1 text-[11px] pt-1.5">
          <input
            type="checkbox"
            checked={values[f.key] === "true"}
            onChange={(e) => onChange(f.key, e.target.checked ? "true" : "false", "checkbox")}
          />
        </span>
      );
    if (f.kind === "date")
      return (
        <input
          type="date"
          className={`field-input py-1 ${w}`}
          value={values[f.key] ?? ""}
          onChange={(e) => onChange(f.key, e.target.value, "date")}
        />
      );
    if (f.kind === "number")
      return (
        <input
          type="number"
          inputMode="decimal"
          className={`field-input numeric py-1 ${w}`}
          placeholder={f.placeholder}
          value={values[f.key] ?? ""}
          onChange={(e) => onChange(f.key, e.target.value, "number")}
        />
      );
    // نص — يُعرض المسودة الجارية إن وُجدت حتى لا يقفز المؤشر أثناء الكتابة
    return (
      <div className="relative">
        <Search className="w-3.5 h-3.5 absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 pointer-events-none" />
        <input
          type="text"
          className={`field-input py-1 pr-7 ${w}`}
          placeholder={f.placeholder || "…"}
          value={drafts?.[f.key] ?? values[f.key] ?? ""}
          onChange={(e) => onChange(f.key, e.target.value, "text")}
        />
      </div>
    );
  };

  const filterField = (f: FilterDef) => (
    <label key={f.key} className="flex flex-col gap-0.5" title={f.hint}>
      <span className={`text-[10px] ${active(f) ? "text-sky-300 font-bold" : "text-slate-500"}`}>
        {f.label}
      </span>
      {control(f)}
    </label>
  );

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-end gap-2">
        <span className="flex items-center gap-1 text-[11px] font-bold text-slate-400">
          <Filter className="w-3.5 h-3.5" /> فلترة
          {headerExtra}
          {activeCount > 0 && (
            <span className="ui-chip ui-chip-info !px-1.5 !py-0 text-[10px]" title="عدد الفلاتر المفعّلة حالياً">
              {activeCount} نشطة
            </span>
          )}
        </span>
        {presets.length > 0 && (
          <div className="flex items-center gap-1 pb-0.5" title="اختصارات سريعة لفترة التاريخ">
            <CalendarDays className="w-3 h-3 text-slate-500" />
            {presets.map((p) => (
              <button
                key={p.label}
                type="button"
                className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10px]"
                onClick={() => {
                  setDate(fromF!, p.from);
                  setDate(toF!, p.to);
                }}
              >
                {p.label}
              </button>
            ))}
          </div>
        )}
        {visible.map(filterField)}
        <div className="flex items-center gap-1.5 mr-auto">
          {resultText && <span className="text-[10.5px] text-slate-400 whitespace-nowrap">{resultText}</span>}
          {extra.length > 0 && (
            <button
              type="button"
              onClick={() => setOpen((o) => !o)}
              className={`hmi-btn py-1 px-2 text-[11px] ${extraActive ? "hmi-btn-navy" : "hmi-btn-neutral"}`}
              title="فلاتر ثانوية — تُطوى للحفاظ على ترتيب الشاشة"
            >
              {open ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              فلاتر إضافية
              {extraActive > 0 && <span className="ui-chip ui-chip-info !px-1 !py-0 text-[9px]">{extraActive}</span>}
            </button>
          )}
          {onClear && activeCount > 0 && (
            <button
              type="button"
              onClick={onClear}
              className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
              title="مسح كل الفلاتر"
            >
              <X className="w-3 h-3" /> مسح الفلاتر
            </button>
          )}
          {trailing}
        </div>
      </div>
      {extra.length > 0 && open && (
        <div className="flex flex-wrap items-end gap-2 pt-2 border-t border-slate-700/40">
          {extra.map(filterField)}
        </div>
      )}
    </div>
  );
}
