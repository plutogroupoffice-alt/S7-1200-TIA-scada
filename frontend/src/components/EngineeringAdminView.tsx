import ProtocolPanel from "./ProtocolPanel";
import React, { useEffect, useState } from "react";
import { BellRing, Building2, Cpu, DatabaseBackup, FileSpreadsheet, FileText, Network, Phone, Printer, Radio, Search, ShieldCheck, Trash2, Wrench } from "lucide-react";
import {
  apiGet,
  apiPost,
  apiPut,
  getAuthToken,
  PLUTO_CREDIT_LINE,
  PLUTO_GROUP_LOGO_URL,
  PLUTO_GROUP_MARK_URL,
  PLUTO_SALES_PHONE_DISPLAY,
} from "../api";
import { showInAppDocument } from "../inAppDocs";
import { SitesView } from "./SitesView";
import { SecurityPostureCard } from "./SecurityPostureCard";

const Labeled: React.FC<{ label: string; hint?: string; children: React.ReactNode; className?: string }> = ({
  label,
  hint,
  children,
  className = "",
}) => (
  <label className={`block ${className}`}>
    <span className="block text-[10.5px] font-bold mb-0.5" style={{ color: "var(--text-muted)" }}>
      {label}
    </span>
    {children}
    {hint && <span className="block text-[9.5px] mt-0.5" style={{ color: "var(--text-muted)" }}>{hint}</span>}
  </label>
);

interface Props {
  mode: "F5_ALARMS_REPORTS" | "F6_PLC_ADMIN";
  forcedSubTab?: string | null;
  onClearForcedSubTab?: () => void;
  hasPerm: (code: string) => boolean;
  currentUserId: number;
  /** دور المستخدم الحالي — مدير النظام لا يُطلب منه إعادة كلمة المرور في نماذج التأكيد */
  currentUserRole?: string;
  onLogout: () => void;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd: (title: string, desc: string, fn: () => Promise<void>) => void;
}

/** مفاتيح هوية المصنع — تُحرَّر في تبويب «بيانات المصنع» لا في قائمة الإعدادات الخام. */
const IDENTITY_SETTING_KEYS = [
  "factory_name_ar",
  "factory_name_en",
  "factory_address",
  "factory_phone",
  "factory_tax_id",
  "currency_symbol",
];

export const EngineeringAdminView: React.FC<Props> = ({
  mode,
  forcedSubTab,
  onClearForcedSubTab,
  hasPerm,
  currentUserId,
  currentUserRole,
  onLogout,
  notify,
  confirmCmd,
}) => {
  /**
   * التبويب الافتراضي يُختار من **تبويب يملكه المستخدم فعلاً**.
   * كان الافتراضي ثابتاً ("identity" في F6) فلا يرى من يملك صلاحية PLC فقط شيئاً،
   * وتظهر له شاشة فارغة. الترتيب يتبع ترتيب الأزرار على الشاشة.
   */
  const defaultSubTab = (): string => {
    if (mode === "F5_ALARMS_REPORTS") {
      if (hasPerm("alarm.view") || hasPerm("scada.view")) return "alarms";
      if (hasPerm("equipment.manage") || hasPerm("scada.view")) return "equipment";
      if (hasPerm("report.view")) return "reports";
      return "alarms";
    }
    if (hasPerm("plc.configure")) return "plc_net";
    if (hasPerm("user.manage")) return "rbac";
    if (hasPerm("system.settings")) return "identity";
    return "plc_net";
  };

  const [subTab, setSubTab] = useState<string>(forcedSubTab || defaultSubTab());

  /**
   * 2.10.18 — حفظ دورة الصيانة الوقائية بالدقائق لمعدة واحدة.
   * الخادم يستقبل ساعات (`maintenance_interval_hours`) — نحوّل الدقائق إلى ساعات
   * ونقرأ الرد، ثم نعيد تحميل الجدول حتى يظهر «المتبقي للميعاد» بالرقم الجديد فوراً.
   */
  const saveMaintenanceMinutes = async (eq: any) => {
    const raw = maintDraft[eq.id];
    const minutes = Number(raw ?? eq.maintenance_interval_minutes ?? Number(eq.maintenance_interval_hours || 0) * 60);
    if (!Number.isFinite(minutes) || minutes < 1) {
      notify("دورة الصيانة يجب أن تكون دقيقة واحدة على الأقل", "error");
      return;
    }
    try {
      await apiPut(`/api/equipment/${eq.id}`, { maintenance_interval_minutes: minutes });
      notify(`تم حفظ دورة الصيانة للمعدة ${eq.code}: ${Math.round(minutes)} دقيقة`, "success");
      setMaintDraft((d) => {
        const next = { ...d };
        delete next[eq.id];
        return next;
      });
      reload();
    } catch (e: any) {
      notify(e?.message || "لم تُحفظ دورة الصيانة", "error");
    }
  };

  // F5 States
  const [alarms, setAlarms] = useState<any[]>([]);
  const [events, setEvents] = useState<any[]>([]);
  const [equipment, setEquipment] = useState<any[]>([]);
  /** 2.10.18 — مسودات دورة الصيانة بالدقائق لكل معدة (قبل الحفظ على الخادم). */
  const [maintDraft, setMaintDraft] = useState<Record<number, string>>({});
  const [repCatalog, setRepCatalog] = useState<any[]>([]);
  const [repCode, setRepCode] = useState("daily_production");
  const [repLang, setRepLang] = useState("ar");
  const [repFrom, setRepFrom] = useState("");
  const [repTo, setRepTo] = useState("");
  const [repPreview, setRepPreview] = useState<any>(null);

  // F6 States
  const [plcCfg, setPlcCfg] = useState<any>(null);
  const [liveState, setLiveState] = useState<any>(null);
  const [commErrors, setCommErrors] = useState<any[]>([]);
  const [scanPrefix, setScanPrefix] = useState("192.168.0");
  const [scanPort, setScanPort] = useState("502");
  const [scanning, setScanning] = useState(false);
  const [discoveredHosts, setDiscoveredHosts] = useState<any[]>([]);
  const [diagResult, setDiagResult] = useState<any>(null);

  const [users, setUsers] = useState<any[]>([]);
  /** Factory-declared controller endpoint used by the «ضبط كإفتراضي» action. */
  const [plcDefault, setPlcDefault] = useState<{ ip_address: string; tcp_port: number } | null>(null);
  const [editErr, setEditErr] = useState<string | null>(null);
  const [editBusy, setEditBusy] = useState(false);
  // 2.9.4 — إنشاء حساب: كان يفشل بصمت (سياسة الكلمة) فيظن الأدمن أن الحساب أُنشئ
  const [createErr, setCreateErr] = useState<string | null>(null);
  const [createBusy, setCreateBusy] = useState(false);
  /** معايرة طلمبة الزيت: لتر/ثانية + تأخير بدء الرش — يضبطها المهندس فقط */
  const [oilCfg, setOilCfg] = useState<{
    oil_pump_lps: string;
    oil_start_delay_s: string;
    oil_density_kg_l: string;
    manual_add_tolerance_kg: string;
    sample_liters: string;
    updated_by: string | null;
    updated_at: string | null;
  }>({
    oil_pump_lps: "1.00",
    oil_start_delay_s: "20",
    oil_density_kg_l: "0.92",
    manual_add_tolerance_kg: "2.00",
    sample_liters: "10",
    updated_by: null,
    updated_at: null,
  });
  const [oilBusy, setOilBusy] = useState(false);
  const [roles, setRoles] = useState<any[]>([]);
  const [audits, setAudits] = useState<any[]>([]);
  const [auditProof, setAuditProof] = useState<any>(null);
  const [uName, setUName] = useState("");
  const [uFull, setUFull] = useState("");
  const [uPass, setUPass] = useState("");
  const [uRole, setURole] = useState("operator");
  const [editingUser, setEditingUser] = useState<any | null>(null);
  const [editFull, setEditFull] = useState("");
  const [editRole, setEditRole] = useState("operator");
  const [credentialUser, setCredentialUser] = useState<any | null>(null);
  const [adminCurrentPassword, setAdminCurrentPassword] = useState("");
  const [credentialUsername, setCredentialUsername] = useState("");
  const [credentialPassword, setCredentialPassword] = useState("");
  const [credentialConfirm, setCredentialConfirm] = useState("");
  const [credentialError, setCredentialError] = useState<string | null>(null);
  const [credentialBusy, setCredentialBusy] = useState(false);

  const [settings, setSettings] = useState<any[]>([]);
  const [settingsMap, setSettingsMap] = useState<Record<string, string>>({});
  const [backups, setBackups] = useState<any[]>([]);
  const [storage, setStorage] = useState<any>(null);
  const [retentionBusy, setRetentionBusy] = useState(false);

  useEffect(() => {
    if (forcedSubTab) {
      setSubTab(forcedSubTab);
      if (onClearForcedSubTab) onClearForcedSubTab();
      return;
    }
    // نفس منطق الحالة الابتدائية — كان يعيد التبويب إلى "identity" فيمسح اختيار
    // «شبكة PLC» الذي يظهر أولاً، ويعطي شاشة فارغة لمن لا يملك صلاحية إعدادات المصنع.
    setSubTab(defaultSubTab());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, forcedSubTab]);

  const reload = async () => {
    try {
      if (mode === "F5_ALARMS_REPORTS") {
        // Each block is fetched independently: a role that only owns alarms (e.g. maintenance)
        // must still get its alarms even though the reports module is not permitted for it.
        if (hasPerm("alarm.view") || hasPerm("scada.view")) {
          const [al, ev] = await Promise.all([
            apiGet("/api/alarms?include_simulated=false"),
            apiGet("/api/events?include_simulated=false"),
          ]);
          setAlarms(al);
          setEvents(ev);
        }
        if (hasPerm("equipment.manage") || hasPerm("scada.view")) {
          setEquipment(await apiGet("/api/equipment?include_simulated=false"));
        }
        if (hasPerm("report.view")) {
          const cat = await apiGet<any[]>("/api/reports/catalog");
          setRepCatalog(cat);
          if (cat.length && !cat.some((r) => r.code === repCode)) {
            setRepCode(cat[0].code);
          }
        }
      } else {
        const [cfg, errs, stg] = await Promise.all([
          apiGet("/api/plc/config"),
          apiGet("/api/plc/comm-errors"),
          apiGet("/api/settings"),
        ]);
        setPlcCfg(cfg);
        try {
          setPlcDefault(await apiGet("/api/plc/config/default"));
        } catch {
          /* keep the last known default label */
        }
        if (hasPerm("scada.view")) {
          try {
            setLiveState(await apiGet("/api/plc/state"));
          } catch {
            setLiveState(null);
          }
        }
        if (cfg.detected_subnet) setScanPrefix(cfg.detected_subnet);
        setScanPort(String(cfg.tcp_port || 502));
        setCommErrors(errs);
        setSettings(stg);
        const sm: Record<string, string> = {};
        stg.forEach((s: any) => (sm[s.key] = s.value));
        setSettingsMap(sm);
        try {
          const oil = await apiGet<any>("/api/plc/oil-pump");
          setOilCfg((prev) => ({
            oil_pump_lps: String(oil.oil_pump_lps ?? prev.oil_pump_lps),
            oil_start_delay_s: String(oil.oil_start_delay_s ?? prev.oil_start_delay_s),
            oil_density_kg_l: String(oil.oil_density_kg_l ?? prev.oil_density_kg_l),
            manual_add_tolerance_kg: String(
              oil.manual_add_tolerance_kg ?? prev.manual_add_tolerance_kg
            ),
            sample_liters: prev.sample_liters,
            updated_by: oil.updated_by ?? null,
            updated_at: oil.updated_at ?? null,
          }));
        } catch {
          /* شاشة المعايرة تعمل بالقيم الافتراضية حتى يصل الاتصال */
        }

        if (hasPerm("system.settings")) {
          setBackups(await apiGet("/api/backups"));
          setStorage(await apiGet("/api/system/storage").catch(() => null));
        }
        if (hasPerm("user.manage")) {
          const [us, rl, au] = await Promise.all([
            apiGet("/api/users"),
            apiGet("/api/roles"),
            apiGet("/api/audit-logs?limit=150"),
          ]);
          setUsers(us);
          setRoles(rl.roles || []);
          setAudits(au);
        }
      }
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    reload();
  }, [mode]);

  const openCredentialForm = (account: any) => {
    setCredentialUser(account);
    setCredentialUsername(account.username);
    setAdminCurrentPassword("");
    setCredentialPassword("");
    setCredentialConfirm("");
    setCredentialError(null);
    setCredentialBusy(false);
  };

  const verifyAuditChain = async () => {
    try {
      const res = await apiGet<any>("/api/audit-logs/verify");
      setAuditProof(res);
      notify(res.reason_ar, res.valid ? "success" : "error");
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const loadReportPreview = async (code = repCode, lang = repLang) => {
    let q = `?lang=${lang}&include_simulated=false`;
    if (repFrom) q += `&date_from=${repFrom}`;
    if (repTo) q += `&date_to=${repTo}`;
    const ds = await apiGet(`/api/reports/${code}${q}`);
    setRepPreview(ds);
  };

  useEffect(() => {
    if (mode === "F5_ALARMS_REPORTS" && subTab === "reports") {
      loadReportPreview().catch(() => {});
    }
  }, [subTab, mode]);

  const exportReport = (fmt: "excel" | "pdf" | "print") => {
    const tok = encodeURIComponent(getAuthToken() || "");
    let q = `?lang=${repLang}&include_simulated=false&token=${tok}`;
    if (repFrom) q += `&date_from=${repFrom}`;
    if (repTo) q += `&date_to=${repTo}`;
    const ext = fmt === "excel" ? "xlsx" : fmt === "pdf" ? "pdf" : "html";
    showInAppDocument({
      title: `تقرير: ${repCode}`,
      subtitle: `صيغة التصدير: ${fmt === "excel" ? "Excel" : fmt === "pdf" ? "PDF" : "طباعة"}`,
      url: `/api/reports/${repCode}/${fmt}${q}`,
      filename: `${repCode}_${new Date().toISOString().slice(0, 10)}.${ext}`,
    });
  };

  // ===========================================================================
  // F5: ALARMS, MAINTENANCE & 18 INDUSTRIAL REPORTS
  // ===========================================================================
  if (mode === "F5_ALARMS_REPORTS") {
    return (
      <div className="space-y-3 text-xs">
        <div className="ui-tabs">
          {(hasPerm("alarm.view") || hasPerm("scada.view")) && (
            <button
              onClick={() => setSubTab("alarms")}
              className={`ui-tab ${subTab === "alarms" ? "ui-tab-active" : ""}`}
            >
              <BellRing className="w-4 h-4" /> الإنذارات الحية وسجل الأحداث
            </button>
          )}
          {(hasPerm("equipment.manage") || hasPerm("scada.view")) && (
            <button
              onClick={() => setSubTab("equipment")}
              className={`ui-tab ${subTab === "equipment" ? "ui-tab-active" : ""}`}
            >
              <Wrench className="w-4 h-4" /> ساعات التشغيل الفعلي والصيانة الوقائية
            </button>
          )}
          {hasPerm("report.view") && (
            <button
              onClick={() => setSubTab("reports")}
              className={`ui-tab ${subTab === "reports" ? "ui-tab-active" : ""}`}
            >
              <FileText className="w-4 h-4" /> مركز التقارير حسب اختصاصك
            </button>
          )}
        </div>

        {subTab === "alarms" && (
          <div className="space-y-3">
            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>سجل الإنذارات الحية والتاريخية (الإقرار يوثق الاستلام ولا يلغي العطل الفيزيائي القائم)</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-3 py-2 text-right">الأولوية</th>
                      <th className="px-3 py-2 text-right">الوصف الهندسي</th>
                      <th className="px-3 py-2 text-right">وقت الحدوث</th>
                      <th className="px-3 py-2 text-right">زوال العطل</th>
                      <th className="px-3 py-2 text-right">الإقرار</th>
                      <th className="px-3 py-2 text-right">ملاحظات الصيانة</th>
                      <th className="px-3 py-2 text-right">إجراء</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {alarms.map((a) => (
                      <tr key={a.id}>
                        <td className="px-3 py-2 font-mono">
                          <span
                            className={`px-2 py-0.5 rounded ${
                              a.severity === "CRITICAL" ? "bg-red-500/20 text-red-400" : "bg-amber-500/20 text-amber-400"
                            }`}
                          >
                            {a.severity}
                          </span>
                        </td>
                        <td className="px-3 py-2 font-bold">{a.description_ar}</td>
                        <td className="px-3 py-2 font-mono">{a.started_at}</td>
                        <td className="px-3 py-2 font-mono">
                          {a.is_active ? <span className="text-red-400 font-bold">قائم حالياً ▲</span> : a.ended_at}
                        </td>
                        <td className="px-3 py-2">
                          {a.acknowledged ? `✓ ${a.acknowledged_by}` : <span className="text-amber-400">{a.alarm_code === 'FLT_ESTOP' ? 'شرط تشغيل — لا يُقرّ' : 'غير مقر'}</span>}
                        </td>
                        <td className="px-3 py-2">{a.resolution_notes || "-"}</td>
                        <td className="px-3 py-2">
                          {hasPerm("alarm.ack") && !a.acknowledged && a.alarm_code !== 'FLT_ESTOP' && (
                            <button
                              onClick={async () => {
                                const notes =
                                  window.prompt(`ملاحظة معالجة الإنذار (${a.description_ar}):`, "") || "";
                                await apiPost(`/api/alarms/${a.id}/ack`, { resolution_notes: notes });
                                notify("تم إقرار الإنذار وتوثيق الملاحظة", "success");
                                reload();
                              }}
                              className="hmi-btn hmi-btn-amber py-1 px-2"
                            >
                              إقرار
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">سجل أحداث النظام والاتصال بالـ PLC</div>
              <div className="overflow-x-auto max-h-64">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-3 py-2 text-right">التوقيت</th>
                      <th className="px-3 py-2 text-right">البيان</th>
                      <th className="px-3 py-2 text-right">المصدر</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {events.map((e) => (
                      <tr key={e.id}>
                        <td className="px-3 py-2 font-mono">{e.created_at}</td>
                        <td className="px-3 py-2 font-mono font-bold text-sky-400">{e.event_code}</td>
                        <td className="px-3 py-2">{e.message_ar}</td>
                        <td className="px-3 py-2 font-mono">{e.source}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {subTab === "equipment" && (
          <div className="scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>سجل المعدات وساعات التشغيل الفعلي وجدولة الصيانة الوقائية</span>
              <span className="text-[10px] font-normal opacity-80">
                2.10.18 — العدّاد ساعة:دقيقة:ثانية، ودورة الصيانة تُعدَّل بالدقيقة مباشرة في الجدول
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-[#032E47] text-white">
                  <tr>
                    <th className="px-3 py-2.5 text-right">الكود</th>
                    <th className="px-3 py-2.5 text-right">المعدة</th>
                    <th className="px-3 py-2.5 text-right">الحالة</th>
                    <th className="px-3 py-2.5 text-right">ساعات التشغيل (س:د)</th>
                    <th className="px-3 py-2.5 text-right">منذ آخر صيانة</th>
                    <th className="px-3 py-2.5 text-right">دورة الصيانة (تُكتب بالدقائق)</th>
                    <th className="px-3 py-2.5 text-right">المتبقي للميعاد</th>
                    <th className="px-3 py-2.5 text-right">آخر صيانة</th>
                    <th className="px-3 py-2.5 text-right">إجراء</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                  {equipment.map((eq) => (
                    <tr key={eq.id}>
                      <td className="px-3 py-2 font-mono font-bold text-amber-400">{eq.code}</td>
                      <td className="px-3 py-2 font-bold">{eq.name_ar}</td>
                      <td className="px-3 py-2 font-mono">
                        {eq.fault ? "FAULT ▲" : eq.running ? "RUN ●" : "STOP"}
                      </td>
                      <td className="px-3 py-2 font-mono font-bold" dir="ltr" title={`${eq.operating_hours} ساعة`}>
                        {eq.operating_hm ?? `${eq.operating_hours} h`}
                        <span className="text-[9.5px] text-slate-500"> h:m</span>
                      </td>
                      <td className="px-3 py-2 font-mono" dir="ltr" title="زمن التشغيل الفعلي منذ آخر توثيق صيانة">
                        {eq.hm_since_maintenance ?? "-"}
                      </td>
                      <td className="px-3 py-2">
                        {/*
                          2.10.18 — كانت الدورة تُعرض للقراءة فقط، فلا يمكن ضبط الصيانة
                          الوقائية بالدقيقة. الآن: خانة دقائق + حفظ لكل معدة على حدة.
                        */}
                        <div className="flex items-center gap-1.5">
                          <input
                            type="number"
                            min={1}
                            step={1}
                            dir="ltr"
                            disabled={!hasPerm("equipment.manage")}
                            value={maintDraft[eq.id] ?? String(Math.round(Number(eq.maintenance_interval_minutes ?? Number(eq.maintenance_interval_hours || 0) * 60)))}
                            onChange={(e) => setMaintDraft({ ...maintDraft, [eq.id]: e.target.value })}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") saveMaintenanceMinutes(eq);
                            }}
                            className="w-24 px-1.5 py-1 rounded font-mono text-[11px] bg-white dark:bg-[#142232] border border-slate-300 dark:border-[#2C445E]"
                            title="دورة الصيانة الوقائية بالدقائق — اكتب الرقم ثم «حفظ الدقائق»"
                          />
                          <span className="text-[10px] text-slate-500">دقيقة</span>
                          {hasPerm("equipment.manage") && (
                            <button
                              onClick={() => saveMaintenanceMinutes(eq)}
                              className="hmi-btn hmi-btn-amber py-0.5 px-2 text-[10px]"
                              title="حفظ دورة الصيانة على الخادم"
                            >
                              حفظ
                            </button>
                          )}
                        </div>
                        <div className="font-mono text-[10px] text-slate-500 mt-0.5" dir="ltr">
                          = {(() => {
                            const secs = Math.round(Number(eq.maintenance_interval_hours || 0) * 3600);
                            return `${Math.floor(secs / 3600)}:${String(Math.floor((secs % 3600) / 60)).padStart(2, "0")}`;
                          })()}
                        </div>
                      </td>
                      <td
                        className={`px-3 py-2 font-mono font-bold ${
                          Number(eq.maintenance_due_in_minutes ?? 1) <= 0
                            ? "text-red-400"
                            : Number(eq.maintenance_due_in_minutes ?? 1) <=
                                Number(eq.maintenance_interval_hours || 1) * 60 * 0.15
                              ? "text-amber-400"
                              : "text-emerald-400"
                        }`}
                        dir="ltr"
                        title="المتبقي بالدقائق حتى استحقاق الصيانة الوقائية (بالسالب = متأخر)"
                      >
                        {eq.hm_remaining ?? "-"}
                      </td>
                      <td className="px-3 py-2 font-mono">{eq.last_maintenance_at || "-"}</td>
                      <td className="px-3 py-2">
                        {hasPerm("equipment.manage") && (
                          <button
                            onClick={async () => {
                              await apiPut(`/api/equipment/${eq.id}`, { reset_last_maintenance: true });
                              notify(`تم توثيق تنفيذ الصيانة الوقائية للمعدة ${eq.code}`, "success");
                              reload();
                            }}
                            className="hmi-btn hmi-btn-neutral py-1 px-2.5"
                          >
                            توثيق صيانة
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {subTab === "reports" && (
          <div className="space-y-3">
            <div className="scada-panel">
              <div className="scada-panel-header">مركز التقارير الرسمية المعتمدة (18 تقريراً ثنائي اللغة AR / EN)</div>
              <div className="p-3 grid grid-cols-1 md:grid-cols-6 gap-2.5 items-end">
                <div className="md:col-span-2">
                  <label className="block mb-1 text-slate-400">اختر التقرير (1 - 18)</label>
                  <select
                    value={repCode}
                    onChange={(e) => {
                      setRepCode(e.target.value);
                      loadReportPreview(e.target.value, repLang);
                    }}
                    className="w-full px-2.5 py-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  >
                    {repCatalog.map((r, i) => (
                      <option key={r.code} value={r.code}>
                        {i + 1}. {r.ar}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block mb-1 text-slate-400">من تاريخ</label>
                  <input
                    type="date"
                    dir="ltr"
                    value={repFrom}
                    onChange={(e) => setRepFrom(e.target.value)}
                    className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </div>
                <div>
                  <label className="block mb-1 text-slate-400">إلى تاريخ</label>
                  <input
                    type="date"
                    dir="ltr"
                    value={repTo}
                    onChange={(e) => setRepTo(e.target.value)}
                    className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </div>
                <div>
                  <label className="block mb-1 text-slate-400">اللغة</label>
                  <select
                    value={repLang}
                    onChange={(e) => {
                      setRepLang(e.target.value);
                      loadReportPreview(repCode, e.target.value);
                    }}
                    className="w-full px-2.5 py-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  >
                    <option value="ar">العربية (RTL)</option>
                    <option value="en">English (LTR)</option>
                  </select>
                </div>
                <div className="flex flex-wrap gap-1.5 items-center">
                  <button onClick={() => loadReportPreview()} className="hmi-btn hmi-btn-navy flex-1">
                    تحديث
                  </button>
                  {repCatalog.find((r) => r.code === repCode)?.can_print ? (
                    <>
                      <button onClick={() => exportReport("excel")} className="hmi-btn hmi-btn-start" title="Excel .xlsx">
                        <FileSpreadsheet className="w-4 h-4" />
                      </button>
                      <button onClick={() => exportReport("pdf")} className="hmi-btn hmi-btn-stop" title="PDF">
                        PDF
                      </button>
                      <button onClick={() => exportReport("print")} className="hmi-btn hmi-btn-amber" title="طباعة A4">
                        <Printer className="w-4 h-4" />
                      </button>
                    </>
                  ) : (
                    <span
                      className="px-2 py-1 rounded bg-slate-500/15 text-slate-400 text-[10.5px] font-bold inline-flex items-center gap-1"
                      title="يمكنك عرض التقرير على الشاشة، والطباعة تحتاج صلاحية طباعة يمنحها مدير النظام"
                    >
                      <Printer className="w-3.5 h-3.5" /> الطباعة والتصدير غير مصرّحين لدورك
                    </span>
                  )}
                </div>
              </div>
            </div>

            {repPreview && (
              <div className="scada-panel overflow-hidden">
                <div className="scada-panel-header">
                  <span>{repPreview.title}</span>
                  <span className="font-mono text-slate-400">السجلات: {(repPreview.rows || []).length}</span>
                </div>
                <div className="p-3 flex flex-wrap gap-2">
                  {(Array.isArray(repPreview.summary) ? repPreview.summary : Object.entries(repPreview.summary || {})).map(([k, v]: any, idx: number) => (
                    <span
                      key={idx}
                      className="px-2.5 py-1 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]"
                    >
                      {k}: <b className="font-mono text-amber-400">{v}</b>
                    </span>
                  ))}
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead className="bg-[#032E47] text-white">
                      <tr>
                        {(repPreview.columns || []).map((c: string, i: number) => (
                          <th key={i} className="px-3 py-2 text-right">
                            {c}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                      {(repPreview.rows || []).length ? (
                        repPreview.rows.map((r: any[], ri: number) => (
                          <tr key={ri}>
                            {r.map((cell, ci) => (
                              <td key={ci} className="px-3 py-2">
                                {cell ?? "-"}
                              </td>
                            ))}
                          </tr>
                        ))
                      ) : (
                        <tr>
                          <td colSpan={(repPreview.columns || [1]).length} className="py-8 text-center text-slate-400">
                            لا توجد بيانات ضمن فترة البحث المحددة
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  // ===========================================================================
  // F6: PLC ENGINEERING, 277 LIVE TAG MONITOR, RBAC & BACKUPS
  // ===========================================================================
  const canCfgPlc = hasPerm("plc.configure");

  return (
    <div className="space-y-3 text-xs">
      <div className="ui-tabs">
        {hasPerm("plc.configure") && (
          <button
            onClick={() => setSubTab("plc_net")}
            className={`ui-tab ${subTab === "plc_net" ? "ui-tab-active" : ""}`}
          >
            <Network className="w-4 h-4" /> إعداد اتصال وحدة التحكم وماسح الشبكة
          </button>
        )}
        {hasPerm("user.manage") && (
          <button
            onClick={() => setSubTab("rbac")}
            className={`ui-tab ${subTab === "rbac" ? "ui-tab-active" : ""}`}
          >
            <ShieldCheck className="w-4 h-4" /> المستخدمون والأدوار الخمسة وسجل التدقيق
          </button>
        )}
        {hasPerm("system.settings") && (
          <button
            onClick={() => setSubTab("identity")}
            className={`ui-tab ${subTab === "identity" ? "ui-tab-active" : ""}`}
            title="اسم المصنع والعنوان والهاتف والرقم الضريبي — مصدر ترويسة كل الأوراق المطبوعة"
          >
            <Building2 className="w-4 h-4" /> بيانات المصنع والترويسة
          </button>
        )}
        {hasPerm("system.settings") && (
          <button
            onClick={() => setSubTab("backup")}
            className={`ui-tab ${subTab === "backup" ? "ui-tab-active" : ""}`}
          >
            <DatabaseBackup className="w-4 h-4" /> إعدادات المصنع ومعايرة الزيت والنسخ الاحتياطي
          </button>
        )}
        {hasPerm("system.settings") && (
          <button
            onClick={() => setSubTab("sites")}
            className={`ui-tab ${subTab === "sites" ? "ui-tab-active" : ""}`}
          >
            <Building2 className="w-4 h-4" /> المواقع والفروع المتعددة
          </button>
        )}
      </div>

      {/* 1. PLC NETWORK COMMISSIONING & LAN SCANNER */}
      {subTab === "plc_net" && plcCfg && (
        <div className="space-y-3">
          <ProtocolPanel allowed={canCfgPlc} control={hasPerm("scada.control")} saveKinco={async()=>{
            await apiPost("/api/plc/config", plcCfg);
            reload();
          }} advanced={<>
          {/* Authority Mode Selector */}
          <div className="scada-panel p-3 flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="font-extrabold text-sm">مفتاح صلاحية الاتصال والتحكم بوحدة Kinco PLC</div>
              <div className="text-slate-400 mt-0.5">
                الوضع يتبع الاتصال تلقائياً: بمجرد اتصال وحدة التحكم واجتياز فحص الكتابة الآمنة مرة واحدة ينتقل
                النظام إلى التحكم الكامل، وأي انقطاع في الكابل أو الشبكة يعيده فوراً إلى المراقبة (قراءة فقط).
                الأزرار أدناه للتحويل اليدوي الاستثنائي فقط (تشغيل/صيانة).
              </div>
            </div>
            <div className="flex gap-2">
              <button
                disabled={!canCfgPlc}
                onClick={async () => {
                  await apiPost("/api/plc/mode", { operating_mode: "READ_ONLY" });
                  notify("تم تفعيل وضع المراقبة الآمنة فقط (READ-ONLY)", "info");
                  reload();
                }}
                className={`hmi-btn ${plcCfg.operating_mode === "READ_ONLY" ? "hmi-btn-amber" : "hmi-btn-neutral"}`}
              >
                READ-ONLY مراقبة آمنة
              </button>
              <button
                disabled={!canCfgPlc}
                onClick={async () => {
                  try {
                    await apiPost("/api/plc/mode", { operating_mode: "CONTROL_ENABLED" });
                    notify("تم تفعيل وضع التحكم الحي المعتمد (ONLINE CONTROL)", "success");
                    reload();
                  } catch (e: any) {
                    notify(e.message, "error");
                  }
                }}
                className={`hmi-btn ${
                  plcCfg.operating_mode === "CONTROL_ENABLED" ? "hmi-btn-start" : "hmi-btn-neutral"
                }`}
              >
                ONLINE CONTROL تحكم حي
              </button>
            </div>
          </div>

          {/* Safety sensor polarity (NC / NO) — commissioning of field devices */}
          {canCfgPlc && (
            <div className="scada-panel">
              <div className="scada-panel-header">
                <span>معايرة حساسات الأمان الميدانية (NC / NO)</span>
                <span className="font-mono text-[10.5px] text-slate-400">
                  {liveState?.data_quality === "LIVE" ? "قراءة حية" : "غير متصل"}
                </span>
              </div>
              <div className="p-3 grid grid-cols-1 md:grid-cols-3 gap-2.5">
                {[
                  { sym: "CFG_ESTOP_NC", label: "مفتاح الطوارئ العام" },
                  { sym: "CFG_OV_NC", label: "قواطع الحماية الحرارية" },
                  { sym: "CFG_GATE_LS", label: "حساسات نهاية مشوار البوابات" },
                ].map((row) => {
                  const live = liveState?.data_quality === "LIVE";
                  const isNC = live ? !!liveState?.values?.[row.sym] : null;
                  return (
                    <div
                      key={row.sym}
                      className="p-2.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]"
                    >
                      <div className="font-bold">{row.label}</div>
                      <div className="font-mono text-[11px] mt-1 mb-2 text-slate-400">
                        النوع الحالي: {isNC === null ? "---" : isNC ? "NC (مغلق عادة)" : "NO (مفتوح عادة)"}
                      </div>
                      <div className="flex gap-2">
                        <button
                          disabled={!live || liveState?.operating_mode !== "CONTROL_ENABLED" || isNC === true}
                          onClick={async () => {
                            try {
                              await apiPost("/api/plc/command", {
                                symbol: row.sym,
                                value: true,
                                confirmed_critical: false,
                                command_token: `${row.sym}-${Date.now()}`,
                              });
                              notify(`تم ضبط ${row.label} على NC`, "success");
                              reload();
                            } catch (e: any) {
                              notify(e.message, "error");
                            }
                          }}
                          className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-[11px]"
                        >
                          NC
                        </button>
                        <button
                          disabled={!live || liveState?.operating_mode !== "CONTROL_ENABLED" || isNC === false}
                          onClick={async () => {
                            try {
                              await apiPost("/api/plc/command", {
                                symbol: row.sym,
                                value: false,
                                confirmed_critical: false,
                                command_token: `${row.sym}-${Date.now()}`,
                              });
                              notify(`تم ضبط ${row.label} على NO`, "success");
                              reload();
                            } catch (e: any) {
                              notify(e.message, "error");
                            }
                          }}
                          className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-[11px]"
                        >
                          NO
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* 1-Click Ethernet Modbus TCP LAN Scanner */}
          {canCfgPlc && (
            <div className="scada-panel border-t-2 border-t-amber-400">
              <div className="scada-panel-header">
                <span>ماسح الشبكة الصناعية لاكتشاف وحدات الـ PLC المتصلة على السويتش (Ethernet Port 502 Scanner)</span>
                <Radio className="w-4 h-4 text-amber-400" />
              </div>
              <div className="p-3 space-y-3">
                <div className="flex flex-wrap items-end gap-3">
                  <div>
                    <label className="block mb-1 text-slate-400">نطاق الشبكة المحلية (Subnet)</label>
                    <input
                      dir="ltr"
                      value={scanPrefix}
                      onChange={(e) => setScanPrefix(e.target.value)}
                      className="px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                  <div>
                    <label className="block mb-1 text-slate-400">منفذ Modbus TCP</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={scanPort}
                      onChange={(e) => setScanPort(e.target.value)}
                      className="w-28 px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                  <button
                    disabled={scanning}
                    onClick={async () => {
                      setScanning(true);
                      try {
                        const res = await apiPost("/api/plc/scan-network", {
                          subnet_prefix: scanPrefix,
                          tcp_port: Number(scanPort),
                        });
                        setDiscoveredHosts(res.discovered || []);
                        if (!res.discovered?.length) {
                          notify(`لم يُعثر على وحدات مفتوحة على المنفذ ${scanPort} في النطاق ${res.subnet_prefix}.x`, "info");
                        }
                      } catch (e: any) {
                        notify(e.message, "error");
                      } finally {
                        setScanning(false);
                      }
                    }}
                    className="hmi-btn hmi-btn-amber py-2"
                  >
                    <Search className="w-4 h-4" />{" "}
                    {scanning ? "جاري فحص 254 عنوان شبكي..." : "فحص الشبكة واكتشاف وحدات الـ PLC"}
                  </button>
                </div>

                {discoveredHosts.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {discoveredHosts.map((h) => (
                      <div
                        key={h.ip_address}
                        className="flex items-center gap-2 px-3 py-1.5 rounded bg-emerald-500/15 border border-emerald-500/40 font-mono"
                      >
                        <span className="text-emerald-400 font-bold">
                          ● {h.ip_address}:{h.tcp_port} ({h.rtt_ms} ms)
                        </span>
                        <button
                          onClick={() => {
                            setPlcCfg({ ...plcCfg, ip_address: h.ip_address, tcp_port: h.tcp_port });
                            notify(`تم نسخ العنوان ${h.ip_address} إلى حقول الإعداد`, "success");
                          }}
                          className="hmi-btn hmi-btn-navy py-0.5 px-2 text-[11px]"
                        >
                          اعتماد هذا العنوان
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          </>}>
          {(activate,inactive)=>(
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
            <div className="lg:col-span-7 scada-panel">
              <form onSubmit={e=>{e.preventDefault();activate()}}
                className="p-3 space-y-3"
              >
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                  <div>
                    <label className="block mb-1 text-slate-400">عنوان IP للـ PLC</label>
                    <input
                      dir="ltr"
                      value={plcCfg.ip_address}
                      onChange={(e) => setPlcCfg({ ...plcCfg, ip_address: e.target.value })}
                      className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                    {plcDefault && (
                      <div className="mt-1 text-[10px] font-mono text-amber-500">
                        الافتراضي المعتمد: {plcDefault.ip_address}:{plcDefault.tcp_port}
                      </div>
                    )}
                  </div>
                  <div>
                    <label className="block mb-1 text-slate-400">المنفذ TCP Port</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={plcCfg.tcp_port}
                      onChange={(e) => setPlcCfg({ ...plcCfg, tcp_port: Number(e.target.value) })}
                      className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                  <div>
                    <label className="block mb-1 text-slate-400">Unit / Slave ID</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={plcCfg.unit_id}
                      onChange={(e) => setPlcCfg({ ...plcCfg, unit_id: Number(e.target.value) })}
                      className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                  <div>
                    <label className="block mb-1 text-slate-400">معدل الاستقصاء Poll (ms)</label>
                    <input
                      type="number"
                      dir="ltr"
                      value={plcCfg.poll_interval_ms}
                      onChange={(e) => setPlcCfg({ ...plcCfg, poll_interval_ms: Number(e.target.value) })}
                      className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  </div>
                  <div>
                    <label className="block mb-1 text-slate-400">ترتيب كلمات 32-bit</label>
                    <select
                      value={plcCfg.word_order_32bit}
                      onChange={(e) => setPlcCfg({ ...plcCfg, word_order_32bit: e.target.value })}
                      className="w-full px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    >
                      {["CDAB", "ABCD", "BADC", "DCBA"].map((o) => (
                        <option key={o} value={o}>
                          {o}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="flex flex-wrap gap-2 pt-2">
                  <button
                    type="button"
                    disabled={!canCfgPlc || inactive}
                    onClick={async () => {
                      const res = await apiPost("/api/plc/test-connection", plcCfg);
                      setDiagResult(res);
                    }}
                    className="hmi-btn hmi-btn-neutral"
                  >
                    1. فحص الاتصال والقراءة التشخيصية
                  </button>
                  <button
                    type="button"
                    disabled={!canCfgPlc || inactive}
                    onClick={async () => {
                      const res = await apiPost("/api/plc/test-safe-write", {});
                      if (res.ok) {
                        notify(res.message_ar || "تم اجتياز فحص الكتابة الآمنة على وحدة التحكم بنجاح", "success");
                        reload();
                      } else {
                        notify(res.error || "فشل فحص الكتابة", "error");
                      }
                    }}
                    className="hmi-btn hmi-btn-amber"
                  >
                    2. اختبار الكتابة الآمنة على وحدة التحكم
                  </button>
                  <button
                    type="button"
                    disabled={!canCfgPlc || inactive}
                    onClick={async () => {
                      try {
                        const res = await apiPost<any>("/api/plc/config/default", {});
                        setPlcCfg({ ...plcCfg, ip_address: res.ip_address, tcp_port: res.tcp_port });
                        notify(res.message_ar, "success");
                        reload();
                      } catch (e: any) {
                        notify(e.message, "error");
                      }
                    }}
                    className="hmi-btn hmi-btn-navy"
                    title="يعيد عنوان وحدة التحكم إلى العنوان المعتمد في المصنع ويحفظه في قاعدة البيانات"
                  >
                    ضبط كإفتراضي {plcDefault ? `(${plcDefault.ip_address})` : ""}
                  </button>
                  <button type="submit" disabled={!canCfgPlc} className="hmi-btn hmi-btn-start">
                    حفظ وتفعيل
                  </button>
                </div>

                {diagResult && (
                  <div
                    className={`p-2.5 rounded font-mono text-[11px] ${
                      diagResult.ok ? "bg-emerald-500/15 text-emerald-400" : "bg-red-500/15 text-red-400"
                    }`}
                  >
                    {diagResult.ok
                      ? `تم الاتصال بوحدة التحكم ✓ | زمن الاستجابة: ${diagResult.latency_ms}ms | وزن الميزان الحي: ${diagResult.diagnostics?.live_weight_kg} kg`
                      : `فشل الاتصال: ${diagResult.error}`}
                  </div>
                )}
              </form>
            </div>

            <div className="lg:col-span-5 scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>سجل تشخيص الاتصال الشبكي بوحدة التحكم</span>
                <button
                  onClick={async () => {
                    try {
                      await apiPost("/api/plc/comm-errors/clear", {});
                      notify("تم تفريغ سجل أخطاء الاتصال التشخيصي", "success");
                      reload();
                    } catch (e: any) {
                      notify(e.message, "error");
                    }
                  }}
                  className="hmi-btn hmi-btn-neutral py-0.5 px-2"
                >
                  تفريغ السجل
                </button>
              </div>
              <div className="p-3 text-[11.5px] border-b border-slate-200 dark:border-[#1E3146]">
                حالة اعتماد الكتابة الآمنة:{" "}
                <b className={plcCfg.safe_write_verified ? "text-emerald-400" : "text-amber-400"}>
                  {plcCfg.safe_write_verified
                    ? `معتمد (${plcCfg.safe_write_verified_at})`
                    : "يُجرى تلقائياً عند أول اتصال ناجح — لا حاجة لتدخل يدوي"}
                </b>
              </div>
              <div className="overflow-y-auto max-h-52">
                <table className="w-full text-[11px]">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-2.5 py-1.5 text-right">التوقيت</th>
                      <th className="px-2.5 py-1.5 text-right">الرسالة</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {commErrors.length ? (
                      commErrors.map((er, i) => (
                        <tr key={i}>
                          <td className="px-2.5 py-1.5 font-mono">{er.time}</td>
                          <td className="px-2.5 py-1.5 font-mono text-red-400">{er.error}</td>
                        </tr>
                      ))
                    ) : (
                      <tr>
                        <td colSpan={2} className="py-6 text-center text-emerald-400 font-bold">
                          لا توجد أخطاء اتصال مسجلة ✓
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
          )}
          </ProtocolPanel>
        </div>
      )}


      {/* 3. USERS, PASSWORDS, 8 RBAC ROLES & AUDIT TRAIL */}
      {subTab === "rbac" && hasPerm("user.manage") && (
        <div className="space-y-3">
          <SecurityPostureCard notify={notify} />
          <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
            <div className="xl:col-span-7 scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>
                  إدارة الحسابات وكلمات المرور والأدوار الوظيفية الخمسة
                  <span className="block text-[10px] font-normal text-slate-400 mt-0.5">
                    كلمات المرور تُخزَّن كبصمة أحادية الاتجاه؛ لا يمكن عرضها. تعديل اسم الدخول وكلمة المرور يتم من نموذج المدير الموحد، ويُنهي جلسات الحساب فوراً.
                  </span>
                </span>
                <span className="font-mono text-amber-400">{users.length} حساب مسجل</span>
              </div>
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  setCreateErr(null);
                  setCreateBusy(true);
                  try {
                    await apiPost("/api/users", {
                      username: uName.trim().toLowerCase(),
                      full_name: uFull.trim(),
                      password: uPass,
                      role_code: uRole,
                    });
                    setUName("");
                    setUFull("");
                    setUPass("");
                    notify("تم إنشاء الحساب. كلمة المرور التي أدخلها المدير صالحة مباشرةً.", "success");
                    reload();
                  } catch (err: any) {
                    // كان الرفض يمرّ صامتاً تماماً: لا رسالة، ولا حساب، والأدمن يظن أنه أنشأه
                    setCreateErr(String(err?.message || "تعذّر إنشاء الحساب"));
                  } finally {
                    setCreateBusy(false);
                  }
                }}
                className="p-3 grid grid-cols-1 sm:grid-cols-4 gap-2 border-b border-slate-200 dark:border-[#1E3146]"
              >
                <input
                  dir="ltr"
                  required
                  placeholder="اسم الدخول (Username)"
                  value={uName}
                  onChange={(e) => setUName(e.target.value)}
                  className="px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                />
                <input
                  required
                  placeholder="الاسم الوظيفي الكامل"
                  value={uFull}
                  onChange={(e) => setUFull(e.target.value)}
                  className="px-2.5 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                />
                <div className="flex gap-2">
                  <input
                    type="password"
                    dir="ltr"
                    required
                    placeholder="كلمة مرور الحساب: 12 خانة فأكثر"
                    title="12 خانة على الأقل · ثلاثة أنواع على الأقل (حروف كبيرة/صغيرة، أرقام، رموز) · ألا تحتوي اسم الدخول أو اسم الشخص"
                    value={uPass}
                    onChange={(e) => setUPass(e.target.value)}
                    className="flex-1 px-2.5 py-1.5 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        const res = await apiPost<{ temporary_password: string }>("/api/system/generate-password", {
                          username: uName.trim().toLowerCase(),
                          full_name: uFull.trim(),
                        });
                        setUPass(res.temporary_password);
                        notify("تم توليد كلمة مرور قوية — احفظ الحساب لتثبيتها", "success");
                      } catch (e: any) {
                        notify(e.message, "error");
                      }
                    }}
                    className="hmi-btn hmi-btn-navy px-3 py-1.5 text-[11px]"
                    title="توليد كلمة مرور قوية تلقائياً"
                  >
                    توليد
                  </button>
                </div>
                <div className="flex gap-2">
                  <select
                    value={uRole}
                    onChange={(e) => setURole(e.target.value)}
                    className="flex-1 px-2 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  >
                    {roles.map((r) => (
                      <option key={r.code} value={r.code}>
                        {r.name_ar}
                      </option>
                    ))}
                  </select>
                  <button type="submit" disabled={createBusy} className="hmi-btn hmi-btn-start">
                    {createBusy ? "…" : "+ إضافة"}
                  </button>
                </div>
              </form>
              {createErr && (
                <div className="px-3 py-2 text-[11px] font-bold border-b border-rose-400/40 bg-rose-500/10 text-rose-300 leading-6">
                  لم يُنشأ الحساب: {createErr}
                </div>
              )}
              <div className="px-3 py-1.5 text-[10px] text-slate-500 border-b border-slate-200 dark:border-[#1E3146]">
                كلمة المرور التي يحددها المدير صالحة مباشرةً؛ تغييرها لاحقاً يتم من نموذج بيانات الدخول في هذه الصفحة فقط.
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-3 py-2 text-right">اسم المستخدم</th>
                      <th className="px-3 py-2 text-right">الاسم الكامل</th>
                      <th className="px-3 py-2 text-right">الدور الوظيفي</th>
                      <th className="px-3 py-2 text-right">الحالة</th>
                      <th className="px-3 py-2 text-right">حالة كلمة المرور</th>
                      <th className="px-3 py-2 text-right">الدخول والأمان</th>
                      <th className="px-3 py-2 text-right">إدارة الحساب</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {users.map((u) => (
                      <tr key={u.id}>
                        <td className="px-3 py-2 font-mono font-bold text-amber-400">{u.username}</td>
                        <td className="px-3 py-2 font-bold">{u.full_name}</td>
                        <td className="px-3 py-2">{u.role_name_ar}</td>
                        <td className="px-3 py-2">
                          <span
                            className={`px-2 py-0.5 rounded font-mono text-[10.5px] ${
                              u.is_active ? "bg-emerald-500/20 text-emerald-400" : "bg-red-500/20 text-red-400"
                            }`}
                          >
                            {u.is_active ? "نشط ●" : "موقوف"}
                          </span>
                        </td>
                        <td className="px-3 py-2">
                          <span className="text-slate-400">
                            {u.password_changed_at ? `آخر تغيير ${u.password_changed_at.slice(0, 10)}` : "—"}
                          </span>
                        </td>
                        <td className="px-3 py-2 flex flex-wrap gap-1.5">
                          <button
                            onClick={() => openCredentialForm(u)}
                            className="hmi-btn hmi-btn-navy py-1 px-2.5 text-[11px] whitespace-nowrap"
                            title="تحديث اسم الدخول وكلمة المرور من نموذج واحد"
                          >
                            تغيير كلمة المرور
                          </button>
                          <div className="mt-1 text-[10px] space-y-0.5">
                            {/* 2.9.4 — القفل كان غير مرئي: الموظف «مش عارف يدخل» والأدمن لا يرى سبباً */}
                            {(u.login_lock_seconds || 0) > 0 && (
                              <div className="text-rose-400 font-bold">
                                مقفول بعد محاولات فاشلة — {Math.ceil((u.login_lock_seconds || 0) / 60)} دقيقة
                                <button
                                  onClick={async () => {
                                    try {
                                      await apiPost(`/api/users/${u.id}/unlock-login`, {});
                                      notify(`تم فتح قفل دخول ${u.username}`, "success");
                                      reload();
                                    } catch (e: any) {
                                      notify(String(e?.message || "تعذّر فتح القفل"), "error");
                                    }
                                  }}
                                  className="hmi-btn hmi-btn-start py-0 px-1.5 text-[10px] mr-1"
                                >
                                  افتح القفل الآن
                                </button>
                              </div>
                            )}
                            <div className="font-mono text-slate-400">{u.hash_algorithm}</div>
                          </div>
                        </td>
                        <td className="px-3 py-2 flex flex-wrap gap-1.5">
                          <button
                            onClick={() => {
                              setEditingUser(u);
                              setEditFull(u.full_name);
                              setEditRole(u.role_code);
                              setEditErr(null);
                              setEditBusy(false);
                            }}
                            className="hmi-btn hmi-btn-amber py-1 px-2.5"
                          >
                            تعديل البيانات
                          </button>
                          {u.username !== "admin" && (
                            <button
                              onClick={async () => {
                                await apiPut(`/api/users/${u.id}`, { is_active: !u.is_active });
                                notify(
                                  u.is_active ? `تم إيقاف حساب ${u.username}` : `تم تفعيل حساب ${u.username}`,
                                  "info"
                                );
                                reload();
                              }}
                              className={`hmi-btn py-1 px-2 ${u.is_active ? "hmi-btn-stop" : "hmi-btn-start"}`}
                            >
                              {u.is_active ? "إيقاف" : "تفعيل"}
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="xl:col-span-5 scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>سجل المراجعة الأمني غير القابل للحذف (Immutable Audit_Logs)</span>
                <button onClick={verifyAuditChain} className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]" title="إعادة حساب سلسلة التجزئة لكشف أي تعديل أو حذف">
                  <ShieldCheck className="w-3 h-3" /> تحقق من السلامة
                </button>
              </div>
              <div className={`px-2 py-1 text-[10.5px] ${auditProof ? (auditProof.valid ? "text-emerald-400" : "text-red-400") : "text-slate-500"}`}>
                {auditProof
                  ? `${auditProof.reason_ar} — فُحص ${auditProof.checked} قيداً (${auditProof.verified_at})`
                  : "لم يُجرَ تحقق بعد — السلسلة تُختم بـ SHA-256 لكل قيد مرتبط بالسابق"}
              </div>
              <div className="overflow-y-auto max-h-[420px]">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white sticky top-0">
                    <tr>
                      <th className="px-2.5 py-2 text-right">التوقيت</th>
                      <th className="px-2.5 py-2 text-right">المستخدم</th>
                      <th className="px-2.5 py-2 text-right">الإجراء</th>
                      <th className="px-2.5 py-2 text-right">الكيان</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {audits.map((a) => (
                      <tr key={a.id}>
                        <td className="px-2.5 py-1.5 font-mono">{a.created_at}</td>
                        <td className="px-2.5 py-1.5 font-mono font-bold">{a.username}</td>
                        <td className="px-2.5 py-1.5 font-mono text-amber-400">{a.action}</td>
                        <td className="px-2.5 py-1.5">
                          {a.entity_type} ({a.entity_id || "-"})
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          {/* Account & Password Reset Modal */}
          {editingUser && (
            <div
              className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
              onClick={() => setEditingUser(null)}
            >
              <div
                className="scada-panel w-full max-w-md border-t-4 border-t-amber-400 p-4 space-y-3"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="font-extrabold text-sm text-amber-400">
                  تعديل بيانات الحساب — ({editingUser.username})
                </div>
                <div>
                  <label className="block mb-1 text-slate-400">الاسم الوظيفي الكامل</label>
                  <input
                    value={editFull}
                    onChange={(e) => setEditFull(e.target.value)}
                    className="w-full px-3 py-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </div>

                <div>
                  <label className="block mb-1 text-slate-400">الدور الوظيفي والصلاحيات (٥ أدوار)</label>
                  <select
                    value={editRole}
                    onChange={(e) => setEditRole(e.target.value)}
                    disabled={editingUser.username === "admin"}
                    className="w-full px-3 py-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  >
                    {roles.map((r) => (
                      <option key={r.code} value={r.code}>
                        {r.name_ar}
                      </option>
                    ))}
                  </select>
                </div>

                {editErr && (
                  <div className="text-[11px] font-bold px-2 py-1.5 rounded border border-rose-400/50 bg-rose-500/10 text-rose-300 leading-6">
                    {editErr}
                  </div>
                )}

                <div className="flex gap-2 pt-2">
                  <button onClick={() => setEditingUser(null)} className="hmi-btn hmi-btn-neutral">
                    إلغاء
                  </button>
                  <button
                    disabled={editBusy}
                    onClick={async () => {
                      const payload: any = { full_name: editFull.trim(), role_code: editRole };
                      setEditErr(null);
                      setEditBusy(true);
                      try {
                        await apiPut(`/api/users/${editingUser.id}`, payload);
                        notify(`تم تحديث بيانات الحساب (${editingUser.username}) بنجاح`, "success");
                        setEditingUser(null);
                        reload();
                      } catch (e: any) {
                        // 2.9.3 — كان الطلب يفشل بلا أي رسالة: المودال يبقى مفتوحاً ولا شيء يحدث
                        setEditErr(String(e?.message || "تعذّر حفظ التعديلات"));
                      } finally {
                        setEditBusy(false);
                      }
                    }}
                    className="hmi-btn hmi-btn-amber"
                  >
                    {editBusy ? "جارٍ الحفظ…" : "حفظ التعديلات"}
                  </button>
                </div>
              </div>
            </div>
          )}

          {credentialUser && (
            <div className="fixed inset-0 z-[70] bg-black/75 flex items-center justify-center p-4" onClick={() => setCredentialUser(null)}>
              <form
                className="scada-panel w-full max-w-md border-t-4 border-t-amber-400 p-4 space-y-3"
                dir="rtl"
                onClick={(e) => e.stopPropagation()}
                onSubmit={async (e) => {
                  e.preventDefault();
                  setCredentialError(null);
                  if (credentialPassword !== credentialConfirm) {
                    setCredentialError("تأكيد كلمة المرور غير مطابق");
                    return;
                  }
                  setCredentialBusy(true);
                  try {
                    const result = await apiPost<{ username: string; sessions_revoked: boolean }>(
                      `/api/users/${credentialUser.id}/credentials`,
                      {
                        admin_current_password: currentUserRole === "admin" ? "" : adminCurrentPassword,
                        new_username: credentialUsername,
                        new_password: credentialPassword,
                        confirm_password: credentialConfirm,
                      },
                    );
                    const changedOwnAccount = credentialUser.id === currentUserId;
                    setCredentialUser(null);
                    setAdminCurrentPassword("");
                    setCredentialPassword("");
                    setCredentialConfirm("");
                    if (changedOwnAccount) {
                      notify("تم الحفظ وإغلاق الجلسة؛ سجّل الدخول بالبيانات الجديدة.", "success");
                      onLogout();
                    } else {
                      notify(`تم تحديث بيانات ${result.username} وإنهاء جميع جلساته.`, "success");
                      reload();
                    }
                  } catch (e: any) {
                    setCredentialError(String(e?.message || "تعذّر حفظ بيانات الدخول"));
                  } finally {
                    setCredentialBusy(false);
                  }
                }}
              >
                <div className="font-extrabold text-sm text-amber-400">تغيير كلمة مرور المستخدم</div>
                <div className="text-[10.5px] leading-5 text-slate-400">
                  بعد الحفظ تُغلق كل الجلسات المفتوحة لهذا الحساب. لن يتمكن أحد من الدخول إلا بالبيانات الجديدة.
                </div>
                <label className="block text-[11px]">
                  اسم المستخدم الحالي
                  <input value={credentialUser.username} readOnly dir="ltr" className="mt-1 w-full px-3 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54] opacity-70" />
                </label>
                {/* جلسة المدير الموثّقة تكفي — لا إعادة لكلمة المرور. لغير المدير (دفاعياً)
                    يبقى الحقل إلزامياً لأن الخادم يتحقق منه. */}
                {currentUserRole === "admin" ? (
                  <div className="text-[10.5px] leading-5 text-slate-400">
                    جلستك كمدير نظام موثّقة وفعّالة — لا حاجة لإعادة كلمة المرور.
                  </div>
                ) : (
                  <label className="block text-[11px]">
                    كلمة مرور المدير الحالية للتأكيد
                    <input type="password" value={adminCurrentPassword} onChange={(e) => setAdminCurrentPassword(e.target.value)} required autoComplete="current-password" dir="ltr" className="mt-1 w-full px-3 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]" />
                  </label>
                )}
                <label className="block text-[11px]">
                  اسم المستخدم الجديد
                  <input value={credentialUsername} onChange={(e) => setCredentialUsername(e.target.value)} required minLength={3} maxLength={50} dir="ltr" autoComplete="off" className="mt-1 w-full px-3 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]" />
                </label>
                <label className="block text-[11px]">
                  كلمة المرور الجديدة
                  <input type="password" value={credentialPassword} onChange={(e) => setCredentialPassword(e.target.value)} required minLength={12} autoComplete="new-password" dir="ltr" className="mt-1 w-full px-3 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]" />
                </label>
                <label className="block text-[11px]">
                  تأكيد كلمة المرور الجديدة
                  <input type="password" value={credentialConfirm} onChange={(e) => setCredentialConfirm(e.target.value)} required minLength={12} autoComplete="new-password" dir="ltr" className="mt-1 w-full px-3 py-2 rounded font-mono bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]" />
                </label>
                {credentialError && <div className="text-[11px] font-bold px-2 py-1.5 rounded border border-rose-400/50 bg-rose-500/10 text-rose-300">{credentialError}</div>}
                <div className="flex gap-2 pt-1">
                  <button type="button" onClick={() => setCredentialUser(null)} className="hmi-btn hmi-btn-neutral">إلغاء</button>
                  <button type="submit" disabled={credentialBusy} className="hmi-btn hmi-btn-amber flex-1">
                    {credentialBusy ? "جارٍ الحفظ…" : "حفظ الإعدادات وخروج الجلسات"}
                  </button>
                </div>
              </form>
            </div>
          )}

          {hasPerm("system.settings") && (
            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>سياسة الاحتفاظ والأرشفة (P2-2 · P2-9)</span>
                <Trash2 className="w-3.5 h-3.5 text-amber-400" />
              </div>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2 p-2.5 text-[11px]">
                <div className="p-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-200 dark:border-[#1E3146]">
                  <div className="text-slate-500">قاعدة التشغيل</div>
                  <div className="font-mono font-extrabold text-base text-amber-400">
                    {storage ? (storage.database_bytes / 1048576).toFixed(2) : "—"} MB
                  </div>
                </div>
                <div className="p-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-200 dark:border-[#1E3146]">
                  <div className="text-slate-500">ملفات النسخ والأرشيف</div>
                  <div className="font-mono font-extrabold text-base text-sky-400">
                    {storage ? storage.backups_count : "—"} ملف / {storage ? (storage.backups_bytes / 1048576).toFixed(1) : "—"} MB
                  </div>
                </div>
                <div className="p-2 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-200 dark:border-[#1E3146]">
                  <div className="text-slate-500">مدة الاحتفاظ بالحركات</div>
                  <div className="font-mono font-extrabold text-base text-emerald-400">
                    {storage ? `${storage.retention_months} شهر` : "—"}
                  </div>
                </div>
              </div>
              <div className="px-2.5 pb-2 flex flex-wrap items-center gap-2">
                <button
                  disabled={retentionBusy}
                  onClick={async () => {
                    const next = (settingsMap["retention_auto_enabled"] || "false").toLowerCase() === "true" ? "false" : "true";
                    setRetentionBusy(true);
                    try {
                      await apiPut("/api/settings", { settings: { retention_auto_enabled: next } });
                      setSettingsMap({ ...settingsMap, retention_auto_enabled: next });
                      notify(
                        next === "true"
                          ? "تشغيل الأرشفة الآلية: مرة كل 30 يوماً — أرشفة الحركات القديمة وحذف النسخ الزائدة"
                          : "إيقاف الأرشفة الآلية — الحذف اليدوي يبقى متاحاً",
                        next === "true" ? "success" : "info",
                      );
                    } catch (e: any) {
                      notify(e.message, "error");
                    } finally {
                      setRetentionBusy(false);
                    }
                  }}
                  className={`hmi-btn ${(settingsMap["retention_auto_enabled"] || "false").toLowerCase() === "true" ? "hmi-btn-amber" : "hmi-btn-neutral"} py-1 px-2`}
                  title="عند التشغيل: أرشفة تلقائية للحركات الأقدم من مدة الاحتفاظ مرة كل 30 يوماً، مع حذف ملفات النسخ الزائدة"
                >
                  الأرشفة الآلية: {(settingsMap["retention_auto_enabled"] || "false").toLowerCase() === "true" ? "مُفعّلة" : "متوقفة"}
                </button>
                <button
                  disabled={retentionBusy}
                  onClick={async () => {
                    setRetentionBusy(true);
                    try {
                      const res = await apiPost<any>("/api/system/retention/purge", { dry_run: true });
                      notify(res.message_ar, "info");
                    } catch (e: any) {
                      notify(e.message, "error");
                    } finally {
                      setRetentionBusy(false);
                    }
                  }}
                  className="hmi-btn hmi-btn-neutral py-1 px-2"
                >
                  معاينة الأرشفة
                </button>
                <button
                  disabled={retentionBusy}
                  onClick={() =>
                    confirmCmd(
                      "أرشفة وحذف الحركات القديمة",
                      "سيُكتب أرشيف مضغوط (jsonl.gz) داخل مجلد النسخ أولاً ثم تُحذف الحركات القديمة من قاعدة التشغيل. الفواتير والقيود وسجل المراجعة لا تُمس مطلقاً.",
                      async () => {
                        setRetentionBusy(true);
                        try {
                          const res = await apiPost<any>("/api/system/retention/purge", { dry_run: false });
                          notify(res.message_ar, "success");
                          reload();
                        } catch (e: any) {
                          notify(e.message, "error");
                        } finally {
                          setRetentionBusy(false);
                        }
                      }
                    )
                  }
                  className="hmi-btn hmi-btn-stop py-1 px-2"
                >
                  أرشفة وحذف القديم
                </button>
                <button
                  disabled={retentionBusy}
                  onClick={async () => {
                    setRetentionBusy(true);
                    try {
                      const res = await apiPost<any>("/api/system/backups/prune", { keep: 30, dry_run: false });
                      notify(res.message_ar, "success");
                      reload();
                    } catch (e: any) {
                      notify(e.message, "error");
                    } finally {
                      setRetentionBusy(false);
                    }
                  }}
                  className="hmi-btn hmi-btn-neutral py-1 px-2"
                >
                  تنظيف النسخ القديمة (إبقاء 30)
                </button>
                <span className="text-[10px] text-slate-500">
                  الفواتير · القيود · المرتجعات · سجل المراجعة محمية ولا تُحذف بالاحتفاظ
                </span>
              </div>
            </div>
          )}
        </div>
      )}

      {/* 0. FACTORY IDENTITY — المصدر الوحيد لترويسة كل الأوراق المطبوعة */}
      {subTab === "identity" && hasPerm("system.settings") && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>بيانات المصنع والترويسة</span>
              <Building2 className="w-3.5 h-3.5 text-amber-400" />
            </div>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                try {
                  await apiPut("/api/settings", { settings: settingsMap });
                  notify("تم حفظ بيانات المصنع — ستظهر في ترويسة كل الأوراق المطبوعة", "success");
                  reload();
                } catch (err: any) {
                  notify(err.message, "error");
                }
              }}
              className="p-3 space-y-2.5 text-xs"
            >
              <div className="text-[10.5px] leading-relaxed text-slate-500">
                هذه البيانات هي هوية صاحب النشاط، وهي المصدر الوحيد لترويسة كل ورقة: كشوف الحساب،
                الفواتير، أوامر التشغيل، أذون التسليم والاستلام، سندات التحصيل والصرف، وكل التقارير —
                وكذلك ترويسة كل شاشة وترويسة الطباعة (Ctrl+P). لا يكتب النظام أي بيانات من عنده،
                وما تكتبه هنا هو ما يُطبع.
              </div>
              {[
                ["factory_name_ar", "اسم المصنع (عربي)", "يُطبع حرفياً في ترويسة كل الأوراق — اتركه فارغاً ليظهر «المصنع»"],
                ["factory_name_en", "اسم المصنع (إنجليزي)", "السطر الإنجليزي أسفل الاسم العربي"],
                ["factory_address", "العنوان", "يظهر في الفواتير والتقارير وكشوف الحساب"],
                ["factory_phone", "الهاتف", "هاتف المصنع كما يُطبع للعميل"],
                ["factory_tax_id", "الرقم الضريبي / السجل التجاري", "يُطبع بجوار العنوان في كل مستند مالي"],
                ["currency_symbol", "رمز العملة", "مثال: ج.م — يظهر في كل الأرقام المالية"],
              ].map(([key, label, hint]) => (
                <Labeled key={key} label={label} hint={hint}>
                  <input
                    value={settingsMap[key] ?? ""}
                    onChange={(e) => setSettingsMap({ ...settingsMap, [key]: e.target.value })}
                    placeholder={key === "factory_name_ar" ? "مصنع النور" : ""}
                    className="w-full px-2.5 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                  />
                </Labeled>
              ))}
              <div className="flex items-center gap-2 pt-1">
                <button type="submit" className="hmi-btn hmi-btn-start">
                  حفظ بيانات المصنع
                </button>
                <button
                  type="button"
                  onClick={() =>
                    showInAppDocument({
                      title: "معاينة ترويسة المستندات",
                      subtitle: "نموذج فاتورة بيع بالبيانات الحالية بعد الحفظ",
                      url: "/api/documents/customer-statement/1",
                      filename: "letterhead-preview.html",
                    })
                  }
                  className="hmi-btn hmi-btn-neutral"
                >
                  <Printer className="w-3.5 h-3.5" /> معاينة الترويسة
                </button>
              </div>
            </form>
          </div>

          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>معاينة حيّة للترويسة</span>
              <FileText className="w-3.5 h-3.5 text-sky-400" />
            </div>
            <div className="p-3">
              <div className="rounded-lg bg-white p-3 border border-slate-300">
                <div className="flex items-center justify-between gap-3 border-b-[3px] border-[#FFB703] pb-2" dir="rtl">
                  <div className="flex items-center gap-2.5">
                    {/* هوية المصنع فقط: لا شعار للمطوّر ولا اسمه ولا هاتفه في ترويسة الورقة */}
                    <div>
                      <div className="text-[13px] font-extrabold text-[#023047]">
                        {settingsMap["factory_name_ar"]?.trim() || "المصنع"}
                      </div>
                      {settingsMap["factory_name_en"]?.trim() && (
                        <div className="text-[10px] text-[#023047]">{settingsMap["factory_name_en"]}</div>
                      )}
                      <div className="text-[9.5px] text-slate-500">
                        {[settingsMap["factory_address"], settingsMap["factory_phone"]].filter((v) => v?.trim()).join(" · ") ||
                          "العنوان والهاتف يظهران هنا بعد إدخالهما"}
                        {settingsMap["factory_tax_id"]?.trim()
                          ? ` · الرقم الضريبي: ${settingsMap["factory_tax_id"]}`
                          : ""}
                      </div>
                    </div>
                  </div>
                  <div className="text-left">
                    <div className="text-[13px] font-extrabold text-[#0F172A]">فاتورة بيع</div>
                    <div className="text-[9.5px] text-slate-500">INV-2026-0001 · عميل نموذجي</div>
                  </div>
                </div>
                <div className="mt-2 space-y-1">
                  {[0, 1, 2].map((i) => (
                    <div key={i} className="h-2 rounded bg-slate-200" style={{ width: `${92 - i * 12}%` }} />
                  ))}
                </div>
                <div className="mt-2 pt-1.5 border-t border-slate-300 flex items-center justify-between gap-2 text-[8px] text-slate-500">
                  <span className="flex items-center gap-1.5">
                    <img src={PLUTO_GROUP_MARK_URL} alt="PLUTO GROUP" className="w-3 h-3 object-contain" />
                    <span dir="ltr" className="font-mono">{PLUTO_CREDIT_LINE}</span>
                  </span>
                  <span className="tel-ltr font-mono text-[#023047]">
                    <Phone className="w-2.5 h-2.5" aria-hidden="true" />
                    <span>{PLUTO_SALES_PHONE_DISPLAY}</span>
                  </span>
                </div>
              </div>
              <div className="mt-2 text-[10px] text-slate-500 leading-relaxed">
                هذه معاينة فورية لما سيُطبع. بعد الحفظ، افتح أي مستند من الشاشات — ستجد نفس الترويسة حرفياً.
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 4. PLANT SETTINGS, OIL CALIBRATION & SHA-256 DATABASE BACKUP */}
      {subTab === "backup" && (
        <div className="space-y-3">
          {/* ===== معايرة طلمبة الزيت: لتر/ثانية ← ثواني PLC + تأخير بدء الرش ===== */}
          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>معايرة طلمبة الزيت وتأخير بدء الرش (للمهندس فقط)</span>
              <span className="text-[10.5px] font-normal opacity-80">
                {oilCfg.updated_at ? `آخر معايرة: ${oilCfg.updated_at} — ${oilCfg.updated_by}` : "لم تُعاير بعد"}
              </span>
            </div>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                const lps = Number(oilCfg.oil_pump_lps);
                if (!(lps > 0)) {
                  notify("معدل الطلمبة يجب أن يكون أكبر من صفر لتر/ثانية", "error");
                  return;
                }
                setOilBusy(true);
                try {
                  const res = await apiPost<any>("/api/plc/oil-pump", {
                    oil_pump_lps: lps,
                    oil_start_delay_s: Number(oilCfg.oil_start_delay_s || 0),
                    oil_density_kg_l: Number(oilCfg.oil_density_kg_l || 0.92),
                    manual_add_tolerance_kg: Number(oilCfg.manual_add_tolerance_kg || 0),
                    sample_liters: Number(oilCfg.sample_liters || 0),
                  });
                  notify(res.message_ar || "تم حفظ المعايرة", "success");
                  reload();
                } catch (e2: any) {
                  notify(e2?.message || "تعذّر حفظ المعايرة", "error");
                } finally {
                  setOilBusy(false);
                }
              }}
              className="p-3 grid grid-cols-1 md:grid-cols-2 xl:grid-cols-5 gap-2.5 items-end"
            >
              <div>
                <label className="block mb-1 text-slate-400">معدل الطلمبة (لتر/ثانية)</label>
                <input
                  type="number"
                  dir="ltr"
                  step="0.01"
                  min="0.01"
                  value={oilCfg.oil_pump_lps}
                  onChange={(e) => setOilCfg({ ...oilCfg, oil_pump_lps: e.target.value })}
                  className="field-input numeric w-full"
                  title="من شهادة معايرة الطلمبة: كم لتر تضخ في الثانية"
                />
              </div>
              <div>
                <label className="block mb-1 text-slate-400">تأخير بدء الرش بعد بدء الخلط (ثانية)</label>
                <input
                  type="number"
                  dir="ltr"
                  step="1"
                  min="0"
                  value={oilCfg.oil_start_delay_s}
                  onChange={(e) => setOilCfg({ ...oilCfg, oil_start_delay_s: e.target.value })}
                  className="field-input numeric w-full"
                />
              </div>
              <div>
                <label className="block mb-1 text-slate-400">كثافة الزيت (كجم/لتر)</label>
                <input
                  type="number"
                  dir="ltr"
                  step="0.01"
                  min="0.3"
                  max="1.5"
                  value={oilCfg.oil_density_kg_l}
                  onChange={(e) => setOilCfg({ ...oilCfg, oil_density_kg_l: e.target.value })}
                  className="field-input numeric w-full"
                  title="تُستخدم لتحويل كمية الزيت من كيلوجرام إلى لتر"
                />
              </div>
              <div>
                <label className="block mb-1 text-slate-400">تسامح تحقق الإضافة اليدوية (± كجم)</label>
                <input
                  type="number"
                  dir="ltr"
                  step="0.1"
                  min="0"
                  value={oilCfg.manual_add_tolerance_kg}
                  onChange={(e) => setOilCfg({ ...oilCfg, manual_add_tolerance_kg: e.target.value })}
                  className="field-input numeric w-full"
                  title="إذا خرج الوزن المرصود عن هذا التسامح لا تُعتمد الإضافة اليدوية"
                />
              </div>
              <div>
                <label className="block mb-1 text-slate-400">كمية تجريبية (لتر)</label>
                <input
                  type="number"
                  dir="ltr"
                  step="0.1"
                  min="0"
                  value={oilCfg.sample_liters}
                  onChange={(e) => setOilCfg({ ...oilCfg, sample_liters: e.target.value })}
                  className="field-input numeric w-full"
                />
              </div>
              <div className="md:col-span-2 xl:col-span-5 flex flex-wrap items-center gap-3">
                <div className="font-mono text-[12px] px-2.5 py-1.5 rounded-lg" style={{ background: "color-mix(in srgb, var(--ok) 12%, transparent)", border: "1px solid color-mix(in srgb, var(--ok) 40%, var(--line))" }}>
                  {Number(oilCfg.oil_pump_lps) > 0 && Number(oilCfg.sample_liters) > 0 ? (
                    <>
                      {Number(oilCfg.sample_liters).toFixed(1)} لتر ←{" "}
                      <b>{Math.ceil(Number(oilCfg.sample_liters) / Number(oilCfg.oil_pump_lps))}</b> ثانية
                      يُرسَل إلى PLC
                    </>
                  ) : (
                    "أدخل معدل الطلمبة والكمية التجريبية لرؤية الثواني"
                  )}
                </div>
                <button type="submit" disabled={oilBusy} className="hmi-btn hmi-btn-start py-1.5 px-3">
                  {oilBusy ? "جارٍ الحفظ…" : "حفظ المعايرة وإرسال المدد إلى PLC"}
                </button>
                <span className="text-[10.5px] text-slate-500">
                  المشغّل لا يعدّل هذه الأرقام — يرى فقط «X لتر وسيستغرق Y ثانية» في تفاصيل أمر الشغل.
                </span>
              </div>
            </form>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          <div className="scada-panel">
            <div className="scada-panel-header">إعدادات المصنع العامة والحدود التشغيلية</div>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                await apiPut("/api/settings", { settings: settingsMap });
                notify("تم حفظ إعدادات المصنع وتوثيقها في سجل التدقيق", "success");
                reload();
              }}
              className="p-3 space-y-2.5"
            >
              <div className="text-[10.5px] text-slate-500 leading-relaxed">
                إعدادات تشغيلية متقدمة (معايرة الزيت، النسخ الاحتياطي، حدود القراءات). بيانات المصنع
                والترويسة لها تبويب مستقل: «بيانات المصنع».
              </div>
              {settings.filter((s) => !IDENTITY_SETTING_KEYS.includes(s.key)).map((s) => (
                <div key={s.key}>
                  <label className="block mb-1 text-slate-400">
                    {s.description_ar || s.key} <code className="font-mono text-amber-400">({s.key})</code>
                  </label>
                  {s.key === "pricing_policy" ? (
                    <select
                      disabled={!hasPerm("system.settings")}
                      value={settingsMap[s.key] ?? "REFERENCE"}
                      onChange={(e) => setSettingsMap({ ...settingsMap, [s.key]: e.target.value })}
                      className="w-full px-2.5 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    >
                      <option value="REFERENCE">REFERENCE — السعر المرجعي للخامة (الافتراضي)</option>
                      <option value="HIGHEST">HIGHEST — أعلى سعر إذن استلام معتمد</option>
                      <option value="AVERAGE">AVERAGE — المتوسط المرجّح لتكلفة المخزون</option>
                      <option value="MANUAL">MANUAL — سعر يدوي لكل سطر تركيبة</option>
                    </select>
                  ) : (
                    <input
                      disabled={!hasPerm("system.settings")}
                      value={settingsMap[s.key] ?? ""}
                      onChange={(e) => setSettingsMap({ ...settingsMap, [s.key]: e.target.value })}
                      className="w-full px-2.5 py-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                    />
                  )}
                </div>
              ))}
              {hasPerm("system.settings") && (
                <button type="submit" className="hmi-btn hmi-btn-start">
                  حفظ الإعدادات
                </button>
              )}
            </form>
          </div>

          {hasPerm("system.settings") && (
            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>النسخ الاحتياطي والاستعادة لقاعدة البيانات (SHA-256 Verified)</span>
                <button
                  onClick={async () => {
                    const res = await apiPost("/api/backups", { label: "manual" });
                    notify(`تم إنشاء النسخة الاحتياطية: ${res.filename}`, "success");
                    reload();
                  }}
                  className="hmi-btn hmi-btn-amber py-1 px-2.5"
                >
                  + نسخة احتياطية فورية
                </button>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="bg-[#032E47] text-white">
                    <tr>
                      <th className="px-3 py-2 text-right">ملف النسخة</th>
                      <th className="px-3 py-2 text-right">الحجم</th>
                      <th className="px-3 py-2 text-right">إجراء</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-[#1E3146]">
                    {backups.map((b) => (
                      <tr key={b.filename}>
                        <td className="px-3 py-2 font-mono font-bold">{b.filename}</td>
                        <td className="px-3 py-2 font-mono">{(b.size_bytes / 1024).toFixed(1)} KB</td>
                        <td className="px-3 py-2">
                          <button
                            onClick={() =>
                              confirmCmd(
                                `استعادة قاعدة البيانات من ${b.filename}`,
                                "سيفحص النظام البصمة الرقمية SHA-256 وسلامة SQLite ويأخذ نسخة أمان قبل الاستعادة. هل تؤكد المتابعة؟",
                                async () => {
                                  await apiPost("/api/backups/restore", { filename: b.filename });
                                  notify("تمت استعادة قاعدة البيانات بنجاح", "success");
                                  reload();
                                }
                              )
                            }
                            className="hmi-btn hmi-btn-stop py-1 px-2"
                          >
                            استعادة
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          </div>
        </div>
      )}

      {subTab === "sites" && hasPerm("system.settings") && (
        <SitesView hasPerm={hasPerm} notify={notify} />
      )}

    </div>
  );
};
