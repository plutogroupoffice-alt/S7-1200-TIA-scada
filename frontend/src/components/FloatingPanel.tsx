import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { GripVertical, Minimize2, RotateCcw } from "lucide-react";

/**
 * لوحة عائمة قابلة للسحب وتغيير الحجم — تُستخدم لبطاقة «لوحة مفاتيح التشغيل الرئيسية».
 *
 * لماذا؟ المشغّل يحتاج ينقل المفاتيح بعيداً عن نقطة يراقبها في المخطط، أو يكبيرها وقت
 * التشغيل اليدوي، أو يصغّرها وقت المراقبة. اللوحة تُسحب من رأسها وتُكبَّر من مقبضها،
 * وتُحفظ مكانها/حجمها لكل مستخدم، ولا تخرج أبداً عن حدود شاشة الخط (clamp) حتى لا
 * تختفي خلف الحافة أو تتقاطع مع بقية العناصر بلا إرادة المستخدم.
 */

interface Geometry {
  x: number;
  y: number;
  w: number;
  h: number;
}

interface Props {
  /** مفتاح التخزين المحلي (مثلاً scada-keypad) */
  storageKey: string;
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  /** الحاوية التي تُثبَّت داخلها اللوحة (البطاقة absolute بداخلها) */
  boundsRef: React.RefObject<HTMLDivElement | null>;
  defaultWidth?: number;
  defaultHeight?: number;
  minWidth?: number;
  minHeight?: number;
  maxWidth?: number;
  maxHeight?: number;
  /** ركن الظهور الأول (قبل أي سحب) */
  defaultPlacement?: "top-right" | "bottom-left";
  /** أزرار إضافية في الرأس */
  actions?: React.ReactNode;
  children: React.ReactNode;
  /** فتح/غلق الطي إلى شريط صغير */
  collapsible?: boolean;
}

const GAP = 10;

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), Math.max(min, max));

export const FloatingPanel: React.FC<Props> = ({
  storageKey,
  title,
  subtitle,
  boundsRef,
  defaultWidth = 340,
  defaultHeight = 520,
  minWidth = 280,
  minHeight = 260,
  maxWidth = 620,
  maxHeight = 900,
  defaultPlacement = "top-right",
  actions,
  children,
  collapsible = true,
}) => {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [geo, setGeo] = useState<Geometry | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [dragging, setDragging] = useState(false);
  const dragRef = useRef<{ startX: number; startY: number; base: Geometry; mode: "move" | "resize-left" | "resize-right" } | null>(
    null
  );

  const bounds = useCallback((): { width: number; height: number } => {
    const el = boundsRef.current;
    if (!el) return { width: 1200, height: 700 };
    return { width: el.clientWidth, height: el.clientHeight };
  }, [boundsRef]);

  /**
   * موضع ابتدائي داخل المساحة. الافتراضي هنا ركن سفلي-أيسر: صف بطاقات القراءة أعلى
   * المخطط يجب أن يبقى ظاهراً بالكامل قبل أن يقرر المشغّل أين يسحب اللوحة.
   */
  const defaultGeo = useCallback((): Geometry => {
    const b = bounds();
    const w = Math.min(defaultWidth, Math.max(minWidth, b.width - 24));
    const h = Math.min(defaultHeight, Math.max(minHeight, b.height - 24));
    if (defaultPlacement === "bottom-left") return { x: GAP, y: Math.max(GAP, b.height - h - GAP), w, h };
    return { x: Math.max(GAP, b.width - w - GAP), y: GAP, w, h };
  }, [bounds, defaultWidth, defaultHeight, minWidth, minHeight, defaultPlacement]);

  /**
   * تثبيت اللوحة داخل حدود شاشة الخط. لو الحاوية أقصر من الحد الأدنى (شاشة تشغيل قصيرة)
   * تُصغَّر اللوحة بقدر الحاوية بدل أن تخرج عن حدودها وتغطي ما تحتها.
   */
  const applyBounds = useCallback(
    (g: Geometry): Geometry => {
      const b = bounds();
      const maxW = Math.max(200, Math.min(maxWidth, b.width - GAP * 2));
      const maxH = Math.max(160, Math.min(maxHeight, b.height - GAP * 2));
      const w = clamp(g.w, Math.min(minWidth, maxW), maxW);
      const h = clamp(g.h, Math.min(minHeight, maxH), maxH);
      const x = clamp(g.x, GAP, Math.max(GAP, b.width - w - GAP));
      const y = clamp(g.y, GAP, Math.max(GAP, b.height - h - GAP));
      return { x, y, w, h };
    },
    [bounds, minWidth, minHeight, maxWidth, maxHeight]
  );

  // استعادة الموضع المحفوظ (لكل مستخدم/جهاز) بعد معرفة أبعاد الحاوية
  useLayoutEffect(() => {
    let saved: Geometry | null = null;
    try {
      const raw = localStorage.getItem(storageKey);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (
          parsed &&
          Number.isFinite(parsed.x) &&
          Number.isFinite(parsed.y) &&
          Number.isFinite(parsed.w) &&
          Number.isFinite(parsed.h)
        ) {
          saved = parsed as Geometry;
        }
      }
    } catch {
      saved = null;
    }
    setGeo(applyBounds(saved || defaultGeo()));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storageKey]);

  // الحفاظ على اللوحة داخل الحدود عند تغيير حجم النافذة أو الخروج من ملء الشاشة
  useEffect(() => {
    const onResize = () => setGeo((g) => (g ? applyBounds(g) : defaultGeo()));
    window.addEventListener("resize", onResize);
    let ro: ResizeObserver | null = null;
    if (boundsRef.current && typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(onResize);
      ro.observe(boundsRef.current);
    }
    return () => {
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
    };
  }, [applyBounds, defaultGeo, boundsRef]);

  const persist = (g: Geometry) => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(g));
    } catch {
      /* التخزين قد يكون مقفلاً في وضع التصفح الخاص — الموضع يبقى في الجلسة */
    }
  };

  const startDrag = (mode: "move" | "resize-left" | "resize-right") => (e: React.PointerEvent) => {
    if (!geo) return;
    if ((e.target as HTMLElement).closest("[data-no-drag]")) return;
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    dragRef.current = { startX: e.clientX, startY: e.clientY, base: geo, mode };
    setDragging(true);
  };

  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    const dx = e.clientX - d.startX;
    const dy = e.clientY - d.startY;
    const b = d.base;
    if (d.mode === "move") {
      setGeo(applyBounds({ ...b, x: b.x + dx, y: b.y + dy }));
      return;
    }
    // تغيير الحجم من الحافة اليسرى/اليمنى: الحافة المقابلة تبقى ثابتة
    if (d.mode === "resize-left") {
      const nextW = clamp(b.w - dx, minWidth, Math.min(maxWidth, bounds().width - GAP * 2));
      const nextX = b.x + (b.w - nextW);
      setGeo(applyBounds({ x: nextX, y: b.y, w: nextW, h: b.h }));
      return;
    }
    const nextW = clamp(b.w + dx, minWidth, Math.min(maxWidth, bounds().width - GAP * 2));
    setGeo(applyBounds({ x: b.x, y: b.y, w: nextW, h: b.h }));
  };

  const endDrag = () => {
    if (!dragRef.current) return;
    dragRef.current = null;
    setDragging(false);
    setGeo((g) => {
      if (g) persist(g);
      return g;
    });
  };

  const resizeVertical = (e: React.PointerEvent) => {
    const startY = e.clientY;
    const startH = collapsed ? 56 : geo?.h ?? defaultHeight;
    const move = (ev: PointerEvent) => {
      const maxH = Math.max(160, Math.min(maxHeight, bounds().height - GAP * 2));
      const nextH = clamp(startH + (ev.clientY - startY), Math.min(minHeight, maxH), maxH);
      setGeo((g) => (g ? applyBounds({ ...g, h: nextH }) : g));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      setGeo((g) => {
        if (g) persist(g);
        return g;
      });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    e.preventDefault();
  };

  const reset = () => {
    const g = defaultGeo();
    setGeo(g);
    setCollapsed(false);
    persist(g);
  };

  const style: React.CSSProperties = geo
    ? { left: geo.x, top: geo.y, width: geo.w, height: collapsed ? undefined : geo.h }
    : { right: GAP, top: GAP, width: defaultWidth };

  return (
    <div
      ref={panelRef}
      className={`absolute z-30 flex flex-col rounded-xl border shadow-2xl overflow-hidden ${
        dragging ? "select-none" : ""
      }`}
      style={{
        ...style,
        background: "var(--surface)",
        borderColor: dragging ? "var(--warn, #f59e0b)" : "var(--line)",
        boxShadow: "0 18px 48px rgba(2, 8, 20, .55)",
        opacity: geo ? 1 : 0.98,
      }}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onDoubleClick={(e) => {
        if ((e.target as HTMLElement).closest("[data-no-drag]")) return;
        reset();
      }}
    >
      {/* رأس اللوحة = مقبض السحب */}
      <div
        className="flex items-center justify-between gap-2 px-2.5 py-2 cursor-grab active:cursor-grabbing shrink-0"
        style={{
          borderBottom: "1px solid var(--line)",
          background: "linear-gradient(180deg, rgba(245,158,11,.10), transparent)",
          touchAction: "none",
        }}
        onPointerDown={startDrag("move")}
        title="اسحب من هنا لنقل اللوحة · انقر مرتين لإرجاعها لمكانها"
      >
        <div className="flex items-center gap-1.5 min-w-0">
          <GripVertical className="w-4 h-4 opacity-60 shrink-0" />
          <div className="min-w-0">
            <div className="text-[11.5px] font-extrabold truncate">{title}</div>
            {subtitle && (
              <div className="text-[9.5px] truncate" style={{ color: "var(--text-muted)" }}>
                {subtitle}
              </div>
            )}
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0" data-no-drag>
          {actions}
          {collapsible && (
            <button
              onClick={() => setCollapsed((c) => !c)}
              className="hmi-btn hmi-btn-neutral hmi-btn-sm"
              title={collapsed ? "توسيع اللوحة" : "طي اللوحة"}
            >
              <Minimize2 className="w-3 h-3" />
            </button>
          )}
          <button onClick={reset} className="hmi-btn hmi-btn-neutral hmi-btn-sm" title="إرجاع اللوحة لمكانها وحجمها الأصلي">
            <RotateCcw className="w-3 h-3" />
          </button>
        </div>
      </div>

      {!collapsed && (
        <>
          <div
            className="flex-1 min-h-0 overflow-y-auto"
            style={{ scrollbarGutter: "stable", paddingInlineEnd: 2 }}
          >
            {children}
          </div>
          {/* مقابض تغيير العرض */}
          <span
            onPointerDown={startDrag("resize-left")}
            className="absolute left-0 top-10 bottom-1 w-1 cursor-ew-resize"
            style={{ background: "transparent" }}
            title="اسحب لتغيير عرض اللوحة"
            aria-hidden
          />
          <span
            onPointerDown={startDrag("resize-right")}
            className="absolute right-0 top-10 bottom-1 w-1 cursor-ew-resize"
            style={{ background: "transparent" }}
            title="اسحب لتغيير عرض اللوحة"
            aria-hidden
          />
          {/* مقبض تغيير الارتفاع */}
          <span
            onPointerDown={resizeVertical}
            className="absolute left-1/2 -translate-x-1/2 bottom-0 h-2 w-14 cursor-ns-resize rounded-t"
            style={{ background: "linear-gradient(180deg, transparent, rgba(148,163,184,.35))" }}
            title="اسحب لتغيير ارتفاع اللوحة"
            aria-hidden
          />
          <span className="absolute bottom-0 right-0 w-3 h-3 border-r-2 border-b-2 opacity-40 pointer-events-none" style={{ borderColor: "var(--text-muted)" }} />
        </>
      )}
    </div>
  );
};
