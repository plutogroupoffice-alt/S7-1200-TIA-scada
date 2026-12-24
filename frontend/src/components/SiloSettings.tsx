import {useEffect,useState} from 'react';
import {apiGet,apiPut} from '../api';

type Mapping={ids:(number|null)[];materials:{id:number;name:string;code:string}[]};
export function SiloSettings({onSaved}:{onSaved?:()=>void}={}){
  const [data,set]=useState<Mapping>();
  const [message,say]=useState('');
  const [busy,lock]=useState(false);
  useEffect(()=>{apiGet<Mapping>('/api/s7/silos').then(set).catch(e=>say(e.message))},[]);
  async function save(){
    lock(true);
    try{
      await apiPut('/api/s7/silos',{ids:data?.ids});
      onSaved?.();
      say('تم الحفظ · عند تغيير الربط أعد تفعيل الأمر على الشاشة');
    }catch(e){say((e as Error).message)}finally{lock(false)}
  }
  return <details className="scada-panel p-3" dir="rtl">
    <summary className="cursor-pointer font-bold">إعداد خامات الصوامع · TK 01 – 10</summary>
    {data && <fieldset disabled={busy}>
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 my-3">
        {data.ids.map((id,i)=><label key={i} className="min-w-0 text-sm">صومعة {i+1}
          <select className="w-full mt-1 p-2 rounded bg-slate-900 text-white" value={id??''} onChange={e=>{
            const ids=data.ids.slice();ids[i]=Number(e.target.value)||null;set({...data,ids});say('');
          }}>
            <option value="">غير مخصصة</option>
            {id && !data.materials.some(m=>m.id===id) && <option value={id}>خامة غير متاحة</option>}
            {data.materials.map(m=><option key={m.id} value={m.id} disabled={m.id!==id && data.ids.includes(m.id)}>{m.name} · {m.code}</option>)}
          </select>
        </label>)}
      </div>
      <button className="hmi-btn hmi-btn-amber" onClick={save}>حفظ ربط الصوامع</button>
      <span className="mx-3 text-xs">تغيير الربط يلغي عرض الأوزان المطلوبة لحين إعادة التفعيل</span>
    </fieldset>}
    <p role="status">{message}</p>
  </details>;
}
