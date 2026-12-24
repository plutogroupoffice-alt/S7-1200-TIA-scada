import React, { useEffect, useRef, useState } from "react";
import { Download, ExternalLink, FileText, Printer, X } from "lucide-react";
import { getAuthToken } from "./api";

/**
 * In-app document viewer.
 *
 * Industrial control-room PCs must never spawn an external browser window (it steals kiosk
 * focus and is blocked in App-Mode). Every report / weight ticket is therefore fetched as a
 * blob and rendered inside this modal with print & download actions.
 */

export interface InAppDocumentRequest {
  title: string;
  /** API URL (the auth token is appended by the caller). Omitted when `html` is provided. */
  url?: string;
  /** Suggested file name for the download button. */
  filename?: string;
  /** Optional short description shown under the title. */
  subtitle?: string;
  /** HTML ready to render (no server round-trip) — for sheets composed from live API data. */
  html?: string;
}

let listener: ((req: InAppDocumentRequest) => void) | null = null;

export const showInAppDocument = (req: InAppDocumentRequest) => {
  if (listener) listener(req);
};

/**
 * Fetch a protected file (attachment / image / PDF) with the session header and open the
 * resulting **blob** in a new tab. Keeps the token out of the address bar, history and logs.
 */
export const openProtectedFile = async (url: string): Promise<void> => {
  const token = getAuthToken();
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: token ? { "X-Pluto-Token": token } : undefined,
  });
  if (!res.ok) {
    let msg = `تعذر فتح الملف (رمز الخطأ ${res.status})`;
    try {
      const j = await res.json();
      if (j?.detail) msg = String(j.detail);
    } catch {
      /* non-JSON */
    }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  const win = window.open(objectUrl, "_blank");
  if (win) win.focus();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
};


export const InAppDocumentHost: React.FC = () => {
  const [req, setReq] = useState<InAppDocumentRequest | null>(null);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [contentType, setContentType] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const frameRef = useRef<HTMLIFrameElement | null>(null);

  useEffect(() => {
    listener = (r) => {
      setReq(r);
      setError(null);
      setLoading(true);
      setBlobUrl(null);
    };
    return () => {
      listener = null;
    };
  }, []);

  useEffect(() => {
    if (!req) return;
    let cancelled = false;
    let created: string | null = null;

    (async () => {
      try {
        // The viewer fetches the sheet itself, so it must authenticate the request:
        // the session token travels with the call (header first, URL fallback) — otherwise
        // every printed sheet answers 401 «يلزم تسجيل الدخول أولاً».
        if (req.html) {
          const blob = new Blob([req.html], { type: "text/html;charset=utf-8" });
          created = URL.createObjectURL(blob);
          setContentType("text/html");
          setBlobUrl(created);
          setLoading(false);
          return;
        }
        const token = getAuthToken();
        const res = await fetch(req.url as string, {
          credentials: "same-origin",
          headers: token ? { "X-Pluto-Token": token } : undefined,
        });
        if (!res.ok) {
          let msg = `تعذر توليد المستند (رمز الخطأ ${res.status})`;
          try {
            const j = await res.json();
            if (j?.detail) msg = String(j.detail);
          } catch {
            /* non-JSON error body */
          }
          throw new Error(msg);
        }
        const blob = await res.blob();
        if (cancelled) return;
        created = URL.createObjectURL(blob);
        setContentType(blob.type || "");
        setBlobUrl(created);
      } catch (e: any) {
        if (!cancelled) setError(e?.message || "تعذر تحميل المستند");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [req]);

  if (!req) return null;

  const isHtml = contentType.includes("html") || req.filename?.endsWith(".html");
  const isPdf = contentType.includes("pdf") || req.filename?.endsWith(".pdf");
  const canEmbed = isHtml || isPdf;

  const doPrint = () => {
    if (isHtml && frameRef.current?.contentWindow) {
      frameRef.current.contentWindow.focus();
      frameRef.current.contentWindow.print();
      return;
    }
    if (isPdf && blobUrl) {
      // PDF: print via a hidden same-origin frame
      const f = document.createElement("iframe");
      f.style.position = "fixed";
      f.style.width = "1px";
      f.style.height = "1px";
      f.style.opacity = "0";
      f.src = blobUrl;
      f.onload = () => {
        try {
          f.contentWindow?.focus();
          f.contentWindow?.print();
        } catch {
          /* browser refused — the user can still download */
        }
        window.setTimeout(() => f.remove(), 60000);
      };
      document.body.appendChild(f);
    }
  };

  const close = () => {
    setReq(null);
    setBlobUrl(null);
    setError(null);
  };

  return (
    <div className="fixed inset-0 z-[70] bg-black/80 flex items-center justify-center p-3" dir="rtl">
      <div className="w-full h-full max-w-6xl flex flex-col rounded-lg overflow-hidden border border-[#2C445E] bg-[#0B131D] shadow-2xl">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-[#1E3146] bg-[#111D2B]">
          <div className="flex items-center gap-2 min-w-0">
            <FileText className="w-4 h-4 text-amber-400 shrink-0" />
            <div className="min-w-0">
              <div className="text-xs font-extrabold text-slate-100 truncate">{req.title}</div>
              {req.subtitle && <div className="text-[10.5px] text-slate-400 truncate">{req.subtitle}</div>}
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button onClick={doPrint} disabled={!blobUrl} className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-[11px]">
              <Printer className="w-3.5 h-3.5" /> طباعة
            </button>
            {blobUrl && (
              <a
                href={blobUrl}
                download={req.filename || "document"}
                className="hmi-btn hmi-btn-amber py-1 px-2.5 text-[11px]"
              >
                <Download className="w-3.5 h-3.5" /> تنزيل
              </a>
            )}
            <button onClick={close} className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-[11px]">
              <X className="w-3.5 h-3.5" /> إغلاق
            </button>
          </div>
        </div>

        <div className="flex-1 min-h-0 bg-white">
          {loading && (
            <div className="h-full flex items-center justify-center text-xs text-slate-500">
              جاري توليد المستند من بيانات المصنع الفعلية...
            </div>
          )}
          {error && !loading && (
            <div className="h-full flex flex-col items-center justify-center gap-2 p-6 text-center">
              <div className="text-sm font-bold text-red-600">{error}</div>
              <div className="text-[11px] text-slate-500">
                لم يُفتح أي نافذة خارجية — يمكنك إغلاق هذه النافذة والمحاولة بعد ضبط صلاحيات التقرير.
              </div>
            </div>
          )}
          {blobUrl && !loading && !error && (
            canEmbed ? (
              <iframe ref={frameRef} src={blobUrl} title={req.title} className="w-full h-full border-0" />
            ) : (
              <div className="h-full flex flex-col items-center justify-center gap-3 p-6 text-center">
                <FileText className="w-10 h-10 text-emerald-600" />
                <div className="text-sm font-bold text-slate-800">تم توليد المستند بنجاح</div>
                <div className="text-[11.5px] text-slate-500">
                  صيغة الملف ({contentType || "ملف"}) لا تُعرض داخل الشاشة — استخدم زر «تنزيل» لحفظه على الجهاز.
                </div>
                <a
                  href={blobUrl}
                  download={req.filename || "document"}
                  className="inline-flex items-center gap-2 px-4 py-2 rounded bg-emerald-600 text-white text-xs font-bold"
                >
                  <ExternalLink className="w-4 h-4" /> تنزيل الملف الآن
                </a>
              </div>
            )
          )}
        </div>
      </div>
    </div>
  );
};
