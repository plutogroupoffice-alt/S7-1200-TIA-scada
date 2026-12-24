import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BadgeCheck,
  Boxes,
  CheckCircle2,
  Factory,
  FlaskConical,
  Handshake,
  Layers,
  Loader2,
  Search,
  ShieldCheck,
  Truck,
  X,
} from "lucide-react";

import { apiGet, apiPost } from "../api";
import { numLocale } from "../format";

/**
 * مُركِّب أمر الشغل الوحيد في النظام.
 *
 * 2.0.0 — «شاشة واحدة لكل وظيفة»:
 * - قرار واحد في البداية: **للمصنع** أم **لحساب الغير** (لا نموذجين ولا تركيبتين).
 * - التركيبة تُقرأ من **سجل التركيبات القياسية المعتمدة وسجل الإصدارات** فقط — نفس الجدول
 *   الذي يُدار في شاشة التركيبات (F3). لا تركيبة خاصة بعميل ولا إدخال في مكان آخر.
 * - قبل الإصدار يظهر جدول تغطية لكل خامة: مطلوب / أمانة العميل / مخزون المصنع / عجز،
 *   وسياسة التغطية تُحسم هنا وتُحفظ على الأمر — لا تُكتشف أثناء التشغيل.
 */

type Scope = "PLANT" | "TOLL";

interface Item {
  material_id: number | null;
  material_code: string;
  material_name: string;
  qty_per_batch_kg: number;
  percentage: number | null;
  dosing_type: string;
  plant_stock_kg: number;
}

interface CatalogRecipe {
  scope: Scope;
  id: number;
  code: string;
  name: string;
  status: string;
  version_no: number;
  batch_size_kg: number;
  mix_time_s: number;
  oil_enabled: boolean;
  fee_per_ton: number;
  customer_id: number | null;
  customer_name: string;
  items: Item[];
}

interface CoverageLine {
  material_id: number | null;
  material_name: string;
  material_code: string;
  required_kg: number;
  plant_stock_kg: number;
  customer_balance_kg: number | null;
  covered_kg: number;
  covered_from_customer_kg?: number;
  covered_from_plant_kg?: number;
  shortfall_kg: number;
  after_kg: number;
  status: string;
  dosing_type: string;
  has_trust_account?: boolean;
}

interface Coverage {
  scope: Scope;
  policy: string;
  policy_label: string;
  qty_kg: number;
  batch_size_kg: number;
  batches: number;
  source_label: string;
  recipe_code?: string;
  recipe_version_no?: number;
  lines: CoverageLine[];
  totals: { required_kg: number; covered_kg: number; shortfall_kg: number; lines_total: number; lines_short: number };
  verdict: "OK" | "SHORTFALL" | "BLOCKED";
}

interface Party {
  id: number;
  name: string;
  code: string;
  is_toll?: boolean;
}

interface Policy {
  scope: Scope;
  key: string;
  label_ar: string;
  effect_ar: string;
}

interface Props {
  open: boolean;
  onClose: () => void;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  /** النطاق المبدئي (شاشة الغير تفتحه على TOLL) */
  initialScope?: Scope;
  initialCustomerId?: number | null;
  onCreated?: (result: any) => void;
  canManagePlant?: boolean;
  canManageToll?: boolean;
}

const fmt = (value: number | null | undefined, digits = 2) =>
  Number(value || 0).toLocaleString(numLocale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });

const STEPS = ["النطاق والعميل", "التركيبة القياسية", "الكمية والتغطية"] as const;

export const WorkOrderComposer: React.FC<Props> = ({
  open,
  onClose,
  notify,
  initialScope = "PLANT",
  initialCustomerId = null,
  onCreated,
  canManagePlant = true,
  canManageToll = true,
}) => {
  const [step, setStep] = useState(0);
  const [scope, setScope] = useState<Scope>(initialScope);
  const [customerId, setCustomerId] = useState<number | null>(initialCustomerId);
  const [customers, setCustomers] = useState<Party[]>([]);
  /** سجل واحد للتركيبات — للمصنع وللغير */
  const [recipes, setRecipes] = useState<CatalogRecipe[]>([]);
  const [loadingRecipes, setLoadingRecipes] = useState(false);
  const [search, setSearch] = useState("");
  const [recipe, setRecipe] = useState<CatalogRecipe | null>(null);
  const [qty, setQty] = useState("1000");
  const [batchSize, setBatchSize] = useState("");
  const [policies, setPolicies] = useState<Policy[]>([]);
  const [policy, setPolicy] = useState<string>(initialScope === "TOLL" ? "CUSTOMER_ONLY" : "CHECK_STOCK");
  const [feePerKg, setFeePerKg] = useState("");
  const [coverage, setCoverage] = useState<Coverage | null>(null);
  const [coverageBusy, setCoverageBusy] = useState(false);
  const [coverageError, setCoverageError] = useState<string>("");
  const [technician, setTechnician] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<any>(null);
  /** رقم آخر طلب تغطية — يمنع أن يكتب ردّ قديم فوق نتيجة أحدث */
  const coverageSeq = useRef(0);

  /* ------------------------------------------------------------------ open */
  useEffect(() => {
    if (!open) return;
    setStep(0);
    setScope(initialScope);
    setCustomerId(initialCustomerId);
    setRecipe(null);
    setResult(null);
    setCoverage(null);
    setNotes("");
    setTechnician("");
    setQty("1000");
    setBatchSize("");
    setFeePerKg("");
    setSearch("");
    setPolicy(initialScope === "TOLL" ? "CUSTOMER_ONLY" : "CHECK_STOCK");
  }, [open, initialScope, initialCustomerId]);

  /* ------------------------------------------------------- customers/recipes */
  useEffect(() => {
    if (!open) return;
    apiGet<Party[]>(scope === "TOLL" ? "/api/toll/customers" : "/api/parties/customers")
      .then((rows) => setCustomers(Array.isArray(rows) ? rows : []))
      .catch(() => setCustomers([]));
  }, [open, scope]);

  useEffect(() => {
    if (!open) return;
    apiGet<Policy[]>("/api/catalog/policies")
      .then((rows) => setPolicies(rows))
      .catch(() => setPolicies([]));
  }, [open]);

  /** آخر أجر تصنيع لنفس العميل — اقتراحاً لا إلزاماً */
  useEffect(() => {
    if (!open || scope !== "TOLL" || !customerId) return;
    apiGet<any[]>(`/api/toll/work-orders?customer_id=${customerId}&limit=1`)
      .then((rows) => {
        const last = Array.isArray(rows) ? rows[0] : null;
        if (last && Number(last.fee_per_kg) > 0) setFeePerKg(String(Number(last.fee_per_kg)));
      })
      .catch(() => undefined);
  }, [open, scope, customerId]);

  const loadRecipes = useCallback(() => {
    if (!open) return;
    setLoadingRecipes(true);
    // نفس المصدر في النطاقين: سجل التركيبات القياسية المعتمدة وإصداراتها
    apiGet<{ plant: CatalogRecipe[]; toll: CatalogRecipe[] }>("/api/catalog/recipes?scope=PLANT")
      .then((data) => setRecipes((data.plant || []).filter((r) => r.status === "APPROVED")))
      .catch(() => setRecipes([]))
      .finally(() => setLoadingRecipes(false));
  }, [open]);

  useEffect(() => {
    if (!open || step !== 1) return;
    loadRecipes();
  }, [open, step, loadRecipes]);

  const filteredRecipes = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return recipes;
    return recipes.filter(
      (r) => r.name.toLowerCase().includes(term) || r.code.toLowerCase().includes(term),
    );
  }, [recipes, search]);

  const scopePolicies = useMemo(() => policies.filter((p) => p.scope === scope), [policies, scope]);

  useEffect(() => {
    const fallback = scope === "TOLL" ? "CUSTOMER_ONLY" : "CHECK_STOCK";
    if (!scopePolicies.some((p) => p.key === policy)) setPolicy(fallback);
  }, [scopePolicies, scope, policy]);

  /* ------------------------------------------------------------- coverage */
  useEffect(() => {
    if (!open || !recipe) return;
    const value = Number(qty);
    if (!(value > 0)) {
      setCoverage(null);
      return;
    }
    const timer = window.setTimeout(() => {
      const qs = new URLSearchParams({
        scope: recipe.scope,
        qty_kg: String(value),
        policy,
        recipe_id: String(recipe.id),
      });
      if (recipe.scope === "TOLL") qs.set("scope", "TOLL");
      if (customerId) qs.set("customer_id", String(customerId));
      if (batchSize) qs.set("batch_size_kg", batchSize);
      const seq = ++coverageSeq.current;
      setCoverageBusy(true);
      setCoverageError("");
      apiGet<Coverage>(`/api/catalog/coverage?${qs.toString()}`)
        .then((data) => {
          if (seq !== coverageSeq.current) return;
          setCoverage(data);
        })
        .catch((err: any) => {
          if (seq !== coverageSeq.current) return;
          setCoverage(null);
          setCoverageError(err?.message || "تعذر حساب التغطية");
        })
        .finally(() => {
          if (seq === coverageSeq.current) setCoverageBusy(false);
        });
    }, 260);
    return () => window.clearTimeout(timer);
  }, [open, recipe, qty, batchSize, policy, customerId]);

  /* ---------------------------------------------------------------- submit */
  const canSubmit =
    !!recipe &&
    Number(qty) > 0 &&
    !busy &&
    (recipe.scope === "PLANT" ? canManagePlant : canManageToll) &&
    coverage?.verdict !== "BLOCKED";

  const submit = async () => {
    if (!recipe) return;
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/catalog/work-orders", {
        scope: recipe.scope,
        customer_id: Number(customerId),
        recipe_id: recipe.id,
        qty_kg: Number(qty),
        batch_size_kg: batchSize ? Number(batchSize) : undefined,
        coverage_policy: policy,
        fee_per_kg: recipe.scope === "TOLL" && feePerKg !== "" ? Number(feePerKg) : undefined,
        technician_name: technician.trim() || undefined,
        notes: notes.trim() || undefined,
      });
      setResult({ ...res, recipe_name: recipe.name, recipe_code: recipe.code });
      notify(res.message_ar || "تم إصدار أمر الشغل", "success");
      onCreated?.(res);
    } catch (err: any) {
      notify(err.message || "تعذر إصدار أمر الشغل", "error");
    } finally {
      setBusy(false);
    }
  };

  if (!open) return null;

  const stepEnabled = (index: number) => {
    if (index === 0) return true;
    if (index === 1) return !!customerId;
    return !!recipe && !!customerId;
  };
  const goStep = (index: number) => {
    if (index > 0 && !stepEnabled(index)) return;
    setStep(index);
  };

  const verdictTone =
    coverage?.verdict === "OK"
      ? { color: "var(--ok)", bg: "color-mix(in srgb, var(--ok) 12%, transparent)", border: "color-mix(in srgb, var(--ok) 45%, var(--line))" }
      : coverage?.verdict === "SHORTFALL"
        ? { color: "var(--warn)", bg: "color-mix(in srgb, var(--warn) 14%, transparent)", border: "color-mix(in srgb, var(--warn) 45%, var(--line))" }
        : { color: "var(--danger, #b91c1c)", bg: "color-mix(in srgb, var(--danger, #b91c1c) 12%, transparent)", border: "color-mix(in srgb, var(--danger, #b91c1c) 45%, var(--line))" };

  const expectedFee =
    recipe && Number(qty) > 0 && Number(feePerKg) > 0 ? Number(qty) * Number(feePerKg) : 0;

  return (
    <div className="fixed inset-0 z-[90] flex items-start justify-center bg-black/70 p-2 sm:p-4 overflow-y-auto" dir="rtl">
      <div className="scada-panel w-full max-w-5xl my-2 sm:my-6" role="dialog" aria-modal="true" aria-label="أمر شغل جديد">
        {/* الترويسة + شريط الخطوات */}
        <div className="flex items-center gap-3 px-3 py-2.5 border-b" style={{ borderColor: "var(--line)" }}>
          <span
            className="inline-flex items-center justify-center w-8 h-8 rounded-xl text-white shrink-0"
            style={{ background: "var(--grad-brand)" }}
          >
            <ClipboardPlusIcon />
          </span>
          <div className="min-w-0">
            <div className="font-extrabold text-[13.5px] leading-tight">أمر شغل جديد</div>
            <div className="text-[10.5px] ui-subtle leading-tight">
              قرار واحد في البداية: للمصنع أم لحساب الغير — والتركيبة من سجل التركيبات القياسية المعتمدة
            </div>
          </div>
          <button onClick={onClose} className="mr-auto p-1.5 rounded-lg hover:bg-black/5 dark:hover:bg-white/10" title="إغلاق">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" style={{ background: "var(--surface-2, transparent)" }}>
          {STEPS.map((label, index) => {
            const active = step === index;
            const done = step > index;
            const enabled = stepEnabled(index);
            return (
              <React.Fragment key={label}>
                <button
                  type="button"
                  onClick={() => goStep(index)}
                  disabled={!enabled}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-bold border transition-colors ${
                    active ? "text-white" : enabled ? "" : "opacity-45 cursor-not-allowed"
                  }`}
                  style={{
                    background: active ? "var(--grad-brand)" : "transparent",
                    borderColor: active ? "transparent" : "var(--line)",
                    color: active ? "#fff" : done ? "var(--ok)" : undefined,
                  }}
                >
                  {done ? <CheckCircle2 className="w-3.5 h-3.5" /> : <span className="font-mono">{index + 1}</span>}
                  {label}
                </button>
                {index < STEPS.length - 1 && <ArrowLeft className="w-3 h-3 opacity-40" />}
              </React.Fragment>
            );
          })}
        </div>

        <div className="p-3 space-y-3">
          {/* ---------------------------------------------------- الخطوة 1 */}
          {step === 0 && (
            <div className="space-y-3">
              <div className="grid sm:grid-cols-2 gap-2.5">
                {(
                  [
                    {
                      key: "PLANT" as Scope,
                      title: "أمر للمصنع",
                      sub: "خامات من مخزون المصنع — المنتج التام ملك المصنع ويُباع بفاتورة",
                      icon: Factory,
                      tone: "var(--brand)",
                      enabled: canManagePlant,
                    },
                    {
                      key: "TOLL" as Scope,
                      title: "لحساب الغير",
                      sub: "خامات العميل (أمانة) — لا يُحاسَب إلا أجر التصنيع، والمنتج ملك العميل",
                      icon: Handshake,
                      tone: "var(--info)",
                      enabled: canManageToll,
                    },
                  ] as const
                ).map((card) => {
                  const Icon = card.icon;
                  const active = scope === card.key;
                  return (
                    <button
                      key={card.key}
                      type="button"
                      disabled={!card.enabled}
                      onClick={() => {
                        setScope(card.key);
                        setRecipe(null);
                        setCoverage(null);
                        setPolicy(card.key === "TOLL" ? "CUSTOMER_ONLY" : "CHECK_STOCK");
                      }}
                      className={`text-right rounded-xl border p-3 transition-all ${card.enabled ? "" : "opacity-40 cursor-not-allowed"}`}
                      style={{
                        borderColor: active ? card.tone : "var(--line)",
                        background: active ? `color-mix(in srgb, ${card.tone} 10%, transparent)` : "transparent",
                        boxShadow: active ? `inset 0 0 0 1px ${card.tone}` : undefined,
                      }}
                    >
                      <div className="flex items-center gap-2">
                        <Icon className="w-4 h-4" style={{ color: card.tone }} />
                        <span className="font-extrabold text-[12.5px]">{card.title}</span>
                        {active && <BadgeCheck className="w-3.5 h-3.5 mr-auto" style={{ color: card.tone }} />}
                      </div>
                      <div className="text-[10.5px] ui-subtle mt-1 leading-relaxed">{card.sub}</div>
                    </button>
                  );
                })}
              </div>

              <div>
                <label className="block mb-1 text-[11px] font-bold">
                  {scope === "TOLL" ? "العميل صاحب الخامات" : "العميل المستلم"}
                </label>
                <select
                  value={customerId ?? ""}
                  onChange={(e) => {
                    setCustomerId(e.target.value ? Number(e.target.value) : null);
                    setRecipe(null);
                    setCoverage(null);
                  }}
                  className="w-full px-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                >
                  <option value="">— اختر العميل —</option>
                  {customers.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name} ({c.code}){c.is_toll ? " · له حساب تصنيع" : ""}
                    </option>
                  ))}
                </select>
                <div className="text-[10px] ui-subtle mt-1">
                  {scope === "TOLL"
                    ? "التركيبة القياسية تُستخدم كما هي، والأمانة تُخصم من حساب هذا العميل؛ وأي عجز يُحسم بسياسة التغطية."
                    : "الخامات تُخصم من مخزون المصنع، والمنتج التام يُسجَّل لحساب المصنع."}
                </div>
              </div>
            </div>
          )}

          {/* ---------------------------------------------------- الخطوة 2 */}
          {step === 1 && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative flex-1 min-w-[180px]">
                  <Search className="w-3.5 h-3.5 absolute top-1/2 -translate-y-1/2 right-2.5 opacity-50" />
                  <input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="ابحث بالاسم أو الكود…"
                    className="w-full pr-8 pl-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </div>
                <span className="ui-chip shrink-0">{filteredRecipes.length} تركيبة معتمدة</span>
              </div>
              <div className="text-[10.5px] ui-subtle">
                المصدر: <b>سجل التركيبات القياسية المعتمدة وسجل الإصدارات</b> (شاشة التركيبات F3) — لا تركيبة خاصة
                بعميل ولا إدخال من مكان آخر. النسب التي تُعتمد هناك هي التي تُنتج بها أوامر المصنع وأوامر الغير.
              </div>

              {loadingRecipes ? (
                <div className="py-8 text-center text-[11.5px] ui-subtle">
                  <Loader2 className="w-4 h-4 animate-spin inline ml-1" /> جارٍ تحميل سجل التركيبات…
                </div>
              ) : filteredRecipes.length === 0 ? (
                <div className="py-6 text-center text-[11.5px] ui-subtle">
                  لا توجد تركيبات معتمدة — اعتمد تركيبة من شاشة التركيبات (F3) أولاً.
                </div>
              ) : (
                <div className="max-h-[46vh] overflow-y-auto space-y-1.5 pl-0.5">
                  {filteredRecipes.map((r) => {
                    const active = recipe?.id === r.id;
                    return (
                      <button
                        key={r.id}
                        type="button"
                        onClick={() => {
                          setRecipe({ ...r, scope });
                          setBatchSize(String(r.batch_size_kg || ""));
                          setCoverage(null);
                          setStep(2);
                        }}
                        className="w-full text-right rounded-lg border px-2.5 py-2 transition-colors"
                        style={{
                          borderColor: active ? "var(--brand)" : "var(--line)",
                          background: active ? "color-mix(in srgb, var(--brand) 8%, transparent)" : "transparent",
                        }}
                      >
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                          <FlaskConical className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--brand)" }} />
                          <span className="font-extrabold text-[12px]">{r.name}</span>
                          <span className="font-mono text-[10px] ui-subtle">{r.code}</span>
                          <span className="ui-chip">إصدار {r.version_no}</span>
                          <span className="ui-chip">{r.items.length} خامة</span>
                          <span className="ui-chip">باتشة {fmt(r.batch_size_kg, 0)} كجم</span>
                          {r.oil_enabled && <span className="ui-chip">زيت</span>}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* ---------------------------------------------------- الخطوة 3 */}
          {step === 2 && recipe && (
            <div className="space-y-3">
              <div className="rounded-lg border px-2.5 py-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]"
                style={{ borderColor: "var(--line)" }}>
                <span className="inline-flex items-center gap-1.5 font-extrabold">
                  <Layers className="w-3.5 h-3.5" style={{ color: "var(--brand)" }} />
                  {recipe.name}
                </span>
                <span className="font-mono ui-subtle">{recipe.code}</span>
                <span className="ui-chip">إصدار {recipe.version_no}</span>
                <span className="ui-chip">{recipe.items.length} خامة</span>
                <span className="ui-chip">{scope === "TOLL" ? "لحساب العميل" : "خامات المصنع"}</span>
                <button className="mr-auto hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]" onClick={() => setStep(1)}>
                  تغيير التركيبة
                </button>
              </div>

              <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                <div>
                  <label className="block mb-1 text-[11px] font-bold">الكمية المطلوبة (كجم)</label>
                  <input
                    type="number"
                    dir="ltr"
                    min={1}
                    value={qty}
                    onChange={(e) => setQty(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-lg font-mono text-[12.5px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                  {coverage && (
                    <div className="text-[10px] ui-subtle mt-1 font-mono">= {fmt(coverage.batches, 1)} باتشة</div>
                  )}
                </div>
                <div>
                  <label className="block mb-1 text-[11px] font-bold">وزن الباتشة (كجم)</label>
                  <input
                    type="number"
                    dir="ltr"
                    min={10}
                    max={5000}
                    value={batchSize}
                    onChange={(e) => setBatchSize(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-lg font-mono text-[12.5px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </div>
                {scope === "TOLL" ? (
                  <div>
                    <label className="block mb-1 text-[11px] font-bold">أجر التصنيع (ج.م/كجم)</label>
                    <input
                      type="number"
                      dir="ltr"
                      min={0}
                      step="0.001"
                      value={feePerKg}
                      onChange={(e) => setFeePerKg(e.target.value)}
                      placeholder="مثال 0.750"
                      className="w-full px-2.5 py-2 rounded-lg font-mono text-[12.5px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                    <div className="text-[10px] ui-subtle mt-1 font-mono">
                      {expectedFee > 0 ? `قيمة الأجر ≈ ${fmt(expectedFee, 2)} ج.م` : "يُقترح من آخر أمر لنفس العميل"}
                    </div>
                  </div>
                ) : (
                  <div>
                    <label className="block mb-1 text-[11px] font-bold">فني التشغيل (اختياري)</label>
                    <input
                      value={technician}
                      onChange={(e) => setTechnician(e.target.value)}
                      placeholder="اسم المنفّذ على الخط"
                      className="w-full px-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                )}
                {scope === "TOLL" && (
                  <div>
                    <label className="block mb-1 text-[11px] font-bold">فني التشغيل (اختياري)</label>
                    <input
                      value={technician}
                      onChange={(e) => setTechnician(e.target.value)}
                      placeholder="اسم المنفّذ على الخط"
                      className="w-full px-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                )}
              </div>

              {/* سياسة التغطية */}
              <div>
                <div className="text-[11px] font-bold mb-1">لو الخامات لا تكفي… من يغطي؟</div>
                <div className="grid sm:grid-cols-2 gap-2">
                  {(scopePolicies.length
                    ? scopePolicies
                    : [
                        {
                          scope,
                          key: scope === "TOLL" ? "CUSTOMER_ONLY" : "CHECK_STOCK",
                          label_ar: scope === "TOLL" ? "أمانة العميل فقط" : "تحقق من كفاية المخزون",
                          effect_ar: "",
                        },
                      ]
                  ).map((p) => {
                    const active = policy === p.key;
                    return (
                      <button
                        key={p.key}
                        type="button"
                        onClick={() => setPolicy(p.key)}
                        className="text-right rounded-lg border px-2.5 py-2"
                        style={{
                          borderColor: active ? "var(--brand)" : "var(--line)",
                          background: active ? "color-mix(in srgb, var(--brand) 8%, transparent)" : "transparent",
                        }}
                      >
                        <div className="flex items-center gap-1.5 text-[11.5px] font-extrabold">
                          <ShieldCheck className="w-3.5 h-3.5" style={{ color: active ? "var(--brand)" : "var(--text-muted)" }} />
                          {p.label_ar}
                        </div>
                        {p.effect_ar && <div className="text-[10px] ui-subtle mt-0.5 leading-relaxed">{p.effect_ar}</div>}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* جدول التغطية الحيّ */}
              <div className="rounded-lg border overflow-hidden" style={{ borderColor: "var(--line)" }}>
                <div className="flex flex-wrap items-center gap-2 px-2.5 py-1.5 text-[10.5px]" style={{ background: "var(--surface-2, rgba(127,127,127,0.06))" }}>
                  <Boxes className="w-3.5 h-3.5" style={{ color: "var(--brand)" }} />
                  <span className="font-extrabold">تغطية الخامات قبل الإصدار</span>
                  <span className="ui-subtle">المصدر: {coverage?.source_label || (scope === "TOLL" ? "أمانة العميل" : "مخزون المصنع")}</span>
                  {coverageBusy && <Loader2 className="w-3 h-3 animate-spin" />}
                </div>
                {coverageError ? (
                  <div className="px-2.5 py-3 text-[11px]" style={{ color: "var(--danger, #b91c1c)" }}>
                    {coverageError}
                  </div>
                ) : !coverage ? (
                  <div className="px-2.5 py-3 text-[11px] ui-subtle">أدخل كمية لعرض التغطية…</div>
                ) : (
                  <div className="max-h-[32vh] overflow-y-auto">
                    <table className="w-full text-[10.5px]">
                      <thead className="sticky top-0" style={{ background: "var(--surface)" }}>
                        <tr className="text-right">
                          <th className="px-2 py-1 font-extrabold">الخامة</th>
                          <th className="px-2 py-1 font-extrabold">مطلوب</th>
                          <th className="px-2 py-1 font-extrabold">{scope === "TOLL" ? "أمانة العميل" : "رصيد المصنع"}</th>
                          {scope === "TOLL" && <th className="px-2 py-1 font-extrabold">يغطيه المصنع</th>}
                          <th className="px-2 py-1 font-extrabold">عجز</th>
                          <th className="px-2 py-1 font-extrabold">الحالة</th>
                        </tr>
                      </thead>
                      <tbody>
                        {coverage.lines.map((line, index) => (
                          <tr key={`${line.material_id || "x"}-${index}`} className="border-t" style={{ borderColor: "var(--line)" }}>
                            <td className="px-2 py-1">
                              <span className="font-bold">{line.material_name}</span>
                              <span className="font-mono text-[9.5px] ui-subtle"> {line.material_code}</span>
                              {line.dosing_type === "OIL_PUMP" && <span className="ui-chip mr-1">زيت</span>}
                              {line.dosing_type === "MANUAL_ADD" && <span className="ui-chip mr-1">إضافة يدوية</span>}
                              {scope === "TOLL" && line.customer_balance_kg === null && (
                                <span className="ui-chip mr-1">لا حساب أمانة</span>
                              )}
                            </td>
                            <td className="px-2 py-1 font-mono">{fmt(line.required_kg, 2)}</td>
                            <td className="px-2 py-1 font-mono">
                              {fmt(scope === "TOLL" ? line.customer_balance_kg : line.plant_stock_kg, 2)}
                            </td>
                            {scope === "TOLL" && (
                              <td className="px-2 py-1 font-mono">{fmt(line.covered_from_plant_kg || 0, 2)}</td>
                            )}
                            <td className="px-2 py-1 font-mono" style={{ color: line.shortfall_kg > 0.001 ? "var(--danger, #b91c1c)" : "var(--ok)" }}>
                              {fmt(line.shortfall_kg, 2)}
                            </td>
                            <td className="px-2 py-1">
                              {line.status === "OK" ? (
                                <span className="ui-chip" style={{ color: "var(--ok)" }}>مغطّى</span>
                              ) : (
                                <span className="ui-chip" style={{ color: "var(--warn)" }}>نقص</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {coverage && (
                <div
                  className="rounded-lg border px-2.5 py-2 text-[11px] flex flex-wrap items-center gap-x-3 gap-y-1"
                  style={{ borderColor: verdictTone.border, background: verdictTone.bg, color: verdictTone.color }}
                >
                  {coverage.verdict === "OK" ? <CheckCircle2 className="w-4 h-4" /> : <AlertTriangle className="w-4 h-4" />}
                  <span className="font-extrabold">
                    {coverage.verdict === "OK"
                      ? "الخامات تكفي بالكامل"
                      : coverage.verdict === "SHORTFALL"
                        ? "نقص مغطّى بقرارك — الخط سيتوقف عند نفاد الخامة"
                        : "الخامات لا تكفي مع السياسة الحالية — لا يمكن الإصدار"}
                  </span>
                  <span className="font-mono">
                    إجمالي {fmt(coverage.totals.required_kg, 0)} كجم · مغطّى {fmt(coverage.totals.covered_kg, 0)} كجم
                    {coverage.totals.shortfall_kg > 0.001 ? ` · عجز ${fmt(coverage.totals.shortfall_kg, 0)} كجم` : ""}
                  </span>
                </div>
              )}

              <div>
                <label className="block mb-1 text-[11px] font-bold">ملاحظات (اختياري)</label>
                <input
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder="مثال: أمر عاجل لعميل الوردية الصباحية"
                  className="w-full px-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                />
              </div>

              {result && (
                <div
                  className="rounded-lg border px-2.5 py-2 text-[11.5px]"
                  style={{ borderColor: "color-mix(in srgb, var(--ok) 45%, var(--line))", background: "color-mix(in srgb, var(--ok) 12%, transparent)" }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <CheckCircle2 className="w-4 h-4" style={{ color: "var(--ok)" }} />
                    <span className="font-extrabold">تم إصدار الأمر {result.order_number}</span>
                    <span className="ui-subtle">
                      {result.scope === "TOLL" ? "لحساب الغير" : "للمصنع"} · {result.recipe_name}
                    </span>
                    <button className="mr-auto hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]" onClick={onClose}>
                      إغلاق
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* شريط الإجراءات */}
        <div className="flex flex-wrap items-center gap-2 px-3 py-2.5 border-t" style={{ borderColor: "var(--line)" }}>
          {step > 0 && (
            <button className="hmi-btn hmi-btn-neutral py-1 px-3 text-[11.5px]" onClick={() => setStep(step - 1)}>
              <ArrowRight className="w-3.5 h-3.5" /> رجوع
            </button>
          )}
          {step < 2 && (
            <button
              className="hmi-btn hmi-btn-navy py-1 px-3 text-[11.5px]"
              disabled={!stepEnabled(step + 1)}
              onClick={() => setStep(step + 1)}
            >
              التالي <ArrowLeft className="w-3.5 h-3.5" />
            </button>
          )}
          {step === 2 && !result && (
            <button
              className="hmi-btn hmi-btn-start py-1 px-3.5 text-[12px]"
              disabled={!canSubmit}
              onClick={submit}
              title={coverage?.verdict === "BLOCKED" ? "اختر سياسة تغطية تسمح بالنقص أو وفّر الخامات" : "إصدار أمر الشغل"}
            >
              {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <BadgeCheck className="w-3.5 h-3.5" />}
              إصدار أمر الشغل
            </button>
          )}
          <span className="mr-auto text-[10px] ui-subtle inline-flex items-center gap-1">
            <Truck className="w-3 h-3" />
            {scope === "TOLL" ? "خامات من أمانة العميل — والمنتج التام ملكه، ولا يُحاسَب إلا أجر التصنيع" : "خامات من مخزون المصنع — والمنتج التام ملك المصنع ويُباع"}
          </span>
        </div>
      </div>
    </div>
  );
};

/** أيقونة صغيرة محليّة لتفادي استيراد أيقونة غير موجودة في الإصدار الحالي. */
const ClipboardPlusIcon: React.FC = () => (
  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M9 4h6a1 1 0 0 1 1 1v1H8V5a1 1 0 0 1 1-1Z" />
    <path d="M8 6H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-2" />
    <path d="M12 11v6M9 14h6" />
  </svg>
);
