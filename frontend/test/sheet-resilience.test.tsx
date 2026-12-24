/* 2.11.2 — زر «ورقة الإنتاج» لا يعطي صفحة بيضاء.
 *
 * عطل فعلي: الضغط على الزر من شاشة أوامر التشغيل ترك المشغّل على صفحة فارغة
 * بلا طريقة للرجوع. السببان ممكنان، وكلاهما محروس هنا:
 *
 *   1. استجابة ناقصة من الخادم (حقل `requirement` أو `batches` غائب/`null`)
 *      كانت تُسقط تصيير المكوّن — الآن تُطبَّع قبل التصيير وتُعرض الورقة بما وصل.
 *   2. أي خطأ تصيير آخر صار يُلتقط بـ `ErrorBoundary` فيُعرض زر «إعادة تحميل /
 *      العودة للرئيسية» بدل شجرة React ميتة.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  url: "http://plant.test/production",
  pretendToBeVisual: true,
});
const win: any = dom.window;

class FakeChannel {
  onmessage: ((ev: any) => void) | null = null;
  postMessage() {}
  close() {}
}

const responses: Record<string, any> = {};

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
});
(win as any).BroadcastChannel = FakeChannel;
(win as any).fetch = async (url: string) => {
  const key = Object.keys(responses).find((k) => String(url).includes(k));
  const body = key ? responses[key] : {};
  return {
    ok: true,
    status: 200,
    headers: { get: () => "application/json" },
    json: async () => body,
    text: async () => JSON.stringify(body),
    blob: async () => new Blob([JSON.stringify(body)]),
  } as any;
};
globalThis.fetch = (win as any).fetch;

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { ErrorBoundary } = await import("../src/ErrorBoundary");
const { UnifiedProductionDialog } = await import("../src/components/UnifiedProductionDialog");

const mount = (node: any) => {
  const host = win.document.getElementById("root");
  const root = createRoot(host);
  act(() => {
    root.render(node);
  });
  return { host, root };
};

const text = (host: any) => String(host.textContent || "");

test("الورقة تُعرض حتى لو رجع الخادم بلا requirement ولا batches", async () => {
  // استجابة الحالة الحرجة: كل الحقول التعريفية موجودة، والمصفوفتان غائبتان
  responses["/production"] = {
    scope: "PLANT",
    owner_ar: "مخزون المصنع",
    order_number: "WO-2026-0007",
    customer_name: "عميل تجربة",
    recipe_name: "تركيبة 80-15-5",
    qty_required_kg: 100,
    qty_produced_kg: 0,
    coverage_policy: "CHECK_STOCK",
    recorded_from_line: true,
    manual_entry: false,
    // requirement و batches مفقودتان عمداً
  };

  const { host, root } = mount(
    React.createElement(UnifiedProductionDialog, {
      open: true,
      orderRef: "WO-2026-0007",
      notify: () => {},
      onClose: () => {},
      onDone: () => {},
    }),
  );
  await act(async () => {
    await new Promise((r) => setTimeout(r, 40));
  });

  const body = text(host);
  assert.ok(body.includes("WO-2026-0007"), "رقم الأمر لم يظهر — الورقة فارغة");
  assert.ok(body.includes("عميل تجربة"), "بيانات العميل لم تظهر");
  assert.ok(!body.includes("توقف عرض الشاشة"), "المكوّن سقط بدل أن يُطبّع الاستجابة");

  act(() => root.unmount());
});

test("حائط الأمان يعطي مخرجاً بدل صفحة بيضاء", async () => {
  const Boom: React.FC = () => {
    throw new Error("خطأ تصيير تجريبي في مستند");
  };
  const { host, root } = mount(
    React.createElement(ErrorBoundary, null, React.createElement(Boom as any, null)),
  );
  await act(async () => {
    await new Promise((r) => setTimeout(r, 20));
  });
  const body = text(host);
  assert.ok(body.includes("توقف عرض الشاشة"), "لا توجد شاشة استرجاع");
  assert.ok(body.includes("إعادة تحميل الشاشة"), "لا يوجد زر إعادة تحميل");
  assert.ok(body.includes("العودة إلى الرئيسية"), "لا يوجد زر رجوع للرئيسية");
  assert.ok(body.includes("بيانات المصنع سليمة"), "الرسالة لا تطمئن المشغّل بشأن الخط");

  act(() => root.unmount());
});

test.after(() => {
  try {
    win.close();
  } catch {
    /* ignore */
  }
});
