import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Monitor, MonitorUp, Plus, RefreshCw, Trash2, X } from "lucide-react";

import { ROUTES, openWindow } from "../routing";
import {
  applyLayout,
  deleteLayout,
  describeLayout,
  listScreens,
  loadLayouts,
  place,
  presetLayouts,
  saveLayout,
  type ScreensResult,
  type WorkspaceLayout,
} from "../multiScreen";

/**
 * 2.11.0 — «تخطيط غرف التحكم»: نافذة واحدة تفتح مجموعة شاشات وتوزّعها.
 *
 * لماذا نافذة منفصلة عن الإعدادات: التخطيط قرار تشغيلي (من يرى ماذا على أي شاشة)،
 * ويتغيّر عند كل إعادة ترتيب لطاولة الغرفة — لا يصح أن يكون مدفوناً تحت إعدادات
 * النظام. اللوحة تعرض الشاشات المكتشفة، وتسمح باختيار مسارات، وحفظ التخطيط
 * باسم، وتطبيقه بضغطة، وفتح نوافذ فردية بالإحداثيات نفسها.
 */
export const MultiScreenPanel: React.FC<{
  userName?: string;
  onClose: () => void;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
}> = ({ userName, onClose, notify }) => {
  const [screens, setScreens] = useState<ScreensResult>({
    screens: [{ index: 0, left: 0, top: 0, width: 1920, height: 1080, primary: true }],
    access: "prompt",
    note: "جارٍ قراءة الشاشات…",
  });
  const [busy, setBusy] = useState(false);
  const [layouts, setLayouts] = useState<WorkspaceLayout[]>(() => loadLayouts(userName));
  const [name, setName] = useState("");
  const [picked, setPicked] = useState<string[]>(["live", "alarms"]);
  const [kiosk, setKiosk] = useState(true);

  const refresh = useCallback(async () => {
    setBusy(true);
    try {
      const res = await listScreens();
      setScreens(res);
    } finally {
      setBusy(false);
    }
  }, []);

  // قراءة أولية بلا طلب إذن (getScreenDetails يطلب الإذن؛ لا نطلبه إلا بنقرة)
  useEffect(() => {
    void refresh();
  }, [refresh]);

  const presets = useMemo(() => presetLayouts(screens.screens), [screens.screens]);

  const togglePath = (path: string) =>
    setPicked((cur) => (cur.includes(path) ? cur.filter((p) => p !== path) : [...cur, path]));

  const buildFromPicks = (): WorkspaceLayout => {
    const items = picked.map((path, i) => {
      const screen = screens.screens[i % screens.screens.length];
      const before = picked
        .slice(0, i)
        .filter((_, j) => j % screens.screens.length === i % screens.screens.length).length;
      return { ...place(screen, before, path) };
    });
    return { name: name.trim() || `تخطيط ${new Date().toLocaleDateString("en-GB")}`, updatedAt: new Date().toISOString(), items };
  };

  const apply = (layout: WorkspaceLayout) => {
    const before = window.screenX;
    const opened = applyLayout(layout, { kiosk });
    if (opened === 0) {
      notify("المتصفح منع فتح النوافذ — اسمح بالنوافذ المنبثقة لهذا الموقع ثم أعد المحاولة", "error");
      return;
    }
    notify(`تم فتح ${opened} نافذة. إن لم تظهر على الشاشة الصحيحة فالمتصفح لا يسمح بالتوزيع التلقائي (${describeLayout(layout).slice(0, 80)}…)`, "success");
    void before;
  };

  const save = () => {
    if (!picked.length) {
      notify("اختر شاشة واحدة على الأقل قبل الحفظ", "error");
      return;
    }
    const next = saveLayout(buildFromPicks(), userName);
    setLayouts(next);
    setName("");
    notify("تم حفظ التخطيط على هذا الجهاز", "success");
  };

  return (
    <div className="fixed inset-0 z-[80] flex items-start justify-center bg-black/60 p-2 sm:p-6 overflow-y-auto" onClick={onClose}>
      <div
        className="scada-panel w-full max-w-4xl my-2 space-y-4"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label="تخطيط الشاشات"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-extrabold text-sm">
            <MonitorUp className="w-4 h-4 text-amber-400" />
            تخطيط غرف التحكم — شاشات متعددة
          </div>
          <button className="hmi-btn hmi-btn-neutral py-1 px-2" onClick={onClose} aria-label="إغلاق">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* الشاشات المكتشفة */}
        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-bold">الشاشات المتصلة:</span>
            <span className="ui-chip">{screens.screens.length}</span>
            <span className="text-slate-400">{screens.note}</span>
            <span className="flex-1" />
            <button className="hmi-btn hmi-btn-neutral py-1 px-2" onClick={() => void refresh()} disabled={busy}>
              <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} /> قراءة الشاشات
            </button>
          </div>
          <div className="grid gap-2 sm:grid-cols-3">
            {screens.screens.map((s) => (
              <div key={s.index} className="rounded border p-2 text-[11px]" style={{ borderColor: "var(--line)" }}>
                <div className="flex items-center gap-1.5 font-bold">
                  <Monitor className="w-3.5 h-3.5" /> شاشة {s.index + 1}
                  {s.primary && <span className="ui-chip">أساسية</span>}
                  {s.touch && <span className="ui-chip">لمس</span>}
                </div>
                <div className="font-mono text-[10px] text-slate-400">
                  {s.width}×{s.height} @ ({s.left},{s.top})
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* اختيار الشاشات */}
        <section className="space-y-2">
          <div className="text-xs font-bold">اختر الشاشات التي تُفتح في النوافذ:</div>
          <div className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-3 max-h-56 overflow-y-auto pe-1">
            {ROUTES.map((r) => (
              <label
                key={r.path || "home"}
                className={`flex items-center gap-2 rounded border px-2 py-1.5 text-[11px] cursor-pointer ${
                  picked.includes(r.path) ? "border-amber-400 bg-amber-500/10" : ""
                }`}
                style={picked.includes(r.path) ? undefined : { borderColor: "var(--line)" }}
              >
                <input type="checkbox" checked={picked.includes(r.path)} onChange={() => togglePath(r.path)} />
                <span className="font-bold">{r.title}</span>
                <span className="font-mono text-[10px] text-slate-400">/{r.path || "home"}</span>
              </label>
            ))}
          </div>
          <label className="flex items-center gap-2 text-[11px]">
            <input type="checkbox" checked={kiosk} onChange={(e) => setKiosk(e.target.checked)} />
            فتح النوافذ في وضع الشاشة النظيف (بلا قائمة جانبية، شريط حالة مصغّر)
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <input
              className="hmi-input flex-1 min-w-[180px]"
              placeholder="اسم التخطيط (مثال: غرفة التحكم الرئيسية)"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <button className="hmi-btn hmi-btn-neutral py-1 px-2" onClick={save}>
              <Plus className="w-3.5 h-3.5" /> حفظ التخطيط
            </button>
            <button className="hmi-btn hmi-btn-amber py-1 px-2" onClick={() => apply(buildFromPicks())}>
              <MonitorUp className="w-3.5 h-3.5" /> فتح الآن ({picked.length})
            </button>
          </div>
        </section>

        {/* تخطيطات جاهزة ومحفوظة */}
        <section className="space-y-2">
          <div className="text-xs font-bold">تخطيطات جاهزة:</div>
          <div className="flex flex-wrap gap-2">
            {presets.map((p) => (
              <div key={p.name} className="rounded border px-2 py-1.5 text-[11px]" style={{ borderColor: "var(--line)" }}>
                <div className="font-bold">{p.name}</div>
                <div className="font-mono text-[10px] text-slate-400">{describeLayout(p)}</div>
                <button className="hmi-btn hmi-btn-neutral py-0.5 px-2 mt-1" onClick={() => apply(p)}>
                  تطبيق
                </button>
              </div>
            ))}
          </div>
        </section>

        {layouts.length > 0 && (
          <section className="space-y-2">
            <div className="text-xs font-bold">تخطيطاتك المحفوظة:</div>
            <div className="space-y-1.5">
              {layouts.map((l) => (
                <div key={l.name} className="flex flex-wrap items-center gap-2 rounded border px-2 py-1.5 text-[11px]" style={{ borderColor: "var(--line)" }}>
                  <span className="font-bold">{l.name}</span>
                  <span className="font-mono text-[10px] text-slate-400">{l.items.length} نافذة</span>
                  <span className="flex-1" />
                  <button className="hmi-btn hmi-btn-amber py-0.5 px-2" onClick={() => apply(l)}>
                    تطبيق
                  </button>
                  <button
                    className="hmi-btn hmi-btn-neutral py-0.5 px-2"
                    title="فتح الشاشة الأولى فقط للاختبار"
                    onClick={() => openWindow(l.items[0]?.path || "live", { kiosk, ...l.items[0] })}
                  >
                    فتح واحدة
                  </button>
                  <button
                    className="hmi-btn hmi-btn-stop py-0.5 px-2"
                    onClick={() => setLayouts(deleteLayout(l.name, userName))}
                    aria-label={`حذف ${l.name}`}
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </div>
              ))}
            </div>
          </section>
        )}

        <p className="text-[10.5px] leading-relaxed text-slate-500">
          ملاحظة: التوزيع التلقائي يحتاج Chrome/Edge على سطح المكتب مع السماح بقراءة الشاشات. في المتصفحات
          الأخرى تُفتح النوافذ بإحداثيات مقترحة ويمكنك سحبها؛ وكل النوافذ تبقى متزامنة على أي حال
          (نفس حالة الخط، نفس تأكيد الإنذارات، نفس الفلاتر).
        </p>
      </div>
    </div>
  );
};
