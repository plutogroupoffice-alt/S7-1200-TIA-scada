import {useEffect,useRef,useState,type FormEvent} from 'react';
import {apiRequest} from '../api';
import type {ChargeRoute,LineTarget} from './LineStream';
import type {ImageBits} from './S7Synoptic';
import {chargeGate,chargeSourceName} from './LineReview';
import {ReceivingBits} from './ReceivingTrace';

const TANK_MATERIALS:Record<number,string>={0:'غير مخصّص',1:'ذرة',4:'إندومي'};

// ---------- اختيار المسار وإرسال الطلب؛ قرار التنفيذ لدورة PLC ----------
export function ChargeDialog({allowed,pending,image,stale,error,target,onClose,onConfirm,onStop}:{
  allowed:boolean;pending:boolean;stale?:boolean;image?:ImageBits;error?:string;target?:LineTarget;
  onClose:()=>void;onStop?:()=>void;onConfirm:(route:ChargeRoute)=>void;
}){
  const dialog=useRef<HTMLDialogElement>(null);
  const [tank,setTank]=useState(0);
  const [source,setSource]=useState<0|1|4>(0);
  const [grind,setGrind]=useState(false);
  const [materials,setMaterials]=useState<Record<number,number>>({});
  const query=target?new URLSearchParams({ip:target.ip,port:String(target.port),rack:String(target.rack??0),slot:String(target.slot??1)}).toString():'';
  useEffect(()=>{
    if(!query)return;
    const controller=new AbortController();
    for(const n of [1,2,3,4,5,6]){
      apiRequest<{tank:number;material:number}>('GET',`/api/plc/s7/upper-tank-settings/${n}?${query}`,undefined,controller.signal)
        .then(result=>{
          if(!controller.signal.aborted&&result.tank===n&&result.material in TANK_MATERIALS)
            setMaterials(prev=>({...prev,[n]:result.material}));
        })
        .catch(()=>{});
    }
    return ()=>controller.abort();
  },[query]);
  useEffect(()=>{
    const node=dialog.current;
    if(node && !node.open){
      if(typeof node.showModal==='function')node.showModal();
      else node.open=true;
    }
    return ()=>{if(node?.open && typeof node.close==='function')node.close()};
  },[]);
  const route:ChargeRoute|undefined=tank&&source?{tank,source,grind:source===1&&grind}:undefined;
  function submit(e:FormEvent){
    e.preventDefault();
    if(route&&allowed&&!pending)onConfirm(route);
  }
  return <dialog ref={dialog} dir="rtl" aria-labelledby="charge-title" onCancel={e=>{e.preventDefault();onClose()}}
    className="w-[min(94vw,420px)] max-h-[90vh] overflow-auto rounded-2xl border border-sky-900 bg-[#091624] p-5 text-slate-100 shadow-2xl backdrop:bg-black/75">
    <form onSubmit={submit} className="space-y-4">
      <header className="flex items-start justify-between gap-2">
        <div><h2 id="charge-title" className="font-bold">شحن خامة · الاستقبال</h2><p className="mt-1 text-xs text-slate-300">اختر مصدرًا واحدًا وخزانًا مخصّصًا لنفس الخامة. التخصيص لا يدل على مستوى الملء.</p></div>
        <button type="button" onClick={onClose} className="hmi-btn hmi-btn-neutral hmi-btn-sm">إغلاق</button>
      </header>
      <p className="rounded-md border border-amber-800 bg-amber-950/40 p-2 text-xs text-amber-200">
        ابدأ الشحن بعد المتابعة بالنظر، وراقب الخزان أثناءه. اضغط «إيقاف فوري» قبل الامتلاء؛ لا يوجد قياس أو إيقاف تلقائي حسب المستوى.
      </p>
      <fieldset disabled={pending} className="space-y-2">
        <legend className="mb-2 text-sm font-bold">الخزان العلوي</legend>
        <div className="grid grid-cols-3 gap-2">
          {[1,2,3,4,5,6].map(n=>{const material=TANK_MATERIALS[materials[n]];return <label key={n} className="flex items-center gap-2 rounded-md border border-slate-700 p-2 text-sm">
            <input type="radio" name="tank" value={n} checked={tank===n} onChange={()=>setTank(n)} required/> خزان {n}{material?` (${material})`:''}
          </label>})}
        </div>
      </fieldset>
      <fieldset disabled={pending} className="flex flex-wrap gap-3">
        <legend className="mb-2 text-sm font-bold">مصدر الشحن</legend>
        {([1,4] as const).map(n=><label key={n} className="flex items-center gap-2 text-sm">
          <input type="radio" name="source" value={n} checked={source===n} onChange={()=>{setSource(n);setGrind(false)}} required/>
          {chargeSourceName(n)} ({n})
        </label>)}
      </fieldset>
      {source===1 && <label className="flex cursor-pointer items-center gap-2 rounded-md bg-slate-800 p-2 text-sm">
        <input type="checkbox" disabled={pending} checked={grind} onChange={e=>setGrind(e.target.checked)}/> خامة خشنة — تمر على المجرشة ١
        {!grind && <span className="text-slate-300">(ناعم)</span>}
      </label>}
      {route && <>
        <p className="text-sm text-sky-300">المسار المطلوب: بوابة <bdi>G{chargeGate(route)}</bdi> ← {source===1?'بريمة ٢':'بريمة ٣'}{route.grind?' · مع الجرش':''}</p>
        <details className="space-y-2 text-xs">
          <summary className="cursor-pointer text-sky-200">قراءة إشارات المسار المطلوب</summary>
          <p className="text-slate-300">{stale?'بيانات غير حية · أوامر التشغيل محظورة.':'هذه القراءة لا تعني قبول المسار أو تأكيد حركة المعدّات.'}</p>
          <ReceivingBits route={route} image={image}/>
        </details>
      </>}
      {!allowed && <p className="text-xs text-amber-300">لا يمكن إرسال الطلب في الحالة الحالية للخط.</p>}
      {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
      <button className="hmi-btn hmi-btn-start w-full" type="submit" disabled={!route||!allowed||pending}>
        {pending?'في انتظار رد PLC…':'إرسال طلب بدء الشحن'}
      </button>
      {onStop && <button type="button" className="hmi-btn hmi-btn-stop w-full" onClick={onStop}>إيقاف فوري</button>}
    </form>
  </dialog>;
}
