import React, { useCallback, useEffect, useRef, useState } from "react";
import { Activity, AlertOctagon, Phone, Banknote, ChevronsLeft, ClipboardList, DatabaseZap, Gauge, Wrench, ChevronsRight, ClipboardCheck, Cpu, Eye, EyeOff, Factory, FileBarChart2, FlaskConical, Landmark, LogOut, Maximize, Menu, Minimize, Monitor, Moon, Radio, ReceiptText, Shield, ShoppingCart, Sun, Users, Volume2, VolumeX, Warehouse, Search, BookOpen, Sparkles, Settings2, PackageCheck, Boxes, Wrench as WrenchIcon } from "lucide-react";
import {
  FactoryIdentity,
  PLUTO_CREDIT_LINE,
  PLUTO_GROUP_LOGO_TRANSPARENT_URL,
  PLUTO_GROUP_LOGO_URL,
  PLUTO_GROUP_MARK_URL,
  PLUTO_SALES_PHONE_DISPLAY,
  PLUTO_SALES_PHONE_TEL,
  PlcPublicState,
  UserProfile,
  apiGet,
  apiPost,
  apiRequest,
  factoryFromSettings,
  getAuthToken,
  registerUnauthorizedHandler,
  setAuthToken,
  storageGet,
  storageSet,
} from "./api";
import { EngineeringAdminView } from "./components/EngineeringAdminView";
import { ProductionMesView } from "./components/ProductionMesView";
import { InAppDocumentHost } from "./inAppDocs";
import { type LiveStatus } from "./live";
import { ROUTES, buildUrl, openWindow, readWindowMode, routeByPath, routeFor, type RouteDef } from "./routing";
import { useScadaLink } from "./useScadaLink";
import { bus, readFilters, writeFilters } from "./windowBus";
import { Filter, PictureInPicture2, MonitorUp, X } from "lucide-react";
import { useLiveRefresh } from "./useLiveRefresh";
import LiveLine from "./components/LiveLine";
import type {LineEndpoint,LineQuality} from "./components/LineStream";
import { MultiScreenPanel } from "./components/MultiScreenPanel";
import { DeliveriesHubView } from "./components/hub/DeliveriesHubView";
import { AccountingReportsView } from "./components/hub/AccountingReportsView";
import { StatementBuilder } from "./components/StatementBuilder";
import { AssetsTreasuryView } from "./components/AssetsTreasuryView";
import { InvoicesView } from "./components/InvoicesView";
import { ProductsHubView } from "./components/hub/ProductsHubView";
import { MaterialsHubView } from "./components/hub/MaterialsHubView";
import { PartiesHubView } from "./components/hub/PartiesHubView";
import { MaintenanceHubView, SparesHubView } from "./components/hub/MaintenanceSparesHubView";
import { PurchasesHubView } from "./components/hub/PurchasesHubView";
import { TodayView } from "./components/TodayView";
import { PlanningLotsView } from "./components/PlanningLotsView";
import { OeeDowntimeView } from "./components/OeeDowntimeView";
import { RecordsAdminView } from "./components/RecordsAdminView";
import { ExpensesView } from "./components/ExpensesView";

import {
  groupForRole,
  groupTitle,
  homeForGroup,
  screenInGroup,
  type UserGroup,
} from "./groups";


/**
 * شعار «بلوتو جروب» الرسمي — يُعرض دائماً على لوحة بيضاء.
 *
 * سبب اللوحة البيضاء ليس تزيينياً: كلمة PLUTO GROUP في الشعار لونها `#023047` بالضبط،
 * وهو نفسه لون خلفية الشريط التعريفي. وضع الشعار الشفاف مباشرة على التدرّج يجعل
 * الكلمة غير مرئية تماماً؛ اللوحة البيضاء تُعيده إلى هيئته المعتمدة في الملف الأصلي.
 *
 * الخلفية الشفافة تبقى مفيدة في كل مكان آخر (طباعة، مستندات، خلفيات فاتحة).
 */
function PlutoGroupLogo({ size = "md" }: { size?: "md" | "lg" }) {
  const h = size === "lg" ? "h-32 md:h-40" : "h-16";
  return (
    <div className="rounded-2xl bg-white p-3 shadow-lg w-fit">
      <img
        src={PLUTO_GROUP_LOGO_TRANSPARENT_URL}
        alt="PLUTO GROUP — Industrial Solutions & Solar Systems"
        className={`${h} w-auto object-contain`}
        onError={(e) => {
          // احتياط: إن غاب الملف الشفاف نرجع للشعار القديم بدل صورة مكسورة
          const el = e.currentTarget as HTMLImageElement;
          if (el.dataset.fallback === "1") return;
          el.dataset.fallback = "1";
          el.src = PLUTO_GROUP_LOGO_URL;
        }}
      />
    </div>
  );
}

/**
 * مفاتيح الشاشات.
 * F1…F9 لها اختصارات لوحة مفاتيح (تراث غرفة التحكم).
 * S1…S4 شاشات كاملة بلا اختصار — أُضيفت لأنها كانت مدفونة كتبويبات داخل شاشة أخرى
 * (المبيعات داخل المخازن، قطع الغيار داخل المخازن، التخطيط وOEE داخل الهندسة).
 */
import type { WorkstationKey } from "./routing";

const DEFAULT_PLC_STATE: PlcPublicState = {
  operating_mode: "READ_ONLY",
  connected: false,
  data_quality: "DISCONNECTED",
  last_poll_utc: null,
  active_work_order_id: null,
  active_operator_name: "-",
  plc: {
    ip_address: "192.168.0.252",
    tcp_port: 502,
    unit_id: 1,
    protocol: "MODBUS_TCP",
    latency_ms: 0,
    avg_latency_ms: 0,
    total_polls: 0,
    failed_polls: 0,
    reconnect_count: 0,
    last_error: null,
  },
  pipeline: { hopper_batch_id: null, mixer_batch_id: null },
  active_alarms: [],
  live_trend: [],
  values: {},
  unavailable_outputs: [],
};

/**
 * Control-room function-key definitions.
 * `perms` is an OR-list: a workstation button is rendered ONLY when the signed-in
 * role actually owns at least one of the permissions the screen is built for.
 * This is what keeps an operator out of engineering/accounting screens entirely.
 */
export const WORKSTATION_DEFS: Array<{
  key: WorkstationKey;
  /** تصنيف وحدة العمل */
  group: string;
  /**
   * 2.6.0 — لمن تُعرض الشاشة من مجموعات الأدوار الخمسة. التطبيق الفعلي للصلاحيات يبقى في الخادم.
   * غيابها = تظهر للجميع. هذا **تنظيم عرض** لا صلاحيات؛ الخادم يظل يفرض الصلاحية.
   */
  userGroups?: UserGroup[];
  title: string;
  icon: React.FC<{ className?: string }>;
  perms: string[];
  /** اختصار لوحة مفاتيح — F1…F9 فقط */
  hotkey?: string;
  /**
   * أزرار فرعية تظهر أسفل الزر الجانبي عند الضغط عليه (توسيع/طي)، وكل زر يفتح
   * التبويب الخاص به مباشرة بدل التنقل اليدوي داخل الشاشة.
   * `subTab` هو مفتاح التبويب داخل الشاشة نفسها.
   */
  subItems?: Array<{ key: string; title: string; hint?: string; subTab?: string; perm?: string; target?: WorkstationKey }>;
}> = [
  // ==================== التشغيل: الخط الحي وأوامر الإنتاج والدفعات ====================
  { key: "S11", group: "OPS", title: "اليوم — ما يحتاجك الآن", icon: Sparkles, perms: ["scada.view", "sales.manage", "party.view", "inventory.view", "workorder.view", "report.view"], userGroups: ["OPS", "ACC", "STOCK", "ADMIN", "MANAGER"] },
  { key: "F1", group: "OPS", userGroups: ["OPS", "MANAGER", "ADMIN"], title: "شاشة الخط الحية", icon: Activity, perms: ["scada.view"], hotkey: "F1" },
  {
    key: "F2",
    group: "OPS",
    userGroups: ["OPS", "MANAGER"],
    title: "أوامر الإنتاج والدفعات",
    icon: ClipboardCheck,
    perms: ["batch.view", "workorder.view"],
    hotkey: "F2",
    subItems: [
      { key: "f2-wo", title: "أوامر التشغيل", hint: "أوامر التشغيل وتحميل الخط", subTab: "workorders", perm: "workorder.view" },
      { key: "f2-new", title: "بدء إنتاج", hint: "أمر شغل جديد: عميل ونوع تصنيع وتركيبة وكمية", subTab: "produce" },
      { key: "f2-batches", title: "سجل الدفعات", hint: "سجل الدفعات وتذاكر الوزن", subTab: "batches", perm: "batch.view" },
      { key: "f2-kpis", title: "مؤشرات الأداء", hint: "مؤشرات الأداء التنفيذية للمصنع", subTab: "kpis", perm: "scada.view" },
    ],
  },
  { key: "S4", group: "OPS", userGroups: ["MANAGER", "OPS"], title: "كفاءة الخط والتوقفات", icon: Gauge, perms: ["report.production", "equipment.manage"] },
  { key: "S16", group: "OPS", userGroups: ["MANAGER"], title: "الصيانة", icon: WrenchIcon, perms: ["spare.parts", "equipment.manage"] },

  // ========================= التركيبات وتخطيط الإنتاج =========================
  {
    key: "F3",
    group: "REC",
    userGroups: ["OPS", "MANAGER"],
    title: "التركيبات",
    icon: FlaskConical,
    perms: ["recipe.view"],
    hotkey: "F3",
    subItems: [
      { key: "f3-recipes", title: "التركيبات المعتمدة", hint: "التركيبات المعتمدة وإصداراتها", subTab: "recipes" },
      { key: "f3-calc", title: "حاسبة الخلطات", hint: "حاسبة الخلطات ومطابقة الأرصدة", subTab: "calculator" },
    ],
  },
  { key: "S2", group: "REC", userGroups: ["OPS", "MANAGER"], title: "تخطيط الإنتاج واحتياجات الخامات", icon: ClipboardList, perms: ["inventory.view", "workorder.manage"] },

  // ========================= المنتج النهائي والتسليم =========================
  {
    key: "S13",
    group: "FG",
    userGroups: ["STOCK", "MANAGER"],
    title: "المنتج النهائي",
    icon: PackageCheck,
    perms: ["inventory.view", "toll.manage", "toll.view"],
  },
  {
    key: "F4",
    group: "FG",
    userGroups: ["STOCK", "MANAGER"],
    title: "تسليم المنتج النهائي",
    icon: Warehouse,
    perms: ["inventory.view"],
    hotkey: "F4",
  },

  // ===================== العملاء والموردون والفواتير =====================
  {
    key: "S7",
    group: "PARTY",
    userGroups: ["STOCK", "ACC", "MANAGER"],
    title: "العملاء والموردون",
    icon: Users,
    perms: ["customer.manage", "party.view", "sales.manage", "purchase.manage", "purchase.view", "report.financial", "toll.invoice"],
    subItems: [
      { key: "s7-directory", title: "دليل العملاء والموردين", hint: "البطاقات والأرصدة وكشف الحساب", subTab: "directory" },
      { key: "s7-custody", title: "استهلاك خامات العملاء", hint: "كميات الاستهلاك وتفاصيل الدفعات", subTab: "withdrawals" },
    ],
  },
  // 2.10.0 — مكان واحد للفاتورة: جدول واحد لكل المستندات + نموذج إصدار واحد.
  {
    key: "S1",
    group: "PARTY",
    userGroups: ["ACC", "MANAGER"],
    title: "الفواتير",
    icon: Banknote,
    perms: ["sales.manage", "toll.invoice", "report.financial"],
  },

  // ==================== التقارير والمتابعة والمالية ====================
  {
    key: "F5",
    group: "RPT",
    userGroups: ["MANAGER", "OPS"],
    title: "التقارير والمتابعة",
    icon: FileBarChart2,
    perms: ["report.view", "alarm.view"],
    hotkey: "F5",
    subItems: [
      { key: "f5-alarms", title: "التنبيهات الحية", hint: "التنبيهات الحية وسجل الأحداث", subTab: "alarms" },
      { key: "f5-equipment", title: "ساعات التشغيل", hint: "ساعات التشغيل والصيانة الوقائية", subTab: "equipment" },
      { key: "f5-reports", title: "مركز التقارير", hint: "مركز التقارير الرسمية", subTab: "reports" },
    ],
  },
  { key: "S9", group: "RPT", userGroups: ["ACC", "MANAGER"], title: "التقارير المالية والإقفال", icon: BookOpen, perms: ["report.financial", "sales.manage"] },
  { key: "S6", group: "RPT", userGroups: ["ACC", "MANAGER"], title: "المصروفات والرواتب", icon: ReceiptText, perms: ["expense.view", "expense.manage"] },
  {
    key: "F8",
    group: "RPT",
    userGroups: ["ACC", "MANAGER"],
    title: "الخزينة والبنك والأصول",
    icon: Landmark,
    perms: ["report.financial", "system.settings"],
    hotkey: "F8",
    subItems: [
      { key: "f8-quick", title: "الخزينة والبنك", hint: "حركة خزينة/بنك ومطابقة", subTab: "quick" },
      { key: "f8-assets", title: "الأصول", hint: "سجل الأصول والإهلاك", subTab: "assets" },
      { key: "f8-bank", title: "البنك", hint: "الحسابات البنكية والتسويات", subTab: "bank" },
      { key: "f8-cash", title: "الجلسات النقدية", hint: "جلسات الخزينة النقدية", subTab: "cash" },
    ],
  },

  // ========================= الخامات والمشتريات والمستلزمات =========================
  {
    key: "S14",
    group: "MAT",
    userGroups: ["STOCK", "MANAGER"],
    title: "الخامات والجرد",
    icon: Boxes,
    perms: ["inventory.view", "recipe.view", "toll.execute", "toll.manage", "purchase.manage"],
    subItems: [
      { key: "s14-catalog", title: "رصيد الخامات والجرد", hint: "كتالوج الخامات وعمليات الجرد والتسوية", subTab: "catalog" },
      { key: "s14-ledger", title: "كشف حركة خامة", hint: "الوارد والصرف ورصيد المصنع وأمانات العملاء", subTab: "ledger" },
    ],
  },
  // 2.10.0 — شاشتان موحّدتان: الأصناف (شكاير/خيوط/قطع غيار) والصيانة
  {
    key: "S15",
    group: "MAT",
    userGroups: ["STOCK", "MANAGER"],
    title: "قطع الغيار والمستلزمات",
    icon: Boxes,
    perms: ["spare.parts"],
  },
  {
    key: "F7",
    group: "MAT",
    userGroups: ["STOCK", "ACC", "MANAGER"],
    // 2.10.0 — جدول واحد + نموذج واحد بدل ثلاثة تبويبات (شراء سريع · أوامر · فواتير)
    title: "المشتريات",
    icon: ShoppingCart,
    perms: ["purchase.view", "purchase.manage"],
    hotkey: "F7",
  },

  // ============================ إدارة النظام ============================
  {
    key: "F6",
    group: "SYS",
    userGroups: ["ADMIN"],
    title: "إدارة النظام",
    icon: Cpu,
    perms: ["plc.configure", "user.manage", "system.settings"],
    hotkey: "F6",
    subItems: [
      { key: "f6-net", title: "اتصال خط الإنتاج", hint: "اتصال وحدة التحكم وماسح الشبكة", subTab: "plc_net", perm: "plc.configure" },
      { key: "f6-rbac", title: "المستخدمون والصلاحيات", hint: "المستخدمون والأدوار الخمسة وسجل التدقيق", subTab: "rbac", perm: "user.manage" },
      { key: "f6-identity", title: "بيانات المصنع", hint: "بيانات المصنع والترويسة المطبوعة", subTab: "identity", perm: "system.settings" },
      { key: "f6-backup", title: "الإعدادات والنسخ الاحتياطي", hint: "إعدادات المصنع ومعايرة الزيت والنسخ الاحتياطي", subTab: "backup", perm: "system.settings" },
      { key: "f6-sites", title: "المواقع", hint: "المواقع والفروع المتعددة", subTab: "sites", perm: "system.settings" },
    ],
  },
  { key: "S5", group: "SYS", userGroups: ["ADMIN"], title: "السجلات والنسخ الاحتياطي", icon: DatabaseZap, perms: ["user.manage", "system.settings"] },
];

export const WORKSTATION_GROUPS: Array<{ key: string; title: string; icon: React.FC<{ className?: string }> }> = [
  { key: "MAT", title: "الخامات", icon: Boxes },
  { key: "REC", title: "التركيبات", icon: FlaskConical },
  { key: "OPS", title: "التشغيل", icon: Activity },
  { key: "FG", title: "المنتج النهائي", icon: PackageCheck },
  { key: "PARTY", title: "العملاء", icon: Users },
  { key: "RPT", title: "التقارير", icon: FileBarChart2 },
  { key: "SYS", title: "إدارة النظام", icon: Settings2 },
];

export const App: React.FC = () => {
  const [user, setUser] = useState<UserProfile | null>(null);
  /** نسخة السيرفر كما هي مبنية فعلاً — تُقرأ من الـAPI بدل رقم مكتوب يدوياً في الواجهة. */
  const [serverVersion, setServerVersion] = useState<string>("");
  const [booting, setBooting] = useState<boolean>(!!getAuthToken());
  /**
   * 2.11.0 — الشاشة المفتوحة تأتي من المسار (`/alarms`, `/live` …) لا من قيمة
   * ثابتة، فتصبح كل نافذة قابلة للحفظ وإعادة التحميل والفتح على شاشة أخرى.
   *
   * 2.11.1 — تعديل الشاشة الحيّة لا يمسّ هذا المنطق: عدّادات الزمن صارت سبع
   * شرائح ملتصقة بمعدّاتها على المخطط، بلا كروت ولا تغيير في التوجيه.
   *
   * 2.11.2 — التوجيه أيضاً لم يتغيّر. عطل «الصفحة البيضاء» من زر ورقة الإنتاج
   * كان في تصيير الشاشة لا في المسار، وعالجه `ErrorBoundary` في `main.tsx`.
   *
   * 2.11.3 — التوجيه لم يتغيّر مرة أخرى: الشحنة العالقة في الخلاط صارت شريطاً
   * داخل شاشة الخط الحيّة نفسها، لا شاشة منفصلة تُفتح وتُغلق.
   *
   * 2.11.4 — كذلك: الاستكمال والتفريغ زران في لوحة مفاتيح التشغيل الرئيسية
   * ونافذتان فوق المخطط، فلا مسار جديد ولا صفحة جديدة.
   *
   * 2.11.5 — أيضاً: تشخيص الزيت نافذة داخل «الإعدادات المتقدمة» (تبويب الزيت)،
   * وأحكام الشحنة العالقة صارت شرطية داخل الشاشة نفسها. لا مسار جديد.
   */
  const bootMode = useRef(readWindowMode());
  /**
   * 2.11.0 — نافذة فُتحت على مسار صريح (`/alarms`) يجب أن تحترم مسارها ولا
   * تُسحب إلى «بيت الدور» أو آخر شاشة استخدمها المستخدم. الهبوط التلقائي يخصّ
   * النافذة الرئيسية وحدها (الجذر `/`).
   */
  const explicitRoute = useRef(routeByPath(window.location.pathname.replace(/^\/+/, "")).path !== "");
  const [windowMode, setWindowMode] = useState(bootMode.current);
  const [workstation, setWorkstation] = useState<WorkstationKey>(() =>
    routeByPath(window.location.pathname.replace(/^\/+/, "")).ws,
  );
  /** 2.4.0 — «بيت» حسب الدور: المحاسب يفتح على استعلام سريع لا على رسم خط الإنتاج. */
  const landedByRole = useRef(false);
  const [f6SubTab, setF6SubTab] = useState<string | null>(null);
  /** التبويب الفرعي المفتوح من الشريط الجانبي (شاشة + مفتاح تبويب) */
  const [navSub, setNavSub] = useState<{ ws: WorkstationKey; sub: string } | null>(() => {
    const r = routeByPath(window.location.pathname.replace(/^\/+/, ""));
    return r.sub ? { ws: r.ws, sub: r.sub } : null;
  });
  /** كشف الحساب الموحّد: يُفتح من أي شاشة كطبقة واحدة، وليس كشاشة ثانية */
  const [statementParty, setStatementParty] = useState<{kind: "customer" | "supplier"; id: number; name?: string} | null>(null);
  /** أي أزرار جانبية موسّعة لإظهار أزرارها الفرعية */
  const [navExpanded, setNavExpanded] = useState<Record<string, boolean>>({});
  const [receiptPreset, setReceiptPreset] = useState<Record<string,string>>();
  useEffect(() => { if (workstation !== "S14") setReceiptPreset(undefined); }, [workstation]);
  const [plcState, setPlcState] = useState<PlcPublicState>(DEFAULT_PLC_STATE);
  // لكل مستخدم ذوقه: فاتح / غامق / حسب النظام — محفوظ باسم المستخدم نفسه
  const [themeMode, setThemeMode] = useState<"light" | "dark" | "system">(
    () => (storageGet("pluto_theme") as "light" | "dark" | "system") || "system",
  );
  const [systemDark, setSystemDark] = useState<boolean>(() => {
    try {
      return window.matchMedia("(prefers-color-scheme: dark)").matches;
    } catch {
      return true;
    }
  });
  const dark = themeMode === "dark" || (themeMode === "system" && systemDark);

  const [clock, setClock] = useState<string>(() =>
    new Date().toLocaleTimeString("en-GB"),
  );
  // شريط التنقّل الجانبي: مطوي (أيقونات فقط) أو مفتوح — يُحفظ لكل مستخدم
  const [navCollapsed, setNavCollapsed] = useState<boolean>(() => storageGet("pluto_nav_collapsed") === "1");
  const [navOpen, setNavOpen] = useState<boolean>(false); // درج الجوال
  const [hornMuted, setHornMuted] = useState<boolean>(false);
  /** 2.11.0 — لا نبثّ المظهر قبل أن يُقرأ المحفوظ، وإلا استُبدل ذوق النافذة الجديدة */
  const themeBroadcastReady = useRef(false);
  /** 2.11.0 — متابعة تنقّل النافذة القائدة (اختياري من لوحة الشاشات) */
  const [followNav, setFollowNav] = useState<boolean>(() => storageGet("pluto_follow_nav") === "1");
  /** لوحة تخطيط الشاشات */
  const [screenPanel, setScreenPanel] = useState<boolean>(false);
  const [isFullscreen, setIsFullscreen] = useState<boolean>(false);

  const toggleFullscreen = async () => {
    try {
      if (!document.fullscreenElement) {
        await document.documentElement.requestFullscreen();
        setIsFullscreen(true);
      } else {
        await document.exitFullscreen();
        setIsFullscreen(false);
      }
    } catch {
      /* browser blocks fullscreen outside a user gesture — ignore silently */
    }
  };

  // Login form states
  // Industrial security: the terminal never pre-fills credentials.
  const [lgUser, setLgUser] = useState("");
  const [lgPass, setLgPass] = useState("");
  const [showPass, setShowPass] = useState(false);
  const [lgBusy, setLgBusy] = useState(false);
  const [lgErr, setLgErr] = useState<string | null>(null);
  /** رابط الدخول من أجهزة المصنع على نفس الشبكة — يُقرأ من السيرفر نفسه فلا يُخمَّن. */
  const [lanAccess, setLanAccess] = useState<{
    primary_url: string | null;
    urls: Array<{ ip: string; url: string }>;
    hostname: string;
    local_url: string;
    lan_ready: boolean;
  } | null>(null);

  // Notifications & Confirm Dialog
  const [toasts, setToasts] = useState<Array<{ id: number; msg: string; kind: string }>>([]);
  const [confirmModal, setConfirmModal] = useState<{
    title: string;
    desc: string;
    fn: () => Promise<void>;
  } | null>(null);

  /** حالة النبض الحيّ — تُعرض كمؤشر صغير في الشريط العلوي */
  const [liveStatus, setLiveStatus] = useState<LiveStatus>("idle");

  // 2.9.2 — ثلاث دوال تُمرَّر لعشرات المكوّنات. إن أُعيد إنشاؤها كل رسم (وهذا ما كان يحدث:
  // الشريط الحيّ يرسم التطبيق كل ثانية) فكل `useEffect` يعتمد عليها يعاد تشغيله كل ثانية،
  // فنغرق الخادم بطلبات لا نهائية وتُصبح الأزرار «معلّقة». الهوية الآن ثابتة.
  const notify = useCallback((msg: string, kind: "success" | "error" | "info" = "info") => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev, { id, msg, kind }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), 4200);
  }, []);

  const confirmCmd = useCallback((title: string, desc: string, fn: () => Promise<void>) => {
    setConfirmModal({ title, desc, fn });
  }, []);

  const perms = user?.permissions;
  const hasPerm = useCallback((code: string) => !!perms?.includes(code), [perms]);
  const [s7Quality,setS7Quality] = useState<LineQuality>('DISCONNECTED');
  // Display-only hysteresis: suppress brief network blips from flashing the header badge.
  // Safety/command gating inside LiveLine remains fail-closed on every single frame.
  const [displayS7Quality, setDisplayS7Quality] = useState<LineQuality>('DISCONNECTED');
  useEffect(() => {
    if (s7Quality === 'LIVE') {
      setDisplayS7Quality('LIVE');
      return;
    }
    if (s7Quality === 'DISCONNECTED') {
      setDisplayS7Quality('DISCONNECTED');
      return;
    }
    const t = window.setTimeout(() => setDisplayS7Quality(s7Quality), 2500);
    return () => window.clearTimeout(t);
  }, [s7Quality]);
  const [endpoint,setEndpoint] = useState<LineEndpoint>();
  useEffect(()=>{
    if(!user || !(hasPerm('scada.view') || hasPerm('plc.configure'))){setEndpoint(undefined);return}
    let request:AbortController|undefined;
    async function refresh(){
      request?.abort();
      const currentRequest=request=new AbortController();
      const timeout=window.setTimeout(()=>currentRequest.abort(),3000);
      try {
        const current=await apiRequest<LineEndpoint>('GET','/api/plc/active-endpoint',undefined,currentRequest.signal);
        if(!currentRequest.signal.aborted && typeof current?.siemens==='boolean')setEndpoint(current);
      } catch { /* A failed refresh isn't a configuration change. F1 ages its own readings. */ }
      finally{window.clearTimeout(timeout)}
    }
    void refresh();
    const timer=window.setInterval(refresh,5000);
    window.addEventListener('plc-profile-changed',refresh);
    return ()=>{request?.abort();clearInterval(timer);window.removeEventListener('plc-profile-changed',refresh)};
  },[user,hasPerm]);


  useEffect(() => {
    storageSet("pluto_nav_collapsed", navCollapsed ? "1" : "0");
  }, [navCollapsed]);

  // تبديل المظهر بضغطة واحدة (فاتح ← غامق ← حسب النظام) — يُحفظ لصاحب الحساب وحده
  const cycleTheme = useCallback(
    () => setThemeMode((m) => (m === "light" ? "dark" : m === "dark" ? "system" : "light")),
    [],
  );

  // Apply Dark/Light Industrial Control-Room Theme (per-user preference)
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
    const key = user?.username ? `pluto_theme@${user.username}` : "pluto_theme";
    storageSet(key, themeMode);
    // 2.11.0 — المظهر يتبع في كل النوافذ: شاشة غرفة التحكم لا تُترك بمظهر مختلف
    if (themeBroadcastReady.current) bus.post("theme", { mode: themeMode });
    if (user?.username) storageSet("pluto_theme", themeMode); // last used, for the login screen
  }, [dark, themeMode, user?.username]);

  // بعد أول تطبيق للمظهر نصير مؤهلين لبثّه للنوافذ الأخرى (2.11.0)
  useEffect(() => {
    const t = window.setTimeout(() => {
      themeBroadcastReady.current = true;
    }, 0);
    return () => window.clearTimeout(t);
  }, []);

  // استعادة ذوق المستخدم فور تسجيل الدخول
  useEffect(() => {
    if (!user?.username) return;
    const saved = storageGet(`pluto_theme@${user.username}`) as "light" | "dark" | "system" | null;
    if (saved && saved !== themeMode) setThemeMode(saved);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user?.username]);

  // متابعة إعداد النظام حين يختار المستخدم «حسب النظام»
  useEffect(() => {
    let mq: MediaQueryList | null = null;
    try {
      mq = window.matchMedia("(prefers-color-scheme: dark)");
    } catch {
      return;
    }
    const handler = (e: MediaQueryListEvent) => setSystemDark(e.matches);
    mq.addEventListener?.("change", handler);
    return () => mq?.removeEventListener?.("change", handler);
  }, []);

  useEffect(() => {
    const onFs = () => setIsFullscreen(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  // Real-time plant clock
  useEffect(() => {
    const id = setInterval(() => setClock(new Date().toLocaleTimeString("en-GB")), 1000);
    return () => clearInterval(id);
  }, []);

  // Unauthorized logout hook
  useEffect(() => {
    registerUnauthorizedHandler(() => {
      setAuthToken(null);
      setUser(null);
      // كل النوافذ تخرج معاً: الخروج ليس حدثاً محلياً (2.11.0)
      bus.post("auth", { user: null });
    });
  }, []);

  // 2.11.0 — اتصال واحد لكل النوافذ: هذه النافذة إمّا القائدة (تملك WebSocket
  // وPoll) أو تابعة تستقبل الحالة من القائدة عبر windowBus. لا اتصالات مكرّرة.
  const link = useScadaLink(!!user);
  useEffect(() => {
    if (link.state) setPlcState(link.state as PlcPublicState);
  }, [link.state]);
  useEffect(() => {
    setLiveStatus(link.live);
  }, [link.live]);

  // LAN entry link — «أكتب إيه في المتصفح من جهاز تاني على نفس الراوتر؟»
  useEffect(() => {
    apiGet<{
      primary_url: string | null;
      urls: Array<{ ip: string; url: string }>;
      hostname: string;
      local_url: string;
      lan_ready: boolean;
    }>("/api/system/access")
      .then((r) => setLanAccess(r))
      .catch(() => setLanAccess(null));
  }, []);

  // Restore active session on mount
  useEffect(() => {
    if (!getAuthToken()) {
      setBooting(false);
      return;
    }
    apiGet<UserProfile>("/api/auth/me")
      .then((me) => setUser(me))
      .catch(() => setAuthToken(null))
      .finally(() => setBooting(false));
  }, []);

  // هوية صاحب النشاط (المصنع) — تُدخَل من الإعدادات وتظهر في كل ترويسة وكل ورقة مطبوعة
  const [factory, setFactory] = useState<FactoryIdentity | null>(null);
  useEffect(() => {
    if (!user) return;
    apiGet<Array<{ key: string; value?: string | null }>>("/api/settings")
      .then((rows) => setFactory(factoryFromSettings(rows)))
      .catch(() => setFactory(null));
  }, [user]);

  // الصلاحيات وهوية المصنع يتغيّران من جهاز الأدمن — تصل هنا لحظياً بلا إعادة دخول
  const meSig = useRef<string>("");
  useLiveRefresh(
    () => {
      apiGet<UserProfile>("/api/auth/me")
        .then((me) => {
          const sig = `${me.id}|${me.role_code}|${me.full_name}|${me.permissions.join(",")}`;
          if (sig === meSig.current) return; // نفس الصلاحيات: لا نعيد رسم الشاشة بلا داعٍ
          meSig.current = sig;
          setUser(me);
        })
        .catch(() => {
          /* الجلسة أُغلقت من جهاز آخر — الشاشة ستُعيد التوجيه عند أول طلب */
        });
    },
    ["/api/users", "/api/roles"],
    { enabled: !!user?.permissions?.includes("user.manage") },
  );

  useLiveRefresh(
    () => {
      apiGet<Array<{ key: string; value?: string | null }>>("/api/settings")
        .then((rows) => setFactory(factoryFromSettings(rows)))
        .catch(() => setFactory(null));
    },
    ["/api/settings"],
    { enabled: !!user },
  );

  // 2.6.0 — آخر شاشة لكل مستخدم: من يتنقّل كثيراً لا يعود إلى البداية كل يوم
  useEffect(() => {
    if (user?.username && landedByRole.current) storageSet(`pluto_ws@${user.username}`, workstation);
  }, [workstation, user?.username]);

  /* ========================================================================
     2.11.0 — المسار ↔ الشاشة (المصدر الوحيد للحقيقة لنافذة واحدة)
     ========================================================================
     - التنقّل يُحدّث العنوان بـreplaceState (لا نُكدّس تاريخاً لا يعني شيئاً).
     - زر الرجوع (popstate) يعيد فتح الشاشة المطلوبة.
     - النافذة الجديدة تبدأ من مسارها، فلا تفتح على «الخط الحيّ» دائماً.
  ======================================================================== */
  const applyingRoute = useRef(false);
  useEffect(() => {
    const def = routeFor(workstation, navSub?.ws === workstation ? navSub.sub : null);
    const path = `/${def.path}`.replace(/\/+$/, "/");
    const current = window.location.pathname.replace(/\/+$/, "/") || "/";
    if (current === path) return;
    applyingRoute.current = true;
    try {
      const qs = window.location.search;
      window.history.replaceState({ path }, "", `${path}${qs}`);
    } catch {
      /* بيئة بلا history */
    }
    applyingRoute.current = false;
  }, [workstation, navSub]);

  useEffect(() => {
    const onPop = () => {
      if (applyingRoute.current) return;
      const def = routeByPath(window.location.pathname.replace(/^\/+/, ""));
      setWorkstation(def.ws);
      setNavSub(def.sub ? { ws: def.ws, sub: def.sub } : null);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  /* ---- تزامن النوافذ: التنقّل المشترك، الخروج، المظهر، التصفية، تأكيد الإنذار ---- */
  const [sharedFilter, setSharedFilter] = useState<string>(() => {
    const saved = readFilters<{ q?: string }>();
    return saved?.q || "";
  });
  useEffect(() => {
    if (!user) return;
    const offNav = bus.on<{ ws: WorkstationKey; sub?: string | null }>("nav", (data) => {
      if (!data?.ws) return;
      setWorkstation(data.ws);
      setNavSub(data.sub ? { ws: data.ws, sub: data.sub } : null);
    });
    const offAuth = bus.on<{ user: unknown }>("auth", (data) => {
      if (!data?.user) {
        setAuthToken(null);
        setUser(null);
      }
    });
    const offTheme = bus.on<{ mode: "light" | "dark" | "system" }>("theme", (data) => {
      if (data?.mode) setThemeMode(data.mode);
    });
    const offFilters = bus.on<{ q?: string }>("filters", (data) => {
      setSharedFilter(data?.q || "");
    });
    return () => {
      offNav();
      offAuth();
      offTheme();
      offFilters();
    };
  }, [user]);

  // 2.11.0 — «اتبع النافذة القائدة»: شاشة عرض على الحائط تتبع تنقّل المشغّل
  useEffect(() => {
    if (!user || !followNav) return;
    bus.post("nav", { ws: workstation, sub: navSub?.ws === workstation ? navSub.sub : null });
  }, [user, followNav, workstation, navSub]);

  // Real build version for the sidebar footer (never hardcode it: it goes stale after updates)
  useEffect(() => {
    if (!user) return;
    apiGet<{ version: string }>("/api/system/version")
      .then((v) => setServerVersion(v.version || ""))
      .catch(() => setServerVersion(""));
  }, [user]);

  // F1 - F6 Industrial Function Keys — restricted to the role's own workstations
  useEffect(() => {
    if (!user) return;
    const roleGroup = groupForRole(user.role_code);
    const owned = WORKSTATION_DEFS.filter(
      (w) => w.hotkey && w.userGroups?.length && screenInGroup(w.userGroups, roleGroup) && w.perms.some((code) => user.permissions?.includes(code))
    ).map((w) => w.hotkey as string);
    const handler = (e: KeyboardEvent) => {
      if (owned.includes(e.key)) {
        e.preventDefault();
        const target = WORKSTATION_DEFS.find((w) => w.hotkey === e.key);
        if (target) { setNavSub(null); setWorkstation(target.key); }
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [user]);

  // 2.6.0 — الهبوط الوحيد: «بيت» مجموعتك، واحترام آخر شاشة استخدمتها.
  // (قبل ذلك كان كل دور يهبط على أول شاشة في القائمة الفنية، فيفتح المحاسب على F2.)
  useEffect(() => {
    if (!user) return;
    const grp = groupForRole(user.role_code);
    const owned = WORKSTATION_DEFS.filter((w) => w.perms.some((code) => user.permissions?.includes(code)));
    const inGroup = owned.filter((w) => screenInGroup(w.userGroups, grp));
    // 2.9.2 — الشاشات القديمة لم تعد في القائمة، فلا يصح أن نهبط عليها عند فقد الصلاحية
    const live = (w: { userGroups?: UserGroup[] }) => !(Array.isArray(w.userGroups) && w.userGroups.length === 0);
    const first = inGroup[0] ?? owned.find(live) ?? owned[0];

    if (explicitRoute.current) {
      // المسار يحدّد الشاشة: لا هبوط تلقائي ولا استبدال
      landedByRole.current = true;
      return;
    }
    if (!landedByRole.current) {
      landedByRole.current = true;
      const last = storageGet(`pluto_ws@${user.username}`) as WorkstationKey | null;
      const lastDef = last ? inGroup.find((w) => w.key === last) : undefined;
      const homeDef = inGroup.find((w) => w.key === homeForGroup(grp));
      const target = lastDef ?? homeDef ?? first;
      if (target && target.key !== workstation) setWorkstation(target.key);
    } else if (
      !owned.some((w) => w.key === workstation) ||
      !live(WORKSTATION_DEFS.find((w) => w.key === workstation) ?? {})
    ) {
      // تغيّرت صلاحياتي لحظياً، أو كنت على شاشة قديمة خرجت من القائمة: أهبط على شاشة مجموعتي
      setWorkstation((inGroup[0] ?? owned.find(live) ?? owned[0])?.key ?? "F1");
    }

    if (!hasPerm("user.manage") && !hasPerm("plc.configure") && f6SubTab) {
      setF6SubTab(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user]);

  const handleLogin = async () => {
    setLgErr(null);
    setLgBusy(true);
    try {
      const res = await apiPost<{
        access_token: string;
        user: UserProfile;
      }>("/api/auth/login", {
        username: lgUser,
        password: lgPass,
      });
      setAuthToken(res.access_token);
      setUser(res.user);
      setWorkstation("F1");
    } catch (e: any) {
      setLgErr(e.message || "فشل التحقق من بيانات الدخول");
    } finally {
      setLgBusy(false);
    }
  };

  const handleLogout = () => {
    // Explicit logout ends this operator's grant; hiding or closing F1 does not.
    void apiPost('/api/auth/logout').catch(()=>{});
    setAuthToken(null);
    setUser(null);
  };

  if (booting) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#071019] text-slate-200 font-mono text-sm">
        جارٍ فتح نظام بلوتو جروب…
      </div>
    );
  }

  // ===========================================================================
  // INDUSTRIAL OPERATOR WORKSTATION LOGIN TERMINAL
  // ===========================================================================
  if (!user) {
    return (
      <div className="min-h-screen w-full flex items-center justify-center p-4 relative overflow-hidden">
        <div
          aria-hidden
          className="pointer-events-none absolute -top-40 -start-32 w-[32rem] h-[32rem] rounded-full blur-3xl opacity-60"
          style={{ background: "radial-gradient(circle, color-mix(in srgb, var(--brand) 45%, transparent), transparent 70%)" }}
        />
        <div
          aria-hidden
          className="pointer-events-none absolute -bottom-44 -end-28 w-[30rem] h-[30rem] rounded-full blur-3xl opacity-50"
          style={{ background: "radial-gradient(circle, color-mix(in srgb, var(--brand-3) 45%, transparent), transparent 70%)" }}
        />
        <div
          className="w-full max-w-4xl overflow-hidden grid md:grid-cols-[1.05fr_1fr] rounded-3xl relative"
          style={{ background: "var(--surface)", border: "1px solid var(--line)", boxShadow: "var(--shadow-lg)" }}
        >
          {/* الشريط التعريفي — هوية المصنع */}
          <div className="relative hidden md:flex flex-col justify-between gap-6 p-7 text-white brand-animated"
            style={{ background: "var(--grad-brand)", backgroundSize: "220% 220%" }}>
            <div className="space-y-3">
              {/* شعار بلوتو جروب — كبير وواضح في أعلى الشريط التعريفي */}
              <PlutoGroupLogo size="lg" />
              {/* رقم التواصل تحت الشعار مباشرة */}
              <a
                href={PLUTO_SALES_PHONE_TEL}
                className="tel-ltr w-fit text-[11px] font-mono tracking-[0.06em] text-white/90 hover:text-white"
                title="للتواصل والمبيعات — بلوتو جروب"
              >
                <Phone className="w-3 h-3" aria-hidden="true" />
                <span>{PLUTO_SALES_PHONE_DISPLAY}</span>
              </a>
              <div className="text-[11px] font-mono tracking-wide text-white/85">FEED MILL · SCADA · MES · COSTING</div>
            </div>

            <div className="space-y-3">
              <div className="text-2xl font-extrabold leading-snug">
                محطة تحكم مصنع الأعلاف
                <span className="block text-sm font-bold opacity-85 mt-1">
                  إنتاج · مخازن · تصنيع لدى الغير · محاسبة — في نظام واحد
                </span>
              </div>
              <ul className="space-y-2 text-[12px] leading-relaxed">
                {[
                  "كل أمر تشغيل يوضح: للمصنع أم تصنيع لدى الغير — قبل صرف أي خامة.",
                  "رصيد كل عميل تصنيع محسوب بالكيلو والجنيه لحظة بلحظة.",
"ملف عميل واحد يجمع توريداته واستهلاكه وفواتيره ومدفوعاته.",
                ].map((line) => (
                  <li
                    key={line}
                    className="flex items-start gap-2 rounded-xl px-2.5 py-2"
                    style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.22)" }}
                  >
                    <span className="mt-1.5 w-1.5 h-1.5 rounded-full shrink-0" style={{ background: "var(--accent)" }} />
                    <span className="text-white/95">{line}</span>
                  </li>
                ))}
              </ul>
            </div>

            <div className="flex items-center justify-between text-[10.5px] font-mono opacity-75">
              <span>KINCO K606-24DR · MODBUS TCP</span>
              <span>LINE-01 CONTROL ROOM</span>
            </div>
          </div>

          {/* نموذج الدخول */}
          <div className="p-6 sm:p-7 flex flex-col gap-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                {/* الشعار أيضاً في عمود النموذج — الشريط الجانبي مخفي على الموبايل */}
                <div className="mb-2 md:hidden">
                  <PlutoGroupLogo />
                </div>
                <div className="text-[10px] font-mono" style={{ color: "var(--text-muted)" }}>
                  PLUTO GROUP SCADA SYSTEM
                </div>
                <div className="text-lg font-extrabold" style={{ color: "var(--text)" }}>
                  تسجيل الدخول
                </div>
                <div className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                  استخدم حسابك المعتمد لفتح الشاشات المسموح بها فقط
                </div>
              </div>
              <button
                type="button"
                onClick={() => cycleTheme()}
                className="ui-chip shrink-0"
                title="تبديل مظهر الواجهة (فاتح / غامق / حسب النظام)"
              >
                {themeMode === "light" ? (
                  <Sun className="w-3.5 h-3.5" />
                ) : themeMode === "dark" ? (
                  <Moon className="w-3.5 h-3.5" />
                ) : (
                  <Monitor className="w-3.5 h-3.5" />
                )}
                <span>{themeMode === "light" ? "فاتح" : themeMode === "dark" ? "غامق" : "تلقائي"}</span>
              </button>
            </div>

            <div className="space-y-3">
              <label className="block">
                <span className="ui-label">اسم المستخدم</span>
                <input
                  dir="ltr"
                  value={lgUser}
                  onChange={(e) => setLgUser(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && handleLogin()}
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                  placeholder="operator"
                  className="ui-field w-full font-mono text-sm h-10"
                />
              </label>

              <label className="block">
                <span className="ui-label">كلمة المرور</span>
                <div className="relative" dir="ltr">
                  <input
                    type={showPass ? "text" : "password"}
                    value={lgPass}
                    onChange={(e) => setLgPass(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && handleLogin()}
                    autoCapitalize="off"
                    autoCorrect="off"
                    spellCheck={false}
                    placeholder="••••••••"
                    className="ui-field w-full font-mono text-sm h-10 pe-10"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPass(!showPass)}
                    className="absolute inset-y-0 end-0 px-3"
                    style={{ color: "var(--text-muted)" }}
                    title={showPass ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"}
                  >
                    {showPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </label>

              {lgErr && (
                <div className="ui-chip ui-chip-err w-full justify-center py-2 text-[11.5px] font-bold">{lgErr}</div>
              )}

              <button
                type="button"
                disabled={lgBusy}
                onClick={handleLogin}
                className="hmi-btn hmi-btn-lg hmi-btn-amber w-full text-sm"
              >
                {lgBusy ? "جارٍ التحقق وفتح المحطة…" : "دخول محطة التحكم"}
              </button>

              {/* إرشاد دخول مختصر */}
              <div className="text-[10.5px] leading-5 text-center" style={{ color: "var(--text-muted)" }}>
                نسيت كلمة المرور؟ لا يمكن عرضها — اطلب من مدير النظام تحديث بيانات الدخول من شاشة «إدارة النظام ← المستخدمون والصلاحيات».
                وإذا تكرّر الخطأ ٥ مرات يُقفل الحساب ١٥ دقيقة، ويفتحه المدير من شاشة «إدارة النظام ← المستخدمون والصلاحيات».
              </div>
            </div>

            <div className="mt-auto pt-2 text-[10.5px] leading-relaxed" style={{ color: "var(--text-muted)" }}>
              المظهر يُحفظ لكل مستخدم على حدة: ما تختاره هنا لا يغيّر شاشة زميلك.
            </div>

            {lanAccess && lanAccess.lan_ready && lanAccess.primary_url && (
              <div
                className="rounded-xl px-3 py-2 text-[11px] leading-relaxed"
                style={{
                  background: "color-mix(in srgb, var(--accent) 12%, transparent)",
                  border: "1px dashed color-mix(in srgb, var(--accent) 55%, var(--line))",
                }}
              >
                <div className="font-bold mb-0.5" style={{ color: "var(--accent-text)" }}>
                  الدخول من أجهزة الشركة على نفس الراوتر
                </div>
                <div className="flex items-center gap-2">
                  <code dir="ltr" className="font-mono text-[11.5px] select-all" style={{ color: "var(--text)" }}>
                    {lanAccess.primary_url}
                  </code>
                  <button
                    type="button"
                    onClick={() => {
                      try {
                        navigator.clipboard.writeText(lanAccess.primary_url || "");
                      } catch {
                        /* older browsers: the link is selectable anyway */
                      }
                    }}
                    className="ui-chip shrink-0"
                    title="نسخ الرابط"
                  >
                    نسخ
                  </button>
                </div>
                {lanAccess.hostname && (
                  <div className="text-[10px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                    جهاز التشغيل: {lanAccess.hostname} · افتح نفس الرابط من أي متصفح على الشبكة
                  </div>
                )}
              </div>
            )}

            <div
              className="flex items-center justify-between text-[10px] font-mono pt-2"
              style={{ borderTop: "1px solid var(--line)", color: "var(--text-muted)" }}
            >
              <span>KINCO K606-24DR · MODBUS TCP</span>
              <span dir="ltr" title="للتواصل والمبيعات">{PLUTO_CREDIT_LINE}</span>
            </div>
          </div>
        </div>
      </div>
    );
  }

  // ===========================================================================
  // AUTHENTICATED INDUSTRIAL CONTROL-ROOM WORKSTATION SHELL
  // ===========================================================================
  const dq = plcState.data_quality;
  const vals = plcState.values || {};
  const unackedCount = (plcState.active_alarms || []).filter((a) => !a.acknowledged).length;

  // كل ما تملكه صلاحياته (الخادم سيفرضها على أي حال). العرض يُوحِّد العنوان
  // حتى لا يظهر نفس البيان مرتين إذا أضيف تعريف مكرر بالخطأ في المستقبل.
  const uniqueByTitle = <T extends { title: string }>(items: T[]) =>
    Array.from(new Map(items.map((item) => [item.title, item])).values());
  const permittedAll = uniqueByTitle(WORKSTATION_DEFS.filter((w) => w.perms.some((code) => user.permissions?.includes(code))));
  const userGroup: UserGroup = groupForRole(user.role_code);
  // لا يوجد وضع «اعرض كأني» داخل التشغيل: كل مستخدم يرى مجموعة دوره فقط.
  const permittedWorkstations = permittedAll.filter((w) => screenInGroup(w.userGroups, userGroup));
  // 2.9.2 — الشاشات القديمة (دُمجت في الدفتر/المصنع/الإدارة) خرجت من القائمة نهائياً:
  // لا قسم «قديمة»، لا لمدير النظام ولا لغيره. تبقى في الكود للمسارات الداخلية فقط.
  const activeWorkstation = permittedWorkstations.find((w) => w.key === workstation) || permittedWorkstations[0];
  const activeGroup = activeWorkstation?.group || "";
  const activeSubTitle =
    navSub?.ws === workstation ? activeWorkstation?.subItems?.find((s) => s.subTab === navSub.sub)?.title : undefined;
  const activeGroupChildren = permittedWorkstations.filter((w) => w.group === activeGroup);
  const permittedGroups = WORKSTATION_GROUPS.filter((g) =>
    permittedWorkstations.some((w) => w.group === g.key)
  );

  /**
   * 2.11.0 — أوضاع العرض الثلاثة:
   *   • full   : التطبيق الكامل (شريط جانبي + ترويسة + فوتر)
   *   • kiosk  : شاشة ثانوية نظيفة — لا شريط جانبي، شريط حالة مصغّر، بلا فوتر
   *   • embed  : نافذة تابعة تستقبل حالة PLC من النافذة القائدة (نفس مظهر kiosk)
   */
  const kiosk = windowMode.kiosk || !!windowMode.embed;

  return (
    <div
      className={`min-h-screen flex flex-col ${kiosk ? "pluto-kiosk-mode" : ""}`}
      style={{ background: "transparent", color: "var(--text)" }}
    >
      {/* ترويسة الطباعة فقط — هوية صاحب النشاط في أعلى كل ورقة تُطبع من أي شاشة */}
      <div className="print-letterhead" dir="rtl">
        <div className="pl-identity">
          <div className="pl-name">{factory?.name_ar || "المصنع"}</div>
          {factory?.name_en ? <div className="pl-en">{factory.name_en}</div> : null}
          <div className="pl-meta">
            {[factory?.address, factory?.phone, factory?.tax_id ? `الرقم الضريبي: ${factory.tax_id}` : ""]
              .filter(Boolean)
              .join(" · ")}
          </div>
        </div>
        <div className="pl-line">{factory?.line_code || ""}</div>
      </div>

      {/* 2.11.0 — الشريط المصغّر لشاشة غرفة التحكم الجانبية: اتصال · إنذارات · وقت */}
      {kiosk && (
        <header className="kiosk-bar" dir="rtl">
          <span className="kiosk-title">
            {activeWorkstation?.title || "محطة العمل"}
            {activeSubTitle ? ` · ${activeSubTitle}` : ""}
          </span>
          <span className="kiosk-spacer" />
          <span
            className={`kiosk-chip ${
              dq === "LIVE" ? "is-ok" : dq === "STALE" || dq === "CACHED" ? "is-warn" : "is-bad"
            }`}
            title={`جودة البيانات: ${dq}${link.leader ? " · هذه النافذة هي التي تحمل الاتصال" : " · النافذة تابعة"}`}
          >
            <Radio className="w-3 h-3" />
            {dq === "LIVE" ? "متصل" : dq === "STALE" || dq === "CACHED" ? "بيانات مؤقتة" : "غير متصل"}
          </span>
          <span className={`kiosk-chip ${liveStatus === "live" ? "is-ok" : liveStatus === "paused" ? "is-bad" : "is-warn"}`}>
            {liveStatus === "live" ? "لحظي" : liveStatus === "paused" ? "متوقف" : "ربط…"}
          </span>
          {unackedCount > 0 && (
            <button
              className="kiosk-chip is-bad anim-fault-blink"
              onClick={() => {
                setWorkstation("F5");
                setNavSub({ ws: "F5", sub: "alarms" });
              }}
              title="إنذارات لم تُقرّ — اضغط للانتقال إلى شاشة الإنذارات"
            >
              <AlertOctagon className="w-3 h-3" /> {unackedCount} غير مُقرّ
            </button>
          )}
          <span className="kiosk-chip kiosk-clock">{clock}</span>
          <button
            className="kiosk-chip"
            onClick={() => window.close()}
            title="إغلاق هذه النافذة (النافذة الرئيسية تبقى تعمل)"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </header>
      )}

      {/* 1. PERSISTENT CONTROL-ROOM TOP TELEMETRY BAR */}
      <header
        className={`app-header brand-animated text-white px-3.5 py-2 flex flex-wrap items-center justify-between gap-2 ${
          kiosk ? "hidden" : ""
        }`}
      >
        <div className="flex items-center gap-3">
          <button
            className="lg:hidden p-1.5 rounded-xl text-white/90"
            style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.24)" }}
            onClick={() => setNavOpen((v) => !v)}
            title="إظهار / إخفاء قائمة الشاشات"
            aria-label="القائمة"
          >
            <Menu className="w-4 h-4" />
          </button>
          <div className="flex items-center gap-2">
            {/* 2.10.17 — أُزيلت هنا صورة الترس/السنبلة (pluto-logo.png) نهائياً:
                لم يُعد لها وجود في أي شاشة ولا في أي ورقة، ولا بديل لها بالصورة. */}
            <div>
              <div className="text-xs font-extrabold tracking-wide leading-tight">نظام بلوتو جروب لإدارة المصانع</div>
              <div className="text-[10px] font-mono text-amber-300 leading-tight">{userGroup === "ACC" ? "PLUTO GROUP · الحسابات" : userGroup === "STOCK" ? "PLUTO GROUP · المخازن" : "PLUTO GROUP · نظام المصنع"}</div>
            </div>
            {/* هوية صاحب النشاط — تظهر في ترويسة كل شاشة، ومصدرها إعدادات النظام */}
            {factory && (
              <div className="hidden xl:flex items-center gap-1.5 min-w-0 max-w-[300px] ps-2 ms-1 border-s border-white/25 text-[11px] font-extrabold text-white/95">
                <Factory className="w-3.5 h-3.5 text-amber-300 shrink-0" aria-hidden="true" />
                <span className="truncate" title={`${factory.name_ar}${factory.name_en ? ` — ${factory.name_en}` : ""}`}>
                  {factory.name_ar}
                </span>
                {endpoint && (
                  <span className="font-mono text-[9.5px] text-white/60 shrink-0">· <bdi dir="ltr">{factory.line_code?.split(' (')[0] || 'LINE-1'} ({endpoint.siemens?'Siemens S7-1200':'Kinco K606'})</bdi></span>
                )}
              </div>
            )}
          </div>

          {endpoint?.siemens && <span className="rounded border border-cyan-600 px-2 py-1 font-mono text-xs" dir="ltr">S7 · {endpoint.ip}:{endpoint.port}</span>}
          {workstation !== "F1" && endpoint && !endpoint.siemens && (hasPerm("scada.view") || hasPerm("plc.configure")) && <div className="hidden md:flex items-center gap-2 text-[11px] font-mono">
            {/* PLC Link Quality Module */}
            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded border font-bold ${
                dq === "LIVE"
                  ? "bg-emerald-500/20 border-emerald-400 text-emerald-300"
                  : dq === "STALE" || dq === "CACHED"
                  ? "bg-amber-500/20 border-amber-400 text-amber-300"
                  : "bg-red-500/25 border-red-400 text-red-200"
              }`}
            >
              <Radio className="w-3.5 h-3.5" />
              {dq === "LIVE" ? "PLC متصل" : dq === "STALE" || dq === "CACHED" ? "PLC بيانات مؤقتة" : "PLC غير متصل"}
            </span>

            {/* Endpoint + RTT */}
            <span className="px-2.5 py-1 rounded-full text-white/90" style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.24)" }}>
              اتصال PLC · {endpoint.ip}:{endpoint.port} · زمن الاستجابة {dq === "LIVE" ? `${plcState.plc?.latency_ms || 0}ms` : "—"}
            </span>

            {/* Authority Keyswitch */}
            <span
              className={`px-2.5 py-1 rounded border font-bold ${
                plcState.operating_mode === "CONTROL_ENABLED"
                  ? "bg-emerald-500/20 border-emerald-400 text-emerald-300"
                  : "bg-sky-500/20 border-sky-400 text-sky-200"
              }`}
              title={
                plcState.mode_reason_ar ||
                "الوضع يتبع حالة الاتصال تلقائياً: متصل = تحكم كامل، منقطع = مراقبة فقط"
              }
            >
              <Shield className="w-3 h-3 inline mr-1" />
              {plcState.operating_mode === "CONTROL_ENABLED" ? "تحكم مسموح ●" : "مراقبة فقط ○"}
            </span>

            {/* Cycle State */}
            <span className="px-2.5 py-1 rounded-full text-white/90" style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.24)" }}>
              {dq === "LIVE"
                ? `${vals.AUTO_MODE ? "تلقائي" : "يدوي"} · ${vals.SYS_RUN ? "يعمل" : "متوقف"} · باتش ${
                    vals.DONE_BCH_CNT || vals.BATCH_COUNT || 0
                  }/${vals.REQ_BATCH_SP || 0}`
                : "في الانتظار"}
            </span>
          </div>}
        </div>

        {/* Right Controls: Alarm Horn, Clock, Theme, Operator, Logout */}
        <div className="flex items-center gap-2 text-xs">
          {plcState.active_alarms.length > 0 && permittedWorkstations.some((w) => w.key === "F5") && (
            <button
              onClick={() => setWorkstation("F5")}
              className="hmi-btn hmi-btn-stop py-1 px-2.5 anim-fault-blink font-mono"
            >
              <AlertOctagon className="w-3.5 h-3.5" /> ALARMS ({plcState.active_alarms.length}
              {unackedCount > 0 ? ` / ${unackedCount} UNACK` : ""})
            </button>
          )}

          {(hasPerm("scada.view") || hasPerm("alarm.view")) && <button
            onClick={() => setHornMuted(!hornMuted)}
            className="p-1.5 rounded-xl text-white/90 transition-colors" style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.24)" }}
            title="كتم / تفعيل جرس الإنذار"
          >
            {hornMuted ? <VolumeX className="w-4 h-4 text-amber-400" /> : <Volume2 className="w-4 h-4" />}
          </button>}

          <span className="hidden lg:inline-flex items-center px-2.5 py-1 rounded bg-[#011B2B] border border-sky-800 text-sky-200 font-bold" title="الدور الفعلي — لا يمكن تبديله من الواجهة">
            الدور: {groupTitle(userGroup)}
          </span>

          <button
            onClick={toggleFullscreen}
            className="p-1.5 rounded-xl text-white/90 transition-colors" style={{ background: "rgba(255,255,255,0.14)", border: "1px solid rgba(255,255,255,0.24)" }}
            title={isFullscreen ? "خروج من وضع ملء الشاشة (Esc)" : "وضع ملء الشاشة لغرفة التحكم (Fullscreen)"}
          >
            {isFullscreen ? <Minimize className="w-4 h-4 text-amber-300" /> : <Maximize className="w-4 h-4" />}
          </button>

          <span
            className={`live-pulse ${liveStatus === "live" ? "is-live" : liveStatus === "paused" ? "is-paused" : "is-wait"}`}
            title={
              liveStatus === "live"
                ? "التحديث اللحظي متصل — أي عملية من أي جهاز تظهر هنا في نفس اللحظة"
                : liveStatus === "paused"
                  ? "التحديث اللحظي متوقف — أعد تسجيل الدخول إن طال"
                  : "جارٍ إعادة الاتصال بالتحديث اللحظي…"
            }
            aria-live="polite"
          >
            <span className="live-dot" />
            <span className="hidden sm:inline">
              {liveStatus === "live" ? "لحظي" : liveStatus === "paused" ? "متوقف" : "ربط…"}
            </span>
          </span>

          <span className="hidden sm:inline-block px-2.5 py-1 rounded bg-[#011B2B] border border-sky-800 font-mono text-sky-200">
            {clock}
          </span>

          <span
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-[#011B2B] border border-sky-800 font-bold text-amber-300"
            title={user.username}
          >
            <span className="hidden md:inline">{user.full_name}</span>
          </span>

          <button
            onClick={handleLogout}
            className="hmi-btn hmi-btn-stop py-1 px-2.5"
            title="تسجيل الخروج"
          >
            <LogOut className="w-3.5 h-3.5" /> خروج
          </button>
        </div>
      </header>

      <div className="app-body">
        {/* ================= شريط الشاشات الجانبي (احترافي، قابل للطي) ================= */}
        {!kiosk && navOpen && <div className="app-scrim lg:hidden" onClick={() => setNavOpen(false)} />}
        <aside
          className={`app-sidebar ${navCollapsed ? "is-collapsed" : ""} ${navOpen ? "is-open" : ""} ${kiosk ? "hidden" : ""}`}
          aria-label="شاشات النظام"
        >
          <div className="sidebar-head">
            {!navCollapsed && (
              <span className="sidebar-title" title="تظهر لك شاشات مجموعتك وصلاحيات عملياتها فقط">
                شاشات {groupTitle(userGroup)}
              </span>
            )}
            <button
              className="sidebar-collapse"
              onClick={() => setNavCollapsed((v) => !v)}
              title={navCollapsed ? "توسيع القائمة" : "طي القائمة إلى أيقونات"}
              aria-label="طي القائمة"
            >
              {navCollapsed ? <ChevronsLeft className="w-4 h-4" /> : <ChevronsRight className="w-4 h-4" />}
            </button>
          </div>

          <div className="sidebar-scroll">
            {permittedGroups.map((g) => {
              const Icon = g.icon;
              const children = permittedWorkstations.filter((w) => w.group === g.key);
              const groupActive = activeGroup === g.key;
              return (
                <div key={g.key} className="side-group">
                  <button
                    type="button"
                    onClick={() => children[0] && setWorkstation(children[0].key)}
                    className={`side-group-head ${groupActive ? "is-active" : ""}`}
                    title={`${g.title} — ${children.map((c) => c.title).join(" · ")}`}
                    aria-expanded={groupActive}
                  >
                    <Icon className="w-4 h-4 shrink-0" />
                    {!navCollapsed && <span>{g.title}</span>}
                  </button>
                  <div className="side-items">
                    {children.map((ws) => {
                      const WsIcon = ws.icon;
                      const active = workstation === ws.key;
                      const subs = uniqueByTitle((ws.subItems || []).filter((si) => !si.perm || hasPerm(si.perm)));
                      const hasSubs = subs.length > 0;
                      const expanded = !!navExpanded[ws.key];
                      const openSub = (subTab?: string, target?: WorkstationKey) => {
                        // زر فرعي يمكن أن يقود إلى شاشة أخرى (مثل «العملاء والموردون» من المخزن)
                        setWorkstation(target || ws.key);
                        setNavOpen(false);
                        setNavExpanded((m) => ({ ...m, [ws.key]: true }));
                        if (target) setNavSub(null);
                        else if (subTab) setNavSub({ ws: ws.key, sub: subTab });
                        else setNavSub(null);
                      };
                      return (
                        <div key={ws.key}>
                          <button
                            onClick={() => {
                              // الضغط على زر له أزرار فرعية يوسّعها/يطويها وهو مفتوح،
                              // وإلا يفتحه على أول تبويب فرعي.
                              if (hasSubs && active) {
                                setNavExpanded((m) => ({ ...m, [ws.key]: !m[ws.key] }));
                                return;
                              }
                              openSub(subs[0]?.subTab);
                            }}
                            className={`side-item ${active ? "is-active" : ""}`}
                            aria-current={active ? "page" : undefined}
                            aria-expanded={hasSubs ? expanded : undefined}
                            title={ws.hotkey ? `${ws.title}  (${ws.hotkey})` : ws.title}
                          >
                            <WsIcon className="w-4 h-4 shrink-0" />
                            {!navCollapsed && (
                              <>
                                <span className="side-item-label">{ws.title}</span>
                                {ws.hotkey && <kbd className="side-kbd">{ws.hotkey}</kbd>}
                                {hasSubs && (
                                  <span
                                    className="shrink-0 text-[9px] opacity-70 transition-transform"
                                    style={{ transform: expanded ? "rotate(90deg)" : "none" }}
                                    aria-hidden
                                  >
                                    ▶
                                  </span>
                                )}
                              </>
                            )}
                          </button>
                          {/* 2.11.0 — فتح هذه الشاشة في نافذة مستقلة من الشريط الجانبي */}
                          {!navCollapsed && (
                            <button
                              type="button"
                              className="side-popout"
                              title={`فتح «${ws.title}» في نافذة مستقلة على شاشة أخرى`}
                              aria-label={`فتح ${ws.title} في نافذة مستقلة`}
                              onClick={(e) => {
                                e.stopPropagation();
                                const def = routeFor(ws.key, ws.subItems?.[0]?.subTab);
                                openWindow(def.path, { kiosk: true });
                              }}
                            >
                              <PictureInPicture2 className="w-3 h-3" />
                            </button>
                          )}
                          {hasSubs && expanded && !navCollapsed && (
                            <div className="side-subitems">
                              {subs.map((si) => {
                                const subActive =
                                  active && (si.subTab ? navSub?.ws === ws.key && navSub.sub === si.subTab : false);
                                return (
                                  <button
                                    key={si.key}
                                    onClick={() => openSub(si.subTab, si.target)}
                                    className={`side-subitem ${subActive ? "is-active" : ""}`}
                                    title={si.hint || si.title}
                                    aria-label={si.hint || si.title}
                                  >
                                    <span className="side-subitem-label">{si.title}</span>
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}

          </div>

          <div className="sidebar-foot">
            <div className={`side-theme ${navCollapsed ? "flex-col" : ""}`} role="group" aria-label="وضع العرض">
              {([
                { m: "light", icon: Sun, label: "فاتح" },
                { m: "dark", icon: Moon, label: "غامق" },
                { m: "system", icon: Monitor, label: "حسب النظام" },
              ] as const).map(({ m, icon: Icon, label }) => (
                <button
                  key={m}
                  onClick={() => setThemeMode(m)}
                  aria-pressed={themeMode === m}
                  className={`side-theme-btn ${themeMode === m ? "is-active" : ""}`}
                  title={label}
                >
                  <Icon className="w-3.5 h-3.5" />
                </button>
              ))}
            </div>
            {!navCollapsed && (
              <>
                <div className="side-version" title="نسخة النظام المثبَّتة حالياً">
                  بلوتو جروب{serverVersion ? ` · v${serverVersion}` : ""}
                </div>
                <a
                  href={PLUTO_SALES_PHONE_TEL}
                  className="side-credit"
                  title="للتواصل والمبيعات — بلوتو جروب"
                >
                  <span className="side-credit-line">{PLUTO_CREDIT_LINE}</span>
                  <span className="tel-ltr">
                    <Phone className="w-2.5 h-2.5" aria-hidden="true" />
                    <span>{PLUTO_SALES_PHONE_DISPLAY}</span>
                  </span>
                </a>
              </>
            )}
            {!navCollapsed && lanAccess?.primary_url && (
              <div
                className="side-version"
                dir="ltr"
                title={`رابط الدخول من أجهزة الشركة على نفس الراوتر: ${lanAccess.primary_url}`}
                style={{ cursor: "copy", opacity: 0.85 }}
                onClick={() => {
                  try {
                    navigator.clipboard.writeText(lanAccess.primary_url || "");
                  } catch {
                    /* الخيار: تحديد النص يدوياً */
                  }
                }}
              >
                {lanAccess.primary_url.replace("http://", "")}
              </div>
            )}
          </div>
        </aside>

      {/* 3. ACTIVE WORKSTATION VIEWPORT */}
        <main className="app-main">
        <div className="page-head mb-2.5">
          <div className="flex items-center gap-2.5">
            <span
              className="inline-flex items-center justify-center w-10 h-10 rounded-2xl"
              style={{ background: "var(--grad-brand-soft)", border: "1px solid color-mix(in srgb, var(--brand) 28%, var(--line))", color: "var(--brand)" }}
            >
              {activeWorkstation ? <activeWorkstation.icon className="w-5 h-5" /> : null}
            </span>
            <div>
              <div className="page-title">{activeWorkstation?.title || "محطة العمل"}</div>
              <div className="page-sub">
                {WORKSTATION_GROUPS.find((g) => g.key === activeGroup)?.title || "—"}
                {activeSubTitle ? ` · ${activeSubTitle}` : ""}
                {activeWorkstation?.hotkey ? ` · ${activeWorkstation.hotkey}` : ""}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {(hasPerm("scada.view") || hasPerm("plc.configure")) && <span className="ui-chip ui-chip-info min-w-[128px] justify-center whitespace-nowrap transition-colors duration-300">
              <span className="w-1.5 h-1.5 rounded-full transition-colors duration-300" style={{ background: endpoint?.siemens && workstation==='F1' && displayS7Quality!=='LIVE'?'#fbbf24':'var(--ok)' }} />
              {endpoint?.siemens ? (workstation==='F1' ? ({LIVE:'S7 متصل',STALE:'S7 · انتظار تحديث',PARTIAL:'S7 · قراءة ناقصة',DISCONNECTED:'S7 · لا توجد قراءة'}[displayS7Quality]) : 'Siemens S7') : plcState.data_quality === "LIVE" ? "الخط متصل" : plcState.data_quality}
            </span>}
            <span className="ui-chip" title={link.leader ? "هذه النافذة تحمل الاتصال" : "نافذة تابعة — تستقبل الحالة من النافذة القائدة"}>
              {link.leader ? "Q" : "T"} · {link.peers + 1}
            </span>
            <span className="ui-chip">{clock}</span>
            {/* 2.11.0 — فتح الشاشة الحالية في نافذة مستقلة على شاشة أخرى */}
            <button
              className="hmi-btn hmi-btn-neutral py-1 px-2"
              title="فتح هذه الشاشة في نافذة مستقلة (Kanban على شاشة ثانية) — تبقى متزامنة مع هذه النافذة"
              onClick={() => {
                const def = routeFor(workstation, navSub?.ws === workstation ? navSub.sub : null);
                openWindow(def.path, { kiosk: true });
              }}
            >
              <PictureInPicture2 className="w-3.5 h-3.5" /> نافذة مستقلة
            </button>
            <button
              className="hmi-btn hmi-btn-neutral py-1 px-2"
              title="تخطيط غرف التحكم: اختر مجموعة الشاشات ووزّعها على الشاشات المتصلة"
              onClick={() => setScreenPanel(true)}
            >
              <MonitorUp className="w-3.5 h-3.5" /> تخطيط الشاشات
            </button>
          </div>
        </div>
        {workstation === "F1" && (
          <LiveLine factory={factory} manage={hasPerm("workorder.manage")} dispatch={hasPerm("workorder.view") && (hasPerm("workorder.dispatch") || hasPerm("workorder.manage"))} onLink={setS7Quality} control={hasPerm("scada.control")} configureTanks={hasPerm("plc.configure") || hasPerm("scada.control")} canToggleTags={hasPerm("plc.configure")} notify={notify} endpoint={endpoint}
            setup={hasPerm("plc.configure") ? () => {setF6SubTab("plc_net"); setWorkstation("F6")} : undefined}
          />
        )}
        {workstation === "F2" && (
          <ProductionMesView
            mode="F2_PRODUCTION" siemens={endpoint?.siemens}
            forcedSubTab={navSub?.ws === "F2" ? navSub.sub : undefined}
            hasPerm={hasPerm}
            notify={notify}
            confirmCmd={confirmCmd}
          />
        )}
        {workstation === "F3" && (
          <ProductionMesView
            mode="F3_RECIPES"
            forcedSubTab={navSub?.ws === "F3" ? navSub.sub : undefined}
            hasPerm={hasPerm}
            notify={notify}
            confirmCmd={confirmCmd}
          />
        )}
        {workstation === "F4" && <DeliveriesHubView hasPerm={hasPerm} notify={notify} />}
        {workstation === "F5" && (
          <EngineeringAdminView
            mode="F5_ALARMS_REPORTS"
            forcedSubTab={navSub?.ws === "F5" ? navSub.sub : undefined}
            currentUserId={user.id}
            currentUserRole={user.role_code}
            onLogout={handleLogout}
            hasPerm={hasPerm}
            notify={notify}
            confirmCmd={confirmCmd}
          />
        )}
        {workstation === "S7" && (
          <PartiesHubView
            hasPerm={hasPerm}
            openStatement={setStatementParty}
            initialView={navSub?.ws === "S7" && navSub.sub === "withdrawals" ? "withdrawals" : "directory"}
          />
        )}
        {statementParty !== null && (
          <div
            className="fixed inset-0 z-[75] flex items-start justify-center bg-black/60 p-2 sm:p-4 overflow-y-auto"
            onClick={() => setStatementParty(null)}
          >
            <div className="w-full max-w-5xl my-2 sm:my-6" onClick={(e) => e.stopPropagation()}>
              <StatementBuilder
                kind={statementParty.kind}
                partyId={statementParty.id}
                partyName={statementParty.name}
                notify={notify}
                onClose={() => setStatementParty(null)}
              />
            </div>
          </div>
        )}
        {workstation === "F8" && (
          <AssetsTreasuryView
            hasPerm={hasPerm}
            notify={notify}
            confirmCmd={confirmCmd}
            forcedSubTab={navSub?.ws === "F8" ? navSub.sub : undefined}
          />
        )}
        {workstation === "F7" && <PurchasesHubView openStatement={setStatementParty} hasPerm={hasPerm} notify={notify} receive={values => {setReceiptPreset(values); setWorkstation("S14")}} />}
        {workstation === "S1" && (
          <InvoicesView
            notify={notify}
            hasPerm={hasPerm}
            onOpenParty={(id) => setStatementParty({id, kind:"customer"})}
          />
        )}
        {workstation === "S2" && (
          <PlanningLotsView mode="mrp" hasPerm={hasPerm} notify={notify} confirmCmd={confirmCmd} />
        )}
        {workstation === "S4" && (
          <OeeDowntimeView hasPerm={hasPerm} notify={notify} confirmCmd={confirmCmd} />
        )}
        {workstation === "S13" && <ProductsHubView hasPerm={hasPerm} notify={notify} />}
        {workstation === "S14" && (
          <MaterialsHubView
            hasPerm={hasPerm}
            initialCreate={receiptPreset}
            initialView={navSub?.ws === "S14" && navSub.sub === "ledger" ? "ledger" : "catalog"}
          />
        )}
        {workstation === "S15" && <SparesHubView hasPerm={hasPerm} />}
        {workstation === "S16" && <MaintenanceHubView hasPerm={hasPerm} />}
        {workstation === "S11" && (
          <TodayView
            notify={notify}
            hasPerm={hasPerm}
            plcState={plcState}
            userName={user.full_name}
            roleCode={user.role_code}
            groupTitle={groupTitle(userGroup)}
            goto={(key, sub) => {
              if (!permittedWorkstations.some((w) => w.key === key)) return;
              setWorkstation(key);
              setNavSub(sub ? { ws: key, sub } : null);
              setNavOpen(false);
            }}
            openStatement={setStatementParty}
          />
        )}
        {workstation === "S9" && <AccountingReportsView hasPerm={hasPerm} notify={notify} />}
        {workstation === "S5" && <RecordsAdminView notify={notify} confirmCmd={confirmCmd} hasPerm={hasPerm} />}
        {workstation === "S6" && <ExpensesView notify={notify} confirmCmd={confirmCmd} hasPerm={hasPerm} />}
        {workstation === "F6" && (
          <EngineeringAdminView
            mode="F6_PLC_ADMIN"
            forcedSubTab={navSub?.ws === "F6" ? navSub.sub : f6SubTab}
            onClearForcedSubTab={() => setF6SubTab(null)}
            currentUserId={user.id}
            currentUserRole={user.role_code}
            onLogout={handleLogout}
            hasPerm={hasPerm}
            notify={notify}
            confirmCmd={confirmCmd}
          />
        )}
        </main>
      </div>

      {/* 4. سطر التطوير — يظهر أسفل كل شاشة ويُطبع في فوتر كل ورقة (يُخفى في الكيوسك) */}
      <footer className={`app-credit ${kiosk ? "hidden" : ""}`}>
        <img
          className="app-credit-mark"
          src={PLUTO_GROUP_MARK_URL}
          alt="Pluto Group"
          aria-hidden="true"
        />
        <span className="app-credit-line">{PLUTO_CREDIT_LINE}</span>
        <a href={PLUTO_SALES_PHONE_TEL} className="app-credit-tel tel-ltr" title="اتصال">
          <Phone className="w-3 h-3" aria-hidden="true" />
          <span>{PLUTO_SALES_PHONE_DISPLAY}</span>
        </a>
      </footer>

      {/* 2.11.0 — تخطيط غرف التحكم */}
      {screenPanel && (
        <MultiScreenPanel
          userName={user?.username}
          notify={notify}
          onClose={() => setScreenPanel(false)}
        />
      )}

      {/* Critical Command Confirmation Modal */}
      {confirmModal && (
        <div
          className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
          onClick={() => setConfirmModal(null)}
        >
          <div
            className="scada-panel w-full max-w-md border-t-4 border-t-amber-400 p-4 space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="font-extrabold text-sm text-amber-400">
              تأكيد أمر تحكم صناعي — {confirmModal.title}
            </div>
            <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">{confirmModal.desc}</p>
            <div className="flex justify-end gap-2">
              <button onClick={() => setConfirmModal(null)} className="hmi-btn hmi-btn-neutral">
                إلغاء
              </button>
              <button
                onClick={async () => {
                  const fn = confirmModal.fn;
                  setConfirmModal(null);
                  try {
                    await fn();
                  } catch (e: any) {
                    notify(e.message, "error");
                  }
                }}
                className="hmi-btn hmi-btn-amber"
              >
                تأكيد التنفيذ
              </button>
            </div>
          </div>
        </div>
      )}

      {/* In-app report / ticket viewer (replaces external browser popups) */}
      <InAppDocumentHost />

      {/* Toast Stack */}
      <div className="fixed bottom-4 left-4 z-50 space-y-2">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={`px-4 py-2.5 rounded shadow-lg border-r-4 text-xs font-bold text-white max-w-sm ${
              t.kind === "error"
                ? "bg-red-900 border-r-red-400"
                : t.kind === "success"
                ? "bg-emerald-900 border-r-emerald-400"
                : "bg-[#032E47] border-r-amber-400"
            }`}
          >
            {t.msg}
          </div>
        ))}
      </div>
    </div>
  );
};
