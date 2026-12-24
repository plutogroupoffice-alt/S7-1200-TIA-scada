import React, { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  Database,
  Lock,
  Pencil,
  RefreshCw,
  Search,
  Shield,
  Trash2,
  Unlock,
  X,
} from "lucide-react";
import { apiDelete, apiGet, apiPatch } from "../api";

/**
 * مركز البيانات — تعديل وحذف أي بيان في أي جدول.
 *
 * القاعدة المعروضة هنا هي نفسها المفروضة في السيرفر:
 *  • من يملك صلاحية إدخال بيانات جدول يملك تعديلها وحذفها.
 *  • البيان الذي دخل حيّز التنفيذ الفعلي يُقفل ويُشرح السبب بالعربية.
 *  • مدير النظام يملك كل الجداول، ويمكنه الحذف رغم القفل بتأكيد صريح (force).
 */

interface TableSpec {
  key: string;
  label_ar: string;
  perm: string;
  note_ar: string;
  editable_columns: string[];
  admin: boolean;
}

interface Props {
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd?: (title: string, desc: string, fn: () => Promise<void>) => void;
  hasPerm?: (code: string) => boolean;
}

const PAGE = 100;

const pretty = (v: unknown) => {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "نعم" : "لا";
  const s = String(v);
  return s.length > 60 ? s.slice(0, 60) + "…" : s;
};

export const RecordsAdminView: React.FC<Props> = ({ notify, confirmCmd }) => {
  const [tables, setTables] = useState<TableSpec[]>([]);
  const [isAdmin, setIsAdmin] = useState(false);
  const [activeKey, setActiveKey] = useState<string>("");
  const [rows, setRows] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [columns, setColumns] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);
  const [editRow, setEditRow] = useState<any | null>(null);
  const [draft, setDraft] = useState<Record<string, any>>({});
  const [force, setForce] = useState(false);

  const active = useMemo(() => tables.find((t) => t.key === activeKey), [tables, activeKey]);

  useEffect(() => {
    (async () => {
      try {
        const res = await apiGet<any>("/api/records");
        setTables(res.tables || []);
        setIsAdmin(!!res.admin);
        if (!activeKey && res.tables?.length) setActiveKey(res.tables[0].key);
      } catch (e: any) {
        notify(e.message, "error");
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!activeKey) return;
    (async () => {
      setBusy(true);
      try {
        const res = await apiGet<any>(
          `/api/records/${activeKey}?limit=${PAGE}&q=${encodeURIComponent(query)}`,
        );
        setRows(res.rows || []);
        setTotal(res.total || 0);
        setColumns(res.columns || []);
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey, query, tick]);

  const startEdit = (row: any) => {
    setEditRow(row);
    const d: Record<string, any> = {};
    columns.forEach((c) => (d[c] = row[c]));
    setDraft(d);
    setForce(false);
  };

  const saveEdit = async () => {
    if (!editRow || !active) return;
    const changes: Record<string, any> = {};
    columns.forEach((c) => {
      const before = editRow[c] === null || editRow[c] === undefined ? "" : String(editRow[c]);
      const after = draft[c] === null || draft[c] === undefined ? "" : String(draft[c]);
      if (before !== after) changes[c] = draft[c];
    });
    if (!Object.keys(changes).length) {
      notify("لا تغيير — عدّل قيمة أولاً", "info");
      return;
    }
    setBusy(true);
    try {
      const res = await apiPatch<any>(
        `/api/records/${active.key}/${editRow.id}${force ? "?force=true" : ""}`,
        changes,
      );
      notify(res.message_ar || "تم التعديل", "success");
      setEditRow(null);
      setTick((t) => t + 1);
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const remove = (row: any) => {
    if (!active) return;
    const locked: string | null = row._locked_reason ? String(row._locked_reason) : null;
    const doIt = async (withForce: boolean) => {
      setBusy(true);
      try {
        const res = await apiDelete<any>(
          `/api/records/${active.key}/${row.id}${withForce ? "?force=true" : ""}`,
        );
        notify(res.message_ar || "تم الحذف", "success");
        setTick((t) => t + 1);
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    };
    const isJournal = active.key === "journal_entries";
    const desc = isJournal
      ? `لن يُحذف القيد #${row.id} من ${active.label_ar}: سيُنشأ له **قيد عكسي تلقائي** بنفس الحسابات والمبالغ مقلوبة، `
        + "ويُسجَّل في سجل التدقيق **من عكسه ومتى**. القيد الأصلي يبقى للأثر المحاسبي."
      : locked
        ? `${locked}\n\n${isAdmin ? "أنت مدير النظام: الحذف رغم القفل مسجّل في سجل التدقيق." : "لا يمكن الحذف من حسابك."}`
        : `سيُحذف البيان #${row.id} من ${active.label_ar} نهائياً.`;
    const withForce = Boolean(locked) && isAdmin;
    if (confirmCmd) confirmCmd(`حذف من ${active.label_ar}`, desc, () => doIt(withForce));
    else if (window.confirm(desc)) doIt(withForce);
  };

  const lockedCount = rows.filter((r) => r._locked_reason).length;

  return (
    <div className="space-y-3 text-xs">
      <div className="scada-panel">
        <div className="scada-panel-header flex items-center justify-between gap-2">
          <span className="flex items-center gap-2">
            <Database className="w-4 h-4" /> مركز البيانات — تعديل وحذف أي بيان في أي جدول
          </span>
          <span className="flex items-center gap-2 text-[10.5px]">
            {isAdmin ? (
              <span className="ui-chip" title="صلاحية كاملة على كل الجداول">
                <Shield className="w-3.5 h-3.5" /> مدير النظام: كل الجداول
              </span>
            ) : (
              <span className="ui-chip">جداولك حسب صلاحيتك التشغيلية</span>
            )}
            <button
              onClick={() => setTick((t) => t + 1)}
              className="hmi-btn hmi-btn-neutral py-0.5 px-2"
              title="تحديث البيانات"
            >
              <RefreshCw className="w-3.5 h-3.5" /> تحديث
            </button>
          </span>
        </div>
        <div className="p-2.5 space-y-2">
          <div className="text-[11.5px] ui-subtle leading-5">
            القاعدة: <b>من يُدخل البيان يملك تعديله وحذفه</b> بنفس صلاحيته. البيان الذي دخل حيّز التنفيذ
            الفعلي (أمر تشغيل محمّل على الخط، باتشة منفّذة، فاتورة مرحّلة، جلسة خزينة مغلقة) يُقفل،
            ويُشرح السبب بالعربية. مدير النظام يملك الجداول كلها، ويتخطى القفل بتأكيد صريح.
          </div>
          <div className="ui-tabs flex-wrap">
            {tables.map((t) => (
              <button
                key={t.key}
                onClick={() => {
                  setActiveKey(t.key);
                  setQuery("");
                }}
                className={`ui-tab ui-tab-sm ${activeKey === t.key ? "ui-tab-active" : ""}`}
                title={`${t.label_ar} — صلاحية ${t.perm}${t.note_ar ? ` · ${t.note_ar}` : ""}`}
              >
                {t.label_ar}
              </button>
            ))}
            {!tables.length && (
              <span className="ui-subtle py-1">
                لا جدول متاح لحسابك — هذه الشاشة تظهر فقط لمن يملك صلاحية إدخال بيانات.
              </span>
            )}
          </div>
        </div>
      </div>

      {active && (
        <div className="scada-panel">
          <div className="scada-panel-header flex flex-wrap items-center justify-between gap-2">
            <span>
              {active.label_ar} · {total} بيان
              <span className="ui-subtle mr-2 text-[10.5px]">صلاحية: {active.perm}</span>
              {lockedCount > 0 && (
                <span className="mr-2 inline-flex items-center gap-1 text-amber-400 text-[10.5px]">
                  <Lock className="w-3 h-3" /> {lockedCount} مقفول بعد التنفيذ
                </span>
              )}
            </span>
            <span className="flex items-center gap-1.5">
              <div className="relative">
                <Search className="w-3.5 h-3.5 absolute right-2 top-1.5 ui-subtle" />
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="بحث…"
                  className="hmi-input pr-7 py-1 text-[11px] w-44"
                />
              </div>
            </span>
          </div>
          {active.note_ar && (
            <div className="px-3 py-1.5 text-[10.5px] ui-subtle border-b border-slate-200 dark:border-[#24364B]">
              {active.note_ar}
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]">
              <thead className="bg-[#032E47] text-white">
                <tr>
                  <th className="px-2 py-1.5 text-right">#</th>
                  {columns.slice(0, 8).map((c) => (
                    <th key={c} className="px-2 py-1.5 text-right font-mono text-[10px]">
                      {c}
                    </th>
                  ))}
                  <th className="px-2 py-1.5 text-right">إجراء</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.id}
                    className={`border-b border-slate-200 dark:border-[#1E3247] ${
                      r._locked_reason ? "opacity-70" : ""
                    }`}
                  >
                    <td className="px-2 py-1 font-mono">{r.id}</td>
                    {columns.slice(0, 8).map((c) => (
                      <td key={c} className="px-2 py-1">
                        {pretty(r[c])}
                      </td>
                    ))}
                    <td className="px-2 py-1">
                      <div className="flex flex-wrap gap-1">
                        <button
                          onClick={() => startEdit(r)}
                          className="hmi-btn hmi-btn-neutral py-0.5 px-1.5"
                          title={r._locked_reason || "تعديل البيان"}
                        >
                          <Pencil className="w-3 h-3" /> تعديل
                        </button>
                        <button
                          onClick={() => remove(r)}
                          className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-rose-400"
                          title={
                            active.key === "journal_entries"
                              ? "قيد عكسي تلقائي — لا حذف في الدفتر"
                              : r._locked_reason || "حذف البيان"
                          }
                        >
                          <Trash2 className="w-3 h-3" /> {active.key === "journal_entries" ? "عكس" : "حذف"}
                        </button>
                        {r._locked_reason && (
                          <span
                            className="inline-flex items-center gap-1 text-[10px] text-amber-400 max-w-[260px]"
                            title={r._locked_reason}
                          >
                            <Lock className="w-3 h-3 shrink-0" /> مقفول
                          </span>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
                {!rows.length && (
                  <tr>
                    <td colSpan={columns.slice(0, 8).length + 2} className="px-3 py-4 text-center ui-subtle">
                      {busy ? "جارٍ التحميل…" : "لا بيانات مطابقة"}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {editRow && active && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-start justify-center p-4 overflow-y-auto">
          <div className="scada-panel w-full max-w-3xl my-8">
            <div className="scada-panel-header flex items-center justify-between">
              <span>
                تعديل {active.label_ar} — البيان #{editRow.id}
              </span>
              <button onClick={() => setEditRow(null)} className="hmi-btn hmi-btn-neutral py-0.5 px-2">
                <X className="w-3.5 h-3.5" /> إغلاق
              </button>
            </div>
            {editRow._locked_reason && (
              <div className="mx-3 mt-2 rounded border-r-4 border-amber-400 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-300 flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{editRow._locked_reason}</span>
              </div>
            )}
            <div className="p-3 grid grid-cols-1 md:grid-cols-2 gap-2 max-h-[60vh] overflow-y-auto">
              {columns.map((c) => (
                <label key={c} className="flex flex-col gap-0.5">
                  <span className="font-mono text-[10px] ui-subtle">{c}</span>
                  <input
                    value={draft[c] === null || draft[c] === undefined ? "" : String(draft[c])}
                    onChange={(e) => setDraft({ ...draft, [c]: e.target.value })}
                    className="hmi-input py-1 text-[11px] font-mono"
                  />
                </label>
              ))}
            </div>
            <div className="px-3 pb-3 flex flex-wrap items-center gap-2">
              <button onClick={saveEdit} disabled={busy} className="hmi-btn hmi-btn-start py-1 px-3">
                <Check className="w-3.5 h-3.5" /> حفظ التعديل
              </button>
              <button
                onClick={() => setEditRow(null)}
                className="hmi-btn hmi-btn-neutral py-1 px-3"
              >
                إلغاء
              </button>
              {isAdmin && editRow._locked_reason && (
                <label className="flex items-center gap-1.5 text-[11px] text-amber-300 mr-auto">
                  <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
                  <Unlock className="w-3.5 h-3.5" /> تعديل رغم القفل (مدير النظام — يُسجَّل في التدقيق)
                </label>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
