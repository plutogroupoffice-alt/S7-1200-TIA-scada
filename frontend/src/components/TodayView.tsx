import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertOctagon,
  ArrowLeft,
  Banknote,
  BookOpen,
  Boxes,
  ClipboardList,
  Gauge,
  HelpCircle,
  PackageCheck,
  Search,
  ShoppingCart,
  Sparkles,
  UserRound,
} from "lucide-react";
import { apiGet } from "../api";
import { fmtInt, fmtMoney } from "../format";

/**
 * «اليوم» (2.9.0) — الشاشة الأولى لكل مستخدم.
 *
 * الفكرة: النظام كان يفتح على «مسار عمل» (خط، فواتير، مخزن). لكن أول سؤال في الصباح ليس
 * «أي شاشة؟»، بل **«ما الذي يحتاجني الآن؟»**. هذه الشاشة تجيب عنه بأربعة أرقام حقيقية،
 * كل رقم بجانبه زر يودّيك إلى مكان التصرف — بلا تنقّل أعمى.
 *
 * مبدأ: لا حساب جديد هنا. كل رقم يأتي من مسار قائم، ولو فشل مسار (صلاحية أو انقطاع)
 * تظهر «—» بدل أن تنهار الشاشة.
 */

interface Props {
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  hasPerm: (code: string) => boolean;
  userName?: string;
  roleCode: string;
  /** مجموعات المستخدم: لتوجيهه إلى شاشته الأولى */
  groupTitle: string;
  openStatement: (party:{kind:"customer"|"supplier"; id:number; name:string}) => void;
  goto: (key: "S1" | "F1" | "F2" | "F3" | "F4" | "F5" | "S2" | "S4" | "S9" | "S14" | "S15" | "S16" | "F7" | "S7" | "F6" | "F8" | "S6", sub?: string) => void;
}

interface Card {
  key: string;
  title: string;
  value: string;
  sub: string;
  tone: "ok" | "warn" | "danger" | "navy";
  icon: React.FC<{ className?: string }>;
  action?: { label: string; go: () => void };
  /** شرح سريع يظهر عند الضغط على زر «ماذا أفعل هنا؟» داخل البطاقة */
  help?: string;
}

interface QuickAction {
  key: string;
  title: string;
  desc: string;
  icon: React.FC<{ className?: string }>;
  go: () => void;
  /** شرح سريع يظهر عند الضغط على زر «ماذا أفعل هنا؟» بجانب الإجراء */
  help?: string;
}

const TONE: Record<Card["tone"], string> = {
  ok: "var(--ok)",
  warn: "var(--warn, #b45309)",
  danger: "var(--danger, #b91c1c)",
  navy: "var(--navy, #032E47)",
};

/**
 * زر «ماذا أفعل هنا؟» — شرح سريع للمستخدم المبتدئ.
 * يفتح صندوقاً صغيراً فوق العنصر عند الضغط، ويغلق عند مغادرة الماوس أو الضغط مجدداً.
 * لا يغيّر أي منطق: مجرد نص إرشادي.
 */
/** مُصدَّر ليُستخدم في شاشات المحاسبة الأخرى (فواتير · مشتريات · مصروفات · أطراف) */
export const HelpButton: React.FC<{ text: string; className?: string }> = ({ text, className }) => {
  const [open, setOpen] = useState(false);
  return (
    <span
      className="relative inline-flex"
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-extrabold text-sky-300 hover:text-sky-100 hover:bg-sky-400/20 ${className || ""}`}
        title="ماذا أفعل هنا؟"
      >
        <HelpCircle className="w-3.5 h-3.5" />
        ماذا أفعل هنا؟
      </button>
      {open && (
        <span
          role="tooltip"
          className="absolute right-0 top-full mt-1 z-50 w-56 rounded-lg border border border-[#1f968a] bg-[#0a4a44] text-[#eafffb] text-[11px] leading-5 p-2 shadow-lg"
        >
          {text}
        </span>
      )}
    </span>
  );
};

export const TodayView: React.FC<Props> = ({ notify, hasPerm, userName, roleCode, groupTitle, goto, openStatement }) => {
  const isAccountant = roleCode === "accountant";
  const isOperator = roleCode === "operator";
  const isWarehouse = roleCode === "warehouse";
  const isManager = roleCode === "manager";
  const isGuidedRole = isAccountant || isOperator || isWarehouse || isManager;
  const [activeWo, setActiveWo] = useState<any | null>(null);
  const [activeAlarms, setActiveAlarms] = useState(0);
  const [creditInvoices, setCreditInvoices] = useState<any[] | null>(null);
  const [openPos, setOpenPos] = useState<any[] | null>(null);
  const [parties, setParties] = useState<Array<{ id: number; name: string; kind: string; code?: string }>>([]);
  const [q, setQ] = useState("");

  const load = useCallback(async () => {
    if (!isAccountant && (hasPerm("workorder.view") || hasPerm("batch.view") || hasPerm("scada.view"))) {
      try {
        const res = await apiGet<any>("/api/work-orders-active");
        setActiveWo(res?.active ? res.work_order : null);
      } catch {
        setActiveWo(null);
      }
    }
    if (hasPerm("alarm.view") || hasPerm("scada.view")) {
      try {
        const al = await apiGet<any[]>("/api/mes/alarms?active_only=true");
        setActiveAlarms(al.length);
      } catch {
        setActiveAlarms(0);
      }
    }
    if (hasPerm("sales.manage")) {
      try {
        const rows = await apiGet<any[]>("/api/sales-invoices?status=CREDIT&limit=200");
        setCreditInvoices(rows || []);
      } catch {
        setCreditInvoices(null);
      }
    }
    if (hasPerm("purchase.view")) {
      try {
        const rows = await apiGet<any[]>("/api/purchase-orders?limit=200");
        setOpenPos((rows || []).filter((p) => !["CLOSED", "CANCELLED", "RECEIVED"].includes(String(p.status || "").toUpperCase())));
      } catch {
        setOpenPos(null);
      }
    }
    // الأدوار الموجّهة تستخدم دليل الأطراف الكامل من اختصار واحد، فلا نحمّل نسخة بحث مكررة هنا.
    if (!isGuidedRole && hasPerm("party.view")) {
      try {
        const [c, s] = await Promise.all([
          apiGet<any[]>("/api/parties/customers").catch(() => []),
          apiGet<any[]>("/api/parties/suppliers").catch(() => []),
        ]);
        setParties([
          ...(c || []).map((x: any) => ({ id: x.id, name: x.name, code: x.code, kind: "عميل" })),
          ...(s || []).map((x: any) => ({ id: x.id, name: x.name, code: x.code, kind: "مورد" })),
        ]);
      } catch {
        setParties([]);
      }
    }
  }, [hasPerm, isAccountant, isGuidedRole]);

  useEffect(() => {
    void load();
  }, [load]);

  const creditTotal = useMemo(() => {
    if (!creditInvoices) return null;
    const sum = creditInvoices.reduce((acc, r) => {
      const total = Number(r.total_amount ?? r.total ?? 0);
      const paid = Number(r.paid_amount ?? r.paid ?? 0);
      return acc + Math.max(0, total - paid);
    }, 0);
    return Number.isFinite(sum) ? sum : null;
  }, [creditInvoices]);

  const alarms = activeAlarms;

  const cards: Card[] = [];
  if (!isAccountant && (hasPerm("scada.view") || hasPerm("workorder.view"))) {
    cards.push({
      key: "wo",
      title: "الشغل على الخط الآن",
      value: activeWo ? String(activeWo.order_number || activeWo.code || activeWo.id) : "لا شيء",
      sub: activeWo
        ? `${activeWo.product_name || activeWo.recipe_name || "أمر تشغيل"} · ${activeWo.status_ar || activeWo.status || ""}`
        : "الخط غير محمّل بأمر تشغيل",
      tone: activeWo ? "ok" : "navy",
      icon: ClipboardList,
      action: isGuidedRole ? undefined : { label: "أمر التشغيل", go: () => goto(hasPerm("workorder.view") ? "F2" : "F1") },
      help: "هذا هو أمر التشغيل الجاري على الخط الآن. من زر «أمر التشغيل» تفتح الشاشة لمتابعة أمر العمل أو إيقافه.",
    });
  }
  if (!isAccountant && (hasPerm("alarm.view") || hasPerm("scada.view"))) {
    cards.push({
      key: "alarms",
      title: "إنذارات قائمة",
      value: fmtInt(alarms),
      sub: alarms ? "تحتاج إقراراً من الفني" : "لا إنذار قائم — الخط هادئ",
      tone: alarms ? "danger" : "ok",
      icon: AlertOctagon,
      action: isGuidedRole ? undefined : { label: "الإنذارات", go: () => goto(hasPerm("alarm.view") ? "F5" : "F1") },
      help: "كل إنذار على الخط يحتاج معالجة ثم إقراراً من الفني. افتح شاشة الإنذارات للاطلاع على تفاصيله وتأكيده.",
    });
  }
  if (hasPerm("sales.manage")) {
    cards.push({
      key: "credit",
      title: "فواتير آجلة غير محصّلة",
      value: creditInvoices === null ? "—" : fmtInt(creditInvoices.length),
      sub: creditTotal === null ? "قيمة غير متاحة" : `المتبقي ${fmtMoney(creditTotal)} ج.م`,
      tone: creditInvoices && creditInvoices.length ? "warn" : "ok",
      icon: Banknote,
      action: isGuidedRole ? undefined : { label: "الفواتير", go: () => goto("S1") },
      help: "هذه فواتير البيع التي لم تُحصَّل بالكامل بعد. اضغط هنا لعرض الفواتير غير المحصلة ومتابعة التحصيل من العملاء.",
    });
  }
  if (hasPerm("purchase.view")) {
    cards.push({
      key: "po",
      title: "أوامر شراء مفتوحة",
      value: openPos === null ? "—" : fmtInt(openPos.length),
      sub: openPos && openPos.length ? "بانتظار استلام أو مطابقة" : "لا أمر مفتوح",
      tone: openPos && openPos.length ? "warn" : "ok",
      icon: ShoppingCart,
      action: isGuidedRole ? undefined : { label: "المشتريات", go: () => goto("F7") },
      help: "أوامر الشراء التي لم تُستلم أو تُغلق بعد. افتح شاشة المشتريات لمتابعة استلام البضاعة ومطابقة الفواتير.",
    });
  }
  if (hasPerm("inventory.view") && !hasPerm("sales.manage")) {
    cards.push({
      key: "stock",
      title: "أرصدة المخزن",
      value: "افتح",
      sub: "الخامات والمنتج التام وأذون الاستلام",
      tone: "navy",
      icon: ClipboardList,
      action: isGuidedRole ? undefined : { label: "الخامات", go: () => goto("S14") },
      help: "افتح رصيد الخامات والمنتج التام، وسجّل الجرد من نفس الشاشة عند الحاجة.",
    });
  }

  const makeAction = (
    key: string,
    title: string,
    desc: string,
    icon: QuickAction["icon"],
    target: Parameters<Props["goto"]>[0],
    sub?: string,
    help?: string,
  ): QuickAction => ({ key, title, desc, icon, go: () => goto(target, sub), help });

  const accountantActions: QuickAction[] = [
    hasPerm("party.view")
      ? { key: "parties", title: "العملاء والموردون", desc: "البطاقات، الأرصدة وكشوف الحساب", icon: UserRound, go: () => goto("S7", "directory"), help: "الخطوة الأولى: تأكد أن كل عميل ومورد له بطاقة وبيانات صحيحة قبل أي معاملة. افتح كشف الحساب لمراجعة الرصيد المستحق." }
      : null,
    hasPerm("sales.manage")
      ? { key: "invoices", title: "فواتير البيع والتحصيل", desc: "إصدار الفواتير ومتابعة المبالغ المحصلة", icon: Banknote, go: () => goto("S1"), help: "الخطوة الثانية: أصدر فاتورة البيع هنا عند كل عملية بيع، وسجّل الدفعات الجزئية لمتابعة التحصيل." }
      : null,
    hasPerm("purchase.view")
      ? { key: "purchases", title: "المشتريات", desc: "أوامر الشراء والاستلام وفواتير الموردين", icon: ShoppingCart, go: () => goto("F7"), help: "تابع أمر الشراء حتى استلام البضاعة، ثم سجّل فاتورة المورد لمطابقة المبلغ مع أمر الشراء." }
      : null,
    hasPerm("report.financial")
      ? { key: "reports", title: "التقارير والإقفال", desc: "راجع الأرصدة والنتائج قبل إقفال الفترة", icon: ClipboardList, go: () => goto("S9"), help: "الخطوة الأخيرة: راجع التقارير المالية للتأكد من صحة الأرصدة قبل إقفال الفترة المحاسبية." }
      : null,
    hasPerm("report.financial")
      ? { key: "treasury", title: "الخزينة والبنك", desc: "حركة النقدية والحسابات البنكية", icon: Banknote, go: () => goto("F8", "quick"), help: "سجّل حركة النقدية (قبض/صرف) من الخزينة أو البنك لتحديث الرصيد الفعلي." }
      : null,
    hasPerm("expense.view") || hasPerm("expense.manage")
      ? { key: "expenses", title: "المصروفات والرواتب", desc: "تسجيل ومراجعة المصروفات والمرتبات", icon: ClipboardList, go: () => goto("S6"), help: "الخطوة الثالثة: سجّل كل مصروف أو راتب هنا قبل نهاية اليوم حتى يظهر في التقارير بشكل صحيح." }
      : null,
  ].filter(Boolean) as QuickAction[];

  const operatorActions: QuickAction[] = [];
  if (hasPerm("scada.view")) operatorActions.push(makeAction("line", "حالة الخط", "تأكد من حالة التشغيل قبل بدء العمل.", Activity, "F1", undefined, "افتح شاشة الخط لمراقبة حالة المحطات والمؤشرات الحية قبل بدء أي عمل."));
  if (hasPerm("workorder.view")) operatorActions.push(makeAction("workorders", "أوامر التشغيل", "افتح الأمر المعتمد وتابع تعليمات الإنتاج.", ClipboardList, "F2", "workorders", "اختر أمر التشغيل المعتمد واعرض خطوات التنفيذ المطلوبة."));
  if (hasPerm("batch.view")) operatorActions.push(makeAction("batches", "سجل الباتشات", "راجع أوزان ونتائج التشغيل المسجلة.", ClipboardList, "F2", "batches", "راجع سجل الباتشات للتأكد من تسجيل الأوزان والنتائج بشكل صحيح."));
  if (hasPerm("recipe.view")) operatorActions.push(makeAction("recipes", "التركيبات المعتمدة", "اعرض التركيبة المطلوبة؛ لا تعدّلها من هنا.", BookOpen, "F3", "recipes", "اعرض التركيبة المعتمدة المطلوبة للتشغيل — القراءة فقط، التعديل من مسؤول النظام."));
  if (hasPerm("inventory.view")) operatorActions.push(makeAction("materials-plan", "احتياج المواد", "راجع الخامات المطلوبة للأوامر القادمة.", Boxes, "S2", undefined, "اعرض الخامات والكميات المطلوبة لأوامر التشغيل القادمة قبل بدء العمل."));
  if (hasPerm("report.production")) operatorActions.push(makeAction("performance", "الكفاءة والتوقفات", "راجع التوقفات ومؤشرات التشغيل.", Gauge, "S4", undefined, "راجع مؤشرات الكفاءة ومدة التوقفات للتأكد من أداء الخط."));

  const warehouseActions: QuickAction[] = [];
  if (hasPerm("inventory.view")) warehouseActions.push(makeAction("materials", "رصيد الخامات والجرد", "راجع الرصيد وسجّل الجرد؛ حركة الخامة في التبويب التالي.", Boxes, "S14", "catalog", "راجع رصيد كل خامة وسجّل الجرد من نفس الشاشة عند اختلاف الرصيد الفعلي."));
  if (hasPerm("purchase.view")) warehouseActions.push(makeAction("purchases", "المشتريات والاستلام", "تابع أوامر الشراء واستلام الخامات.", ShoppingCart, "F7", undefined, "افتح أمر الشراء لمطابقة الكمية المستلمة مع المطلوبة قبل إغلاقه."));
  if (hasPerm("inventory.view")) warehouseActions.push(makeAction("deliveries", "تسليم المنتج النهائي", "سجّل خروج المنتج من المخزن.", PackageCheck, "F4", undefined, "سجّل إذن تسليم المنتج النهائي عند خروج الشحنة من المخزن."));
  if (hasPerm("party.view")) warehouseActions.push(makeAction("parties", "العملاء والموردون", "البيانات والأرصدة؛ وسجل الأمانات من داخل الدليل.", UserRound, "S7", "directory", "راجع بطاقة الطرف ورصيده، وسجل الأمانات من داخل دليل الأطراف."));
  if (hasPerm("spare.parts")) warehouseActions.push(makeAction("spares", "قطع الغيار", "راجع أصناف قطع الغيار وحركتها.", ClipboardList, "S15", undefined, "راجع رصيد قطع الغيار وسجّل حركتها (صرف/توريد) من هذه الشاشة."));

  const managerActions: QuickAction[] = [];
  if (hasPerm("workorder.view")) managerActions.push(makeAction("workorders", "أوامر التشغيل", "راجع ما يجري اليوم والأوامر المفتوحة.", ClipboardList, "F2", "workorders", "راجع الأوامر المفتوحة والمغلقة اليوم لمتابعة خطة الإنتاج."));
  if (hasPerm("alarm.view")) managerActions.push(makeAction("alarms", "الإنذارات", "ابدأ بمعالجة التنبيهات الظاهرة على الخط.", AlertOctagon, "F5", "alarms", "اعرض الإنذارات النشطة على الخط وتابع حالة معالجتها."));
  if (hasPerm("inventory.view")) managerActions.push(makeAction("materials", "الخامات والجرد", "تابع الأرصدة والجرد وحركة المواد.", Boxes, "S14", "catalog", "راجع أرصدة الخامات والمنتج التام وحركة الجرد."));
  if (hasPerm("purchase.view")) managerActions.push(makeAction("purchases", "المشتريات", "راجع أوامر الشراء والاستلامات.", ShoppingCart, "F7", undefined, "راجع أوامر الشراء المفتوحة وحالة استلامها."));
  if (hasPerm("party.view")) managerActions.push(makeAction("parties", "العملاء والموردون", "راجع البيانات والأرصدة وكشوف الحساب.", UserRound, "S7", "directory", "راجع بطاقات الأطراف وأرصدتهم وكشوف الحساب."));
  if (hasPerm("report.financial")) managerActions.push(makeAction("reports", "التقارير المالية", "راجع النتائج والأرصدة للفترة.", BookOpen, "S9", undefined, "اعرض التقارير المالية لمتابعة نتائج الفترة وأرصدة الحسابات."));

  const defaultActions = [
    hasPerm("party.view") || hasPerm("customer.manage") || hasPerm("sales.manage")
      ? { key: "parties", title: "العملاء والموردون", desc: "بطاقات الأطراف وكشوف الحساب", icon: UserRound, go: () => goto("S7", "directory"), help: "افتح دليل الأطراف لمراجعة بطاقة أي عميل أو مورد وكشف حسابه." }
      : null,
    hasPerm("inventory.view")
      ? { key: "materials", title: "الخامات والجرد", desc: "الأرصدة والجرد وحركة الخامة", icon: ClipboardList, go: () => goto("S14", "catalog"), help: "راجع أرصدة الخامات والمنتج التام وسجّل الجرد عند اختلاف الرصيد." }
      : null,
    hasPerm("inventory.view")
      ? { key: "material-ledger", title: "كشف حركة خامة", desc: "الوارد والصرف ورصيد الأمانات", icon: ClipboardList, go: () => goto("S14", "ledger"), help: "اعرض حركات دخول وخروج كل خامة خلال فترة محددة للتحقق من الرصيد." }
      : null,
    hasPerm("party.view") || hasPerm("toll.view") || hasPerm("toll.manage")
      ? { key: "custody", title: "أمانات العملاء", desc: "جرد الأمانات واستهلاك الخامات", icon: UserRound, go: () => goto("S7", "withdrawals"), help: "سجّل الأمانات الواردة من العملاء واستهلاكها من الخامات." }
      : null,
    hasPerm("report.financial") || hasPerm("report.view")
      ? { key: "reports", title: "التقارير", desc: "التقارير المالية والتشغيلية", icon: Banknote, go: () => goto("S9"), help: "اختر التقرير المناسب لعرض النتائج والأرصدة خلال الفترة المطلوبة." }
      : null,
    hasPerm("sales.manage") || hasPerm("purchase.view")
      ? { key: "documents", title: "الفواتير والمشتريات", desc: "المستندات المفتوحة والمعاملات", icon: ShoppingCart, go: () => goto(hasPerm("sales.manage") ? "S1" : "F7"), help: "راجع المستندات المفتوحة (فواتير البيع أو أوامر الشراء) حسب صلاحيتك." }
      : null,
  ].filter(Boolean) as QuickAction[];

  const quickActions = isAccountant ? accountantActions : isOperator ? operatorActions : isWarehouse ? warehouseActions : isManager ? managerActions : defaultActions;
  const actionTitle = isAccountant ? "مسار العمل المحاسبي" : isOperator ? "خطوات العمل للمشغل" : isWarehouse ? "مهام أمين المخازن" : isManager ? "لوحة متابعة المدير" : "اختصارات العمل الإداري";
  const actionHint = isAccountant
    ? "ابدأ ببيانات الأطراف، ثم نفّذ المعاملة، وبعدها راجع النتائج."
    : isOperator
      ? "افحص الخط، افتح أمر التشغيل، ثم راجع الباتش والتركيبة المطلوبة."
      : isWarehouse
        ? "ابدأ بالمخزون أو الاستلام، وطابق الكمية قبل تسجيل أي حركة."
        : isManager
          ? "ابدأ بالتشغيل والتنبيهات، ثم راجع المخزون والمشتريات والنتائج."
          : "ابدأ من المهمة المطلوبة مباشرة، بدون البحث داخل الشاشات الفرعية.";

  const results = useMemo(() => {
    const term = q.trim().toLowerCase();
    if (!term) return [];
    return parties
      .filter((p) => p.name.toLowerCase().includes(term) || String(p.code || "").toLowerCase().includes(term))
      .slice(0, 8);
  }, [parties, q]);

  return (
    <div className="space-y-3 text-xs">
      {/* ------------------------------- الترحيب ------------------------------- */}
      <div className="scada-panel p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-sm font-extrabold text-slate-100 flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-sky-400" />
              {userName ? `أهلاً ${userName}` : "أهلاً بك"} — هذا ما يحتاجك اليوم
            </div>
            <div className="text-[11px] text-slate-400 mt-0.5">
              مجموعتك: <b>{groupTitle}</b>{isGuidedRole ? " · استخدم الاختصارات أدناه؛ بقية الشاشات من القائمة الجانبية." : " · الأرقام محسوبة الآن من نفس بيانات الشاشات، لا نسخة ثانية."}
            </div>
          </div>
          <button
            onClick={() => void load()}
            className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
            title="إعادة حساب الأرقام"
          >
            تحديث
          </button>
        </div>
      </div>

      {/* ---------------------- دليل المحاسب المبتدئ ---------------------- */}
      {isAccountant && (
        <div className="scada-panel p-3">
          <div className="flex items-center gap-1.5 text-sm font-extrabold mb-2">
            <BookOpen className="w-4 h-4 text-emerald-400" />
            دليل المحاسب — كيف يعمل النظام
          </div>
          <ol className="space-y-1.5 text-[11.5px] leading-5 text-slate-300">
            <li>
              <b className="text-sky-400">1. راجع العملاء والموردون</b> ←
              <span className="text-slate-400"> افتح «العملاء والموردون» وتأكد أن لكل طرف بطاقة وبيانات صحيحة.
                مثال: قبل إصدار فاتورة لمحل جديد، ابحث عن اسمه في دليل الأطراف وتأكد من بطاقته.</span>
            </li>
            <li>
              <b className="text-sky-400">2. أصدر الفواتير</b> ←
              <span className="text-slate-400"> من «فواتير البيع والتحصيل» سجّل عملية البيع الجديدة،
                وسجّل الدفعات الجزئية لمتابعة التحصيل.
                مثال: بعت بضاعة نقداً؟ أصدر فاتورة وسجّل الدفعة في نفس اللحظة.</span>
            </li>
            <li>
              <b className="text-sky-400">3. سجّل المصروفات</b> ←
              <span className="text-slate-400"> من «المصروفات والرواتب» أضف كل مصروف أو راتب قبل نهاية اليوم.
                مثال: دفعت إيجار المحل أو راتب عامل؟ سجّله هنا حتى يظهر في التقارير.</span>
            </li>
            <li>
              <b className="text-sky-400">4. راجع التقارير</b> ←
              <span className="text-slate-400"> من «التقارير والإقفال» تأكد من صحة الأرصدة والنتائج قبل إقفال الفترة.
                مثال: في نهاية الأسبوع راجع كشف حساب كل عميل كبير قبل قفل الفترة.</span>
            </li>
          </ol>
          <div className="text-[10.5px] text-amber-400/90 mt-2 flex items-center gap-1">
            <HelpCircle className="w-3.5 h-3.5 shrink-0" />
            تنبيه: كل بطاقة وكل إجراء في هذه الشاشة له زر صغير «ماذا أفعل هنا؟» — اضغط عليه في أي وقت لشرح الخطوة التالية.
          </div>
        </div>
      )}

      {/* ------------------------- مهام الإدارة السريعة ------------------------- */}
      {quickActions.length > 0 && (
        <div className="scada-panel p-3">
          <div className="flex items-center justify-between gap-2 mb-2">
            <div>
              <div className="text-sm font-extrabold">{actionTitle}</div>
              <div className="text-[11px] text-slate-400 mt-0.5">{actionHint}</div>
            </div>
            <Sparkles className="w-4 h-4 text-amber-400 shrink-0" />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2">
            {quickActions.map((action) => {
              const Icon = action.icon;
              return (
                // الغلاف النسبي يتيح وضع زر «ماذا أفعل هنا؟» خارج زر الإجراء نفسه (لا يجوز تداخل الأزرار)
                <div key={action.key} className="relative">
                  <button
                    type="button"
                    onClick={action.go}
                    className="today-quick-action text-right w-full"
                  >
                    <span className="today-quick-action-icon"><Icon className="w-4 h-4" /></span>
                    <span className="min-w-0">
                      <span className="block font-extrabold text-[12px]">{action.title}</span>
                      <span className="block text-[10.5px] text-slate-400 mt-0.5">{action.desc}</span>
                    </span>
                    <ArrowLeft className="w-3.5 h-3.5 mr-auto text-sky-400 shrink-0" />
                  </button>
                  {action.help && (
                    <span className="absolute top-1 left-1">
                      <HelpButton text={action.help} />
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* -------------------------------- البطاقات -------------------------------- */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2">
        {cards.map((c) => {
          const Icon = c.icon;
          return (
            <div key={c.key} className="rounded-lg border px-3 py-2 flex flex-col" style={{ borderColor: "var(--line)" }}>
              <div className="text-[10.5px] flex items-center gap-1.5" style={{ color: "var(--text-muted)" }}>
                <Icon className="w-3.5 h-3.5" />
                {c.title}
                {/* زر «ماذا أفعل هنا؟» بجانب عنوان البطاقة — يشرح الخطوة التالية للمبتدئ */}
                {c.help && <HelpButton text={c.help} className="!px-1 !py-0" />}
              </div>
              <div className="font-mono font-extrabold mt-0.5" style={{ color: TONE[c.tone], fontSize: 20, lineHeight: 1.15 }}>
                {c.value}
              </div>
              <div className="text-[10.5px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                {c.sub}
              </div>
              {c.action && (
                <button
                  onClick={c.action.go}
                  className="mt-1 self-start inline-flex items-center gap-1 text-[11px] font-extrabold text-sky-300 hover:text-sky-100"
                >
                  {c.action.label} <ArrowLeft className="w-3 h-3" />
                </button>
              )}
            </div>
          );
        })}
      </div>

      {/* ------------------------------ البحث الشامل ------------------------------ */}
      {/* البحث المختصر محجوب عن الأدوار الموجّهة لتجنب تكرار دليل الأطراف */}
      {!isGuidedRole && hasPerm("party.view") && (
      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span className="flex items-center gap-1.5">
            <Search className="w-3.5 h-3.5" /> ابحث عن عميل أو مورد
          </span>
          <span className="text-[10.5px] text-slate-400">
            {parties.length ? `${parties.length} طرف` : "غير متاح لحسابك"}
          </span>
        </div>
        <div className="p-2 space-y-2">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="ابحث عن عميل أو مورد بالكود أو الاسم..."
            className="w-full px-2 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54] text-[12px]"
          />
          {!!results.length && (
            <div className="divide-y divide-slate-700/40">
              {results.map((p) => (
                <div key={`${p.kind}-${p.id}`} className="flex items-center justify-between gap-2 py-1">
                  <span className="truncate">
                    <UserRound className="w-3.5 h-3.5 inline mr-1 text-slate-500" />
                    <b className="text-slate-100">{p.name}</b>
                    <span className="text-[10.5px] text-slate-400 mr-2">
                      {p.kind} · {p.code || ""}
                    </span>
                  </span>
                  <button
                    onClick={() => openStatement({kind:p.kind === "مورد" ? "supplier" : "customer", id:p.id, name:p.name})}
                    className="hmi-btn hmi-btn-navy py-0.5 px-2 text-[10.5px]"
                    title="كشف حساب الطرف المحدد"
                  >
                    افتح حسابه
                  </button>
                </div>
              ))}
            </div>
          )}
          {q.trim() && !results.length && (
            <div className="text-[11px] text-slate-500">لا نتيجة — جرّب جزءاً من الاسم أو الكود فقط.</div>
          )}
        </div>
      </div>
      )}

      {/* --------------------------- من أين أبدأ؟ --------------------------- */}
      {!isGuidedRole && <div className="text-[10.5px] text-slate-500 flex flex-wrap items-center gap-x-3 gap-y-1">
        <span>شاشتك الأولى دائماً هنا. ومن هنا:</span>
        {hasPerm("sales.manage") && (
          <button onClick={() => goto("S7")} className="text-sky-300 hover:text-sky-100 font-extrabold">
            العملاء والموردون وكشوفهم
          </button>
        )}
        {(hasPerm("scada.view") || hasPerm("workorder.view")) && (
          <button onClick={() => goto(hasPerm("scada.view") ? "F1" : "F2")} className="text-sky-300 hover:text-sky-100 font-extrabold">
            {hasPerm("scada.view") ? "شاشة الخط" : "أوامر التشغيل"}
          </button>
        )}
        {hasPerm("user.manage") && (
          <button onClick={() => goto("F6")} className="text-sky-300 hover:text-sky-100 font-extrabold">
            الإدارة (المستخدمون وPLC والسجلات)
          </button>
        )}
      </div>}
    </div>
  );
};
