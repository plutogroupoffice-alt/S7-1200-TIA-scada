/* 2.11.5 — «شحنة عالقة» لا تظهر والخط يعمل: الحكم يحتاج توقف الدورة والمعدات.
 *
 * شكوى المشغّل بالحرف: «يظهر لي شحنة عالقة في الخلاط وشريط وزر تفريغ رغم أن الخط
 * في حالة تشغيل أوتوماتيك والمعدات تعمل — يجب أن تكون العبارة والزر فقط عند وجود
 * شحنة عالقة وليس هناك معدات تعمل: الخلاط وبريمة تحت الخلاط وساقية المنتج النهائي».
 *
 * السبب أن البت `MIX_HAS_BCH` مرفوع طوال الدورة الطبيعية في وحدة التحكم (من تفريغ
 * الميزان حتى نهاية التفريغ). هذه الحراسة تثبت أن الشاشة تحتاج شرطين معاً:
 *   ١) شحنة محتجزة في الذاكرة  ∧  ٢) لا دورة أوتوماتيكية سليمة ولا معدات شغّالة.
 *
 * وتثبت كذلك أن الحالة الحقيقية (خط متوقف + شحنة) **تظل** تُعلن الشحنة العالقة،
 * فلا يكون الإصلاح قد أخفى الحالة التي بُنيت لها الشاشة أصلاً.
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

/** لقطة الخط: ينتج أوتوماتيكياً بمعداته، والبت مرفوع لأنها دورة سليمة. */
let plcValues: Record<string, any> = {};
/** حكم الخادم كما يصل من `/api/plc/mixer/stuck-batch`. */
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

const liveValues = (over: Record<string, any> = {}) => ({
  AUTO_MODE: true,
  SYS_RUN: true,
  AUTO_STEP: 9,
  MIX_STEP: 50,
  MIX_HAS_BCH: true, // الدورة الطبيعية ترفعه فعلاً
  DUMP_IN_PROG: false,
  MIX_IS_EMPTY: false,
  Q_MIXER: true,
  Q_SC_MIX: true,
  Q_SAQ_FIN: true,
  Q_GATE_MIX: false,
  MAN_OK_MXG: true,
  MIX_ELAP_S: 12,
  MIX_REM_S: 18,
  MIX_TIME_SP: 30,
  DISCH_ELAP_S: 0,
  DISCH_REM_S: 10,
  DISCH_TM_SP: 10,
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
  else if (path.includes("/api/plc/mixer/cycle-state")) body = stuckState;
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
  await act(async () => {
    await new Promise((r) => setTimeout(r, 120));
  });
  return { host, root };
};

const clear = (root: any) => act(() => root.unmount());
const bodyOf = (host: any) => String(host.textContent || "");

/** الحكم كما سيرسله الخادم بعد 2.11.5 (يشمل الحقلين الجديدين). */
const serverVerdict = (over: Record<string, any> = {}) => ({
  has_stuck_batch: false,
  batch_in_memory: true,
  line_energised: true,
  is_released: false,
  mix_has_bch: true,
  dump_in_prog: false,
  mix_is_empty: false,
  mix_step: 50,
  auto_mode: true,
  sys_run: true,
  gate_open: false,
  mixer_running: true,
  screw_running: true,
  final_screw_running: true,
  manual_permit: true,
  can_drain: false,
  blockers_ar: [],
  phase: "MIXING",
  mix_elapsed_s: 12,
  mix_remaining_s: 18,
  mix_time_sp: 30,
  disch_elapsed_s: 0,
  disch_remaining_s: 10,
  disch_time_sp: 10,
  estimated_s: 28,
  can_resume: false,
  steps: [],
  ...over,
});

test("دورة أوتوماتيكية سليمة: لا شريط «شحنة عالقة» ولا زر تفريغ", async () => {
  stuckState = serverVerdict();
  const { host, root } = await mount();

  const text = bodyOf(host);
  assert.ok(
    !text.includes("شحنة عالقة في الخلاط"),
    "الشريط التحذيري ظهر والخط ينتج أوتوماتيكياً بمعداته — هذا عطل الشاشة الذي شكا منه المشغّل",
  );
  // الزر يبقى في مكانه الثابت على لوحة المفاتيح (لا يختفي فيتحرك ما حوله أثناء
  // التشغيل) لكنه **معطّل ولا يعرض أي زمن متبقٍّ** — لا يُغرِي المشغّل بضغطه.
  const resumeBtn = Array.from(host.querySelectorAll("button")).find((b: any) =>
    String(b.textContent || "").includes("استكمال وتفريغ الشحنة العالقة"),
  ) as any;
  assert.ok(resumeBtn, "زر الاستكمال يجب أن يبقى في مكانه على اللوحة");
  assert.equal(resumeBtn.disabled, true, "زر الاستكمال مفعّل والخط في دورة سليمة");
  assert.ok(
    String(resumeBtn.textContent || "").includes("لا شحنة عالقة"),
    "الزر يعرض «لا شحنة عالقة» — لا زمن متبقٍّ يوهم بوجود شحنة",
  );

  await clear(root);
});

test("الخط يعمل ولو تخلّف حكم الخادم: شرط المعدات يحمي الشاشة", async () => {
  // الخادم (نسخة قديمة أو قراءة قديمة) يقول «عالقة»، لكن الوسوم تقول إن الخلاط
  // والبريمة والساقية تعمل — الشاشة يجب ألا تصدّق الحكم وحده.
  stuckState = serverVerdict({ has_stuck_batch: true, line_energised: true });
  const { host, root } = await mount({
    SYS_RUN: true,
    AUTO_MODE: true,
    Q_MIXER: true,
    Q_SC_MIX: true,
    Q_SAQ_FIN: true,
  });

  const text = bodyOf(host);
  assert.ok(
    !text.includes("شحنة عالقة في الخلاط"),
    "شرط المعدات لم يعمل: ظهر الشريط والخلاط والبريمة والساقية شغّالة",
  );

  await clear(root);
});

test("حالة حقيقية: خط متوقف + شحنة ⇒ العبارة والزر يظهران", async () => {
  stuckState = serverVerdict({
    has_stuck_batch: true,
    batch_in_memory: true,
    line_energised: false,
    auto_mode: false,
    sys_run: false,
    mixer_running: false,
    screw_running: false,
    final_screw_running: false,
    can_drain: true,
    next_step_ar: "ابدأ التفريغ: يفتح البوابة ويُشغّل البريمة والساقية",
  });
  const { host, root } = await mount({
    SYS_RUN: false,
    AUTO_MODE: false,
    Q_MIXER: false,
    Q_SC_MIX: false,
    Q_SAQ_FIN: false,
  });

  const text = bodyOf(host);
  assert.ok(text.includes("شحنة عالقة في الخلاط"), "الإصلاح أخفى الحالة الحقيقية");
  const resumeBtn = Array.from(host.querySelectorAll("button")).find((b: any) =>
    String(b.textContent || "").includes("استكمال وتفريغ الشحنة العالقة"),
  ) as any;
  assert.ok(resumeBtn, "زر الاستكمال مطلوب هنا");
  assert.equal(resumeBtn.disabled, false, "الخط متوقف وشحنة عالقة — الزر يجب أن يعمل");
  assert.ok(
    String(resumeBtn.textContent || "").includes("متبقٍ"),
    "يجب أن يعرض الزمن المتبقي من نقطة التوقف",
  );

  await clear(root);
});

test.after(() => {
  try {
    win.close();
  } catch {
    /* ignore */
  }
});
