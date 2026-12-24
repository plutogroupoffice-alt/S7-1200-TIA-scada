import React, { useEffect, useState } from "react";
import { FileSearch, ArrowRight, Truck } from "lucide-react";
import { numLocale } from "../../format";
import { apiGet } from "../../api";
import { ColumnDef, FieldDef, FilterDef, Workbench } from "../workbench/Workbench";

/**
 * «المنتج النهائي» (2.10.0) — **جدول واحد** لكل الدفعات المنتَجة، و**فورم واحد** لتعديل
 * بيان الدفعة (موقع المخزن · حالة التسليم)، وفلاتر احترافية من نوع الخامة/التركيبة/أمر
 * التشغيل/العميل/الفترة/حالة البيع.
 *
 * قرار مقصود: **لا يوجد زر إضافة** — الدفعة تُنشأ من الإنتاج وحده. لو أضفنا إدخالاً يدوياً
 * لصار للكيلوجرام الواحد مصدران ورقمان، وهو أصل الخطأ الذي نشكو منه. الفورم الوحيد هنا
 * يُعدّل بيان الدفعة القائمة فقط (PATCH)، وكل تعديل يمر على سجل التدقيق.
 */

const fmt = (v: unknown) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const SALES_STATUS_AR: Record<string, string> = {
  IN_STOCK: "في المخزن",
  PARTIAL: "مُباع جزئياً",
  INVOICED: "مُفوتر بالكامل",
  RETURNED: "مرتجع",
};

const DELIVERY_AR: Record<string, string> = {
  IN_STOCK: "في المخزن",
  PENDING: "بانتظار التسليم",
  PARTIAL: "تسليم جزئي",
  DELIVERED: "مُسلَّم",
};

interface Lot {
  id: number;
  row_key: string;
  owner: string;
  order_key: string | null;
  recipe_key: string | null;
  qty_remaining_kg?: number;
  product_code: string;
  batch_number: string | null;
  work_order_id: number | null;
  work_order_number: string | null;
  recipe_id: number | null;
  recipe_name: string;
  customer_id: number | null;
  customer_name: string | null;
  production_date: string;
  quantity_kg: number;
  sold_kg: number;
  available_for_sale_kg: number;
  warehouse_location: string;
  delivery_status: string;
  sales_status: string;
  // تقييم الدفعة — تظهر فقط للأدوار المخوّلة بأرقام التكلفة
  unit_cost_per_kg?: number | null;
  cost_total?: number | null;
  book_value_remaining?: number | null;
}

interface ValuationLot {
  finished_product_id: number;
  remaining_kg: number;
  book_unit_cost: number;
  book_value: number;
  market_unit_cost: number | null;
  market_value: number | null;
  variance: number | null;
  variance_pct: number | null;
}

export const ProductsHubView: React.FC<{
  hasPerm?: (c: string) => boolean;
  notify?: (m: string, k?: any) => void;
}> = ({ hasPerm }) => {
  const [lots, setLots] = useState<Lot[]>([]),
    [detail, setDetail] = useState<Lot | null>(null),
    [valuation, setValuation] = useState<Record<number, ValuationLot>>({});
  // أرقام التكلفة/القيمة تظهر فقط لمن يملك صلاحية مالية — أمين المخزن يرى الكميات فقط
  const canCost = ["report.financial", "recipe.cost", "sales.manage"].some((p) => hasPerm?.(p));
  useEffect(() => {
    if (!canCost) return;
    apiGet<{ lots: ValuationLot[] }>("/api/inventory/finished-valuation")
      .then((res) => {
        const map: Record<number, ValuationLot> = {};
        (res?.lots || []).forEach((l) => (map[l.finished_product_id] = l));
        setValuation(map);
      })
      .catch(() => {});
  }, [canCost]);
  const options = (key: keyof Lot, label: keyof Lot) =>
    Array.from(
      new Map(
        lots
          .filter((l) => l[key] != null)
          .map((l) => [String(l[key]), { value: String(l[key]), label: String(l[label] || l[key]) }]),
      ).values(),
    );
  const canDeliver = ["inventory.manage", "toll.manage", "toll.execute"].some((p) => hasPerm?.(p));
  const filters: FilterDef[] = [
    { key: "q", label: "بحث (كود / موقع / باتشة)", kind: "text" },
    {
      key: "owner",
      label: "الملكية",
      kind: "select",
      options: [
        { value: "PLANT", label: "المصنع" },
        { value: "CUSTOMER", label: "أمانة العميل" },
      ],
    },
    { key: "recipe_key", label: "التركيبة", kind: "select", options: options("recipe_key", "recipe_name") },
    {
      key: "order_key",
      label: "أمر التشغيل",
      kind: "select",
      options: options("order_key", "work_order_number"),
    },
    { key: "customer_id", label: "العميل", kind: "select", options: options("customer_id", "customer_name") },
    { key: "date_from", label: "من تاريخ", kind: "date", primary: true },
    { key: "date_to", label: "إلى تاريخ", kind: "date", primary: true },
    {
      key: "sales_status",
      label: "حالة البيع",
      kind: "select",
      options: Object.entries(SALES_STATUS_AR).map(([value, label]) => ({ value, label })),
    },
    {
      key: "delivery_status",
      label: "حالة التسليم",
      kind: "select",
      options: Object.entries(DELIVERY_AR).map(([value, label]) => ({ value, label })),
    },
    { key: "only_available", label: "متاح للبيع فقط", kind: "checkbox" },
  ];
  const columns: ColumnDef<Lot>[] = [
    { key: "owner_ar", label: "الملكية" },
    {
      key: "product_code",
      label: "كود المنتج",
      mono: true,
      render: (r) => <span className="text-amber-400">{r.product_code}</span>,
    },
    { key: "batch_number", label: "الباتشة", mono: true },
    { key: "recipe_name", label: "التركيبة" },
    { key: "work_order_number", label: "أمر التشغيل", mono: true },
    { key: "customer_name", label: "العميل" },
    { key: "production_date", label: "تاريخ الإنتاج", mono: true },
    { key: "quantity_kg", label: "الكمية", numeric: true, mono: true, render: (r) => fmt(r.quantity_kg) },
    { key: "sold_kg", label: "المُباع", numeric: true, mono: true, render: (r) => fmt(r.sold_kg) },
    {
      key: "available_for_sale_kg",
      label: "المتاح",
      mono: true,
      render: (r) => (
        <span className={r.available_for_sale_kg > 0 ? "text-emerald-300" : "text-slate-500"}>
          {fmt(r.available_for_sale_kg)}
        </span>
      ),
    },
    { key: "qty_remaining_kg", label: "أمانة متبقية (كجم)", numeric: true },
    { key: "warehouse_location", label: "الموقع" },
    {
      key: "sales_status",
      label: "حالة البيع",
      render: (r) => <span className="ui-chip">{SALES_STATUS_AR[r.sales_status] || r.sales_status}</span>,
    },
    {
      key: "delivery_status",
      label: "التسليم",
      render: (r) => (
        <span className="text-[10.5px] text-slate-400">
          {DELIVERY_AR[r.delivery_status] || r.delivery_status || "—"}
        </span>
      ),
    },
  ];
  // القيمة الدفترية = تكلفة الإنتاج المجمّدة على الدفعة (ثابتة تاريخياً)، والسوقية
  // = نفس المتبقي بأسعار خامات اليوم — استرشادية لتحليل الربحية فقط
  if (canCost)
    columns.push(
      {
        key: "book_value_remaining",
        label: "القيمة الدفترية",
        mono: true,
        render: (r) => (r.owner === "PLANT" && r.book_value_remaining != null ? fmt(r.book_value_remaining) : "—"),
      },
      {
        key: "market_value",
        label: "القيمة السوقية",
        mono: true,
        render: (r) => {
          if (r.owner !== "PLANT") return "—";
          const v = valuation[r.id];
          return v?.market_value != null ? (
            <span className="text-sky-300">{fmt(v.market_value)}</span>
          ) : (
            "—"
          );
        },
      },
      {
        key: "valuation_variance",
        label: "الفرق (سوقي−دفترية)",
        mono: true,
        render: (r) => {
          if (r.owner !== "PLANT") return "—";
          const v = valuation[r.id];
          if (v?.variance == null) return "—";
          return (
            <span className={v.variance >= 0 ? "text-emerald-300" : "text-rose-300"}>
              {fmt(v.variance)}
              {v.variance_pct != null ? ` (${v.variance_pct > 0 ? "+" : ""}${v.variance_pct}%)` : ""}
            </span>
          );
        },
      },
    );

  const fields: FieldDef[] = [
    { key: "warehouse_location", label: "موقع المخزن", kind: "text", required: true, span: 2 },
    {
      key: "delivery_status",
      label: "حالة التسليم",
      kind: "select",
      options: Object.entries(DELIVERY_AR).map(([value, label]) => ({ value, label })),
    },
  ];

  const total = (rows: Lot[]) => {
    const qty = rows.reduce((s, r) => s + (Number(r.quantity_kg) || 0), 0);
    const sold = rows.reduce((s, r) => s + (Number(r.sold_kg) || 0), 0);
    const avail = rows.reduce((s, r) => s + (Number(r.available_for_sale_kg) || 0), 0);
    const book = rows.reduce((s, r) => s + (Number(r.book_value_remaining) || 0), 0);
    const market = rows.reduce((s, r) => s + (Number(valuation[r.id]?.market_value) || 0), 0);
    return (
      <>
        <span className="text-slate-400">مجاميع ما تراه:</span>
        <span>
          منتَج <b className="font-mono text-sky-300">{fmt(qty)}</b> كجم
        </span>
        <span>
          مُباع <b className="font-mono text-emerald-300">{fmt(sold)}</b> كجم
        </span>
        <span>
          متاح <b className="font-mono text-amber-300">{fmt(avail)}</b> كجم
        </span>
        {canCost && (
          <>
            <span>
              دفترية <b className="font-mono text-slate-200">{fmt(book)}</b>
            </span>
            <span>
              سوقية <b className="font-mono text-sky-300">{fmt(market)}</b>
            </span>
          </>
        )}
        <span className="text-slate-500">· {rows.length} دفعة</span>
      </>
    );
  };

  if (detail)
    return (
      <Workbench
        key={detail.id}
        title={`حركة الدفعة ${detail.product_code}`}
        endpoint={`/api/inventory/finished-movements?finished_product_id=${detail.id}`}
        pageSize={500}
        tools={
          <button className="hmi-btn hmi-btn-neutral" onClick={() => setDetail(null)}>
            <ArrowRight className="w-3 h-3" /> رجوع للمنتج النهائي
          </button>
        }
        columns={[
          { key: "created_at", label: "التاريخ" },
          { key: "movement_type", label: "نوع الحركة" },
          { key: "movement_number", label: "رقم الحركة" },
          { key: "qty_change_kg", label: "الكمية (كجم)", numeric: true },
          { key: "balance_after_kg", label: "الرصيد بعدها", numeric: true },
          { key: "reason", label: "البيان" },
        ]}
      />
    );

  return (
    <>
      <Workbench<Lot>
        idKey="row_key"
        title="المنتج النهائي"
        subtitle="كل الدفعات في جدول واحد — والفلاتر تختار منها ما تريد"
        endpoint="/api/inventory/product-register"
        columns={columns}
        onLoaded={setLots}
        filters={filters}
        clientFilter={(l, v) =>
          (!v.q ||
            `${l.product_code} ${l.batch_number} ${l.warehouse_location}`
              .toLowerCase()
              .includes(v.q.trim().toLowerCase())) &&
          (
            ["recipe_key", "customer_id", "order_key", "owner", "sales_status", "delivery_status"] as const
          ).every((k) => !v[k] || v[k] === String(l[k])) &&
          (!v.date_from || l.production_date >= v.date_from) &&
          (!v.date_to || l.production_date <= v.date_to) &&
          (v.only_available !== "true" || l.available_for_sale_kg > 0)
        }
        fields={[
          ...fields.map((f) => ({ ...f, visible: (_: Record<string, string>, editing: boolean) => editing })),
          {
            key: "goods_id",
            label: "الأمانة المطلوب تسليمها",
            required: true,
            kind: "select",
            visible: (_, e) => !e,
            options: lots
              .filter((l) => l.owner === "CUSTOMER" && Number(l.qty_remaining_kg) > 0)
              .map((l) => ({
                value: String(l.id),
                label: `${l.customer_name} · ${l.work_order_number} · متبقٍ ${l.qty_remaining_kg} كجم`,
              })),
          },
          {
            key: "qty_kg",
            label: "كمية التسليم (كجم)",
            kind: "number",
            required: true,
            visible: (_, e) => !e,
          },
          { key: "delivered_at", label: "تاريخ التسليم", kind: "date", visible: (_, e) => !e },
          { key: "note", label: "ملاحظات التسليم", kind: "text", visible: (_, e) => !e },
        ]}
        createLabel="تسليم أمانة عميل"
        createEndpoint={
          canDeliver ? (v) => `/api/toll/finished-goods/${Number(v.goods_id)}/deliver` : undefined
        }
        updateEndpoint={(r) => `/api/inventory/finished-lots/${r.id}`}
        updateMethod="PATCH"
        canWrite={canDeliver}
        editable={(r) => r.owner === "PLANT" && !!hasPerm?.("inventory.manage")}
        toPayload={(v, edit) =>
          !edit
            ? { qty_kg: Number(v.qty_kg), delivered_at: v.delivered_at || null, note: v.note || null }
            : {
                warehouse_location: v.warehouse_location || null,
                delivery_status: v.delivery_status || null,
              }
        }
        toForm={(r) => ({ warehouse_location: r.warehouse_location, delivery_status: r.delivery_status })}
        rowActions={[
          {
            key: "deliver",
            icon: Truck,
            label: "تسليم الأمانة",
            visible: (r) => canDeliver && r.owner === "CUSTOMER" && Number(r.qty_remaining_kg) > 0,
            onClick: (r, a) => a.create({ goods_id: String(r.id), qty_kg: String(r.qty_remaining_kg) }),
          },
          {
            key: "detail",
            label: "حركة الدفعة",
            visible: (r) => r.owner === "PLANT",
            icon: FileSearch,
            onClick: (r) => setDetail(r),
          },
        ]}
        totalLine={total}
        emptyHint="لا دفعات منتجة بهذه الفلاتر — جرّب توسيع الفترة"
      />
    </>
  );
};
