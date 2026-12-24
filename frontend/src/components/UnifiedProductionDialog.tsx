import React, { useEffect, useState } from "react";
import { AlertTriangle, BadgeCheck, CheckCircle2, Factory, Handshake, Loader2, Printer, X } from "lucide-react";

import { apiGet, apiPost } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { numLocale } from "../format";

/**
 * ورقة إنتاج **واحدة** لأي أمر شغل (2.0.0).
 *
 * الفكرة: المستخدم لا يختار «شاشة إنتاج المصنع» أم «شاشة إنتاج الغير» — هو يسجّل إنتاج
 * الأمر الذي أمامه. والمحرّك يعرف مالك الخامة من نطاق الأمر نفسه:
 * - للمصنع: الباتشات تُسجَّل من الخط (historian) — فهذه الورقة للعرض والمراجعة فقط.
 * - لحساب الغير: تُسجَّل الكمية والاستهلاك الفعلي، وتُخصم من أمانة العميل، ويُطبَّق القرار
 *   المحفوظ على الأمر عند العجز (توقف، أو تغطية المصنع بفاتورة خامة).
 */

interface Requirement {
  material_id: number | null;
  material_name: string;
  theoretical_kg: number;
  trust_balance_kg: number;
  has_account: boolean;
  dosing_type?: string | null;
}

interface Sheet {
  scope: "PLANT" | "TOLL";
  owner_ar: string;
  order_number: string;
  customer_name: string;
  recipe_name: string;
  qty_required_kg: number;
  qty_produced_kg: number;
  coverage_policy: string;
  fee_per_kg?: number;
  recorded_from_line: boolean;
  manual_entry: boolean;
  requirement: Requirement[];
  batches: Array<{ batch_number: string; status: string; target_kg: number; actual_kg: number; started_at: string | null }>;
}

/**
 * 2.11.2 — طبيعية الاستجابة قبل التصيير.
 *
 * ورقة الإنتاج تُفتح من زر على شاشة الإنتاج، وكان أي حقل ناقص أو `null` من الخادم
 * (مثل `requirement` لأمر الغير، أو `batches`) يُسقط تصيير المكوّن كله، فيرى المشغّل
 * صفحة بيضاء لا زر فيها للرجوع. هنا كل مصفوفة تُطبَّع إلى `[]` وكل مبلغ إلى رقم،
 * فالورقة تُعرض بما وصل فعلاً بدل أن تختفي.
 */
const normalizeSheet = (raw: any): Sheet => {
  const asList = (v: any) => (Array.isArray(v) ? v : []);
  return {
    scope: raw?.scope === "TOLL" ? "TOLL" : "PLANT",
    owner_ar: String(raw?.owner_ar ?? "—"),
    order_number: String(raw?.order_number ?? "—"),
    customer_name: String(raw?.customer_name ?? "—"),
    recipe_name: String(raw?.recipe_name ?? "—"),
    qty_required_kg: Number(raw?.qty_required_kg ?? 0),
    qty_produced_kg: Number(raw?.qty_produced_kg ?? 0),
    coverage_policy: String(raw?.coverage_policy ?? ""),
    fee_per_kg: raw?.fee_per_kg == null ? undefined : Number(raw.fee_per_kg),
    recorded_from_line: !!raw?.recorded_from_line,
    manual_entry: !!raw?.manual_entry,
    requirement: asList(raw?.requirement).map((r: any) => ({
      material_id: r?.material_id ?? null,
      material_name: String(r?.material_name ?? "—"),
      theoretical_kg: Number(r?.theoretical_kg ?? 0),
      trust_balance_kg: Number(r?.trust_balance_kg ?? 0),
      has_account: !!r?.has_account,
      dosing_type: r?.dosing_type ?? null,
    })),
    batches: asList(raw?.batches).map((b: any) => ({
      batch_number: String(b?.batch_number ?? "—"),
      status: String(b?.status ?? "—"),
      target_kg: Number(b?.target_kg ?? 0),
      actual_kg: Number(b?.actual_kg ?? 0),
      started_at: b?.started_at ?? null,
    })),
  };
};

const fmt = (v: number | null | undefined, d = 2) =>
  Number(v || 0).toLocaleString(numLocale(), { minimumFractionDigits: d, maximumFractionDigits: d });

const POLICY_AR: Record<string, string> = {
  CHECK_STOCK: "تحقق من كفاية المخزون — لا يصدر أمر ناقص",
  STOP_AT_STOCK_END: "يتوقف الخط عند نفاد الخامة",
  CUSTOMER_ONLY: "أمانة العميل فقط — يتوقف عند نفادها",
  PLANT_COVERS: "المصنع يغطي العجز ويُفوتر على العميل",
};

export const UnifiedProductionDialog: React.FC<{
  open: boolean;
  orderRef: string | null;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  onClose: () => void;
  onDone: () => void;
}> = ({ open, orderRef, notify, onClose, onDone }) => {
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [loading, setLoading] = useState(false);
  const [produced, setProduced] = useState("");
  const [batchRef, setBatchRef] = useState("");
  const [actuals, setActuals] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState("");
  const [variance, setVariance] = useState<any[] | null>(null);

  useEffect(() => {
    if (!open || !orderRef) return;
    setSheet(null);
    setResult(null);
    setError("");
    setActuals({});
    setBatchRef("");
    setLoading(true);
    apiGet<Sheet>(`/api/work-orders/${encodeURIComponent(orderRef)}/production`)
      .then((data) => {
        setSheet(normalizeSheet(data));
        setProduced(String(Number(data.qty_required_kg || 0) - Number(data.qty_produced_kg || 0) || data.qty_required_kg || ""));
      })
      .catch((e: any) => setError(e?.message || "تعذر تحميل ورقة الإنتاج"))
      .finally(() => setLoading(false));
  }, [open, orderRef]);

  if (!open) return null;

  const submit = async () => {
    if (!sheet) return;
    setBusy(true);
    setError("");
    try {
      const actual_items = Object.entries(actuals)
        .filter(([, v]) => String(v).trim() !== "")
        .map(([material_id, qty_kg]) => ({ material_id: Number(material_id), qty_kg: Number(qty_kg) }));
      const res = await apiPost<any>(`/api/work-orders/${encodeURIComponent(sheet.order_number)}/produce`, {
        produced_kg: produced ? Number(produced) : undefined,
        batch_ref: batchRef.trim() || undefined,
        actual_items,
      });
      // 2.10.16 — الرد قد يكون رفضاً صريحاً (`ok: false`) لأمر المصنع الذي
      // يُسجَّل من الخط فقط. كان الإشعار يُلوّن أخضر دائماً ويقول «تم التسجيل»
      // بينما لم يُحفظ شيء. الآن الرفض يُعرض كخطأ برسالته وسببه.
      if (res && res.ok === false) {
        setResult(res);
        notify(res.message_ar || "لم يُسجَّل شيء — راجع سبب الرفض", "error");
        return;
      }
      setResult(res);
      notify(res.message_ar || `تم تسجيل إنتاج ${res.order_number || sheet.order_number}`, "success");
      onDone();
    } catch (e: any) {
      setError(e?.message || "تعذر تسجيل الإنتاج");
      notify(e?.message || "تعذر تسجيل الإنتاج", "error");
    } finally {
      setBusy(false);
    }
  };

  const isToll = sheet?.scope === "TOLL";
  // الانحراف (نظري/فعلي) لهذا الأمر وحده — كان تبويباً في شاشة F9 المحذوفة
  useEffect(() => {
    let alive = true;
    setVariance(null);
    if (!(sheet && result && sheet.scope === "TOLL")) return;
    const orderId = Number(result.toll_work_order_id || result.work_order_id || 0);
    apiGet<any>(`/api/toll/variance${orderId ? `?work_order_id=${orderId}` : ""}`)
      .then((res) => {
        if (alive) setVariance(Array.isArray(res?.materials) ? res.materials : []);
      })
      .catch(() => {
        if (alive) setVariance([]);
      });
    return () => {
      alive = false;
    };
  }, [sheet, result]);

  return (
    <div className="fixed inset-0 z-[90] flex items-start justify-center bg-black/70 p-2 sm:p-4 overflow-y-auto" dir="rtl">
      <div className="scada-panel w-full max-w-4xl my-2 sm:my-6" role="dialog" aria-modal="true">
        <div className="flex items-center gap-2.5 px-3 py-2.5 border-b" style={{ borderColor: "var(--line)" }}>
          <span
            className="inline-flex items-center justify-center w-8 h-8 rounded-xl text-white shrink-0"
            style={{ background: "var(--grad-brand)" }}
          >
            {isToll ? <Handshake className="w-4 h-4" /> : <Factory className="w-4 h-4" />}
          </span>
          <div className="min-w-0">
            <div className="font-extrabold text-[13px] leading-tight">
              إنتاج الأمر {sheet?.order_number || orderRef}
            </div>
            <div className="text-[10.5px] ui-subtle leading-tight">
              {sheet ? `${isToll ? "لحساب الغير" : "للمصنع"} · الخامة من ${sheet.owner_ar}` : "جارٍ التحميل…"}
            </div>
          </div>
          <button onClick={onClose} className="mr-auto p-1.5 rounded-lg hover:bg-black/5 dark:hover:bg-white/10" title="إغلاق">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-3 space-y-3">
          {loading && (
            <div className="py-8 text-center text-[11.5px] ui-subtle">
              <Loader2 className="w-4 h-4 animate-spin inline ml-1" /> جارٍ تحميل ورقة الإنتاج…
            </div>
          )}
          {error && !sheet && (
            <div className="rounded-lg border px-2.5 py-2 text-[11.5px]" style={{ borderColor: "var(--danger, #b91c1c)", color: "var(--danger, #b91c1c)" }}>
              {error}
            </div>
          )}

          {sheet && (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
                <Cell label="العميل" value={sheet.customer_name || "——"} />
                <Cell label="التركيبة" value={sheet.recipe_name || "——"} />
                <Cell label="المطلوب" value={`${fmt(sheet.qty_required_kg, 0)} كجم`} mono />
                <Cell label="المنتج حتى الآن" value={`${fmt(sheet.qty_produced_kg, 0)} كجم`} mono />
              </div>

              <div
                className="rounded-lg border px-2.5 py-2 text-[11px] flex flex-wrap items-center gap-x-3 gap-y-1"
                style={{
                  borderColor: "color-mix(in srgb, var(--brand) 35%, var(--line))",
                  background: "color-mix(in srgb, var(--brand) 7%, transparent)",
                }}
              >
                <span className="font-extrabold">مالك الخامة: {sheet.owner_ar}</span>
                <span className="ui-subtle">سياسة التغطية المحفوظة: {POLICY_AR[sheet.coverage_policy] || sheet.coverage_policy}</span>
                {isToll && sheet.fee_per_kg ? <span className="ui-subtle font-mono">أجر {fmt(sheet.fee_per_kg, 3)} ج/كجم</span> : null}
              </div>

              {!isToll && sheet.requirement.length > 0 && (
                <div className="rounded-lg border overflow-hidden" style={{ borderColor: "var(--line)" }}>
                  {/* 2.10.15 — كانت الورقة تعرض «لا باتشات» فقط لأمر المصنع،
                      فتبدو فارغة تماماً: لا مكوّنات ولا استهلاك. وهذا ما يُطبع
                      على الخط ويُوقَّع عليه، فيجب أن يظهر على الشاشة أيضاً. */}
                  <div className="px-2.5 py-1.5 text-[10.5px] font-extrabold" style={{ background: "var(--surface-2, rgba(127,127,127,0.06))" }}>
                    مكوّنات التركيبة المطلوبة من مخزون المصنع
                  </div>
                  <div className="max-h-[30vh] overflow-y-auto">
                    <table className="w-full text-[10.5px]">
                      <thead className="sticky top-0" style={{ background: "var(--surface)" }}>
                        <tr className="text-right">
                          <th className="px-2 py-1">الخامة</th>
                          <th className="px-2 py-1">نظري (كجم)</th>
                          <th className="px-2 py-1">المتاح بالمخزن</th>
                          <th className="px-2 py-1">الفرق</th>
                        </tr>
                      </thead>
                      <tbody>
                        {sheet.requirement.map((r) => {
                          const gap = Number(r.theoretical_kg || 0) - Number(r.trust_balance_kg || 0);
                          return (
                            <tr key={String(r.material_id)} className="border-t" style={{ borderColor: "var(--line)" }}>
                              <td className="px-2 py-1">{r.material_name}</td>
                              <td className="px-2 py-1 font-mono">{fmt(r.theoretical_kg, 2)}</td>
                              <td className="px-2 py-1 font-mono">{r.has_account ? fmt(r.trust_balance_kg, 2) : "—"}</td>
                              <td
                                className="px-2 py-1 font-mono"
                                style={{ color: gap > 0 ? "var(--danger, #b91c1c)" : "var(--ok)" }}
                              >
                                {gap > 0 ? `ناقص ${fmt(gap, 2)}` : "كافٍ"}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {!isToll && (
                <div className="rounded-lg border px-2.5 py-2 text-[11px] leading-relaxed" style={{ borderColor: "var(--line)" }}>
                  <b>إنتاج أمر المصنع يُسجَّل من الخط نفسه.</b> كل باتشة تُخصم من مخزون المصنع لحظة إقفالها،
                  والورقة هنا للمراجعة والمطابقة — لا يوجد إدخال يدوي يُخفي حقيقة المخزون.
                  {sheet.batches.length ? (
                    <div className="mt-2 overflow-x-auto">
                      <table className="w-full text-[10.5px]">
                        <thead>
                          <tr className="text-right ui-subtle">
                            <th className="px-1.5 py-1">الباتشة</th>
                            <th className="px-1.5 py-1">الحالة</th>
                            <th className="px-1.5 py-1">الهدف</th>
                            <th className="px-1.5 py-1">الفعلي</th>
                            <th className="px-1.5 py-1">البداية</th>
                          </tr>
                        </thead>
                        <tbody>
                          {sheet.batches.map((b) => (
                            <tr key={b.batch_number} className="border-t" style={{ borderColor: "var(--line)" }}>
                              <td className="px-1.5 py-1 font-mono">{b.batch_number}</td>
                              <td className="px-1.5 py-1">{b.status}</td>
                              <td className="px-1.5 py-1 font-mono">{fmt(b.target_kg, 0)}</td>
                              <td className="px-1.5 py-1 font-mono">{fmt(b.actual_kg, 0)}</td>
                              <td className="px-1.5 py-1 font-mono text-[10px]">{b.started_at || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <div className="mt-1 ui-subtle">لا توجد باتشات مسجّلة على هذا الأمر بعد.</div>
                  )}
                </div>
              )}

              {isToll && !result && (
                <>
                  <div className="grid sm:grid-cols-3 gap-2.5">
                    <div>
                      <label className="block mb-1 text-[11px] font-bold">الكمية المنتجة (كجم)</label>
                      <input
                        type="number"
                        dir="ltr"
                        min={0}
                        value={produced}
                        onChange={(e) => setProduced(e.target.value)}
                        className="w-full px-2.5 py-2 rounded-lg font-mono text-[12.5px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                      />
                    </div>
                    <div>
                      <label className="block mb-1 text-[11px] font-bold">مرجع الباتشة / تذكرة الوزن</label>
                      <input
                        value={batchRef}
                        onChange={(e) => setBatchRef(e.target.value)}
                        placeholder="B-2026-…"
                        className="w-full px-2.5 py-2 rounded-lg text-[12px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                      />
                    </div>
                    <div className="text-[10.5px] ui-subtle self-end leading-relaxed">
                      اترك حقول الاستهلاك فارغة ليُصرف النظري من التركيبة، أو اكتب الفعلي لكل خامة عند وجود فرق.
                    </div>
                  </div>

                  <div className="rounded-lg border overflow-hidden" style={{ borderColor: "var(--line)" }}>
                    <div className="px-2.5 py-1.5 text-[10.5px] font-extrabold" style={{ background: "var(--surface-2, rgba(127,127,127,0.06))" }}>
                      استهلاك الخامات من أمانة العميل (النظري مقابل الفعلي)
                    </div>
                    <div className="max-h-[34vh] overflow-y-auto">
                      <table className="w-full text-[10.5px]">
                        <thead className="sticky top-0" style={{ background: "var(--surface)" }}>
                          <tr className="text-right">
                            <th className="px-2 py-1">الخامة</th>
                            <th className="px-2 py-1">النظري</th>
                            <th className="px-2 py-1">أمانة العميل</th>
                            <th className="px-2 py-1">الفعلي (اختياري)</th>
                          </tr>
                        </thead>
                        <tbody>
                          {sheet.requirement.map((r) => (
                            <tr key={String(r.material_id)} className="border-t" style={{ borderColor: "var(--line)" }}>
                              <td className="px-2 py-1">{r.material_name}</td>
                              <td className="px-2 py-1 font-mono">{fmt(r.theoretical_kg, 2)}</td>
                              <td className="px-2 py-1 font-mono">
                                {r.has_account ? fmt(r.trust_balance_kg, 2) : <span className="ui-subtle">لا حساب</span>}
                              </td>
                              <td className="px-2 py-1">
                                <input
                                  type="number"
                                  dir="ltr"
                                  placeholder={String(Number(r.theoretical_kg.toFixed(3)))}
                                  value={actuals[String(r.material_id)] ?? ""}
                                  onChange={(e) => setActuals((p) => ({ ...p, [String(r.material_id)]: e.target.value }))}
                                  className="w-24 px-1.5 py-0.5 rounded font-mono text-[10.5px] bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#283D54]"
                                />
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              )}

              {result && result.ok === false && (
                <div
                  className="rounded-lg border px-2.5 py-2 text-[11.5px] space-y-1"
                  style={{ borderColor: "color-mix(in srgb, var(--warn) 55%, var(--line))", background: "color-mix(in srgb, var(--warn) 12%, transparent)" }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <AlertTriangle className="w-4 h-4" style={{ color: "var(--warn)" }} />
                    <span className="font-extrabold">لم يُسجَّل أي إنتاج على هذا الطلب</span>
                  </div>
                  <div className="ui-subtle leading-relaxed">{result.message_ar}</div>
                </div>
              )}

              {result && result.ok !== false && (
                <div
                  className="rounded-lg border px-2.5 py-2 text-[11.5px] space-y-1"
                  style={{ borderColor: "color-mix(in srgb, var(--ok) 45%, var(--line))", background: "color-mix(in srgb, var(--ok) 12%, transparent)" }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <CheckCircle2 className="w-4 h-4" style={{ color: "var(--ok)" }} />
                    <span className="font-extrabold">
                      تم تسجيل إنتاج {result.order_number} — {fmt(result.produced_kg, 0)} كجم
                    </span>
                    <button className="mr-auto hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]" onClick={onClose}>
                      إغلاق
                    </button>
                  </div>
                  {Number(result.plant_supplied_kg || 0) > 0 && (
                    <div className="flex items-center gap-1.5" style={{ color: "var(--warn)" }}>
                      <AlertTriangle className="w-3.5 h-3.5" />
                      أمانة العميل لم تكفِ: سُحب {fmt(result.plant_supplied_kg, 2)} كجم من مخزون المصنع
                      {result.unbilled_material_value
                        ? ` بقيمة ${fmt(result.unbilled_material_value, 2)} ج.م — مسجَّلة بسعرها ولم تُفوتر بعد (تُجمَّع في فاتورة واحدة عند الحاجة)`
                        : ""}
                    </div>
                  )}
                  <div className="ui-subtle">
                    المصروف من أمانة العميل: {fmt(result.customer_supplied_kg ?? 0, 2)} كجم · حُسم القرار المحفوظ على الأمر.
                  </div>
                  {isToll && variance && variance.length > 0 && (
                    <div className="mt-1 overflow-x-auto rounded border" style={{ borderColor: "var(--line)" }}>
                      <table className="w-full text-[10.5px]">
                        <thead>
                          <tr style={{ background: "color-mix(in srgb, var(--line) 35%, transparent)" }}>
                            <th className="px-2 py-1 text-right">الخامة</th>
                            <th className="px-2 py-1 text-right">نظري كجم</th>
                            <th className="px-2 py-1 text-right">فعلي كجم</th>
                            <th className="px-2 py-1 text-right">الانحراف</th>
                            <th className="px-2 py-1 text-right">%</th>
                          </tr>
                        </thead>
                        <tbody>
                          {variance.map((v: any, i: number) => (
                            <tr key={i}>
                              <td className="px-2 py-0.5">
                                {v.code ? `${v.code} · ${v.material}` : v.material}
                              </td>
                              <td className="px-2 py-0.5 font-mono">{fmt(v.theoretical_kg, 2)}</td>
                              <td className="px-2 py-0.5 font-mono">{fmt(v.actual_kg, 2)}</td>
                              <td
                                className="px-2 py-0.5 font-mono"
                                style={{ color: Number(v.diff_kg || 0) > 0 ? "var(--warn)" : "var(--ok)" }}
                              >
                                {fmt(v.diff_kg, 2)}
                              </td>
                              <td className="px-2 py-0.5 font-mono">{fmt(v.diff_pct, 2)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}

              {error && sheet && (
                <div className="rounded-lg border px-2.5 py-2 text-[11px]" style={{ borderColor: "var(--danger, #b91c1c)", color: "var(--danger, #b91c1c)" }}>
                  {error}
                </div>
              )}
            </>
          )}
        </div>

        <div className="flex items-center gap-2 px-3 py-2.5 border-t" style={{ borderColor: "var(--line)" }}>
          {isToll && !result && (
            <button className="hmi-btn hmi-btn-start py-1 px-3.5 text-[12px]" disabled={busy || !sheet} onClick={submit}>
              {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <BadgeCheck className="w-3.5 h-3.5" />}
              تسجيل الإنتاج
            </button>
          )}
          {sheet && (
            <button
              className="hmi-btn hmi-btn-navy py-1 px-3 text-[11.5px]"
              title="ورقة الإنتاج الكاملة للطباعة والتوقيع على الخط"
              onClick={() =>
                showInAppDocument({
                  title: `ورقة إنتاج ${sheet.order_number}`,
                  subtitle: `${sheet.customer_name || "—"} · ${sheet.recipe_name || "—"}`,
                  // 2.11.2 — رقم الأمر هو المفتاح الموحّد لورقة الإنتاج المطبوعة،
                  // نفس ما يستخدمه زر أمر التشغيل — لا معرّف رقمي في مكان ورقم في آخر.
                  url: `/api/documents/work-order/${encodeURIComponent(sheet.order_number)}`,
                  filename: `${sheet.order_number}-production.html`,
                })
              }
            >
              <Printer className="w-3.5 h-3.5" /> ورقة الإنتاج للطباعة
            </button>
          )}
          <button className="hmi-btn hmi-btn-neutral py-1 px-3 text-[11.5px]" onClick={onClose}>
            إغلاق
          </button>
          <span className="mr-auto text-[10px] ui-subtle">
            {isToll
              ? "الصرف من أمانة العميل · والعجز يُحسم بالسياسة المحفوظة على الأمر"
              : "الباتشات من الخط · الخصم من مخزون المصنع"}
          </span>
        </div>
      </div>
    </div>
  );
};

const Cell: React.FC<{ label: string; value: string; mono?: boolean }> = ({ label, value, mono }) => (
  <div className="rounded-lg border px-2 py-1.5" style={{ borderColor: "var(--line)" }}>
    <div className="text-[10px] ui-subtle leading-tight">{label}</div>
    <div className={`text-[11.5px] font-bold leading-tight ${mono ? "font-mono" : ""}`}>{value}</div>
  </div>
);
