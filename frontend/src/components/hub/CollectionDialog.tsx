import React, { useState } from "react";
import { apiPost } from "../../api";
import { showInAppDocument } from "../../inAppDocs";
import { fmtMoney } from "../../format";

export interface PaymentTarget {
  id: number;
  doc_type: string;
  number: string;
  customer_id: number;
  customer_name: string;
  remaining: number;
}
/** Same collection form on an invoice or on the toll customer's account (oldest open invoice first). */
export function CollectionDialog({
  invoice,
  customers,
  close,
  saved,
}: {
  invoice: PaymentTarget | null;
  customers: { id: number; name: string }[];
  close: () => void;
  saved: () => void;
}) {
  const [customer, select] = useState(invoice ? String(invoice.customer_id) : ""),
    [amount, setAmount] = useState(invoice ? String(invoice.remaining) : ""),
    [method, setMethod] = useState("CASH");
  const [reference, setRef] = useState(""),
    [note, setNote] = useState(""),
    [day, setDay] = useState(""),
    [file, setFile] = useState<File | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const sales = invoice?.doc_type === "SALES";
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (invoice && Number(amount) > invoice.remaining + 0.001)
        throw new Error("المبلغ أكبر من متبقي الفاتورة");
      let attachment: string | undefined;
      if (!sales && file) {
        if (file.size > 6 * 1024 * 1024) throw new Error("الحد الأقصى للإشعار 6 ميجابايت");
        attachment = await new Promise<string>((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(String(r.result));
          r.onerror = () => reject(new Error("تعذرت قراءة الإشعار"));
          r.readAsDataURL(file);
        });
      }
      const r = await apiPost(
        sales
          ? `/api/sales-invoices/${invoice.id}/payments`
          : `/api/toll/customers/${Number(customer)}/collections`,
        {
          amount: Number(amount),
          method,
          reference,
          notes: note,
          note,
          invoice_id: invoice?.id,
          collected_at: day || undefined,
          attachment,
          attachment_name: file?.name,
        },
      );
      saved();
      showInAppDocument({
        title: r.collection_number || "سند تحصيل",
        url: sales
          ? `/api/documents/sales-payment/${r.payment_id}`
          : `/api/documents/toll-collection/${r.id}`,
      });
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="fixed inset-0 z-[80] bg-black/70 flex items-center justify-center p-3" dir="rtl">
      <form onSubmit={submit} className="scada-panel max-w-md w-full p-4 space-y-2 text-xs">
        <strong>{invoice ? `تحصيل ${invoice.number}` : "تحصيل على حساب عميل تصنيع"}</strong>
        <fieldset disabled={busy} className="grid grid-cols-2 gap-2">
          {invoice ? (
            <p className="col-span-2">
              {invoice.customer_name} · المتبقي {fmtMoney(invoice.remaining)}
            </p>
          ) : (
            <label className="col-span-2">
              العميل
              <select
                required
                className="field-input"
                value={customer}
                onChange={(e) => select(e.target.value)}
              >
                <option value="">اختر العميل</option>
                {customers.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            المبلغ
            <input
              className="field-input"
              required
              type="number"
              min="0.01"
              step="0.01"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
          </label>
          <label>
            الطريقة
            <select className="field-input" value={method} onChange={(e) => setMethod(e.target.value)}>
              <option value="CASH">نقدي</option>
              <option value="BANK">بنك</option>
              <option value="CHEQUE">شيك</option>
            </select>
          </label>
          <label>
            مرجع العملية
            <input className="field-input" value={reference} onChange={(e) => setRef(e.target.value)} />
          </label>
          <label>
            ملاحظة
            <input className="field-input" value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          {!sales && (
            <>
              <label>
                تاريخ التحصيل
                <input
                  className="field-input"
                  type="date"
                  value={day}
                  onChange={(e) => setDay(e.target.value)}
                />
              </label>
              <label>
                صورة الإشعار / PDF
                <input
                  type="file"
                  accept="image/png,image/jpeg,application/pdf"
                  onChange={(e) => setFile(e.target.files?.[0] || null)}
                />
              </label>
            </>
          )}
        </fieldset>
        {error && (
          <p role="alert" className="text-rose-300">
            {error}
          </p>
        )}
        <div className="flex gap-2">
          <button disabled={busy} className="hmi-btn hmi-btn-start">
            تسجيل التحصيل وطباعة السند
          </button>
          <button type="button" disabled={busy} onClick={close} className="hmi-btn hmi-btn-neutral">
            تراجع
          </button>
        </div>
      </form>
    </div>
  );
}
