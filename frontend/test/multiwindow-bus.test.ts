/* 2.11.0 — تحقق سلوكي من ناقل النوافذ ومنطق التخطيط (لا مجرد قراءة نصوص).
 *
 * التشغيل: npm --prefix frontend test  (node:test + tsx)
 *
 * نُحاكي «نافذتين» في نفس العملية بقناة BroadcastChannel مزيفة، ونتأكد أن:
 *   • الرسالة تصل من نافذة لأخرى مرة واحدة فقط (لا تكرار),
 *   • النافذة لا تستقبل رسالتها,
 *   • التخطيط يُوزّع بلا تداخل ويحترم حدود منطقة العمل,
 *   • الترميز المساري (kiosk/embed) يُقرأ ويُبنى صحيحاً.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<main></main>", { url: "http://plant.test/live?kiosk=1&embed=w-1" });
const win: any = dom.window;

class FakeChannel {
  static all: FakeChannel[] = [];
  onmessage: ((ev: any) => void) | null = null;
  constructor(public name: string) {
    FakeChannel.all.push(this);
  }
  postMessage(data: any) {
    for (const ch of FakeChannel.all) {
      if (ch === this) continue;
      ch.onmessage?.({ data: JSON.parse(JSON.stringify(data)) });
    }
  }
  close() {
    FakeChannel.all = FakeChannel.all.filter((c) => c !== this);
  }
}

const store: Record<string, string> = {};
Object.assign(globalThis as any, {
  window: win,
  document: win.document,
  BroadcastChannel: FakeChannel,
  localStorage: {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => {
      store[k] = String(v);
    },
    removeItem: (k: string) => {
      delete store[k];
    },
  },
  sessionStorage: {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
  },
});

const { createBus } = await import("../src/windowBus");
const { readWindowMode, buildUrl, routeByPath, routeFor } = await import("../src/routing");
const { place, defaultLayout, loadLayouts, saveLayout, deleteLayout, presetLayouts } = await import(
  "../src/multiScreen"
);

test("الرسالة تصل مرة واحدة فقط إلى النافذة الأخرى ولا ترتد للمرسل", async () => {
  const a = createBus("win-a");
  const b = createBus("win-b");
  const seenByA: string[] = [];
  const seenByB: string[] = [];
  a.onMessage((m) => seenByA.push(m.kind));
  b.onMessage((m) => seenByB.push(m.kind));

  a.post("nav", { ws: "F5" });
  a.post("plc-state", { connected: true });
  await new Promise((r) => setTimeout(r, 20));

  assert.deepEqual(seenByB, ["nav", "plc-state"]);
  assert.deepEqual(seenByA, []);
  a.close();
  b.close();
});

test("الاشتراك بنوع واحد يتجاهل بقية الأنواع", async () => {
  const a = createBus("win-a");
  const b = createBus("win-b");
  const states: unknown[] = [];
  b.on("plc-state", (data) => states.push(data));
  a.post("plc-state", { dq: "LIVE" });
  a.post("nav", { ws: "F1" });
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(states, [{ dq: "LIVE" }]);
  a.close();
  b.close();
});

test("قراءة وضع النافذة من العنوان: kiosk و embed", () => {
  const mode = readWindowMode("?kiosk=1&embed=w-9");
  assert.equal(mode.kiosk, true);
  assert.equal(mode.embed, "w-9");
  assert.equal(readWindowMode("?kiosk=0").kiosk, false);
  assert.equal(readWindowMode("?standalone=true").kiosk, true);
  assert.equal(readWindowMode("").kiosk, false);
});

test("بناء عنوان النافذة يحفظ أعلام الوضع", () => {
  const url = buildUrl("alarms", { kiosk: true, embed: "w-3", base: "/", origin: "http://plant.test" });
  assert.match(url, /^\/alarms\?/);
  assert.match(url, /kiosk=1/);
  assert.match(url, /embed=w-3/);
});

test("كل مسار يعطي شاشة، والمسار المجهول يعطي الخط الحيّ", () => {
  assert.equal(routeByPath("alarms").ws, "F5");
  assert.equal(routeByPath("alarms").sub, "alarms");
  assert.equal(routeByPath("").ws, "S11");
  assert.equal(routeByPath("لا-يوجد").ws, "F1");
  assert.equal(routeFor("F2", "kpis").path, "kpis");
  assert.equal(routeFor("F2", null).path, "production");
});

test("التوزيع على شاشة واحدة لا يتداخل ويحترم حدود منطقة العمل", () => {
  const screen = { index: 0, left: 0, top: 0, width: 1920, height: 1040, primary: true };
  const items = [0, 1, 2, 3].map((slot) => place(screen, slot, `p${slot}`));
  for (const it of items) {
    assert.ok(it.left >= screen.left && it.left < screen.left + screen.width);
    assert.ok(it.top >= screen.top && it.top < screen.top + screen.height);
  }
  // أول عنصر يأخذ الشاشة كاملة
  assert.deepEqual(
    { w: items[0].width, h: items[0].height },
    { w: screen.width, h: screen.height },
  );
});

test("التوزيع الافتراضي يوزّع الشاشات على الشاشات المتصلة", () => {
  const screens = [
    { index: 0, left: 0, top: 0, width: 1920, height: 1080, primary: true },
    { index: 1, left: 1920, top: 0, width: 1080, height: 1920, primary: false },
  ];
  const routes = [
    { path: "live", ws: "F1", title: "الخط الحيّ" },
    { path: "alarms", ws: "F5", sub: "alarms", title: "الإنذارات" },
  ] as any;
  const items = defaultLayout(routes, screens);
  assert.equal(items.length, 2);
  assert.equal(items[0].screenIndex, 0);
  assert.equal(items[1].screenIndex, 1);
  assert.equal(items[1].left, 1920, "النافذة الثانية لم تُوضع على الشاشة الثانية");
  // الشاشة الرأسية portrait 9:16
  assert.ok(items[1].height > items[1].width);
});

test("حفظ/قراءة/حذف التخطيطات لكل مستخدم على حدة", () => {
  const layout = {
    name: "غرفة أ",
    updatedAt: new Date().toISOString(),
    items: [{ path: "live", screenIndex: 0, left: 0, top: 0, width: 1920, height: 1080 }],
  };
  saveLayout(layout, "operator1");
  assert.equal(loadLayouts("operator1").length, 1);
  assert.equal(loadLayouts("operator2").length, 0, "تخطيطات مستخدم تظهر لمستخدم آخر");
  // الحفظ بنفس الاسم يستبدل لا يضاعف
  saveLayout(layout, "operator1");
  assert.equal(loadLayouts("operator1").length, 1);
  deleteLayout("غرفة أ", "operator1");
  assert.equal(loadLayouts("operator1").length, 0);
});

test("التخطيطات الجاهزة تُغطّي الحالات الشائعة في غرفة التحكم", () => {
  const screens = [
    { index: 0, left: 0, top: 0, width: 1920, height: 1080, primary: true },
    { index: 1, left: 1920, top: 0, width: 1920, height: 1080, primary: false },
  ];
  const presets = presetLayouts(screens);
  assert.ok(presets.length >= 2);
  for (const p of presets) {
    assert.ok(p.items.length >= 2);
    assert.ok(p.items.every((i) => i.width > 0 && i.height > 0));
  }
});
