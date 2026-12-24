import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  Droplets,
  Gauge,
  Layers,
  RefreshCw,
  RotateCcw,
  Settings2,
  ShieldAlert,
  Sliders,
  Timer,
  X,
} from "lucide-react";
import { apiGet, apiPost } from "../api";
import { numLocale } from "../format";

/**
 * الإعدادات المتقدمة لشاشة الخط — **نفس مفاتيح شاشة الـ HMI** في نافذة واحدة.
 *
 * الكتالوج يأتي من الخادم (`/api/plc/operator-settings`) — أسماء وحدود ووحدات في مكان
 * واحد، والقيم الحية من `values` (بث حالة الـ PLC). لا تكرار: كل مفتاح يظهر هنا فقط،
 * وشاشة الخط الحية تحمل لوحة المفاتيح الأساسية وحدها.
 */

type Kind = "toggle" | "number" | "action" | "stat" | "sensor";

/**
 * 2.11.5 — نتيجة تشخيص حقن الزيت كما يعيدها الخادم.
 *
 * `checks` مرتّبة من التركيبة إلى الفولت، و`verdict` حكم واحد: سليم / تنبيه / الزيت
 * لن يُضخ. `can_apply` يعني أن الإصلاح ممكن من هذه الشاشة عبر مسار الأوامر المُدقَّق.
 */
interface OilDosingCheck {
  key: string;
  ok: boolean;
  blocked: boolean;
  title_ar: string;
  detail_ar: string;
}

interface OilDosingDiagnosis {
  verdict: "OK" | "WARN" | "BLOCKED";
  summary_ar: string;
  next_step_ar: string;
  can_apply: boolean;
  live: boolean;
  checks: OilDosingCheck[];
  recipe: {
    oil_enabled: boolean;
    oil_kg: number;
    oil_liters: number;
    oil_duration_s: number;
    oil_delay_s: number;
    oil_pump_lps: number;
    calibrated: boolean;
    items: Array<{
      material_id: number;
      code: string;
      name: string;
      bucket: string;
      kg_per_batch: number;
      looks_like_oil: boolean;
    }>;
    suspected_oil_items: Array<{ material_id: number; name: string; kg_per_batch: number }>;
  };
  plc: Record<string, any> | null;
}

interface Item {
  kind: Kind;
  symbol: string;
  label_ar: string;
  hint_ar?: string;
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
  off_ar?: string;
  on_ar?: string;
  format?: string;
  requires?: string;
}

interface Group {
  key: string;
  title_ar: string;
  hint_ar?: string;
  items: Item[];
}

interface Catalog {
  groups: Group[];
  note_ar?: string;
}

interface Props {
  values: Record<string, any>;
  isLive: boolean;
  allowWrite: boolean;
  canApproveWeight: boolean;
  runCmd: (symbol: string, value: boolean | number, label: string) => void;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  onClose: () => void;
}

const GROUP_ICONS: Record<string, any> = {
  batch: Layers,
  weights: Gauge,
  inflight: Sliders,
  timers: Timer,
  protection: ShieldAlert,
  oil: Droplets,
};

const fmt = (v: any, unit?: string) => {
  if (v === null || v === undefined || v === "") return "---";
  const n = Number(v);
  const text = Number.isFinite(n) ? n.toLocaleString(numLocale(), { maximumFractionDigits: 3 }) : String(v);
  return unit ? `${text} ${unit}` : text;
};

export const PlcAdvancedPanel: React.FC<Props> = ({
  values: v,
  isLive,
  allowWrite,
  canApproveWeight,
  runCmd,
  notify,
  onClose,
}) => {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<string>("batch");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [oil, setOil] = useState<any>(null);
  /**
   * 2.11.5 — تشخيص حقن الزيت: السلسلة كاملة من تصنيف الخامة في المخزن إلى
   * مفتاح الزيت في وحدة التحكم. يُسحب عند فتح تبويب الزيت فقط.
   */
  const [oilDiag, setOilDiag] = useState<OilDosingDiagnosis | null>(null);
  const [oilDiagErr, setOilDiagErr] = useState<string | null>(null);
  const [oilBusy, setOilBusy] = useState(false);
  const [oilConfirm, setOilConfirm] = useState(false);
  const [weight, setWeight] = useState<any>(null);
  const [weightDraft, setWeightDraft] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    apiGet<Catalog>("/api/plc/operator-settings")
      .then((c) => {
        if (cancelled) return;
        setCatalog(c);
        if (c.groups?.length && !c.groups.some((g) => g.key === "batch")) setTab(c.groups[0].key);
      })
      .catch((e) => !cancelled && setErr(e?.message || "تعذّر تحميل الإعدادات"));
    apiGet<any>("/api/plc/oil-pump")
      .then((r) => !cancelled && setOil(r))
      .catch(() => {
        /* أرقام المعايرة تبقى مخفية إن لم تتوفر */
      });
    apiGet<any>("/api/plc/batch-weight")
      .then((r) => !cancelled && setWeight(r))
      .catch(() => !cancelled && setWeight(null));
    return () => {
      cancelled = true;
    };
  }, []);

  /**
   * 2.11.5 — تشخيص الزيت يُسحب عند فتح تبويب «إضافة الزيت»، ويُعاد بعد كل إصلاح.
   * الفحوص الخمسة تأتي من الخادم مرتّبة، فلا تجتهد الواجهة في تخمين السبب.
   */
  const loadOilDiag = useCallback(async () => {
    try {
      const d = await apiGet<OilDosingDiagnosis>("/api/plc/oil-dosing/diagnose");
      setOilDiag(d);
      setOilDiagErr(null);
    } catch (e: any) {
      setOilDiagErr(e?.message || "تعذّر تشخيص مسار الزيت");
    }
  }, []);

  useEffect(() => {
    if (tab === "oil") void loadOilDiag();
  }, [tab, loadOilDiag]);

  /** إعادة كتابة إعدادات الزيت على وحدة التحكم من أمر التشغيل (مسار مُدقَّق). */
  const applyOilSettings = async () => {
    if (oilBusy) return;
    setOilBusy(true);
    try {
      const res = await apiPost<any>("/api/plc/oil-dosing/apply", { confirmed_critical: true });
      notify(res?.message_ar || "تم تطبيق إعدادات الزيت", "success");
      setOilConfirm(false);
      await loadOilDiag();
    } catch (e: any) {
      notify(e?.message || "لم تُطبَّق إعدادات الزيت", "error");
    } finally {
      setOilBusy(false);
    }
  };

  /** تعليم الخامات المشتبه بها كسوائل — الإصلاح الجذري لسبب «لم تتعرف على الزيت». */
  const classifySuspectedOil = async () => {
    const ids = (oilDiag?.recipe.suspected_oil_items || []).map((i) => i.material_id);
    if (!ids.length || oilBusy) return;
    setOilBusy(true);
    try {
      const res = await apiPost<any>("/api/plc/oil-dosing/classify", {
        material_ids: ids,
        confirmed: true,
      });
      notify(res?.message_ar || "تم تصحيح التصنيف", "success");
      await loadOilDiag();
    } catch (e: any) {
      notify(e?.message || "لم يُصحَّح التصنيف", "error");
    } finally {
      setOilBusy(false);
    }
  };

  const groups = catalog?.groups || [];
  const active = useMemo(() => groups.find((g) => g.key === tab) || groups[0], [groups, tab]);

  const writeNumber = (item: Item) => {
    const raw = drafts[item.symbol];
    if (raw === undefined || raw === "") return;
    const num = Number(raw);
    if (!Number.isFinite(num)) {
      notify("أدخل رقماً صحيحاً", "error");
      return;
    }
    if (item.min !== undefined && num < item.min) {
      notify(`${item.label_ar}: أقل قيمة مسموحة ${item.min}`, "error");
      return;
    }
    if (item.max !== undefined && num > item.max) {
      notify(`${item.label_ar}: أعلى قيمة مسموحة ${item.max}`, "error");
      return;
    }
    runCmd(item.symbol, num, `ضبط ${item.label_ar} على ${num}${item.unit ? ` ${item.unit}` : ""}`);
    setDrafts((d) => ({ ...d, [item.symbol]: "" }));
  };

  const approveWeight = async () => {
    const w = Number(weightDraft);
    if (!w || w < 5 || w > 2000) {
      notify("أدخل وزناً صحيحاً للباتشة بين 5 و2000 كجم", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/plc/batch-weight", { weight_kg: w });
      notify(res.message_ar, "success");
      const fresh = await apiGet<any>("/api/plc/batch-weight").catch(() => null);
      setWeight(fresh);
      setWeightDraft("");
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const renderToggle = (item: Item) => {
    const on = !!v[item.symbol];
    return (
      <div key={item.symbol} className="rounded-lg border p-2" style={{ borderColor: "var(--line)" }}>
        <div className="flex items-center justify-between gap-2 mb-1.5">
          <span className="text-[11.5px] font-bold">{item.label_ar}</span>
          <span
            className="font-mono text-[9.5px] px-1.5 py-0.5 rounded"
            style={{
              background: !isLive ? "rgba(100,116,139,.2)" : on ? "rgba(16,185,129,.18)" : "rgba(148,163,184,.18)",
              color: !isLive ? "#94a3b8" : on ? "#34d399" : "#cbd5e1",
            }}
          >
            {!isLive ? "---" : on ? item.on_ar || "مفعّل" : item.off_ar || "مغلق"}
          </span>
        </div>
        <div
          className="grid grid-cols-2 rounded-md border overflow-hidden"
          style={{ borderColor: "var(--line)" }}
          role="group"
          aria-label={item.label_ar}
        >
          <button
            type="button"
            disabled={!allowWrite || !isLive}
            onClick={() => on && runCmd(item.symbol, false, `${item.label_ar}: ${item.off_ar || "إيقاف"}`)}
            className={`py-1.5 text-[10.5px] font-bold transition-colors disabled:opacity-45 ${
              !on && isLive ? "bg-slate-500/25 text-slate-100" : "text-slate-400"
            }`}
          >
            {item.off_ar || "مغلق"}
          </button>
          <button
            type="button"
            disabled={!allowWrite || !isLive}
            onClick={() => !on && runCmd(item.symbol, true, `${item.label_ar}: ${item.on_ar || "تشغيل"}`)}
            className={`py-1.5 text-[10.5px] font-bold transition-colors disabled:opacity-45 ${
              on && isLive ? "bg-emerald-500/25 text-emerald-200" : "text-slate-400"
            }`}
          >
            {item.on_ar || "مفتوح"}
          </button>
        </div>
        {item.hint_ar && (
          <div className="mt-1 text-[9px] leading-snug" style={{ color: "var(--text-muted)" }}>
            {item.hint_ar}
          </div>
        )}
      </div>
    );
  };

  const renderNumber = (item: Item) => {
    const current = v[item.symbol];
    const draft = drafts[item.symbol] ?? "";
    return (
      <div key={item.symbol} className="rounded-lg border p-2" style={{ borderColor: "var(--line)" }}>
        <div className="flex items-center justify-between gap-2 mb-1">
          <span className="text-[11.5px] font-bold">{item.label_ar}</span>
          <span className="font-mono text-[10.5px]" style={{ color: "var(--text-muted)" }}>
            الآن: {fmt(current, item.unit)}
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          <input
            type="number"
            dir="ltr"
            inputMode="decimal"
            min={item.min}
            max={item.max}
            step={item.step ?? 1}
            value={draft}
            placeholder={isLive ? String(current ?? "") : "---"}
            onChange={(e) => setDrafts((d) => ({ ...d, [item.symbol]: e.target.value }))}
            onKeyDown={(e) => {
              if (e.key === "Enter") writeNumber(item);
            }}
            className="field-input w-full numeric"
          />
          <button
            disabled={!allowWrite || !isLive || draft === ""}
            onClick={() => writeNumber(item)}
            className="hmi-btn hmi-btn-amber hmi-btn-sm shrink-0"
            title="كتابة القيمة على وحدة التحكم ثم قراءتها للتأكيد"
          >
            كتابة
          </button>
        </div>
        <div className="mt-1 flex items-center justify-between text-[9px]" style={{ color: "var(--text-muted)" }}>
          <span>{item.unit ? `الوحدة: ${item.unit}` : "بدون وحدة"}</span>
          <span dir="ltr">
            {item.min !== undefined ? `${item.min} .. ${item.max}` : ""}
          </span>
        </div>
      </div>
    );
  };

  const renderAction = (item: Item) => (
    <button
      key={item.symbol}
      disabled={!allowWrite || !isLive}
      onClick={() => runCmd(item.symbol, true, item.label_ar)}
      className="hmi-btn hmi-btn-neutral w-full justify-start"
      title={item.hint_ar || item.label_ar}
    >
      <RotateCcw className="w-3.5 h-3.5 opacity-70" />
      <span className="truncate">{item.label_ar}</span>
    </button>
  );

  const renderStat = (item: Item) => {
    const raw = v[item.symbol];
    const lamp = item.format === "lamp";
    return (
      <div
        key={item.symbol}
        className="rounded-lg border px-2 py-1.5 flex items-center justify-between gap-2"
        style={{ borderColor: "var(--line)" }}
      >
        <span className="text-[11px]">{item.label_ar}</span>
        <span
          className="font-mono text-[11.5px] font-bold"
          style={{
            color: !isLive
              ? "var(--text-muted)"
              : lamp
                ? raw
                  ? "#34d399"
                  : "#94a3b8"
                : "var(--text)",
          }}
        >
          {!isLive ? "---" : lamp ? (raw ? "مكتمل" : "جاري") : fmt(raw, item.unit)}
        </span>
      </div>
    );
  };

  const renderSensor = (item: Item) => {
    const used = item.requires ? !!v[item.requires] : true;
    const on = !!v[item.symbol];
    return (
      <div
        key={item.symbol}
        className="rounded-lg border px-2 py-1.5 flex items-center justify-between gap-2"
        style={{ borderColor: "var(--line)", opacity: used ? 1 : 0.55 }}
      >
        <span className="text-[11px]">{item.label_ar}</span>
        <span className="flex items-center gap-1.5">
          {!used && <span className="text-[9px] px-1 rounded bg-slate-500/20 text-slate-300">غير مستخدم</span>}
          <span
            className="w-2 h-2 rounded-full"
            style={{ background: !isLive ? "#64748b" : on ? "#34d399" : "#f43f5e" }}
          />
          <span className="font-mono text-[10.5px] w-9 text-left" dir="ltr">
            {!isLive ? "---" : on ? "24V" : "0V"}
          </span>
        </span>
      </div>
    );
  };

  return (
    <div className="fixed inset-0 z-[85] flex items-center justify-center p-2" role="dialog" aria-modal="true">
      <div className="absolute inset-0 bg-slate-950/75 backdrop-blur-sm" onClick={onClose} />
      <div
        className="relative w-full max-w-[1180px] max-h-[92vh] flex flex-col rounded-2xl border shadow-2xl overflow-hidden"
        style={{ background: "var(--surface)", borderColor: "var(--line)" }}
      >
        <div
          className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b"
          style={{ borderColor: "var(--line)" }}
        >
          <div className="flex items-center gap-2 min-w-0">
            <Settings2 className="w-4 h-4 text-amber-400 shrink-0" />
            <div className="min-w-0">
              <div className="text-[13px] font-extrabold truncate">الإعدادات المتقدمة — مفاتيح وحدة التحكم</div>
              <div className="text-[10px]" style={{ color: "var(--text-muted)" }}>
                نفس إعدادات شاشة الـ HMI: الباتشات · التفعيل التكميلي · الأوزان · الأزمنة · قطبية الحمايات · الحساسات · الزيت
              </div>
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <span
              className={`ui-chip ${allowWrite && isLive ? "ui-chip-ok" : "ui-chip-warn"}`}
              title={allowWrite ? "الكتابة مسموحة" : "مراقبة فقط — لا يمكن الكتابة"}
            >
              {!isLive ? "غير متصل" : allowWrite ? "كتابة مسموحة" : "قراءة فقط"}
            </span>
            <button onClick={onClose} className="hmi-btn hmi-btn-neutral hmi-btn-sm" title="إغلاق">
              <X className="w-3.5 h-3.5" /> إغلاق
            </button>
          </div>
        </div>

        <div className="ui-tabs px-2 pt-2 overflow-x-auto">
          {groups.map((g) => {
            const Icon = GROUP_ICONS[g.key] || Settings2;
            return (
              <button
                key={g.key}
                onClick={() => setTab(g.key)}
                className={`ui-tab ${active?.key === g.key ? "ui-tab-active" : ""}`}
                title={g.hint_ar}
              >
                <Icon className="w-3.5 h-3.5" /> {g.title_ar}
              </button>
            );
          })}
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-2.5 space-y-2">
          {err && <div className="ui-chip ui-chip-err w-full justify-center">{err}</div>}

          {active?.key === "batch" && (
            <div className="rounded-lg border p-2 space-y-2" style={{ borderColor: "var(--line)" }}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11.5px] font-bold">وزن الباتشة المعتمد</span>
                <span className="font-mono text-[10.5px]" style={{ color: "var(--text-muted)" }}>
                  {weight?.weight_kg ? `${Number(weight.weight_kg).toFixed(1)} كجم` : "لم يُعتمد"}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <input
                  type="number"
                  dir="ltr"
                  min={5}
                  max={2000}
                  step="0.1"
                  inputMode="decimal"
                  placeholder="كجم"
                  value={weightDraft}
                  onChange={(e) => setWeightDraft(e.target.value)}
                  className="field-input w-full numeric"
                />
                <button
                  disabled={!canApproveWeight || !allowWrite || busy}
                  onClick={approveWeight}
                  className="hmi-btn hmi-btn-amber hmi-btn-sm shrink-0"
                  title="يكتب الوزن المستهدف في وحدة التحكم ويُسجَّل باسمك ووقتك"
                >
                  <CheckCircle2 className="w-3.5 h-3.5" /> اعتماد
                </button>
              </div>
              <div className="text-[9.5px]" style={{ color: "var(--text-muted)" }}>
                {weight?.updated_by
                  ? `آخر اعتماد: ${weight.updated_by} — ${weight.updated_at || ""}`
                  : "الوزن المستهدف يُعتمد مرة واحدة ويُسجَّل باسم من اعتمده."}
              </div>
            </div>
          )}

          {active && (
            <div className="text-[10px] leading-snug" style={{ color: "var(--text-muted)" }}>
              {active.hint_ar}
            </div>
          )}

          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
            {(active?.items || []).map((item) => {
              switch (item.kind) {
                case "toggle":
                  return renderToggle(item);
                case "number":
                  return renderNumber(item);
                case "action":
                  return renderAction(item);
                case "sensor":
                  return renderSensor(item);
                default:
                  return renderStat(item);
              }
            })}
          </div>

          {active?.key === "oil" && oil && (
            <div className="rounded-lg border p-2" style={{ borderColor: "var(--line)" }}>
              <div className="text-[11.5px] font-bold mb-1">أرقام معايرة الطلمبة (هندسية — للقراءة فقط)</div>
              <div className="grid grid-cols-3 gap-2 text-center">
                <div>
                  <div className="text-[9.5px]" style={{ color: "var(--text-muted)" }}>المعدل</div>
                  <div className="font-mono text-[12px]" dir="ltr">{Number(oil.oil_pump_lps).toFixed(2)} L/s</div>
                </div>
                <div>
                  <div className="text-[9.5px]" style={{ color: "var(--text-muted)" }}>تأخير الرش</div>
                  <div className="font-mono text-[12px]" dir="ltr">{oil.oil_start_delay_s} s</div>
                </div>
                <div>
                  <div className="text-[9.5px]" style={{ color: "var(--text-muted)" }}>الكثافة</div>
                  <div className="font-mono text-[12px]" dir="ltr">{Number(oil.oil_density_kg_l).toFixed(2)} kg/L</div>
                </div>
              </div>
              <div className="mt-1 text-[9px]" style={{ color: "var(--text-muted)" }}>
                تُضبط من شاشة المعايرة (صلاحية هندسية). هنا تُفعّل/تُوقف إضافة الزيت وتُضبط مدتها فقط.
              </div>
            </div>
          )}

          {/* 2.11.5 — تشخيص حقن الزيت: سبب واحد واضح بدل صمت. */}
          {active?.key === "oil" && (
            <div className="rounded-lg border p-2 space-y-1.5" style={{ borderColor: "var(--line)" }}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11.5px] font-bold inline-flex items-center gap-1.5">
                  <Droplets className="w-3.5 h-3.5 text-amber-400" /> تشخيص حقن الزيت
                </span>
                <button
                  onClick={() => void loadOilDiag()}
                  className="hmi-btn hmi-btn-neutral hmi-btn-sm"
                  title="إعادة فحص السلسلة: التركيبة ← المعايرة ← وحدة التحكم ← الحماية"
                >
                  <RefreshCw className="w-3 h-3" /> فحص
                </button>
              </div>

              {oilDiagErr && (
                <div className="rounded border border-red-500/50 bg-red-500/10 px-2 py-1 text-[10.5px] text-red-300">
                  {oilDiagErr}
                </div>
              )}

              {!oilDiag && !oilDiagErr && (
                <div className="text-[10.5px]" style={{ color: "var(--text-muted)" }}>
                  جاري فحص مسار الزيت…
                </div>
              )}

              {oilDiag && (
                <>
                  <div
                    className={`rounded px-2 py-1 text-[10.5px] leading-snug border ${
                      oilDiag.verdict === "OK"
                        ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-300"
                        : oilDiag.verdict === "WARN"
                        ? "border-amber-500/50 bg-amber-500/10 text-amber-300"
                        : "border-red-500/50 bg-red-500/10 text-red-300"
                    }`}
                  >
                    <b>
                      {oilDiag.verdict === "OK"
                        ? "مسار الزيت سليم"
                        : oilDiag.verdict === "WARN"
                        ? "تنبيه على مسار الزيت"
                        : "الزيت لن يُضخ"}
                    </b>{" "}
                    — {oilDiag.summary_ar}
                  </div>

                  <ul className="space-y-0.5">
                    {oilDiag.checks.map((c) => (
                      <li key={c.key} className="flex items-start gap-1.5 text-[10px] leading-snug">
                        <span className={c.ok ? "text-emerald-400" : "text-red-400"}>
                          {c.ok ? "✓" : "✕"}
                        </span>
                        <span className={c.ok ? "" : "font-bold"} style={c.ok ? { color: "var(--text-muted)" } : undefined}>
                          {c.title_ar}
                          {c.ok ? "" : ` — ${c.detail_ar}`}
                        </span>
                      </li>
                    ))}
                  </ul>

                  {oilDiag.recipe.oil_enabled && (
                    <div className="font-mono text-[10px]" dir="ltr" style={{ color: "var(--text-muted)" }}>
                      {Number(oilDiag.recipe.oil_kg).toFixed(3)} kg ≈{" "}
                      {Number(oilDiag.recipe.oil_liters).toFixed(3)} L → {oilDiag.recipe.oil_duration_s} s @ +
                      {oilDiag.recipe.oil_delay_s} s
                    </div>
                  )}

                  {oilDiag.next_step_ar && oilDiag.verdict !== "OK" && (
                    <div className="text-[10px] font-bold leading-snug">الخطوة: {oilDiag.next_step_ar}</div>
                  )}

                  {!!oilDiag.recipe.suspected_oil_items?.length && (
                    <button
                      disabled={!allowWrite || oilBusy}
                      onClick={() => void classifySuspectedOil()}
                      className="hmi-btn hmi-btn-amber hmi-btn-sm w-full"
                      title="يعلّم الخامات التي تبدو زيوتاً كـ«زيت/سائل» في بطاقة الصنف — سبب عدم تعرّف النظام على الزيت"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" /> معالجة تصنيف الزيت (
                      {oilDiag.recipe.suspected_oil_items.length})
                    </button>
                  )}

                  {oilDiag.can_apply && (
                    <>
                      <label className="flex items-start gap-1.5 text-[10px] leading-snug cursor-pointer">
                        <input
                          type="checkbox"
                          checked={oilConfirm}
                          onChange={(e) => setOilConfirm(e.target.checked)}
                          className="mt-0.5"
                        />
                        <span>
                          أكّد أن الكتابة ستغيّر توقيت ضخ الزيت داخل الخلاط (مفتاح الزيت + المدة + التأخير).
                        </span>
                      </label>
                      <button
                        disabled={!allowWrite || oilBusy || !oilConfirm}
                        onClick={() => void applyOilSettings()}
                        className="hmi-btn hmi-btn-amber hmi-btn-sm w-full"
                        title="يكتب CFG_OIL_EN و OIL_DUR_SP و OIL_DLY_SP من أمر التشغيل النشط بقراءة تأكيد"
                      >
                        <Droplets className="w-3.5 h-3.5" /> تطبيق إعدادات الزيت على وحدة التحكم
                      </button>
                    </>
                  )}

                  {!oilDiag.live && (
                    <div className="text-[9.5px]" style={{ color: "var(--text-muted)" }}>
                      الوسوم غير مقروءة الآن — التشخيص من قاعدة البيانات فقط بلا حكم على وحدة التحكم.
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {catalog?.note_ar && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[10px] text-amber-300">
              {catalog.note_ar}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
