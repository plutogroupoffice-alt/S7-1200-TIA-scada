import {AdvancedLine} from './AdvancedLine';
import {FlightPanel} from './FlightPanel';
import {useEffect,useState} from 'react';
import {apiGet,activateOrder} from '../api';
import {SiloSettings} from './SiloSettings';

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
    <h3 className="font-bold text-cyan-200">{data.number} · {data.customer} · {data.recipe} · {data.total} كجم</h3>
    {data.error ? <p role="alert" className="text-amber-300">{data.error}</p> : <>
      <p>إصدار التركيبة {data.revision} · الباتشة {data.batch} كجم · المطلوب {data.planned} · المكتمل {data.completed} · المتبقي {data.remaining}</p>
      <div dir="ltr" className="grid grid-cols-2 md:grid-cols-5 gap-2">
        {data.targets?.map((kg,i)=><div key={i} className="rounded-lg p-2 bg-slate-950 text-center border border-slate-600">
          <b className={i<6?'text-cyan-300':'text-amber-300'}>TK {i+1}</b>
          <p dir="rtl">{data.names?.[i]||'غير مخصصة'}</p>
          <strong className="text-lg font-mono">{kg==null?'—':`${kg.toFixed(2)} kg`}</strong>
        </div>)}
      </div>
      <p>مطلوب الميزان للباتشة: {data.raw} كجم · زمن الخلط بالأمر: {data.mixSeconds} ث</p>
      <p>الإضافات اليدوية: {data.manual?.map(m=>`${m.name} (${m.kg} كجم)`).join(' · ')||'لا يوجد'}</p>
      <p>الزيت: {data.oilLiters ? `${data.oilLiters} لتر · تأخير ${data.oilDelay} ث · ضخ ${data.oilDuration} ث`:'غير مفعّل'}</p>
    </>}
  </section>;
}

function ChooseOrder({refresh}:{refresh:()=>void}){
  const [rows,setRows]=useState<Choice[]>([]);
  const [id,select]=useState('');
  const [preview,show]=useState<LineOrder>();
  const [busy,lock]=useState(false);
  const [message,say]=useState('');
  useEffect(()=>{
    apiGet<Choice[]>('/api/work-orders?include_simulated=false&include_toll=false').then(list=>setRows(list.filter(w=>!w.is_toll && !['COMPLETED','CANCELLED'].includes(w.status) && w.completed_batches<w.planned_batches))).catch(e=>say(e.message));
  },[]);
  async function load(next:string){
    select(next);show(undefined);say('');
    if(!next)return;
    lock(true);
    try{show(await apiGet<LineOrder>(`/api/s7/order-preview/${next}`))}
    catch(e){say((e as Error).message)}finally{lock(false)}
  }
  async function activate(){
    lock(true);
    try{
      const res=await activateOrder(id,preview);
      refresh();say(res.message_ar);
    }catch(e){say((e as Error).message)}finally{lock(false);select('');show(undefined)}
  }
  return <div className="space-y-3">
    <select aria-label="أمر المصنع" className="bg-slate-900 border border-slate-600 rounded p-2 w-full" value={id} disabled={busy} onChange={e=>load(e.target.value)}>
      <option value="">اختر أمر المصنع لمعاينة توزيع الباتشة</option>
      {rows.map(w=><option key={w.id} value={w.id}>{w.order_number} · {w.customer_name} · {w.recipe_name}</option>)}
    </select>
    {preview && <BatchSheet data={preview}/>}
    {preview?.targets && <button disabled={busy} onClick={activate} className="hmi-btn hmi-btn-amber">تفعيل على الشاشة فقط — بدون إرسال للـ PLC</button>}
    <p role="status" className="text-amber-200">{busy?'جارٍ التحميل…':message}</p>
  </div>;
}

export function OrderDesk({image,alarm,weight,edit,order,manage,dispatch,refresh}:{image?:Record<string,boolean>;alarm?:number;weight?:number|null;edit?:boolean;order?:LineOrder;manage?:boolean;dispatch?:boolean;refresh:()=>void}){
  const [panel,open]=useState('');
  const tabs=['بيانات الباتشة',...(dispatch?['اختيار أمر التشغيل']:[]),'الإعدادات المتقدمة','التنسيب الذكي','الاستكمال والتفريغ'];
  return <section dir="rtl" aria-label="إعدادات وأدوات الخط" className="border-t border-slate-600/70 pt-2">
    <div className="grid grid-cols-2 gap-1.5">
      {tabs.map(t=><button key={t} aria-expanded={panel===t} className={`hmi-btn hmi-btn-sm justify-center text-[10px] leading-tight min-h-9 ${panel===t?'hmi-btn-amber':'hmi-btn-neutral'}`} onClick={()=>open(panel===t?'':t)}>{t}</button>)}
    </div>
    {panel && <div className="mt-2 rounded-lg border border-slate-600/70 bg-slate-950/40 p-2 space-y-2 text-xs">
      {panel==='التنسيب الذكي' && <FlightPanel weight={weight} edit={!!edit}/>}
      {panel==='بيانات الباتشة' && <BatchSheet data={order}/>}
      {panel==='اختيار أمر التشغيل' && dispatch && <ChooseOrder refresh={refresh}/>}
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
