import {SiloSettings} from "./SiloSettings";
import { MAX_PER_GROUP, recipeCapacity, RecipeCapacity } from "./RecipeCapacity";
import React, { useEffect, useRef, useState } from "react";
import { Activity, BarChart3, Boxes, Calculator, CheckCircle, ClipboardCheck, ClipboardList, Download, Factory, FileCheck2, FlaskConical, Layers, Pencil, Plus, Printer, Send, Trash2, X } from "lucide-react";
import { activateOrder, apiDelete, apiGet, apiPost, apiPut, getAuthToken } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { WorkOrderComposer } from "./WorkOrderComposer";
import { UnifiedProductionDialog } from "./UnifiedProductionDialog";
import { useLiveRefresh } from "../useLiveRefresh";
import { numLocale } from "../format";

interface MesProps {
  siemens?: boolean;
  mode: "F2_PRODUCTION" | "F3_RECIPES";
  hasPerm: (code: string) => boolean;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd: (title: string, desc: string, fn: () => Promise<void>) => void;
  /** تبويب يُفتح مباشرة من زر فرعي في الشريط الجانبي */
  forcedSubTab?: string;
  onClearForcedSubTab?: () => void;
}

const PROD_TABS_BY_MODE: Record<string, string[]> = {
  F2_PRODUCTION: ["workorders", "batches", "kpis"],
  F3_RECIPES: ["recipes", "calculator"],
};

/** سياسات التغطية كما تُحفظ على الأمر — نص واحد يقرأه المشغّل والمحاسب بلا ترجمة. */
const POLICY_LABELS_AR: Record<string, string> = {
  CHECK_STOCK: "الخامات تحقق كامل — لا يصدر النظام أمراً ناقصاً",
  STOP_AT_STOCK_END: "يتوقف الخط عند نفاد الخامة",
  CUSTOMER_ONLY: "أمانة العميل فقط — يتوقف عند نفادها",
  PLANT_COVERS: "المصنع يغطي العجز ويُفوتر على العميل",
};

export const ProductionMesView: React.FC<MesProps> = ({
  mode, siemens,
  hasPerm,
  notify,
  confirmCmd,
  forcedSubTab,
}) => {
  const [subTab, setSubTab] = useState<string>(mode === "F2_PRODUCTION" ? "workorders" : "recipes");

  // قفزة من الشريط الجانبي: تُطبق فقط لو التبويب يخص هذه الشاشة فعلاً.
  // «produce» ليس تبويباً بل إجراء: يفتح مُركِّب أمر الشغل الموحّد مباشرة.
  useEffect(() => {
    const allowed = PROD_TABS_BY_MODE[mode] || [];
    if (forcedSubTab === "produce" && mode === "F2_PRODUCTION") {
      setSubTab("workorders");
      setComposerOpen(true);
      return;
    }
    if (forcedSubTab && allowed.includes(forcedSubTab)) setSubTab(forcedSubTab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [forcedSubTab, mode]);
  const [dashboard, setDashboard] = useState<any>(null);
  /** مُركِّب أمر الشغل الموحّد (للمصنع / لدى الغير) */
  const [composerOpen, setComposerOpen] = useState(false);
  /** ورقة إنتاج موحّدة لأي أمر (مصنع/غير) */
  const [produceRef, setProduceRef] = useState<string | null>(null);
  const [workOrders, setWorkOrders] = useState<any[]>([]);
  /** أوامر شغل وصلت الآن من جهاز آخر (تُميَّز بصرياً دقائق ثم تخفت) */
  const [freshWoKeys, setFreshWoKeys] = useState<Set<string>>(new Set());
  const knownWoKeys = useRef<Set<string>>(new Set());
  /** هل هذا التحديث جاء من نبض جهاز آخر؟ (لا نُعلن عما أنشأه المستخدم بنفسه) */
  const fromLiveEvent = useRef(false);
  const [batches, setBatches] = useState<any[]>([]);
  const [selectedBatch, setSelectedBatch] = useState<any>(null);
  const [fixWeight, setFixWeight] = useState<string>("");
  const [fixReason, setFixReason] = useState<string>("");
  const [customers, setCustomers] = useState<any[]>([]);
  const [recipes, setRecipes] = useState<any[]>([]);
  const [materials, setMaterials] = useState<any[]>([]);

  // Work Order form state
  const [woCust, setWoCust] = useState("");
  const [woRec, setWoRec] = useState("");
  const [woTotal, setWoTotal] = useState("");
  const [woBatchSize, setWoBatchSize] = useState("");
  const [woStockChk, setWoStockChk] = useState(true);
  const [woTech, setWoTech] = useState("");
  /** معاينة ما سيُكتب في وحدة التحكم: وزن الميزان + الإضافات اليدوية + زيت التركيبة */
  const [woPreview, setWoPreview] = useState<any>(null);

  // معاينة حيّة لأوزان أمر الشغل المستمدة من التركيبة (قبل الإصدار)
  useEffect(() => {
    const rid = Number(woRec || 0);
    if (!rid) {
      setWoPreview(null);
      return;
    }
    let cancelled = false;
    const t = setTimeout(async () => {
      try {
        const qs = new URLSearchParams({ recipe_id: String(rid) });
        if (Number(woBatchSize) > 0) qs.set("batch_size_kg", String(Number(woBatchSize)));
        const pv = await apiGet<any>(`/api/work-orders/preview?${qs.toString()}`);
        if (!cancelled) setWoPreview(pv);
      } catch {
        if (!cancelled) setWoPreview(null);
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [woRec, woBatchSize]);
  const [woSheet, setWoSheet] = useState<any>(null);
  // تعديل وحذف أمر تشغيل — متاح لصاحب صلاحية الإصدار ما دام لم يدخل حيّز التنفيذ
  const [woEdit, setWoEdit] = useState<any>(null);
  const woLocked = (w: any) =>
    !!w &&
    (w.plc_dispatched ||
      w.actual_start_at ||
      ["RUNNING", "PAUSED", "COMPLETED"].includes(String(w.status)) ||
      Number(w.completed_batches || 0) > 0);
  const [activeWo, setActiveWo] = useState<any>(null);

  // Recipe Create/Edit form state — the code itself is generated by the system
  const [rcEditId, setRcEditId] = useState<number | null>(null);
  const [rcCode, setRcCode] = useState("");
  const [rcName, setRcName] = useState("");
  const [rcBatch, setRcBatch] = useState("");
  const [rcMix, setRcMix] = useState("");
  const [rcOilEn, setRcOilEn] = useState(true);
  const [rcOilDly, setRcOilDly] = useState("");
  const [rcOilDur, setRcOilDur] = useState("");
  const [rcManAdd, setRcManAdd] = useState(false);
  // بند التصنيع (ج.م/طن): طحن وخلط وعمالة وطاقة — سطر مستقل في تكلفة التركيبة
  const [rcMfg, setRcMfg] = useState("");
  // سياسة تسعير الخامات لهذا الإصدار — فارغ = اتبع إعداد النظام العام (pricing_policy)
  const [rcPolicy, setRcPolicy] = useState("");
  // سعر بيع الطن — للمعاينة داخل النموذج فقط (لحساب هامش الربح)، لا يُحفظ في التركيبة
  const [rcSaleTon, setRcSaleTon] = useState("");
  /**
   * أسطر المكوّنات — الوزن بالكيلوجرام هو المُدخل الأساسي لكل سطر (صومعة أو إضافة يدوية)،
   * والنسبة المئوية تُحسب منه تلقائياً. هكذا يرى المستخدم «وزن الخامة» كما يزنه فعلاً،
   * ولا يدخل نسباً مئوية ويحاول تخمين ما تبقّى.
   */
  /** نافذة «توزيع الفرق»: اختيار المكوّنات التي سيُوزَّع عليها الفرق. */
  const [balOpen, setBalOpen] = useState(false);
  const [balSel, setBalSel] = useState<Record<number, boolean>>({});
  const [rcRows, setRcRows] = useState<
    Array<{ material_id: string; kg: string; enabled: boolean; manual: boolean; oil: boolean }>
  >([
    { material_id: "", kg: "", enabled: true, manual: false, oil: false },
    { material_id: "", kg: "", enabled: true, manual: true, oil: false },
  ]);

  // Smart Calculator state
  const [calcRecId, setCalcRecId] = useState("");
  const [calcBsize, setCalcBsize] = useState("");
  const [calcTons, setCalcTons] = useState("");
  const [calcResult, setCalcResult] = useState<any>(null);

  // معاينة تكلفة أمر التشغيل قبل إصداره (تُثبَّت على الأمر لحظة الحفظ)
  const [woCost, setWoCost] = useState<any>(null);

  useEffect(() => {
    setSubTab(mode === "F2_PRODUCTION" ? "workorders" : "recipes");
  }, [mode]);

  // Each dataset is fetched only when the role owns it, so an operator never
  // receives recipe formulas, customer records or costing data.
  const safe = async <T,>(p: Promise<T>, fallback: T): Promise<T> => {
    try {
      return await p;
    } catch {
      return fallback;
    }
  };

  /**
   * يُقارن قائمة أوامر الشغل بما كان معروفاً، ويُعلن ما وصل **بعد** فتح الشاشة.
   * الشاشة كانت تجلب مرة واحدة عند الفتح، فأمر شغل يُنشئه الأدمن لا يراه المشغّل
   * أبداً حتى يعمل Refresh. الآن يصل الأمر في نفس اللحظة + تنبيه + تمييز للصف.
   */
  const announceNewWorkOrders = (rows: any[]) => {
    const keyOf = (row: any) => `${row.source || "wo"}-${row.id}`;
    const incoming = new Map<string, any>(rows.map((row) => [keyOf(row), row]));
    const previous = knownWoKeys.current;
    const announceIt = fromLiveEvent.current; // عملية أنشأها المستخدم هنا لا تُعلَن له
    fromLiveEvent.current = false;
    if (announceIt && previous.size > 0) {
      const added = rows.filter((row) => !previous.has(keyOf(row)));
      if (added.length) {
        const label = added.map((row) => row.order_number || `#${row.id}`).join(" · ");
        notify(
          added.length === 1 ? `أمر شغل جديد وصل الآن: ${label}` : `${added.length} أوامر شغل جديدة وصلت الآن: ${label}`,
          "success",
        );
        setFreshWoKeys((prev) => new Set([...prev, ...added.map(keyOf)]));
        const addedKeys = added.map(keyOf);
        window.setTimeout(() => {
          setFreshWoKeys((prev) => {
            const next = new Set(prev);
            addedKeys.forEach((k) => next.delete(k));
            return next;
          });
        }, 15000);
      }
    }
    knownWoKeys.current = new Set(incoming.keys());
  };

  const reloadAll = async () => {
    try {
      if (mode === "F2_PRODUCTION") {
        if (hasPerm("workorder.view")) {
          const rows = await safe(apiGet<any[]>("/api/work-orders?include_simulated=false&include_toll=true"), []);
          announceNewWorkOrders(rows);
          setWorkOrders(rows);
        }
        if (hasPerm("batch.view")) {
          setBatches(await safe(apiGet<any[]>("/api/batches?include_simulated=false&limit=200"), []));
        }
        if (hasPerm("scada.view")) {
          setDashboard(await safe(apiGet<any>("/api/dashboard"), null));
        }
        if (hasPerm("workorder.manage")) {
          setCustomers(await safe(apiGet<any[]>("/api/parties/customers"), []));
          setRecipes(await safe(apiGet<any[]>("/api/recipes"), []));
        } else if (hasPerm("recipe.view")) {
          setRecipes(await safe(apiGet<any[]>("/api/recipes"), []));
        }
      } else {
        const recs = hasPerm("recipe.view") ? await safe(apiGet<any[]>("/api/recipes"), []) : [];
        const mats = await safe(apiGet<any[]>("/api/materials?include_simulated=false"), []);
        setRecipes(recs);
        setMaterials(mats);
        if (recs.length && !calcRecId) setCalcRecId(String(recs[0].id));
        try {
          const act = await apiGet<any>("/api/work-orders-active");
          setActiveWo(act?.active ? act.work_order : null);
        } catch {
          setActiveWo(null);
        }
      }
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    reloadAll();
  }, [mode]);

  // تحديث لحظي: أي أمر شغل / باتشة / تركيبة / خامة تُنشأ أو تُعدَّل من أي جهاز
  // تظهر هنا فوراً — بلا Refresh وبلا شدّ زر.
  useLiveRefresh(
    () => {
      fromLiveEvent.current = true;
      void reloadAll();
    },
    ["/api/work-orders", "/api/batches", "/api/recipes", "/api/materials"],
    { enabled: !!mode },
  );

  // كل ما تختار تركيبة في أمر التشغيل، هات تكلفة الطن الحالية (خامات + بند تصنيع)
  useEffect(() => {
    let alive = true;
    if (!woRec || !hasPerm("recipe.cost")) {
      setWoCost(null);
      return;
    }
    apiGet<any>(`/api/recipes/${woRec}/cost`).then((r) => {
      if (alive) setWoCost(r);
    }).catch(() => {
      if (alive) setWoCost(null);
    });
    return () => {
      alive = false;
    };
  }, [woRec]);

  const activeRows = rcRows.filter((r) => r.enabled);
  const rcBatchKg = Number(rcBatch || 0);
  /** وزن السطر بالكيلوجرام كما كتبه المستخدم. */
  const kgOf = (r: { kg: string }) => (r.kg === "" ? 0 : Math.max(0, Number(r.kg) || 0));
  /** النسبة المئوية المشتقة من الوزن — لا تُكتب يدوياً. */
  const pctOf = (r: { kg: string }) => (rcBatchKg > 0 ? (kgOf(r) / rcBatchKg) * 100 : 0);
  const totalKg = activeRows.reduce((acc, r) => acc + kgOf(r), 0);
  const totalPct = activeRows.reduce((acc, r) => acc + pctOf(r), 0);
  const capacity = recipeCapacity(rcRows);
  const replaceComponent = (idx: number, patch: Partial<typeof rcRows[number]>) => {
    const next = rcRows.map((r,i)=>i===idx?{...r,...patch}:r);
    const updated = recipeCapacity(next);
    // Allow an existing over-limit version to be corrected without deleting its history.
    if (updated.silo > Math.max(capacity.silo, MAX_PER_GROUP) || updated.manual > Math.max(capacity.manual, MAX_PER_GROUP)) {
      notify("الحد الأقصى 10 خامات و10 إضافات يدوية لكل تركيبة", "error");
      return;
    }
    setRcRows(next);
  };
  /** التسامح 0.02% من وزن الباتشة — نفس تسامح التحقق في الخادم. */
  const kgTolerance = Math.max(0.01, rcBatchKg * 0.0002);
  const kgGap = Math.round((rcBatchKg - totalKg) * 100) / 100;
  const pctValid = rcBatchKg > 0 && Math.abs(totalKg - rcBatchKg) <= kgTolerance;
  const pctGap = Math.round((100 - totalPct) * 100) / 100;

  // ------- تسعير حيّ للتركيبة أثناء البناء: خامات (نسبة × سعر الكيلو) + بند التصنيع -------
  const canCost = hasPerm("recipe.cost");
  const priceOf = (materialId: string): number | null => {
    if (!materialId) return null;
    const m = (materials as any[]).find((x) => Number(x.id) === Number(materialId));
    const p = m?.avg_cost_per_kg;
    return p === null || p === undefined ? null : Number(p);
  };
  let liveMaterialsPerTon = 0;
  let liveMissingPrices = 0;
  const rowCostPerTon = (materialId: string, percentage: string): number | null => {
    const pct = Number(percentage || 0);
    if (!(pct > 0)) return null;
    const price = priceOf(materialId);
    if (price === null) return null;
    return (pct / 100) * 1000 * price;
  };
  activeRows.forEach((r) => {
    const c = rowCostPerTon(r.material_id, String(pctOf(r)));
    if (c === null) {
      if (r.material_id && pctOf(r) > 0) liveMissingPrices += 1;
      return;
    }
    liveMaterialsPerTon += c;
  });
  const liveMfgPerTon = Number(rcMfg || 0);
  const liveTotalPerTon = liveMaterialsPerTon + liveMfgPerTon;
  const liveBatchKg = Number(rcBatch || 0);
  const liveBatchCost = (liveTotalPerTon * liveBatchKg) / 1000;
  const liveSalePerTon = Number(rcSaleTon || 0);
  const liveProfitPerTon = liveSalePerTon > 0 ? liveSalePerTon - liveTotalPerTon : null;
  const liveMarginPct =
    liveSalePerTon > 0 ? ((liveSalePerTon - liveTotalPerTon) / liveSalePerTon) * 100 : null;
  const fmt2 = (v: number) => v.toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // --------------------------------------------------------------------------- //
  // حسابات دقيقة: لا تقريب يصفّر خامة صغيرة، ولا تعديل على النسب المئوية المحفوظة
  // --------------------------------------------------------------------------- //
  /** ست خانات عشرية كدقة داخلية — وزن 0.0005 كجم يبقى موجوداً ولا يصبح صفراً. */
  const PREC = 1_000_000;
  const round6 = (v: number) => Math.round(v * PREC) / PREC;
  /** تقريب آمن: أي وزن موجب لا يُصفَّر أبداً (أصغر خطوة 0.000001 كجم). */
  const safeRound = (v: number) => {
    const r = round6(v);
    if (v > 0 && r <= 0) return 1 / PREC;
    return r;
  };
  /** عرض الوزن: 3 خانات، و4 خانات للأوزان أقل من 1 كجم — لا نخفي أي قيمة صغيرة. */
  const fmtKg = (v: number) => {
    const a = Math.abs(Number(v) || 0);
    if (a === 0) return "0";
    if (a < 1) return a.toFixed(4);
    if (a < 100) return a.toFixed(3);
    return a.toFixed(2);
  };
  /** عرض النسبة: 4 خانات للنسب الأقل من 0.1% حتى لا تظهر 0.00%. */
  const fmtPct = (v: number) => {
    const a = Math.abs(Number(v) || 0);
    if (a === 0) return "0";
    if (a < 0.1) return a.toFixed(4);
    return a.toFixed(3);
  };

  /**
   * توزيع الفرق على **أسطر محددة فقط**.
   *
   * الأسطر غير المختارة تبقى كما هي حرفياً، والأسطر المختارة تُضرب في معامل واحد يُحسب من
   * الفرق المتبقّي، فتبقى النسب بينها ثابتة. الحساب بستّ خانات عشرية ولا يُصفَّر أي وزن موجب،
   * وآخر سطر مختار يستلم الباقي بالضبط فيصبح المجموع = وزن الباتشة تماماً.
   */
  const applyDistribution = (selectedIndexes: number[]) => {
    if (!(rcBatchKg > 0) || !selectedIndexes.length) return;
    const sel = new Set(selectedIndexes);
    const enabledRows = rcRows.map((r, i) => ({ r, i })).filter(({ r }) => r.enabled);
    const fixedKg = enabledRows.filter(({ i }) => !sel.has(i)).reduce((a, { r }) => a + kgOf(r), 0);
    const targetForSelected = round6(rcBatchKg - fixedKg);
    if (targetForSelected <= 0) {
      notify(
        "الأسطر غير المختارة وحدها تستهلك وزن الباتشة أو تزيد عنه — خفّفها أو اختر أسطراً إضافية",
        "error",
      );
      return;
    }
    const selRows = enabledRows.filter(({ i }) => sel.has(i));
    const selKg = selRows.reduce((a, { r }) => a + kgOf(r), 0);
    const next = rcRows.map((r) => ({ ...r }));
    selRows.forEach(({ r, i }) => {
      const share = selKg > 0 ? kgOf(r) / selKg : 1 / selRows.length;
      next[i].kg = String(safeRound(targetForSelected * share));
    });
    const last = selRows[selRows.length - 1].i;
    const assigned = selRows
      .slice(0, -1)
      .reduce((a, { i }) => a + (Number(next[i].kg) || 0), 0);
    next[last].kg = String(safeRound(targetForSelected - assigned));
    setRcRows(next);
    const totalNow = next
      .map((r, i) => ({ r, i }))
      .filter(({ r }) => r.enabled)
      .reduce((a, { r }) => a + kgOf(r), 0);
    const factor = selKg > 0 ? targetForSelected / selKg : null;
    notify(
      `تم توزيع الفرق على ${selRows.length} مكوّناً` +
        (factor !== null ? ` بمعامل ×${factor.toFixed(6)}` : "") +
        ` — مجموع الأوزان الآن ${fmtKg(totalNow)} كجم من ${fmtKg(rcBatchKg)} كجم`,
      "info",
    );
  };

  /** فتح نافذة التوزيع: كل الأسطر المُفعّلة مختارة افتراضياً حتى يلغي المستخدم ما يريد. */
  const openDistribution = () => {
    if (!(rcBatchKg > 0)) {
      notify("حدّد وزن الباتشة أولاً حتى تُحسب الموازنة", "error");
      return;
    }
    const sel: Record<number, boolean> = {};
    rcRows.forEach((r, i) => {
      if (r.enabled) sel[i] = true;
    });
    setBalSel(sel);
    setBalOpen(true);
  };

  /**
   * موازنة تلقائية سريعة (كل الأسطر مرّة واحدة) — تُستخدم من زر «وزّع الفرق على الكل».
   */
  const balanceRows = () => openDistribution();

  /**
   * تغيير وزن الباتشة يحافظ على **نسب التركيبة**: عند تعديل الوزن بعد إدخال المكوّنات
   * تُعاد جميع الأوزان بنفس المعامل تلقائياً (500 → 1000 يعني مضاعفة كل بند)، بدقة 6 خانات
   * ودون تصفير أي وزن صغير.
   */
  const onBatchSizeChange = (raw: string) => {
    const newKg = Number(raw || 0);
    const oldKg = rcBatchKg;
    setRcBatch(raw);
    const activeIdxs = rcRows.map((r, i) => ({ r, i })).filter(({ r }) => r.enabled);
    const currentTotal = activeIdxs.reduce((a, { r }) => a + kgOf(r), 0);
    if (!(newKg > 0) || !(oldKg > 0) || currentTotal <= 0) return;
    if (Math.abs(newKg - oldKg) < 1e-9) return;
    const factor = newKg / oldKg;
    const scaled = rcRows.map((r) => ({ ...r }));
    activeIdxs.forEach(({ r, i }) => {
      if (kgOf(r) > 0) scaled[i].kg = String(safeRound(kgOf(r) * factor));
    });
    const newTotal = activeIdxs.reduce((a, { i }) => a + Number(scaled[i].kg || 0), 0);
    const residual = round6(newKg - newTotal);
    if (Math.abs(residual) > 1e-6 && activeIdxs.length) {
      const lastIdx = activeIdxs[activeIdxs.length - 1].i;
      scaled[lastIdx].kg = String(safeRound(Number(scaled[lastIdx].kg || 0) + residual));
    }
    setRcRows(scaled);
    notify(
      `وزن الباتشة ${fmtKg(newKg)} كجم — أُعيد ضبط كل المكوّنات بمعامل ×${factor.toFixed(6)} مع الحفاظ على النسب`,
      "info",
    );
  };

  const startEditRecipe = (r: any) => {
    const ver = (r.versions || []).find((v: any) => v.version_no === r.current_version_no) || r.versions?.[0];
    const items: any[] = ver?.items || [];
    setRcEditId(r.id);
    setRcCode(r.code);
    setRcName(r.name);
    // عند تحميل تركيبة قائمة نستخدم وزنها كما هو دون إعادة ضبط
    setRcBatch(String(r.default_batch_size_kg ?? ""));
    setRcMix(String(r.default_mix_time_s ?? ""));
    setRcOilEn(!!r.oil_enabled);
    setRcOilDly(String(r.oil_delay_s ?? ""));
    setRcOilDur(String(r.oil_duration_s ?? ""));
    setRcManAdd(!!r.manual_add_enabled);
    setRcMfg(String(r.manufacturing_cost_per_ton ?? ""));
    setRcPolicy(String(r.pricing_policy || ver?.pricing_policy || ""));
    const batchForRows = Number(r.default_batch_size_kg || 0);
    setRcRows(
      items.map((it: any) => {
        /* 2.11.2 — بطاقة الخامة تسبق الوسم المحفوظ عند تحميل التركيبة للتعديل.
           تركيبة سُجّل فيها سطر الزيت كـ MANUAL_ADD (أُنشئت قبل تعليم الصنف «سائل»)
           كانت تُحمَّل كإضافة يدوية، فيُعاد حفظها بالخطأ نفسه كل مرة، ويظل الخط
           ينتظر وزن الزيت عند الميزان وهو يُضخ في الخلاط. الوسم المحفوظ لا يُقبل
           إذا كانت البطاقة تقول «زيت/سائل». */
        const savedOil = it.dosing_type === "OIL_PUMP";
        const cardOil = !!materials.find((m) => String(m.id) === String(it.material_id))?.is_oil_liquid;
        const oil = savedOil || cardOil;
        const manual = !oil && it.dosing_type === "MANUAL_ADD";
        const kg =
          it.target_qty_per_batch_kg ??
          (batchForRows > 0 ? (Number(it.percentage || 0) * batchForRows) / 100 : 0);
        return {
          material_id: String(it.material_id),
          kg: manual || oil || kg ? String(Math.round(Number(kg) * 1e6) / 1e6) : String(it.percentage),
          enabled: true,
          manual,
          oil,
        };
      })
    );
    if (!hasPerm("recipe.manage")) notify("التعديل يحتاج صلاحية إدارة التركيبات", "error");
    else notify(`التركيبة ${r.code} محمّلة في النموذج — عدّل ثم «حفظ إصدار جديد»`, "info");
  };

  const removeRecipe = async (r: any) => {
    try {
      const res = await apiDelete<any>(`/api/recipes/${r.id}`);
      notify(res.message_ar || "تم تنفيذ الحذف", "success");
      if (rcEditId === r.id) {
        setRcEditId(null);
        setRcCode("");
        setRcName("");
      }
      reloadAll();
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const openBatchDetails = async (id: number) => {
    const d = await apiGet(`/api/batches/${id}`);
    setFixWeight("");
    setFixReason("");
    setSelectedBatch(d);
  };

  const canPrintTicket = hasPerm("print.batch_ticket") || hasPerm("print.production");

  const printTicket = (batchId: number, fmt: "print" | "pdf") => {
    if (!canPrintTicket) {
      notify("طباعة تذاكر الوزن تحتاج صلاحية طباعة يمنحها مدير النظام", "error");
      return;
    }
    const tok = encodeURIComponent(getAuthToken() || "");
    // Rendered inside the workstation — never in an external browser window.
    showInAppDocument({
      title: `تذكرة وزن الباتشة #${batchId}`,
      subtitle: "مستند داخلي مبني على بيانات الباتشات الفعلية المسجلة",
      url: `/api/reports/batch_weight_ticket/${fmt}?batch_id=${batchId}&include_simulated=false&token=${tok}`,
      filename: `batch_weight_ticket_${batchId}.${fmt === "pdf" ? "pdf" : "html"}`,
    });
  };

  if (mode === "F2_PRODUCTION") {
    return (
      <div className="space-y-3">
        {/* Industrial Sub-Navigation Bar */}
        <div className="ui-tabs">
          {[
            { id: "workorders", label: "أوامر التشغيل وتحميل الخط", icon: ClipboardList, perm: "workorder.view" },
            { id: "batches", label: "سجل الباتشات الفعلي وتذاكر الوزن", icon: FileCheck2, perm: "batch.view" },
            { id: "kpis", label: "مؤشرات الأداء التنفيذية للمصنع", icon: BarChart3, perm: "scada.view" },
          ]
            .filter((tb) => hasPerm(tb.perm))
            .map((tb) => {
            const Icon = tb.icon;
            return (
              <button
                key={tb.id}
                onClick={() => setSubTab(tb.id)}
                className={`ui-tab ${subTab === tb.id ? "ui-tab-active" : ""}`}
              >
                <Icon className="w-4 h-4" /> {tb.label}
              </button>
            );
          })}
        </div>

        {/* SUB-TAB 1: WORK ORDERS */}
        {subTab === "workorders" && (
          <div className="space-y-3">
            {siemens && hasPerm("workorder.manage") && <SiloSettings/>}
            {/* مؤشرات سريعة بألوان دلالية — بدل جدول جاف بلا سياق */}
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
              {[
                {
                  label: "أوامر تشغيل مسجّلة",
                  value: String(workOrders.length),
                  hint: `${workOrders.filter((w: any) => w.is_toll).length} منها تصنيع لدى الغير`,
                  tone: "var(--brand)",
                  grad: "var(--grad-brand)",
                  icon: ClipboardCheck,
                },
                {
                  label: "قيد التشغيل الآن",
                  value: String(workOrders.filter((w: any) => w.status !== "COMPLETED" && w.status !== "CANCELLED").length),
                  hint: "أوامر لم تُقفل بعد",
                  tone: "var(--warn)",
                  grad: "var(--grad-sun)",
                  icon: Activity,
                },
                {
                  label: "باتشات مكتملة",
                  value: String(workOrders.reduce((acc: number, w: any) => acc + (Number(w.completed_batches) || 0), 0)),
                  hint: "من إجمالي الباتشات المخططة",
                  tone: "var(--ok)",
                  grad: "var(--grad-mint)",
                  icon: CheckCircle,
                },
                {
                  label: "إنتاج فعلي (كجم)",
                  value: workOrders
                    .reduce((acc: number, w: any) => acc + (Number(w.actual_produced_kg) || 0), 0)
                    .toLocaleString(numLocale(), { maximumFractionDigits: 0 }),
                  hint: "وزن المنتج المسجّل على الميزان",
                  tone: "var(--info)",
                  grad: "var(--grad-sky)",
                  icon: Boxes,
                },
              ].map((k) => {
                const Icon = k.icon;
                return (
                  <div key={k.label} className="ui-stat">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11.5px] font-extrabold ui-subtle">{k.label}</span>
                      <span
                        className="inline-flex items-center justify-center w-7 h-7 rounded-xl text-white shrink-0"
                        style={{ background: k.grad, boxShadow: "var(--shadow-sm)" }}
                      >
                        <Icon className="w-4 h-4" />
                      </span>
                    </div>
                    <div className="font-mono font-extrabold text-2xl leading-tight mt-1" style={{ color: k.tone }}>
                      {k.value}
                    </div>
                    <div className="text-[10.5px] ui-subtle mt-0.5">{k.hint}</div>
                  </div>
                );
              })}
            </div>
            {activeWo ? (
              <div className="rounded border-r-4 border-emerald-400 bg-emerald-500/10 px-3 py-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px]">
                <span className="font-extrabold text-emerald-400">
                  الأمر النشط على الخط: {activeWo.order_number}
                </span>
                <span>العميل: <b>{activeWo.customer_name}</b></span>
                <span>التركيبة: <b>{activeWo.recipe_name}</b> ({activeWo.recipe_code} v{activeWo.recipe_version_no})</span>
                <span className="font-mono">
                  الباتشات: {activeWo.completed_batches} / {activeWo.planned_batches}
                </span>
                {activeWo.technician_name && <span>فني التشغيل: <b>{activeWo.technician_name}</b></span>}
                <span className="text-slate-400">
                  صادر من: {activeWo.issued_by} · {activeWo.created_at}
                </span>
                <button
                  onClick={async () => {
                    try {
                      setWoSheet(await apiGet<any>(`/api/work-orders/${activeWo.id}`));
                    } catch (e: any) {
                      notify(e.message, "error");
                    }
                  }}
                  className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px] mr-auto"
                >
                  عرض تفاصيل الأمر
                </button>
                <span className="text-[10px] text-emerald-300/80">
                  يُستأنف تلقائياً بعد انقطاع الكهرباء — لا حاجة لإصدار أمر جديد
                </span>
              </div>
            ) : (
              <div className="rounded border-r-4 border-slate-400 bg-slate-500/10 px-3 py-2 text-[11.5px] text-slate-400">
                لا يوجد أمر تشغيل نشط على الخط — يصدر المحاسب أمراً بالتركيبة وعدد الباتشات والعميل وفني التشغيل،
                ثم يُحمَّل على الخط ويُستأنف تلقائياً بعد أي إعادة تشغيل.
              </div>
            )}
            {/* مدخل واحد لإصدار أي أمر: للمصنع أو لدى الغير — من نفس الكتالوج المركزي */}
            {hasPerm("workorder.manage") && (
              <div className="rounded-xl border px-3 py-2.5 flex flex-wrap items-center gap-x-3 gap-y-2"
                style={{ borderColor: "var(--line)", background: "color-mix(in srgb, var(--brand) 6%, transparent)" }}>
                <span className="inline-flex items-center justify-center w-8 h-8 rounded-xl text-white shrink-0"
                  style={{ background: "var(--grad-brand)" }}>
                  <ClipboardList className="w-4 h-4" />
                </span>
                <div className="min-w-0">
                  <div className="font-extrabold text-[12.5px] leading-tight">إصدار أمر شغل</div>
                  <div className="text-[10.5px] ui-subtle leading-tight">
                    قرار واحد: للمصنع أم تصنيع لدى الغير · تركيبة وخامات من كتالوج واحد · ورؤية التغطية قبل الإصدار
                  </div>
                </div>
                <button
                  className="mr-auto hmi-btn hmi-btn-start py-1 px-3 text-[11.5px]"
                  onClick={() => setComposerOpen(true)}
                >
                  <Plus className="w-4 h-4" /> أمر شغل جديد
                </button>
              </div>
            )}

            <UnifiedProductionDialog
              open={!!produceRef}
              orderRef={produceRef}
              notify={notify}
              onClose={() => setProduceRef(null)}
              onDone={() => void reloadAll()}
            />

            <WorkOrderComposer
              open={composerOpen}
              onClose={() => setComposerOpen(false)}
              notify={notify}
              initialScope="PLANT"
              canManagePlant={hasPerm("workorder.manage")}
              canManageToll={hasPerm("toll.manage") || hasPerm("toll.execute")}
              onCreated={() => {
                setComposerOpen(false);
                void reloadAll();
              }}
            />

            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>جدول أوامر التشغيل ونسب الإنجاز الفعلي من خط الإنتاج</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-3 py-2.5 text-right">رقم الأمر</th>
                      <th className="px-3 py-2.5 text-right">العميل</th>
                      <th className="px-3 py-2.5 text-right">نوع الأمر</th>
                      <th className="px-3 py-2.5 text-right">التركيبة</th>
                      <th className="px-3 py-2.5 text-right">المطلوب</th>
                      <th className="px-3 py-2.5 text-right">الباتشات</th>
                      <th className="px-3 py-2.5 text-right">المنتج الفعلي</th>
                      <th className="px-3 py-2.5 text-right">نسبة الإنجاز</th>
                      <th className="px-3 py-2.5 text-right">الحالة</th>
                      <th className="px-3 py-2.5 text-right">إجراء</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {workOrders.length ? (
                      workOrders.map((w) => (
                        <tr
                          key={`${w.source}-${w.id}`}
                          className={`hover:bg-slate-100 dark:hover:bg-[#172636] ${
                            freshWoKeys.has(`${w.source}-${w.id}`) ? "row-live-new" : ""
                          }`}
                          title={freshWoKeys.has(`${w.source}-${w.id}`) ? "وصل الآن من جهاز آخر" : undefined}
                        >
                          <td className="px-3 py-2 font-mono font-bold text-amber-400">{w.order_number}</td>
                          <td className="px-3 py-2 font-bold">{w.customer_name}</td>
                          <td className="px-3 py-2">
                            <span
                              className="ui-chip"
                              style={
                                w.is_toll
                                  ? { borderColor: "color-mix(in srgb, var(--info) 55%, var(--line))", color: "var(--info)", background: "color-mix(in srgb, var(--info) 14%, transparent)" }
                                  : { borderColor: "color-mix(in srgb, var(--ok) 45%, var(--line))", color: "var(--ok)", background: "color-mix(in srgb, var(--ok) 12%, transparent)" }
                              }
                              title={
                                w.is_toll
                                  ? "أمر تصنيع لدى الغير — يستهلك خامات العميل، وعند العجز يُسحب من مخزون المصنع بموافقة المحاسب"
                                  : "أمر للمصنع — يستهلك خامات مخزون المصنع"
                              }
                            >
                              {w.is_toll ? "تصنيع لدى الغير" : "للمصنع"}
                            </span>
                            <div className="text-[10px] ui-subtle mt-0.5" title="سياسة التغطية المحفوظة على الأمر — حُسمت وقت الإصدار">
                              {POLICY_LABELS_AR[w.coverage_policy] || "تحقق من المخزون"}
                            </div>
                          </td>
                          <td className="px-3 py-2">
                            {w.recipe_name} <span className="font-mono text-slate-400">(v{w.recipe_version_no})</span>
                          </td>
                          <td className="px-3 py-2 font-mono">{w.total_required_kg} كجم</td>
                          <td className="px-3 py-2 font-mono font-bold">
                            {w.is_toll ? "—" : `${w.completed_batches} / ${w.planned_batches}`}
                          </td>
                          <td className="px-3 py-2 font-mono">{w.actual_produced_kg} كجم</td>
                          <td className="px-3 py-2 min-w-[120px]">
                            <div className="w-full h-2 rounded bg-slate-700 overflow-hidden">
                              <div
                                className="h-full bg-emerald-500"
                                style={{ width: `${Math.min(100, w.progress_pct)}%` }}
                              />
                            </div>
                            <div className="font-mono text-[10.5px] mt-0.5">{w.progress_pct}%</div>
                          </td>
                          <td className="px-3 py-2 font-mono">{w.status}</td>
                          <td className="px-3 py-2">
                            <div className="flex flex-wrap gap-1">
                            {!w.is_toll && (
                              <button
                                onClick={() =>
                                  showInAppDocument({
                                    title: `أمر تشغيل ${w.order_number}`,
                                    subtitle: `${w.customer_name} · ${w.recipe_name}`,
                                    url: `/api/documents/work-order/${w.id}`,
                                    filename: `${w.order_number}.html`,
                                  })
                                }
                                className="hmi-btn hmi-btn-neutral py-1 px-2.5"
                                title="طباعة أمر التشغيل A4 للتوقيع على الخط"
                              >
                                <Printer className="w-3.5 h-3.5" /> طباعة
                              </button>
                            )}
                            <button
                              onClick={() => setProduceRef(w.order_number)}
                              className="hmi-btn hmi-btn-navy py-1 px-2.5"
                              title={
                                w.is_toll
                                  ? "تسجيل إنتاج أمر الغير: الصرف من أمانة العميل والعجز بالسياسة المحفوظة"
                                  : "ورقة إنتاج الأمر: الباتشات المسجّلة من الخط"
                              }
                            >
                              <Factory className="w-3.5 h-3.5" /> {w.is_toll ? "تسجيل إنتاج" : "ورقة الإنتاج"}
                            </button>
                            {w.is_toll ? (
                              <span className="ui-chip" title="خامات هذا الأمر ملك للعميل — لا تُخصم من مخزون المصنع إلا عند العجز وبفاتورة">
                                <FileCheck2 className="w-3.5 h-3.5" /> ملك العميل
                              </span>
                            ) : (
                              <button
                                onClick={async () => {
                                  try {
                                    setWoSheet(await apiGet<any>(`/api/work-orders/${w.id}`));
                                  } catch (e: any) {
                                    notify(e.message, "error");
                                  }
                                }}
                                className="hmi-btn hmi-btn-neutral py-1 px-2.5"
                                title="تفاصيل التركيبة والإضافات والباتشات تحت هذا الأمر"
                              >
                                <FileCheck2 className="w-3.5 h-3.5" /> تفاصيل
                              </button>
                            )}
                            {hasPerm("workorder.manage") && (
                              <>
                                <button
                                  onClick={() => setWoEdit({ ...w })}
                                  disabled={woLocked(w)}
                                  className="hmi-btn hmi-btn-neutral py-1 px-2.5 disabled:opacity-40"
                                  title={
                                    woLocked(w)
                                      ? "أمر التشغيل دخل حيّز التنفيذ على الخط — لا يُعدَّل بعد التحميل أو بدء الإنتاج"
                                      : "تعديل بيانات الأمر (الكمية/الباتشة/الفني/الملاحظات) قبل التنفيذ"
                                  }
                                >
                                  <Pencil className="w-3.5 h-3.5" /> تعديل
                                </button>
                                <button
                                  onClick={() =>
                                    confirmCmd(
                                      `حذف أمر التشغيل ${w.order_number}`,
                                      woLocked(w)
                                        ? "أمر التشغيل دخل حيّز التنفيذ — الحذف متاح لمدير النظام فقط من «مركز البيانات» بتأكيد صريح."
                                        : "سيُحذف الأمر نهائياً وتُفرَج حجوزات خاماته. لا يمكن التراجع.",
                                      async () => {
                                        try {
                                          const res = await apiDelete<any>(`/api/work-orders/${w.id}`);
                                          notify(res.message_ar || "تم الحذف", "success");
                                          reloadAll();
                                        } catch (e: any) {
                                          notify(e.message, "error");
                                        }
                                      },
                                    )
                                  }
                                  disabled={woLocked(w)}
                                  className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-rose-400 disabled:opacity-40"
                                  title={woLocked(w) ? "مقفول بعد التنفيذ" : "حذف أمر لم يبدأ تنفيذه"}
                                >
                                  <Trash2 className="w-3.5 h-3.5" /> حذف
                                </button>
                              </>
                            )}
                            {!w.is_toll && hasPerm("workorder.dispatch") && w.status !== "COMPLETED" && w.status !== "CANCELLED" && (
                              <button
                                onClick={async () => {
                                  try {
                                    const res = await activateOrder(w.id);
                                    notify(res.message_ar, "success");
                                    reloadAll();
                                  } catch (e: any) {
                                    notify(e.message, "error");
                                  }
                                }}
                                className="hmi-btn hmi-btn-neutral py-1 px-2.5"
                                title="اجعل هذا الأمر هو أمر الشاشة النشط (يُستأنف تلقائياً بعد إعادة التشغيل)"
                              >
                                <CheckCircle className="w-3.5 h-3.5" /> تفعيل على الشاشة
                              </button>
                            )}
                            {!siemens && !w.is_toll && hasPerm("workorder.dispatch") && w.status !== "COMPLETED" && w.status !== "CANCELLED" && (
                              <button
                                onClick={() =>
                                  confirmCmd(
                                    `تحميل الأمر ${w.order_number} إلى الـ PLC`,
                                    "سيتحقق النظام من اتصال الـ PLC وخلو الخط من الأعطال وتوقفه، ثم يرسل الوزن المستهدف وعدد الباتشات وأزمنة الخلط والزيت مع مطابقة القراءة العكسية (Read-Back).",
                                    async () => {
                                      await apiPost(`/api/work-orders/${w.id}/dispatch`, {});
                                      notify(`تم تحميل الأمر ${w.order_number} إلى الـ PLC بنجاح`, "success");
                                      reloadAll();
                                    }
                                  )
                                }
                                className="hmi-btn hmi-btn-amber py-1 px-2.5"
                              >
                                <Send className="w-3.5 h-3.5" /> تحميل للـ PLC
                              </button>
                            )}
                            </div>
                          </td>
                        </tr>
                      ))
                    ) : (
                      <tr>
                        <td colSpan={10} className="py-8 text-center text-slate-400">
                          لا توجد أوامر تشغيل مسجلة حالياً
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            {woEdit && (
              <div className="fixed inset-0 z-50 bg-black/60 flex items-start justify-center p-4 overflow-y-auto">
                <div className="scada-panel w-full max-w-lg my-10">
                  <div className="scada-panel-header flex items-center justify-between">
                    <span>تعديل أمر التشغيل {woEdit.order_number}</span>
                    <button onClick={() => setWoEdit(null)} className="hmi-btn hmi-btn-neutral py-0.5 px-2">
                      <X className="w-3.5 h-3.5" /> إغلاق
                    </button>
                  </div>
                  <div className="p-3 form-grid">
                    <div className="form-field">
                      <span className="form-label">الكمية المطلوبة (كجم)</span>
                      <input
                        className="field-input numeric"
                        value={woEdit.total_required_kg ?? ""}
                        onChange={(e) => setWoEdit({ ...woEdit, total_required_kg: e.target.value })}
                      />
                    </div>
                    <div className="form-field">
                      <span className="form-label">حجم الباتشة (كجم)</span>
                      <input
                        className="field-input numeric"
                        value={woEdit.batch_size_kg ?? ""}
                        onChange={(e) => setWoEdit({ ...woEdit, batch_size_kg: e.target.value })}
                      />
                    </div>
                    <div className="form-field field-wide">
                      <span className="form-label">فني التشغيل</span>
                      <input
                        className="field-input"
                        value={woEdit.technician_name ?? ""}
                        onChange={(e) => setWoEdit({ ...woEdit, technician_name: e.target.value })}
                      />
                    </div>
                    <div className="form-field field-wide">
                      <span className="form-label">ملاحظات</span>
                      <textarea
                        className="field-input"
                        style={{ height: "auto", paddingTop: 6, paddingBottom: 6 }}
                        rows={2}
                        value={woEdit.notes ?? ""}
                        onChange={(e) => setWoEdit({ ...woEdit, notes: e.target.value })}
                      />
                    </div>
                  </div>
                  <div className="px-3 pb-3 flex items-center gap-2">
                    <button
                      onClick={async () => {
                        try {
                          const res = await apiPut<any>(`/api/work-orders/${woEdit.id}`, {
                            total_required_kg: woEdit.total_required_kg,
                            batch_size_kg: woEdit.batch_size_kg,
                            technician_name: woEdit.technician_name,
                            notes: woEdit.notes,
                          });
                          notify(res.message_ar || "تم التعديل", "success");
                          setWoEdit(null);
                          reloadAll();
                        } catch (e: any) {
                          notify(e.message, "error");
                        }
                      }}
                      className="hmi-btn hmi-btn-start py-1 px-3"
                    >
                      <CheckCircle className="w-3.5 h-3.5" /> حفظ
                    </button>
                    <button onClick={() => setWoEdit(null)} className="hmi-btn hmi-btn-neutral py-1 px-3">
                      إلغاء
                    </button>
                    <span className="text-[10.5px] ui-subtle mr-auto">
                      التعديل مقفول بعد تحميل الأمر على الخط أو بدء أول باتشة
                    </span>
                  </div>
                </div>
              </div>
            )}
            {woSheet && (
              <div className="fixed inset-0 z-[65] bg-black/75 flex items-center justify-center p-3" dir="rtl">
                <div className="scada-panel w-full max-w-4xl max-h-[92vh] overflow-hidden flex flex-col">
                  <div className="scada-panel-header">
                    <span>
                      أمر تشغيل {woSheet.order_number} — {woSheet.recipe_name} ({woSheet.recipe_code} ·
                      إصدار v{woSheet.recipe_version_no})
                    </span>
                    <button onClick={() => setWoSheet(null)} className="hmi-btn hmi-btn-neutral py-1 px-2">
                      <X className="w-3.5 h-3.5" /> إغلاق
                    </button>
                  </div>
                  <div className="p-3 space-y-3 overflow-y-auto text-xs">
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                      {[
                        ["العميل", woSheet.customer_name],
                        ["الحالة", woSheet.status],
                        ["تاريخ الإصدار", woSheet.created_at],
                        ["صادر من", `${woSheet.issued_by} (${woSheet.issued_by_role || "—"})`],
                        ["فني التشغيل", woSheet.technician_name || "—"],
                        ["عدد الباتشات", `${woSheet.completed_batches} / ${woSheet.planned_batches}`],
                        ["وزن الباتشة", `${woSheet.batch_size_kg} كجم`],
                        ["إجمالي المطلوب", `${woSheet.total_required_kg} كجم`],
                        ["زمن الخلط", `${woSheet.mix_time_s} ثانية`],
                        [
                          "الزيت",
                          woSheet.oil_enabled
                            ? `${Number(woSheet.oil_liters || 0).toFixed(2)} لتر — ${woSheet.oil_duration_s}ث (تأخير ${woSheet.oil_delay_s}ث بعد بدء الخلط)`
                            : "بدون زيت في التركيبة",
                        ],
                        [
                          "وزن الميزان (صوامع)",
                          `${Number(woSheet.raw_weight_kg ?? woSheet.batch_size_kg ?? 0).toFixed(2)} كجم`,
                        ],
                        [
                          "إضافات يدوية",
                          `${Number(woSheet.manual_add_kg || 0).toFixed(2)} كجم — إضافة يدوية بمعرفة المشغّل`,
                        ],
                        ["المنتج الفعلي", `${woSheet.actual_produced_kg} كجم`],
                      ].map(([k, v]: any) => (
                        <div key={k} className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D]">
                          <div className="text-[10px] text-slate-500">{k}</div>
                          <div className="font-bold">{v ?? "—"}</div>
                        </div>
                      ))}
                    </div>

                    {woSheet.breakdown && (
                      <>
                        <div>
                          <div className="font-extrabold text-amber-400 mb-1">
                            مكونات الصومعة / الهوبر ({woSheet.breakdown.base_materials.length})
                          </div>
                          <table className="w-full text-[11px]">
                            <thead className="bg-[#032E47] text-white">
                              <tr>
                                <th className="px-2 py-1 text-right">الخامة</th>
                                <th className="px-2 py-1 text-right">الكود</th>
                                <th className="px-2 py-1 text-right">النسبة</th>
                                <th className="px-2 py-1 text-right">كجم/باتشة</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                              {woSheet.breakdown.base_materials.map((m: any) => (
                                <tr key={m.material_id}>
                                  <td className="px-2 py-1 font-bold">{m.material_name}</td>
                                  <td className="px-2 py-1 font-mono text-slate-400">{m.material_code}</td>
                                  <td className="px-2 py-1 font-mono">{m.percentage}%</td>
                                  <td className="px-2 py-1 font-mono">{m.kg_per_batch}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>

                        <div>
                          <div className="font-extrabold text-amber-400 mb-1">
                            وقفة الإضافات اليدوية — {woSheet.breakdown.manual_additives.length} مادة بإجمالي{" "}
                            {woSheet.breakdown.manual_additives_kg} كجم لكل باتشة
                          </div>
                          {woSheet.breakdown.manual_additives.length ? (
                            <table className="w-full text-[11px]">
                              <thead className="bg-[#3A2A05] text-amber-200">
                                <tr>
                                  <th className="px-2 py-1 text-right">المادة</th>
                                  <th className="px-2 py-1 text-right">الكود</th>
                                  <th className="px-2 py-1 text-right">كجم/باتشة</th>
                                  <th className="px-2 py-1 text-right">النسبة</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                                {woSheet.breakdown.manual_additives.map((m: any) => (
                                  <tr key={m.material_id}>
                                    <td className="px-2 py-1 font-bold">{m.material_name}</td>
                                    <td className="px-2 py-1 font-mono text-slate-400">{m.material_code}</td>
                                    <td className="px-2 py-1 font-mono text-amber-300">{m.kg_per_batch}</td>
                                    <td className="px-2 py-1 font-mono">{m.percentage}%</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          ) : (
                            <div className="text-slate-400 text-[11px]">لا توجد إضافات يدوية في هذه التركيبة</div>
                          )}
                        </div>

                        {woSheet.breakdown.oil_materials.length > 0 && (
                          <div className="text-[11px]">
                            <span className="font-extrabold text-amber-400">الزيت: </span>
                            {woSheet.breakdown.oil_materials
                              .map((m: any) => `${m.material_name} ${m.kg_per_batch} كجم/باتشة`)
                              .join(" · ")}
                          </div>
                        )}
                      </>
                    )}

                    <div>
                      <div className="font-extrabold text-amber-400 mb-1">
                        الباتشات المسجلة تحت هذا الأمر ({woSheet.batches.length})
                      </div>
                      {woSheet.batches.length ? (
                        <table className="w-full text-[11px]">
                          <thead className="bg-[#032E47] text-white">
                            <tr>
                              <th className="px-2 py-1 text-right">رقم الباتشة</th>
                              <th className="px-2 py-1 text-right">التاريخ</th>
                              <th className="px-2 py-1 text-right">المشغّل</th>
                              <th className="px-2 py-1 text-right">المستهدف</th>
                              <th className="px-2 py-1 text-right">الفعلي</th>
                              <th className="px-2 py-1 text-right">الحالة</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                            {woSheet.batches.map((b: any) => (
                              <tr key={b.id}>
                                <td className="px-2 py-1 font-mono text-amber-400">{b.batch_number}</td>
                                <td className="px-2 py-1 font-mono">{b.production_date}</td>
                                <td className="px-2 py-1">{b.operator_name || "—"}</td>
                                <td className="px-2 py-1 font-mono">{b.target_weight_kg}</td>
                                <td className="px-2 py-1 font-mono">{b.actual_output_weight_kg}</td>
                                <td className="px-2 py-1 font-mono">{b.status}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      ) : (
                        <div className="text-slate-400 text-[11px]">
                          لم تُسجَّل باتشات بعد — تُربط تلقائياً برقم الأمر عند بدء الدورة على الخط
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* SUB-TAB 2: BATCH HISTORIAN */}
        {subTab === "batches" && (
          <div className="scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>سجل الباتشات التلقائي الموثق من إشارات الـ PLC الفعلية (Zero-Touch Batch Historian)</span>
              <button onClick={reloadAll} className="hmi-btn hmi-btn-neutral py-1 px-2.5">
                تحديث السجل
              </button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-[#032E47] text-white">
                  <tr>
                    <th className="px-3 py-2.5 text-right">رقم الباتشة</th>
                    <th className="px-3 py-2.5 text-right">التاريخ / التوقيت</th>
                    <th className="px-3 py-2.5 text-right">العميل</th>
                    <th className="px-3 py-2.5 text-right">أمر التشغيل</th>
                    <th className="px-3 py-2.5 text-right">التركيبة</th>
                    <th className="px-3 py-2.5 text-right">المستهدف</th>
                    <th className="px-3 py-2.5 text-right">المفرغ الفعلي</th>
                    <th className="px-3 py-2.5 text-right">الحيود</th>
                    <th className="px-3 py-2.5 text-right">الدقة</th>
                    <th className="px-3 py-2.5 text-right">الحالة</th>
                    <th className="px-3 py-2.5 text-right">شهادة الوزن</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                  {batches.length ? (
                    batches.map((b) => (
                      <tr key={b.id} className="hover:bg-slate-100 dark:hover:bg-[#172636]">
                        <td className="px-3 py-2 font-mono font-bold text-amber-400">{b.batch_number}</td>
                        <td className="px-3 py-2 font-mono">
                          {b.production_date} {b.started_at || ""}
                        </td>
                        <td className="px-3 py-2">{b.customer_name}</td>
                        <td className="px-3 py-2 font-mono">{b.work_order_number}</td>
                        <td className="px-3 py-2">{b.recipe_name}</td>
                        <td className="px-3 py-2 font-mono">{b.target_weight_kg} كجم</td>
                        <td className="px-3 py-2 font-mono font-extrabold text-emerald-400">
                          {b.actual_output_weight_kg} كجم
                        </td>
                        <td className="px-3 py-2 font-mono">
                          {b.weight_error_kg > 0 ? `+${b.weight_error_kg}` : b.weight_error_kg}
                        </td>
                        <td className="px-3 py-2 font-mono font-bold">{b.accuracy_pct}%</td>
                        <td className="px-3 py-2 font-mono">
                          {b.status}
                          {b.data_quality_flag ? (
                            <span
                              className="mr-1.5 ui-chip text-[10px] border-red-500/60 text-red-300"
                              title={`أوسمة جودة البيانات: ${b.data_quality_flag}${b.inventory_posted ? "" : " — لم يُرحَّل المخزون"}`}
                            >
                              ⚠ {b.data_quality_flag.includes("WEIGHT_MISSING") ? "وزن مفقود" : b.data_quality_flag.includes("WEIGHT_UNRELIABLE") ? "وزن غير موثوق" : "مراجعة"}
                              {b.inventory_posted ? "" : " · بلا ترحيل"}
                            </span>
                          ) : null}
                        </td>
                        <td className="px-3 py-2 flex gap-1.5">
                          <button
                            onClick={() => openBatchDetails(b.id)}
                            className="hmi-btn hmi-btn-navy py-1 px-2"
                          >
                            تحليل
                          </button>
                          <button
                            onClick={() => printTicket(b.id, "print")}
                            className="hmi-btn hmi-btn-amber py-1 px-2"
                          >
                            <Printer className="w-3.5 h-3.5" /> A4
                          </button>
                        </td>
                      </tr>
                    ))
                  ) : (
                    <tr>
                      <td colSpan={11} className="py-8 text-center text-slate-400">
                        تُسجل الباتشات آلياً فور اكتمال دورات الوزن والخلط على وحدة الـ PLC
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* SUB-TAB 3: PLANT EXECUTIVE KPIs */}
        {subTab === "kpis" && dashboard && (
          <div className="space-y-3">
            <div className="grid grid-cols-2 lg:grid-cols-6 gap-3">
              {[
                {
                  lbl: "إنتاج اليوم المعتمد",
                  val: `${dashboard.production?.daily_tons || 0} طن`,
                  sub: `${dashboard.production?.daily_batches || 0} باتشة`,
                },
                {
                  lbl: "إنتاج الأسبوع / الشهر",
                  val: `${dashboard.production?.weekly_tons || 0} / ${dashboard.production?.monthly_tons || 0} طن`,
                  sub: `معدل: ${dashboard.production?.production_rate_tph || 0} طن/س`,
                },
                {
                  lbl: "متوسط دقة الميزان",
                  val: `${dashboard.quality?.avg_accuracy_pct || 0}%`,
                  sub: `متوسط حيود: ${dashboard.quality?.avg_abs_error_kg || 0} كجم`,
                },
                {
                  lbl: "كفاءة إنجاز الأوامر",
                  val: `${dashboard.production?.efficiency_pct || 0}%`,
                  sub: `زمن الدورة: ${dashboard.production?.avg_batch_time_s || 0}ث`,
                },
                {
                  lbl: "رصيد مخازن الخامات",
                  val: `${dashboard.inventory?.total_raw_stock_tons || 0} طن`,
                  sub: `نواقص: ${dashboard.inventory?.low_stock_count || 0} صنف`,
                },
                {
                  lbl: "رصيد المنتج التام",
                  val: `${dashboard.inventory?.finished_stock_tons || 0} طن`,
                  sub: `المسلم للعملاء: ${dashboard.customers?.total_delivered_tons || 0} طن`,
                },
              ].map((k, idx) => (
                <div key={idx} className="scada-panel p-3 border-t-2 border-t-amber-400">
                  <div className="text-[11px] text-slate-400">{k.lbl}</div>
                  <div className="text-xl font-extrabold font-mono mt-1">{k.val}</div>
                  <div className="text-[11px] text-slate-400 mt-1">{k.sub}</div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Batch Certificate Modal */}
        {selectedBatch && (
          <div
            className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
            onClick={() => setSelectedBatch(null)}
          >
            <div
              className="scada-panel w-full max-w-3xl max-h-[88vh] overflow-y-auto border-t-4 border-t-amber-400"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="scada-panel-header py-3 px-4">
                <span>شهادة تحليل وتوثيق الباتشة — {selectedBatch.batch_number}</span>
                <button onClick={() => setSelectedBatch(null)} className="hmi-btn hmi-btn-neutral py-1 px-2">
                  <X className="w-4 h-4" /> إغلاق
                </button>
              </div>
              <div className="p-4 space-y-3 text-xs">
                <div className="grid grid-cols-3 sm:grid-cols-6 gap-2">
                  {[
                    ["المطلوب SP", `${selectedBatch.weights?.weight_sp_kg || 0} kg`],
                    ["نقطة القطع", `${selectedBatch.weights?.cutoff_wt_kg || 0} kg`],
                    ["الصافي المستقر", `${selectedBatch.weights?.actual_net_wt_kg || 0} kg`],
                    ["إضافة يدوية", `${selectedBatch.weights?.manual_added_wt_kg || 0} kg`],
                    ["المفرغ النهائي", `${selectedBatch.weights?.total_discharged_wt_kg || 0} kg`],
                    ["نسبة الدقة", `${selectedBatch.weights?.accuracy_pct || 0}%`],
                  ].map(([lbl, val], i) => (
                    <div key={i} className="p-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                      <div className="text-[10px] text-slate-400">{lbl}</div>
                      <div className="font-mono font-extrabold text-sm mt-0.5 text-emerald-400">{val}</div>
                    </div>
                  ))}
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
                  {[
                    ["أمر التشغيل", selectedBatch.work_order_number || "—"],
                    ["فني التشغيل", selectedBatch.technician_name || "—"],
                    ["التركيبة", selectedBatch.recipe_code || selectedBatch.recipe],
                    ["المشغّل", selectedBatch.operator_name || "—"],
                  ].map(([lbl, val]: any) => (
                    <div key={lbl} className="p-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                      <div className="text-[10px] text-slate-400">{lbl}</div>
                      <div className="font-bold mt-0.5">{val}</div>
                    </div>
                  ))}
                </div>

                {String(selectedBatch.data_quality_flag || "")
                  .split(",")
                  .some((f: string) => {
                    const t = f.trim();
                    return t.startsWith("WEIGHT_") || t === "COUNTER_GAP";
                  }) && (
                  <div className="p-3 rounded border border-red-500/60 bg-red-500/10 space-y-2">
                    <div className="font-extrabold text-red-300">
                      ⚠ جودة بيانات هذه الباتشة تحتاج مراجعة ({selectedBatch.data_quality_flag})
                      {selectedBatch.inventory_posted ? "" : " — لم يُرحَّل استهلاك المخزن."}
                    </div>
                    <div className="text-[11px] text-slate-300">
                      {selectedBatch.data_quality_flag.includes("WEIGHT_MISSING")
                        ? "اكتملت الباتشة دون قراءة وزن فعلية من الميزان. "
                        : selectedBatch.data_quality_flag.includes("WEIGHT_UNRELIABLE")
                          ? "قراءة الميزان عند الاكتمال غير موثوقة (غير مستقرة أو غير مصفّرة). "
                          : "فُقدت فريمات وسيطة عند قفزة عداد الباتشات. "}
                      سجّل الوزن الفعلي المقروء من الميزان مع سبب المراجعة لتصحيح السجل وترحيل الاستهلاك
                      (يُحفظ اسمك والسبب في سجل المراجعة).
                    </div>
                    {hasPerm("workorder.manage") ? (
                      <div className="flex items-end gap-2 flex-wrap">
                        <input
                          type="number"
                          step="0.1"
                          min="0.1"
                          placeholder="الوزن الفعلي (كجم)"
                          value={fixWeight}
                          onChange={(e) => setFixWeight(e.target.value)}
                          className="px-2.5 py-1.5 rounded font-mono bg-white dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54] w-40"
                        />
                        <input
                          type="text"
                          placeholder="سبب التصحيح (إلزامي)"
                          value={fixReason}
                          onChange={(e) => setFixReason(e.target.value)}
                          className="px-2.5 py-1.5 rounded bg-white dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54] w-64"
                        />
                        <button
                          className="hmi-btn hmi-btn-amber"
                          disabled={!fixWeight || Number(fixWeight) <= 0 || fixReason.trim().length < 3}
                          onClick={async () => {
                            try {
                              const res = await apiPost<any>(`/api/batches/${selectedBatch.id}/weight-correction`, {
                                weight_kg: Number(fixWeight),
                                reason: fixReason.trim(),
                              });
                              notify(res.message_ar, "success");
                              setFixWeight("");
                              setFixReason("");
                              setSelectedBatch(null);
                              reloadAll();
                            } catch (e: any) {
                              notify(e.message, "error");
                            }
                          }}
                        >
                          <CheckCircle className="w-4 h-4" /> تصحيح الوزن وترحيل المخزون
                        </button>
                      </div>
                    ) : (
                      <div className="text-[11px] text-amber-300">تصحيح الوزن متاح للمشرف/مدير الإنتاج فقط.</div>
                    )}
                  </div>
                )}

                {(selectedBatch.manual_additions || []).length > 0 ? (
                  <div>
                    <div className="font-extrabold text-amber-400 mb-1">
                      الإضافات اليدوية المسجلة على هذه الباتشة ({selectedBatch.manual_additions.length} مادة)
                    </div>
                    <table className="w-full text-[11px]">
                      <thead className="bg-[#3A2A05] text-amber-200">
                        <tr>
                          <th className="px-2 py-1 text-right">المادة</th>
                          <th className="px-2 py-1 text-right">المخطط (كجم)</th>
                          <th className="px-2 py-1 text-right">الفعلي (كجم)</th>
                          <th className="px-2 py-1 text-right">الفرق</th>
                          <th className="px-2 py-1 text-right">زيادة الميزان</th>
                          <th className="px-2 py-1 text-right">الوقت</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                        {selectedBatch.manual_additions.map((m: any, i: number) => (
                          <tr key={i}>
                            <td className="px-2 py-1 font-bold">{m.material_name}</td>
                            <td className="px-2 py-1 font-mono">{m.planned_kg}</td>
                            <td className="px-2 py-1 font-mono text-amber-300">{m.actual_kg}</td>
                            <td className={`px-2 py-1 font-mono ${Math.abs(m.deviation_kg) < 0.02 ? "text-emerald-400" : "text-red-400"}`}>
                              {m.deviation_kg > 0 ? "+" : ""}
                              {m.deviation_kg}
                            </td>
                            <td className="px-2 py-1 font-mono text-slate-400">
                              {m.verified_delta_kg === null || m.verified_delta_kg === undefined ? "—" : m.verified_delta_kg}
                            </td>
                            <td className="px-2 py-1 font-mono text-[10px] text-slate-400">{m.recorded_at}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="text-[11px] text-slate-400">
                    لا توجد إضافات يدوية مسجلة على هذه الباتشة (تُسجَّل من شاشة التشغيل أثناء وقفة الإضافة).
                  </div>
                )}

                <div className="flex justify-end gap-2">
                  <button onClick={() => printTicket(selectedBatch.id, "print")} className="hmi-btn hmi-btn-amber">
                    <Printer className="w-4 h-4" /> طباعة تذكرة وزن A4
                  </button>
                  <button onClick={() => printTicket(selectedBatch.id, "pdf")} className="hmi-btn hmi-btn-navy">
                    <Download className="w-4 h-4" /> تحميل PDF
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    );
  }

  // F3: FORMULATION & SMART COST CALCULATOR
  return (
    <div className="space-y-3">
      <div className="ui-tabs">
        {hasPerm("recipe.view") && (
          <button
            onClick={() => setSubTab("recipes")}
            className={`ui-tab ${subTab === "recipes" ? "ui-tab-active" : ""}`}
          >
            <FlaskConical className="w-4 h-4" /> التركيبات المعتمدة وإصداراتها
          </button>
        )}
        {hasPerm("recipe.view") && (
          <button
            onClick={() => setSubTab("calculator")}
            className={`ui-tab ${subTab === "calculator" ? "ui-tab-active" : ""}`}
          >
            <Calculator className="w-4 h-4" /> حاسبة الخلطات ومطابقة الأرصدة
          </button>
        )}
      </div>

      {subTab === "recipes" && (
        <div className="space-y-3">
          {/* باني التركيبة فوق، وسجل التركيبات والإصدارات تحته بعرض الشاشة كامل —
              كانا جنباً إلى جنب فتضيق الحقول ويُقصّ الجدول. */}
          {hasPerm("recipe.manage") && (
            <div className="scada-panel">
              <div className="scada-panel-header">
                <span title={rcEditId ? `تعديل التركيبة ${rcCode} — إصدار جديد` : "اعتماد تركيبة قياسية جديدة"}>
                  {rcEditId ? `تعديل التركيبة ${rcCode} — إصدار جديد` : "اعتماد تركيبة قياسية جديدة"}
                </span>
                <span className={`ui-chip ${pctValid ? "ui-chip-ok" : "ui-chip-err"}`}>
                  المجموع: {totalPct.toFixed(2)}%
                </span>
              </div>
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (capacity.error || !pctValid) {
                    notify(capacity.error || "راجع وزن الباتشة ومجموع المكونات", "error");
                    return;
                  }
                  if (new Set(activeRows.map(r=>r.material_id)).size !== activeRows.length) {
                    notify("لا يمكن تكرار الصنف نفسه في التركيبة", "error");
                    return;
                  }
                  const payload = {
                    name: rcName,
                    batch_size_kg: Number(rcBatch),
                    mix_time_s: Number(rcMix),
                    oil_enabled: rcOilEn,
                    oil_delay_s: Number(rcOilDly),
                    oil_duration_s: Number(rcOilDur),
                    manual_add_enabled: rcManAdd || rcRows.some((r) => r.enabled && r.manual),
                    manufacturing_cost_per_ton: Number(rcMfg || 0),
                    pricing_policy: rcPolicy || null,
                    status: "APPROVED",
                    items: (() => {
                      // النسب تُشتق من الأوزان، ويُضبط آخر سطر بالباقي ليكون المجموع 100.0000
                      // تماماً — هكذا لا يرفض الخادم الحفظ بعد «الموازنة التلقائية».
                      // دقة 6 خانات: سطر نسبته 0.25% يبقى 0.25% ولا يُقرَّب إلى صفر
                      const pcts = activeRows.map((r) => {
                        const p = Math.round(pctOf(r) * 1_000_000) / 1_000_000;
                        return pctOf(r) > 0 && p <= 0 ? 0.000001 : p;
                      });
                      if (pcts.length) {
                        const sum = pcts.reduce((a, b) => a + b, 0);
                        pcts[pcts.length - 1] =
                          Math.round((pcts[pcts.length - 1] + (100 - sum)) * 1_000_000) / 1_000_000;
                      }
                      return activeRows.map((r, idx) => ({
                        material_id: Number(r.material_id),
                        percentage: pcts[idx],
                        is_manual: r.manual,
                        dosing_type: r.oil ? "OIL_PUMP" : r.manual ? "MANUAL_ADD" : "AUTO_HOPPER",
                        added_kg: Math.round(kgOf(r) * 1000) / 1000,
                      }));
                    })(),
                  };
                  try {
                    if (rcEditId) {
                      const res = await apiPut<any>(`/api/recipes/${rcEditId}`, {
                        ...payload,
                        version_notes: "تعديل من شاشة التركيبات المعتمدة",
                      });
                      notify(`تم حفظ إصدار جديد v${res.new_version_no} للتركيبة (الباتشات القديمة كما هي)`, "success");
                      setRcEditId(null);
                    } else {
                      const res = await apiPost<any>("/api/recipes", payload);
                      notify(`تم اعتماد التركيبة بكود ${res.code} — 100.00%`, "success");
                    }
                    setRcCode("");
                    setRcName("");
                    setRcMfg("");
                    setRcPolicy("");
                    setRcSaleTon("");
                    setRcRows([
                      { material_id: "", kg: "", enabled: true, manual: false, oil: false },
                      { material_id: "", kg: "", enabled: true, manual: true, oil: false },
                    ]);
                    reloadAll();
                  } catch (err: any) {
                    notify(err.message, "error");
                  }
                }}
                className="p-3 space-y-3 text-xs"
              >
                <div className="form-grid">
                  <div className="form-field">
                    <label>كود التركيبة (يُولَّد تلقائياً)</label>
                    <div
                      dir="ltr"
                      className="field-static select-all"
                      title="رقم فريد يصدره النظام — لا يمكن لأي مستخدم تعديله أو تكراره"
                    >
                      {rcCode || "AUTO — يصدره النظام عند الحفظ"}
                    </div>
                  </div>
                  <div className="form-field" style={{ gridColumn: "span 2" }}>
                    <label>اسم العلف</label>
                    <input
                      required
                      placeholder="مثال: بادئ تسمين سوبر 23%"
                      value={rcName}
                      onChange={(e) => setRcName(e.target.value)}
                      className="field-input"
                    />
                  </div>
                  <div className="form-field">
                    <label>وزن الباتشة (كجم)</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={rcBatch}
                      onChange={(e) => onBatchSizeChange(e.target.value)}
                      className="field-input numeric"
                      title="تغيير وزن الباتشة يعيد ضبط كل المكوّنات بنفس النسبة تلقائياً (500 → 1000 = مضاعفة الكل)"
                    />
                  </div>
                  <div className="form-field">
                    <label>
                      بند التصنيع (ج.م / طن) <span className="hint">— يُضاف لتكلفة الخامات</span>
                    </label>
                    <input
                      type="number"
                      dir="ltr"
                      min={0}
                      placeholder="450 = طحن + خلط + عمالة + كهرباء"
                      value={rcMfg}
                      onChange={(e) => setRcMfg(e.target.value)}
                      className="field-input numeric"
                    />
                  </div>
                  <div className="form-field">
                    <label>زمن الخلط (ثانية)</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={rcMix}
                      onChange={(e) => setRcMix(e.target.value)}
                      className="field-input numeric"
                    />
                  </div>
                  <div className="form-field" style={{ gridColumn: "span 2" }}>
                    <label>
                      سياسة تسعير الخامات{" "}
                      <span className="hint">— تُخزَّن على إصدار التركيبة وتُجمَّد في أمر التشغيل</span>
                    </label>
                    <select
                      value={rcPolicy}
                      onChange={(e) => setRcPolicy(e.target.value)}
                      className="field-select"
                      title="السعر المرجعي = سعر الخامة الحالي · الأعلى = أعلى سعر إذن معتمد · المتوسط = متوسط المخزون المرجّح · اليدوي = سعر لكل سطر"
                    >
                      <option value="">حسب إعداد النظام</option>
                      <option value="REFERENCE">السعر المرجعي للخامة</option>
                      <option value="HIGHEST">أعلى سعر معتمد</option>
                      <option value="AVERAGE">المتوسط المرجّح للمخزون</option>
                      <option value="MANUAL">سعر يدوي لكل سطر تركيبة</option>
                    </select>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2.5">
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={rcOilEn} onChange={(e) => setRcOilEn(e.target.checked)} />
                    <span>تفعيل حقن الزيت ({rcOilDur}ث)</span>
                  </label>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={rcManAdd} onChange={(e) => setRcManAdd(e.target.checked)} />
                    <span>وقفة الإضافة اليدوية</span>
                  </label>
                </div>

                <div className="text-[10.5px] text-slate-500 leading-relaxed">
                  ثواني ضخ الزيت الحقيقية تُحسب آلياً عند إصدار أمر التشغيل: كمية الزيت باللتر ÷ معدل
                  الطلمبة (لتر/ثانية) من شاشة «معايرة طلمبة الزيت»، وزمن تأخير بدء الرش يُؤخذ من نفس الشاشة.
                  المهندس فقط يعدّل هذه الأرقام — المشغّل يرى «X لتر — يستغرق Y ثانية».
                </div>

                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-bold text-slate-300">
                    <span>
                      مكوّنات التركيبة — اكتب <b>وزن كل خامة بالكيلوجرام</b> والنسبة تُحسب تلقائياً
                      (اضغط «مفعّل/موقوف» لاستثناء أي سطر):
                    </span>
                    <div className="flex items-center gap-2">
                      <span className={`font-mono text-[11px] ${pctValid ? "text-emerald-400" : "text-amber-400"}`}>
                        المجموع: {fmtPct(totalPct)}%
                      </span>
                    </div>
                  </div>

                  <div
                    className="rounded-xl px-2.5 py-2 flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[11.5px]"
                    style={{
                      background: pctValid
                        ? "color-mix(in srgb, var(--ok) 12%, transparent)"
                        : "color-mix(in srgb, var(--warn) 12%, transparent)",
                      border: `1px solid ${pctValid ? "color-mix(in srgb, var(--ok) 45%, var(--line))" : "color-mix(in srgb, var(--warn) 45%, var(--line))"}`,
                    }}
                  >
                    <span>
                      الأوزان المُدخلة:{" "}
                      <b dir="ltr">{fmtKg(totalKg)}</b> كجم
                    </span>
                    <span>
                      وزن الباتشة: <b dir="ltr">{rcBatchKg > 0 ? rcBatchKg.toFixed(2) : "—"}</b> كجم
                    </span>
                    <span style={{ color: kgGap === 0 ? "var(--ok)" : "var(--warn)" }}>
                      {kgGap === 0
                        ? "مطابق تماماً ✔"
                        : kgGap > 0
                          ? `عجز ${fmtKg(kgGap)} كجم`
                          : `زيادة ${fmtKg(Math.abs(kgGap))} كجم`}
                    </span>
                    {!pctValid && rcBatchKg > 0 && (
                      <button
                        type="button"
                        onClick={balanceRows}
                        className="hmi-btn hmi-btn-amber py-0.5 px-2 text-[10.5px] ms-auto"
                        title="توزيع الفرق على كل أسطر الصومعة بنسبة أوزانها الحالية"
                      >
                        وزّع الفرق على الكل
                      </button>
                    )}
                  </div>
                  <RecipeCapacity counts={capacity}/>
                  {rcRows.map((row, idx) => {
                    const rowCost = rowCostPerTon(row.material_id, String(pctOf(row)));
                    const price = priceOf(row.material_id);
                    return (
                      <div key={idx} className={`line-row ${row.enabled ? "" : "is-off"}`}>
                        <button
                          type="button"
                          onClick={() => replaceComponent(idx,{enabled:!row.enabled})}
                          className={`hmi-btn py-1 px-2 text-[10px] ${row.enabled ? "hmi-btn-start" : "hmi-btn-neutral"}`}
                          title={row.enabled ? "إلغاء تفعيل هذا المكوّن" : "تفعيل هذا المكوّن"}
                        >
                          {row.enabled ? "مفعّل" : "موقوف"}
                        </button>

                        <select
                          required={row.enabled}
                          value={row.material_id}
                          onChange={(e) => {
                            const id=e.target.value;
                            const oil=!!materials.find(m=>String(m.id)===id)?.is_oil_liquid;
                            replaceComponent(idx,{material_id:id,oil,manual:!oil && row.manual});
                          }}
                          className={`field-select cell-grow ${
                            row.oil ? "border-sky-500/70" : row.manual ? "border-amber-500/70" : ""
                          }`}
                          title={
                            row.oil
                              ? "خامة زيت/سائل — تُضخ بمضخة الزيت في الخلاط"
                              : row.manual
                                ? "خامة إضافة يدوية تُوزن بالكيلوجرام"
                                : "خامة من الصومعة"
                          }
                        >
                          <option value="">{row.oil ? "— اختر الزيت —" : row.manual ? "— خامة الإضافة اليدوية —" : "— اختر الخامة —"}</option>
                          {materials.map((m) => (
                            <option key={m.id} value={m.id} disabled={row.enabled && rcRows.some((r,i)=>i!==idx && r.enabled && r.material_id===String(m.id))}>
                              {m.name} ({m.code})
                            </option>
                          ))}
                        </select>

                        <select
                          value={row.oil ? "oil" : row.manual ? "manual" : "silo"}
                          onChange={(e) => {
                            replaceComponent(idx, {oil:e.target.value==="oil", manual:e.target.value==="manual"});
                          }}
                          disabled={!!materials.find(m=>String(m.id)===row.material_id)?.is_oil_liquid}
                          className="field-select w-28"
                          aria-label={`طريقة الإضافة للسطر ${idx+1}`}
                        >
                          <option value="silo" disabled={row.enabled && (row.oil || row.manual) && capacity.silo>=MAX_PER_GROUP}>خزان</option>
                          <option value="manual" disabled={row.enabled && !row.manual && capacity.manual>=MAX_PER_GROUP}>إضافة يدوية</option>
                          <option value="oil" disabled={!row.oil}>زيت/سائل</option>
                        </select>

                        <input
                          type="number"
                          dir="ltr"
                          step="any"
                          min={row.enabled?"0.000001":"0"}
                          required={row.enabled}
                          placeholder="الوزن كجم"
                          value={row.kg}
                          onChange={(e) => {
                            const next = [...rcRows];
                            next[idx].kg = e.target.value;
                            setRcRows(next);
                          }}
                          className={`field-input numeric cell-qty ${row.manual ? "border-amber-500/70" : ""}`}
                          title={
                            row.manual
                              ? "وزن الإضافة اليدوية بالكيلوجرام لكل باتشة (يُضاف فوق أوزان الصومعة)"
                              : "وزن هذه الخامة في الباتشة بالكيلوجرام — النسبة تُحسب تلقائياً"
                          }
                        />
                        <span
                          className={`cell-meta w-16 text-center ${row.manual ? "text-amber-500" : "text-slate-400"}`}
                          title="النسبة المئوية المشتقة من الوزن ووزن الباتشة"
                        >
                          {rcBatchKg > 0 ? `${fmtPct(pctOf(row))}%` : "—%"}
                        </span>

                        {canCost && (
                          <span
                            className={`cell-meta w-24 text-center ${
                              rowCost === null ? "text-slate-500" : "text-amber-400 font-bold"
                            }`}
                            title={
                              price === null
                                ? "سعر هذه الخامة غير مُسجَّل — حدّثه من المخازن → الخامات → السعر"
                                : "مساهمة هذا السطر في تكلفة الطن"
                            }
                          >
                            {rowCost === null
                              ? row.material_id
                                ? "بلا سعر"
                                : "—"
                              : `${fmt2(rowCost)} ج/طن`}
                          </span>
                        )}

                        <button
                          type="button"
                          onClick={() => setRcRows(rcRows.filter((_, i) => i !== idx))}
                          className="btn-icon-sm"
                          title="حذف هذا السطر"
                          aria-label="حذف السطر"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    );
                  })}
                </div>

                {canCost && (
                  <div className="rounded border border-amber-500/40 bg-amber-500/5 p-2.5 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-bold text-amber-400">
                        سعر التركيبة الآن — يتحدّث مع كل نسبة أو سعر خامة تكتبها
                      </span>
                      <span className="font-mono text-[10px] text-slate-500">
                        بأسعار الخامات المسجّلة اليوم + بند التصنيع
                      </span>
                    </div>
                    <div className="grid grid-cols-2 md:grid-cols-5 gap-1.5 font-mono text-[11px]">
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54]">
                        <div className="text-slate-500 text-[10px] mb-0.5">تكلفة الخامات / طن</div>
                        <div className="text-sky-400 font-extrabold text-sm">{fmt2(liveMaterialsPerTon)}</div>
                      </div>
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54]">
                        <div className="text-slate-500 text-[10px] mb-0.5">بند التصنيع / طن</div>
                        <div className="text-amber-300 font-extrabold text-sm">{fmt2(liveMfgPerTon)}</div>
                      </div>
                      <div className="rounded bg-amber-500/20 px-2 py-1.5 border border-amber-500/50">
                        <div className="text-amber-300 text-[10px] mb-0.5">إجمالي تكلفة الطن</div>
                        <div className="text-amber-400 font-extrabold text-sm">{fmt2(liveTotalPerTon)}</div>
                      </div>
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54]">
                        <div className="text-slate-500 text-[10px] mb-0.5">
                          تكلفة الباتشة ({liveBatchKg ? fmt2(liveBatchKg) : "—"} كجم)
                        </div>
                        <div className="font-extrabold text-sm">{fmt2(liveBatchCost)}</div>
                      </div>
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54]">
                        <div className="text-slate-500 text-[10px] mb-0.5">تكلفة الكيلو</div>
                        <div className="font-extrabold text-sm">{fmt2(liveTotalPerTon / 1000)}</div>
                      </div>
                    </div>

                    <div className="grid grid-cols-2 md:grid-cols-4 gap-1.5 items-end">
                      <div>
                        <label className="block text-[10px] text-slate-500 mb-0.5">
                          سعر بيع الطن (معاينة فقط — لا يُحفظ)
                        </label>
                        <input
                          type="number"
                          dir="ltr"
                          min={0}
                          placeholder="مثال: 12500"
                          value={rcSaleTon}
                          onChange={(e) => setRcSaleTon(e.target.value)}
                          className="w-full px-2 py-1 rounded font-mono bg-white dark:bg-[#142232] border border-slate-300 dark:border-[#2C445E]"
                        />
                      </div>
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54] font-mono text-[11px]">
                        <div className="text-slate-500 text-[10px] mb-0.5">مكسب الطن</div>
                        <div
                          className={`font-extrabold text-sm ${
                            liveProfitPerTon === null
                              ? "text-slate-500"
                              : liveProfitPerTon >= 0
                                ? "text-emerald-400"
                                : "text-red-400"
                          }`}
                        >
                          {liveProfitPerTon === null ? "—" : fmt2(liveProfitPerTon)}
                        </div>
                      </div>
                      <div className="rounded bg-white/60 dark:bg-[#0B131D] px-2 py-1.5 border border-slate-300 dark:border-[#283D54] font-mono text-[11px]">
                        <div className="text-slate-500 text-[10px] mb-0.5">هامش الربح</div>
                        <div
                          className={`font-extrabold text-sm ${
                            liveMarginPct === null
                              ? "text-slate-500"
                              : liveMarginPct >= 0
                                ? "text-emerald-400"
                                : "text-red-400"
                          }`}
                        >
                          {liveMarginPct === null ? "—" : `${liveMarginPct.toFixed(1)}%`}
                        </div>
                      </div>
                      <div className="text-[10px] text-slate-500 leading-relaxed">
                        {liveMissingPrices > 0 && (
                          <div className="text-amber-400 font-bold mb-0.5">
                            {liveMissingPrices} خامة بلا سعر مسجَّل — حدّثها من «المخازن → الخامات → السعر»
                          </div>
                        )}
                        التكلفة تُثبَّت على أمر التشغيل لحظة إصداره، وأي تحديث سعر لاحق يخصّ الأوامر الجديدة فقط.
                      </div>
                    </div>
                  </div>
                )}

                <div
                  className={`text-[11px] font-bold px-2 py-1 rounded ${
                    pctValid
                      ? "bg-emerald-500/15 text-emerald-400"
                      : "bg-amber-500/15 text-amber-300"
                  }`}
                >
                  {pctValid
                    ? `الأوزان مطابقة لوزن الباتشة (${fmtKg(totalKg)} كجم) — التركيبة جاهزة للاعتماد`
                    : `الأوزان ${fmtKg(totalKg)} كجم ووزن الباتشة ${rcBatchKg > 0 ? fmtKg(rcBatchKg) : "غير محدد"} كجم — ${
                        kgGap > 0 ? `عجز ${fmtKg(kgGap)} كجم` : `زيادة ${fmtKg(Math.abs(kgGap))} كجم`
                      }. اضغط «موازنة تلقائية» ليُوزَّع الفرق على كل البنود بنسبة أوزانها.`}
                </div>

                <div className="flex justify-between pt-1">
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={balanceRows}
                      className="hmi-btn hmi-btn-neutral"
                      title="توزيع فرق الوزن على كل أسطر الصومعة تناسبياً (لا على بند واحد) مع تثبيت أوزان الإضافات اليدوية"
                    >
                      <Calculator className="w-4 h-4" /> موازنة تلقائية
                    </button>
                    {rcEditId && (
                      <button
                        type="button"
                        onClick={() => {
                          setRcEditId(null);
                          setRcCode("");
                          setRcName("");
                        }}
                        className="hmi-btn hmi-btn-neutral"
                      >
                        <X className="w-4 h-4" /> إلغاء التعديل
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={capacity.silo>=MAX_PER_GROUP}
                      onClick={() =>
                        setRcRows([
                          ...rcRows,
                          { material_id: "", kg: "", enabled: true, manual: false, oil: false },
                        ])
                      }
                      className="hmi-btn hmi-btn-neutral"
                    >
                      + خامة خزان
                    </button>
                    <button
                      type="button"
                      disabled={capacity.manual>=MAX_PER_GROUP}
                      onClick={() =>
                        setRcRows([
                          ...rcRows,
                          { material_id: "", kg: "", enabled: true, manual: true, oil: false },
                        ])
                      }
                      className="hmi-btn hmi-btn-amber"
                      title="سطر إضافة يدوية: أدخل وزنها بالكيلوجرام، وتُضاف فوق أوزان الصومعة وتُحوَّل إلى نسبة تلقائياً"
                    >
                      + إضافة يدوية (كجم)
                    </button>
                    {materials.some(m=>m.is_oil_liquid && !activeRows.some(r=>r.material_id===String(m.id))) && <button type="button" className="hmi-btn hmi-btn-neutral"
                      onClick={()=>setRcRows([...rcRows,{material_id:"",kg:"",enabled:true,manual:false,oil:true}])}>+ زيت / سائل</button>}
                  </div>
                  <button
                    type="submit"
                    disabled={!!capacity.error || !pctValid || !rcName.trim() || !(Number(rcBatch) > 0)}
                    className="hmi-btn hmi-btn-start"
                    title={
                      capacity.error || (pctValid
                        ? "حفظ واعتماد"
                        : "لا يمكن الحفظ قبل أن يساوي مجموع المكونات 100%")
                    }
                  >
                    <CheckCircle className="w-4 h-4" />{" "}
                    {rcEditId ? "حفظ إصدار جديد معتمد" : "حفظ واعتماد التركيبة"}
                  </button>
                </div>
              </form>
            </div>
          )}

          <div className="scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>سجل التركيبات القياسية المعتمدة وسجل الإصدارات</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-[#032E47] text-white">
                  <tr>
                    <th className="px-3 py-2.5 text-right">الكود (تلقائي)</th>
                    <th className="px-3 py-2.5 text-right">اسم التركيبة</th>
                    <th className="px-3 py-2.5 text-right">الإصدار</th>
                    <th className="px-3 py-2.5 text-right">حجم الباتشة</th>
                    <th className="px-3 py-2.5 text-right">زمن الخلط</th>
                    <th className="px-3 py-2.5 text-right">المكونات المعتمدة</th>
                    {hasPerm("recipe.manage") && (
                      <th className="px-3 py-2.5 text-right">تعديل / حذف</th>
                    )}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                  {recipes.map((r) => (
                    <tr key={r.id}>
                      <td className="px-3 py-2 font-mono font-bold text-amber-400">{r.code}</td>
                      <td className="px-3 py-2 font-bold">{r.name}</td>
                      <td className="px-3 py-2 font-mono">v{r.current_version_no}</td>
                      <td className="px-3 py-2 font-mono">{r.default_batch_size_kg} kg</td>
                      <td className="px-3 py-2 font-mono">{r.default_mix_time_s}s</td>
                      <td className="px-3 py-2">
                        <div className="space-y-0.5">
                          <div
                            className="clamp-3 leading-relaxed text-[11px]"
                            title={r.items
                              .filter((i: any) => i.dosing_type !== "MANUAL_ADD")
                              .map((i: any) => `${i.material_name} (${i.percentage}%)`)
                              .join(" • ")}
                          >
                            {r.items
                              .filter((i: any) => i.dosing_type !== "MANUAL_ADD")
                              .map((i: any) => `${i.material_name} (${i.percentage}%)`)
                              .join(" • ")}
                          </div>
                          {r.items.some((i: any) => i.dosing_type === "MANUAL_ADD") && (
                            <div className="text-amber-400 text-[10.5px]">
                              إضافات يدوية:{" "}
                              {r.items
                                .filter((i: any) => i.dosing_type === "MANUAL_ADD")
                                .map((i: any) => `${i.material_name} ${i.target_qty_per_batch_kg}كجم`)
                                .join(" • ")}
                            </div>
                          )}
                        </div>
                      </td>
                      {hasPerm("recipe.manage") && (
                        <td className="px-3 py-2">
                          <div className="flex gap-1 justify-end">
                            <button
                              onClick={() => startEditRecipe(r)}
                              className="hmi-btn hmi-btn-neutral py-1 px-2 text-[10.5px] whitespace-nowrap"
                              title="تحميل التركيبة في النموذج لإصدار جديد"
                            >
                              <Pencil className="w-3 h-3" /> تعديل
                            </button>
                            <button
                              onClick={() => removeRecipe(r)}
                              className="hmi-btn hmi-btn-stop py-1 px-2 text-[10.5px] whitespace-nowrap"
                              title="حذف نهائي إن لم تُستخدم — أو أرشفة إن استُخدمت"
                            >
                              <Trash2 className="w-3 h-3" /> حذف
                            </button>
                          </div>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {subTab === "calculator" && (
        <div className="scada-panel">
          <div className="scada-panel-header">
            <span>حاسبة الاحتياجات والتكاليف ومطابقة أرصدة المخازن (1 / 10 / 100 باتشة + بالطن)</span>
          </div>
          <div className="p-3 space-y-3 text-xs">
            <div className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
              <div>
                <label className="block mb-1 text-slate-400">اختر التركيبة</label>
                <select
                  value={calcRecId}
                  onChange={(e) => setCalcRecId(e.target.value)}
                  className="w-full px-2.5 py-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                >
                  <option value="">-- اختر التركيبة --</option>
                  {recipes.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name} ({r.code})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block mb-1 text-slate-400">وزن الباتشة (كجم)</label>
                <input
                  type="number"
                  dir="ltr"
                  value={calcBsize}
                  onChange={(e) => setCalcBsize(e.target.value)}
                  className="w-full px-2.5 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                />
              </div>
              <div>
                <label className="block mb-1 text-slate-400">كمية الطلبية بالطن</label>
                <input
                  type="number"
                  dir="ltr"
                  value={calcTons}
                  onChange={(e) => setCalcTons(e.target.value)}
                  className="w-full px-2.5 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                />
              </div>
              <button
                onClick={async () => {
                  if (!calcRecId) return notify("اختر تركيبة أولاً", "error");
                  const res = await apiPost("/api/recipes/calculate", {
                    recipe_id: Number(calcRecId),
                    batch_size_kg: Number(calcBsize),
                    custom_tons: Number(calcTons),
                    include_simulated: false,
                  });
                  setCalcResult(res);
                }}
                className="hmi-btn hmi-btn-amber py-2"
              >
                <Layers className="w-4 h-4" /> حساب الاحتياجات والتكاليف
              </button>
            </div>

            {calcResult && (
              <div className="space-y-2 pt-2">
                <div className="flex flex-wrap gap-3 font-mono">
                  <span className="px-2.5 py-1 rounded bg-sky-500/15 text-sky-400">
                    عدد الباتشات: {calcResult.estimated_batches_for_order}
                  </span>
                  {calcResult.cost_per_ton !== null && (
                    <span className="px-2.5 py-1 rounded bg-amber-500/15 text-amber-300">
                      تكلفة الطن: {calcResult.cost_per_ton}
                    </span>
                  )}
                  <span
                    className={`px-2.5 py-1 rounded ${
                      calcResult.stock_sufficient_for_order
                        ? "bg-emerald-500/20 text-emerald-400"
                        : "bg-red-500/20 text-red-400"
                    }`}
                  >
                    {calcResult.stock_sufficient_for_order ? "المخزون يكفي بالكامل ✓" : "يوجد عجز في بعض الخامات ▲"}
                  </span>
                </div>

                {calcResult.total_cost_per_ton !== null && calcResult.total_cost_per_ton !== undefined && (
                  <div className="grid grid-cols-2 md:grid-cols-5 gap-2 font-mono text-[11px]">
                    <div className="rounded bg-slate-200/70 dark:bg-[#0B131D] px-2.5 py-2 border border-slate-300 dark:border-[#283D54]">
                      <div className="text-slate-500 mb-1">تكلفة الخامات / طن</div>
                      <div className="text-sky-400 font-bold text-base">{calcResult.materials_cost_per_ton}</div>
                    </div>
                    <div className="rounded bg-slate-200/70 dark:bg-[#0B131D] px-2.5 py-2 border border-slate-300 dark:border-[#283D54]">
                      <div className="text-slate-500 mb-1">بند التصنيع / طن</div>
                      <div className="text-amber-300 font-bold text-base">{calcResult.manufacturing_cost_per_ton}</div>
                    </div>
                    <div className="rounded bg-amber-500/15 px-2.5 py-2 border border-amber-500/40">
                      <div className="text-amber-300 mb-1">إجمالي تكلفة الطن</div>
                      <div className="text-amber-400 font-extrabold text-base">{calcResult.total_cost_per_ton}</div>
                    </div>
                    <div className="rounded bg-slate-200/70 dark:bg-[#0B131D] px-2.5 py-2 border border-slate-300 dark:border-[#283D54]">
                      <div className="text-slate-500 mb-1">تكلفة الباتشة</div>
                      <div className="font-bold text-base">{calcResult.total_cost_per_batch}</div>
                    </div>
                    <div className="rounded bg-slate-200/70 dark:bg-[#0B131D] px-2.5 py-2 border border-slate-300 dark:border-[#283D54]">
                      <div className="text-slate-500 mb-1">إجمالي الطلبية</div>
                      <div className="font-bold text-base">{calcResult.order_total_cost}</div>
                    </div>
                  </div>
                )}
                {calcResult.total_cost_per_ton !== null && calcResult.total_cost_per_ton !== undefined && (
                  <div className="text-[10.5px] text-slate-500 leading-relaxed">
                    تكلفة الطن بأسعار الخامات الحالية + بند التصنيع. أي أمر تشغيل يصدر الآن يُثبَّت على هذه
                    التكلفة، وأي تحديث سعر لاحق يخصّ الأوامر الجديدة فقط — الباتشات المنتجة وفواتير البيع
                    السابقة تحتفظ بتكلفتها وربحيتها.
                  </div>
                )}
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead className="bg-[#032E47] text-white">
                      <tr>
                        <th className="px-3 py-2 text-right">الخامة</th>
                        <th className="px-3 py-2 text-right">%</th>
                        <th className="px-3 py-2 text-right">لكل طن</th>
                        <th className="px-3 py-2 text-right">1 باتشة</th>
                        <th className="px-3 py-2 text-right">10 باتشات</th>
                        <th className="px-3 py-2 text-right">100 باتشة</th>
                        <th className="px-3 py-2 text-right">إجمالي الطلبية</th>
                        <th className="px-3 py-2 text-right">الرصيد المتاح</th>
                        <th className="px-3 py-2 text-right">العجز</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                      {calcResult.items.map((it: any) => (
                        <tr key={it.material_id}>
                          <td className="px-3 py-2 font-bold">{it.material_name}</td>
                          <td className="px-3 py-2 font-mono">{it.percentage}%</td>
                          <td className="px-3 py-2 font-mono">{it.qty_per_ton_kg}</td>
                          <td className="px-3 py-2 font-mono font-bold">{it.qty_1_batch_kg}</td>
                          <td className="px-3 py-2 font-mono">{it.qty_10_batches_kg}</td>
                          <td className="px-3 py-2 font-mono">{it.qty_100_batches_kg}</td>
                          <td className="px-3 py-2 font-mono font-bold text-amber-400">{it.qty_order_kg} kg</td>
                          <td className="px-3 py-2 font-mono">{it.available_stock_kg} kg</td>
                          <td
                            className={`px-3 py-2 font-mono font-bold ${
                              it.shortage_kg > 0 ? "text-red-500" : "text-emerald-400"
                            }`}
                          >
                            {it.shortage_kg > 0 ? `-${it.shortage_kg} kg` : "متوفر ✓"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>

      {/* ===== نافذة توزيع الفرق: تحديد المكوّنات التي سيُوزَّع عليها الفرق ===== */}
      {balOpen && (
        <div
          className="fixed inset-0 z-[80] flex items-start justify-center bg-black/60 p-4 overflow-y-auto"
          onClick={() => setBalOpen(false)}
        >
          <div
            className="scada-panel w-full max-w-2xl my-6"
            onClick={(e) => e.stopPropagation()}
            dir="rtl"
          >
            <div className="scada-panel-header">
              <span>توزيع فرق الوزن على مكوّنات التركيبة</span>
              <button onClick={() => setBalOpen(false)} className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[11px]">
                إغلاق
              </button>
            </div>

            <div className="p-3 space-y-3 text-[11.5px]">
              <div className="grid grid-cols-3 gap-2 font-mono text-center">
                <div className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D]">
                  <div className="text-[10px] text-slate-500">وزن الباتشة</div>
                  <div className="font-bold" dir="ltr">{fmtKg(rcBatchKg)} kg</div>
                </div>
                <div className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D]">
                  <div className="text-[10px] text-slate-500">المُدخل الآن</div>
                  <div className="font-bold" dir="ltr">{fmtKg(totalKg)} kg</div>
                </div>
                <div
                  className="p-1.5 rounded font-bold"
                  style={{
                    background: "color-mix(in srgb, var(--warn) 16%, transparent)",
                    color: "var(--warn)",
                  }}
                >
                  <div className="text-[10px] opacity-80">{kgGap > 0 ? "عجز" : "زيادة"}</div>
                  <div dir="ltr">{fmtKg(Math.abs(kgGap))} kg</div>
                </div>
              </div>

              <div className="text-[10.5px] text-slate-500 leading-relaxed">
                علّم المكوّنات التي تريد أن يتوزّع عليها الفرق. الأسطر غير المعلَّمة تبقى بوزنها
                الحالي، والمعلَّمة تُعدَّل بنفس النسبة بينها (نسبة وتناسب) بحساب ستّ خانات عشرية
                بلا تقريب يصفّر أي خامة صغيرة.
              </div>

              <div className="flex items-center gap-2">
                <button
                  onClick={() => {
                    const sel: Record<number, boolean> = {};
                    rcRows.forEach((r, i) => {
                      if (r.enabled) sel[i] = true;
                    });
                    setBalSel(sel);
                  }}
                  className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]"
                >
                  تحديد الكل
                </button>
                <button
                  onClick={() => {
                    const sel: Record<number, boolean> = {};
                    rcRows.forEach((r, i) => {
                      if (r.enabled) sel[i] = false;
                    });
                    setBalSel(sel);
                  }}
                  className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]"
                >
                  إلغاء التحديد
                </button>
                <span className="font-mono text-[10.5px] text-slate-400 ms-auto">
                  مختار: {rcRows.filter((r, i) => r.enabled && balSel[i]).length} /{" "}
                  {rcRows.filter((r) => r.enabled).length}
                </span>
              </div>

              <div className="max-h-72 overflow-y-auto rounded border" style={{ borderColor: "var(--line)" }}>
                <table className="w-full text-[11px]">
                  <thead className="sticky top-0 bg-[#032E47] text-white">
                    <tr>
                      <th className="px-2 py-1.5">توزيع</th>
                      <th className="px-2 py-1.5 text-right">الخامة</th>
                      <th className="px-2 py-1.5">النسبة</th>
                      <th className="px-2 py-1.5">الوزن الآن</th>
                      <th className="px-2 py-1.5">الوزن بعد التوزيع</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y" style={{ borderColor: "var(--line)" }}>
                    {(() => {
                      const selIdx = rcRows.map((r, i) => ({ r, i })).filter(({ r, i }) => r.enabled && balSel[i]);
                      const fixedKg = rcRows
                        .map((r, i) => ({ r, i }))
                        .filter(({ r, i }) => r.enabled && !balSel[i])
                        .reduce((a, { r }) => a + kgOf(r), 0);
                      const target = rcBatchKg - fixedKg;
                      const selKg = selIdx.reduce((a, { r }) => a + kgOf(r), 0);
                      return rcRows.map((row, idx) => {
                        const mat = materials.find((m) => String(m.id) === String(row.material_id));
                        const isSel = !!balSel[idx] && row.enabled;
                        const share = selKg > 0 ? kgOf(row) / selKg : 1 / Math.max(1, selIdx.length);
                        const after = isSel ? target * share : kgOf(row);
                        return (
                          <tr key={idx} className={row.enabled ? "" : "opacity-40"}>
                            <td className="px-2 py-1 text-center">
                              <input
                                type="checkbox"
                                disabled={!row.enabled}
                                checked={isSel}
                                onChange={(e) => setBalSel({ ...balSel, [idx]: e.target.checked })}
                                title="علّم هذا السطر ليُعدَّل وزنه ضمن التوزيع"
                              />
                            </td>
                            <td className="px-2 py-1">
                              <span className="font-bold">{mat ? mat.name : "— خامة غير محددة —"}</span>
                              {mat && <span className="text-[9.5px] text-slate-500 font-mono"> {mat.code}</span>}
                              {row.manual && (
                                <span className="text-[9px] text-amber-500"> · إضافة يدوية</span>
                              )}
                              {!row.enabled && <span className="text-[9px] text-slate-500"> · موقوف</span>}
                            </td>
                            <td className="px-2 py-1 text-center font-mono" dir="ltr">
                              {rcBatchKg > 0 ? `${fmtPct(pctOf(row))}%` : "—"}
                            </td>
                            <td className="px-2 py-1 text-center font-mono" dir="ltr">
                              {fmtKg(kgOf(row))}
                            </td>
                            <td
                              className={`px-2 py-1 text-center font-mono font-bold ${
                                isSel ? "text-emerald-400" : "text-slate-400"
                              }`}
                              dir="ltr"
                            >
                              {isSel ? fmtKg(after) : "ثابت"}
                            </td>
                          </tr>
                        );
                      });
                    })()}
                  </tbody>
                </table>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={() => {
                    const sel = rcRows
                      .map((r, i) => ({ r, i }))
                      .filter(({ r, i }) => r.enabled && balSel[i])
                      .map(({ i }) => i);
                    if (!sel.length) {
                      notify("اختر مكوّناً واحداً على الأقل لتوزيع الفرق عليه", "error");
                      return;
                    }
                    applyDistribution(sel);
                    setBalOpen(false);
                  }}
                  className="hmi-btn hmi-btn-amber py-1.5 px-3"
                >
                  توزيع الفرق على المختار
                </button>
                <button
                  onClick={() => {
                    const sel = rcRows.map((r, i) => ({ r, i })).filter(({ r }) => r.enabled).map(({ i }) => i);
                    applyDistribution(sel);
                    setBalOpen(false);
                  }}
                  className="hmi-btn hmi-btn-start py-1.5 px-3"
                >
                  توزيع على الكل
                </button>
                <span className="text-[10px] text-slate-500">
                  يُحسب الوزن الأخير كباقي الفرق حتى يكون المجموع = وزن الباتشة بالضبط.
                </span>
              </div>
            </div>
          </div>
        </div>
      )}
        </div>
      )}
    </div>
  );
};
