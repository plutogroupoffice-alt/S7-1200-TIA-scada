import {useEffect,useRef,useState,type FormEvent} from 'react';
import {apiGet,apiPost} from '../api';

export interface ProcessSettings{
  dump_open_ms:number;
  dump_close_ms:number;
  dump_cycles:number;
  updated_by?:string|null;
  updated_at?:string|null;
}

/**
 * Mixer dump timings (PRC1): how long GT15 stays open/closed between dump
 * cycles and how many cycles empty one mixed batch into SRW_6. Entered by the
 * operator in seconds; saved rows are the source of truth in the SCADA
 * database and are streamed to the PLC (DB3 PRC1) on save and before every
 * automatic dosing start.
 */
export function ProcessSettingsDialog({allowed,onClose}:{allowed:boolean;onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const mounted=useRef(false);
  const [openS,setOpenS]=useState('');
  const [closeS,setCloseS]=useState('');
  const [cycles,setCycles]=useState('');
  const [pending,setPending]=useState(false);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState('');
  const [status,setStatus]=useState<{applied:boolean;error?:string|null}|undefined>();

  useEffect(()=>{
    const node=dialog.current;
    if(node && !node.open){
      if(typeof node.showModal==='function')node.showModal();
      else node.open=true;
    }
    mounted.current=true;
    return ()=>{mounted.current=false;if(node?.open && typeof node.close==='function')node.close()};
  },[]);

  useEffect(()=>{
    const controller=new AbortController();
    setLoading(true);
    apiGet<{settings:ProcessSettings}>('/api/plc/s7/process-settings').then(result=>{
      if(controller.signal.aborted)return;
      setOpenS(String(result.settings.dump_open_ms/1000));
      setCloseS(String(result.settings.dump_close_ms/1000));
      setCycles(String(result.settings.dump_cycles));
      setLoading(false);
    }).catch(e=>{
      if(controller.signal.aborted)return;
      setError(e instanceof Error?e.message:String(e));
      setLoading(false);
    });
    return ()=>controller.abort();
  },[]);

  const secondsToMs=(text:string):number|undefined=>{
    const value=Number(text.trim());
    if(!Number.isFinite(value))return undefined;
    const ms=Math.round(value*1000);
    return ms>=1000 && ms<=3_600_000?ms:undefined;
  };

  const submit=async(event:FormEvent)=>{
    event.preventDefault();
    const dump_open_ms=secondsToMs(openS);
    const dump_close_ms=secondsToMs(closeS);
    const dump_cycles=Number(cycles.trim());
    if(dump_open_ms===undefined || dump_close_ms===undefined
      || !Number.isInteger(dump_cycles) || dump_cycles<1 || dump_cycles>20){
      setError('أدخل أزمنة فتح/غلق بالثواني أكبر من صفر وعدد دورات صحيحًا بين ١ و٢٠');
      return;
    }
    setPending(true);setError('');setStatus(undefined);
    try{
      const result=await apiPost<{ok:boolean;applied:boolean;error?:string|null;settings:ProcessSettings}>(
        '/api/plc/s7/process-settings',{dump_open_ms,dump_close_ms,dump_cycles});
      if(!mounted.current)return;
      setOpenS(String(result.settings.dump_open_ms/1000));
      setCloseS(String(result.settings.dump_close_ms/1000));
      setCycles(String(result.settings.dump_cycles));
      setStatus({applied:result.applied,error:result.error});
    }catch(e){
      if(mounted.current)setError(e instanceof Error?e.message:String(e));
    }finally{
      if(mounted.current)setPending(false);
    }
  };

  const cellClass='w-full rounded border border-slate-700 bg-slate-950 p-1.5 text-center';

  return <dialog ref={dialog} dir="rtl" aria-labelledby="process-settings-title"
    onCancel={e=>{e.preventDefault();if(!pending)onClose()}}
    className="w-[min(97vw,560px)] max-h-[90vh] overflow-auto rounded-2xl border border-sky-900 bg-[#091624] p-5 text-slate-100 shadow-2xl backdrop:bg-black/75">
    <header className="mb-3 flex items-start justify-between gap-3">
      <div>
        <h2 id="process-settings-title" className="font-bold">أزمنة تفريغ الخلاط ١ (GT15)</h2>
        <p className="mt-1 text-xs text-slate-300">
          مدة فتح بوابة تفريغ الخلاط ومدة غلقها بين الدورات وعدد دورات التفريغ لكل باتشة.
          تُحفظ القيم في قاعدة بيانات الـSCADA وتُبثّ للـPLC — وتبقى بعد انقطاع التيار
        </p>
      </div>
      <button type="button" onClick={onClose} disabled={pending} className="hmi-btn hmi-btn-neutral hmi-btn-sm">إغلاق</button>
    </header>
    {loading && <p className="text-sm text-slate-300">جارٍ قراءة الإعدادات المحفوظة…</p>}
    {error && <p role="alert" className="mb-3 text-xs text-rose-300">{error}</p>}
    {status?.applied && <p role="status" className="mb-3 text-xs text-emerald-300">تم الحفظ في قاعدة البيانات وبثّ الإعدادات للـPLC بنجاح.</p>}
    {status && !status.applied && <p role="status" className="mb-3 text-xs text-amber-300">تم الحفظ في قاعدة البيانات — {status.error ?? 'لم تُبثّ للـPLC بعد'}.</p>}
    <form onSubmit={submit} className="space-y-3">
      <fieldset disabled={!allowed || pending || loading} className="space-y-3">
        <label className="block">
          <span className="mb-1 block text-xs font-bold text-slate-300">مدة فتح البوابة (ثوانٍ)</span>
          <input aria-label="مدة فتح بوابة التفريغ بالثواني" dir="ltr" inputMode="decimal" className={cellClass} value={openS} onChange={e=>setOpenS(e.target.value)}/>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-bold text-slate-300">مدة غلق البوابة بين الدورات (ثوانٍ)</span>
          <input aria-label="مدة غلق بوابة التفريغ بالثواني" dir="ltr" inputMode="decimal" className={cellClass} value={closeS} onChange={e=>setCloseS(e.target.value)}/>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs font-bold text-slate-300">عدد دورات التفريغ لكل باتشة</span>
          <input aria-label="عدد دورات التفريغ لكل باتشة" dir="ltr" inputMode="numeric" className={cellClass} value={cycles} onChange={e=>setCycles(e.target.value)}/>
        </label>
      </fieldset>
      {!allowed && <p className="text-xs text-amber-200">للقراءة فقط · لا توجد صلاحية تحكم لحفظ الإعدادات.</p>}
      <button type="submit" disabled={!allowed || pending || loading} className="hmi-btn hmi-btn-start w-full">
        {pending?'جارٍ الحفظ والبث للـPLC…':'حفظ الإعدادات وبثّها للـPLC'}
      </button>
    </form>
  </dialog>;
}
