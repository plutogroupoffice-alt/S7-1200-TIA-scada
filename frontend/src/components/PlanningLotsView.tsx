import React, { useEffect, useState } from "react";
import { useLiveRefresh } from "../useLiveRefresh";
import { AlertTriangle, CalendarClock, ClipboardList, Printer, ShieldCheck, Truck } from "lucide-react";
import { apiGet, apiPost, getAuthToken } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { numLocale } from "../format";

interface Props {
  mode: "mrp" | "lots";
  hasPerm: (code: string) => boolean;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd: (title: string, desc: string, fn: () => Promise<void>) => void;
}

const num = (v: number | null | undefined, digits = 3) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString(numLocale(), { maximumFractionDigits: digits, minimumFractionDigits: 0 });

const money = (v: number | null | undefined) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const STATUS_TONE: Record<string, string> = {
  SHORTAGE: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  BUY: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  COVERED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
};

const LOT_TONE: Record<string, string> = {
  ACTIVE: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  QUARANTINE: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  EXPIRED: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  EXHAUSTED: "bg-slate-500/15 text-slate-400 border-slate-500/40",
};

const Badge: React.FC<{ tone: string; label: string }> = ({ tone, label }) => (
  <span className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-bold ${tone}`}>{label}</span>
);

export const PlanningLotsView: React.FC<Props> = ({ mode, hasPerm, notify, confirmCmd }) => {
  const canPlan = hasPerm("workorder.manage") || hasPerm("inventory.manage");
  const canQuality = hasPerm("inventory.manage") || hasPerm("recipe.manage") || hasPerm("system.settings");
  const [busy, setBusy] = useState(false);
  const [plan, setPlan] = useState<any>(null);
  const [reservations, setReservations] = useState<any>(null);
  const [lots, setLots] = useState<any[]>([]);
  const [expiry, setExpiry] = useState<any>(null);
  const [lotFilter, setLotFilter] = useState("");
  const [withinDays, setWithinDays] = useState("30");

  const reloadMrp = async () => {
    try {
      const [p, r] = await Promise.all([
        apiGet<any>("/api/mrp/plan"),
        apiGet<any>("/api/mrp/reservations").catch(() => null),
      ]);
      setPlan(p);
      setReservations(r);
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const reloadLots = async () => {
    try {
      const [rows, rep] = await Promise.all([
        apiGet<any[]>(`/api/lots${lotFilter ? `?status=${lotFilter}` : ""}`),
        apiGet<any>(`/api/lots/expiry-report?within_days=${withinDays}`),
      ]);
      setLots(rows);
      setExpiry(rep);
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    if (mode === "mrp") reloadMrp();
    else reloadLots();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode]);

  // تحديث لحظي: أوامر التشغيل واحتياج الخامات يتغيّران من شاشة الإنتاج والمخزن
  useLiveRefresh(
    () => {
      if (mode === "mrp") void reloadMrp();
      else void reloadLots();
    },
    ["/api/mrp", "/api/work-orders", "/api/materials", "/api/recipes"],
  );

  const reserve = (order: any) => {
    confirmCmd(
      "حجز خامات لأمر التشغيل",
      `سيُحجز المتاح من الخامات لأمر ${order.order_number} (${num(order.required_kg, 0)} كجم) ويمنع أي أمر آخر من التخطيط به. النقص يُبلَّغ صريحاً.`,
      async () => {
        setBusy(true);
        try {
          const res = await apiPost<any>(`/api/mrp/work-orders/${order.work_order_id}/reserve`, {
            allow_partial: true,
          });
          notify(res.message_ar, res.complete ? "success" : "info");
          if (res.shortages?.length) {
            res.shortages.slice(0, 3).forEach((s: string) => notify(s, "error"));
          }
          await reloadMrp();
        } catch (e: any) {
          notify(e.message, "error");
        } finally {
          setBusy(false);
        }
      },
    );
  };

  const release = (order: any) => {
    confirmCmd("إفراج عن المحجوز", `ستُعاد كل الكميات المحجوزة لأمر ${order.order_number} إلى المتاح العام.`, async () => {
      setBusy(true);
      try {
        const res = await apiPost<any>(`/api/mrp/work-orders/${order.work_order_id}/release`, {
          reason: "إفراج يدوي من شاشة التخطيط",
        });
        notify(res.message_ar, "success");
        await reloadMrp();
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    });
  };

  const holdLot = (lot: any, status: "QUARANTINE" | "ACTIVE") => {
    const reason =
      status === "QUARANTINE"
        ? window.prompt(`حجز اللوط ${lot.lot_number} للفحص — السبب:`, "شك في الصلاحية/تكتل")
        : "";
    if (status === "QUARANTINE" && !reason) return;
    (async () => {
      setBusy(true);
      try {
        await apiPost(`/api/lots/${lot.id}/status`, { status, reason: reason || "" });
        notify(status === "QUARANTINE" ? "حُجز اللوط للفحص — لن يُستهلك" : "أُفرج عن اللوط", "success");
        await reloadLots();
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    })();
  };

  const printDoc = (url: string, title: string, file: string) =>
    showInAppDocument({
      title,
      subtitle: "مستند داخلي من بيانات المخزون والتخطيط الفعلية",
      url: `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(getAuthToken() || "")}`,
      filename: file,
    });

  if (mode === "mrp") {
    return (
      <div className="space-y-3 text-xs">
        {plan && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {[
              { l: "أوامر مفتوحة", v: plan.open_orders_count, t: "text-sky-400" },
              { l: "خامات بها نقص", v: plan.shortage_count, t: "text-rose-400" },
              { l: "إجمالي النقص (كجم)", v: num(plan.shortage_kg, 0), t: "text-amber-400" },
              { l: "قيمة المشتريات المقترحة", v: money(plan.purchase_value), t: "text-emerald-400" },
            ].map((k) => (
              <div key={k.l} className="scada-panel p-2.5">
                <div className="text-[10.5px] text-slate-500">{k.l}</div>
                <div className={`font-mono font-extrabold text-lg ${k.t}`}>{k.v}</div>
              </div>
            ))}
          </div>
        )}

        <div className="scada-panel overflow-hidden">
          <div className="scada-panel-header">
            <span>صافي احتياج الخامات (MRP)</span>
            <ClipboardList className="w-3.5 h-3.5 text-amber-400" />
          </div>
          <div className="p-2 flex items-center gap-2">
            <button onClick={reloadMrp} className="hmi-btn hmi-btn-neutral py-1 px-2">
              تحديث الحساب
            </button>
            <button
              onClick={() => printDoc("/api/mrp/plan/print", "خطة احتياجات الخامات", "PLUTO_mrp_plan.html")}
              className="hmi-btn hmi-btn-neutral py-1 px-2"
            >
              <Printer className="w-3.5 h-3.5" /> طباعة الخطة
            </button>
            <span className="text-[10.5px] text-slate-500">
              المتاح = الموجود − المحجوز · صافي الشراء = المطلوب + حد الأمان − المتاح − تحت التوريد
            </span>
          </div>
          <table className="w-full text-[11px]">
            <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
              <tr>
                <th className="p-1.5 text-right">الخامة</th>
                <th className="p-1.5 text-right">المطلوب</th>
                <th className="p-1.5 text-right">الموجود</th>
                <th className="p-1.5 text-right">المحجوز</th>
                <th className="p-1.5 text-right">المتاح</th>
                <th className="p-1.5 text-right">تحت التوريد</th>
                <th className="p-1.5 text-right">حد أمان</th>
                <th className="p-1.5 text-right">نقص</th>
                <th className="p-1.5 text-right">صافي الشراء</th>
                <th className="p-1.5 text-right">المورد</th>
                <th className="p-1.5 text-right">الحالة</th>
              </tr>
            </thead>
            <tbody>
              {(plan?.rows || []).map((r: any) => (
                <tr key={r.material_id} className="border-t border-slate-200 dark:border-[#1E3146]">
                  <td className="p-1.5">{r.material}</td>
                  <td className="p-1.5 font-mono">{num(r.required_kg, 1)}</td>
                  <td className="p-1.5 font-mono">{num(r.on_hand_kg, 1)}</td>
                  <td className="p-1.5 font-mono text-amber-300">{num(r.reserved_kg, 1)}</td>
                  <td className="p-1.5 font-mono">{num(r.available_kg, 1)}</td>
                  <td className="p-1.5 font-mono">{num(r.incoming_kg, 1)}</td>
                  <td className="p-1.5 font-mono text-slate-400">{num(r.safety_stock_kg, 0)}</td>
                  <td className={`p-1.5 font-mono ${r.shortage_kg > 0 ? "text-rose-300 font-bold" : ""}`}>
                    {num(r.shortage_kg, 1)}
                  </td>
                  <td className="p-1.5 font-mono text-emerald-300">{num(r.net_required_kg, 1)}</td>
                  <td className="p-1.5 text-slate-400">{r.supplier?.name || "—"}</td>
                  <td className="p-1.5">
                    <Badge
                      tone={STATUS_TONE[r.status] || LOT_TONE.ACTIVE}
                      label={r.status === "SHORTAGE" ? "نقص" : r.status === "BUY" ? "يجب الشراء" : "مُغطّى"}
                    />
                  </td>
                </tr>
              ))}
              {(!plan || plan.rows.length === 0) && (
                <tr>
                  <td colSpan={11} className="p-3 text-center text-slate-500">
                    لا توجد أوامر تشغيل مفتوحة — الخطة تُحسب من الأوامر المعتمدة والقائمة
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="scada-panel overflow-hidden">
          <div className="scada-panel-header">
            <span>حجز الخامات لأوامر التشغيل</span>
            <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
          </div>
          <table className="w-full text-[11px]">
            <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
              <tr>
                <th className="p-1.5 text-right">أمر التشغيل</th>
                <th className="p-1.5 text-right">الحالة</th>
                <th className="p-1.5 text-right">المطلوب (كجم)</th>
                <th className="p-1.5 text-right">باتشات متبقية</th>
                <th className="p-1.5 text-right">إجراء</th>
              </tr>
            </thead>
            <tbody>
              {(plan?.open_orders || []).map((o: any, idx: number) => (
                <tr key={`${o.order_number}-${idx}`} className="border-t border-slate-200 dark:border-[#1E3146]">
                  <td className="p-1.5 font-mono">{o.order_number}</td>
                  <td className="p-1.5">{o.status_ar}</td>
                  <td className="p-1.5 font-mono">{num(o.required_kg, 0)}</td>
                  <td className="p-1.5 font-mono">{o.remaining_batches}</td>
                  <td className="p-1.5">
                    <div className="flex items-center gap-1">
                      <button
                        disabled={busy || !canPlan}
                        onClick={() => reserve({ ...o, work_order_id: o.id })}
                        className="hmi-btn hmi-btn-amber py-0.5 px-1.5"
                      >
                        حجز
                      </button>
                      <button
                        disabled={busy || !canPlan}
                        onClick={() => release({ ...o, work_order_id: o.id })}
                        className="hmi-btn hmi-btn-neutral py-0.5 px-1.5"
                      >
                        إفراج
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {(!plan || plan.open_orders.length === 0) && (
                <tr>
                  <td colSpan={5} className="p-3 text-center text-slate-500">لا أوامر مفتوحة</td>
                </tr>
              )}
            </tbody>
          </table>
          {reservations && (
            <div className="p-2 border-t border-slate-200 dark:border-[#1E3146] text-[10.5px] text-slate-400">
              محجوز حالياً: {reservations.count} سطراً بإجمالي {num(reservations.total_kg, 1)} كجم
            </div>
          )}
        </div>
      </div>
    );
  }

  // ---------------- LOTS ----------------
  return (
    <div className="space-y-3 text-xs">
      {expiry && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          {[
            { l: "ينتهي قريباً", v: expiry.expiring_soon.length, t: "text-amber-400" },
            { l: "قيمة المعرّض للانتهاء", v: money(expiry.expiring_value), t: "text-amber-300" },
            { l: "منتهي الصلاحية", v: expiry.expired.length, t: "text-rose-400" },
            { l: "قيمة التالف", v: money(expiry.expired_value), t: "text-rose-300" },
          ].map((k) => (
            <div key={k.l} className="scada-panel p-2.5">
              <div className="text-[10.5px] text-slate-500">{k.l}</div>
              <div className={`font-mono font-extrabold text-lg ${k.t}`}>{k.v}</div>
            </div>
          ))}
        </div>
      )}

      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span>ألوط الخامات والصلاحية</span>
          <CalendarClock className="w-3.5 h-3.5 text-sky-400" />
        </div>
        <div className="p-2 flex flex-wrap items-center gap-2">
          <select
            value={lotFilter}
            onChange={(e) => {
              setLotFilter(e.target.value);
              setTimeout(reloadLots, 0);
            }}
            className="p-1 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]"
          >
            <option value="">كل الحالات</option>
            <option value="ACTIVE">سليم</option>
            <option value="QUARANTINE">محجوز للفحص</option>
            <option value="EXPIRED">منتهي</option>
            <option value="EXHAUSTED">مستهلك</option>
          </select>
          <label className="flex items-center gap-1">
            <span className="text-[10.5px] text-slate-500">تنبيه الانتهاء خلال (يوم)</span>
            <input
              value={withinDays}
              onChange={(e) => setWithinDays(e.target.value)}
              className="w-16 p-1 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono"
            />
          </label>
          <button onClick={reloadLots} className="hmi-btn hmi-btn-neutral py-1 px-2">
            تحديث
          </button>
          <button
            onClick={() =>
              printDoc(
                `/api/lots/expiry-report/print?within_days=${withinDays}`,
                "تقرير صلاحية الخامات",
                "PLUTO_lots_expiry.html",
              )
            }
            className="hmi-btn hmi-btn-neutral py-1 px-2"
          >
            <Printer className="w-3.5 h-3.5" /> طباعة تقرير الصلاحية
          </button>
          <span className="text-[10.5px] text-slate-500">
            الاستهلاك يتبع FEFO: الأقرب انتهاءً أولاً — واللوط المحجوز أو المنتهي لا يُستهلك أبداً
          </span>
        </div>
        <table className="w-full text-[11px]">
          <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
            <tr>
              <th className="p-1.5 text-right">اللوط</th>
              <th className="p-1.5 text-right">الخامة</th>
              <th className="p-1.5 text-right">المورد</th>
              <th className="p-1.5 text-right">المستلم</th>
              <th className="p-1.5 text-right">المتبقي</th>
              <th className="p-1.5 text-right">الانتهاء</th>
              <th className="p-1.5 text-right">أيام</th>
              <th className="p-1.5 text-right">الحالة</th>
              <th className="p-1.5 text-right">إجراء</th>
            </tr>
          </thead>
          <tbody>
            {lots.map((l) => (
              <tr key={l.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                <td className="p-1.5 font-mono">{l.lot_number}</td>
                <td className="p-1.5">{l.material}</td>
                <td className="p-1.5 text-slate-400">{l.supplier || "—"}</td>
                <td className="p-1.5 font-mono">{num(l.received_qty_kg, 1)}</td>
                <td className="p-1.5 font-mono">{num(l.remaining_qty_kg, 1)}</td>
                <td className="p-1.5 font-mono">{l.expiry_date || "—"}</td>
                <td
                  className={`p-1.5 font-mono ${
                    l.days_to_expiry !== null && l.days_to_expiry < 0
                      ? "text-rose-300"
                      : l.days_to_expiry !== null && l.days_to_expiry <= 30
                      ? "text-amber-300"
                      : ""
                  }`}
                >
                  {l.days_to_expiry === null ? "—" : l.days_to_expiry}
                </td>
                <td className="p-1.5">
                  <Badge tone={LOT_TONE[l.status] || LOT_TONE.ACTIVE} label={l.status_ar} />
                </td>
                <td className="p-1.5">
                  {canQuality && l.status === "ACTIVE" && (
                    <button
                      disabled={busy}
                      onClick={() => holdLot(l, "QUARANTINE")}
                      className="hmi-btn hmi-btn-stop py-0.5 px-1.5"
                      title="حجز اللوط للفحص — يمنع استهلاكه نهائياً"
                    >
                      <AlertTriangle className="w-3 h-3" /> حجز للفحص
                    </button>
                  )}
                  {canQuality && l.status === "QUARANTINE" && (
                    <button
                      disabled={busy}
                      onClick={() => holdLot(l, "ACTIVE")}
                      className="hmi-btn hmi-btn-amber py-0.5 px-1.5"
                    >
                      <ShieldCheck className="w-3 h-3" /> إفراج
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {lots.length === 0 && (
              <tr>
                <td colSpan={9} className="p-3 text-center text-slate-500">
                  لا ألوط مسجلة — تُنشأ آلياً مع كل إذن استلام لخامة لها صلاحية محددة
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {expiry && expiry.expiring_soon.length > 0 && (
        <div className="scada-panel p-2.5">
          <div className="flex items-center gap-1.5 mb-1 text-amber-300 font-bold">
            <Truck className="w-3.5 h-3.5" /> الصرف أولاً (FEFO) — ألوط تنتهي قريباً
          </div>
          <div className="space-y-0.5 text-[10.5px]">
            {expiry.expiring_soon.map((r: any) => (
              <div key={`soon-${r.id}`} className="flex items-center gap-2">
                <span className="font-mono text-amber-300">{r.lot_number}</span>
                <span>{r.material}</span>
                <span className="font-mono">{num(r.remaining_qty_kg, 1)} كجم</span>
                <span className="text-slate-400">ينتهي {r.expiry_date} (خلال {r.days_to_expiry} يوم)</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
