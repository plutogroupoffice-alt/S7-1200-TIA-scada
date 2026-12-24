import React, { useEffect, useState } from "react";
import { Building2, CheckCircle2, MapPin, Plus } from "lucide-react";
import { apiGet, apiPost, apiPut } from "../api";

interface Props {
  hasPerm: (code: string) => boolean;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
}

export const SitesView: React.FC<Props> = ({ hasPerm, notify }) => {
  const canManage = hasPerm("system.settings");
  const [rows, setRows] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [address, setAddress] = useState("");
  const [phone, setPhone] = useState("");
  const [taxId, setTaxId] = useState("");

  const reload = async () => {
    try {
      const summary = await apiGet<any>("/api/sites/summary");
      setRows(summary.sites || []);
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const create = async () => {
    if (!name.trim()) {
      notify("اسم الموقع مطلوب", "error");
      return;
    }
    setBusy(true);
    try {
      const s = await apiPost<any>("/api/sites", {
        name: name.trim(),
        code: code.trim() || null,
        address: address.trim() || null,
        phone: phone.trim() || null,
        tax_id: taxId.trim() || null,
      });
      notify(`أُضيف الموقع ${s.name} (${s.code})`, "success");
      setName("");
      setCode("");
      setAddress("");
      setPhone("");
      setTaxId("");
      await reload();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const makeDefault = async (site: any) => {
    setBusy(true);
    try {
      await apiPost(`/api/sites/${site.id}/default`);
      notify(`أصبح «${site.name}» الموقع الافتراضي لكل المستندات الجديدة`, "success");
      await reload();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const toggleActive = async (site: any) => {
    setBusy(true);
    try {
      await apiPut(`/api/sites/${site.id}`, { is_active: !site.is_active });
      notify(site.is_active ? "أُوقف الموقع" : "أُعيد تشغيل الموقع", "success");
      await reload();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 text-xs">
      <div className="scada-panel">
        <div className="scada-panel-header">
          <span>إضافة موقع / فرع</span>
          <Building2 className="w-3.5 h-3.5 text-amber-400" />
        </div>
        <div className="p-2.5 grid grid-cols-2 md:grid-cols-6 gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="اسم الموقع"
            className="col-span-2 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="كود (SITE-02)"
            className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
          <input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="العنوان"
            className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
          <input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="الهاتف"
            className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
          <input value={taxId} onChange={(e) => setTaxId(e.target.value)} placeholder="الرقم الضريبي"
            className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
          <button disabled={busy || !canManage} onClick={create} className="col-span-2 hmi-btn hmi-btn-amber py-1.5 px-3">
            <Plus className="w-3.5 h-3.5" /> إضافة الموقع
          </button>
          <div className="col-span-4 text-[10.5px] text-slate-500 self-center">
            المستندات الجديدة (أوامر تشغيل، استلامات، تسليمات، فواتير، توقفات) تُوسم بالموقع الافتراضي وتظهر في تقرير المواقع —
            الدفاتر وسجل المراجعة يبقيان موحّدين للمنشأة كلها.
          </div>
        </div>
      </div>

      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span>المواقع والمستندات المرتبطة</span>
          <MapPin className="w-3.5 h-3.5 text-sky-400" />
        </div>
        <table className="w-full text-[11px]">
          <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
            <tr>
              <th className="p-1.5 text-right">الكود</th>
              <th className="p-1.5 text-right">الموقع</th>
              <th className="p-1.5 text-right">العنوان</th>
              <th className="p-1.5 text-right">الهاتف</th>
              <th className="p-1.5 text-right">أوامر تشغيل</th>
              <th className="p-1.5 text-right">باتشات</th>
              <th className="p-1.5 text-right">استلامات</th>
              <th className="p-1.5 text-right">تسليمات</th>
              <th className="p-1.5 text-right">فواتير</th>
              <th className="p-1.5 text-right">الحالة</th>
              <th className="p-1.5 text-right">إجراء</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr key={s.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                <td className="p-1.5 font-mono">{s.code}</td>
                <td className="p-1.5">
                  {s.name}
                  {s.is_default && (
                    <span className="ms-1 text-[9px] px-1 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/40">
                      افتراضي
                    </span>
                  )}
                </td>
                <td className="p-1.5 text-slate-400">{s.address || "—"}</td>
                <td className="p-1.5 font-mono text-slate-400">{s.phone || "—"}</td>
                <td className="p-1.5 font-mono">{s.work_orders}</td>
                <td className="p-1.5 font-mono">{s.batches}</td>
                <td className="p-1.5 font-mono">{s.receipts}</td>
                <td className="p-1.5 font-mono">{s.deliveries}</td>
                <td className="p-1.5 font-mono">{s.invoices}</td>
                <td className={`p-1.5 ${s.is_active ? "text-emerald-300" : "text-slate-500"}`}>
                  {s.is_active ? "نشط" : "موقوف"}
                </td>
                <td className="p-1.5">
                  {canManage && (
                    <div className="flex items-center gap-1">
                      {!s.is_default && (
                        <button disabled={busy} onClick={() => makeDefault(s)} className="hmi-btn hmi-btn-amber py-0.5 px-1.5">
                          <CheckCircle2 className="w-3 h-3" /> اجعله افتراضياً
                        </button>
                      )}
                      <button disabled={busy} onClick={() => toggleActive(s)} className="hmi-btn hmi-btn-neutral py-0.5 px-1.5">
                        {s.is_active ? "إيقاف" : "تشغيل"}
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td colSpan={11} className="p-3 text-center text-slate-500">
                  لا مواقع مسجلة — يُنشأ الموقع الرئيسي تلقائياً عند أول تشغيل
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
