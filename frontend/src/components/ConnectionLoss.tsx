import {AlertTriangle} from "lucide-react";

export function ConnectionLoss({address,onNavigatePlcSetup,noReading=false}:{address:string;onNavigatePlcSetup?:()=>void;noReading?:boolean}) {
  return (
        <div dir="rtl" className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded border border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs font-bold">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>
              {noReading?"لا توجد قراءة من وحدة التحكم على":"وحدة التحكم غير متصلة على"}{" "}
              <code className="font-mono px-1.5 py-0.5 rounded bg-black/20">
                {address}
              </code>{" "}
              {noReading?"— حالة المخارج غير معروفة. لا تفترض توقف الخط من الشاشة.":"— مفاتيح التشغيل مقفلة والقراءات معروضة «---» لحين استقرار الاتصال الشبكي."}
            </span>
          </div>
          {onNavigatePlcSetup && (
            <button onClick={onNavigatePlcSetup} className="hmi-btn hmi-btn-amber py-1 px-3">
              إعدادات الاتصال (F6)
            </button>
          )}
        </div>
  );
}
