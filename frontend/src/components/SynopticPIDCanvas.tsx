import React from "react";
import { numLocale } from "../format";

export type EquipmentKey =
  | "SAQ_MEZ"
  | "SCALE"
  | "GATE_MEZ"
  | "OIL_PMP"
  | "MIXER"
  | "GATE_MIX"
  | "SC_MIX"
  | "SAQ_FIN";

export interface MaterialStockRow {
  id: number;
  name: string;
  category_name?: string;
  code?: string;
  current_stock_kg: number;
  is_oil_liquid?: boolean;
  is_manual_micro?: boolean;
}

/** سياق أمر التشغيل النشط — كل قراءة على المخطط تُشتق منه (أو من الـ PLC الحقيقي). */
export interface LineContext {
  active: boolean;
  status?: string | null;
  order_number?: string | null;
  customer_name?: string | null;
  recipe_code?: string | null;
  recipe_name?: string | null;
  batch_size_kg?: number | null;
  /** وزن خامات الصوامع فقط — هو ما يُكتب في WEIGHT_SP (وليس وزن الباتشة الكامل) */
  raw_weight_kg?: number | null;
  /** مجموع الإضافات اليدوية للباتشة (مصدره أمر التشغيل) */
  manual_add_kg?: number | null;
  planned_batches?: number | null;
  completed_batches?: number | null;
  total_required_kg?: number | null;
  actual_produced_kg?: number | null;
  oil_enabled?: boolean | null;
  oil_liters?: number | null;
  mix_time_s?: number | null;
  feed?: Array<{ code: string; name: string; kg_per_batch: number; percentage: number }>;
  manual?: Array<{ code: string; name: string; kg_per_batch: number; percentage: number }>;
  oil?: Array<{ code: string; name: string; kg_per_batch: number; percentage: number }>;
  batch_index?: number | null;
  batch_number?: string | null;
  batch_target_kg?: number | null;
  silo_no?: number | null;
}

interface Props {
  values: Record<string, any>;
  isLive: boolean;
  /** Opens the equipment faceplate (operating panel). */
  onSelectUnit: (key: EquipmentKey) => void;
  /** Clicking the machine body operates it directly (industrial HMI behaviour). */
  onToggleUnit?: (key: EquipmentKey) => void;
  /** True when the signed-in role may actually command the line right now. */
  operable?: boolean;
  /** قراءات أمر التشغيل النشط (مصدر كل رقم موروث) */
  context?: LineContext | null;
  /** Real warehouse balances (kg) — the only source of silo / tank figures. */
  materials?: MaterialStockRow[];
  /**
   * زر الاستكمال بعد الإضافة اليدوية (2.10.18).
   * `onResume` يُرسل RESUME_BTN إلى وحدة التحكم؛ `canResume` يُقرأ من صلاحية الدور
   * وحالة الاتصال. الحالة `manualAdd` هي حكم النظام على الوزن المرصود.
   */
  onResume?: () => void;
  canResume?: boolean;
  resumeBusy?: boolean;
  manualAdd?: {
    waiting: boolean;
    expected_kg?: number | null;
    added_kg?: number | null;
    difference_kg?: number | null;
    tolerance_kg?: number | null;
    satisfied?: boolean;
    verdict_ar?: string | null;
  } | null;
  /**
   * Configured raw-material silos. When omitted a single «صومعة الخام» is drawn using the
   * aggregated real raw-stock figure (never a fabricated level).
   */
  silos?: Array<{ name: string; stock: string }>;
}

function statePalette(run: boolean, fault: boolean, isLive: boolean) {
  if (!isLive) {
    return { stroke: "#71879c", fill: "#1E293B", badgeBg: "#1E293B", badgeTxt: "#B6C6D6", label: "OFFLINE" };
  }
  if (fault) {
    return { stroke: "#EF4444", fill: "#7F1D1D", badgeBg: "#DC2626", badgeTxt: "#FFFFFF", label: "FAULT" };
  }
  if (run) {
    return { stroke: "#22C55E", fill: "#14532D", badgeBg: "#16A34A", badgeTxt: "#FFFFFF", label: "RUN" };
  }
  return { stroke: "#8ea6bb", fill: "#1E293B", badgeBg: "#334155", badgeTxt: "#E2E8F0", label: "STOP" };
}

/** Reusable 3-Phase Finned Geared Industrial Motor SVG Group */
const FinnedMotor: React.FC<{ x: number; y: number; run: boolean; fault: boolean; isLive: boolean; scale?: number }> = ({
  x,
  y,
  run,
  fault,
  isLive,
  scale = 1,
}) => {
  const pal = statePalette(run, fault, isLive);
  return (
    <g transform={`translate(${x},${y}) scale(${scale})`} className={fault ? "anim-fault-blink" : ""}>
      {/* Gearbox Reducer Block */}
      <rect x="0" y="6" width="18" height="24" rx="2" fill="#334155" stroke={pal.stroke} strokeWidth="1.6" />
      <circle cx="9" cy="18" r="4.5" fill="#0F172A" stroke={pal.stroke} strokeWidth="1.4" />
      {/* Motor Stator Body with Cooling Fins */}
      <rect x="18" y="3" width="34" height="30" rx="3" fill={pal.fill} stroke={pal.stroke} strokeWidth="2" />
      <line x1="22" y1="8" x2="48" y2="8" stroke={pal.stroke} strokeWidth="1.1" opacity="0.8" />
      <line x1="22" y1="13" x2="48" y2="13" stroke={pal.stroke} strokeWidth="1.1" opacity="0.8" />
      <line x1="22" y1="18" x2="48" y2="18" stroke={pal.stroke} strokeWidth="1.1" opacity="0.8" />
      <line x1="22" y1="23" x2="48" y2="23" stroke={pal.stroke} strokeWidth="1.1" opacity="0.8" />
      <line x1="22" y1="28" x2="48" y2="28" stroke={pal.stroke} strokeWidth="1.1" opacity="0.8" />
      {/* Fan Cowling & Terminal Box */}
      <path d="M52,5 L59,9 L59,27 L52,31 Z" fill="#1E293B" stroke={pal.stroke} strokeWidth="1.6" />
      <rect x="27" y="-3" width="14" height="6" rx="1" fill="#0F172A" stroke={pal.stroke} strokeWidth="1.2" />
    </g>
  );
};

/** Tag Nameplate Pill on P&ID */
/* ---- وصولية: كل معدة عنصر قابل للتركيز ويُدار بلوحة المفاتيح أيضاً ---- */
const a11yProps = (label: string, onActivate?: () => void) =>
  onActivate
    ? {
        role: "button" as const,
        tabIndex: 0,
        "aria-label": label,
        onKeyDown: (e: React.KeyboardEvent) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onActivate();
          }
        },
      }
    : {};

/* ---- رسم جسم الصومعة (يُستخدم مفرداً ومتعدداً) ---- */
const SiloArt: React.FC<{ scale?: number; legs?:boolean }> = ({ scale = 1, legs=true }) => (
  <g transform={`scale(${scale})`}>
    <rect x="52" y="-8" width="14" height="8" fill="#71879a" stroke="#546b7d" strokeWidth="1" />
    <polygon points="0,26 59,0 118,26" fill="url(#steelCyl)" stroke="#546b7d" strokeWidth="1.8" />
    <rect x="0" y="26" width="118" height="200" fill="url(#steelCyl)" stroke="#546b7d" strokeWidth="1.8" />
    {[56, 88, 120, 152, 184, 212].map((ry) => (
      <line key={ry} x1="3" y1={ry} x2="115" y2={ry} stroke="#71879a" strokeWidth="1.2" />
    ))}
    <rect x="98" y="46" width="8" height="162" rx="2" fill="#33505e" stroke="#546b7d" />
    <polygon points="0,226 118,226 76,286 42,286" fill="url(#steelCyl)" stroke="#546b7d" strokeWidth="1.8" />
    {legs && <><line x1="12" y1="226" x2="12" y2="410" stroke="#546b7d" strokeWidth="5" />
    <line x1="106" y1="226" x2="106" y2="410" stroke="#546b7d" strokeWidth="5" /></>}
    <rect x="45" y="286" width="28" height="11" fill="#546b7d" stroke="#71879a" strokeWidth="1" />
  </g>
);

/** صومعة صغيرة عند تعدّد الصوامع: الرسم يُصغَّر أما بطاقة القراءة فتبقى بمقاس ثابت مقروء. */
const MiniSilo: React.FC<{
  x: number;
  y: number;
  scale: number;
  tag: string;
  name: string;
  stock: string;
  perBatch?: string;
  onClick?: () => void;
}> = ({ x, y, scale, tag, name, stock, perBatch, onClick }) => {
  const bodyTop = y + 26 * scale;
  const cx = x + 59 * scale;
  const short = name.length > 9 ? `${name.slice(0, 8)}…` : name;
  return (
    <g className={onClick ? "pid-machine" : ""} onClick={onClick} {...a11yProps(`${tag} — ${name}`, onClick)}>
      <g transform={`translate(${x}, ${y})`}>
        <SiloArt scale={scale} />
      </g>
      <text x={cx} y={bodyTop + 22} textAnchor="middle" fill="#FFB703" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="9" fontWeight="800" fontFamily="JetBrains Mono">
        {tag}
      </text>
      <text x={cx} y={bodyTop + 37} textAnchor="middle" fill="#E2E8F0" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="9.5" fontWeight="700" fontFamily="Cairo">
        {short}
      </text>
      <text x={cx - 4} y={bodyTop + 54} textAnchor="middle" fill="#4ADE80" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="10" fontWeight="800" fontFamily="JetBrains Mono">
        {stock}
      </text>
      <text x={cx - 4} y={bodyTop + 65} textAnchor="middle" fill="#94A3B8" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="8" fontWeight="700" fontFamily="Cairo">
        كجم
      </text>
      {perBatch && (
        <text x={cx} y={bodyTop + 80} textAnchor="middle" fill="#7DD3FC" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="8.5" fontWeight="700" fontFamily="Cairo">
          {perBatch}
        </text>
      )}
    </g>
  );
};

/**
 * 2.11.4 — بطاقة تعريف المعدّة **فوق رأسها** لا فوق جسمها.
 *
 * الشكوى: «مستطيل التاج نيم عامل أوفرلاب مع الساقية… مش احترافي خالص».
 * السبب كان هندسياً: البطاقة كانت تُرسم عند نقطة ثابتة (مثلاً `y=92`) بينما رأس
 * الساقية كامل من `y=32` إلى `y=126`، فتقع البطاقة **على** الرأس والمحرّك.
 *
 * الحل هنا ليس إزاحة أرقام بالتجربة، بل **قياس الفراغ الحقيقي** لكل معدة:
 *   • `clearTop` = أعلى نقطة في جسم المعدّة (أو محرّكها) داخل نطاق البطاقة.
 *   • `clearBottom` = أخفض نقطة في أي عنصر أعلى المعدّة (صندوق مقياس، مؤقت، عدّاد).
 *   • البطاقة تُوضع في منتصف الفراغ بين الاثنين — أي **فوق الرأس فعلياً** وبلا
 *     تقاطع معه، وبلا مغادرة المنطقة الظاهرة من المخطط.
 *
 * كما أن البطاقة **متماثلة حول محور المعدّة** (`x` = محور الرأس) لأن المحور هو ما
 * يُقرأ بصرياً كـ«تاج» للمعدّة، لا حرفها الأيمن.
 */
const CompactTag: React.FC<{
  /** محور المعدّة الرأسي — البطاقة تتمركز حوله */
  x: number;
  /** الإحداثي المقترح (يُصحَّح تلقائياً)، يُهمَل إن مُرِّر `clearTop` */
  y: number;
  tag: string;
  title: string;
  run: boolean;
  fault: boolean;
  isLive: boolean;
  value?: string;
  /** أعلى نقطة في جسم المعدّة/محرّكها — البطاقة تبقى فوقها */
  clearTop?: number;
  /** أخفض نقطة في العناصر التي تعلو المعدّة — البطاقة تبقى تحتها */
  clearBottom?: number;
}> = ({ x, y, tag, title, run, fault, isLive, value, clearTop, clearBottom }) => {
  const pal = statePalette(run, fault, isLive);
  const H = 16;
  const GAP = 4;
  // العرض يُشتق من المحتوى نفسه حتى لا يتلامس الاسم العربي مع الرقم في البطاقات
  // الطويلة مثل «ساقية المنتج النهائي 950/1000». 6.0px للحرف العربي بخط Cairo 8.8
  // هو المتوسط المقيس، و52px سابقة للوسم، و7px تنفّس على كل طرف.
  const titleW = Math.round(title.length * 6.0);
  const valueW = value ? Math.round(value.length * 5.6) + 10 : 0;
  const w = Math.max(150, 20 + titleW + valueW + 14);

  // الوضع الرأسي: البطاقة تبقى **تحت** أي عنصر يعلو المعدّة وفوق رأس المعدّة.
  // أعلى موضع مسموح = clearTop - H - GAP، وأدنى موضع مسموح = clearBottom + GAP.
  let top = y;
  if (clearTop !== undefined) {
    // «فوق الرأس من الأعلى» — أي مُلاصقة للمعدّة بهامش 4px، لا في منتصف الفراغ،
    // لأن البطاقة البعيدة تحتاج سلك ربط وتُقرأ كأنها لمعدّة أخرى.
    const highest = clearTop - H - GAP;
    const lowest = clearBottom !== undefined ? clearBottom + GAP : highest;
    top = lowest > highest
      ? // فراغ أضيق من البطاقة: الأولوية لعدم تغطية رأس المعدّة نفسها
        highest
      : highest;
  }

  return (
    <g transform={`translate(${x - w / 2},${top})`} pointerEvents="none">
      {/* خلفية معتمة تحمي النص من أي خط أنابيب يمرّ تحته */}
      <rect x="0" y="0" width={w} height={H} rx="3" fill="#050B12" stroke="#1E3A55" strokeWidth="1" opacity="0.97" />
      <circle cx="8.5" cy={H / 2} r="2.9" fill={pal.stroke} />
      <text x="15.5" y={H / 2 + 3.1} fill="#FFB703" fontSize="8.6" fontWeight="800" fontFamily="JetBrains Mono">
        {tag}
      </text>
      <text x="54" y={H / 2 + 3.1} fill="#E2E8F0" fontSize="8.8" fontWeight="700" fontFamily="Cairo">
        {title}
      </text>
      {value && (
        <text
          x={w - 7}
          y={H / 2 + 3.1}
          textAnchor="end"
          fill="#7DD3FC"
          fontSize="8.6"
          fontWeight="700"
          fontFamily="JetBrains Mono"
        >
          {value}
        </text>
      )}
    </g>
  );
};


/* ============================================================================
   2.11.1 — عدّاد سبع شرائح (Seven-Segment) بجوار المعدّة نفسها
   ============================================================================

   لماذا اختفت «كروت المؤقتات» الثلاثة: كانت ثلاثة صناديق 340×58 في شريطٍ أعلى
   المخطط، أي ثلاث كتل كبيرة على مسافة من المعدّة التي تعدّ الزمن. المشغّل يقرأ
   «مؤقت الخلط» ثم يبحث بعينه عن الخلاط على اللوحة. هنا العدّاد ملتصق بالمعدّة
   التي يخصّها، على مقياسٍ صغير (≈92×62) لا يزاحم الرسم ولا يغطّي وسم أي معدة.

   التصميم الهندسي (مطابق لأجهزة قياس غرفة التحكم):
     • شرائح سداسية الأطراف مرسومة كمضلّعات، لا خطّ رقمي: الشكل يُقرأ من مسافة
       ويُعرف فوراً أنه عدّاد زمن، لا نصّ عادي.
     • المتبقّي هو الرقم الكبير (ثلاث خانات + خانتان بصيغة mm:ss فوق 599 ث).
     • الشريحة المطفأة `#0F1D2A`، والمضاءة بلون المعدّة مع توهّج خفيف، فتتماسك
       هوية العدّاد مع المعدّة. اللون حيادي `#7C93A8` حين تكون المعدّة متوقفة،
       فلا يُوهم المشغّل أن هناك عدّاً يجري.
     • ≤ 5 ثوانٍ: العدّاد كلّه أحمر `#F87171` مع نبض — تحذير قبل انتهاء الزمن.
     • سطر صغير أسفل الرقم للضبط والمنقضي، وبلا أي لافتة فوق العدّاد.

   الوحدة (unit): كل الأبعاد أدناه نسبية داخل الوحدة 92×62، فيمكن تكبيرها أو
   تصغيرها بمضاعف `scale` دون إعادة حساب أي إحداثي.
*/
const SEG_MAP: Record<string, string[]> = {
  "0": ["a", "b", "c", "d", "e", "f"],
  "1": ["b", "c"],
  "2": ["a", "b", "g", "e", "d"],
  "3": ["a", "b", "g", "c", "d"],
  "4": ["f", "g", "b", "c"],
  "5": ["a", "f", "g", "c", "d"],
  "6": ["a", "f", "g", "e", "c", "d"],
  "7": ["a", "b", "c"],
  "8": ["a", "b", "c", "d", "e", "f", "g"],
  "9": ["a", "b", "c", "d", "f", "g"],
  "-": ["g"],
  " ": [],
};

/* خانة واحدة 11×19، سمك الشريحة 2.7، فجوة 0.45 — نسخة مصغّرة من الخانة
   الكبيرة المستخدمة في أجهزة القياس، محسوبة لتُقرأ عند عرض SVG الكامل. */
/* خانة رقمية واحدة 18×30: سمك الشريحة 2.8، فجوة 0.5 بين الشرائح المتجاورة.
   النسب هي نسب عدّاد صناعي حقيقي: الطول ≈ 2.6× العرض، والسماكة ≈ 9% الارتفاع،
   لأن الشريحة الأسمك من ذلك تُلحم الأرقام ببعضها فتُقرأ خطأً من بعيد. */
const PAINEL_W = 96;
const PAINEL_H = 56;
/** إزاحة أفقية لمجموعة الخانات داخل اللوحة (لضبط التوسيط بصرياً). */
const DIGIT_DX = -2.5;
/** ارتفاع بداية الخانات من أعلى اللوحة. */
const DIGIT_DY = 19;
const SEG_DW = 18;
const SEG_DH = 30;
const SEG_TK = 2.8;

/** يبني مضلّع شريحة سداسية الأطراف من أزواج الإحداثيات. */
const segPoly = (coords: number[]) => {
  const out: string[] = [];
  for (let i = 0; i < coords.length; i += 2) out.push(`${coords[i]},${coords[i + 1]}`);
  return out.join(" ");
};

/** شريحة أفقية ممتدة بين الحافتين اليمنى واليسرى بخانة العرض SEG_DW. */
const hSeg = (cy: number) => {
  const t = SEG_TK / 2;
  const a = SEG_TK;
  const b = SEG_DW - SEG_TK;
  return segPoly([a, cy, a + t, cy - t, b - t, cy - t, b, cy, b - t, cy + t, a + t, cy + t]);
};

/** شريحة رأسية بين (px, py) وطول len — تُستخدم للشرائح الأربع الجانبية. */
const vSeg = (px: number, py: number, len: number) => {
  const t = SEG_TK / 2;
  return segPoly([px, py, px + t, py + t, px + t, py + t + len, px, py + len + 2 * t, px - t, py + t + len, px - t, py + t]);
};

const SEGMENTS: Record<string, string> = (() => {
  const t = SEG_TK / 2;
  const mid = SEG_DH / 2;
  const lenV = mid - SEG_TK - 0.5; // طول الشريحة الرأسية بعد ترك فجوة عند المنتصف
  const yTop = SEG_TK + 0.5;
  const yBot = mid + t + 0.5;
  return {
    a: hSeg(SEG_TK),
    g: hSeg(mid),
    d: hSeg(SEG_DH - SEG_TK),
    f: vSeg(SEG_TK, yTop, lenV),
    b: vSeg(SEG_DW - SEG_TK, yTop, lenV),
    e: vSeg(SEG_TK, yBot, lenV),
    c: vSeg(SEG_DW - SEG_TK, yBot, lenV),
  };
})();

/** خانة رقمية واحدة — كل الشرائح تُرسم دائماً (المطفأة خافتة كجهاز حقيقي). */
export const SegDigit: React.FC<{ ch: string; x: number; y: number; on: string }> = ({ ch, x, y, on }) => {
  const lit = SEG_MAP[ch] ?? SEG_MAP[" "];
  return (
    <g transform={`translate(${x},${y})`}>
      {Object.entries(SEGMENTS).map(([seg, points]) => {
        const isOn = lit.includes(seg);
        return (
          <polygon
            key={seg}
            points={points}
            fill={isOn ? on : "#0E1B27"}
            opacity={isOn ? 1 : 0.9}
            style={isOn ? { filter: "url(#segGlow)" } : undefined}
          />
        );
      })}
    </g>
  );
};

/**
 * عدّاد زمن معدّة — يُرسم بجوار المعدّة داخل مخطط P&ID.
 *
 * `x`/`y` = الزاوية العليا اليسرى بوحدات الـviewBox، والوحدة **92×62** بالكامل
 * (تشمل لوحة العدّاد وسطر الضبط). الأرقام والعنوان كلها داخلها، فلا حاجة
 * لقياس أي شيء خارج الوحدة عند التموضع.
 */
const SevenSegTimer: React.FC<{
  x: number;
  y: number;
  /** وسم قصير: MIX · OIL · GATE */
  tag: string;
  /** المتبقّي بالثواني — قد يكون null حين لا اتصال */
  seconds: any;
  /** لون المعدّة — هو لون الإضاءة والوسم */
  color: string;
  /** هل المعدّة تعدّ الآن؟ (متوقفة ⇒ رقم حيادي بلا توهّج) */
  active: boolean;
  isLive: boolean;
  /** 2.11.4 — الزمن محفوظ من دورة متوقفة: يُقرأ وضوحاً لكن دون إيحاء بأنه يعدّ */
  frozen?: boolean;
  scale?: number;
}> = ({ x, y, tag, seconds, color, active, isLive, frozen = false, scale = 1 }) => {
  const ok = (n: any) => n !== null && n !== undefined && !Number.isNaN(Number(n));
  const has = isLive && ok(seconds);
  const remain = has ? Math.max(0, Math.round(Number(seconds))) : null;
  /* فوق 599 ثانية تُعرض د:ث بدل أربع خانات في ضيق — 90 دقيقة تُقرأ 90:00 */
  const txt =
    remain === null ? "---" : remain > 599 ? `${Math.floor(remain / 60)}:${String(remain % 60).padStart(2, "0")}` : String(remain).padStart(3, "0");
  const chars = txt.split("");
  const nearEnd = remain !== null && remain <= 5 && active && isLive && !frozen;
  const lit = nearEnd ? "#F87171" : active && has ? color : has ? "#8FA6BC" : "#334155";
  const gap = 4.0;
  const n = chars.length;
  const totalW = n * SEG_DW + (n - 1) * gap;
  const left = (PAINEL_W - totalW) / 2 + DIGIT_DX;
  const yDigits = DIGIT_DY;
  /* النقطتان تُرسمان في الفراغ بين الخانة الثانية والثالثة */
  const colonAt = left + 2 * SEG_DW + gap + (gap - 3) / 2;

  return (
    <g
      transform={`translate(${x},${y}) scale(${scale})`}
      pointerEvents="none"
      role="group"
      aria-label={`عدّاد ${tag}: ${has ? `${remain} ثانية متبقية` : "لا قراءة"}`}
    >
      {/* body: أسود كشاشة جهاز قياس، بإطار رفيع بلون المعدّة حين تعدّ */}
      <rect x={0} y={0} width={PAINEL_W} height={PAINEL_H} rx={4} fill="#03070C" stroke="#16324A" strokeWidth={1} />
      <rect x={1.6} y={1.6} width={PAINEL_W - 3.2} height={PAINEL_H - 3.2} rx={3} fill="#050C14" stroke={active && has ? lit : "#16324A"} strokeWidth={0.8} />
      {/* وسم المعدّة أعلى اليمين — دلالة صغيرة لا لافتة */}
      <text x={PAINEL_W / 2} y={13} textAnchor="middle" fill={active && has ? lit : "#64809B"} fontSize={7.4} fontWeight={800} fontFamily="JetBrains Mono" letterSpacing="0.14em">
        {tag}
      </text>
      {/* الخانات — من اليسار إلى اليمين كما في كل عدّاد رقمي */}
      {chars.map((ch, i) => (
        <SegDigit key={i} ch={/\d/.test(ch) ? ch : "-"} x={left + i * (SEG_DW + gap)} y={yDigits} on={lit} />
      ))}
      {/* نقطتا الفصل في صيغة د:ث */}
      {txt.includes(":") && (
        <g fill={lit}>
          <rect x={colonAt} y={yDigits + 8.5} width={2.2} height={2.2} rx={0.4} />
          <rect x={colonAt} y={yDigits + 18} width={2.2} height={2.2} rx={0.4} />
        </g>
      )}
      {/* 2.11.4 — علامة تثبيت: الزمن محفوظ لا يجري. مستطيلا الإيقاف القياسيان
          في أجهزة القياس، فلا يُقرأ الرقم كعدّاد دار. */}
      {frozen && has && (
        <g fill={color} opacity={0.95}>
          <rect x={PAINEL_W - 13} y={6} width={2.6} height={6} rx={0.7} />
          <rect x={PAINEL_W - 8.6} y={6} width={2.6} height={6} rx={0.7} />
        </g>
      )}
      {/* توهّج خفيف على الإطار فقط حين يكون العدّ نشطاً */}
      {active && has && !frozen && (
        <rect x={1.6} y={1.6} width={PAINEL_W - 3.2} height={PAINEL_H - 3.2} rx={3} fill="none" stroke={lit} strokeWidth={1.6} opacity={0.3} style={{ filter: "url(#segGlow)" }} />
      )}
    </g>
  );
};

export const SynopticPIDCanvas: React.FC<Props> = ({
  values: v,
  isLive,
  onSelectUnit,
  onToggleUnit,
  operable,
  materials,
  silos,
  context,
  onResume,
  canResume,
  resumeBusy,
  manualAdd,
}) => {
  /** Body click = operate the equipment; when commanding is not allowed it opens the faceplate. */
  const unitClick = (key: EquipmentKey) => {
    if (operable && onToggleUnit) onToggleUnit(key);
    else onSelectUnit(key);
  };
  /** Format a live PLC figure — never invent a default when the link is down. */
  const fmt = (x: any, d = 2) =>
    isLive && x !== null && x !== undefined && !Number.isNaN(Number(x)) ? Number(x).toFixed(d) : "---";
  /** نفس المنسّق بإشارة قصيرة — يُستخدم لعدّاد حلة الميزان فقط */
  const f = (x: any, d = 1) => fmt(x, d);

  const stockText = (pick: (m: MaterialStockRow) => boolean) => {
    const m = (materials || []).find(pick);
    if (!m) return "---";
    const kg = Number(m.current_stock_kg);
    if (!Number.isFinite(kg)) return "---";
    return `${Math.round(kg) === 0 ? "0" : Math.round(kg).toLocaleString(numLocale())} كجم`;
  };

  const oilStock = stockText((m) => !!m.is_oil_liquid);
  /** رصيد خامات الصوامع فقط (بلا الإضافات ولا الزيت) — نفس منطق WEIGHT_SP */
  const rawStock = (() => {
    if (!materials || !materials.length) return "---";
    const total = materials.reduce(
      (acc, m) => acc + (m.is_oil_liquid || m.is_manual_micro ? 0 : Number(m.current_stock_kg) || 0),
      0,
    );
    return `${Math.round(total).toLocaleString(numLocale())} كجم`;
  })();

  /* ---- كل رقم موروث من أمر التشغيل: يُقرأ هنا ولا يُحسب في الواجهة ---- */
  const ctx = context || null;
  const kgTxt = (x: any) =>
    x === null || x === undefined || Number.isNaN(Number(x)) ? "---" : Math.round(Number(x)).toLocaleString(numLocale());
  const numTxt = (x: any, d = 1) =>
    x === null || x === undefined || Number.isNaN(Number(x)) ? "---" : Number(x).toFixed(d);
  const woRawKg = ctx?.raw_weight_kg ?? null;
  const woManualKg = ctx?.manual_add_kg ?? null;
  const woOilL = ctx?.oil_liters ?? null;
  const woMixS = ctx?.mix_time_s ?? null;
  const woPlanned = ctx?.planned_batches ?? null;
  const woDone = ctx?.completed_batches ?? null;
  const woReqKg = ctx?.total_required_kg ?? null;
  const woProdKg = ctx?.actual_produced_kg ?? null;
  const woBatchNo = ctx?.batch_number ?? null;
  const woActive = !!ctx?.active;
  const ma = manualAdd || null;
  const resumeVisible = !!ma?.waiting || !!v.WAIT_ADD_LMP;

  /* ---- silo bank layout: comes from plant configuration (1…3 silos) ---- */
  const siloPerBatch = woActive && woRawKg !== null ? `${kgTxt(woRawKg)} كجم/باتشة` : "";
  const siloBank: any[] =
    silos && silos.length
      ? silos.slice(0, 3)
      : [{ name: "صومعة الخام", stock: rawStock }];
  const siloN = siloBank.length;
  const siloScale = siloN === 1 ? 1 : siloN === 2 ? 0.6 : 0.46;
  const siloStep = 118 * siloScale + (siloN === 2 ? 14 : 10);
  const siloOriginX = siloN === 1 ? 24 : 14;
  const siloY = siloN === 1 ? 156 : 190;
  const siloOutletY = siloY + 297 * siloScale;
  const siloCx = (i: number) => siloOriginX + i * siloStep + 59 * siloScale;
  const siloKgOnly = (t: any) => String(t ?? "---").replace(" كجم", "");
  /** مصرف الصوامع: نزول من مخرج كل صومعة إلى هيدر ثم إلى بطن الساقية */
  const siloSpoutPath = (() => {
    const headerY = 470;
    const bootX = 196;
    const bootY = 470;
    const drops = siloBank.map((_, i) => `M ${siloCx(i)} ${siloOutletY} V ${headerY}`).join(" ");
    return `${drops} M ${siloCx(0)} ${headerY} H ${bootX} L 216 496`;
  })();
  /** 2.11.4 — الخط يعمل؟ يُستخدم لتمييز «زمن محفوظ» عن «زمن يعدّ الآن». */
  const sysRun = !!v.SYS_RUN;
  const qSaqMez = !!v.Q_SAQ_MEZ;
  const qGateMez = !!v.Q_GATE_MEZ;
  const qMixer = !!v.Q_MIXER;
  const qOil = !!v.Q_OIL_PMP;
  const qGateMix = !!v.Q_GATE_MIX;
  const qScMix = !!v.Q_SC_MIX;
  const qSaqFin = !!v.Q_SAQ_FIN;

  const fltSaqMez = !!v.ALM_L_SQMZ;
  const fltScale = !!v.ALM_MB_SCALE || !!v.ALM_MAX_CAP;
  const fltGateMez = !!v.ALM_DUMP_TMO;
  const fltMixer = !!v.ALM_L_MIX;
  const fltOil = !!v.ALM_L_OIL;
  const fltGateMix = !!v.ALM_MXG_OPN || !!v.ALM_MXG_CLS;
  const fltScMix = !!v.ALM_L_SCMX;
  const fltSaqFin = !!v.ALM_L_SQFN;

  const netWt = Number(v.ACT_WEIGHT || 0);
  const spWt = Number(v.WEIGHT_SP || 0);
  const cutWt = Number(v.CUTOFF_WT || 0);
  const infWt = Number(v.INFLIGHT_WT || 0);
  const fillRatio = isLive && spWt > 0 ? Math.max(0, Math.min(1, netWt / spWt)) : 0;
  const hopperGrainH = Math.round(fillRatio * 88);

  const palSaqMez = statePalette(qSaqMez, fltSaqMez, isLive);
  const palScale = statePalette(!!v.WT_IS_STABLE, fltScale, isLive);
  const palGateMez = statePalette(qGateMez, fltGateMez, isLive);
  const palOil = statePalette(qOil, fltOil, isLive);
  const palMixer = statePalette(qMixer, fltMixer, isLive);
  const palGateMix = statePalette(qGateMix, fltGateMix, isLive);
  const palScMix = statePalette(qScMix, fltScMix, isLive);
  const palSaqFin = statePalette(qSaqFin, fltSaqFin, isLive);

  return (
    /* 2.10.20 — على شاشة الخط الحيّة كان المخطط يخرج من الإطار: عرضه الأدنى
       `min-w-[980px]` مع مقاس الـ SVG الداخلي يفرض عرضاً أكبر من العمود، فكان
       يُقصّ من اليسار (SILO-01) ومن اليمين (BIN-601) بدل أن يتصغّر.
       الآن: `max-w-full` + `h-auto` فقط — فيدخل كامل مهما كان عرض النافذة،
       و`overflow-x-auto` يبقى شبكة أمان إن كان العرض أقل من ~320px. */
    <div
      dir="ltr"
      className="w-full max-w-full rounded border-2 border-[#22354A] bg-[#071019] shadow-inner overflow-x-auto"
    >
      <svg
        viewBox="0 -38 1440 684"
        preserveAspectRatio="xMidYMid meet"
        role="group"
        aria-label="مخطط خط الخلط والتنسيب — استخدم Tab للتنقل بين المعدات وEnter للفتح أو التشغيل" className="w-full max-w-full h-auto block select-none">
        {/* ========================================================================== */}
        {/* 0. عدّادات الزمن — سبع شرائح بجوار المعدّة التي تعدّ الزمن (2.11.1)        */}
        {/* موضع كل عدّاد مُختار من المساحة الفارغة فعلياً في المخطط (تحقّق بصرياً    */}
        {/* بأنه لا يتقاطع مع أي وسم أو جسم معدّة):                                     */}
        {/*   • الخلاط MX-301      → يسار أعلى جسم الخلاط، فوق سقفه                 */}
        {/*   • خزان الزيت T-201   → يسار الخزان على الشبكة الفارغة                  */}
        {/*   • بوابة التفريغ GATE → يمين البوابة، في الفراغ قبل عمود EL-501          */}
        {/* ========================================================================== */}
        {/*
          2.11.4 — «المفروض أول ما أشوف على الشاشة أن في زمن متبقي للخلاط مع أن الخط متوقف».
          العدّاد كان يقرأ `MIX_REM_S` بلا تمييز الحالة، فحين يتوقف الخط يظهر رقم حيادي
          لا يقول للمشغّل إن هذه **شحنة عالقة لها زمن محفوظ**. الآن:
            • العدّاد يبقى مضيئاً بلون الخلاط ما دامت هناك شحنة معلنة (`MIX_HAS_BCH`)،
              لأن الزمن معلومة محفوظة في وحدة التحكم لا عدّاد دار.
            • حين يكون الخط متوقفاً والشحنة معلنة يُرسم شارة صغيرة «عالقة» بجانب العدّاد
              مع سهم يشير للاستكمال، فيصير العطل مرئياً لا مكتوماً.
        */}
        <SevenSegTimer
          x={356}
          y={300}
          tag="MIX"
          seconds={v.MIX_REM_S}
          color="#38BDF8"
          active={(qMixer && !fltMixer) || (!!v.MIX_HAS_BCH && Number(v.MIX_REM_S) > 0)}
          isLive={isLive}
          frozen={!!v.MIX_HAS_BCH && !sysRun}
        />
        {!!v.MIX_HAS_BCH && !sysRun && (() => {
          const remain = Number(v.MIX_REM_S) || 0;
          const label = remain > 0 ? `عالقة · ${remain} ث خلط متبقية` : "عالقة · الخلط انتهى والتفريغ ناقص";
          const bw = Math.max(118, label.length * 5.4 + 26);
          return (
            <g transform={`translate(${356 + (92 - bw) / 2},${300 + 66})`} pointerEvents="none" role="status">
              <rect x="0" y="0" width={bw} height="17" rx="8.5" fill="#1A1207" stroke="#B45309" strokeWidth="1.2" />
              <circle cx="9" cy="8.5" r="2.6" fill="#F59E0B" className="anim-fault-blink" />
              <text x="17" y="11.7" fill="#FCD34D" fontSize="8.4" fontWeight="800" fontFamily="Cairo">
                {label}
              </text>
            </g>
          );
        })()}
        <SevenSegTimer x={648} y={112} tag="OIL" seconds={v.OIL_REM_S} color="#FBBF24" active={qOil && !fltOil} isLive={isLive} />
        <SevenSegTimer x={872} y={392} tag="GATE" seconds={v.DISCH_REM_S} color="#FB923C" active={qGateMix && !fltScMix} isLive={isLive} />

        {/* ========================================================================== */}
        {/* 0. RESUME — زر استكمال الدورة بعد الإضافة اليدوية فقط (2.11.1)             */}
        {/* شريط المؤقتات الثلاثة أُزيل بالكامل: العدّادات صارت بجوار معدّاتها داخل    */}
        {/* المخطط (SevenSegTimer)، وهذا الموضع لم يبق فيه إلا زر الاستكمال لأنه      */}
        {/* زر أمر لا عدّاد — ووجوده فوق المخطط مقصود ليكون في مرمى العين.            */}
        {/* ========================================================================== */}
        {resumeVisible && (() => {
          const rw = 300;
          const rh = 46;
          const rx0 = 1104;
          const ry0 = 6;
          return (
            <g
              className={resumeBusy ? "" : "anim-fault-blink"}
              role="button"
              tabIndex={0}
              aria-label="استكمال الدورة بعد الإضافة اليدوية"
              style={{ cursor: canResume ? "pointer" : "not-allowed" }}
              onClick={() => {
                if (canResume && !resumeBusy) onResume?.();
              }}
              onKeyDown={(e) => {
                if ((e.key === "Enter" || e.key === " ") && canResume && !resumeBusy) onResume?.();
              }}
            >
              <rect
                x={rx0}
                y={ry0}
                width={rw}
                height={rh}
                rx={8}
                fill={canResume ? "#7C2D12" : "#1E293B"}
                stroke={canResume ? "#F97316" : "#475569"}
                strokeWidth={2.6}
              />
              <text x={rx0 + rw / 2} y={ry0 + 18} textAnchor="middle" fill="#FFFFFF" fontSize="12.5" fontWeight="900" fontFamily="Cairo">
                {resumeBusy ? "جاري الإرسال…" : "استكمال الدورة بعد الإضافة"}
              </text>
              <text x={rx0 + rw / 2} y={ry0 + 32} textAnchor="middle" fill="#FED7AA" fontSize="9" fontFamily="Cairo">
                {ma?.waiting
                  ? `مطلوب ${numTxt(ma?.expected_kg, 1)} · مرصود ${numTxt(ma?.added_kg, 1)} كجم`
                  : "بانتظار الإضافة اليدوية"}
              </text>
              <text x={rx0 + rw / 2} y={ry0 + 42} textAnchor="middle" fill={ma?.satisfied ? "#86EFAC" : "#FDBA74"} fontSize="7.6" fontFamily="Cairo" fontWeight="700">
                {ma?.satisfied
                  ? "الوزن مطابق — جاهز للاستكمال · RESUME_BTN %M70.4"
                  : `متبقٍّ ${numTxt(
                      Math.max(0, Number(ma?.expected_kg || 0) - Number(ma?.added_kg || 0)),
                      1,
                    )} كجم · RESUME_BTN %M70.4`}
              </text>
            </g>
          );
        })()}

        <defs>
          {/* توهّج شرائح العدّاد — ضوء خفيف كما في شاشة قياس حقيقية، لا نيون */}
          <filter id="segGlow" x="-40%" y="-40%" width="180%" height="180%">
            <feGaussianBlur stdDeviation="1.1" result="b" />
            <feMerge>
              <feMergeNode in="b" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          {/* Machined Cylindrical Steel Shading */}
          <MachineDefs/>
          <linearGradient id="grainFill" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#F59E0B" />
            <stop offset="100%" stopColor="#B45309" />
          </linearGradient>
          <linearGradient id="oilFill" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#FACC15" />
            <stop offset="100%" stopColor="#CA8A04" />
          </linearGradient>

          {/* Clip Paths for Moving Elevator Buckets & Screw Auger Flights */}
          <clipPath id="clipSaqFinWindow">
            <rect x="1113" y="115" width="24" height="370" rx="2" />
          </clipPath>
          <clipPath id="clipWeighHopper">
            <polygon points="385,152 565,152 565,222 512,276 438,276 385,222" />
          </clipPath>
        </defs>

        {/* Subtle Control-Room CAD Coordinate Grid */}
        <g stroke="#0E1D2D" strokeWidth="1">
          {[100, 200, 300, 400, 500].map((gy) => (
            <line key={gy} x1="0" y1={gy} x2="1440" y2={gy} />
          ))}
          {[240, 480, 720, 960, 1200].map((gx) => (
            <line key={gx} x1={gx} y1="-38" x2={gx} y2="646" />
          ))}
        </g>

        {/* Plant Floor Structural Steel Datum Line */}
        <line x1="20" y1="566" x2="1420" y2="566" stroke="#23374D" strokeWidth="3" />
        <text x="32" y="586" fill="#64748B" fontSize="10.5" fontFamily="JetBrains Mono">
          EL +0.00m PLANT FLOOR LEVEL | KINCO K606-24DR + BST106-M60S | LINE-01 FEED MIXING &amp; DOSING P&amp;ID
          {" | "}PLUTO GROUP
        </text>

        {/* ======================================================================== */}
        {/* 1. RAW MATERIAL SILO(S) — count comes from plant configuration         */}
        {siloN === 1 ? (
          <g className="pid-machine" {...a11yProps(`SILO-01 — ${siloBank[0].name}`)}>
            <g transform={`translate(${siloOriginX}, ${siloY})`}>
              <SiloArt />
              <text x="59" y="106" textAnchor="middle" fill="#FFB703" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="12" fontWeight="800" fontFamily="JetBrains Mono">
                SILO-01
              </text>
              <text x="59" y="128" textAnchor="middle" fill="#E2E8F0" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="13" fontWeight="800" fontFamily="Cairo">
                {siloBank[0].name}
              </text>
              <text x="59" y="149" textAnchor="middle" fill="#4ADE80" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="12" fontWeight="800" fontFamily="JetBrains Mono">
                {siloBank[0].stock}
              </text>
              {siloPerBatch && (
                <text x="59" y="167" textAnchor="middle" fill="#7DD3FC" paintOrder="stroke" stroke="#083f3b" strokeWidth="2.5" strokeLinejoin="round" fontSize="10.5" fontWeight="700" fontFamily="Cairo">
                  {siloPerBatch}
                </text>
              )}
            </g>
          </g>
        ) : (
          siloBank.map((sy, i) => (
            <MiniSilo
              key={`${sy.name}-${i}`}
              x={siloOriginX + i * siloStep}
              y={siloY}
              scale={siloScale}
              tag={`SILO-0${i + 1}`}
              name={sy.name}
              stock={siloKgOnly(sy.stock)}
            />
          ))
        )}

        {/* Gravity Feed Spout from Silos to Boot of Feeding Bucket Elevator */}
        {siloN === 1 ? (
          <>
            <path
              d="M 83 453 L 83 470 L 196 470 L 216 496"
              fill="none"
              stroke="#334155"
              strokeWidth="12"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d="M 83 453 L 83 470 L 196 470 L 216 496"
              fill="none"
              stroke={qSaqMez && isLive ? "#F59E0B" : "#1E293B"}
              strokeWidth="5"
              className={qSaqMez && isLive ? "pipe-flow-grain" : ""}
            />
          </>
        ) : (
          <>
            <path
              d={siloSpoutPath}
              fill="none"
              stroke="#334155"
              strokeWidth="10"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d={siloSpoutPath}
              fill="none"
              stroke={qSaqMez && isLive ? "#F59E0B" : "#1E293B"}
              strokeWidth="4.5"
              className={qSaqMez && isLive ? "pipe-flow-grain" : ""}
            />
          </>
        )}

        {/* وصلة دخول الخامة على جدار بطن الساقية — طرف المسار يغرس داخلها */}
        <g>
          <rect x="205" y="478" width="17" height="36" rx="2" fill="#475569" stroke="#94A3B8" strokeWidth="1.6" />
          <line x1="206" y1="486" x2="221" y2="486" stroke="#64748B" strokeWidth="1.2" />
          <line x1="206" y1="506" x2="221" y2="506" stroke="#64748B" strokeWidth="1.2" />
          <circle cx="212" cy="482" r="1.3" fill="#CBD5E1" />
          <circle cx="212" cy="510" r="1.3" fill="#CBD5E1" />
        </g>

        {/* ======================================================================== */}
        {/* 2. SCALE FEEDING TWIN-LEG BUCKET ELEVATOR (ساقية التغذية)       */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("SAQ_MEZ")} {...a11yProps("EL-101 — ساقية تغذية الميزان", () => unitClick("SAQ_MEZ"))}>
          <BucketElevator run={qSaqMez} fault={fltSaqMez} isLive={isLive}/>

          {/* 45° Flanged Discharge Spout from Head into Weigh Hopper */}
          <polygon
            points="296,86 436,144 430,158 296,104"
            fill="#1E293B"
            stroke={palSaqMez.stroke}
            strokeWidth="1.8"
          />
          <line
            x1="302"
            y1="95"
            x2="428"
            y2="149"
            stroke={qSaqMez && isLive ? "#22C55E" : "transparent"}
            strokeWidth="4"
            className={qSaqMez && isLive ? "pipe-flow-grain" : ""}
          />

          {/* 2.10.20 — كان TagCallout صندوقاً طائراً فوق رأس الساقية، فيتراكب مع
              شريحة المؤقت ومع رأس المعدة نفسها. الآن بطاقة مضغوطة على الرأس. */}
          {/* 2.11.4 — فوق الرأس لا فوقه: الرأس يبدأ من y=52 والمحرّك عنده 38،
              فالبطاقة تُثبَّت أعلى نقطة (38) بهامش، متماثلة حول محور 260. */}
          <CompactTag x={260} y={31} clearTop={51} clearBottom={0} tag="EL-101" title="ساقية تغذية الميزان" run={qSaqMez} fault={fltSaqMez} isLive={isLive} value={woActive ? `${kgTxt(woRawKg)} كجم` : undefined} />
        </g>

        {/* ======================================================================== */}
        {/* 3. ELECTRONIC WEIGHING HOPPER, LOADCELLS & SLIDE GATE (الميزان وبوابته) */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("SCALE")} {...a11yProps("W-101 — حلة الميزان", () => unitClick("SCALE"))}>
          {/* Structural Weigh Frame & Shear-Beam Load Cells (LC-1, LC-2) */}
          <line x1="368" y1="146" x2="368" y2="318" stroke="#334155" strokeWidth="5" />
          <line x1="582" y1="146" x2="582" y2="318" stroke="#334155" strokeWidth="5" />
          {/* Load Cell Transducer Blocks */}
          <rect x="362" y="182" width="24" height="12" rx="2" fill="#0284C7" stroke="#BAE6FD" strokeWidth="1.3" />
          <rect x="564" y="182" width="24" height="12" rx="2" fill="#0284C7" stroke="#BAE6FD" strokeWidth="1.3" />
          <text x="355" y="177" textAnchor="end" fill="#38BDF8" fontSize="9" fontFamily="JetBrains Mono" fontWeight="700">
            LC-1
          </text>
          <text x="595" y="177" textAnchor="start" fill="#38BDF8" fontSize="9" fontFamily="JetBrains Mono" fontWeight="700">
            LC-2
          </text>

          {/* Conical Steel Weigh Hopper */}
          <polygon
            points="385,152 565,152 565,222 512,276 438,276 385,222"
            fill="url(#darkChamber)"
            stroke={palScale.stroke}
            strokeWidth="2.6"
          />
          {/* Dynamic Grain Material Level Inside Weigh Hopper */}
          <g clipPath="url(#clipWeighHopper)">
            <rect
              x="385"
              y={276 - hopperGrainH}
              width="180"
              height={hopperGrainH + 10}
              fill="url(#grainFill)"
              opacity="0.88"
            />
          </g>
          {/* Hopper Top Cover & Vent Sock */}
          <line x1="380" y1="152" x2="570" y2="152" stroke="#94A3B8" strokeWidth="3.5" />
          <rect x="532" y="130" width="16" height="22" rx="3" fill="#475569" stroke="#94A3B8" strokeWidth="1.2" />

          {/* Digital Industrial Scale Indicator Bezel (BST106-M60S) */}
          <rect x="398" y="164" width="154" height="62" rx="4" fill="#03080E" stroke="#38BDF8" strokeWidth="1.6" />
          <text x="406" y="177" fill="#94A3B8" fontSize="8.5" fontFamily="JetBrains Mono" fontWeight="700">
            BST106-M60S NET
          </text>
          <circle cx="539" cy="174" r="4" fill={v.WT_IS_STABLE ? "#22C55E" : "#F59E0B"} />
          <text x="475" y="203" textAnchor="middle" fill="#4ADE80" fontSize="21" fontWeight="800" fontFamily="JetBrains Mono">
            {f(v.ACT_WEIGHT, 2)} kg
          </text>
          <text x="475" y="219" textAnchor="middle" fill="#CBD5E1" fontSize="9.2" fontFamily="JetBrains Mono">
            SP:{fmt(v.WEIGHT_SP, 1)} | CUT:{fmt(v.CUTOFF_WT, 1)} | INF:{fmt(v.INFLIGHT_WT, 2)}
          </text>

          {/* 2.10.20 — لوحة وقفة الإضافة اليدوية (كانت 2.10.18): كانت مرسومة
              فوق هذا القسم عند y=72..126، أي *داخل* رأس ساقية الميزان (x=228..296)
              ومحرّكها (x≈286..345)، وكانت تتراكب مع خزان الزيت ولوحة الميزان.
              الأرقام نفسها (مطلوب/مرصود/متبقٍّ/التسامح/الحكم) انتقلت إلى شريط
              المؤقتات أعلى المخطط بجوار زر «استكمال الدورة» — مكان واحد للقرار
              بدل صندوقين متباعدين. */}
          {/* 2.10.20 — صندوق «وقفة إضافة يدوية» القديم حُذف من هذا القسم:
              كان مرسوماً فوق رأس ساقية الميزان ومحرّكها فيتراكب معهما ومع خزان
              الزيت ولوحة الميزان. الأرقام (مطلوب/مرصود/متبقٍّ/التسامح/الحكم)
              كلها في زر «استكمال الدورة بعد الإضافة» أعلى المخطط. */}
        </g>

        {/* Scale Pneumatic Slide Gate (بوابة تفريغ الميزان) */}
        <g
          className="pid-machine"
          {...a11yProps("GV-201 — بوابة تفريغ الميزان", () => unitClick("GATE_MEZ"))}
          onClick={(e) => {
            e.stopPropagation();
            unitClick("GATE_MEZ");
          }}
        >
          <PneumaticGate active={qGateMez && isLive} stroke={palGateMez.stroke}/>
          <text x="526" y="289" fill="#E2E8F0" fontSize="10" fontWeight="700" fontFamily="Cairo">
            بوابة الميزان
          </text>
        </g>

        {/* Transition Chute from Weigh Hopper Slide Gate into Horizontal Mixer */}
        <polygon points="444,294 506,294 598,334 554,334" fill="#162434" stroke="#475569" strokeWidth="1.8" />
        <line
          x1="475"
          y1="294"
          x2="576"
          y2="334"
          stroke={qGateMez && isLive ? "#22C55E" : "transparent"}
          strokeWidth="6"
          className={qGateMez && isLive ? "pipe-flow-grain" : ""}
        />

        {/* ======================================================================== */}
        {/* 4. LIQUID OIL TANK, ROTARY GEAR PUMP & SPRAY HEADER     */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("OIL_PMP")} {...a11yProps("T-201 / P-201 — خزان ومضخة الزيت", () => unitClick("OIL_PMP"))}>
          {/* Stainless Oil Day-Tank (T-201) */}
          <rect x="742" y="48" width="92" height="114" rx="8" fill="url(#steelCyl)" stroke="#94A3B8" strokeWidth="2" />
          <rect x="820" y="64" width="6" height="84" rx="2" fill="#09131E" />
          <rect x="821" y="84" width="4" height="62" fill="url(#oilFill)" />
          <text x="780" y="72" textAnchor="middle" fill="#FFB703" fontSize="9.5" fontWeight="800" fontFamily="JetBrains Mono">
            OIL TANK
          </text>
          <text x="780" y="89" textAnchor="middle" fill="#E2E8F0" fontSize="9.5" fontWeight="700" fontFamily="Cairo">
            خزان الزيت
          </text>
          <text x="780" y="116" textAnchor="middle" fill="#FDE047" fontSize="10.5" fontWeight="700" fontFamily="Cairo">
            حقن {fmt(v.OIL_ELAP_S, 0)} ث
          </text>
          <text x="780" y="136" textAnchor="middle" fill="#4ADE80" fontSize="9.5" fontWeight="800" fontFamily="Cairo">
            {oilStock}
          </text>

          {/* Suction Pipe + Rotary Positive-Displacement Twin-Gear Pump (مضخة الزيت الترسية) */}
          <path d="M 788 162 L 788 205 L 856 205" fill="none" stroke="#64748B" strokeWidth="6" />
          <rect x="854" y="182" width="52" height="44" rx="8" fill="#162434" stroke={palOil.stroke} strokeWidth="2.4" />
          {/* Meshed Twin Gears Inside Pump Volute — each gear spins about its own axis
              (rotation animation lives on an inner <g> so the translate() is preserved) */}
          {[
            { cx: 869, cy: 204, cls: "anim-gear-cw" },
            { cx: 889, cy: 204, cls: "anim-gear-ccw" },
          ].map((g) => (
            <g key={g.cx} transform={`translate(${g.cx}, ${g.cy})`}>
              <g className={qOil && isLive ? g.cls : ""}>
                <circle cx="0" cy="0" r="10" fill="#0B131D" stroke="#FFB703" strokeWidth="2" />
                {Array.from({ length: 8 }).map((_, t) => {
                  const a = (t * Math.PI) / 4;
                  return (
                    <line
                      key={t}
                      x1={Math.cos(a) * 6}
                      y1={Math.sin(a) * 6}
                      x2={Math.cos(a) * 11.5}
                      y2={Math.sin(a) * 11.5}
                      stroke="#FFB703"
                      strokeWidth="2.4"
                      strokeLinecap="round"
                    />
                  );
                })}
                <circle cx="0" cy="0" r="3.2" fill="#FFB703" />
                <circle cx="0" cy="0" r="1.3" fill="#0B131D" />
              </g>
            </g>
          ))}
          <FinnedMotor x={908} y={186} run={qOil} fault={fltOil} isLive={isLive} scale={0.85} />

          {/* Oil Injection Header & 3 Spray Nozzles into Mixer */}
          <path
            d="M 880 226 L 880 282 L 730 282 L 730 334"
            fill="none"
            stroke={qOil && isLive ? "#FACC15" : "#334155"}
            strokeWidth="5"
            className={qOil && isLive ? "pipe-flow-oil" : ""}
          />
          {/* 2.11.4 — رأس المضخة تحت 226 والمؤقت OIL في 648..740/112. */}
          <CompactTag x={880} y={164} clearTop={182} clearBottom={163} tag="P-201" title="مضخة حقن الزيت" run={qOil} fault={fltOil} isLive={isLive} value={woActive ? `${numTxt(woOilL)} لتر` : undefined} />
        </g>

        {/* ======================================================================== */}
        {/* 5. HORIZONTAL DOUBLE-RIBBON FEED MIXER (الخلاط الأفقي)     */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("MIXER")} {...a11yProps("MX-301 — الخلاط الأفقي الرئيسي", () => unitClick("MIXER"))}>
          {/* Manual Micro-Premix Dump Hopper (فتحة الإضافات الدقيقة اليدوية) */}
          <polygon
            points="622,294 674,294 662,334 634,334"
            fill={v.WAIT_ADD_LMP ? "#FFB703" : "url(#steelCyl)"}
            stroke="#94A3B8"
            strokeWidth="1.8"
          />
          <text x="648" y="286" textAnchor="middle" fill="#CBD5E1" fontSize="9.5" fontWeight="700" fontFamily="Cairo">
            إضافة يدوية
          </text>

          <RibbonMixer run={qMixer} fault={fltMixer} isLive={isLive}>
          {/* Active Atomized Oil Spray Mist Inside Mixer */}
          {qOil && isLive && (
            <g opacity="0.78">
              {[695, 730, 765].map((nx) => (
                <polygon key={nx} points={`${nx},353 ${nx - 16},392 ${nx + 16},392`} fill="url(#oilFill)" opacity="0.55" />
              ))}
            </g>
          )}

          </RibbonMixer>

          {/* 2.10.18 — القراءة الصغيرة القديمة (10.5px) انتقلت إلى لوحة المؤقتات
              الكبيرة أعلى المخطط: المشغّل لا يجب أن «يركّز» ليرى متبقي الخلط. */}

          {/* 2.11.4 — الفتحة اليدوية تحتل 294..334، والمحرّك 376..434. كان الوسم
              في y=196 داخل جسم الخلاط. الآن فوق الفتحة وملاصق لسقفها. */}
          <CompactTag x={880} y={308} clearTop={328} clearBottom={292} tag="MX-301" title="الخلاط الأفقي" run={qMixer} fault={fltMixer} isLive={isLive} value={woActive ? `${kgTxt(woManualKg)} كجم` : undefined} />
        </g>

        {/* ======================================================================== */}
        {/* 5B. PNEUMATIC DROP-BOTTOM MIXER GATE & LIMIT SWITCHES  */}
        {/* ======================================================================== */}
        <g
          className="pid-machine"
          {...a11yProps("GV-301 — بوابة تفريغ الخلاط", () => unitClick("GATE_MIX"))}
          onClick={() => unitClick("GATE_MIX")}
        >
          <PneumaticGate mixer active={qGateMix && isLive} stroke={palGateMix.stroke}/>
          {/* LS-CLS */}
          <circle cx="603" cy="476" r="5.5" fill={v.S_MXG_CLS ? "#22C55E" : "#1E293B"} stroke="#94A3B8" strokeWidth="1.2" />
          <text x="592" y="480" textAnchor="end" fill="#94A3B8" fontSize="8.8" fontFamily="JetBrains Mono">
            CLS
          </text>
          {/* LS-OPN */}
          <circle cx="868" cy="476" r="5.5" fill={v.S_MXG_OPN ? "#F59E0B" : "#1E293B"} stroke="#94A3B8" strokeWidth="1.2" />
          <text x="878" y="480" textAnchor="start" fill="#94A3B8" fontSize="8.8" fontFamily="JetBrains Mono">
            OPN
          </text>
        </g>

        {/* Surge Hopper Transition from Pneumatic Gate into Screw Auger */}
        <polygon points="622,486 788,486 762,502 648,502" fill="#162434" stroke="#475569" strokeWidth="1.6" />

        {/* ======================================================================== */}
        {/* 6. HORIZONTAL SCREW AUGER CONVEYOR (بريمة التفريغ الحلزونية)     */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("SC_MIX")} {...a11yProps("SC-401 — بريمة التفريغ", () => unitClick("SC_MIX"))}>
          <ScrewConveyor run={qScMix} fault={fltScMix} isLive={isLive}/>
          <polygon points="1024,538 1052,538 1104,548 1104,532 1052,522" fill="#1E293B" stroke={palScMix.stroke} strokeWidth="1.6" />

          {/* 2.11.4 — كان الوسم في y=498 داخل حوض البريمة نفسه. الآن أعلاه. */}
          <CompactTag x={430} y={556} tag="SC-401" title="بريمة التفريغ تحت الخلاط" run={qScMix} fault={fltScMix} isLive={isLive} value={woActive ? `${woBatchNo || "---"}` : undefined} />
        </g>

        {/* ======================================================================== */}
        {/* 7. FINISHED PRODUCT TWIN-LEG BUCKET ELEVATOR (الساقية النهائية) */}
        {/* ======================================================================== */}
        <g className="pid-machine" onClick={() => unitClick("SAQ_FIN")} {...a11yProps("EL-501 — ساقية المنتج النهائي", () => unitClick("SAQ_FIN"))}>
          {/* Crowned Head Hood */}
          <path
            d="M 1104,76 C 1104,32 1176,32 1176,76 L 1176,106 L 1104,106 Z"
            fill="url(#steelCyl)"
            stroke={palSaqFin.stroke}
            strokeWidth="2.4"
          />
          <circle cx="1140" cy="72" r="19" fill="#0B1520" stroke={palSaqFin.stroke} strokeWidth="2" />
          <circle cx="1140" cy="72" r="5" fill={palSaqFin.stroke} />

          {/* Twin Vertical Legs */}
          <rect x="1108" y="106" width="30" height="392" fill="url(#steelCyl)" stroke={palSaqFin.stroke} strokeWidth="2" />
          <rect x="1144" y="106" width="28" height="392" fill="url(#steelCyl)" stroke={palSaqFin.stroke} strokeWidth="2" />
          {[175, 250, 325, 400, 465].map((fy) => (
            <line key={fy} x1="1104" y1={fy} x2="1176" y2={fy} stroke="#64748B" strokeWidth="2.5" />
          ))}

          {/* Cutaway Inspection Window with Moving Elevator Buckets */}
          <rect x="1112" y="114" width="24" height="372" rx="2" fill="url(#darkChamber)" stroke="#334155" strokeWidth="1.2" />
          <g clipPath="url(#clipSaqFinWindow)">
            <line x1="1124" y1="105" x2="1124" y2="500" stroke="#475569" strokeWidth="2" />
            <g className={qSaqFin && isLive ? "anim-buckets-up" : ""}>
              {Array.from({ length: 13 }).map((_, bi) => {
                const by = 112 + bi * 34;
                return (
                  <polygon
                    key={bi}
                    transform={`translate(1115, ${by})`}
                    points="1,0 17,0 14,13 4,13"
                    fill={qSaqFin && isLive ? "#22C55E" : "#64748B"}
                    stroke="#CBD5E1"
                    strokeWidth="0.9"
                  />
                );
              })}
            </g>
          </g>

          {/* Boot Section */}
          <rect x="1102" y="498" width="76" height="68" rx="4" fill="url(#steelCyl)" stroke={palSaqFin.stroke} strokeWidth="2.4" />
          <circle cx="1140" cy="534" r="17" fill="#0B1520" stroke={palSaqFin.stroke} strokeWidth="2" />
          <circle cx="1140" cy="534" r="5" fill={palSaqFin.stroke} />

          {/* Head Geared Motor & 45° Overhead Discharge Chute into Surge Bin */}
          <FinnedMotor x={1038} y={38} run={qSaqFin} fault={fltSaqFin} isLive={isLive} scale={0.92} />
          <rect x="1092" y="60" width="18" height="8" rx="2" fill="#64748B" stroke="#94A3B8" strokeWidth="1" />
          <polygon points="1176,68 1304,134 1298,148 1176,86" fill="#1E293B" stroke={palSaqFin.stroke} strokeWidth="1.8" />
          <line
            x1="1182"
            y1="78"
            x2="1296"
            y2="138"
            stroke={qSaqFin && isLive ? "#22C55E" : "transparent"}
            strokeWidth="4"
            className={qSaqFin && isLive ? "pipe-flow-grain" : ""}
          />

          {/* 2.11.4 — الشكوى الأصلية: كان المستطيل على رأس الساقية نفسها (y=86
              والرأس 32..106). الآن فوق الرأس ومتماثل حول محور 1140. */}
          <CompactTag x={1140} y={15} clearTop={32} clearBottom={0} tag="EL-501" title="ساقية المنتج النهائي" run={qSaqFin} fault={fltSaqFin} isLive={isLive} value={woActive ? `${kgTxt(woProdKg)}/${kgTxt(woReqKg)}` : undefined} />
        </g>

        {/* ======================================================================== */}
        {/* 8. FINISHED PRODUCT SURGE BIN & BAGGING / TRUCK DISPATCH (BIN-601)       */}
        {/* ======================================================================== */}
        <g transform="translate(1248, 138)">
          <polygon points="0,24 80,0 160,24" fill="url(#steelCyl)" stroke="#FFB703" strokeWidth="2" />
          <rect x="0" y="24" width="160" height="210" fill="url(#steelCyl)" stroke="#FFB703" strokeWidth="2" />
          {[62, 100, 138, 176, 210].map((ry) => (
            <line key={ry} x1="3" y1={ry} x2="157" y2={ry} stroke="#475569" strokeWidth="1.2" />
          ))}
          <polygon points="0,234 160,234 102,312 58,312" fill="url(#steelCyl)" stroke="#FFB703" strokeWidth="2" />
          <line x1="12" y1="234" x2="12" y2="428" stroke="#475569" strokeWidth="5" />
          <line x1="148" y1="234" x2="148" y2="428" stroke="#475569" strokeWidth="5" />

          {/* Digital Batch Counter Panel Mounted on Finished Surge Bin */}
          <rect x="16" y="44" width="128" height="106" rx="4" fill="#03080E" stroke="#334155" strokeWidth="1.5" />
          <text x="80" y="63" textAnchor="middle" fill="#FFB703" fontSize="10.5" fontWeight="800" fontFamily="Cairo">
            خزان المنتج التام
          </text>
          <text x="80" y="81" textAnchor="middle" fill="#94A3B8" fontSize="9" fontFamily="JetBrains Mono">
            BATCHES COMPLETED
          </text>
          <text x="80" y="109" textAnchor="middle" fill="#4ADE80" fontSize="22" fontWeight="800" fontFamily="JetBrains Mono">
            {fmt(v.DONE_BCH_CNT ?? v.BATCH_COUNT, 0)}/{fmt(v.REQ_BATCH_SP, 0)}
          </text>
          <text x="80" y="136" textAnchor="middle" fill="#38BDF8" fontSize="10" fontFamily="JetBrains Mono">
            LAST: {fmt(v.POST_ADD_WT ?? v.FINAL_BCH_WT, 1)} kg
          </text>
        </g>
      </svg>
    </div>
  );
};

export const SteelGradient = () => (
          <linearGradient id="steelCyl" x1="0%" y1="0%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="#8fa5b1" />
            <stop offset="32%" stopColor="#c9d6de" />
            <stop offset="68%" stopColor="#eef2f5" />
            <stop offset="100%" stopColor="#7e97a6" />
          </linearGradient>
);
export { statePalette, SiloArt, FinnedMotor, a11yProps };

export function MachineDefs(){return <>
          <SteelGradient />
          <linearGradient id="darkChamber" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#060D15" />
            <stop offset="100%" stopColor="#0D1B2A" />
          </linearGradient>
          <clipPath id="clipScrewCasing">
            <rect x="655" y="503" width="388" height="34" rx="2" />
          </clipPath>
</>}
type DriveArt = {run:boolean;fault:boolean;isLive:boolean;stroke?:string;children?:React.ReactNode};
export function BucketElevator({run:qSaqMez,fault:fltSaqMez,isLive,stroke,height=502,motorLeft=false}:DriveArt & {height?:number;motorLeft?:boolean}){
  // Extend only the straight legs. The pulleys, motor, boot and cup pitch stay proportional.
  const windowId = React.useId().replace(/:/g,'')+'-cups';
  const extension = height - 502;
  const leg = 356 + extension;
  const flanges = Math.max(1,Math.round(leg/70));
  const palSaqMez = {stroke:stroke??statePalette(qSaqMez,fltSaqMez,isLive).stroke};
  return <>
          {/* Crowned Head Hood (رأس الساقية) */}
          <path
            d="M 224,96 C 224,52 296,52 296,96 L 296,126 L 224,126 Z"
            fill="url(#steelCyl)"
            stroke={palSaqMez.stroke}
            strokeWidth="2.4"
          />
          <circle cx="260" cy="92" r="19" fill="#0B1520" stroke={palSaqMez.stroke} strokeWidth="2" />
          <circle cx="260" cy="92" r="5" fill={palSaqMez.stroke} />

          {/* Ascending Leg (Left) & Return Leg (Right) with Bolted Flanges */}
          <rect x="228" y="126" width="30" height={leg} fill="url(#steelCyl)" stroke={palSaqMez.stroke} strokeWidth="2" />
          <rect x="264" y="126" width="28" height={leg} fill="url(#steelCyl)" stroke={palSaqMez.stroke} strokeWidth="2" />
          {Array.from({length:flanges-1},(_,i)=>126+leg*(i+1)/flanges).map((fy) => (
            <line key={fy} x1="224" y1={fy} x2="296" y2={fy} stroke="#64748B" strokeWidth="2.5" />
          ))}

          {/* Cutaway Inspection Window with Moving Trapezoidal Steel Buckets (قواديس الساقية) */}
          <rect x="232" y="134" width="24" height={312+extension} rx="2" fill="url(#darkChamber)" stroke="#334155" strokeWidth="1.2" />
          <defs><clipPath id={windowId}><rect x="233" y="135" width="24" height={310+extension} rx="2"/></clipPath></defs>
          <g clipPath={`url(#${windowId})`}>
            <line x1="244" y1="120" x2="244" y2={465+extension} stroke="#475569" strokeWidth="2" />
            <g className={qSaqMez && isLive ? "anim-buckets-up" : ""}>
              {Array.from({length:Math.ceil((312+extension)/34)+1},(_,bi)=>bi).map((bi) => {
                const by = 132 + bi * 34;
                return (
                  <g key={bi} transform={`translate(235, ${by})`}>
                    {/* Trapezoidal Elevator Cup / Bucket */}
                    <polygon
                      points="1,0 17,0 14,13 4,13"
                      fill={qSaqMez && isLive ? "#54d993" : "#64748B"}
                      stroke="#CBD5E1"
                      strokeWidth="0.9"
                    />
                  </g>
                );
              })}
            </g>
          </g>

          {/* Boot Section (قدم الساقية + شداد السير) */}
          <g transform={`translate(0 ${extension})`}>
          <rect x="222" y="482" width="76" height="82" rx="4" fill="url(#steelCyl)" stroke={palSaqMez.stroke} strokeWidth="2.4" />
          <polygon points="204,492 222,498 222,530 204,518" fill="#1E293B" stroke={palSaqMez.stroke} strokeWidth="1.8" />
          <circle cx="260" cy="526" r="18" fill="#0B1520" stroke={palSaqMez.stroke} strokeWidth="2" />
          <circle cx="260" cy="526" r="5" fill={palSaqMez.stroke} />

          </g>
          {/* Head Geared Drive Motor */}
          <g transform={motorLeft?'translate(520 0) scale(-1 1)':undefined}>
          <FinnedMotor x={286} y={54} run={qSaqMez} fault={fltSaqMez} isLive={isLive} scale={0.92} />
          </g>
  </>;
}
export function ScrewConveyor({run:qScMix,fault:fltScMix,isLive,stroke,compact=false,motorRight=false}:DriveArt & {compact?:boolean;motorRight?:boolean}){
  const palScMix = {stroke:stroke??statePalette(qScMix,fltScMix,isLive).stroke};
  return <>
          {/* Tubular Screw Trough Casing */}
          <rect x="646" y="502" width="406" height="36" rx="4" fill="url(#steelCyl)" stroke={palScMix.stroke} strokeWidth="2.4" />
          {/* Cutaway Window Showing Helical Auger Flights (ريش الحلزون المعدنية للبريمة) */}
          <rect x="655" y="505" width="388" height="30" rx="2" fill="url(#darkChamber)" />
          <g clipPath="url(#clipScrewCasing)">
            {/* Center Auger Pipe Shaft */}
            <line x1="648" y1="520" x2="1050" y2="520" stroke="#94A3B8" strokeWidth="5" />
            {/* Animated Translating Helical Screw Blades */}
            <g className={qScMix && isLive ? (compact ? "anim-auger-compact" : "anim-auger-right") : ""}>
              {Array.from({ length: compact ? 10 : 19 }).map((_, si) => {
                const sx = compact ? 648 + si * 42 : 626 + si * 26;
                return (
                  <g key={si}>
                    <polygon
                      points={`${sx},506 ${sx + 9},506 ${sx + 18},534 ${sx + 9},534`}
                      fill={qScMix && isLive ? "#48c982" : compact ? "#8b9aaa" : "#F59E0B"}
                      opacity={compact ? "0.76" : "0.88"}
                    />
                    <line x1={sx + 9} y1="506" x2={sx} y2="534" stroke="#475569" strokeWidth="1.4" />
                  </g>
                );
              })}
            </g>
          </g>
          {/* Tail End Bearing + Left Gearmotor Drive + Discharge Boot Chute */}
          {motorRight
            ? <g transform="translate(1698 0) scale(-1 1)"><FinnedMotor x={582} y={502} run={qScMix} fault={fltScMix} isLive={isLive} scale={0.95} /></g>
            : <FinnedMotor x={582} y={502} run={qScMix} fault={fltScMix} isLive={isLive} scale={0.95} />}
  </>;
}
export function RibbonMixer({run:qMixer,fault:fltMixer,isLive,stroke,children}:DriveArt){
  const palMixer = {stroke:stroke??statePalette(qMixer,fltMixer,isLive).stroke};
  return <>
          {/* Heavy U-Trough Mixer Vessel & Outboard Saddle Supports */}
          <path
            d="M 540,334 L 870,334 L 870,428 C 870,456 845,466 820,466 L 590,466 C 565,466 540,456 540,428 Z"
            fill="url(#steelCyl)"
            stroke={palMixer.stroke}
            strokeWidth="3"
          />
          {/* Top Bolted Flange Lid */}
          <rect x="534" y="328" width="342" height="8" rx="2" fill="#475569" stroke="#94A3B8" strokeWidth="1.2" />

          {/* Internal Cutaway Showing Helical Double-Ribbon Shaft & Oil Spray Cones */}
          <rect x="562" y="352" width="286" height="88" rx="8" fill="url(#darkChamber)" stroke="#334155" strokeWidth="1.5" />

          {children}
          {/* Central Ribbon Shaft + Helical Opposed Ribbon Blades (حلزون الخلاط الأفقي) */}
          <line x1="550" y1="396" x2="860" y2="396" stroke="#94A3B8" strokeWidth="5" />
          <g className={qMixer && isLive ? "anim-ribbon-mix" : ""}>
            {/* Outer Helical Ribbon Wave */}
            <path
              d="M 572,396 Q 596,358 620,396 T 668,396 T 716,396 T 764,396 T 812,396 T 842,396"
              fill="none"
              stroke={qMixer && isLive ? "#22C55E" : "#FFB703"}
              strokeWidth="3.5"
            />
            {/* Inner Counter-Current Helical Ribbon Wave */}
            <path
              d="M 572,396 Q 596,434 620,396 T 668,396 T 716,396 T 764,396 T 812,396 T 842,396"
              fill="none"
              stroke="#38BDF8"
              strokeWidth="2.4"
              opacity="0.9"
            />
            {/* Radial Paddle Spokes */}
            {[596, 644, 692, 740, 788, 828].map((px) => (
              <line key={px} x1={px} y1="366" x2={px} y2="426" stroke="#CBD5E1" strokeWidth="2" />
            ))}
          </g>

          {/* Heavy Geared Drive Motor on Left Shaft End */}
          <g transform="translate(464, 376)">
            <FinnedMotor x={0} y={0} run={qMixer} fault={fltMixer} isLive={isLive} scale={1.15} />
          </g>
  </>;
}

// Reference artwork only. Limit switches remain on the canvas that owns those signals.
export function PneumaticGate({mixer=false,active,stroke,available=true}:{mixer?:boolean;active:boolean;stroke:string;available?:boolean}) {
  return mixer ? <g data-gate="flap">
          <rect x="615" y="466" width="180" height="20" rx="3" fill="#162434" stroke={stroke} strokeWidth="2.2" />
          {/* Bomb-Bay Flap Indicator */}
          <rect
            x="622"
            visibility={available?"visible":"hidden"} y="471"
            width={active ? 48 : 166}
            height="9"
            rx="1.5"
            fill={active ? "#22C55E" : "#475569"}
          />
          {/* Pneumatic cylinder */}
          <rect x="802" y="468" width="54" height="15" rx="2" fill="#334155" stroke="#94A3B8" strokeWidth="1.2" />
  </g> : <g data-gate="slide">
          {/* Gate Housing & Pneumatic Cylinder */}
          <rect x="432" y="276" width="86" height="18" rx="2" fill="#1E293B" stroke={stroke} strokeWidth="2" />
          {/* Sliding Blade (retracts left when open) */}
          <rect
            x={active ? 396 : 436}
            visibility={available?"visible":"hidden"} y="281"
            width="78"
            height="8"
            fill={active ? "#22C55E" : "#F59E0B"}
          />
          {/* Pneumatic Cylinder & Rod */}
          <rect x="372" y="278" width="44" height="14" rx="2" fill="#334155" stroke="#94A3B8" strokeWidth="1.3" />
          <line x1="416" y1="285" x2="436" y2="285" stroke="#CBD5E1" strokeWidth="3" />
          {/* Discharge chute under the slide gate */}
          <polygon points="424,294 466,294 458,318 432,318" fill="url(#steelCyl)" stroke={stroke} strokeWidth="1.6" strokeLinejoin="round" />
  </g>;
}
