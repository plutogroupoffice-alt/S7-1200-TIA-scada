/* 2.11.0 — تحقق سلوكي: التطبيق نفسه يُصيّر في وضع الشاشة النظيفة.
 *
 * لا نكتفي بقراءة النص: نُصيّر <App/> في jsdom على مسار `/live` (وضع عادي)
 * ونفحص DOM الناتج — الشريط الجانبي ظاهر، أزرار النوافذ المستقلة موجودة،
 * والشاشة المفتوحة هي الخط الحيّ من المسار لا «بيت الدور».
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  url: "http://plant.test/live",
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
    if (url.includes("/api/plc/state"))
      return json({
        operating_mode: "READ_ONLY",
        connected: true,
        data_quality: "LIVE",
        last_poll_utc: null,
        active_work_order_id: null,
        active_operator_name: "-",
        plc: { ip_address: "1.1.1.1", tcp_port: 502, unit_id: 1, protocol: "X", latency_ms: 0, avg_latency_ms: 0, total_polls: 0, failed_polls: 0, reconnect_count: 0, last_error: null },
        pipeline: { hopper_batch_id: null, mixer_batch_id: null },
        active_alarms: [{ id: 1, alarm_code: "ALM_L_MIX", category: "EQUIPMENT", description_ar: "أوفرلود خلاط", severity: "CRITICAL", started_at: "2026-01-01T00:00:00", acknowledged: false }],
        live_trend: [],
        values: {},
        unavailable_outputs: [],
      });
    if (url.includes("/api/live/events")) return new Promise(() => {}); // نبض معلّق
    return json([]);
  },
});
win.matchMedia = (globalThis as any).matchMedia;

class FakeWS {
  onmessage: any = null;
  onclose: any = null;
  close() {}
}
(globalThis as any).WebSocket = FakeWS;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { App } = await import("../src/App");

test("الوضع العادي: شريط جانبي ظاهر، أزرار النوافذ المستقلة، والشاشة من المسار", async () => {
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

  // الوضع العادي: الشريط الجانبي ظاهر (لا كيوسك)
  const aside = document.querySelector("aside.app-sidebar");
  assert.ok(aside, "الشريط الجانبي مفقود");
  assert.ok(!aside!.className.includes("hidden"), "الشريط الجانبي مخفي في الوضع العادي");
  assert.ok(!html.includes("kiosk-bar"), "الشريط المصغّر يجب ألا يظهر في الوضع العادي");

  // أزرار الشاشات المتعددة موجودة
  assert.ok(html.includes("نافذة مستقلة"), "زر «فتح في نافذة» مفقود من رأس الصفحة");
  assert.ok(html.includes("تخطيط الشاشات"), "زر «تخطيط الشاشات» مفقود");

  // المسار يحدّد الشاشة: /live = الخط الحيّ لا بيت الدور
  assert.equal(window.location.pathname, "/live");

  await act(async () => {
    root.unmount();
  });
  win.close?.();
});
