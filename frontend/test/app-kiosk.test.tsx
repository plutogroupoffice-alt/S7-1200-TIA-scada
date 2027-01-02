/* 2.11.0 — تحقق سلوكي: التطبيق نفسه يُصيّر في وضع الشاشة النظيفة.
 *
 * لا نكتفي بقراءة النص: نُصيّر <App/> في jsdom على مسار `/alarms?kiosk=1`
 * ونفحص DOM الناتج — الشريط الجانبي مخفي، الشريط المصغّر موجود، والشاشة
 * المفتوحة هي الإنذارات (من المسار) لا «الخط الحيّ».
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  url: "http://plant.test/alarms?kiosk=1",
  pretendToBeVisual: true,
});
const win: any = dom.window;

class FakeChannel {
  static all: FakeChannel[] = [];
  onmessage: ((ev: any) => void) | null = null;
  constructor() {
    FakeChannel.all.push(this);
  }
  postMessage() {}
  close() {
    FakeChannel.all = FakeChannel.all.filter((c) => c !== this);
  }
}

const store: Record<string, string> = { pluto_token: "test-token" };
const user = {
  id: 1,
  username: "operator1",
  full_name: "مشغّل الاختبار",
  role_code: "operator",
  role_name_ar: "مشغّل",
  permissions: ["scada.view", "alarm.view", "alarm.ack", "scada.control", "batch.view"],
};

const json = (value: unknown) =>
  Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(value) } as any);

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
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  IS_REACT_ACT_ENVIRONMENT: true,
  matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }),
  fetch: (input: any) => {
    const url = String(input);
    if (url.includes("/api/auth/me")) return json(user);
    if (url.includes("/api/system/version")) return json({ version: "2.11.0" });
    if (url.includes("/api/system/access")) return json({ primary_url: null, urls: [], hostname: "x", local_url: "/", lan_ready: false });
    if (url.includes("/api/settings")) return json([]);
    if (url.includes("/api/live/events")) return new Promise(() => {}); // نبض معلّق
    return json([]);
  },
});
win.matchMedia = (globalThis as any).matchMedia;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { App } = await import("../src/App");

test("وضع kiosk: لا شريط جانبي، شريط مصغّر موجود، والشاشة من المسار", async () => {
  const root = createRoot(document.getElementById("root")!);
  await act(async () => {
    root.render(React.createElement(App));
  });
  // ننتظر استعادة الجلسة وقراءة الإعدادات
  await act(async () => {
    await new Promise((r) => setTimeout(r, 1300));
  });

  const html = document.body.innerHTML;
  assert.ok(html.length > 500, "التطبيق لم يُصيّر");
  assert.ok(html.includes("kiosk-bar"), "الشريط المصغّر غير موجود في الكيوسك");
  assert.ok(html.includes("kiosk-clock"), "الشريط المصغّر لا يعرض الساعة");

  const aside = document.querySelector("aside.app-sidebar");
  assert.ok(aside, "الشريط الجانبي غير موجود في DOM");
  assert.ok(aside!.className.includes("hidden"), "الشريط الجانبي يظهر في وضع الشاشة النظيفة");

  // العنوان يجب أن يكون الإنذارات (F5) لا الخط الحيّ
  assert.equal(window.location.pathname, "/alarms");

  await act(async () => {
    root.unmount();
  });
  // نُنهي أي مؤقت/اشتراك معلّق كي لا تنتظر العملية نبضاً حيّاً إلى الأبد
  win.close?.();
  (globalThis as any).process?.removeAllListeners?.("beforeExit");
});
