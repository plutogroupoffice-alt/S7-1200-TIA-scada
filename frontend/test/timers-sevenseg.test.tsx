/* 2.11.1 — عدّادات الزمن على شاشة الخط: سبع شرائح بجوار المعدّة، لا كروت.
 *
 * الشرط الذي رفضه المشغّل: ثلاثة صناديق «مؤقت» كبيرة في شريط أعلى المخطط.
 * الاختبار هنا يحرس الشكل الجديد على مستوى الـDOM:
 *   1. ثلاثة عدّادات فقط (`role="group"`)، لكل واحد `aria-label` باسم معدّته.
 *   2. كل عدّاد مرسوم بمضلّعات شرائح — 7 مضلّعات لكل خانة، والشرائح المطفأة
 *      موجودة أيضاً (كما في جهاز قياس حقيقي: الشريحة غير المضاءة تُرى).
 *   3. لا نصّ «مؤقت …» ولا «متبقّي · منقضي» داخل الـSVG — الرقم فقط.
 *   4. العدّاد بجوار معدّته: إحداثيات كل عدّاد تقع في الربع الذي تسكنه المعدّة.
 *   5. ≤ 5 ثوانٍ ⇒ لون أحمر، وفوق 599 ثانية ⇒ صيغة د:ث بخانتين.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://plant.test/live" });
const win: any = dom.window;
Object.assign(globalThis, {
  window: win,
  document: win.document,
  HTMLElement: win.HTMLElement,
  Element: win.Element,
  Node: win.Node,
  SVGElement: win.SVGElement,
  getComputedStyle: win.getComputedStyle.bind(win),
});

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { SynopticPIDCanvas } = await import("../src/components/SynopticPIDCanvas");

const base = {
  MIX_ELAP_S: 48,
  MIX_REM_S: 42,
  MIX_TIME_SP: 90,
  OIL_ELAP_S: 30,
  OIL_REM_S: 25,
  OIL_DUR_SP: 30,
  DISCH_ELAP_S: 12,
  DISCH_REM_S: 8,
  DISCH_TM_SP: 20,
  Q_MIXER: true,
  Q_OIL_PMP: true,
  Q_GATE_MIX: true,
};

const render = (values: Record<string, any>, isLive = true) =>
  renderToStaticMarkup(
    React.createElement(SynopticPIDCanvas as any, {
      values,
      isLive,
      onSelectUnit: () => {},
      operable: false,
      materials: [],
      silos: [],
      context: null,
    }),
  );

const timers = (html: string) => {
  const doc = new win.DOMParser().parseFromString(`<body>${html}</body>`, "text/html");
  return Array.from(doc.querySelectorAll('svg g[role="group"]')).filter((g: any) =>
    String(g.getAttribute("aria-label") || "").startsWith("عدّاد"),
  ) as any[];
};

test("ثلاثة عدّادات فقط، لكل واحد اسم معدّته", () => {
  const list = timers(render(base));
  assert.equal(list.length, 3, "يجب أن يكون هناك ثلاثة عدّادات (خلط/زيت/بوابة)");
  const labels = list.map((g) => g.getAttribute("aria-label"));
  assert.ok(labels.some((l) => l.includes("MIX")), "عدّاد الخلط مفقود");
  assert.ok(labels.some((l) => l.includes("OIL")), "عدّاد الزيت مفقود");
  assert.ok(labels.some((l) => l.includes("GATE")), "عدّاد بوابة التفريغ مفقود");
});

test("كل رقم يُرسم بشرائح: 7 مضلّعات لكل خانة والشرائح المطفأة مرسومة", () => {
  const list = timers(render(base));
  for (const g of list) {
    const polys = g.querySelectorAll("polygon");
    // 3 خانات × 7 شرائح = 21
    assert.equal(polys.length, 21, "كل خانة يجب أن ترسم سبع شرائح كاملة");
    const off = Array.from(polys).filter((p: any) => p.getAttribute("fill") === "#0E1B27");
    assert.ok(off.length > 0, "الشرائح المطفأة يجب أن تُرسم خافتة كما في جهاز القياس");
    // لا خط رقمي داخل العدّاد: لا عنصر <text> يحمل رقماً
    const texts = Array.from(g.querySelectorAll("text")).map((t: any) => t.textContent.trim());
    assert.ok(
      texts.every((t) => !/\d{2,}/.test(t)),
      `العدّاد يجب أن يكون شرائح لا نصاً رقمياً: ${texts.join(" | ")}`,
    );
  }
});

test("لا كروت مؤقتات بالنصوص القديمة داخل المخطط", () => {
  const html = render(base);
  assert.ok(!html.includes("مؤقت الخلط"), "كارت «مؤقت الخلط» القديم ما زال موجوداً");
  assert.ok(!html.includes("مؤقت الزيت"), "كارت «مؤقت الزيت» القديم ما زال موجوداً");
  assert.ok(!html.includes("مؤقت بوابة"), "كارت «مؤقت بوابة التفريغ» القديم ما زال موجوداً");
  assert.ok(!html.includes("متبقّي · منقضي"), "سطر «متبقّي · منقضي» القديم ما زال موجوداً");
});

test("كل عدّاد ملتصق بمعدّته لا في شريط أعلى", () => {
  const list = timers(render(base));
  const pos = (g: any) => {
    const m = /translate\(([-\d.]+),\s*([-\d.]+)\)/.exec(String(g.getAttribute("transform")));
    return { x: Number(m![1]), y: Number(m![2]) };
  };
  const by = Object.fromEntries(
    list.map((g) => [(String(g.getAttribute("aria-label")).match(/(MIX|OIL|GATE)/) || [])[1], pos(g)]),
  ) as Record<string, { x: number; y: number }>;

  // الخلاط MX-301 جسمه في وسط المخطط أسفل اليمين قليلاً من المنتصف
  assert.ok(by.MIX.x > 250 && by.MIX.x < 520 && by.MIX.y > 250 && by.MIX.y < 380, `موضع عدّاد الخلط غريب: ${JSON.stringify(by.MIX)}`);
  // خزان الزيت T-201 أعلاه في وسط المخطط
  assert.ok(by.OIL.y < 200, "عدّاد الزيت يجب أن يكون قريباً من الخزان أعلى المخطط");
  // بوابة التفريغ في الصف السفلي من الخلاط، وعدّادها إلى يمينها
  assert.ok(by.GATE.y > 340 && by.GATE.x > 800, `موضع عدّاد البوابة غريب: ${JSON.stringify(by.GATE)}`);
  // لا عدّاد فوق الحدّ الأعلى في «شريط»
  assert.ok(list.every((g) => pos(g).y > -30), "لا يجوز أن يعود العدّاد إلى شريط أعلى المخطط");
});

test("تحذير أحمر في آخر 5 ثوانٍ، وصيغة د:ث فوق 599 ثانية", () => {
  const near = render({ ...base, MIX_REM_S: 4 });
  assert.ok(near.includes("#F87171"), "آخر 5 ثوانٍ يجب أن تُلوّن العدّاد بالأحمر");

  const long = render({ ...base, OIL_REM_S: 605, OIL_ELAP_S: 30, OIL_DUR_SP: 635 });
  const oil = timers(long).find((g) => String(g.getAttribute("aria-label")).includes("OIL"))!;
  // 605 ثانية = 10:05 ⇒ خمس خانات، والخانة الثالثة هي النقطتان (تُرسم كنقطتين)
  assert.equal(oil.querySelectorAll("polygon").length, 5 * 7, "صيغة د:ث تحتاج خمس خانات");
  assert.ok(oil.querySelectorAll("rect").length >= 4, "نقطتا الفصل يجب أن تُرسما");
});

test("بلا اتصال: شرائح بلا رقم مُختلق", () => {
  const html = render(base, false);
  for (const g of timers(html)) {
    const label = String(g.getAttribute("aria-label"));
    assert.ok(label.includes("لا قراءة"), `العدّاد يجب أن يعلن فقدان القراءة: ${label}`);
  }
  assert.ok(html.includes('fill="#334155"'), "العدّاد بلا اتصال يجب أن يكون حيادياً لا ملوّناً");
});

test.after(() => win.close());
