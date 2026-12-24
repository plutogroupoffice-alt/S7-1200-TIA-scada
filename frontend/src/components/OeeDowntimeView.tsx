import React, { useEffect, useState } from "react";
import { useLiveRefresh } from "../useLiveRefresh";
import { Activity, Gauge, Printer, Timer, Wrench } from "lucide-react";
import { apiGet, apiPost, getAuthToken } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { numLocale } from "../format";

interface Props {
  hasPerm: (code: string) => boolean;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd: (title: string, desc: string, fn: () => Promise<void>) => void;
}

const CATEGORIES: Array<[string, string]> = [
  ["UNPLANNED", "توقف غير مخطط (عطل)"],
  ["SETUP", "تغيير تركيبة/ضبط"],
  ["MATERIAL", "انتظار خامات"],
  ["QUALITY", "توقف جودة"],
  ["PLANNED", "توقف مخطط"],
  ["NO_DEMAND", "لا يوجد طلب"],
];

const todayStr = () => new Date().toISOString().slice(0, 10);
const shiftDays = (n: number) => {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return d.toISOString().slice(0, 10);
};

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v}%`);

const Gauge_: React.FC<{ label: string; value: number; tone: string }> = ({ label, value, tone }) => (
  <div className="scada-panel p-2.5">
    <div className="text-[10.5px] text-slate-500">{label}</div>
    <div className={`font-mono font-extrabold text-2xl ${tone}`}>{value}%</div>
    <div className="mt-1 h-1.5 rounded bg-slate-200 dark:bg-[#0B131D] overflow-hidden">
      <div
        className={`h-full ${tone.replace("text-", "bg-")}`}
        style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
      />
    </div>
  </div>
);

export const OeeDowntimeView: React.FC<Props> = ({ hasPerm, notify }) => {
  const canLog = hasPerm("equipment.manage") || hasPerm("scada.control") || hasPerm("system.settings");
  const [from, setFrom] = useState(shiftDays(6));
  const [to, setTo] = useState(todayStr());
  const [oee, setOee] = useState<any>(null);
  const [events, setEvents] = useState<any[]>([]);
  const [pm, setPm] = useState<any>(null);
  const [equipment, setEquipment] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);

  const [reason, setReason] = useState("");
  const [category, setCategory] = useState("UNPLANNED");
  const [minutes, setMinutes] = useState("");
  const [equipId, setEquipId] = useState("");

  const reload = async () => {
    try {
      const [o, d, p, eq] = await Promise.all([
        apiGet<any>(`/api/oee?date_from=${from}&date_to=${to}`),
        apiGet<any[]>(`/api/downtime?date_from=${from}&date_to=${to}&limit=100`).catch(() => []),
        apiGet<any>("/api/maintenance/pm-due").catch(() => null),
        apiGet<any[]>("/api/equipment").catch(() => []),
      ]);
      setOee(o);
      setEvents(d);
      setPm(p);
      setEquipment(eq);
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // تحديث لحظي لكل الأجهزة: أي عملية في «OEE والتوقفات» تظهر هنا بلا Refresh
  useLiveRefresh(() => { void reload(); }, ["/api/oee", "/api/downtime"]);

  const logStop = async () => {
    if (!reason.trim() || !Number(minutes)) {
      notify("السبب ومدة التوقف بالدقائق مطلوبان — توقف بلا سبب لا يُحتسب", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/downtime", {
        reason: reason.trim(),
        category,
        minutes: Number(minutes),
        equipment_id: equipId ? Number(equipId) : null,
      });
      notify(res.message_ar, "success");
      if (res.maintenance_record) {
        notify(`فُتح أمر صيانة تصحيحية ${res.maintenance_record} آلياً لهذا التوقف`, "info");
      }
      setReason("");
      setMinutes("");
      await reload();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1">
          <span className="text-[10.5px] text-slate-500">من</span>
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)}
            className="p-1 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
        </label>
        <label className="flex items-center gap-1">
          <span className="text-[10.5px] text-slate-500">إلى</span>
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)}
            className="p-1 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
        </label>
        <button onClick={reload} className="hmi-btn hmi-btn-amber py-1 px-2">
          <Activity className="w-3.5 h-3.5" /> احسب OEE
        </button>
        <button
          onClick={() =>
            showInAppDocument({
              title: "تقرير كفاءة المعدات الشاملة (OEE)",
              subtitle: `من ${from} إلى ${to} — مبني على التوقفات والباتشات الفعلية`,
              url: `/api/oee/print?date_from=${from}&date_to=${to}&token=${encodeURIComponent(getAuthToken() || "")}`,
              filename: "PLUTO_oee.html",
            })
          }
          className="hmi-btn hmi-btn-neutral py-1 px-2"
        >
          <Printer className="w-3.5 h-3.5" /> طباعة
        </button>
        {oee && <span className="text-[10.5px] text-slate-500">{oee.oee_ar}</span>}
      </div>

      {oee && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          <Gauge_ label="الإتاحية Availability" value={oee.availability_pct} tone="text-sky-400" />
          <Gauge_ label="الأداء Performance" value={oee.performance_pct} tone="text-amber-400" />
          <Gauge_ label="الجودة Quality" value={oee.quality_pct} tone="text-emerald-400" />
          <Gauge_
            label="OEE الإجمالي"
            value={oee.oee_pct}
            tone={oee.oee_pct >= 70 ? "text-emerald-400" : oee.oee_pct >= 50 ? "text-amber-400" : "text-rose-400"}
          />
        </div>
      )}

      {oee && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
          {[
            { l: "الوقت المخطط (دقيقة)", v: oee.planned_minutes },
            { l: "وقت الفقد (دقيقة)", v: oee.loss_minutes },
            { l: "وقت التشغيل (دقيقة)", v: oee.run_minutes },
            { l: "إنتاج (كجم)", v: oee.total_kg },
            { l: "سليم داخل التسامح (كجم)", v: oee.good_kg },
          ].map((k) => (
            <div key={k.l} className="scada-panel p-2">
              <div className="text-[10px] text-slate-500">{k.l}</div>
              <div className="font-mono font-bold text-sm">{Number(k.v).toLocaleString(numLocale())}</div>
            </div>
          ))}
        </div>
      )}

      <div className="space-y-3">
        <div className="scada-panel">
          <div className="scada-panel-header">
            <span>تسجيل توقف</span>
            <Timer className="w-3.5 h-3.5 text-rose-400" />
          </div>
          <div className="p-2.5 space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <select value={category} onChange={(e) => setCategory(e.target.value)}
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                {CATEGORIES.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <input value={minutes} onChange={(e) => setMinutes(e.target.value)} placeholder="المدة (دقيقة)"
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
            </div>
            <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="سبب التوقف (إلزامي)"
              className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
            <select value={equipId} onChange={(e) => setEquipId(e.target.value)}
              className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
              <option value="">— بدون معدة محددة —</option>
              {equipment.map((e: any) => <option key={e.id} value={e.id}>{e.name_ar}</option>)}
            </select>
            <div className="flex items-center gap-2">
              <button disabled={busy || !canLog} onClick={logStop} className="hmi-btn hmi-btn-amber py-1 px-2">
                <Timer className="w-3.5 h-3.5" /> تسجيل
              </button>
              <span className="text-[10px] text-slate-500">
                أي عطل يتجاوز {oee?.loss_minutes >= 0 ? "حد الصيانة المضبوط" : "الحد"} يفتح أمر صيانة تصحيحية آلياً
              </span>
            </div>
          </div>
        </div>

        <div className="scada-panel">
          <div className="scada-panel-header">
            <span>شجرة الفقد حسب التصنيف</span>
            <Gauge className="w-3.5 h-3.5 text-amber-400" />
          </div>
          <div className="p-2.5 space-y-1">
            {(oee?.downtime_by_category || []).map((c: any) => (
              <div key={c.category}>
                <div className="flex justify-between text-[10.5px]">
                  <span>{c.category_ar}</span>
                  <span className="font-mono">
                    {c.minutes} د · {c.share_pct}%
                  </span>
                </div>
                <div className="h-1.5 rounded bg-slate-200 dark:bg-[#0B131D] overflow-hidden">
                  <div className="h-full bg-rose-400" style={{ width: `${c.share_pct}%` }} />
                </div>
              </div>
            ))}
            {(!oee || oee.downtime_by_category.length === 0) && (
              <div className="text-slate-500 text-[10.5px]">لا توقفات مسجلة في الفترة</div>
            )}
          </div>
        </div>
      </div>

      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span>أحداث التوقف</span>
          <Timer className="w-3.5 h-3.5 text-slate-400" />
        </div>
        <table className="w-full text-[11px]">
          <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
            <tr>
              <th className="p-1.5 text-right">الحدث</th>
              <th className="p-1.5 text-right">التصنيف</th>
              <th className="p-1.5 text-right">السبب</th>
              <th className="p-1.5 text-right">البداية</th>
              <th className="p-1.5 text-right">الدقائق</th>
              <th className="p-1.5 text-right">المعدة</th>
              <th className="p-1.5 text-right">صيانة</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                <td className="p-1.5 font-mono">{e.event_number}</td>
                <td className="p-1.5">{e.category_ar}</td>
                <td className="p-1.5">{e.reason}</td>
                <td className="p-1.5 font-mono">{e.started_at}</td>
                <td className="p-1.5 font-mono">{e.minutes ?? (e.open ? "مفتوح" : "—")}</td>
                <td className="p-1.5 text-slate-400">{e.equipment || "—"}</td>
                <td className="p-1.5 font-mono text-amber-300">{e.maintenance_record_id ? "✓" : "—"}</td>
              </tr>
            ))}
            {events.length === 0 && (
              <tr>
                <td colSpan={7} className="p-3 text-center text-slate-500">لا توقفات في الفترة المحددة</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span>الصيانة الوقائية المستحقة (ساعات تشغيل فعلية)</span>
          <Wrench className="w-3.5 h-3.5 text-amber-400" />
        </div>
        <table className="w-full text-[11px]">
          <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
            <tr>
              <th className="p-1.5 text-right">الكود</th>
              <th className="p-1.5 text-right">المعدة</th>
              <th className="p-1.5 text-right">الفاصل (س:د)</th>
              <th className="p-1.5 text-right">منذ آخر صيانة (س:د)</th>
              <th className="p-1.5 text-right">المتبقي (س:د)</th>
              <th className="p-1.5 text-right">الاستهلاك</th>
              <th className="p-1.5 text-right">الحالة</th>
            </tr>
          </thead>
          <tbody>
            {(pm?.items || []).map((r: any) => (
              <tr key={r.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                <td className="p-1.5 font-mono">{r.code}</td>
                <td className="p-1.5">{r.name}</td>
                <td className="p-1.5 font-mono" dir="ltr" title={`${r.interval_hours} ساعة`}>
                  {Math.floor(Number(r.interval_hours || 0))}:
                  {String(Math.floor((Number(r.interval_hours || 0) % 1) * 60)).padStart(2, "0")}
                </td>
                <td className="p-1.5 font-mono" dir="ltr" title="ساعة:دقيقة">
                  {r.hm_since_maintenance ?? r.hours_since_maintenance}
                </td>
                <td className={`p-1.5 font-mono ${Number(r.remaining_minutes ?? 0) <= 0 ? "text-rose-300" : ""}`} dir="ltr">
                  {r.hm_remaining ?? r.remaining_hours}
                </td>
                <td className="p-1.5 font-mono">{r.usage_pct}%</td>
                <td className={`p-1.5 ${r.status === "OVERDUE" ? "text-rose-300" : "text-amber-300"}`}>
                  {r.status_ar}
                </td>
              </tr>
            ))}
            {(!pm || pm.items.length === 0) && (
              <tr>
                <td colSpan={7} className="p-3 text-center text-emerald-400">
                  كل المعدات داخل ميعاد الصيانة الوقائية
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
