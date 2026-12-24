import test from "node:test";
import assert from "node:assert/strict";
import { File } from "node:buffer";
import { JSDOM } from "jsdom";
import React, { act } from "react";
import write from "write-excel-file/node";

// Exercise the same file input, workbook reader, field validation and HTTP writer as the UI.
// Only the HTTP transport is stubbed here. The corresponding routes are exercised by pytest.
const dom = new JSDOM("<main></main>", { url: "http://plant.test/" });
const win = dom.window;
Object.assign(globalThis, {
  window: win,
  document: win.document,
  localStorage: win.localStorage,
  DOMParser: win.DOMParser,
  CustomEvent: win.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
win.confirm = () => true;
const { createRoot } = await import("react-dom/client");
const { PartiesHubView } = await import("../src/components/hub/PartiesHubView");
const { TodayView } = await import("../src/components/TodayView");
const ok = (value: unknown) => Response.json(value);

test("imports the valid workbook row, reports its invalid neighbour and never duplicates a matching party", async () => {
  const root = createRoot(document.querySelector("main")!),
    writes: any[] = [];
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), win.location.href);
    if (url.pathname === "/api/parties/directory") return ok([]);
    if (url.pathname === "/api/parties/duplicates")
      return ok(
        url.searchParams.get("name") === "Duplicate"
          ? [{ name: "Duplicate", code: "S1", reasons_ar: "الاسم" }]
          : [],
      );
    if (init?.method === "POST" && url.pathname === "/api/suppliers") {
      writes.push(JSON.parse(String(init.body)));
      return ok({ id: 1 });
    }
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  await act(async () => root.render(<PartiesHubView hasPerm={() => true} openStatement={() => {}} />));
  try {
    const buffer = await write([
      ["نوع الطرف", "اسم الطرف"],
      ["supplier", "مورد اختباري"],
      ["OTHER", "رفض النوع"],
      ["supplier", "Duplicate"],
    ]).toBuffer();
    const file = new File([buffer], "parties.xlsx");
    const input = win.document.querySelector("input[type=file]")!;
    Object.defineProperty(input, "files", { value: [file] });
    await act(async () => {
      input.dispatchEvent(new win.Event("change", { bubbles: true }));
    });
    for (let i = 0; i < 100 && !win.document.body.textContent!.includes("استُورد"); i++)
      await act(async () => {
        await new Promise((r) => setTimeout(r, 20));
      });
    const text = win.document.body.textContent!;
    assert.match(text, /استُورد 1 سطراً/);
    assert.match(text, /سطر 3:.*OTHER/);
    assert.match(text, /سطر 4:.*طرف مشابه/);
    assert.deepEqual(
      writes.map((v) => v.name),
      ["مورد اختباري"],
    );
    assert.equal(writes[0].force_duplicate, false);
    assert.equal(win.document.querySelectorAll("table").length, 1);
  } finally {
    await act(async () => root.unmount());
  }
});

test("phone numbers are never summed into a totals row (2.10.5)", async () => {
  // الرقم اللي ظهر في ورقة مطبوعة: مجموع هواتف ثلاثة عملاء = 3,879,012,343
  // (01223456789 + 01555667788 + 01099887766). الهاتف معرّف لا مبلغ، وجمعه كارثة.
  const root = createRoot(document.querySelector("main")!);
  const directory = [
    { id: 1, party_key: "customer:1", kind: "customer", code: "CUS-0001", name: "مزارع الدلتا", phone: "01223456789", outstanding: 1000, account_status: "ACTIVE", customer_type: "RETAIL", address: "طنطا" },
    { id: 2, party_key: "customer:2", kind: "customer", code: "CUS-0002", name: "شركة النور", phone: "01555667788", outstanding: 2500, account_status: "ACTIVE", customer_type: "WHOLESALE", address: "كفر الشيخ" },
    { id: 3, party_key: "customer:3", kind: "customer", code: "CUS-0003", name: "مزرعة الأمل", phone: "01099887766", outstanding: 25, account_status: "ACTIVE", customer_type: "RETAIL", address: "سيدي سالم" },
  ];
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), win.location.href);
    if (url.pathname === "/api/parties/directory") return ok(directory);
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  await act(async () => root.render(<PartiesHubView hasPerm={() => true} openStatement={() => {}} />));
  try {
    for (let i = 0; i < 100 && !win.document.querySelector("tfoot"); i++)
      await act(async () => {
        await new Promise((r) => setTimeout(r, 20));
      });
    const foot = win.document.querySelector("tfoot")!;
    assert.ok(foot, "سطر المجاميع غير موجود");
    const cells = Array.from(foot.querySelectorAll("td")).map((td) => td.textContent || "");
    const footText = cells.join(" | ");

    // لا يظهر مجموع الهواتف بأي صيغة (لا 3,879,012,343 ولا 3879012343)
    assert.ok(!/3[,.\s]?879[,.\s]?012[,.\s]?343/.test(footText), `ظهر مجموع الهواتف: ${footText}`);
    assert.ok(!/3\d{9}/.test(footText.replace(/[,\s]/g, "")), `ظهر رقم بحجم هاتف مجموع: ${footText}`);

    // المجاميع المالية الحقيقية ما زالت تعمل (1000 + 2500 + 25)
    assert.equal(cells.filter((c) => c.includes("3,525") || c.includes("3525")).length, 1,
      `مجموع الرصيد المستحق غير صحيح — الخلايا: ${footText}`);
  } finally {
    await act(async () => root.unmount());
  }
});

test("party totals follow filters and include signed balances", async () => {
  const root = createRoot(document.querySelector("main")!);
  const parties = [
    { id: 1, party_key: "customer:1", kind: "customer", code: "C1", name: "عميل", outstanding: -10, account_status: "ACTIVE", customer_type: "RETAIL" },
    { id: 2, party_key: "supplier:2", kind: "supplier", code: "S1", name: "مورد أول", outstanding: 100.25, account_status: "ACTIVE" },
    { id: 3, party_key: "supplier:3", kind: "supplier", code: "S2", name: "مورد ثان", outstanding: 50, account_status: "CLOSED" },
  ];
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), win.location.href);
    if (url.pathname === "/api/parties/directory") return ok(parties);
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  await act(async () => root.render(<PartiesHubView hasPerm={() => false} openStatement={() => {}} />));
  const text = () => win.document.body.textContent!;
  const select = (label: string) => [...win.document.querySelectorAll("label")].find((el) => el.textContent?.startsWith(label))!.querySelector("select")!;
  const change = async (el: HTMLSelectElement, value: string) => {
    await act(async () => { el.value = value; el.dispatchEvent(new win.Event("change", { bubbles: true })); });
  };
  try {
    assert.match(text(), /إجمالي الأرصدة للنتائج المفلترة: 140\.25 \| العملاء: -10\.00 \| الموردون: 150\.25/);
    await change(select("نوع الطرف"), "supplier");
    assert.match(text(), /إجمالي الأرصدة للنتائج المفلترة: 150\.25 \| العملاء: 0\.00 \| الموردون: 150\.25/);
    await change(select("حالة الحساب"), "ACTIVE");
    assert.match(text(), /إجمالي الأرصدة للنتائج المفلترة: 100\.25/);
    await change(select("حالة الحساب"), "ON_HOLD");
    assert.match(text(), /إجمالي الأرصدة للنتائج المفلترة: 0\.00 \| العملاء: 0\.00 \| الموردون: 0\.00/);
    await act(async () => (win.document.querySelector('button[title="مسح كل الفلاتر"]') as HTMLButtonElement).click());
    assert.match(text(), /إجمالي الأرصدة للنتائج المفلترة: 140\.25/);
  } finally {
    await act(async () => root.unmount());
  }
});

test("customer consumption shows both ownership totals and batch details", async () => {
  const root = createRoot(win.document.querySelector("main")!);
  const summary = {row_key:"1:1:M", customer_id:1, customer_name:"عميل تجريبي", material_id:1, material_code:"M", material_name:"ذرة", plant_kg:100, customer_kg:30, unknown_kg:0, total_kg:130, batches:2};
  const details = [
    {row_key:"p:1", date:"2026-05-01", batch_ref:"P-1", order_number:"WO-1", source:"PLANT", source_ar:"المصنع", qty_kg:100, note:"سجل إنتاج المصنع"},
    {row_key:"c:1", date:"2026-05-02", batch_ref:"C-1", order_number:"T-1", source:"CUSTOMER", source_ar:"أمانة العميل", qty_kg:30, note:"مسحوب"},
  ];
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), win.location.href);
    if (url.pathname === "/api/parties/directory") return ok([{id:1, party_key:"customer:1", kind:"customer", code:"C", name:"عميل تجريبي", outstanding:0, account_status:"ACTIVE"}]);
    if (url.pathname === "/api/materials") return ok([{id:1,code:"M",name:"ذرة"}]);
    if (url.pathname === "/api/parties/customers/material-consumption") return ok({rows:url.searchParams.get("detail") === "true" ? details : [summary]});
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  await act(async () => root.render(<PartiesHubView hasPerm={() => true} openStatement={() => {}} />));
  try {
    const tab = [...win.document.querySelectorAll("button")].find((el) => el.textContent?.includes("استهلاك خامات العملاء (الأمانات)")) as HTMLButtonElement;
    assert.ok(tab, "تبويب استهلاك العملاء غير ظاهر");
    await act(async () => tab.click());
    assert.match(win.document.body.textContent!, /المصنع: 100 كجم \| أمانة العميل: 30 كجم/);
    const button = win.document.querySelector('button[title="تفاصيل الباتشات والملكية"]') as HTMLButtonElement;
    assert.ok(button);
    await act(async () => button.click());
    assert.match(win.document.body.textContent!, /P-1/);
    assert.match(win.document.body.textContent!, /C-1/);
    const filter = [...win.document.querySelectorAll("label")].find((el) => el.textContent?.startsWith("الملكية"))!.querySelector("select")!;
    await act(async () => { filter.value = "CUSTOMER"; filter.dispatchEvent(new win.Event("change", {bubbles:true})); });
    assert.doesNotMatch(win.document.body.textContent!, /P-1/);
    assert.match(win.document.body.textContent!, /C-1/);
    assert.match(win.document.body.textContent!, /إجمالي الكمية المعروضة: 30 كجم/);
  } finally { await act(async () => root.unmount()); }
});

test("accountant dashboard has one clear financial path and no SCADA or duplicate party search", async () => {
  const root = createRoot(win.document.querySelector("main")!),
    routes: Array<[string, string?]> = [],
    requests: string[] = [];
  const permissions = new Set([
    "party.view", "sales.manage", "purchase.view", "report.financial", "expense.view",
    "workorder.view", "scada.view", "alarm.view",
  ]);
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), win.location.href);
    requests.push(url.pathname);
    if (["/api/sales-invoices", "/api/purchase-orders"].includes(url.pathname)) return ok([]);
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  await act(async () => root.render(
    <TodayView
      notify={() => {}}
      hasPerm={(code) => permissions.has(code)}
      plcState={{ data_quality: "LIVE", active_alarms: [{ id: 1 }] } as any}
      roleCode="accountant"
      groupTitle="حسابات"
      goto={(key, sub) => routes.push([key, sub])}
      openStatement={() => {}}
    />,
  ));
  try {
    const text = win.document.body.textContent!;
    assert.match(text, /مسار العمل المحاسبي/);
    for (const label of ["العملاء والموردون", "فواتير البيع والتحصيل", "المشتريات", "التقارير والإقفال", "الخزينة والبنك", "المصروفات والرواتب"])
      assert.ok([...win.document.querySelectorAll("button")].some((button) => button.textContent?.includes(label)), `المهمة غير ظاهرة: ${label}`);
    assert.doesNotMatch(text, /الشغل على الخط الآن|إنذارات قائمة|ابحث عن عميل أو مورد|كشف حركة خامة|أمانات العملاء/);
    assert.ok(!requests.includes("/api/work-orders-active"), "يجب ألا تُحمّل بيانات تشغيل الخط للمحاسب");
    assert.ok(!requests.includes("/api/parties/customers"), "دليل الأطراف أصبح وجهة واحدة ولا يحتاج تحميل نسخة مصغرة في لوحة اليوم");
    const partyAction = [...win.document.querySelectorAll("button")].find((button) => button.textContent?.includes("العملاء والموردون")) as HTMLButtonElement;
    await act(async () => partyAction.click());
    assert.deepEqual(routes.at(-1), ["S7", "directory"]);
  } finally {
    await act(async () => root.unmount());
  }
});

test("operator, warehouse and manager get role-specific starter tasks", async () => {
  const root = createRoot(win.document.querySelector("main")!);
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), win.location.href);
    if (url.pathname === "/api/work-orders-active") return ok({ active: false, work_order: null });
    if (url.pathname === "/api/purchase-orders") return ok([]);
    throw new Error(`Unexpected request ${url.pathname}`);
  };
  const roles = [
    {
      roleCode: "operator",
      groupTitle: "تشغيل",
      permissions: ["scada.view", "batch.view", "workorder.view", "recipe.view", "inventory.view", "report.production", "alarm.view"],
      actions: ["حالة الخط", "أوامر التشغيل", "سجل الباتشات", "التركيبات المعتمدة", "احتياج المواد", "الكفاءة والتوقفات"],
      route: ["F2", "workorders"],
      firstAction: "أوامر التشغيل",
    },
    {
      roleCode: "warehouse",
      groupTitle: "مخازن",
      permissions: ["inventory.view", "inventory.manage", "customer.manage", "party.view", "toll.view", "toll.manage", "report.view", "report.inventory", "spare.parts", "purchase.view", "purchase.manage"],
      actions: ["رصيد الخامات والجرد", "المشتريات والاستلام", "تسليم المنتج النهائي", "العملاء والموردون", "قطع الغيار"],
      route: ["F7", undefined],
      firstAction: "المشتريات والاستلام",
    },
    {
      roleCode: "manager",
      groupTitle: "إدارة المصنع",
      permissions: ["scada.view", "batch.view", "alarm.view", "workorder.view", "inventory.view", "purchase.view", "party.view", "report.financial"],
      actions: ["أوامر التشغيل", "الإنذارات", "الخامات والجرد", "المشتريات", "العملاء والموردون", "التقارير المالية"],
      route: ["F2", "workorders"],
      firstAction: "أوامر التشغيل",
    },
  ];
  try {
    for (const role of roles) {
      const routes: Array<[string, string?]> = [],
        permissions = new Set(role.permissions);
      await act(async () => root.render(
        <TodayView
          notify={() => {}}
          hasPerm={(code) => permissions.has(code)}
          plcState={{ data_quality: "LIVE", active_alarms: [] } as any}
          roleCode={role.roleCode}
          groupTitle={role.groupTitle}
          goto={(key, sub) => routes.push([key, sub])}
          openStatement={() => {}}
        />,
      ));
      const text = win.document.body.textContent!;
      for (const label of role.actions)
        assert.ok([...win.document.querySelectorAll("button")].some((button) => button.textContent?.includes(label)), `${role.roleCode}: المهمة غير ظاهرة ${label}`);
      assert.doesNotMatch(text, /ابحث عن عميل أو مورد|كشف حركة خامة/);
      const first = [...win.document.querySelectorAll("button")].find((button) => button.textContent?.includes(role.firstAction)) as HTMLButtonElement;
      await act(async () => first.click());
      assert.deepEqual(routes.at(-1), role.route);
      await act(async () => root.render(null));
    }
  } finally {
    await act(async () => root.unmount());
  }
});
