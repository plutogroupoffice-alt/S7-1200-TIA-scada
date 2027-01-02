import {useEffect,useRef,useState,type FormEvent} from 'react';
import {apiRequest} from '../api';
import type {LineTarget} from './LineStream';

export type TankSetting={material:0|1|4;default_flight_g?:number};
export type TankReadback=TankSetting&{tank:number};
export const tankSettingsPath=(tank:number)=>`/api/plc/s7/upper-tank-settings/${tank}`;
export interface MaterialOption{id:number;code:string;name:string;category_name?:string|null}
export interface UpperTankMaterial{tank:number;material_id:number|null;name:string|null;code:string|null}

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
  const [pending,setPending]=useState(false);
  const [error,setError]=useState('');
  const [saved,setSaved]=useState(false);
  const [catalog,setCatalog]=useState<MaterialOption[]>([]);
  const [assignment,setAssignment]=useState<UpperTankMaterial>();
  const [catalogError,setCatalogError]=useState('');
  const [assignmentError,setAssignmentError]=useState('');
  const [savingAssignment,setSavingAssignment]=useState(false);
  const [assignmentSaved,setAssignmentSaved]=useState(false);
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
    setCatalogError('');setAssignmentError('');setAssignmentSaved(false);setAssignment(undefined);
    apiRequest<MaterialOption[]>('GET','/api/materials',undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      setCatalog(Array.isArray(result)?result.filter(m=>Number.isInteger(m.id)&&m.name):[]);
    }).catch(e=>{if(!controller.signal.aborted)setCatalogError(e instanceof Error?e.message:String(e))});
    apiRequest<UpperTankMaterial[]>('GET','/api/plc/s7/upper-tank-materials',undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      const row=Array.isArray(result)?result.find(r=>r.tank===tank):undefined;
      if(row)setAssignment(row);
      else throw new Error('تعذّرت قراءة تخصيص خامة هذا الخزان');
    }).catch(e=>{if(!controller.signal.aborted)setAssignmentError(e instanceof Error?e.message:String(e))});
    return ()=>controller.abort();
  },[tank,revision]);

  useEffect(()=>{
    // PLC reception-source/flight settings exist only for tanks 1-6; tanks 7-10 link materials only.
    if(tank>6){setCurrent(undefined);setError('');setSaved(false);return;}
    const controller=new AbortController();
    setCurrent(undefined);setError('');setSaved(false);
    apiRequest<TankReadback>('GET',`${tankSettingsPath(tank)}?${query}`,undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      if(result.tank!==tank)throw new Error('قراءة الإعداد تخص خزانًا آخر');
      const {material,default_flight_g}=result;
      setCurrent({material,default_flight_g});setMaterial(material);
    }).catch(e=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:String(e))});
    return ()=>controller.abort();
  },[query,tank,revision]);

  const changed=!!current && material!==current.material;
  const canSave=editable && allowed && changed && !pending;
  function choose(next:TankSetting['material']){
    setMaterial(next);setSaved(false);
  }
  async function saveAssignment(){
    if(!assignment||savingAssignment)return;
    const material_id=catalog.find(m=>String(m.id)===String(assignment.material_id??''))?assignment.material_id:null;
    setSavingAssignment(true);setAssignmentError('');setAssignmentSaved(false);
    try{
      const savedRow=await apiRequest<UpperTankMaterial>('PUT',`/api/plc/s7/upper-tank-materials/${tank}`,
        {material_id:assignment.material_id});
      setAssignment(savedRow);setAssignmentSaved(true);
    }catch(e){
      setAssignmentError(e instanceof Error?e.message:String(e));
    }finally{setSavingAssignment(false)}
  }
  async function submit(e:FormEvent){
    e.preventDefault();
    if(!current || !canSave || saving.current)return;
    saving.current=true;setPending(true);setSaved(false);setError('');
    try{
      // Flight weight is not edited here: the backend mirrors the dose-limits
      // value (single source) into the PLC TKS1 reference on save.
      const result=await onSave({material:current.material},{material});
      if(!mounted.current)return;
      if(result.tank!==tank || result.material!==material)throw new Error('لم تتطابق قراءة إعداد الخزان بعد الحفظ');
      setCurrent({material:result.material,default_flight_g:result.default_flight_g});setSaved(true);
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
      <div><h2 id="tank-settings-title" className="font-bold">إعدادات الخزان {tank<=6?'العلوي ':''}{tank}</h2><p className="mt-1 text-xs text-slate-300">ربط خامة الخزان — الوزن الطاير يُضبط من «حدود التنسيب والخلط»</p></div>
      <button type="button" onClick={onClose} disabled={pending} className="hmi-btn hmi-btn-neutral hmi-btn-sm">إغلاق</button>
    </header>
    <form onSubmit={submit} className="space-y-3">
      <fieldset disabled={!editable || !allowed || savingAssignment} className="space-y-3">
        <label className="block text-sm">الخامة (من قائمة خامات السيستم)
          <select aria-label="خامة الخزان" value={assignment?.material_id??''} disabled={!assignment} onChange={e=>{
            const id=e.target.value?Number(e.target.value):null;
            setAssignment(prev=>prev?{...prev,material_id:id,name:catalog.find(m=>m.id===id)?.name??null,code:catalog.find(m=>m.id===id)?.code??null}:prev);
            setAssignmentSaved(false);
          }} className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 p-2">
            <option value="">غير مخصّص</option>
            {catalog.map(m=><option key={m.id} value={m.id}>{m.name}{m.code?` (${m.code})`:''}</option>)}
          </select>
        </label>
        {catalogError && <p role="alert" className="text-xs text-rose-300">تعذّرت قراءة قائمة الخامات: {catalogError}</p>}
        {assignmentError && <p role="alert" className="text-xs text-rose-300">{assignmentError}</p>}
        {assignmentSaved && <p role="status" className="text-xs text-emerald-300">تم حفظ خامة الخزان من قائمة خامات السيستم.</p>}
        {!editable && <p className="text-xs text-amber-200">للقراءة فقط · يلزم إذن إعداد PLC أو التحكم بالخط للحفظ.</p>}
        {editable && <button type="button" onClick={saveAssignment} disabled={!assignment||savingAssignment||assignmentSaved} className="hmi-btn hmi-btn-neutral w-full">{savingAssignment?'بانتظار حفظ الخامة…':'حفظ خامة الخزان'}</button>}
      </fieldset>
      {tank>6 && <p role="note" className="text-xs text-slate-300">هذا الخزان من الخزانات الأرضية (7–10): ربط الخامة متاح هنا فقط؛ الوزن الطاير يُضبط من «حدود التنسيب والخلط».</p>}
      {tank<=6 && !current && !error && <p role="status">جاري قراءة الإعداد من PLC…</p>}
      {current && <fieldset disabled={!editable || !allowed || pending} className="space-y-3">
        <label className="block text-sm">مصدر استقبال PLC
          <select aria-label="مصدر استقبال PLC" value={material} onChange={e=>choose(Number(e.target.value) as TankSetting['material'])} className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 p-2">
            <option value={0}>غير مخصّص</option><option value={1}>هوبر استقبال خارجي</option><option value={4}>هوبر استقبال داخلي</option>
          </select>
        </label>
        {current.default_flight_g!==undefined && <p className="text-xs text-slate-300">الوزن الطاير المرجعي في PLC حاليًا: {current.default_flight_g/1000} كجم — مصدره «حدود التنسيب والخلط» ويُزامَن تلقائيًا عند الحفظ في حدود التنسيب.</p>}
      </fieldset>}
      <p className="text-xs text-slate-300">الوزن الطاير يُضبط من مكان واحد فقط: «حدود التنسيب والخلط». مصدر الشحن (بريمة داخلية/خارجية) يُختار عند بدء الشحن. طابق الخامة الموجودة قبل تغيير التخصيص.</p>
      {editable && !allowed && <p className="text-xs text-amber-200">للحفظ: أوقف الخط وأمر التشغيل النشط، وانتظر قراءة حديثة من PLC.</p>}
      {!editable && <p className="text-xs text-amber-200">للقراءة فقط · يلزم إذن إعداد PLC للحفظ.</p>}
      {tank<=6 && error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
      {saved && <p role="status" className="text-sm text-emerald-300">تم الحفظ وتأكيد قراءة الإعداد من PLC.</p>}
      {tank<=6 && !current && error && <button type="button" onClick={()=>reload(n=>n+1)} className="hmi-btn hmi-btn-neutral w-full">إعادة قراءة الإعدادات</button>}
      {editable && current && <button type="submit" disabled={!canSave} className="hmi-btn hmi-btn-amber w-full">{pending?'بانتظار تأكيد PLC…':'حفظ الإعدادات'}</button>}
      {onStop && <button type="button" onClick={onStop} className="hmi-btn hmi-btn-stop w-full">إيقاف فوري</button>}
    </form>
  </dialog>;
}
