import {useEffect,useState} from 'react';
import {apiGet,apiPut} from '../api';
import type {LineOrder} from './OrderDesk';
import {addresses,trips} from './LineReview';

type Item={kind:string;symbol:string;label_ar:string;unit?:string;min?:number;max?:number;step?:number;on_ar?:string;off_ar?:string};
type Values=Record<string,number|boolean>;
type Catalog={groups:{key:string;title_ar:string;items:Item[]}[];editable:string[];values:Values};
const tripLabel=(address:string,image?:Record<string,boolean>)=>image?.[address]===true?'أوفرلود':image?.[address]===false?'طبيعي':'—';

export function AdvancedLine({order,weight,image,alarm,edit}:{order?:LineOrder;weight?:number|null;image?:Record<string,boolean>;alarm?:number;edit:boolean}){
  const [tab,select]=useState('batch');
  const [data,set]=useState<Catalog>();
  const [msg,say]=useState('');
  const [busy,lock]=useState(false);
  useEffect(()=>{apiGet<Catalog>('/api/s7/advanced').then(set).catch(e=>say(e.message))},[]);
  if(!data)return <p>{msg||'تحميل الإعدادات…'}</p>;
  const group=data.groups.find(g=>g.key===tab)!;
  const actual:Record<string,string|number|undefined|null>={
    ACT_WEIGHT:weight,CFG_ESTOP_NC:'NC · حسب التوصيل',CFG_OV_NC:'NO · حسب التوصيل',
    I_ESTOP:alarm===1?'طوارئ':alarm===0?'طبيعي':alarm===2?'عاد الدخل سليمًا':undefined,
    OV_SAQ_FIN:tripLabel(addresses.saq_5_ov,image),OV_MIXER:`1: ${tripLabel(addresses.mix_1_ov,image)} · 2: ${tripLabel(addresses.mix_2_ov,image)}`,
  };
  const plan:Record<string,string|number|undefined>={REQ_BATCH_SP:order?.planned,DONE_BCH_CNT:order?.completed,
    BCH_TGT_DONE:order?.remaining==null?undefined:order.remaining===0?'مكتمل':'غير مكتمل',WEIGHT_SP:order?.raw,
    MIX_TIME_SP:order?.mixSeconds,OIL_DLY_SP:order?.oilDelay,OIL_DUR_SP:order?.oilDuration,
    CFG_OIL_EN:order?.oilLiters==null?undefined:order.oilLiters>0?`${order.oilLiters} لتر`:'بدون زيت'};
  function change(item:Item,text:string){
    if(!data)return;
    const values={...data.values};
    if(text==='')delete values[item.symbol];
    else values[item.symbol]=item.kind==='toggle'?text==='true':Number(text);
    set({...data,values});say('تغييرات غير محفوظة');
  }
  async function save(){
    lock(true);
    try{await apiPut('/api/s7/advanced',data!.values);say('تم حفظ المسودة على الخادم فقط')}
    catch(e){say((e as Error).message)}finally{lock(false)}
  }
  const input='block mt-2 w-full rounded border border-slate-600 bg-slate-950 text-white p-2';
  return <div className="space-y-3">
    <div className="flex gap-2 flex-wrap">{data.groups.map(g=><button key={g.key} aria-pressed={tab===g.key} onClick={()=>select(g.key)} className={`hmi-btn ${tab===g.key?'hmi-btn-amber':'hmi-btn-neutral'}`}>{g.title_ar}</button>)}</div>
    <p className="text-amber-200">مسودة مراجعة S7 · الحفظ لا يغيّر أمر التشغيل أو التنسيب الذكي أو الحمايات ولا يرسل أوامر للـ PLC.</p>
    <fieldset disabled={busy||!edit} className="grid gap-2 md:grid-cols-3 xl:grid-cols-4">
      {group.items.map(item=>{
        const k=item.symbol, v=data.values[k], editable=data.editable.includes(k);
        return <label key={k} className="rounded-lg border border-slate-600 bg-slate-900 p-3">
          {item.label_ar} {item.unit && `(${item.unit})`}
          {plan[k]!=null && <b className="block text-cyan-300">أمر التشغيل: {plan[k]}</b>}
          {editable ? item.kind==='toggle'?<select className={input} value={String(v??'')} onChange={e=>change(item,e.target.value)}>
            <option value="">غير محدد</option><option value="false">{item.off_ar}</option><option value="true">{item.on_ar}</option>
          </select>:<input className={input} type="number" step={item.step} min={item.min} max={['MAX_CAP_SP','WEIGHT_SP'].includes(k)?1500:item.max} placeholder="غير محدد" value={v==null?'':String(v)} onChange={e=>change(item,e.target.value)}/>
          :item.kind==='action'?<button disabled className="block mt-2 text-slate-400">غير مرتبط بـ S7</button>
          :plan[k]==null && <b className="block mt-2 text-slate-300">{actual[k]??'— غير متاح'}</b>}
        </label>;
      })}
    </fieldset>
    {tab==='protection' && <div className="grid grid-cols-2 md:grid-cols-4 gap-2" dir="ltr">{trips.map(([a,name])=><div key={a} className={image?.[a]?'bg-red-800 p-2':'bg-slate-800 p-2'}>{a} · {name} · {tripLabel(a,image)}</div>)}</div>}
    {edit && <button disabled={busy} onClick={save} className="hmi-btn hmi-btn-amber">حفظ مسودة المجموعات الست</button>}
    <span className="mx-3" role="status">{msg}</span>
  </div>;
}
