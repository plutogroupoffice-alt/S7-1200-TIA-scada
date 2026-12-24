import {useEffect,useState} from 'react';
import {apiGet,apiPost} from '../api';

const fields={medium:'المتبقي للمتوسطة',slow:'المتبقي للبطيئة',initial:'الطاير الابتدائي',lower:'سماحية النقص',upper:'سماحية الزيادة',division:'تقسيمة الميزان',settle:'الاستقرار (مللي ثانية)'};
type Config=Record<keyof typeof fields,number>&{enabled:boolean};
type Last={target:number;observed:number;error:number;actual:number;used:number;cut_ms:number;samples:number[][]};
type Profile={material:number|null;name:string;state?:{estimate:number;absolute:number;count:number;config:Config;last?:Last;sequence:number}};

function Curve({points,last,config}:{points:number[][];last?:Last;config?:Config}){
  if(points.length<2)return <p>لا توجد عينات كافية</p>;
  const start=points[0][0],end=points[points.length-1][0];
  const top=Math.max(1,...points.map(p=>p[1]),last&&config?last.target+config.upper:0)*1.12;
  const x=(t:number)=>12+776*(t-start)/Math.max(1,end-start);
  const y=(g:number)=>182-166*g/top;
  return <div dir="ltr" className="bg-slate-950 rounded-lg p-2">
    <svg viewBox="0 0 800 196" className="w-full" role="img" aria-label="الوزن مقابل الزمن">
      {[0,1,2,3,4].map(n=><path key={n} d={`M12 ${182-40*n}H788`} stroke="#24374c"/>)}
      {last && config && <>
        <rect x="12" width="776" y={y(last.target+config.upper)} height={Math.max(2,(config.upper+config.lower)*166/top)} fill="#22c55e" opacity=".38"/>
        <path d={`M12 ${y(last.target)}H788`} stroke="#fbbf24" strokeWidth="2"/>
        {[config.medium,config.slow,last.used].map((v,i)=>{
          const p=i===2?points.find(p=>p[0]===last.cut_ms):points.find(p=>p[1]>=last.target-v);
          return p && v<last.target && <g key={i}><path d={`M${x(p[0])} 20V182`} stroke="#a6b7cc" strokeDasharray="4 5"/><text x={Math.min(755,x(p[0]))} y="16" fill="#fff">SP{i+1}</text></g>;
        })}
      </>}
      <polyline fill="none" stroke="#38bdf8" strokeWidth="3" points={points.map(([t,g])=>`${x(t)},${y(g)}`).join(' ')}/>
      {last && config && points.filter(p=>p[1]>last.target+config.upper).map(([t,g])=><circle key={t} cx={x(t)} cy={y(g)} r="3" fill="#f87171"/>)}
    </svg>
    <div className="flex justify-between text-xs"><span>{((end-start)/1000).toFixed(1)} s</span><span>{(points[points.length-1][1]/1000).toFixed(3)} kg</span></div>
  </div>;
}

function LiveCurve({weight}:{weight?:number|null}){
  const [points,set]=useState<number[][]>([]);
  const [current]=useState(()=>({weight}));
  useEffect(()=>{current.weight=weight;if(weight==null)set([])},[weight,current]);
  useEffect(()=>{
    const timer=setInterval(()=>{const w=current.weight;if(w!=null)set(old=>[...old.slice(-149),[Date.now(),w*1000]])},200);
    return ()=>clearInterval(timer);
  },[current]);
  return <><p>الوزن الحي CW · إجمالي الميزان خلال ٣٠ ثانية، وليس صافي الخزان</p><Curve points={points}/></>;
}

function Editor({bin,edit}:{bin:number;edit:boolean}){
  const [profile,set]=useState<Profile>();
  const [msg,say]=useState('');
  const [busy,lock]=useState(false);
  const [revision,bump]=useState(0);
  useEffect(()=>{apiGet<Profile>(`/api/s7/flight/${bin}`).then(set).catch(e=>say(e.message))},[bin]);
  const state=profile?.state, last=state?.last;
  const key={bin,material:profile?.material};
  async function post(action:string,payload:object){
    lock(true);say('');
    try{
      const updated=await apiPost<Profile['state']>(`/api/s7/flight/${action}`,payload);
      set({...profile!,state:updated});bump(i=>i+1);say('تم الحفظ للمراجعة فقط');
    }catch(e){say((e as Error).message)}finally{lock(false)}
  }
  return <div className="space-y-3">
    <p role="status" className="text-amber-200">{msg}</p>
    {profile && !profile.material && <p>الخزان غير مخصص · اربط الخامة من إعداد الصوامع</p>}
    {profile?.material && <>
      <b>{profile.name} · كود الربط {profile.material} · الأوزان بالجرام</b>
      {state && <p className="text-cyan-200">التعلم {state.config.enabled?'مفعّل':'متوقف'} · التقدير {state.estimate} · الجرعات المقبولة {state.count} · متوسط الخطأ المطلق {state.count?(state.absolute/state.count).toFixed(1):'—'} · آخر تسلسل {state.sequence}</p>}
      {last && <><p>الهدف {last.target} · الفعلي {last.actual} · الطاير المرصود {last.observed} · الخطأ {last.error} · التعويض المستخدم {last.used}</p><Curve last={last} config={state?.config} points={last.samples}/></>}
      {edit && <form key={revision} onSubmit={e=>{
        e.preventDefault();const form=new FormData(e.currentTarget);
        if(state && !confirm('تغيير القيم الرقمية يبدأ سجل تعلم جديد. حفظ؟'))return;
        post('settings',{...key,enabled:form.has('enabled'),...Object.fromEntries(Object.keys(fields).map(k=>[k,Number(form.get(k))]))});
      }}><fieldset disabled={busy} className="space-y-3">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">{(Object.keys(fields) as (keyof typeof fields)[]).map(k=><label key={k}>{fields[k]}<input className="w-full rounded bg-slate-950 p-2" type="number" required min={k==='initial'?0:1} name={k} defaultValue={state?.config[k]??(k==='division'?200:undefined)}/></label>)}</div>
        <label><input type="checkbox" name="enabled" defaultChecked={state?.config.enabled}/> تعلم من سجلات المراجعة</label>
        <div className="flex gap-3 flex-wrap items-center">
          <button className="hmi-btn hmi-btn-amber">حفظ الإعدادات</button>
          {state && <button type="button" className="hmi-btn hmi-btn-neutral" onClick={()=>confirm('تصفير تعلم هذا الخزان وهذه الخامة؟')&&post('reset',key)}>تصفير التعلم</button>}
          {state?.config.enabled && <label>استيراد جرعة JSON <input type="file" accept=".json" onChange={async e=>{
            const f=e.target.files?.[0];e.target.value='';if(!f)return;
            try{if(f.size>200000)throw Error();const data=JSON.parse(await f.text());
              if(data.bin!==bin || data.material!==key.material){say('السجل لخزان أو خامة مختلفة');return}
              await post('review',data);
            }catch{say('ملف الجرعة غير صالح')}
          }}/></label>}
        </div>
      </fieldset></form>}
    </>}
  </div>;
}

export function FlightPanel({weight,edit}:{weight?:number|null;edit:boolean}){
  const [bin,select]=useState(1);
  return <div className="grid gap-4 lg:grid-cols-2">
    <div><LiveCurve weight={weight}/><p className="text-amber-200">التعلم من السجلات المستوردة فقط. لا تُرسل القيم إلى PLC.</p></div>
    <div><div className="flex gap-1 flex-wrap mb-2" dir="ltr">{Array.from({length:10},(_,i)=><button key={i} className={`hmi-btn ${i+1===bin?'hmi-btn-amber':'hmi-btn-neutral'}`} onClick={()=>select(i+1)}>TK{i+1}</button>)}</div>
      <Editor key={bin} bin={bin} edit={edit}/></div>
  </div>;
}
