import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CalendarRange,
  CheckSquare,
  Download,
  Eye,
  FileText,
  Printer,
  RefreshCw,
  RotateCcw,
  Save,
  Sliders,
  X,
} from "lucide-react";
import { getAuthToken } from "../api";
import { statementHtml } from "../partyStatement";
import { downloadSheet } from "./workbench/sheet";
import { fmtKg } from "../format";

/**
 * منشئ كشف حساب الطرف — تحكّم كامل فيما يُطبع.
 *
 * كل خيار هنا يغيّر **العرض** فقط؛ الأرقام تأتي من `/api/parties/.../statement` وهي
 * نفس أرقام بطاقة الطرف (party_service)، فلا يمكن أن يخرج ورق يخالف الشاشة.
 *
 * المعاينة الحقيقية: الورقة تُبنى على الخادم بـA4 عربي، ثم تُعرض في iframe بنفس تنسيق
 * الطباعة — ما تراه هو ما يُطبع حرفياً.
 */

type Kind = "customer" | "supplier";

interface Props {
  kind: Kind;
  partyId: number;
  partyName?: string;
  notify?: (msg: string, kind?: "success" | "error" | "info") => void;
  onClose?: () => void;
}

interface SectionDef {
  key: string;
  label: string;
}

interface Spec {
  date_from: string;
  date_to: string;
  sections: string[];
  sort: "asc" | "desc";
  group_by: "" | "month";
  hide_zero: boolean;
  show_opening: boolean;
  show_running: boolean;
  show_details: boolean;
  decimals: number;
  currency: string;
  title: string;
  notes: string;
  footer_note: string;
  signatures: string[];
  show_signatures: boolean;
  stamp: string;
  watermark: boolean;
  watermark_text: string;
  compact: boolean;
  /** 2.9.5 — كشف استهلاك خامات العميل: الخامات المختارة وفترتها (فارغة = فترة الكشف) */
  material_ids: number[];
  material_from: string;
  material_to: string;
  material_detail: boolean;
}

const PRESET_KEY = (kind: Kind) => `pluto-statement-preset-${kind}`;

const iso = (d: Date) => d.toISOString().slice(0, 10);

const monthStart = (d: Date) => iso(new Date(d.getFullYear(), d.getMonth(), 1));
const prevMonthStart = (d: Date) => iso(new Date(d.getFullYear(), d.getMonth() - 1, 1));
const prevMonthEnd = (d: Date) => iso(new Date(d.getFullYear(), d.getMonth(), 0));
const yearStart = (d: Date) => iso(new Date(d.getFullYear(), 0, 1));
const quarterStart = (d: Date) => iso(new Date(d.getFullYear(), Math.floor(d.getMonth() / 3) * 3, 1));
const daysAgo = (d: Date, n: number) => iso(new Date(d.getTime() - n * 86400000));

const defaultSpec = (kind: Kind, sections: string[]): Spec => ({
  date_from: "",
  date_to: "",
  sections,
  sort: "asc",
  group_by: "",
  hide_zero: false,
  show_opening: true,
  show_running: true,
  show_details: true,
  decimals: 2,
  currency: "ج.م",
  title: kind === "customer" ? "كشف حساب عميل" : "كشف حساب مورد",
  notes: "",
  footer_note: "",
  signatures: ["المحاسب", "المراجع", "المدير المالي"],
  show_signatures: true,
  stamp: "",
  watermark: false,
  watermark_text: "كشف حساب — نسخة غير معتمدة",
  compact: false,
  material_ids: [],
  material_from: "",
  material_to: "",
  material_detail: true,
});

export const StatementBuilder: React.FC<Props> = ({ kind, partyId, partyName, notify, onClose }) => {
  const [catalog, setCatalog] = useState<SectionDef[]>([]);
  const [spec, setSpec] = useState<Spec>(() => defaultSpec(kind, []));
  const [ready, setReady] = useState(false);
  const [html, setHtml] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [auto, setAuto] = useState(true);
  const [mode, setMode] = useState<"quick" | "advanced">("quick");
  const [tab, setTab] = useState<"range" | "sections" | "format" | "identity">("range");
  // 2.9.5 — خامات العميل التي لها استهلاك فعلي (تأتي من الخادم، لا تُخمَّن)
  const [matOptions, setMatOptions] = useState<
    Array<{
      material_id: number;
      material_code: string;
      material_name: string;
      actual_kg: number;
      batch_count: number;
    }>
  >([]);
  const [matLoading, setMatLoading] = useState(false);
  const [matQuery, setMatQuery] = useState("");
  const timer = useRef<number | null>(null);
  const frameRef = useRef<HTMLIFrameElement | null>(null);

  // ---- تحميل الأقسام المتاحة + الإعداد المحفوظ ----
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const token = getAuthToken();
        const res = await fetch(`/api/parties/statement-sections?kind=${kind}`, {
          headers: token ? { "X-Pluto-Token": token } : undefined,
        });
        if (!res.ok) throw new Error("تعذّر تحميل أقسام الكشف");
        const data = await res.json();
        if (cancelled) return;
        const defs: SectionDef[] = data.sections || [];
        setCatalog(defs);
        const saved = localStorage.getItem(PRESET_KEY(kind));
        const base = defaultSpec(kind, data.defaults || defs.map((d) => d.key));
        if (saved) {
          try {
            const parsed = JSON.parse(saved);
            const known = new Set(defs.map((d) => d.key));
            setSpec({
              ...base,
              ...parsed,
              sections: (parsed.sections || base.sections).filter((s: string) => known.has(s)),
            });
          } catch {
            setSpec(base);
          }
        } else {
          setSpec(base);
        }
        setReady(true);
      } catch (e: any) {
        if (!cancelled) {
          setErr(e?.message || "تعذّر تحميل إعدادات الكشف");
          setReady(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [kind]);

  // ---- 2.9.5: خامات العميل المتاحة للكشف (استهلاك فعلي فقط) ----
  useEffect(() => {
    if (kind !== "customer") return;
    let cancelled = false;
    const qs = new URLSearchParams();
    const from = spec.material_from || spec.date_from;
    const to = spec.material_to || spec.date_to;
    if (from) qs.set("date_from", from);
    if (to) qs.set("date_to", to);
    setMatLoading(true);
    (async () => {
      try {
        const token = getAuthToken();
        const res = await fetch(`/api/parties/customers/${partyId}/materials-options?${qs.toString()}`, {
          headers: token ? { "X-Pluto-Token": token } : undefined,
        });
        if (!res.ok) throw new Error("تعذّر تحميل خامات العميل");
        const data = await res.json();
        if (!cancelled) setMatOptions(data.materials || []);
      } catch {
        if (!cancelled) setMatOptions([]);
      } finally {
        if (!cancelled) setMatLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // الفترة وحدها تحدّد القائمة؛ اختيار الخامات لا يعيد التحميل
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind, partyId, spec.material_from, spec.material_to, spec.date_from, spec.date_to]);

  const generation = useRef(0);
  // ---- توليد المعاينة ----
  const generate = useCallback(async () => {
    const request = ++generation.current;
    if (!spec.sections.length) {
      setHtml("");
      setErr("اختر قسماً واحداً على الأقل");
      setBusy(false);
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const payload = {
        ...spec,
        date_from: spec.date_from || null,
        date_to: spec.date_to || null,
        group_by: spec.group_by || "",
        currency: spec.currency || null,
        title: spec.title || null,
        notes: spec.notes || null,
        footer_note: spec.footer_note || null,
        stamp: spec.stamp || null,
        watermark_text: spec.watermark ? spec.watermark_text || null : null,
        sections: spec.sections.length ? spec.sections : null,
        material_ids: spec.material_ids.length ? spec.material_ids : null,
        material_from: spec.material_from || null,
        material_to: spec.material_to || null,
        material_detail: spec.material_detail,
      };
      const preview = await statementHtml(kind, partyId, payload);
      if (request === generation.current) setHtml(preview);
    } catch (e: any) {
      if (request === generation.current) {
        setHtml("");
        setErr(e?.message || "تعذّر توليد الكشف");
      }
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }, [kind, partyId, spec]);

  useEffect(() => {
    if (!ready) return;
    if (!auto) return;
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      generate();
    }, 450);
    return () => {
      if (timer.current) window.clearTimeout(timer.current);
    };
  }, [spec, ready, auto, generate]);

  if (!ready) {
    return (
      <Shell onClose={onClose} title="منشئ كشف الحساب">
        <div className="p-6 text-center" style={{ color: "var(--text-muted)" }}>
          جارٍ التحميل…
        </div>
      </Shell>
    );
  }

  const toggleSection = (key: string) =>
    setSpec((s) => ({
      ...s,
      sections: s.sections.includes(key) ? s.sections.filter((k) => k !== key) : [...s.sections, key],
    }));

  const setDates = (from: string, to: string) => setSpec((s) => ({ ...s, date_from: from, date_to: to }));

  const useQuickMode = (from: string, to: string) => {
    setSpec((s) => ({
      ...s,
      date_from: from,
      date_to: to,
      sections: s.sections.length ? s.sections : catalog.map((c) => c.key),
      show_opening: true,
      show_running: true,
      show_details: true,
      compact: false,
    }));
    setMode("quick");
  };

  const today = new Date();
  const presets: { label: string; from: string; to: string }[] = [
    { label: "الشهر الحالي", from: monthStart(today), to: iso(today) },
    { label: "الشهر السابق", from: prevMonthStart(today), to: prevMonthEnd(today) },
    { label: "الربع الحالي", from: quarterStart(today), to: iso(today) },
    { label: "السنة الحالية", from: yearStart(today), to: iso(today) },
    { label: "آخر 30 يوم", from: daysAgo(today, 30), to: iso(today) },
    { label: "من البداية", from: "", to: "" },
  ];

  const doPrint = () => {
    const win = frameRef.current?.contentWindow;
    if (!win) return;
    win.focus();
    win.print();
  };

  const exportWorkbook = async () => {
    // Export the actual preview, including the chosen dates/sections and their opening/closing balances.
    const page = new DOMParser().parseFromString(html, "text/html"),
      rows: (string | number | null)[][] = [];
    for (const t of page.querySelectorAll("table")) {
      rows.push([t.closest("section")?.querySelector("h3")?.textContent || page.title]);
      for (const tr of t.rows)
        rows.push(
          Array.from(tr.cells).flatMap((c) => {
            const text = (c.textContent || "").trim(),
              n = text.replaceAll(",", "");
            return [
              c.classList.contains("num") && /^-?\d+(\.\d+)?$/.test(n) ? Number(n) : text,
              ...Array(Math.max(0, c.colSpan - 1)).fill(null),
            ];
          }),
        );
      rows.push([]);
    }
    try {
      await downloadSheet(page.title, [page.title], rows);
    } catch (e: any) {
      notify?.(e.message, "error");
    }
  };
  const doDownload = () => {
    if (!html) return;
    const blob = new Blob([html], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `statement-${kind}-${partyId}-${iso(today)}.html`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const savePreset = () => {
    localStorage.setItem(PRESET_KEY(kind), JSON.stringify(spec));
    notify?.("تم حفظ إعدادات الكشف كافتراضي لهذا النوع", "success");
  };

  const resetPreset = () => {
    localStorage.removeItem(PRESET_KEY(kind));
    setSpec(defaultSpec(kind, defaultsFor(kind)));
    notify?.("تمت إعادة الإعدادات إلى الافتراضي", "info");
  };

  const totalSections = catalog.length;
  const selectedSections = spec.sections.length;

  return (
    <Shell
      onClose={onClose}
      title={`منشئ كشف الحساب — ${partyName || (kind === "customer" ? "عميل" : "مورد")}`}
      subtitle={mode === "quick" ? "كشف سريع: اختر الفترة وشاهد الورقة النهائية قبل الطباعة" : "إعدادات متقدمة: تحكم في الفترة والأقسام والتنسيق والهوية"}
      actions={
        <>
          <span className="ui-chip ui-chip-info">
            {selectedSections}/{totalSections} قسم
          </span>
          <div className="ui-tabs">
            <button type="button" className={`ui-tab ${mode === "quick" ? "ui-tab-active" : ""}`} onClick={() => setMode("quick")}>
              كشف سريع
            </button>
            <button type="button" className={`ui-tab ${mode === "advanced" ? "ui-tab-active" : ""}`} onClick={() => setMode("advanced")}>
              إعدادات متقدمة
            </button>
          </div>
          <label className="flex items-center gap-1.5 text-[10.5px]" style={{ color: "var(--text-muted)" }}>
            <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
            تحديث تلقائي
          </label>
          <button
            onClick={generate}
            disabled={busy}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="تحديث المعاينة الآن"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} /> معاينة
          </button>
          <button
            onClick={savePreset}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="حفظ هذه الاختيارات كافتراضي"
          >
            <Save className="w-3.5 h-3.5" /> حفظ
          </button>
          <button
            onClick={resetPreset}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="إعادة الافتراضي"
          >
            <RotateCcw className="w-3.5 h-3.5" /> افتراضي
          </button>
          <button
            onClick={exportWorkbook}
            disabled={busy || !html}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
          >
            <Download className="w-3.5 h-3.5" /> إكسل الكشف
          </button>
          <button
            onClick={doDownload}
            disabled={!html}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="تنزيل الورقة HTML"
          >
            <Download className="w-3.5 h-3.5" /> تنزيل
          </button>
          <button
            onClick={doPrint}
            disabled={!html}
            className="hmi-btn hmi-btn-amber hmi-btn-sm"
            title="طباعة A4"
          >
            <Printer className="w-3.5 h-3.5" /> طباعة
          </button>
        </>
      }
    >
      <div className="grid gap-2 lg:grid-cols-[360px_1fr] min-h-0 flex-1">
        {/* ---------------- لوحة الخيارات ---------------- */}
        <div className="scada-panel flex flex-col min-h-0">
          {mode === "advanced" && <div className="ui-tabs px-2 pt-2">
            {(
              [
                ["range", "المدى", CalendarRange],
                ["sections", "الأقسام", CheckSquare],
                ["format", "التنسيق", Sliders],
                ["identity", "الهوية", FileText],
              ] as const
            ).map(([k, label, Icon]) => (
              <button
                key={k}
                onClick={() => setTab(k)}
                className={`ui-tab ${tab === k ? "ui-tab-active" : ""}`}
              >
                <Icon className="w-3.5 h-3.5" /> {label}
              </button>
            ))}
          </div>}

          <div className="overflow-y-auto p-2.5 space-y-2.5">
            {mode === "quick" && (
              <div className="scada-panel p-2.5 space-y-2">
                <div className="font-extrabold text-sm">إصدار كشف حساب سريع</div>
                <div className="text-[10.5px]" style={{ color: "var(--text-muted)" }}>
                  اختر الفترة فقط؛ سيظهر الرصيد الافتتاحي والحركة والرصيد الجاري تلقائياً.
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {presets.slice(0, 5).map((p) => {
                    const active = spec.date_from === p.from && spec.date_to === p.to;
                    return <button key={p.label} onClick={() => useQuickMode(p.from, p.to)} className={`hmi-btn hmi-btn-sm ${active ? "hmi-btn-navy" : "hmi-btn-neutral"}`}>{p.label}</button>;
                  })}
                </div>
                <button type="button" className="hmi-btn hmi-btn-navy w-full" onClick={generate} disabled={busy}>
                  <Eye className="w-3.5 h-3.5" /> تحديث الكشف السريع
                </button>
                <button type="button" className="hmi-btn hmi-btn-neutral w-full" onClick={() => setMode("advanced")}>
                  فتح كل خيارات الكشف
                </button>
              </div>
            )}
            {mode === "advanced" && tab === "range" && (
              <>
                <div className="flex flex-wrap gap-1.5">
                  {presets.map((p) => {
                    const active = spec.date_from === p.from && spec.date_to === p.to;
                    return (
                      <button
                        key={p.label}
                        onClick={() => setDates(p.from, p.to)}
                        className={`hmi-btn hmi-btn-sm ${active ? "hmi-btn-navy" : "hmi-btn-neutral"}`}
                      >
                        {p.label}
                      </button>
                    );
                  })}
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="من تاريخ">
                    <input
                      type="date"
                      value={spec.date_from}
                      onChange={(e) => setSpec({ ...spec, date_from: e.target.value })}
                      className="field-input w-full"
                    />
                  </Field>
                  <Field label="إلى تاريخ">
                    <input
                      type="date"
                      value={spec.date_to}
                      onChange={(e) => setSpec({ ...spec, date_to: e.target.value })}
                      className="field-input w-full"
                    />
                  </Field>
                </div>
                <div className="text-[10.5px]" style={{ color: "var(--text-muted)" }}>
                  الفترة تحدد الحركة والرصيد الافتتاحي والإقفال. الأرصدة الكلية (المستحق وأعمار الدين) تُحسب
                  دائماً من كل المستندات — حتى لا يظهر رصيد ناقص بسبب فلتر.
                </div>

                <Divider label="ترتيب الحركة" />
                <Toggle
                  checked={spec.sort === "desc"}
                  onChange={(v) => setSpec({ ...spec, sort: v ? "desc" : "asc" })}
                  label="الأحدث أولاً"
                  hint="الرصيد الجاري يبقى محسوباً زمنياً"
                />
                <Toggle
                  checked={spec.group_by === "month"}
                  onChange={(v) => setSpec({ ...spec, group_by: v ? "month" : "" })}
                  label="تجميع شهري"
                  hint="يفصل كل شهر في الكشف (الترتيب التصاعدي)"
                />
                <Toggle
                  checked={spec.hide_zero}
                  onChange={(v) => setSpec({ ...spec, hide_zero: v })}
                  label="إخفاء الحركات الصفرية"
                />
              </>
            )}

            {mode === "advanced" && tab === "sections" && (
              <>
                <div className="flex items-center gap-1.5">
                  <button
                    onClick={() => setSpec({ ...spec, sections: catalog.map((c) => c.key) })}
                    className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                  >
                    تحديد الكل
                  </button>
                  <button
                    onClick={() => setSpec({ ...spec, sections: [] })}
                    className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                  >
                    مسح
                  </button>
                  <button
                    onClick={() =>
                      setSpec({
                        ...spec,
                        sections: defaultsFor(kind),
                      })
                    }
                    className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                  >
                    الافتراضي
                  </button>
                </div>
                <div className="space-y-1">
                  {catalog.map((c) => (
                    <label
                      key={c.key}
                      className="flex items-center gap-2 px-2 py-1.5 rounded border"
                      style={{ borderColor: "var(--line)" }}
                    >
                      <input
                        type="checkbox"
                        checked={spec.sections.includes(c.key)}
                        onChange={() => toggleSection(c.key)}
                      />
                      <span className="text-[11.5px]">{c.label}</span>
                    </label>
                  ))}
                </div>
                {!spec.sections.length && (
                  <div className="ui-chip ui-chip-warn w-full justify-center">
                    اختر قسماً واحداً على الأقل
                  </div>
                )}

                {/* 2.9.5 — كشف خامات العميل: أي خامات، أي فترة، وتشمل تغطية المصنع ولا تشمل إنتاج المصنع */}
                {kind === "customer" && (
                  <div className="mt-2 rounded-lg border" style={{ borderColor: "var(--line)" }}>
                    <label
                      className="flex items-center gap-2 px-2.5 py-2 rounded-t-lg"
                      style={{ background: "color-mix(in srgb, var(--navy) 8%, transparent)" }}
                    >
                      <input
                        type="checkbox"
                        checked={spec.sections.includes("materials_consumption")}
                        onChange={() => toggleSection("materials_consumption")}
                      />
                      <span className="text-[11.5px] font-bold">استهلاك العميل من الخامات (خامة بخامة، لفترة)</span>
                      <span className="text-[10px] ms-auto" style={{ color: "var(--text-muted)" }}>
                        تشمل تغطية المصنع ولا تشمل إنتاج المصنع
                      </span>
                    </label>

                    {spec.sections.includes("materials_consumption") && (
                      <div className="p-2.5 space-y-2">
                        <div className="grid grid-cols-2 gap-2">
                          <Field label="من تاريخ (اختياري)">
                            <input
                              type="date"
                              value={spec.material_from}
                              onChange={(e) => setSpec({ ...spec, material_from: e.target.value })}
                              className="field-input w-full"
                            />
                          </Field>
                          <Field label="إلى تاريخ (اختياري)">
                            <input
                              type="date"
                              value={spec.material_to}
                              onChange={(e) => setSpec({ ...spec, material_to: e.target.value })}
                              className="field-input w-full"
                            />
                          </Field>
                        </div>
                        <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                          اترك التاريخين فارغين ليتبعا فترة الكشف نفسها.
                        </div>

                        <div className="flex items-center gap-1.5">
                          <input
                            value={matQuery}
                            onChange={(e) => setMatQuery(e.target.value)}
                            placeholder="ابحث باسم الخامة أو كودها"
                            className="field-input flex-1 text-[11px]"
                          />
                          <button
                            onClick={() =>
                              setSpec({ ...spec, material_ids: matOptions.map((m) => m.material_id) })
                            }
                            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                            title="تحديد كل الخامات التي لها حركة"
                          >
                            الكل
                          </button>
                          <button
                            onClick={() => setSpec({ ...spec, material_ids: [] })}
                            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                            title="بلا تحديد = كل الخامات"
                          >
                            لا شيء
                          </button>
                        </div>

                        <div className="max-h-48 overflow-y-auto space-y-1">
                          {matLoading && (
                            <div className="text-[11px] px-1" style={{ color: "var(--text-muted)" }}>
                              جارٍ تحميل خامات العميل…
                            </div>
                          )}
                          {!matLoading && !matOptions.length && (
                            <div className="text-[11px] px-1" style={{ color: "var(--text-muted)" }}>
                              لا استهلاك خامات مسجَّل لهذا العميل في هذه الفترة.
                            </div>
                          )}
                          {matOptions
                            .filter(
                              (m) =>
                                !matQuery.trim() ||
                                m.material_name.includes(matQuery.trim()) ||
                                m.material_code.toLowerCase().includes(matQuery.trim().toLowerCase()),
                            )
                            .map((m) => {
                              const on = spec.material_ids.includes(m.material_id);
                              return (
                                <label
                                  key={m.material_id}
                                  className="flex items-center gap-2 px-2 py-1 rounded border text-[11px]"
                                  style={{ borderColor: "var(--line)" }}
                                >
                                  <input
                                    type="checkbox"
                                    checked={on}
                                    onChange={() =>
                                      setSpec({
                                        ...spec,
                                        material_ids: on
                                          ? spec.material_ids.filter((x) => x !== m.material_id)
                                          : [...spec.material_ids, m.material_id],
                                      })
                                    }
                                  />
                                  <span className="font-bold">{m.material_name}</span>
                                  <span className="mono text-[10px]" style={{ color: "var(--text-muted)" }}>
                                    {m.material_code}
                                  </span>
                                  <span className="ms-auto mono text-[10.5px]">
                                    {fmtKg(m.actual_kg)} · {m.batch_count} باتش
                                  </span>
                                </label>
                              );
                            })}
                        </div>

                        <Toggle
                          checked={spec.material_detail}
                          onChange={(v) => setSpec({ ...spec, material_detail: v })}
                          label="إظهار التفصيل لكل باتش (تاريخ · أمر · كمية)"
                        />
                        <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                          {spec.material_ids.length
                            ? `سيُطبع ${spec.material_ids.length} خامة مختارة.`
                            : "بلا تحديد تُطبع كل الخامات التي لها حركة في الفترة."}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </>
            )}

            {mode === "advanced" && tab === "format" && (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="المنازل العشرية">
                    <select
                      value={spec.decimals}
                      onChange={(e) => setSpec({ ...spec, decimals: Number(e.target.value) })}
                      className="field-select w-full"
                    >
                      <option value={0}>0</option>
                      <option value={2}>2</option>
                      <option value={3}>3</option>
                      <option value={4}>4</option>
                    </select>
                  </Field>
                  <Field label="رمز العملة">
                    <input
                      value={spec.currency}
                      onChange={(e) => setSpec({ ...spec, currency: e.target.value })}
                      className="field-input w-full"
                    />
                  </Field>
                </div>
                <Toggle
                  checked={spec.show_opening}
                  onChange={(v) => setSpec({ ...spec, show_opening: v })}
                  label="إظهار الرصيد الافتتاحي"
                />
                <Toggle
                  checked={spec.show_running}
                  onChange={(v) => setSpec({ ...spec, show_running: v })}
                  label="عمود الرصيد الجاري"
                />
                <Toggle
                  checked={spec.show_details}
                  onChange={(v) => setSpec({ ...spec, show_details: v })}
                  label="سطر الوصف تحت كل حركة"
                />
                <Toggle
                  checked={spec.compact}
                  onChange={(v) => setSpec({ ...spec, compact: v })}
                  label="طباعة مضغوطة (توفير ورق)"
                />
                <Divider label="علامة مائية" />
                <Toggle
                  checked={spec.watermark}
                  onChange={(v) => setSpec({ ...spec, watermark: v })}
                  label="إظهار علامة مائية"
                  hint="مناسبة للمسودات والنسخ غير المعتمدة"
                />
                {spec.watermark && (
                  <Field label="نص العلامة المائية">
                    <input
                      value={spec.watermark_text}
                      onChange={(e) => setSpec({ ...spec, watermark_text: e.target.value })}
                      className="field-input w-full"
                    />
                  </Field>
                )}
              </>
            )}

            {mode === "advanced" && tab === "identity" && (
              <>
                <Field label="عنوان الكشف">
                  <input
                    value={spec.title}
                    onChange={(e) => setSpec({ ...spec, title: e.target.value })}
                    className="field-input w-full"
                  />
                </Field>
                <Field label="ملاحظات تُطبع أسفل الكشف" hint="كل سطر في سطر">
                  <textarea
                    rows={4}
                    value={spec.notes}
                    onChange={(e) => setSpec({ ...spec, notes: e.target.value })}
                    className="field-input w-full"
                    placeholder="مثال: يُرجى السداد خلال 30 يوماً من تاريخ الكشف."
                  />
                </Field>
                <Field label="سطر التذييل (بدل الاسم والفترة)">
                  <input
                    value={spec.footer_note}
                    onChange={(e) => setSpec({ ...spec, footer_note: e.target.value })}
                    className="field-input w-full"
                  />
                </Field>
                <Field label="نص الختم">
                  <input
                    value={spec.stamp}
                    onChange={(e) => setSpec({ ...spec, stamp: e.target.value })}
                    className="field-input w-full"
                    placeholder="مثال: كشف حساب معتمد"
                  />
                </Field>
                <Toggle
                  checked={spec.show_signatures}
                  onChange={(v) => setSpec({ ...spec, show_signatures: v })}
                  label="خطوط التوقيع"
                />
                {spec.show_signatures &&
                  spec.signatures.map((label, i) => (
                    <Field key={i} label={`توقيع ${i + 1}`}>
                      <input
                        value={label}
                        onChange={(e) => {
                          const next = [...spec.signatures];
                          next[i] = e.target.value;
                          setSpec({ ...spec, signatures: next });
                        }}
                        className="field-input w-full"
                      />
                    </Field>
                  ))}
              </>
            )}
          </div>
        </div>

        {/* ---------------- المعاينة ---------------- */}
        <div className="scada-panel flex flex-col min-h-0 overflow-hidden">
          <div className="scada-panel-header">
            <span className="flex items-center gap-1.5">
              <Eye className="w-3.5 h-3.5" /> معاينة الطباعة (A4)
            </span>
            <span className="text-[10px] font-normal opacity-80">
              {spec.date_from || "البداية"} ← {spec.date_to || "الآن"} · {spec.sections.length} قسم · A4
            </span>
          </div>
          <div className="relative flex-1 min-h-0 bg-slate-200/40">
            {err && (
              <div className="absolute inset-x-0 top-0 z-10 px-3 py-2 text-[11px] bg-rose-500/15 text-rose-300 border-b border-rose-500/30">
                {err}
              </div>
            )}
            {busy && (
              <div className="absolute top-2 left-2 z-10 ui-chip ui-chip-warn">
                <RefreshCw className="w-3 h-3 animate-spin" /> جارٍ التوليد…
              </div>
            )}
            {html ? (
              <iframe
                ref={frameRef}
                title="معاينة كشف الحساب"
                srcDoc={html}
                className="w-full h-full bg-white"
                style={{ border: 0 }}
              />
            ) : (
              <div
                className="h-full flex items-center justify-center text-[11.5px]"
                style={{ color: "var(--text-muted)" }}
              >
                اختر الخيارات — ستظهر الورقة هنا بنفس شكل الطباعة
              </div>
            )}
          </div>
        </div>
      </div>
    </Shell>
  );
};

const defaultCustomer = [
  "summary",
  "period",
  "aging",
  "ledger",
  "sales_invoices",
  "sales_returns",
  "toll_invoices",
  "materials",
];
const defaultSupplier = ["summary", "period", "aging", "ledger", "receipts", "payments"];

const defaultsFor = (kind: Kind): string[] =>
  kind === "customer" ? [...defaultCustomer] : [...defaultSupplier];

const Shell: React.FC<{
  title: string;
  subtitle?: string;
  actions?: React.ReactNode;
  onClose?: () => void;
  children: React.ReactNode;
}> = ({ title, subtitle, actions, onClose, children }) => (
  <div className="fixed inset-0 z-[80] flex items-stretch justify-center p-2" role="dialog" aria-modal="true">
    <div className="absolute inset-0 bg-slate-950/70 backdrop-blur-sm" onClick={onClose} />
    <div
      className="relative w-full max-w-[1500px] flex flex-col rounded-2xl border shadow-2xl overflow-hidden"
      style={{ background: "var(--surface)", borderColor: "var(--line)" }}
    >
      <div
        className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b"
        style={{ borderColor: "var(--line)" }}
      >
        <div className="min-w-0">
          <div className="font-extrabold text-[13px] truncate">{title}</div>
          {subtitle && (
            <div className="text-[10.5px] truncate" style={{ color: "var(--text-muted)" }}>
              {subtitle}
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {actions}
          <button onClick={onClose} className="hmi-btn hmi-btn-neutral hmi-btn-sm" title="إغلاق">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
      <div className="flex-1 min-h-0 flex flex-col p-2 gap-2">{children}</div>
    </div>
  </div>
);

const Field: React.FC<{ label: string; hint?: string; children: React.ReactNode }> = ({
  label,
  hint,
  children,
}) => (
  <label className="block min-w-0">
    <span className="block mb-0.5 text-[10px]" style={{ color: "var(--text-muted)" }}>
      {label}
      {hint ? <span className="opacity-70"> — {hint}</span> : null}
    </span>
    {children}
  </label>
);

const Toggle: React.FC<{
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  hint?: string;
}> = ({ checked, onChange, label, hint }) => (
  <label className="flex items-start gap-2 cursor-pointer">
    <input
      type="checkbox"
      checked={checked}
      onChange={(e) => onChange(e.target.checked)}
      className="mt-0.5"
    />
    <span className="min-w-0">
      <span className="block text-[11.5px]">{label}</span>
      {hint && (
        <span className="block text-[9.5px]" style={{ color: "var(--text-muted)" }}>
          {hint}
        </span>
      )}
    </span>
  </label>
);

const Divider: React.FC<{ label: string }> = ({ label }) => (
  <div className="flex items-center gap-2 pt-1">
    <span className="text-[10px] font-bold" style={{ color: "var(--text-muted)" }}>
      {label}
    </span>
    <span className="flex-1 border-t" style={{ borderColor: "var(--line)" }} />
  </div>
);
