/* 2.11.3 — الشحنة العالقة في الخلاط تُعلن نفسها على المخطط، لا في شاشة بعيدة.
 *
 * العطل الميداني: الخط توقف وسط الخلط، والشحنة باقية في الحلة. المشغّل يحاول تحميل
 * طلبية جديدة فيرى رسالة «توجد شحنة عالقة» في نافذة إصدار الأمر — أي أنه يعرف
 * بالمشكلة في المكان الخطأ وبعد فوات الوقت.
 *
 * هنا نتحقق من ثلاثة أمور في الشاشة نفسها:
 *   1. حين تعلن وحدة التحكم شحنة عالقة، يظهر شريط تحذير أعلى المخطط مع زر تفريغ.
 *   2. الشريط يختفي فور إعلان الفراغ (ذاكرة حرة + ``MIX_IS_EMPTY``).
 *   3. حين لا تكون هناك شحنة، لا يظهر أي تحذير كاذب.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><main></main></body></html>", {
  url: "http://plant.test/live",
  pretendToBeVisual: true,
});
const win: any = dom.window;

class FakeChannel {
  onmessage: ((ev: any) => void) | null = null;
  postMessage() {}
  close() {}
}

/** لقطة حكم الخلاط التي يرجعها الخادم — تُبدَّل من الاختبار. */
let stuckState: any = {};

Object.assign(globalThis, {
  window: win,
  document: win.document,
  HTMLElement: win.HTMLElement,
  Element: win.Element,
  Node: win.Node,
  SVGElement: win.SVGElement,
  getComputedStyle: win.getComputedStyle.bind(win),
  BroadcastChannel: FakeChannel as any,
  localStorage: win.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (cb: any) => setTimeout(() => cb(Date.now()), 0),
  cancelAnimationFrame: (id: any) => clearTimeout(id),
});
(win as any).BroadcastChannel = FakeChannel;

/** حالة PLC حية: الخط متوقف، الوضع يدوي، ولا شحنة في الذاكرة الافتراضية. */
const liveValues = (over: Record<string, any> = {}) => ({
  AUTO_MODE: false,
  SYS_RUN: false,
  AUTO_STEP: 0,
  MIX_STEP: 0,
  MIX_HAS_BCH: false,
  DUMP_IN_PROG: false,
  MIX_IS_EMPTY: true,
  Q_GATE_IX: false,
  Q_GATE_MIX: false,
  Q_MIXER: false,
  Q_SC_MIX: false,
  Q_SAQ_FIN: false,
  MAN_OK_MXG: true,
  ACT_WEIGHT: 0,
  WEIGHT_SP: 80,
  CFG_SGL_BCH: false,
  CFG_OIL_EN: true,
  ...over,
});

const plcState = (over: Record<string, any> = {}) =>
  ({
    operating_mode: "CONTROL_ENABLED",
    data_quality: "LIVE",
    connected: true,
    plc: { ip_address: "10.0.0.5", tcp_port: 502, unit_id: 1, protocol: "MODBUS_TCP" },
    pipeline: { hopper_batch_id: null, mixer_batch_id: null },
    values: liveValues(over),
    active_alarms: [],
    unavailable_outputs: [],
    live_trend: [],
  } as any);

(win as any).fetch = async (url: string) => {
  const path = String(url);
  let body: any = {};
  if (path.includes("/api/plc/mixer/stuck-batch")) body = stuckState;
  else if (path.includes("/api/materials")) body = [];
  else if (path.includes("/api/system")) body = {};
  const json = async () => body;
  return { ok: true, status: 200, headers: { get: () => "application/json" }, json, text: async () => JSON.stringify(body) } as any;
};
globalThis.fetch = (win as any).fetch;

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { ScadaWorkstationView } = await import("../src/components/ScadaWorkstationView");

const mount = async (values: Record<string, any> = {}) => {
  const host = win.document.querySelector("main")!;
  const root = createRoot(host);
  await act(async () => {
    root.render(
      React.createElement(ScadaWorkstationView, {
        plcState: plcState(values),
        canControl: true,
        canConfigurePlc: true,
        canAck: true,
        onNavigatePlcSetup: () => {},
        notify: () => {},
      }),
    );
  });
  // الشريط يعتمد على استجابة الخادم؛ نترك الدورة الأولى تكتمل
  await act(async () => {
    await new Promise((r) => setTimeout(r, 80));
  });
  return { host, root };
};

const clear = (root: any) => act(() => root.unmount());
const bodyOf = (host: any) => String(host.textContent || "");

test("شحنة عالقة: شريط تحذير فوق المخطط وزر تفريغ ظاهر", async () => {
  stuckState = {
    has_stuck_batch: true,
    is_released: false,
    mix_has_bch: true,
    dump_in_prog: false,
    mix_is_empty: false,
    mix_step: 50,
    auto_mode: false,
    sys_run: false,
    gate_open: false,
    mixer_running: false,
    screw_running: false,
    final_screw_running: false,
    manual_permit: true,
    can_drain: true,
    blockers_ar: [],
    next_step_ar: "ابدأ التفريغ: يفتح البوابة ويُشغّل البريمة والساقية ويبقيها مفتوحة 5 ثوانٍ",
    hold_s_default: 5,
  };

  const { host, root } = await mount({ MIX_HAS_BCH: true, MIX_IS_EMPTY: false, MIX_STEP: 50 });
  const body = bodyOf(host);
  assert.ok(body.includes("شحنة عالقة في الخلاط"), "لم يظهر تحذير الشحنة العالقة أعلى المخطط");
  assert.ok(body.includes("تفريغ الشحنة"), "لا يوجد زر تفريغ من الشريط");
  assert.ok(body.includes("ابدأ التفريغ"), "الخطوة التالية غير معروضة للمشغّل");
  await clear(root);
});

test("بعد إعلان الفراغ يختفي التحذير تماماً", async () => {
  stuckState = {
    has_stuck_batch: false,
    is_released: true,
    mix_has_bch: false,
    dump_in_prog: false,
    mix_is_empty: true,
    mix_step: 0,
    auto_mode: false,
    sys_run: false,
    gate_open: false,
    mixer_running: false,
    screw_running: false,
    final_screw_running: false,
    manual_permit: true,
    can_drain: false,
    blockers_ar: ["لا توجد شحنة عالقة معلنة في الخلاط"],
    next_step_ar: "الخلاط محرَّر — يمكن تحميل الطلبية الجديدة",
    hold_s_default: 5,
  };

  const { host, root } = await mount({ MIX_HAS_BCH: false, MIX_IS_EMPTY: true });
  const body = bodyOf(host);
  assert.ok(!body.includes("شحنة عالقة في الخلاط"), "تحذير كاذب بعد أن أعلنت وحدة التحكم الفراغ");
  await clear(root);
});

test("لا تحذير حين لا توجد شحنة معلنة أصلاً", async () => {
  stuckState = {
    has_stuck_batch: false,
    is_released: true,
    mix_has_bch: false,
    dump_in_prog: false,
    mix_is_empty: true,
    mix_step: 0,
    auto_mode: false,
    sys_run: false,
    gate_open: false,
    mixer_running: false,
    screw_running: false,
    final_screw_running: false,
    manual_permit: true,
    can_drain: false,
    blockers_ar: [],
    next_step_ar: "",
    hold_s_default: 5,
  };

  const { host, root } = await mount();
  assert.ok(!bodyOf(host).includes("شحنة عالقة في الخلاط"), "تحذير بلا سبب");
  await clear(root);
});

test.after(() => {
  try {
    win.close();
  } catch {
    /* ignore */
  }
});
