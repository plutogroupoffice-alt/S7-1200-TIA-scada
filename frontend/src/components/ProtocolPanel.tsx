import {useEffect, useState, type ReactNode} from 'react';
import {apiGet, apiPost} from '../api';

type Profile = {enabled:boolean; ip:string; port:number; rack:number; slot:number};
type Signals = {motor:boolean; sensor:boolean};
const path = '/api/plc/s7/';

export default function ProtocolPanel({allowed, control, children, saveKinco, advanced}: {
  allowed:boolean; control:boolean; children:(submit:()=>Promise<void>, inactive:boolean)=>ReactNode; saveKinco:()=>Promise<void>; advanced:ReactNode;
}) {
  const [saved, save] = useState<Profile>();
  const [draft, edit] = useState<Profile>();
  const [test, show] = useState(false);
  const [signals, update] = useState<Signals>();
  const [error, report] = useState('');
  const [busy, wait] = useState(false);
  useEffect(() => {
    if (allowed) apiGet<Profile>(path+'profile').then(p=>{save(p); edit(p)}).catch(e=>report(String(e)));
  }, [allowed]);
  useEffect(() => {
    if (!test || !saved?.enabled || JSON.stringify(saved)!==JSON.stringify(draft) || busy) return;
    let live = true;
    let timer:number;
    async function poll() {
      try {
        const res = await apiPost<Signals>(path+'status', saved);
        if (live) {update(res); report('')}
      } catch(e) {if(live){update(undefined); report(String(e))}}
      if(live) timer = window.setTimeout(poll, 300);
    }
    poll();
    return ()=>{live=false; clearTimeout(timer)};
  }, [saved,draft,test,busy]);
  if(!allowed) return <>{advanced}</>;
  if(!draft || !saved) return <>{error || 'جارٍ تحميل إعدادات الاتصال…'}</>;
  const switching = saved.enabled !== draft.enabled;
  const dirty = switching || (['ip','port','rack','slot'] as const).some(k=>draft[k]!==saved[k]);
  async function activate(){
    if(!draft || !saved || busy) return;
    if(!confirm('تطبيق الإعدادات وفصل الاتصال الحالي؟ تأكد من توقف الخط.')) return;
    wait(true);
    try {
      if(!draft.enabled) await saveKinco();
      const p=await apiPost<Profile>(path+'profile',draft);
      save(p); edit(p); report(''); update(undefined);
      window.dispatchEvent(new Event('plc-profile-changed'));
    } catch(e){report(String(e))} finally{wait(false)}
  }
  return <>
    <section className="scada-panel p-4 space-y-3" dir="rtl">
      <div className="flex flex-wrap gap-3 items-center">
        <button className={'ui-tab '+(!test?'ui-tab-active':'')} disabled={busy} onClick={()=>{show(false);report('')}}>إعدادات الاتصال · PLC / Protocol</button>
        <button className={'ui-tab '+(test?'ui-tab-active':'')} disabled={busy} onClick={()=>{if(!test){update(undefined);show(true)}}}>اختبار الاتصال (Communication Test)</button>
        <strong dir="ltr">Active: {saved.enabled ? 'Siemens S7-1200' : 'Kinco K606'}</strong>
        {dirty && <span className="text-amber-300">تغييرات غير محفوظة · الاتصال الحالي لم يتغير</span>}
      </div>
      {!test ? <form dir="ltr" className="flex flex-wrap gap-3 items-end" onSubmit={e=>{e.preventDefault();activate()}}>
        <select disabled={busy} className="bg-slate-800 p-2" value={Number(draft.enabled)} onChange={e=>edit({...saved,enabled:e.target.value==='1'})}>
          <option value="0">Kinco K606 (Modbus TCP)</option><option value="1">Siemens S7-1200 (S7 Protocol)</option>
        </select>
        {draft.enabled && (['ip','port','rack','slot'] as const).map(k=><label key={k}>{k.toUpperCase()}
          <input disabled={busy} required className="block bg-slate-800 p-2 w-36" type={k==='ip'?'text':'number'} value={draft[k]} onChange={e=>edit({...draft,[k]:k==='ip'?e.target.value:Number(e.target.value)})}/>
        </label>)}
        {draft.enabled && <button disabled={busy} className="bg-cyan-700 rounded p-2">حفظ وتفعيل</button>}
        {dirty && <button type="button" disabled={busy} className="ui-tab" onClick={()=>{edit(saved);report('')}}>إلغاء التغييرات</button>}
      </form> : !saved.enabled || dirty ? <p>اختر Siemens S7-1200 واضغط حفظ وتفعيل أولاً. فحوصات كينكو متاحة في إعدادات الاتصال.</p> : <div className="space-y-3" dir="ltr">
        <strong className={signals?'text-green-400':'text-red-400'}>{signals?'Connected':'Disconnected / Error'}</strong>
        <div className="flex flex-wrap gap-3">{(['motor','sensor'] as const).map(k=><span key={k} className={'rounded p-2 '+(signals?.[k]?'bg-green-700':'bg-slate-600')}>
          ● {k==='motor'?'Q0.0':'I0.0 / Emergency_OK'} · {!signals?'—':signals[k]?'Active':'Inactive'}</span>)}</div>
      </div>}
      {error && <p className="text-red-400">{error}</p>}
      {!test && !draft.enabled && <fieldset disabled={busy}>{children(activate,switching)}</fieldset>}
    </section>
    {!test && !draft.enabled && !saved.enabled && <details className="space-y-3"><summary className="cursor-pointer">خيارات كينكو المتقدمة ومعايرة الحساسات وماسح الشبكة</summary>{advanced}</details>}
  </>;
}
