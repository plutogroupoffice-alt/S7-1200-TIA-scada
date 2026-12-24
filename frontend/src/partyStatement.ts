import { getAuthToken } from "./api";

/** Quick print and the configurable print drawer use exactly the same report. */
export async function statementHtml(kind: "customer" | "supplier", id: number, spec: object = {}) {
  const token = getAuthToken();
  const r = await fetch(`/api/parties/${kind}s/${id}/statement`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(token ? { "X-Pluto-Token": token } : {}) },
    body: JSON.stringify(spec),
  });
  if (!r.ok) throw new Error(`تعذّر توليد كشف الحساب (${r.status})`);
  return r.text();
}
