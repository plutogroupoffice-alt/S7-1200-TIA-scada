import React, { useEffect, useState } from "react";
import { Printer, XCircle } from "lucide-react";
import { apiGet, apiPost } from "../../api";
import { fmtNum } from "../../format";
import { showInAppDocument } from "../../inAppDocs";
import { Workbench } from "../workbench/Workbench";

export function DeliveriesHubView({
  hasPerm,
  notify,
}: {
  hasPerm: (p: string) => boolean;
  notify: (msg: string, kind?: "success" | "error") => void;
}) {
  const [customers, setCustomers] = useState<{ id: number; name: string }[]>([]),
    [stock, setStock] = useState<
      {
        id: number;
        recipe_id: number;
        recipe_name: string;
        warehouse_location: string;
        available_qty_kg: number;
      }[]
    >([]);
  const [lots, setLots] = useState<
    { work_order_id: number; work_order_number: string; customer_id: number; recipe_id: number }[]
  >([]);
  const [refresh, setRefresh] = useState(0),
    [error, setError] = useState("");
  const write = hasPerm("inventory.manage");
  useEffect(() => {
    let active = true;
    Promise.all([
      apiGet<typeof customers>("/api/customers"),
      write ? apiGet<typeof stock>("/api/inventory/finished-stock") : [],
      write ? apiGet<typeof lots>("/api/inventory/finished-lots") : [],
    ])
      .then(([c, s, l]) => {
        if (active) {
          setCustomers(c);
          setStock(s);
          setLots(l);
          setError("");
        }
      })
      .catch((e) => active && setError(e.message));
    return () => {
      active = false;
    };
  }, [write, refresh]);
  const cs = customers.map((c) => ({ value: String(c.id), label: c.name }));
  return (
    <>
      {error && <p role="alert">{error}</p>}
      <Workbench
        title="أذون تسليم المنتج النهائي"
        endpoint="/api/inventory/deliveries"
        pageSize={500}
        canWrite={write}
        columns={[
          { key: "delivery_number", label: "رقم الإذن" },
          { key: "delivery_date", label: "التاريخ" },
          { key: "customer_name", label: "العميل" },
          { key: "work_order_number", label: "أمر التشغيل" },
          { key: "total_delivered_kg", label: "المسلّم (كجم)", numeric: true },
          { key: "remaining_order_kg", label: "متبقي الأمر (كجم)", numeric: true },
          { key: "vehicle_number", label: "السيارة" },
          { key: "status", label: "الحالة" },
        ]}
        filters={[
          { key: "customer", label: "العميل", kind: "select", options: cs },
          { key: "q", label: "رقم الإذن / الأمر / السيارة", kind: "text" },
          { key: "from", label: "من", kind: "date" },
          { key: "to", label: "إلى", kind: "date" },
          { key: "active", label: "السارية فقط", kind: "checkbox" },
        ]}
        clientFilter={(r, v) =>
          (!v.customer || String(r.customer_id) === v.customer) &&
          (!v.q ||
            `${r.delivery_number} ${r.work_order_number} ${r.vehicle_number}`
              .toLowerCase()
              .includes(v.q.toLowerCase())) &&
          (!v.from || r.delivery_date.slice(0, 10) >= v.from) &&
          (!v.to || r.delivery_date.slice(0, 10) <= v.to) &&
          (v.active !== "true" || r.status !== "CANCELLED")
        }
        fields={[
          { key: "customer_id", label: "العميل", kind: "select", required: true, options: cs },
          {
            key: "stock",
            label: "المنتج والمخزن",
            kind: "select",
            span: 2,
            required: true,
            options: stock.map((s) => ({
              value: String(s.id),
              label: `${s.recipe_name} · ${s.warehouse_location} · ${fmtNum(s.available_qty_kg, 3)} كجم`,
            })),
          },
          {
            key: "work_order_id",
            label: "أمر التشغيل (اختياري)",
            kind: "select",
            choices: (v) =>
              Array.from(
                new Map(
                  lots
                    .filter(
                      (l) =>
                        l.work_order_id &&
                        (!l.customer_id || String(l.customer_id) === v.customer_id) &&
                        l.recipe_id === stock.find((s) => String(s.id) === v.stock)?.recipe_id,
                    )
                    .map((l) => [
                      l.work_order_id,
                      { value: String(l.work_order_id), label: l.work_order_number },
                    ]),
                ).values(),
              ),
          },
          { key: "qty", label: "الكمية المسلّمة (كجم)", kind: "number", required: true },
          { key: "vehicle_number", label: "السيارة", kind: "text" },
          { key: "driver_name", label: "السائق", kind: "text" },
          { key: "notes", label: "ملاحظات", kind: "text" },
        ]}
        createEndpoint="/api/inventory/deliveries"
        createLabel="إذن تسليم جديد"
        toPayload={(v) => {
          const s = stock.find((s) => String(s.id) === v.stock)!;
          return {
            recipe_id: s.recipe_id,
            warehouse_location: s.warehouse_location,
            customer_id: Number(v.customer_id),
            work_order_id: Number(v.work_order_id) || null,
            delivered_qty_kg: Number(v.qty),
            vehicle_number: v.vehicle_number,
            driver_name: v.driver_name,
            notes: v.notes,
          };
        }}
        afterSave={() => setRefresh((n) => n + 1)}
        rowActions={[
          {
            key: "print",
            label: "طباعة إذن التسليم",
            icon: Printer,
            onClick: (r) =>
              showInAppDocument({ title: r.delivery_number, url: `/api/documents/delivery-note/${r.id}` }),
          },
          {
            key: "cancel",
            label: "إلغاء الإذن وإعادة الرصيد",
            icon: XCircle,
            visible: (r) => write && r.status !== "CANCELLED",
            onClick: async (r, a) => {
              const reason = window.prompt(`سبب إلغاء ${r.delivery_number}`)?.trim();
              if (!reason) return;
              try {
                await apiPost(`/api/inventory/deliveries/${r.id}/cancel`, { reason });
                await a.reload();
                setRefresh((n) => n + 1);
                notify("أُلغي الإذن وعُكس أثره", "success");
              } catch (e: any) {
                notify(e.message, "error");
              }
            },
          },
        ]}
      />
    </>
  );
}
