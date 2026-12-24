/* 2.11.4 — مستطيل «التاج نيم» فوق رأس المعدّة، لا فوق جسمها.
 *
 * الشكوى (بصورة المشغّل): مستطيل اسم الساقية والكيلوجرام يقع **على** رأس الساقية
 * نفسها — «مش احترافي خالص». السبب هندسي: البطاقة كانت تُرسم عند إحداثي ثابت
 * بينما رأس المعدّة يمتد عبره، ولم يكن هناك أي شيء يمنع التقاطع.
 *
 * هذا الاختبار لا يفحص الشكل بالعين بل **الهندسة الفعلية** كما تُرسم في الـ SVG:
 *   1. البطاقة لا تتقاطع مع رأس معدّتها (تقف فوقه أو تحته بحسب الفراغ الحقيقي).
 *   2. البطاقات الخمس لا تتقاطع مع بعضها.
 *   3. لا تخرج عن حدود المخطط المرئية.
 *   4. زمن الخلط المتبقي يظهر مع أن الخط متوقف (الطلب الثاني في نفس الأوردر).
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><main></main></body></html>", {
  url: "http://plant.test/live",
  pretendToBeVisual: true,
});
const win: any = dom.window;
Object.assign(globalThis, {
  window: win,
  document: win.document,
  HTMLElement: win.HTMLElement,
  Element: win.Element,
  Node: win.Node,
  SVGElement: win.SVGElement,
  getComputedStyle: win.getComputedStyle.bind(win),
  localStorage: win.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { SynopticPIDCanvas } = await import("../src/components/SynopticPIDCanvas");

/** رؤوس المعدّات كما هي مرسومة فعلاً في المخطط (نطاقات y داخل viewBox). */
const EQUIPMENT_ROOFS: Record<string, { top: number; bottom: number; name: string }> = {
  // الرأس path من 52، والمحرّك يعلوه حتى 51
  "EL-101": { top: 51, bottom: 482, name: "رأس ساقية تغذية الميزان" },
  // الرأس من 32، والمحرّك 35..68
  "EL-501": { top: 32, bottom: 498, name: "رأس ساقية المنتج النهائي" },
  // سقف الخلاط (غطاء مفلنج) 328، والجسم حتى 466
  "MX-301": { top: 328, bottom: 466, name: "سقف الخلاط" },
  // حوض البريمة 486..548
  "SC-401": { top: 486, bottom: 548, name: "حوض البريمة" },
  // خزان الزيت 48..162، والمحرّك 183..215
  "P-201": { top: 183, bottom: 215, name: "رأس مضخة الزيت" },
};

const mount = async (values: Record<string, any>) => {
  const host = win.document.querySelector("main")!;
  const root = createRoot(host);
  await act(async () => {
    root.render(
      React.createElement(SynopticPIDCanvas as any, {
        values,
        isLive: true,
        onSelectUnit: () => {},
        onToggleUnit: () => {},
        operable: false,
        materials: [],
        silos: [],
        context: null,
        manualAdd: null,
        canResume: false,
        resumeBusy: false,
        onResume: () => {},
      }),
    );
  });
  return { host, root };
};

const tagBoxes = (host: any) => {
  const texts = Array.from(host.querySelectorAll("text")) as any[];
  const out: Record<string, { x: number; y: number; w: number; h: number }> = {};
  for (const tag of Object.keys(EQUIPMENT_ROOFS)) {
    const el = texts.find((e) => (e.textContent || "").trim() === tag);
    assert.ok(el, `بطاقة ${tag} غير موجودة على المخطط`);
    const g = el.closest("g")!;
    const m = (g.getAttribute("transform") || "").match(/translate\(([-\d.]+),([-\d.]+)\)/);
    assert.ok(m, `بطاقة ${tag} بلا إحداثيات`);
    const r = g.querySelector("rect")!;
    out[tag] = {
      x: Number(m![1]),
      y: Number(m![2]),
      w: Number(r.getAttribute("width") || 0),
      h: Number(r.getAttribute("height") || 0),
    };
  }
  return out;
};

const STOPPED_WITH_STUCK_BATCH = {
  AUTO_MODE: false,
  SYS_RUN: false,
  MIX_HAS_BCH: true,
  MIX_REM_S: 42,
  MIX_TIME_SP: 60,
  DISCH_REM_S: 18,
  DISCH_TM_SP: 20,
  ACT_WEIGHT: 0,
  WEIGHT_SP: 80,
  CFG_SGL_BCH: false,
  CFG_OIL_EN: true,
};

test("بطاقة الاسم لا تلامس رأس معدّتها (الفوق أو التحت بحسب الفراغ الحقيقي)", async () => {
  const { host, root } = await mount(STOPPED_WITH_STUCK_BATCH);
  const B = tagBoxes(host);

  for (const [tag, b] of Object.entries(B)) {
    const eq = EQUIPMENT_ROOFS[tag];
    const above = b.y + b.h <= eq.top;
    const below = b.y >= eq.bottom;
    assert.ok(
      above || below,
      `بطاقة ${tag} تتقاطع مع ${eq.name} (البطاقة ${b.y}..${b.y + b.h}، المعدّة ${eq.top}..${eq.bottom})`,
    );
  }
  act(() => root.unmount());
});

test("البطاقات الخمس لا تتقاطع مع بعضها", async () => {
  const { host, root } = await mount(STOPPED_WITH_STUCK_BATCH);
  const B = tagBoxes(host);
  const keys = Object.keys(B);
  for (let i = 0; i < keys.length; i += 1) {
    for (let j = i + 1; j < keys.length; j += 1) {
      const a = B[keys[i]];
      const b = B[keys[j]];
      const overlap = !(a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y);
      assert.ok(!overlap, `بطاقتا ${keys[i]} و${keys[j]} متداخلتان`);
    }
  }
  act(() => root.unmount());
});

test("البطاقات تبقى داخل حدود المخطط المرئية", async () => {
  const { host, root } = await mount(STOPPED_WITH_STUCK_BATCH);
  const B = tagBoxes(host);
  for (const [tag, b] of Object.entries(B)) {
    assert.ok(b.x >= 0, `${tag}: خارج الحد الأيسر`);
    assert.ok(b.x + b.w <= 1440, `${tag}: خارج الحد الأيمن`);
    assert.ok(b.y >= -38, `${tag}: أعلى من أعلى المخطط`);
    assert.ok(b.y + b.h <= 646, `${tag}: أسفل المخطط`);
  }
  act(() => root.unmount());
});

test("زمن الخلط المحفوظ ظاهر مع أن الخط متوقف", async () => {
  const { host, root } = await mount(STOPPED_WITH_STUCK_BATCH);
  const body = String(host.textContent || "");
  assert.ok(body.includes("42"), "الزمن المتبقي للخلاط غير معروض والخط متوقف");
  assert.ok(body.includes("عالقة"), "لا شارة تُخبر المشغّل أن الشحنة عالقة والزمن محفوظ");
  act(() => root.unmount());
});

test.after(() => {
  try {
    win.close();
  } catch {
    /* ignore */
  }
});
