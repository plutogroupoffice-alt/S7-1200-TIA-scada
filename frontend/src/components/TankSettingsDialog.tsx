import {useEffect,useRef,useState,type FormEvent} from 'react';
import {apiRequest} from '../api';
import type {LineTarget} from './LineStream';

export type TankSetting={material:0|1|4;default_flight_g:number};
export type TankReadback=TankSetting&{tank:number};
export const tankSettingsPath=(tank:number)=>`/api/plc/s7/upper-tank-settings/${tank}`;
const kg=(grams:number)=>String(grams/1000);

function flightGrams(text:string){
  const parts=/^(\d{0,3})(?:\.(\d{0,3}))?$/.exec(text);
  if(!parts || !(parts[1]||parts[2]))return undefined;
  const grams=Number(parts[1])*1000+Number((parts[2]??'').padEnd(3,'0'));
  return grams<=100_000?grams:undefined;
}

export function TankSettingsDialog({tank,target,editable,allowed,onClose,onSave,onStop}:{
  tank:number;target:LineTarget;editable:boolean;allowed:boolean;
  onClose:()=>void;onStop?:()=>void;
  onSave:(expected:TankSetting,setting:TankSetting)=>Promise<TankReadback>;
}){
  const dialog=useRef<HTMLDialogElement>(null);
  const saving=useRef(false);
  const mounted=useRef(false);
  const [revision,reload]=useState(0);
  const [current,setCurrent]=useState<TankSetting>();
  const [material,setMaterial]=useState<TankSetting['material']>(0);
  const [weight,setWeight]=useState('');
  const [pending,setPending]=useState(false);
  const [error,setError]=useState('');
  const [saved,setSaved]=useState(false);
  const query=new URLSearchParams({ip:target.ip,port:String(target.port),rack:String(target.rack??0),slot:String(target.slot??1)}).toString();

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
    setCurrent(undefined);setError('');setSaved(false);
    apiRequest<TankReadback>('GET',`${tankSettingsPath(tank)}?${query}`,undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      if(result.tank!==tank)throw new Error('قراءة الإعداد تخص خزانًا آخر');
      const {material,default_flight_g}=result;
      setCurrent({material,default_flight_g});setMaterial(material);setWeight(kg(default_flight_g));
    }).catch(e=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:String(e))});
    return ()=>controller.abort();
  },[query,tank,revision]);

  const default_g=material===0?0:flightGrams(weight);
  const changed=!!current && (material!==current.material || default_g!==current.default_flight_g);
  const canSave=editable && allowed && changed && default_g!==undefined && !pending;
  function choose(next:TankSetting['material']){
    setMaterial(next);setSaved(false);
    setWeight(next===current?.material?kg(current.default_flight_g):'');
  }
  async function submit(e:FormEvent){
    e.preventDefault();
    if(!current || default_g===undefined || !canSave || saving.current)return;
    saving.current=true;setPending(true);setSaved(false);setError('');
    try{
      const result=await onSave(current,{material,default_flight_g:default_g});
      if(!mounted.current)return;
      if(result.tank!==tank || result.material!==material || result.default_flight_g!==default_g)throw new Error('لم تتطابق قراءة إعداد الخزان بعد الحفظ');
      setCurrent({material,default_flight_g:default_g});setWeight(kg(default_g));setSaved(true);
    }catch(e){
      if(mounted.current){
        // A lost reply does not prove the PLC did not save. Require a re-read.
        setCurrent(undefined);setError(e instanceof Error?e.message:String(e));
      }
    }finally{saving.current=false;if(mounted.current)setPending(false)}
  }
  return <dialog ref={dialog} dir="rtl" aria-labelledby="tank-settings-title" onCancel={e=>{e.preventDefault();if(!pending)onClose()}}
    className="w-[min(94vw,420px)] max-h-[90vh] overflow-auto rounded-2xl border border-sky-900 bg-[#091624] p-5 text-slate-100 shadow-2xl backdrop:bg-black/75">
    <header className="mb-4 flex items-start justify-between gap-3">
      <div><h2 id="tank-settings-title" className="font-bold">إعدادات الخزان العلوي {tank}</h2><p className="mt-1 text-xs text-slate-300">تخصيص الشحن والمرجع اليدوي للوزن الطاير</p></div>
      <button type="button" onClick={onClose} disabled={pending} className="hmi-btn hmi-btn-neutral hmi-btn-sm">إغلاق</button>
    </header>
    <form onSubmit={submit} className="space-y-3">
      {!current && !error && <p role="status">جاري قراءة الإعداد من PLC…</p>}
      {current && <fieldset disabled={!editable || !allowed || pending} className="space-y-3">
        <label className="block text-sm">نوع الخامة
          <select value={material} onChange={e=>choose(Number(e.target.value) as TankSetting['material'])} className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 p-2">
            <option value={0}>غير مخصّص</option><option value={1}>ذرة</option><option value={4}>إندومي</option>
          </select>
        </label>
        {material!==0 && <label className="block text-sm">الوزن الطاير الافتراضي (كجم)
          <input required name="default-flight-kg" type="number" min="0" max="100" step="0.001" dir="ltr" value={weight}
            onChange={e=>{setWeight(e.target.value);setSaved(false)}} className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 p-2"/>
        </label>}
      </fieldset>}
      <p className="text-xs text-slate-300">القيمة المحفوظة هنا مرجع يدوي، وليست القيمة المرصودة أو المحسوبة بالتعلّم أثناء الباتشة. طابق الخامة الموجودة قبل تغيير التخصيص.</p>
      {editable && !allowed && <p className="text-xs text-amber-200">للحفظ: أوقف الخط وأمر التشغيل النشط، وانتظر قراءة حديثة من PLC.</p>}
      {!editable && <p className="text-xs text-amber-200">للقراءة فقط · يلزم إذن إعداد PLC للحفظ.</p>}
      {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
      {saved && <p role="status" className="text-sm text-emerald-300">تم الحفظ وتأكيد قراءة الإعداد من PLC.</p>}
      {!current && error && <button type="button" onClick={()=>reload(n=>n+1)} className="hmi-btn hmi-btn-neutral w-full">إعادة قراءة الإعدادات</button>}
      {editable && current && <button type="submit" disabled={!canSave} className="hmi-btn hmi-btn-amber w-full">{pending?'بانتظار تأكيد PLC…':'حفظ الإعدادات'}</button>}
      {onStop && <button type="button" onClick={onStop} className="hmi-btn hmi-btn-stop w-full">إيقاف فوري</button>}
    </form>
  </dialog>;
}
