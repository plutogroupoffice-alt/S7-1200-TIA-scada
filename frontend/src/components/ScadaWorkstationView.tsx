import {MainControls,DockedControls} from "./LineKeypad";
import {ConnectionLoss} from "./ConnectionLoss";
import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ClipboardList,
  Factory,
  Maximize2,
  Minimize2,
  PanelRight,
  Power,
  RotateCcw,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import {
  FactoryIdentity,
  MaterialStockRowLite,
  CycleResumePlan,
  MixerStuckBatchState,
  PlcPublicState,
  apiGet,
  apiPost,
} from "../api";
import { EquipmentKey, LineContext, SynopticPIDCanvas } from "./SynopticPIDCanvas";
import { PlcAdvancedPanel } from "./PlcAdvancedPanel";
import { FloatingPanel } from "./FloatingPanel";
import { fmtDateTime, numLocale } from "../format";

interface Props {
  /** هوية صاحب النشاط (المصنع) من إعدادات النظام — تُطبع في ترويسة شاشة الخط */
  factory?: FactoryIdentity | null;
  plcState: PlcPublicState;
  canControl: boolean;
  /** true when the role owns plc.configure (may enable live control). */
  canConfigurePlc: boolean;
  /** true when the role owns alarm.ack. */
  canAck: boolean;
  onNavigatePlcSetup: () => void;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
}

interface Faceplate {
  code: string;
  titleAr: string;
  outSym: string;
  swSym: string | null;
  ovlSym: string;
  permSym: string;
  setpoints: Array<{ sym: string; label: string; unit: string; min: number; max: number }>;
}

/** Faceplate definition — plant data only, no programmer addresses. */
const UNIT_FACEPLATES: Record<EquipmentKey, Faceplate> = {
  SAQ_MEZ: {
    code: "EL-101",
    titleAr: "ساقية تغذية الميزان",
    outSym: "Q_SAQ_MEZ",
    swSym: "SW_SAQ_MEZ",
    ovlSym: "ALM_L_SQMZ",
    permSym: "MAN_OK_SQMZ",
    setpoints: [{ sym: "FEED_TMO_SP", label: "زمن مراقبة تعبئة الميزان", unit: "ثانية", min: 5, max: 600 }],
  },
  SCALE: {
    code: "WE-102",
    titleAr: "ميزان التنسيب الإلكتروني (BST106-M60S)",
    outSym: "WT_IS_STABLE",
    swSym: null,
    ovlSym: "ALM_MB_SCALE",
    permSym: "BCH_ZERO_OK",
    setpoints: [
      { sym: "WEIGHT_SP", label: "الوزن المستهدف للباتشة", unit: "كجم", min: 5, max: 2000 },
      { sym: "TOL_WT_SP", label: "نطاق السماحية المسموح", unit: "كجم", min: 0.05, max: 50 },
      { sym: "EMPTY_WT_SP", label: "حد تأكيد فراغ الحلة", unit: "كجم", min: 0.1, max: 50 },
    ],
  },
  GATE_MEZ: {
    code: "GV-103",
    titleAr: "بوابة تفريغ الميزان المنزلقة",
    outSym: "Q_GATE_MEZ",
    swSym: "SW_GATE_MEZ",
    ovlSym: "ALM_DUMP_TMO",
    permSym: "MAN_OK_GATE",
    setpoints: [{ sym: "DUMP_TMO_SP", label: "أقصى زمن تفريغ الميزان", unit: "ثانية", min: 5, max: 300 }],
  },
  OIL_PMP: {
    code: "P-201",
    titleAr: "مضخة حقن الزيت الترسية",
    outSym: "Q_OIL_PMP",
    swSym: "SW_OIL_PMP",
    ovlSym: "ALM_L_OIL",
    permSym: "MAN_OK_OIL",
    setpoints: [
      { sym: "OIL_DLY_SP", label: "تأخير بدء ضخ الزيت بعد الخلط", unit: "ثانية", min: 0, max: 1800 },
      { sym: "OIL_DUR_SP", label: "مدة تشغيل مضخة الزيت", unit: "ثانية", min: 1, max: 1800 },
    ],
  },
  MIXER: {
    code: "MX-301",
    titleAr: "الخلاط الأفقي ثنائي الحلزون",
    outSym: "Q_MIXER",
    swSym: "SW_MIXER",
    ovlSym: "ALM_L_MIX",
    permSym: "MAN_OK_MIX",
    setpoints: [
      { sym: "MIX_TIME_SP", label: "زمن الخلط الفعلي", unit: "ثانية", min: 5, max: 3600 },
      { sym: "REQ_BATCH_SP", label: "عدد الباتشات المطلوب للأمر", unit: "باتشة", min: 1, max: 1000 },
    ],
  },
  GATE_MIX: {
    code: "GV-302",
    titleAr: "بوابة تفريغ الخلاط النيوماتيك",
    outSym: "Q_GATE_MIX",
    swSym: "SW_GATE_MIX",
    ovlSym: "ALM_MXG_CLS",
    permSym: "MAN_OK_MXG",
    setpoints: [{ sym: "DISCH_TM_SP", label: "زمن فتح البوابة لتفريغ الخلاط", unit: "ثانية", min: 3, max: 1800 }],
  },
  SC_MIX: {
    code: "SC-401",
    titleAr: "بريمة التفريغ الحلزونية تحت الخلاط",
    outSym: "Q_SC_MIX",
    swSym: "SW_SC_MIX",
    ovlSym: "ALM_L_SCMX",
    permSym: "MAN_OK_SCMX",
    setpoints: [{ sym: "SC_CLR_T_SP", label: "زمن تصفية البريمة (×0.1 ث)", unit: "×0.1s", min: 10, max: 600 }],
  },
  SAQ_FIN: {
    code: "EL-501",
    titleAr: "ساقية رفع المنتج النهائي",
    outSym: "Q_SAQ_FIN",
    swSym: "SW_SAQ_FIN",
    ovlSym: "ALM_L_SQFN",
    permSym: "MAN_OK_SQFN",
    setpoints: [{ sym: "PURGE_T_SP", label: "زمن تصفية الساقية النهائية (×0.1 ث)", unit: "×0.1s", min: 10, max: 600 }],
  },
};

export const ScadaWorkstationView: React.FC<Props> = ({
  factory,
  plcState,
  canControl,
  canConfigurePlc,
  canAck,
  onNavigatePlcSetup,
  notify,
}) => {
  const [selectedUnit, setSelectedUnit] = useState<EquipmentKey | null>(null);
  const [spDrafts, setSpDrafts] = useState<Record<string, string>>({});
  const [fullscreen, setFullscreen] = useState(false);
  /**
   * وضع الإعدادات (Settings mode):
   *  OFF → pressing an equipment body commands start/stop on the PLC.
   *  ON  → pressing an equipment body opens its operating/settings faceplate; nothing is written.
   */
  const [settingsMode, setSettingsMode] = useState(false);
  const [materials, setMaterials] = useState<MaterialStockRowLite[]>([]);
  const [siloCfg, setSiloCfg] = useState<{ count: number; codes: string[] }>({ count: 1, codes: [] });
  const [modeBusy, setModeBusy] = useState(false);
  const [hornMuted, setHornMuted] = useState(false);
  /** خيارات الإعدادات المتقدمة — نفس مفاتيح شاشة الـ HMI في نافذة واحدة. */
  const [advancedOpen, setAdvancedOpen] = useState(false);
  /** سياق أمر التشغيل النشط — مصدر كل قراءة تُعرض فوق المعدات. */
  const [lineCtx, setLineCtx] = useState<LineContext | null>(null);
  /**
   * 2.10.18 — حالة وقفة الإضافة اليدوية كما يحكمها النظام على **الوزن الحقيقي**
   * (مطلوب من التركيبة / مرصود من الميزان / التسامح / الحكم). تُسحب كل 2 ثانية أثناء
   * الانتظار فقط؛ لأن المشغّل واقف عند الميزان ويحتاج «باقي كذا كجم» الآن.
   */
  const [manualAdd, setManualAdd] = useState<{
    waiting: boolean;
    /** المتوقع من التركيبة النشطة — صفر يعني «لا إضافات يدوية في هذه التركيبة» */
    expected_recipe_kg?: number | null;
    expected_kg?: number | null;
    added_kg?: number | null;
    difference_kg?: number | null;
    tolerance_kg?: number | null;
    satisfied?: boolean;
    verdict_ar?: string | null;
  } | null>(null);
  const [resumeBusy, setResumeBusy] = useState(false);
  /**
   * 2.11.3 — حكم الشحنة العالقة كما تقوله وحدة التحكم (لا حساب محلي).
   * يُسحب كل 5 ثوانٍ فقط حين توجد شحنة معلنة أو البوابة مفتوحة، وإلا مرة كل 15 ثانية،
   * حتى لا نضيف حِملاً على قناة الـ PLC. القيم من الخادم وليست من الواجهة.
   */
  const [mixerStuck, setMixerStuck] = useState<MixerStuckBatchState | null>(null);
  const [drainOpen, setDrainOpen] = useState(false);
  const [drainBusy, setDrainBusy] = useState(false);
  const [drainHold, setDrainHold] = useState(5);
  const [drainChecked, setDrainChecked] = useState(false);
  /**
   * 2.11.4 — خطة استكمال الدورة العالقة (زمن خلط متبقٍ ⇒ استكمال خلط ثم تفريغ،
   * زمن خلط منتهٍ ⇒ تفريغ فقط). تُقرأ من الخادم لأن الفصل يعتمد على الأزمنة
   * المحفوظة في وحدة التحكم لا على `MIX_STEP` الذي يُصفَّر مع الإيقاف.
   */
  const [cycleState, setCycleState] = useState<CycleResumePlan | null>(null);
  const [cycleOpen, setCycleOpen] = useState(false);
  const [cycleBusy, setCycleBusy] = useState(false);
  const [cycleChecked, setCycleChecked] = useState(false);
  const [cycleHold, setCycleHold] = useState(5);
  /**
   * 2.11.6 — استكمال عدّ الزمن من نقطة التوقف (شبكات 384–389 في برنامج PLC).
   *
   * قبل هذا التعديل كان العدّ محصوراً في الوضع الأوتوماتيكي، فتتجمّد أزمنة الخلط
   * والتفريغ على قيمتها القديمة بعد أي إيقاف — حتى على شاشة الاتش إم آي. الآن
   * يوجد علم `RESUME_CONT` يعيد العدّ في الوضع اليدوي مربوطاً بالمخارج الفعلية.
   * هذه النافذة ترفع العلم وتُظهر الرقمين وهما يتقدّمان أمام المشغّل.
   */
  const [counterResumeOpen, setCounterResumeOpen] = useState(false);
  const [counterResumeBusy, setCounterResumeBusy] = useState(false);
  const [counterResumeChecked, setCounterResumeChecked] = useState(false);
  const [counterResumeState, setCounterResumeState] = useState<{
    live: boolean;
    resume_active: boolean;
    mix_elapsed_s: number;
    mix_time_sp: number;
    mix_remaining_s: number;
    mix_done: boolean;
    disch_elapsed_s: number;
    disch_time_sp: number;
    disch_remaining_s: number;
    disch_done: boolean;
    batch_in_memory: boolean;
    auto_mode: boolean;
    sys_run: boolean;
    gate_open: boolean;
    mixer_running: boolean;
    blockers_ar: string[];
  } | null>(null);
  /**
   * بطاقة المفاتيح: **مثبّتة يمين المخطط افتراضياً** حتى لا تغطي الخط أبداً، ويمكن
   * تحويمها (سحب/تكبير) بضغطة، ويُحفظ اختيار المستخدم في متصفحه.
   */
  const [panelFloating, setPanelFloating] = useState<boolean>(() => {
    try {
      return localStorage.getItem("scada-keypad-mode") === "float";
    } catch {
      return false;
    }
  });
  const setPanelMode = (floating: boolean) => {
    setPanelFloating(floating);
    try {
      localStorage.setItem("scada-keypad-mode", floating ? "float" : "dock");
    } catch {
      /* التخزين المحلي قد يكون مقفلاً — الاختيار يبقى في الجلسة */
    }
  };
  const stageRef = useRef<HTMLDivElement | null>(null);
  const fsStageRef = useRef<HTMLDivElement | null>(null);
  const shellRef = useRef<HTMLDivElement | null>(null);

  // قراءات أمر التشغيل النشط (كل 8 ثوانٍ — ورقة الأمر تتغيّر عند تبديل الأمر أو إكمال باتشة)
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      if (document.visibilityState === "hidden") return; // لا سحب بلا شاشة أمام المشغّل
      try {
        const ctx = await apiGet<LineContext>("/api/plc/line-context");
        if (!cancelled) setLineCtx(ctx);
      } catch {
        /* بلا صلاحية أو بلا أمر محمّل: تبقى القراءات --- */
      }
    };
    load();
    const id = window.setInterval(load, 8000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  // 2.10.18 — حكم الإضافة اليدوية من الخادم (وزن الميزان مقابل التركيبة).
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      if (document.visibilityState === "hidden") return;
      try {
        const res = await apiGet<{ manual_add: any }>("/api/plc/manual-add/status");
        if (!cancelled) setManualAdd(res?.manual_add ?? null);
      } catch {
        /* بلا صلاحية عرض: يبقى الزر مخفياً واللوحة لا تخترع رقماً */
      }
    };
    load();
    // أثناء الانتظار الاستقصاء أسرع: المشغّل يضيف كيلوجرامات الآن
    const id = window.setInterval(load, manualAdd?.waiting ? 2000 : 6000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, [manualAdd?.waiting]);

  /**
   * 2.11.3 — سحب حكم الشحنة العالقة من الخادم.
   *
   * الشاشة لا تستنتج الفراغ من الأوزان: تقرأ ``MIX_HAS_BCH`` و``MIX_IS_EMPTY``
   * من لقطة الوسوم. التكرار يتبدّل تلقائياً — أسرع أثناء التفريغ، أبطأ في الحالة
   * الساكنة — لأن قراءة 278 وسماً كل 5 ثوانٍ بلا داعٍ تُحمّل شبكة المصنع.
   */
  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    const tick = async () => {
      try {
        const data = await apiGet<MixerStuckBatchState>("/api/plc/mixer/stuck-batch");
        if (cancelled) return;
        setMixerStuck(data);
        const fast = !!data.has_stuck_batch || !!data.gate_open;
        timer = window.setTimeout(tick, fast ? 5000 : 15000);
      } catch {
        if (cancelled) return;
        timer = window.setTimeout(tick, 15000);
      }
    };

    tick();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, []);

  /**
   * 2.11.4 — سحب خطة استكمال الدورة. تُقرأ مع الشحنة العالقة في نفس الدورة:
   * المشغّل يحتاج أن يرى **الزمن المتبقي** قبل أن يقرّر الاستكمال، لا بعدها.
   */
  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    const tick = async () => {
      try {
        const data = await apiGet<CycleResumePlan>("/api/plc/mixer/cycle-state");
        if (cancelled) return;
        setCycleState(data);
        const fast = !!data.has_stuck_batch;
        timer = window.setTimeout(tick, fast ? 3000 : 15000);
      } catch {
        if (cancelled) return;
        timer = window.setTimeout(tick, 15000);
      }
    };

    tick();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, []);

  const v = plcState.values || {};
  const isLive = plcState.data_quality === "LIVE";
  const controlEnabled = plcState.operating_mode === "CONTROL_ENABLED";
  const allowWrite = canControl && controlEnabled && isLive;
  const isAuto = !!v.AUTO_MODE;
  const sysRun = !!v.SYS_RUN;
  const autoStep = Number(v.AUTO_STEP || 0);
  const mixStep = Number(v.MIX_STEP || 0);

  // Newest alarm first so the strip always shows «آخر إنذار».
  const alarms = [...(plcState.active_alarms || [])].sort((a, b) =>
    String(b.started_at || "").localeCompare(String(a.started_at || ""))
  );
  const latestAlarm = alarms[0] || null;
  const unackedCount = alarms.filter((a) => !a.acknowledged && a.alarm_code !== 'FLT_ESTOP').length;

  /** Live figure or an explicit "---" (never a fabricated default). */
  const fmt = (x: any, d = 2): string =>
    isLive && x !== null && x !== undefined && !Number.isNaN(Number(x)) ? Number(x).toFixed(d) : "---";

  // ---------------------------------------------------------------- //
  // Real warehouse balances for the P&ID silo & oil day-tank
  // ---------------------------------------------------------------- //
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const rows = await apiGet<MaterialStockRowLite[]>("/api/materials");
        if (!cancelled) setMaterials(rows);
      } catch {
        /* role without inventory visibility -> silo renders "---" */
      }
    };
    load();
    const id = window.setInterval(load, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  // ---------------------------------------------------------------- //
  // Plant silo configuration (number of raw silos + per-silo material)
  // ---------------------------------------------------------------- //
  useEffect(() => {
    let cancelled = false;
    apiGet<any[]>("/api/settings")
      .then((rows) => {
        if (cancelled) return;
        const map: Record<string, string> = {};
        (rows || []).forEach((r) => (map[r.key] = r.value));
        const count = Math.min(3, Math.max(1, parseInt(map.raw_silo_count || "1", 10) || 1));
        const codes = (map.raw_silo_materials || "")
          .split(",")
          .map((c) => c.trim().toUpperCase())
          .filter(Boolean);
        setSiloCfg({ count, codes });
      })
      .catch(() => {
        /* defaults: a single raw silo */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  /** Silos rendered on the P&ID — only real balances, "---" when a silo has no stock mapping. */
  const silos = (() => {
    if (siloCfg.count <= 1) return undefined; // canvas falls back to the aggregate raw stock
    return Array.from({ length: siloCfg.count }, (_, i) => {
      const code = siloCfg.codes[i];
      const m = code ? materials.find((x: any) => String(x.code).toUpperCase() === code) : undefined;
      return {
        name: `صومعة الخام ${i + 1}`,
        stock: m ? `${Math.round(Number(m.current_stock_kg) || 0).toLocaleString(numLocale())} كجم` : "---",
      };
    });
  })();

  /**
   * بعد كل أمر لا نطلب أي بيانات إضافية: حالة الـ PLC تُبث عبر WebSocket ويُحدَّثها
   * الاستطلاع كل 2.5 ثانية، فلا داعي لسحب أي نسخة من البيانات هنا.
   */
  const refreshSoon = () => {
    /* الحالة الحية تصل من البث — لا سحب بيانات من هنا */
  };

  // ---------------------------------------------------------------- //
  // Fullscreen (true browser fullscreen when allowed, viewport overlay otherwise)
  // ---------------------------------------------------------------- //
  const enterFullscreen = async () => {
    setFullscreen(true);
    try {
      await shellRef.current?.requestFullscreen?.();
    } catch {
      /* iframe / kiosk policy refuses the API — the overlay still covers the viewport */
    }
  };

  const exitFullscreen = async () => {
    setFullscreen(false);
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    const onFsChange = () => {
      if (!document.fullscreenElement) setFullscreen(false);
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  // ---------------------------------------------------------------- //
  // Command execution — one press = one action (no confirmation window)
  // ---------------------------------------------------------------- //
  const execPlc = async (symbol: string, value: boolean | number, label: string) => {
    const res = await apiPost<{ confirmed?: boolean; advisories?: string[]; message_ar?: string }>(
      "/api/plc/command",
      { symbol, value, confirmed_critical: true, command_token: `${symbol}-${Date.now()}` }
    );
    notify(res?.message_ar || `تم تنفيذ الأمر: ${label}`, "success");
    (res?.advisories || []).forEach((adv) => notify(adv, "info"));
    refreshSoon();
  };

  const runCmd = (symbol: string, value: boolean | number, label: string) => {
    if (!allowWrite) {
      notify(
        !isLive
          ? "الخط غير متصل بوحدة التحكم — لا يمكن إرسال أي أمر الآن"
          : "المحطة في وضع المراقبة الآمنة — فعّل التحكم الحي أولاً",
        "error"
      );
      return;
    }
    execPlc(symbol, value, label).catch((e) => {
      notify(e.message, "error");
      refreshSoon();
    });
  };

  /**
   * Body press on the P&ID:
   *  - settings mode ON  → open the faceplate (state, times, parameters); nothing is written.
   *  - settings mode OFF → command start/stop on the PLC (manual mode).
   */
  const pressUnit = (key: EquipmentKey) => {
    const fp = UNIT_FACEPLATES[key];

    if (settingsMode) {
      setSpDrafts({});
      setSelectedUnit(key);
      return;
    }

    if (!fp.swSym || key === "SCALE") {
      notify(`${fp.titleAr}: لا يوجد أمر تشغيل/إيقاف مباشر — فعّل «وضع الإعدادات» لعرض لوحة المعدة`, "info");
      return;
    }

    if (!allowWrite) {
      notify(
        !isLive
          ? `${fp.titleAr}: الخط غير متصل بوحدة التحكم — القراءة فقط`
          : `${fp.titleAr}: التحكم مقفول (وضع المراقبة الآمنة) — فعّل التحكم الحي أولاً`,
        "info"
      );
      return;
    }

    const running = !!v[fp.outSym];
    runCmd(fp.swSym, true, `${running ? "إيقاف" : "تشغيل"} ${fp.titleAr}`);
  };

  /**
   * 2.10.18 — أمر الاستكمال بعد الإضافة اليدوية.
   * نفس مسار الأوامر المُدقَّق (RESUME_BTN)؛ الخادم يرفضه إن لم يكن الخط فعلاً
   * في وقفة انتظار، فنعرض سبب الرفض كما هو بلا تجميل.
   */
  const resumeAfterManualAdd = async () => {
    if (resumeBusy) return;
    setResumeBusy(true);
    try {
      const res = await apiPost<{ ok: boolean; message_ar?: string; manual_add?: any }>(
        "/api/plc/manual-add/resume",
        { resume_only: true },
      );
      if (res?.manual_add) setManualAdd(res.manual_add);
      notify(res?.message_ar || "أُرسل أمر الاستكمال إلى وحدة التحكم", "success");
    } catch (e: any) {
      notify(e?.message || "لم يُرسل أمر الاستكمال", "error");
    } finally {
      setResumeBusy(false);
    }
  };

  /**
   * 2.11.6 — قراءة حالتين: العدّ الجاري وأين يقف الرقمان الآن.
   * تُسحب دورياً ما دامت النافذة مفتوحة، لأن الزمن يجب أن يُرى وهو يتقدّم.
   */
  const refreshCounterResume = async () => {
    try {
      const st = await apiGet<any>("/api/plc/mixer/resume-counters");
      setCounterResumeState(st);
    } catch {
      /* القراءة تفشل حين ينقطع الاتصال — لا نخترع رقماً */
    }
  };

  /**
   * 2.11.6 — تشغيل/إيقاف استكمال العدّ عبر المسار المُدقَّق وحده.
   * لا نُشغّل معدّة ولا نفتح بوابة هنا: التشغيل الميكانيكي بيد المشغّل.
   */
  const runCounterResume = async (enable: boolean) => {
    if (counterResumeBusy) return;
    setResumeBusy(true);
    try {
      const res = await apiPost<{ ok: boolean; message_ar?: string }>(
        "/api/plc/mixer/resume-counters",
        { enable, confirmed_physically_checked: counterResumeChecked },
      );
      notify(res?.message_ar || (enable ? "بدأ استكمال العدّ" : "أُوقف استكمال العدّ"), "success");
      await refreshCounterResume();
      if (!enable) setCounterResumeOpen(false);
    } catch (e: any) {
      notify(e?.message || "لم يُنفَّذ أمر استكمال العدّ", "error");
    } finally {
      setResumeBusy(false);
    }
  };

  const activateLiveControl = async () => {
    setModeBusy(true);
    try {
      const res = await apiPost<{ ok: boolean; message_ar?: string }>("/api/plc/mode", {
        operating_mode: "CONTROL_ENABLED",
      });
      notify(res?.message_ar || "تم تفعيل وضع التحكم الحي", "success");
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setModeBusy(false);
    }
  };

  const acknowledgeLatestAlarm = async () => {
    const ackTarget = alarms.find((a) => !a.acknowledged && a.alarm_code !== 'FLT_ESTOP') || null;
    if (!ackTarget) { notify('لا إنذارات قابلة للإقرار — زر الطوارئ شرط تشغيل اللوحة لا يُقرّ ولا يُكتم', 'info'); return; }
    if (allowWrite) {
      try {
        await execPlc("ACK_ALM_BTN", true, "إقرار الإنذارات على وحدة التحكم");
      } catch (e: any) {
        notify(e.message, "error");
      }
    }
    if (canAck && ackTarget.id) {
      try {
        await apiPost(`/api/alarms/${ackTarget.id}/ack`, {
          resolution_notes: "تم الإقرار من شاشة الخط الحية",
        });
        notify("تم توثيق إقرار الإنذار في سجل التشغيل", "success");
        refreshSoon();
      } catch (e: any) {
        notify(e.message, "error");
      }
    }
  };

  const muteSiren = () => {
    setHornMuted(true);
    if (allowWrite) {
      execPlc("MUTE_BTN", true, "كتم سرينة الإنذار").catch((e) => notify(e.message, "error"));
    } else {
      notify("تم كتم السرينة على محطة العرض — كتم السرينة الميداني يحتاج تفعيل التحكم الحي", "info");
    }
  };

  const fp = selectedUnit ? UNIT_FACEPLATES[selectedUnit] : null;

  // ================================================================= //
  // MAIN CONTROL KEYPAD — لوحة مفاتيح التشغيل الرئيسية
  // ================================================================= //
  /**
   * كل ما يحتاجه المشغّل في نظرة واحدة: نمط التشغيل، بدء، إيقاف فوري، إقرار، كتم،
   * تصفير الميزان، ثم «إعدادات متقدمة» لكل مفاتيح الـ HMI الباقية.
   * لا تكرار: لا سجل أحداث هنا (له شاشة)، ولا منحنى وزن، ولا عدادات مكررة.
   */
  const keypadContent = (
    <div className="p-2.5 space-y-2">
        <MainControls isLive={isLive} isAuto={isAuto} allowWrite={allowWrite} sysRun={sysRun}
          manual={()=>runCmd("AUTO_MODE",false,"التحويل إلى التشغيل اليدوي")}
          auto={()=>runCmd("AUTO_MODE",true,"التحويل إلى التشغيل الأوتوماتيكي")}
          start={()=>runCmd("START_BTN",true,"بدء دورة التشغيل الأوتوماتيكية")}
          stop={()=>runCmd("STOP_BTN",true,"إيقاف الخط الفوري")}
          ack={canAck || allowWrite ? acknowledgeLatestAlarm : undefined} unackedCount={unackedCount}
          mute={muteSiren} hornMuted={hornMuted}/>

        {/* ================================================================ */}
        {/* 2.11.5 — زرا الدورة العالقة يظهران فقط حين تتحقق الحالتان معاً:  */}
        {/*   (١) شحنة محتجزة في الذاكرة لم تُفرَّغ،                           */}
        {/*   (٢) الخط **ليس** في دورة أوتوماتيكية سليمة بمعداتها.              */}
        {/* المشغّل رصد العبارة والزر والخط يعمل أوتوماتيكياً بمعداته — وهذا     */}
        {/* خطأ حكم لا خطأ عرض: البت MIX_HAS_BCH مرفوع طوال الدورة الطبيعية    */}
        {/* (من تفريغ الميزان حتى نهاية التفريغ). لذلك صار الحكم في الخادم       */}
        {/* يشترط توقف الدورة، ويُضاف شرط المعدات هنا كطبقة ثانية مستقلة.       */}
        {/* ================================================================ */}
        {(() => {
          const inMemory = !!(cycleState?.has_stuck_batch || (
            cycleState?.batch_in_memory && !(cycleState.auto_mode && cycleState.sys_run)
          ));
          const running = !!(
            cycleState?.line_energised ||
            v.Q_MIXER ||
            v.Q_SC_MIX ||
            v.Q_SAQ_FIN ||
            (v.SYS_RUN && v.AUTO_MODE)
          );
          const stuck = isLive && inMemory && !running;
          const stopped = isLive ? !sysRun : false;
          const phase = cycleState?.phase;
          const mixRem = Number(cycleState?.mix_remaining_s || 0);
          const dischRem = Number(cycleState?.disch_remaining_s || 0);
          const headline = !isLive
            ? "---"
            : !stuck
            ? "لا شحنة عالقة"
            : phase === "MIXING"
            ? `متبقٍ ${mixRem} ث خلط`
            : `متبقٍ ${dischRem} ث تفريغ`;
          return (
            <button
              onClick={() => setCycleOpen(true)}
              disabled={!allowWrite || !stopped || !stuck}
              className="hmi-btn hmi-btn-lg hmi-btn-amber w-full justify-between"
              title={
                !isLive
                  ? "الخط غير متصل — لا قراءة للأزمنة المحفوظة"
                  : !inMemory
                  ? "لا توجد شحنة عالقة معلنة في وحدة التحكم"
                  : running
                  ? "الخط يعمل أوتوماتيكياً والمعدات شغّالة — هذه دورة طبيعية لا شحنة عالقة"
                  : !stopped
                  ? "الخط يعمل الآن — أوقفه أولاً لأن الاستكمال يدوي"
                  : "يعدّ الزمن المتبقي للخلط ثم زمن التفريغ، ثم يفصل الخط ويعيد القرار لك"
              }
            >
              <span className="inline-flex items-center gap-1.5">
                <RotateCcw className="w-4 h-4" /> استكمال وتفريغ الشحنة العالقة
              </span>
              <span className="font-mono text-[10px] opacity-90">{headline}</span>
            </button>
          );
        })()}

        {(() => {
          const inMemory = !!(cycleState?.has_stuck_batch || (
            cycleState?.batch_in_memory && !(cycleState.auto_mode && cycleState.sys_run)
          ));
          const running = !!(
            cycleState?.line_energised ||
            v.Q_MIXER ||
            v.Q_SC_MIX ||
            v.Q_SAQ_FIN ||
            (v.SYS_RUN && v.AUTO_MODE)
          );
          const stuck = isLive && inMemory && !running;
          const stopped = isLive ? !sysRun : false;
          return (
            <button
              onClick={() => setDrainOpen(true)}
              disabled={!allowWrite || !stopped || !stuck}
              className="hmi-btn hmi-btn-neutral w-full justify-between"
              title={
                !inMemory
                  ? "لا توجد شحنة عالقة معلنة"
                  : running
                  ? "الخط يعمل أوتوماتيكياً والمعدات شغّالة — لا تفريغ يدوي أثناء دورة سليمة"
                  : !stopped
                  ? "الخط يعمل الآن — أوقفه أولاً"
                  : "تفريغ مباشر بلا استكمال: يشغّل الساقية والبريمة ويفتح البوابة 5 ثوانٍ ثم يغلقها"
              }
            >
              <span className="inline-flex items-center gap-1.5">
                <AlertTriangle className="w-3.5 h-3.5 text-amber-400" /> تفريغ الشحنة العالقة
              </span>
              <span className="font-mono text-[10px] opacity-80">{isLive ? (stuck ? "متاحة" : "لا شحنة") : "---"}</span>
            </button>
          );
        })()}

        {/* ================================================================ */}
        {/* 2.11.6 — استكمال عدّ الزمن من نقطة التوقف.                        */}
        {/* العطل: أزمنة الخلط والتفريغ تتجمّد بعد أي إيقاف لأن العدّ محصور في   */}
        {/* الوضع الأوتوماتيكي — حتى على شاشة الاتش إم آي. زر واحد يرفع علم     */}
        {/* RESUME_CONT فيعيد البرنامج العدّ في اليدوي من نفس القيمة المحفوظة.  */}
        {/* ================================================================ */}
        <button
          onClick={() => {
            setCounterResumeChecked(false);
            setCounterResumeOpen(true);
            void refreshCounterResume();
          }}
          disabled={!allowWrite || !isLive}
          className="hmi-btn hmi-btn-neutral w-full justify-between"
          title={
            !isLive
              ? "الخط غير متصل — لا قراءة للأزمنة المحفوظة"
              : "يستكمل عدّ زمن الخلط والتفريغ من حيث توقّف — لا يشغّل معدّة ولا يفتح بوابة"
          }
        >
          <span className="inline-flex items-center gap-1.5">
            <RotateCcw className="w-3.5 h-3.5 text-amber-400" /> استكمال عدّ الزمن من نقطة التوقف
          </span>
          <span className="font-mono text-[10px] opacity-80">
            {isLive
              ? `خلط ${Number(v.MIX_ELAP_S || 0)}/${Number(v.MIX_TIME_SP || 0)} · تفريغ ${Number(v.DISCH_ELAP_S || 0)}/${Number(v.DISCH_TM_SP || 0)}`
              : "---"}
          </span>
        </button>

        {/* السرينة الثانية %Q1.0 — سرينة انتظار الإضافة اليدوية وتوقف تغذية الخام.
            لا يكتمها زر الأعطال؛ تنطفئ فقط بإنهاء الانتظار. ونميّز «غير مقروءة» عن «مطفأة». */}
        {(() => {
          const siren2Unreadable = (plcState.unavailable_outputs || []).includes("Q_SIREN_2");
          const siren2On = isLive && v.Q_SIREN_2 === true;
          const label = siren2Unreadable
            ? "غير مقروءة"
            : !isLive
            ? "---"
            : siren2On
            ? "تعمل"
            : "صامتة";
          const tone = siren2Unreadable
            ? "bg-slate-500/15 text-slate-300 border-slate-500/40"
            : siren2On
            ? "bg-red-500/20 text-red-300 border-red-500/50"
            : "bg-emerald-500/10 text-emerald-400 border-emerald-500/30";
          return (
            <div
              className={`hmi-btn hmi-btn-neutral w-full justify-between border ${tone}`}
              title={
                "السرينة الثانية (خرج %Q1.0) تعمل أثناء انتظار الإضافة اليدوية " +
                "ومع إنذار توقف تغذية الخام، ولا يكتمها زر كتم سرينة الأعطال"
              }
            >
              <span className="inline-flex items-center gap-1.5">
                {siren2On ? (
                  <Volume2 className="w-3.5 h-3.5" />
                ) : (
                  <VolumeX className="w-3.5 h-3.5" />
                )}
                سرينة الإضافة اليدوية
              </span>
              <span className="font-mono text-[10px] font-bold">{label}</span>
            </div>
          );
        })()}

        {/* 2.11.4 — المرحلة الثانية: زر الاستكمال بعد الإضافة اليدوية صار في لوحة
            مفاتيح التشغيل الرئيسية حتى يُكمل المشغّل من الشاشة نفسها بعد وضع الإضافة،
            بلا رجوع إلى شاشة أخرى. نفس مسار `RESUME_BTN` المُدقَّق. */}
        <button
          onClick={resumeAfterManualAdd}
          disabled={!allowWrite || resumeBusy || !(manualAdd?.waiting || !!v.WAIT_ADD_LMP)}
          className="hmi-btn hmi-btn-lg hmi-btn-amber w-full justify-between"
          title={
            manualAdd?.waiting || v.WAIT_ADD_LMP
              ? "يكمل الدورة بعد وضع الإضافة اليدوية في الميزان (يتحقق من الوزن قبل فتح البوابة)"
              : "يُفعَّل فقط عند انتظار الإضافة اليدوية"
          }
        >
          <span className="inline-flex items-center gap-1.5">
            <RotateCcw className="w-4 h-4" /> استكمال بعد الإضافة
          </span>
          <span className="font-mono text-[10px] opacity-90">
            {isLive ? (manualAdd?.waiting || v.WAIT_ADD_LMP ? "بانتظار" : "غير مطلوب") : "---"}
          </span>
        </button>

        <button
          onClick={() => runCmd("ZERO_SCL_BTN", true, "تصفير حلة الميزان")}
          disabled={!allowWrite}
          className="hmi-btn hmi-btn-neutral w-full"
          title="تصفير الميزان — يشترط تمام الفراغ وغلق البوابة. الوزن الحالي على عدّاد الحلة في المخطط"
        >
          <span className="inline-flex items-center gap-1.5">
            <RotateCcw className="w-3.5 h-3.5" /> تصفير الميزان
          </span>
        </button>

        <button
          onClick={() => setAdvancedOpen(true)}
          className="hmi-btn hmi-btn-amber w-full justify-between"
          title="كل إعدادات الـ HMI: الباتشات والتفعيل التكميلي والأوزان والأزمنة والحساسات والزيت"
        >
          <span className="inline-flex items-center gap-1.5">
            <Settings2 className="w-3.5 h-3.5" /> إعدادات متقدمة
          </span>
          <span className="font-mono text-[10px] opacity-80">
            {isLive ? `${v.CFG_SGL_BCH ? "بعدد" : "مستمر"} · ${v.CFG_OIL_EN ? "زيت ON" : "زيت OFF"}` : "---"}
          </span>
        </button>

        <div className="text-[10px] leading-snug" style={{ color: "var(--text-muted)" }}>
          الأوامر تُرسل فقط في وضع «التحكم الحي». اللوحة مثبّتة بجانب المخطط — اضغط زر التحويم
          لنقلها فوق المخطط وسحبها وتكبيرها كما تريد، ثم ثبّتها مرة أخرى.
        </div>
    </div>
  );

  // ================================================================= //
  // ALARM STRIP — مستطيل منخفض وعريض تحت ورك سبيس بوكس: الإنذار الحالي
  // ================================================================= //
  /**
   * 2.10.18 — كان `latestAlarm` محسوباً وغير معروض في ملء الشاشة إطلاقاً.
   * هنا يُعرض دائماً داخل صندوق المخطط نفسه (تحت الورك سبيس بوكس) بنفس
   * المقاس في الوضع العادي وملء الشاشة حتى لا يضيع إنذار أثناء التشغيل.
   */
  /**
   * 2.11.2 — تحذير تشخيصي: وقفة إضافة يدوية بلا إضافات في التركيبة.
   *
   * المشغّل رأى الخط متوقفاً يطلب «إضافة يدوية» في تركيبة زيت فيها 5 كجم تُضخ في
   * الخلاط ولا تمر على الميزان. هذا التحذير يقول له بالنص: التركيبة لا تحتوي
   * إضافات تُوزن، فالمتوقع صفر — وعادةً سببه أمر قديم حُفظ والزيت موسوم فيه
   * كإضافة يدوية. يُعرض فوق المخطط لأن الميزان هو مكان الوقوف.
   */
  const manualPauseMismatch =
    !!manualAdd?.waiting && Number(manualAdd?.expected_recipe_kg ?? -1) === 0;
  const manualPauseMismatchStrip = manualPauseMismatch ? (
    <div
      className="mx-2 mb-2 flex items-center gap-3 px-3 py-1.5 rounded border text-[11px] leading-tight border-amber-500/70 bg-amber-500/10 text-amber-200"
      role="alert"
      title="وقفة الإضافة اليدوية مفتوحة بينما تركيبة الأمر النشط بلا إضافات يدوية — راجع تصنيف سطور التركيبة"
    >
      <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span className="font-extrabold shrink-0">وقفة إضافة بلا إضافات</span>
      <span className="truncate flex-1 font-bold">
        تركيبة الأمر النشط لا تحتوي أي مادة تُضاف يدوياً (الزيت يُضخ في الخلاط ولا يُوزن على الميزان).
        أوقف الدورة من وحدة التحكم، وأعد إصدار أمر التشغيل بعد مراجعة تصنيف سطور التركيبة: الزيت «زيت/سائل» والإضافات فقط «إضافة يدوية».
      </span>
    </div>
  ) : null;

  /**
   * 2.11.4 — تنفيذ استكمال الدورة.
   *
   * الخادم يقود التسلسل لأنه الوحيد الذي يرى الأزمنة المحفوظة بمعدل 250 م.ث:
   * يعرف أي مرحلة نحن فيها، وكم تبقّى من زمن الخلط أو التفريغ، ويفصل الخط في
   * النهاية. الواجهة تعرض النتيجة كما هي بلا تجميل.
   */
  const runCycleResume = async () => {
    if (cycleBusy) return;
    setCycleBusy(true);
    try {
      const res = await apiPost<{
        ok: boolean;
        released: boolean;
        phase: string;
        duration_s: number;
        actions: string[];
        note_ar?: string;
        // 2.11.6 — القياس الصريح لحركة العدّادين على وحدة التحكم
        counters_advanced: boolean;
        counter_delta: { mix_elapsed_s: number; disch_elapsed_s: number };
        counters_note_ar?: string;
      }>("/api/plc/mixer/cycle-resume", {
        hold_s: cycleHold,
        confirmed_physically_checked: cycleChecked,
      });
      // 2.11.6 — لا نقول «اكتمل العدّ» إن لم يتحرك العدّاد فعلاً على الوحدة.
      // المشغّل شكا: «التايمر واقف على قيمته القديمة حتى في الاتش إم آي» — والحقيقة
      // أن البرنامج لا يعدّ في الوضع اليدوي. نُبلّغ ما قِيس: تحرّرت الشحنة أم لا،
      // وهل تحرّك العدّاد أم بقي على قيمته المحفوظة.
      const releasedText = res.released
        ? `تم تفريغ الشحنة وتحرير ذاكرتها في ${res.duration_s} ثانية — الخط مفصول، والقرار لك الآن`
        : "انتهى الاستكمال ولم تُعلن وحدة التحكم الفراغ — راجع الفحص الميكانيكي";
      notify(
        res.released && res.counters_advanced
          ? `${releasedText} · عدّاد الخلط +${res.counter_delta.mix_elapsed_s} ث والتفريغ +${res.counter_delta.disch_elapsed_s} ث`
          : res.released
            ? `${releasedText} · ${res.counters_note_ar || "العدّادان لم يتحركا"}`
            : releasedText,
        res.released ? "success" : "info"
      );
      setCycleChecked(false);
      setCycleOpen(false);
      const fresh = await apiGet<CycleResumePlan>("/api/plc/mixer/cycle-state").catch(() => null);
      if (fresh) setCycleState(fresh);
      const freshStuck = await apiGet<MixerStuckBatchState>("/api/plc/mixer/stuck-batch").catch(() => null);
      if (freshStuck) setMixerStuck(freshStuck);
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setCycleBusy(false);
    }
  };

  /**
   * 2.11.3 — تنفيذ التفريغ.
   *
   * الخادم هو من يقود التسلسل (تشغيل ثم انتظار ثم إغلاق) لأنه الوحيد الذي يرى
   * الوسوم بمعدل 250 م.ث؛ لو قادته الواجهة لكانت كل خطوة رهن استجابة المتصفح.
   * هنا نعرض النتيجة كما هي: إما «تحرّرت الذاكرة» أو سبب الفشل الحقيقي بالنص.
   */
  const runDrain = async () => {
    if (drainBusy) return;
    setDrainBusy(true);
    try {
      const res = await apiPost<{
        ok: boolean;
        released: boolean;
        mix_has_bch: boolean;
        mix_is_empty: boolean;
        next_step_ar?: string;
      }>("/api/plc/mixer/drain", {
        hold_s: drainHold,
        confirmed_physically_checked: drainChecked,
      });
      notify(
        res.released
          ? "أُفرغت الشحنة وتحرّرت ذاكرة الخلاط — يمكن تحميل طلبية جديدة الآن"
          : "انتهى التفريغ دون إعلان الفراغ — أعد المحاولة بزمن أطول",
        res.released ? "success" : "info"
      );
      setDrainChecked(false);
      if (res.released) setDrainOpen(false);
      const fresh = await apiGet<MixerStuckBatchState>("/api/plc/mixer/stuck-batch").catch(() => null);
      if (fresh) setMixerStuck(fresh);
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setDrainBusy(false);
    }
  };

  /**
   * 2.11.3 — الشحنة العالقة في الخلاط.
   *
   * المشغّل رأى الخط متوقفاً وسط الخلط، والساسكادا ترفض الطلبية الجديدة برسالة
   * «توجد شحنة عالقة داخل الخلاط». الرسالة صحيحة لكنها لم تكن تقول ماذا يفعل.
   *
   * هذا الشريط يقرأ الحكم من وحدة التحكم نفسها (``MIX_HAS_BCH`` / ``DUMP_IN_PROG`` /
   * ``MIX_IS_EMPTY``) ويضعه أعلى المخطط، لأن مكان التفريغ هو المخطط لا شاشة إعدادات.
   * زر واحد يفتح التفريغ الموجَّه — والمسار كله يبقى مسارَ أوامر مُدقَّقاً.
   */
  /**
   * 2.11.5 — الشريط التحذيري لا يظهر إلا لشحنة **عالقة** فعلاً.
   *
   * الحكم القديم (`has_stuck_batch`) كان يقرأ `MIX_HAS_BCH` وحده، والبت مرفوع في
   * الدورة الطبيعية من تفريغ الميزان حتى نهاية تفريغ الخلاط. النتيجة على الشاشة:
   * «شحنة عالقة في الخلاط» مع زر تفريغ والخط يعمل أوتوماتيكياً بمعداته — وهي شكوى
   * المشغّل بالحرف. الآن يُشترط أيضاً ألا تكون المعدات شغّالة ولا دورة أوتوماتيكية.
   */
  const lineEnergised = !!(
    mixerStuck?.line_energised ||
    v.Q_MIXER ||
    v.Q_SC_MIX ||
    v.Q_SAQ_FIN ||
    (v.SYS_RUN && v.AUTO_MODE)
  );
  const stuckBatch =
    !!mixerStuck &&
    !!mixerStuck.has_stuck_batch &&
    !mixerStuck.is_released &&
    !lineEnergised;
  const stuckBatchStrip = stuckBatch ? (
    <div
      className="mx-2 mb-2 flex items-center gap-2 px-3 py-1.5 rounded border text-[11px] leading-tight border-orange-500/70 bg-orange-500/10 text-orange-200"
      role="alert"
      title="شحنة مادية موجودة في الخلاط — لا يمكن تحميل طلبية جديدة قبل تفريغها"
    >
      <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span className="font-extrabold shrink-0">شحنة عالقة في الخلاط</span>
      <span className="truncate flex-1 font-bold">{mixerStuck?.next_step_ar || "أفرغ الخلاط أولاً"}</span>
      <button
        onClick={() => setDrainOpen(true)}
        className="hmi-btn hmi-btn-amber py-0.5 px-2 text-[10px] shrink-0"
        title="تفريغ موجَّه: يفتح البوابة ويُشغّل البريمة والساقية ثم يتحقق من إعلان الفراغ"
      >
        تفريغ الشحنة
      </button>
    </div>
  ) : null;

  const latestAlarmStrip = (
    <div
      className={`mx-2 mb-2 flex items-center gap-3 px-3 py-1.5 rounded border text-[11px] leading-tight ${
        latestAlarm
          ? String(latestAlarm.severity || "").toUpperCase() === "CRITICAL"
            ? "border-red-500/60 bg-red-500/10 text-red-300"
            : "border-amber-500/60 bg-amber-500/10 text-amber-200"
          : "border-emerald-500/40 bg-emerald-500/5 text-emerald-300"
      }`}
      role="status"
      aria-live="polite"
      title={latestAlarm ? "آخر إنذار مسجّل على الخط — يُقرأ من سجل الإنذارات" : "لا إنذارات مسجّلة"}
    >
      <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span className="font-extrabold shrink-0">{latestAlarm ? "آخر إنذار" : "لا إنذارات"}</span>
      <span className="font-mono text-[10px] shrink-0 text-slate-300">
        {latestAlarm?.alarm_code || "—"}
        {latestAlarm?.started_at ? ` · ${fmtDateTime(latestAlarm.started_at)}` : ""}
      </span>
      <span className="truncate flex-1 font-bold">
        {latestAlarm?.description_ar || "لا إنذار قائم — الخط في وضع سليم"}
      </span>
      {latestAlarm?.category && (
        <span className="font-mono text-[10px] shrink-0 text-slate-400">{latestAlarm.category}</span>
      )}
      {latestAlarm && (
        <button
          onClick={acknowledgeLatestAlarm}
          className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10px] shrink-0"
          title="إقرار آخر إنذار (وحدة التحكم + سجل الإنذارات)"
        >
          إقرار
        </button>
      )}
    </div>
  );

  // ================================================================= //
  // P&ID CANVAS BLOCK
  // ================================================================= //
  const canvasBlock = (
    <div className="scada-panel p-2">
      <div className="flex flex-wrap items-center justify-between gap-2 px-2 pb-2 text-xs">
        <div className="flex items-center gap-2 font-extrabold text-slate-800 dark:text-slate-100">
          <Activity className="w-4 h-4 text-amber-400" />
          <span>مخطط الخلط والتنسيب</span>
          <span
            className={`px-2 py-0.5 rounded font-mono text-[10px] font-bold ${
              settingsMode ? "bg-amber-500/20 text-amber-400" : "bg-emerald-500/15 text-emerald-500"
            }`}
          >
            {settingsMode ? "الضغط على المعدة يفتح لوحة الإعدادات" : "الضغط على المعدة = تشغيل / إيقاف"}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="hidden md:flex items-center gap-3 font-mono text-[11px]">
            <span className="inline-flex items-center gap-1.5 text-emerald-500">
              <span className="w-2.5 h-2.5 rounded-full bg-emerald-500 inline-block" /> يعمل
            </span>
            <span className="inline-flex items-center gap-1.5 text-slate-400">
              <span className="w-2.5 h-2.5 rounded-full bg-slate-500 inline-block" /> متوقف
            </span>
            <span className="inline-flex items-center gap-1.5 text-red-500">
              <span className="w-2.5 h-2.5 rounded-full bg-red-500 inline-block" /> عطل / أوفرلود
            </span>
          </div>

          {/* في ملء الشاشة الأزرار نفسها موجودة في الشريط العلوي — لا نكرّرها هنا */}
          {!fullscreen && (
            <>
              <button
                onClick={() => setSettingsMode((s) => !s)}
                className={`hmi-btn py-1 px-2.5 ${settingsMode ? "hmi-btn-amber" : "hmi-btn-neutral"}`}
                title="عند تفعيله: الضغط على أي معدة يفتح لوحة إعداداتها بدون إرسال أي أمر لوحدة التحكم"
              >
                <Settings2 className="w-3.5 h-3.5" /> {settingsMode ? "وضع الإعدادات: مفعّل" : "وضع الإعدادات: مقفول"}
              </button>

              <button
                onClick={enterFullscreen}
                className="hmi-btn hmi-btn-neutral py-1 px-2.5"
                title="ملء الشاشة: المخطط + لوحة التحكم"
              >
                <Maximize2 className="w-3.5 h-3.5" /> ملء الشاشة
              </button>
            </>
          )}
        </div>
      </div>

      {/* شريط هوية أمر التشغيل — المرجع الوحيد لهوية الأمر على هذه الشاشة */}
      {lineCtx?.active ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-2 pb-2 text-[11px] leading-tight">
          {factory && (
            <span className="inline-flex items-center gap-1.5 font-extrabold text-slate-200">
              <Factory className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
              {factory.name_ar}
              {factory.line_code && (
                <span className="font-mono text-[10px] text-slate-400">· {factory.line_code}</span>
              )}
            </span>
          )}
          <span className="inline-flex items-center gap-1.5 rounded bg-amber-500/15 px-2 py-0.5 font-mono font-extrabold text-amber-500">
            <ClipboardList className="w-3.5 h-3.5" /> {lineCtx.order_number || "---"}
          </span>
          <span className="font-bold text-slate-200">{lineCtx.customer_name || "---"}</span>
          <span className="text-slate-400">
            الوصفة {lineCtx.recipe_code ? <span className="font-mono text-slate-300">{lineCtx.recipe_code}</span> : null}{" "}
            {lineCtx.recipe_name || "---"}
          </span>
          <span className="font-mono font-bold text-emerald-500">
            {lineCtx.batch_size_kg != null
              ? `${Math.round(Number(lineCtx.batch_size_kg)).toLocaleString(numLocale())} كجم/باتشة`
              : "---"}
          </span>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-x-3 px-2 pb-2 text-[11px] text-slate-400">
          {factory && (
            <span className="inline-flex items-center gap-1.5 font-extrabold text-slate-300">
              <Factory className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
              {factory.name_ar}
              {factory.line_code && <span className="font-mono text-[10px]">· {factory.line_code}</span>}
            </span>
          )}
          <span>لا أمر تشغيل نشط — يُعرض على المخطط ما يصل من وحدة التحكم فقط</span>
        </div>
      )}

      <div className="overflow-x-auto">
        <SynopticPIDCanvas
          values={v}
          isLive={isLive}
          materials={materials as any}
          silos={silos}
          context={lineCtx}
          operable={!settingsMode}
          manualAdd={manualAdd}
          canResume={allowWrite}
          onResume={resumeAfterManualAdd}
          onToggleUnit={pressUnit}
          onSelectUnit={(u) => {
            setSpDrafts({});
            setSelectedUnit(u);
          }}
        />
      </div>
      {stuckBatchStrip}
      {manualPauseMismatchStrip}
      {latestAlarmStrip}
    </div>
  );

  // ================================================================= //
  // FLOATING KEYPAD — لوحة عائمة تُسحب وتُكبَّر ولا تخرج عن حدود الشاشة
  // ================================================================= //
  const stateChip = (
    <span
      className={`font-mono text-[10px] px-1.5 py-0.5 rounded ${
        allowWrite ? "bg-emerald-500/15 text-emerald-400" : "bg-slate-500/20 text-slate-400"
      }`}
      title={
        allowWrite
          ? "التحكم الحي مفعّل — الأوامر تصل لوحدة التحكم"
          : plcState.mode_reason_ar || "مراقبة فقط — الأوامر مقفلة حتى اتصال وحدة التحكم"
      }
    >
      {!isLive ? "غير متصل" : allowWrite ? "تحكم حي" : "مراقبة فقط"}
    </span>
  );

  const renderKeypad = (bounds: React.RefObject<HTMLDivElement | null>) => (
    <FloatingPanel
      storageKey={fullscreen ? "scada-keypad-fs" : "scada-keypad"}
      boundsRef={bounds}
      title="لوحة مفاتيح التشغيل الرئيسية"
      subtitle="اسحب من الرأس · كبّر من المقابض الجانبية · نقرة مزدوجة = إعادة الضبط"
      actions={
        <>
          {stateChip}
          <button
            onClick={() => setPanelMode(false)}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="تثبيت اللوحة بجانب المخطط (بدون تغطية الخط)"
          >
            <PanelRight className="w-3 h-3" />
          </button>
        </>
      }
      defaultPlacement="bottom-left"
      defaultWidth={330}
      defaultHeight={fullscreen ? 520 : 360}
      minWidth={300}
      minHeight={280}
      maxHeight={fullscreen ? 760 : 620}
    >
      {keypadContent}
    </FloatingPanel>
  );

  /** البطاقة المثبّتة: نفس محتوى اللوحة العائمة، بلا تغطية لأي معدة. */
  const dockedKeypad = (
    <DockedControls stateChip={stateChip} float={()=>setPanelMode(true)}>{keypadContent}</DockedControls>
  );

  // ================================================================= //
  // TOP BANNERS (offline / read-only)
  // ================================================================= //
  const banners = (
    <>
      {!isLive && <ConnectionLoss address={`${plcState.plc?.ip_address}:${plcState.plc?.tcp_port}`}
        onNavigatePlcSetup={canConfigurePlc ? onNavigatePlcSetup : undefined} />}

      {isLive && !controlEnabled && canConfigurePlc && (
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded border border-sky-500/50 bg-sky-500/10 text-sky-800 dark:text-sky-200 text-xs font-bold">
          <div className="flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 shrink-0" />
            <span>الخط متصل، لكن المحطة في وضع المراقبة الآمنة (قراءة فقط) — أوامر التشغيل مقفلة.</span>
          </div>
          <button onClick={activateLiveControl} disabled={modeBusy} className="hmi-btn hmi-btn-amber py-1 px-3">
            <ShieldCheck className="w-3.5 h-3.5" />
            {modeBusy ? "جاري الفحص والتفعيل..." : "تفعيل التحكم الحي"}
          </button>
        </div>
      )}
    </>
  );

  // ================================================================= //
  // RENDER
  // ================================================================= //
  return (
    <div
      ref={shellRef}
      className={
        fullscreen
          ? "fixed inset-0 z-[60] bg-[#070F18] p-2 flex flex-col gap-2 overflow-hidden"
          : "space-y-3"
      }
    >
      {fullscreen && (
        <div className="flex flex-wrap items-center justify-between gap-2 px-1">
          <div className="flex items-center gap-2 text-[13px] font-extrabold text-slate-100">
            <Activity className="w-4 h-4 text-amber-400" />
            شاشة الخط الحية — LINE-01
            <span
              className={`px-2 py-0.5 rounded font-mono text-[10px] ${
                !isLive
                  ? "bg-slate-500/20 text-slate-400"
                  : controlEnabled
                  ? "bg-emerald-500/20 text-emerald-400"
                  : "bg-sky-500/20 text-sky-300"
              }`}
            >
              {!isLive ? "غير متصل" : controlEnabled ? "تحكم حي" : "مراقبة فقط"}
            </span>
            <span className="px-2 py-0.5 rounded font-mono text-[10px] bg-slate-500/20 text-slate-300">
              {!isLive ? "---" : isAuto ? "أوتوماتيكي" : "يدوي"}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => setSettingsMode((s) => !s)}
              className={`hmi-btn py-1 px-2.5 ${settingsMode ? "hmi-btn-amber" : "hmi-btn-neutral"}`}
            >
              <Settings2 className="w-3.5 h-3.5" /> {settingsMode ? "وضع الإعدادات: مفعّل" : "وضع الإعدادات: مقفول"}
            </button>
            <button onClick={exitFullscreen} className="hmi-btn hmi-btn-stop py-1 px-3">
              <Minimize2 className="w-3.5 h-3.5" /> خروج
            </button>
          </div>
        </div>
      )}

      {!fullscreen && banners}

      {fullscreen ? (
        <div className="flex-1 min-h-0 flex gap-2">
          <div ref={fsStageRef} className="relative flex-1 min-w-0 min-h-0 overflow-auto">
            {canvasBlock}
            {panelFloating && renderKeypad(fsStageRef)}
          </div>
          {!panelFloating && <div className="w-[336px] shrink-0 min-h-0 overflow-y-auto">{dockedKeypad}</div>}
        </div>
      ) : (
        <div className="flex flex-col xl:flex-row gap-3 items-start">
          <div ref={stageRef} className="relative flex-1 min-w-0 w-full">
            {canvasBlock}
            {panelFloating && renderKeypad(stageRef)}
          </div>
          {!panelFloating && <div className="w-full xl:w-[336px] shrink-0">{dockedKeypad}</div>}
        </div>
      )}

      {/* 2.11.4 — نافذة استكمال الدورة. تعرض المرحلة والأزمنة المحفوظة قبل التنفيذ،
          لأن القرار (استكمال خلط أم تفريغ فقط) يترتب على أرقام يراها المشغّل. */}
      {/* 2.11.6 — نافذة استكمال عدّ الزمن: رقمان يتقدّمان أمام المشغّل، وشرط ميداني واحد. */}
      {counterResumeOpen && (
        <div
          className="fixed inset-0 z-[77] bg-black/80 flex items-center justify-center p-4"
          onClick={() => (counterResumeBusy ? undefined : setCounterResumeOpen(false))}
        >
          <div
            className="scada-panel w-full max-w-lg border-t-4 border-t-amber-400 overflow-hidden"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-label="استكمال عدّ الزمن من نقطة التوقف"
          >
            <div className="scada-panel-header py-3 px-4 flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-extrabold">
                <RotateCcw className="w-4 h-4 text-amber-400" />
                استكمال عدّ الزمن من نقطة التوقف
              </div>
              <button
                onClick={() => setCounterResumeOpen(false)}
                disabled={counterResumeBusy}
                className="p-1 rounded hover:bg-slate-500/20 disabled:opacity-40"
                title="إغلاق"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-4 space-y-3 text-[11.5px] leading-relaxed">
              <p className="text-slate-300">
                الزمنان أدناه محفوظان في وحدة التحكم من لحظة التوقف. استكمال العدّ يجعل البرنامج
                يعدّ من <b>نفس القيمة</b> لا من الصفر: زمن الخلط يتقدّم والخلاط دائر وبوابته مغلقة،
                وزمن التفريغ يتقدّم وبوابة التفريغ مفتوحة فوق بريمة وساقية دارتين.
              </p>

              <div className="grid grid-cols-2 gap-2">
                <div className="rounded border p-2" style={{ borderColor: "var(--line)" }}>
                  <div className="text-[10px] text-slate-400 font-bold">زمن الخلط</div>
                  <div className="font-mono text-lg font-extrabold text-amber-300">
                    {counterResumeState ? `${counterResumeState.mix_elapsed_s} / ${counterResumeState.mix_time_sp}` : "---"}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {counterResumeState?.mix_done ? "اكتمل" : `متبقٍ ${counterResumeState?.mix_remaining_s ?? 0} ث`}
                  </div>
                </div>
                <div className="rounded border p-2" style={{ borderColor: "var(--line)" }}>
                  <div className="text-[10px] text-slate-400 font-bold">زمن التفريغ</div>
                  <div className="font-mono text-lg font-extrabold text-amber-300">
                    {counterResumeState ? `${counterResumeState.disch_elapsed_s} / ${counterResumeState.disch_time_sp}` : "---"}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {counterResumeState?.disch_done ? "اكتمل" : `متبقٍ ${counterResumeState?.disch_remaining_s ?? 0} ث`}
                  </div>
                </div>
              </div>

              <div className="rounded border p-2 text-[10.5px] space-y-1" style={{ borderColor: "var(--line)" }}>
                <div className="flex justify-between">
                  <span className="text-slate-400">حالة العدّ</span>
                  <span className={counterResumeState?.resume_active ? "text-emerald-400 font-bold" : "text-slate-300"}>
                    {counterResumeState?.resume_active ? "شغّال" : "متوقف"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-400">الخلاط / بوابة التفريغ</span>
                  <span className="font-mono">
                    {counterResumeState?.mixer_running ? "دائر" : "ساكن"} / {counterResumeState?.gate_open ? "مفتوحة" : "مغلقة"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-400">الوضع</span>
                  <span>{counterResumeState?.auto_mode ? "أوتوماتيكي" : "يدوي"}</span>
                </div>
              </div>

              {!!counterResumeState?.blockers_ar?.length && (
                <ul className="rounded border border-amber-500/60 bg-amber-500/10 text-amber-200 p-2 space-y-1 leading-snug">
                  {counterResumeState.blockers_ar.map((b, i) => (
                    <li key={i}>• {b}</li>
                  ))}
                </ul>
              )}

              <label className="flex items-start gap-2 rounded border border-red-500/50 bg-red-500/10 p-2 cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={counterResumeChecked}
                  onChange={(e) => setCounterResumeChecked(e.target.checked)}
                  disabled={counterResumeBusy || !!counterResumeState?.resume_active}
                />
                <span className="text-red-200 leading-snug">
                  وقفت على الخط وتأكدت أن الخلاط خالٍ من الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة.
                </span>
              </label>

              <div className="flex items-center justify-between gap-2 pt-1">
                <button
                  onClick={refreshCounterResume}
                  className="hmi-btn hmi-btn-neutral py-1 px-2"
                  title="تحديث الرقمين من وحدة التحكم"
                >
                  تحديث الأرقام
                </button>
                <div className="flex gap-2">
                  <button
                    onClick={() => setCounterResumeOpen(false)}
                    disabled={counterResumeBusy}
                    className="hmi-btn hmi-btn-neutral"
                  >
                    إغلاق
                  </button>
                  {counterResumeState?.resume_active ? (
                    <button
                      onClick={() => runCounterResume(false)}
                      disabled={counterResumeBusy}
                      className="hmi-btn hmi-btn-stop"
                    >
                      {counterResumeBusy ? "جاري الإيقاف…" : "أوقف استكمال العدّ"}
                    </button>
                  ) : (
                    <button
                      onClick={() => runCounterResume(true)}
                      disabled={
                        counterResumeBusy ||
                        !allowWrite ||
                        !isLive ||
                        !counterResumeChecked ||
                        !counterResumeState?.batch_in_memory ||
                        !!counterResumeState?.auto_mode ||
                        !!counterResumeState?.sys_run ||
                        !!counterResumeState?.blockers_ar?.length
                      }
                      className="hmi-btn hmi-btn-amber"
                      title={
                        !counterResumeChecked
                          ? "أكّد الفحص الميداني أولاً"
                          : "يرفع علم الاستكمال فقط — التشغيل الميكانيكي بيدك"
                      }
                    >
                      {counterResumeBusy ? "جاري البدء…" : "ابدأ استكمال العدّ"}
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {cycleOpen && (
        <div
          className="fixed inset-0 z-[76] bg-black/80 flex items-center justify-center p-4"
          onClick={() => (cycleBusy ? undefined : setCycleOpen(false))}
        >
          <div
            className="scada-panel w-full max-w-xl border-t-4 border-t-amber-400 overflow-hidden"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-label="استكمال وتفريغ الشحنة العالقة"
          >
            <div className="scada-panel-header py-3 px-4 flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-extrabold">
                <RotateCcw className="w-4 h-4 text-amber-400" />
                استكمال وتفريغ الشحنة العالقة
              </div>
              <button
                onClick={() => setCycleOpen(false)}
                disabled={cycleBusy}
                className="p-1 rounded hover:bg-slate-500/20 disabled:opacity-40"
                title="إغلاق"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-3 space-y-2.5 text-[11.5px]">
              {!isLive && (
                <div className="rounded border border-red-500/60 bg-red-500/10 text-red-200 p-2 font-bold leading-snug">
                  قراءة وحدة التحكم غير حيّة الآن — لا استكمال بلا قراءة مؤكدة للأزمنة المحفوظة.
                </div>
              )}

              {/* الأزمنة المحفوظة — من وحدة التحكم، لا حساب في المتصفح */}
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded border border-[#1E3146] p-2">
                  <div className="text-[10px] text-slate-400">زمن الخلط</div>
                  <div className="font-mono text-lg font-bold" style={{ color: "#38BDF8" }}>
                    {isLive ? `${cycleState?.mix_remaining_s ?? 0} / ${cycleState?.mix_time_sp ?? 0}` : "---"}
                    <span className="text-[10px] text-slate-400"> ث متبقٍ / إجمالي</span>
                  </div>
                  <div className="text-[10px] text-slate-500 font-mono">
                    منقضي: {isLive ? `${cycleState?.mix_elapsed_s ?? 0} ث` : "---"}
                  </div>
                </div>
                <div className="rounded border border-[#1E3146] p-2">
                  <div className="text-[10px] text-slate-400">زمن التفريغ</div>
                  <div className="font-mono text-lg font-bold" style={{ color: "#FB923C" }}>
                    {isLive ? `${cycleState?.disch_remaining_s ?? 0} / ${cycleState?.disch_time_sp ?? 0}` : "---"}
                    <span className="text-[10px] text-slate-400"> ث متبقٍ / إجمالي</span>
                  </div>
                  <div className="text-[10px] text-slate-500 font-mono">
                    منقضي: {isLive ? `${cycleState?.disch_elapsed_s ?? 0} ث` : "---"}
                  </div>
                </div>
              </div>

              <div className="rounded border border-amber-500/50 bg-amber-500/10 text-amber-100 p-2 font-bold leading-snug">
                {cycleState?.phase_label_ar || "—"}
                {!!cycleState?.estimated_s && (
                  <span className="font-mono text-[10px] block mt-0.5">
                    المدة المتوقعة ≈ {cycleState.estimated_s} ثانية
                  </span>
                )}
              </div>

              <ol className="space-y-1">
                {(cycleState?.steps || []).map((st, i) => (
                  <li key={st.key} className="flex items-start gap-2">
                    <span className="font-mono text-[10px] shrink-0 w-4 h-4 rounded bg-slate-500/25 inline-flex items-center justify-center">
                      {i + 1}
                    </span>
                    <span className="flex-1 leading-snug">
                      <b>{st.title_ar}</b> — {st.detail_ar}
                    </span>
                  </li>
                ))}
              </ol>

              <div className="rounded border border-[#1E3146] p-2 leading-snug text-[11px]">
                بعد انتهاء التفريغ <b>يفصل الخط</b> ولا يُستأنف أمر التشغيل القديم: القرار لك —
                أمر شغل جديد، أو استكمال نفس الأمر إن بقيت له باتشات.
              </div>

              <div className="flex items-center gap-2">
                <label className="shrink-0 font-bold">هامش إبقاء البوابة</label>
                <input
                  type="number"
                  dir="ltr"
                  min={5}
                  max={60}
                  step={1}
                  value={cycleHold}
                  onChange={(e) => setCycleHold(Math.max(5, Math.min(60, Number(e.target.value) || 5)))}
                  className="w-20 px-2 py-1 rounded font-mono bg-white dark:bg-[#142232] border border-slate-300 dark:border-[#2C445E]"
                />
                <span className="font-mono text-[10px] text-slate-400">ثانية (5 كحد أدنى)</span>
              </div>

              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={cycleChecked}
                  onChange={(e) => setCycleChecked(e.target.checked)}
                  className="mt-0.5"
                />
                <span className="leading-snug">
                  وقفت على الخط وتأكدت أن الخلاط خالٍ من الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة.
                </span>
              </label>

              {!!cycleState?.blockers_ar?.length && (
                <ul className="rounded border border-amber-500/60 bg-amber-500/10 text-amber-200 p-2 space-y-1 leading-snug">
                  {cycleState.blockers_ar.map((b, i) => (
                    <li key={i}>• {b}</li>
                  ))}
                </ul>
              )}

              <div className="flex items-center justify-end gap-2 pt-1">
                <button onClick={() => setCycleOpen(false)} disabled={cycleBusy} className="hmi-btn hmi-btn-neutral">
                  إلغاء
                </button>
                <button
                  onClick={runCycleResume}
                  disabled={
                    cycleBusy ||
                    !allowWrite ||
                    !isLive ||
                    !cycleChecked ||
                    !cycleState?.has_stuck_batch ||
                    !!cycleState?.line_energised
                  }
                  className="hmi-btn hmi-btn-amber"
                  title={
                    !allowWrite
                      ? "التحكم الحي غير مفعّل"
                      : !cycleChecked
                      ? "أكّد الفحص الميداني أولاً"
                      : "تشغيل التسلسل وفصل الخط في النهاية"
                  }
                >
                  {cycleBusy ? "جاري الاستكمال…" : "ابدأ الاستكمال"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 2.11.3 — التفريغ الموجَّه للشحنة العالقة. خطوات مرتّبة ومقروءة من وحدة التحكم،
          وزر واحد ينفّذها عبر مسار الأوامر المُدقَّق. لا مسح مباشر لأي بت ذاكرة. */}
      {drainOpen && (
        <div
          className="fixed inset-0 z-[75] bg-black/80 flex items-center justify-center p-4"
          onClick={() => (drainBusy ? undefined : setDrainOpen(false))}
        >
          <div
            className="scada-panel w-full max-w-xl border-t-4 border-t-orange-400 overflow-hidden"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-label="تفريغ الشحنة العالقة في الخلاط"
          >
            <div className="scada-panel-header py-3 px-4 flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-extrabold">
                <AlertTriangle className="w-4 h-4 text-orange-400" />
                تفريغ الشحنة العالقة في الخلاط
              </div>
              <button
                onClick={() => setDrainOpen(false)}
                disabled={drainBusy}
                className="p-1 rounded hover:bg-slate-500/20 disabled:opacity-40"
                title="إغلاق"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-3 space-y-2.5 text-[11.5px]">
              {/* حكم وحدة التحكم أولاً: إن كان الرابط مقطوعاً يُقال ذلك صراحةً بدل أن
                  يظنّ المشغّل أن العطل ميكانيكي. */}
              {!isLive && (
                <div className="rounded border border-red-500/60 bg-red-500/10 text-red-200 p-2 font-bold leading-snug">
                  قراءة وحدة التحكم غير حيّة الآن — لا يمكن تفريغ آمن بلا قراءة مؤكدة. افحص الشبكة أولاً.
                </div>
              )}

              <div className="rounded border border-slate-300 dark:border-[#1E3146] p-2.5 leading-relaxed">
                الشحنة الموجودة في الحلة شحنة حقيقية، ووحدة التحكم تحتفظ بها في ذاكرتها حتى يتم
                تفريغها فعلياً. <b>لن تُمسح الذاكرة من البرنامج</b> — تُحرَّر فقط عندما تفتح البوابة
                ميدانياً، فيتأكد البرنامج أن الحلة أُفرغت.
              </div>

              <ol className="space-y-1.5">
                {[
                  "أوقف الخط (إيقاف فوري) وانتظر توقف الخلاط والبريمة والساقية.",
                  "حوّل مفتاح الوضع إلى «يدوي» — البوابة لا تُفتح يدوياً في الأوتوماتيكي.",
                  `شغّل الساقية ثم البريمة، ثم افتح البوابة وأبقِها مفتوحة ${drainHold} ثوانٍ.`,
                  "أغلق البوابة: يعلن البرنامج فراغ الخلاط ويحرّر ذاكرة الشحنة.",
                  "أغلق الطلبية القديمة، ثم حمّل طلبية جديدة — القديمة لا تُستأنف.",
                ].map((s, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <span className="font-mono text-[10px] shrink-0 w-4 h-4 rounded bg-slate-500/25 inline-flex items-center justify-center">
                      {i + 1}
                    </span>
                    <span className="flex-1 leading-snug">{s}</span>
                  </li>
                ))}
              </ol>

              {/* حكم وحدة التحكم الآن — لا شيء منه محسوب في الواجهة */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 font-mono text-[10px]">
                {[
                  { k: "الشحنة معلنة", on: !!mixerStuck?.mix_has_bch },
                  { k: "البوابة مفتوحة", on: !!mixerStuck?.gate_open },
                  { k: "الخلاط فارغ", on: !!mixerStuck?.mix_is_empty },
                  { k: "الوضع يدوي", on: !mixerStuck?.auto_mode },
                ].map((cell) => (
                  <div
                    key={cell.k}
                    className={`rounded border px-1.5 py-1 text-center ${
                      cell.on
                        ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-500/40 bg-slate-500/10 text-slate-400"
                    }`}
                  >
                    {cell.k}
                    <div className="font-bold">{!isLive ? "---" : cell.on ? "1" : "0"}</div>
                  </div>
                ))}
              </div>

              {!!mixerStuck?.blockers_ar?.length && (
                <ul className="rounded border border-amber-500/60 bg-amber-500/10 text-amber-200 p-2 space-y-1 leading-snug">
                  {mixerStuck.blockers_ar.map((b, i) => (
                    <li key={i}>• {b}</li>
                  ))}
                </ul>
              )}

              <div className="flex items-center gap-2">
                <label className="shrink-0 font-bold">زمن فتح البوابة</label>
                <input
                  type="number"
                  dir="ltr"
                  min={5}
                  max={60}
                  step={1}
                  value={drainHold}
                  onChange={(e) => setDrainHold(Math.max(5, Math.min(60, Number(e.target.value) || 5)))}
                  className="w-20 px-2 py-1 rounded font-mono bg-white dark:bg-[#142232] border border-slate-300 dark:border-[#2C445E]"
                />
                <span className="font-mono text-[10px] text-slate-400">ثانية (5 كحد أدنى)</span>
              </div>

              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={drainChecked}
                  onChange={(e) => setDrainChecked(e.target.checked)}
                  className="mt-0.5"
                />
                <span className="leading-snug">
                  وقفت على الخط وتأكدت أن الخلاط خالٍ من الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة.
                </span>
              </label>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setDrainOpen(false)}
                  disabled={drainBusy}
                  className="hmi-btn hmi-btn-neutral"
                >
                  إلغاء
                </button>
                <button
                  onClick={runDrain}
                  disabled={
                    drainBusy ||
                    !allowWrite ||
                    !isLive ||
                    !drainChecked ||
                    !mixerStuck?.has_stuck_batch ||
                    !!lineEnergised
                  }
                  className="hmi-btn hmi-btn-amber"
                  title={
                    !allowWrite
                      ? "التحكم الحي غير مفعّل — لا يمكن إرسال أوامر"
                      : !drainChecked
                      ? "أكّد الفحص الميداني أولاً"
                      : "تشغيل التسلسل والتحقق من إعلان الفراغ"
                  }
                >
                  {drainBusy ? "جاري التفريغ…" : "ابدأ التفريغ"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {advancedOpen && (
        <PlcAdvancedPanel
          values={v}
          isLive={isLive}
          allowWrite={allowWrite}
          canApproveWeight={canControl}
          runCmd={runCmd}
          notify={notify}
          onClose={() => setAdvancedOpen(false)}
        />
      )}

      {/* Equipment faceplate — opened by settings mode or the manual list */}
      {fp && (
        <div
          className="fixed inset-0 z-[70] bg-black/75 flex items-center justify-center p-4"
          onClick={() => setSelectedUnit(null)}
        >
          <div
            className="scada-panel w-full max-w-2xl border-t-4 border-t-amber-400 overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="scada-panel-header py-3 px-4">
              <div className="flex items-center gap-2 text-sm">
                <Sliders className="w-4 h-4 text-amber-400" />
                <span>
                  لوحة تشغيل [{fp.code}] — {fp.titleAr}
                </span>
              </div>
              <button onClick={() => setSelectedUnit(null)} className="hmi-btn hmi-btn-neutral py-1 px-2.5">
                <X className="w-4 h-4" /> إغلاق
              </button>
            </div>

            <div className="p-4 space-y-4 text-xs">
              <div className="grid grid-cols-3 gap-3">
                <div className="p-3 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                  <div className="text-slate-400 text-[11px]">حالة التشغيل</div>
                  <div className="font-mono font-extrabold text-sm mt-1">
                    <span className={!isLive ? "text-slate-400" : v[fp.outSym] ? "text-emerald-400" : "text-slate-400"}>
                      {!isLive ? "---" : v[fp.outSym] ? "يعمل" : "متوقف"}
                    </span>
                  </div>
                </div>
                <div className="p-3 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                  <div className="text-slate-400 text-[11px]">الحماية الحرارية</div>
                  <div
                    className={`font-mono font-extrabold text-sm mt-1 ${
                      !isLive ? "text-slate-400" : v[fp.ovlSym] ? "text-red-500" : "text-emerald-400"
                    }`}
                  >
                    {!isLive ? "---" : v[fp.ovlSym] ? "مفصولة" : "سليمة"}
                  </div>
                </div>
                <div className="p-3 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                  <div className="text-slate-400 text-[11px]">سماحية التعشيق</div>
                  <div className="font-mono font-extrabold text-sm mt-1">
                    {!isLive ? "---" : v[fp.permSym] ? "متاحة" : "مقفلة"}
                  </div>
                </div>
              </div>

              {fp.swSym && (
                <button
                  onClick={() => runCmd(fp.swSym as string, true, `${v[fp.outSym] ? "إيقاف" : "تشغيل"} ${fp.titleAr}`)}
                  className={`w-full hmi-btn ${v[fp.outSym] ? "hmi-btn-stop" : "hmi-btn-start"}`}
                >
                  <Power className="w-4 h-4" /> {v[fp.outSym] ? "إيقاف المعدة" : "تشغيل المعدة"}
                </button>
              )}

              <div className="space-y-2">
                <div className="font-extrabold text-slate-700 dark:text-slate-200">
                  ضبط معاملات التشغيل — يُقرأ من وحدة التحكم بعد الكتابة للتأكيد:
                </div>
                {fp.setpoints.map((sp) => {
                  const curVal = spDrafts[sp.sym] ?? (isLive && v[sp.sym] != null ? String(v[sp.sym]) : "");
                  return (
                    <div
                      key={sp.sym}
                      className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-center p-2.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]"
                    >
                      <div className="sm:col-span-6 font-bold">{sp.label}</div>
                      <div className="sm:col-span-3">
                        <input
                          type="number"
                          dir="ltr"
                          placeholder={isLive ? "القيمة الحالية" : "---"}
                          min={sp.min}
                          max={sp.max}
                          step="any"
                          value={curVal}
                          onChange={(e) => setSpDrafts({ ...spDrafts, [sp.sym]: e.target.value })}
                          className="w-full px-2.5 py-1.5 rounded font-mono bg-white dark:bg-[#142232] border border-slate-300 dark:border-[#2C445E]"
                        />
                      </div>
                      <div className="sm:col-span-3 flex justify-end">
                        <button
                          disabled={curVal === ""}
                          onClick={() => runCmd(sp.sym, Number(curVal), `ضبط ${sp.label} على ${curVal} ${sp.unit}`)}
                          className="hmi-btn hmi-btn-amber w-full"
                        >
                          كتابة وتأكيد
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
