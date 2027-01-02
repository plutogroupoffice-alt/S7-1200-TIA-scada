import {AdvancedLine} from './AdvancedLine';
import {FlightPanel} from './FlightPanel';
import {useEffect,useState} from 'react';
import {apiGet,apiPost,activateOrder} from '../api';
import {SiloSettings} from './SiloSettings';
import type {DoseReadback} from './LineStream';

export type LineOrder={
  number?:string;customer?:string;recipe?:string;total?:number;batch?:number;
  completed?:number;planned?:number;remaining?:number;revision?:number;
  targets?:(number|null)[];names?:(string|null)[];error?:string;raw?:number;
  manual?:{name:string;kg:number}[];mixSeconds?:number;oilLiters?:number;oilDelay?:number;oilDuration?:number;
};
type Choice={id:number;order_number:string;customer_name:string;recipe_name:string;status:string;is_toll?:boolean;completed_batches:number;planned_batches:number};

export function BatchSheet({data}:{data?:LineOrder}){
  if(!data?.number)return <p>{data?.error||'لا يوجد أمر معروض'}</p>;
  return <section className="space-y-3">
    <h3 className="text-base font-bold text-cyan-200">{data.number} · {data.customer} · {data.recipe} · {data.total} كجم</h3>
    {data.error ? <p role="alert" className="text-amber-300">{data.error}</p> : <>
      <p className="text-xs leading-relaxed text-slate-300">إصدار التركيبة {data.revision} · الباتشة {data.batch} كجم · المطلوب {data.planned} · المكتمل {data.completed} · المتبقي {data.remaining}</p>
      <div dir="ltr" className="grid grid-cols-2 gap-2">
        {data.targets?.map((kg,i)=><div key={i} title={data.names?.[i]||'غير مخصصة'} className="min-w-0 rounded-lg border border-slate-600 bg-slate-950 px-2 py-2 text-center">
          <b className={`block text-[11px] font-bold tracking-wider ${i<6?'text-cyan-300':'text-amber-300'}`} dir="ltr">TK {i+1}</b>
          <p dir="rtl" className="clamp-2 mt-0.5 min-h-8 text-xs leading-tight text-slate-200">{data.names?.[i]||'غير مخصصة'}</p>
          <strong className="mt-1 block font-mono text-base tabular-nums text-slate-100" dir="ltr">{kg==null?'—':`${kg.toFixed(2)} kg`}</strong>
        </div>)}
      </div>
      <p className="text-xs leading-relaxed text-slate-300">مطلوب الميزان للباتشة: {data.raw} كجم · زمن الخلط بالأمر: {data.mixSeconds} ث</p>
      <p className="text-xs leading-relaxed text-slate-300">الإضافات اليدوية: {data.manual?.map(m=>`${m.name} (${m.kg} كجم)`).join(' · ')||'لا يوجد'}</p>
      <p className="text-xs leading-relaxed text-slate-300">الزيت: {data.oilLiters ? `${data.oilLiters} لتر · تأخير ${data.oilDelay} ث · ضخ ${data.oilDuration} ث`:'غير مفعّل'}</p>
    </>}
  </section>;
}

const SPEED_NAMES:Record<number,string>={1:'بطيئة (١)',2:'متوسطة (٢)',3:'سريعة (٣)'};
const kgText=(g?:number|null)=>typeof g==='number'&&Number.isFinite(g)?(g/1000).toFixed(2):'—';

// أمر التشغيل على الشاشة الحية: مطلوب كل خزان من التركيبة + خامته، والفعلي والطاير والخطأ
// من PLC (DOS1)، وعتبات السرعات الثلاث للإنفرتر والسرعة الحالية للخزان المختار.
export function DosePlanPanel({order,dose,tk,speed}:{order?:LineOrder;dose?:DoseReadback|null;tk?:number;speed?:number}){
  if(!order?.number&&!dose)return null;
  return <section dir="rtl" aria-label="خطة التنسيب من أمر التشغيل" className="mt-2 rounded-xl border border-slate-700 bg-[#0a1a2b] p-3 text-slate-100">
    <div className="mb-2 flex flex-wrap items-baseline gap-x-4 gap-y-1">
      <h3 className="font-bold text-cyan-200">تنسيب أمر التشغيل على الخزانات العشرة</h3>
      {order?.number&&<span className="text-sm">{order.number} · {order.recipe} · الباتشة {order.batch} كجم</span>}
      {dose&&<span className="text-sm text-emerald-300">صافي الباتشة الحالية من PLC: {kgText(dose.net_g)} كجم</span>}
    </div>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[780px] text-center text-sm">
        <thead><tr className="text-slate-300">{['الخزان','الخامة','المطلوب (كجم)','الفعلي (كجم)','الطاير المطبّق (كجم)','الطاير المتعلّم (كجم)','الخطأ (كجم)','متوسطة عند باقي (كجم)','بطيئة عند باقي (كجم)','السرعة الآن'].map(h=><th key={h} className="border-b border-slate-700 px-2 py-1 font-semibold">{h}</th>)}</tr></thead>
        <tbody>
          {Array.from({length:10},(_,k)=>k).map(k=>{
            const target=order?.targets?.[k];const name=order?.names?.[k];const active=tk===k+1;
            return <tr key={k} className={active?'bg-sky-900/60 font-bold':'border-t border-slate-800'}>
              <td className="px-2 py-1 whitespace-nowrap">TK {k+1}{k<6?' علوي':' سفلي'}</td>
              <td className="px-2 py-1">{name||'غير مخصّصة'}{name&&target==null?' · ليست في التركيبة':''}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{target==null?'—':target.toFixed(2)}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.actual_g[k]):'—'}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.flight_g[k]):'—'}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.learned_g[k]):'—'}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.error_g[k]):'—'}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.medium_g[k]):'—'}</td>
              <td className="px-2 py-1 font-mono" dir="ltr">{dose?kgText(dose.slow_g[k]):'—'}</td>
              <td className="px-2 py-1 whitespace-nowrap">{active?`السرعة ${SPEED_NAMES[speed??0]??'—'}`:'—'}</td>
            </tr>;
          })}
        </tbody>
      </table>
    </div>
    {!dose&&<p className="mt-2 text-xs text-amber-200">قراءة التنسيب الحية من PLC (DOS1) غير متاحة؛ المطلوب والخامات من أمر التشغيل في السيستم.</p>}
    {dose&&<p className="mt-2 text-xs text-slate-300">السرعات الثلاث للإنفرتر: يبدأ بالسرعة المناسبة لوزن الخزان، ثم يتحول للمتوسطة فالبطيئة عندما يتبقّى الوزن المبيّن لكل خزان. «الطاير المطبّق» هو تعويض المادة المتطايرة المستخدم عند قطع الجرعة، و«المتعلّم» آخر قيمة محسوبة وداخلها PLC لكل خزان.</p>}
  </section>;
}

function SendOrderButton({target}:{target?:{ip:string;port:number;rack:number;slot:number}}){
  const [busy,setBusy]=useState(false);const [msg,setMsg]=useState('');
  if(!target)return null;
  const send=async()=>{
    setBusy(true);setMsg('');
    try{const res=await apiPost<{message_ar:string}>('/api/plc/s7/order-send',target);setMsg(res.message_ar)}
    catch(e){setMsg(e instanceof Error?e.message:String(e))}
    finally{setBusy(false)}
  };
  return <div className="space-y-1">
    <button type="button" disabled={busy} onClick={()=>void send()} className="hmi-btn hmi-btn-amber w-full">إرسال أمر التشغيل إلى PLC</button>
    {msg && <p role="status" className="text-amber-200">{msg}</p>}
  </div>;
}

function ChooseOrder({refresh,target}:{refresh:()=>void;target?:{ip:string;port:number;rack:number;slot:number}}){
  const [rows,setRows]=useState<Choice[]>([]);
  const [id,select]=useState('');
  const [preview,show]=useState<LineOrder>();
  const [activated,setActivated]=useState(false);
  const [busy,lock]=useState(false);
  const [message,say]=useState('');
  useEffect(()=>{
    apiGet<Choice[]>('/api/work-orders?include_simulated=false&include_toll=false').then(list=>setRows(list.filter(w=>!w.is_toll && !['COMPLETED','CANCELLED'].includes(w.status) && w.completed_batches<w.planned_batches))).catch(e=>say(e.message));
  },[]);
  async function load(next:string){
    select(next);show(undefined);say('');setActivated(false);
    if(!next)return;
    lock(true);
    try{show(await apiGet<LineOrder>(`/api/s7/order-preview/${next}`))}
    catch(e){say((e as Error).message)}finally{lock(false)}
  }
  async function activate(){
    lock(true);
    try{
      const res=await activateOrder(id,preview);
      refresh();setActivated(true);say(res.message_ar);
    }catch(e){say((e as Error).message)}finally{lock(false);select('');show(undefined)}
  }
  async function sendToPlc(){
    lock(true);say('');
    try{
      if(!activated)await activateOrder(id,preview);
      const res=await apiPost<{message_ar:string}>('/api/plc/s7/order-send',target);
      setActivated(true);refresh();say(res.message_ar);
    }catch(e){say((e as Error).message)}finally{lock(false)}
  }
  return <div className="space-y-3">
    <select aria-label="أمر المصنع" className="bg-slate-900 border border-slate-600 rounded p-2 w-full" value={id} disabled={busy} onChange={e=>load(e.target.value)}>
      <option value="">اختر أمر المصنع لمعاينة توزيع الباتشة</option>
      {rows.map(w=><option key={w.id} value={w.id}>{w.order_number} · {w.customer_name} · {w.recipe_name}</option>)}
    </select>
    {preview && <BatchSheet data={preview}/>}
    {preview?.targets && <div className="flex flex-col gap-1.5">
      <button disabled={busy} onClick={activate} className="hmi-btn hmi-btn-neutral">تفعيل على الشاشة فقط (يُرسل تلقائيًا عند بدء التنسيب)</button>
      {target && <button disabled={busy} onClick={()=>void sendToPlc()} className="hmi-btn hmi-btn-amber">إرسال أمر التشغيل إلى PLC</button>}
    </div>}
    <p role="status" className="text-amber-200">{busy?'جارٍ التحميل…':message}</p>
  </div>;
}

export function OrderDesk({image,alarm,weight,edit,order,manage,dispatch,target,refresh}:{image?:Record<string,boolean>;alarm?:number;weight?:number|null;edit?:boolean;order?:LineOrder;manage?:boolean;dispatch?:boolean;target?:{ip:string;port:number;rack:number;slot:number};refresh:()=>void}){
  const [panel,open]=useState('');
  const tabs=['بيانات الباتشة',...(dispatch?['اختيار أمر التشغيل']:[]),'الإعدادات المتقدمة','التنسيب الذكي','الاستكمال والتفريغ'];
  return <section dir="rtl" aria-label="إعدادات وأدوات الخط" className="border-t border-slate-600/70 pt-2">
    <div className="grid grid-cols-2 gap-1.5">
      {tabs.map(t=><button key={t} aria-expanded={panel===t} className={`hmi-btn hmi-btn-sm justify-center text-[10px] leading-tight min-h-9 ${panel===t?'hmi-btn-amber':'hmi-btn-neutral'}`} onClick={()=>open(panel===t?'':t)}>{t}</button>)}
    </div>
    {panel && <div className="mt-2 rounded-lg border border-slate-600/70 bg-slate-950/40 p-2 space-y-2 text-xs">
      {panel==='التنسيب الذكي' && <FlightPanel weight={weight} edit={!!edit}/>}
      {panel==='بيانات الباتشة' && <><BatchSheet data={order}/>{order?.number && <SendOrderButton target={target}/>}</>}
      {panel==='اختيار أمر التشغيل' && dispatch && <ChooseOrder refresh={refresh} target={target}/>}
      {panel==='الإعدادات المتقدمة' && <>
        {manage && <SiloSettings onSaved={refresh}/>}
        <AdvancedLine image={image} alarm={alarm} weight={weight} order={order} edit={!!edit}/>
      </>}
      {panel==='الاستكمال والتفريغ' && <>
        <p className="text-amber-300">حالة انتظار الإضافة والشحنة العالقة وأزمنة التوقف غير متاحة من S7. لا يمكن تأكيد فراغ أي خلاط.</p>
        {[1,2].map(n=><div key={n} className="flex flex-wrap gap-3 items-center"><b>خلاط {n}</b> الخلط المتبقي: — · التفريغ المتبقي: —
          <button disabled className="hmi-btn hmi-btn-neutral">استكمال العدّ</button><button disabled className="hmi-btn hmi-btn-neutral">استكمال وتفريغ</button><button disabled className="hmi-btn hmi-btn-neutral">تفريغ الشحنة</button>
        </div>)}
        <button disabled className="hmi-btn hmi-btn-neutral">استكمال بعد الإضافة</button>
      </>}
    </div>}
  </section>;
}
