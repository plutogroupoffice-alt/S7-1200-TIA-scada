import {useEffect,useRef,useState,type FormEvent} from 'react';
import {apiGet,apiPost} from '../api';

export interface DoseSettingsRow{
  tank:number;
  medium_g:number;
  slow_g:number;
  flight_g:number;
  tolerance_g:number;
  err_low_g:number;
  err_high_g:number;
  corr_max_g:number;
  updated_by?:string|null;
  updated_at?:string|null;
}

export const gramsToKgText=(grams:number)=>String(grams/1000);

/** kg text (up to 3 decimals) -> grams, or undefined when invalid/out of range. */
export function kgToGrams(text:string):number|undefined{
  const parts=/^(\d{0,6})(?:\.(\d{0,3}))?$/.exec(text.trim());
  if(!parts || !(parts[1]||parts[2]))return undefined;
  const grams=Number(parts[1])*1000+Number((parts[2]??'').padEnd(3,'0'));
  return grams<=500_000_000?grams:undefined;
}

/** Signed kg text (learning error window, usually negative low bound) -> grams. */
export function signedKgToGrams(text:string):number|undefined{
  const trimmed=text.trim();
  if(trimmed.startsWith('-')){
    const magnitude=kgToGrams(trimmed.slice(1));
    return magnitude===undefined?undefined:-magnitude;
  }
  return kgToGrams(trimmed);
}

type EditableRow={tank:number;medium:string;slow:string;flight:string;tolerance:string;errLow:string;errHigh:string;corrMax:string};

const toEditable=(rows:DoseSettingsRow[]):EditableRow[]=>rows.map(row=>({
  tank:row.tank,
  medium:gramsToKgText(row.medium_g),
  slow:gramsToKgText(row.slow_g),
  flight:gramsToKgText(row.flight_g),
  tolerance:gramsToKgText(row.tolerance_g),
  errLow:gramsToKgText(row.err_low_g??-10000),
  errHigh:gramsToKgText(row.err_high_g??10000),
  corrMax:gramsToKgText(row.corr_max_g??0),
}));

/**
 * Per-tank dosing limits/speeds (DTS1): speed-zone thresholds (medium/slow
 * remaining kg), in-flight cut-off and dose tolerance for TK1..TK10.
 * Saved rows are the source of truth in the SCADA database and are streamed
 * to the PLC (DB3 DTS1); posting returns whether the PLC write was confirmed.
 */
export function DoseSettingsDialog({allowed,learned_g,onClose}:{allowed:boolean;learned_g?:number[]|null;onClose:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null);
  const mounted=useRef(false);
  const [rows,setRows]=useState<EditableRow[]>();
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
    apiGet<{tanks:DoseSettingsRow[]}>('/api/plc/s7/dose-settings').then(result=>{
      if(controller.signal.aborted)return;
      setRows(toEditable(result.tanks));
      setLoading(false);
    }).catch(e=>{
      if(controller.signal.aborted)return;
      setError(e instanceof Error?e.message:String(e));
      setLoading(false);
    });
    return ()=>controller.abort();
  },[]);

  const setField=(tank:number,field:'medium'|'slow'|'flight'|'tolerance'|'errLow'|'errHigh'|'corrMax',value:string)=>{
    setRows(prev=>prev?.map(row=>row.tank===tank?{...row,[field]:value}:row));
    setStatus(undefined);
  };

  const submit=async(event:FormEvent)=>{
    event.preventDefault();
    if(!rows || pending)return;
    const tanks:DoseSettingsRow[]=[];
    for(const row of rows){
      const medium_g=kgToGrams(row.medium);
      const slow_g=kgToGrams(row.slow);
      const flight_g=kgToGrams(row.flight);
      const tolerance_g=kgToGrams(row.tolerance);
      if(medium_g===undefined || slow_g===undefined || flight_g===undefined || tolerance_g===undefined){
        setError(`أدخل قيمًا رقمية صالحة بالكيلوجرام (حتى ٣ خانات عشرية) في صف الخزان ${row.tank}`);
        return;
      }
      if(!(medium_g>slow_g && slow_g>flight_g)){
        setError(`الخزان ${row.tank}: يلزم SP1 أكبر من SP2 أكبر من الوزن الطاير`);
        return;
      }
      if(tolerance_g<100){
        setError(`الخزان ${row.tank}: التسامح لا يقل عن ١٠٠ جم`);
        return;
      }
      const err_low_g=signedKgToGrams(row.errLow);
      const err_high_g=signedKgToGrams(row.errHigh);
      const corr_max_g=kgToGrams(row.corrMax);
      if(err_low_g===undefined || err_high_g===undefined || corr_max_g===undefined){
        setError(`أدخل حدود خطأ تعلم رقمية صالحة بالكيلوجرام في صف الخزان ${row.tank}`);
        return;
      }
      if(err_low_g>err_high_g){
        setError(`الخزان ${row.tank}: حد خطأ التعلم الأدنى أكبر من الأقصى`);
        return;
      }
      tanks.push({tank:row.tank,medium_g,slow_g,flight_g,tolerance_g,err_low_g,err_high_g,corr_max_g});
    }
    setPending(true);
    setError('');
    try{
      const result=await apiPost<{ok:boolean;applied:boolean;error?:string|null;tanks:DoseSettingsRow[]}>(
        '/api/plc/s7/dose-settings',{tanks});
      if(!mounted.current)return;
      setRows(toEditable(result.tanks));
      setStatus({applied:result.applied,error:result.error});
    }catch(e){
      if(mounted.current)setError(e instanceof Error?e.message:String(e));
    }finally{
      if(mounted.current)setPending(false);
    }
  };

  const cellClass='w-full rounded border border-slate-700 bg-slate-950 p-1.5 text-center';

  return <dialog ref={dialog} dir="rtl" aria-labelledby="dose-settings-title"
    onCancel={e=>{e.preventDefault();if(!pending)onClose()}}
    className="w-[min(97vw,1080px)] max-h-[90vh] overflow-auto rounded-2xl border border-sky-900 bg-[#091624] p-5 text-slate-100 shadow-2xl backdrop:bg-black/75">
    <header className="mb-3 flex items-start justify-between gap-3">
      <div>
        <h2 id="dose-settings-title" className="font-bold">حدود التنسيب وسرعات الخزانات TK1..TK10</h2>
        <p className="mt-1 text-xs text-slate-300">
          لكل خزان ثلاث نقاط ضبط: السريع (سرعة ٣) يشتغل حتى الهدف ناقص SP1، ثم المتوسط (٢) حتى الهدف ناقص SP2،
          ثم البطيء (١) حتى الهدف ناقص الوزن الطاير. الطاير له قيمة افتراضية تدخلها هنا، ويصحّح الـPLC الطايرَ المتعلّمَ بنصف خطأ كل جرعة ناجحة
          فتتقارب الجرعةُ الفعليةُ مع المطلوب خلال باتشات قليلة — وتغيير الافتراضي يعيد ضبط المتعلّم منه.
          نطاق الخطأ الطبيعي وحد تصحيح التعلم لكل خزان يُدخَلان يدويًا هنا: أي خطأ خارج النطاق يُهمَل تعلّمه كقيمة شاذة، و٠ في حد التصحيح يعني بلا حد إضافي.
          تُحفظ الإعدادات في قاعدة بيانات الـSCADA وتُبثّ للـPLC — وتبقى بعد انقطاع التيار
        </p>
      </div>
      <button type="button" onClick={onClose} disabled={pending} className="hmi-btn hmi-btn-neutral hmi-btn-sm">إغلاق</button>
    </header>
    {loading && <p className="text-sm text-slate-300">جارٍ قراءة الإعدادات المحفوظة…</p>}
    {error && <p role="alert" className="mb-3 text-xs text-rose-300">{error}</p>}
    {status?.applied && <p role="status" className="mb-3 text-xs text-emerald-300">تم الحفظ في قاعدة البيانات وبثّ الإعدادات للـPLC بنجاح.</p>}
    {status && !status.applied && <p role="status" className="mb-3 text-xs text-amber-300">تم الحفظ في قاعدة البيانات — {status.error ?? 'لم تُبثّ للـPLC بعد'}.</p>}
    <form onSubmit={submit} className="space-y-3">
      <fieldset disabled={!allowed || pending || loading || !rows} className="overflow-x-auto">
        <table className="w-full min-w-[1000px] border-collapse text-sm">
          <thead>
            <tr className="text-slate-300">
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">الخزان</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">SP1: سريع ← متوسط (كجم متبّقي)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">SP2: متوسط ← بطيء (كجم متبّقي)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">الوزن الطاير الافتراضي (كجم)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">المتعلّم الآن (كجم)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">تسامح (كجم)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">حد خطأ التعلّم الأدنى (كجم)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">حد خطأ التعلّم الأقصى (كجم)</th>
              <th className="border border-slate-700 bg-slate-900 px-2 py-1.5">حد تصحيح التعلّم لكل باتشة (كجم)</th>
            </tr>
          </thead>
          <tbody>
            {(rows??[]).map(row=>(
              <tr key={row.tank}>
                <th className="border border-slate-700 bg-slate-900/60 px-2 py-1 font-bold" dir="ltr">TK{row.tank}</th>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`SP1 خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.medium} onChange={e=>setField(row.tank,'medium',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`SP2 خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.slow} onChange={e=>setField(row.tank,'slow',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`الوزن الطاير الافتراضي خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.flight} onChange={e=>setField(row.tank,'flight',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1 text-center text-amber-200" dir="ltr">{learned_g?.[row.tank-1]!=null?gramsToKgText(learned_g![row.tank-1]):'—'}</td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`التسامح خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.tolerance} onChange={e=>setField(row.tank,'tolerance',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`حد خطأ التعلم الأدنى خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.errLow} onChange={e=>setField(row.tank,'errLow',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`حد خطأ التعلم الأقصى خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.errHigh} onChange={e=>setField(row.tank,'errHigh',e.target.value)}/></td>
                <td className="border border-slate-700 px-1 py-1"><input aria-label={`حد تصحيح التعلم خزان ${row.tank}`} dir="ltr" inputMode="decimal" className={cellClass} value={row.corrMax} onChange={e=>setField(row.tank,'corrMax',e.target.value)}/></td>
              </tr>
            ))}
          </tbody>
        </table>
      </fieldset>
      {!allowed && <p className="text-xs text-amber-200">للقراءة فقط · لا توجد صلاحية تحكم لحفظ الإعدادات.</p>}
      <button type="submit" disabled={!allowed || pending || loading || !rows} className="hmi-btn hmi-btn-start w-full">
        {pending?'جارٍ الحفظ والبث للـPLC…':'حفظ الإعدادات وبثّها للـPLC'}
      </button>
    </form>
  </dialog>;
}
