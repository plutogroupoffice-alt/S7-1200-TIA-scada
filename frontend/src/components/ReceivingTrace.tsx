import {chargeGate,chargeSourceName,receivingPoints} from './LineReview';
import type {ChargeRoute} from './LineStream';
import type {ImageBits} from './S7Synoptic';

// ---------- مرحلة الاستقبال من ChargeStep، وليست إثبات حركة ----------
const chargeSteps:Readonly<Record<number,string>> = {
  10:'أمر بوابة الخزان · PLC لم ينتقل إلى مرحلة التغذية بعد',
  20:'أمر بريمة التوزيع',
  30:'أمر ساقية ٣',
  40:'أمر المجرشة · انتظار الفيدر',
  50:'أمر الفيدر',
  60:'أمر توجيه G1 · PLC لم ينتقل إلى مرحلة التغذية التالية',
  70:'أمر ساقية التغذية · انتظار بريمة الاستقبال',
  80:'التسلسل وصل إلى بريمة الاستقبال',
  90:'تسلسل المسار معلّق جزئيًا · راجع الأوفرلود وأوامر الخرج',
  95:'مسار الشحن متوقف مؤقتًا · اضغط «بدء شحن» للاستكمال',
  100:'PLC ألغى المسار · راجع شروط الشحن قبل إعادة الطلب',
};

// ---------- قراءة %Q و%I كلٌّ على حدة من صورة PLC الحالية ----------
const bit=(value:boolean|undefined)=>value===true?'1':value===false?'0':'—';

export function ReceivingBits({route,image}:{route:ChargeRoute;image?:ImageBits}){
  return <ul aria-label="إشارات مسار الشحن" className="grid gap-1.5 grid-cols-[repeat(auto-fit,minmax(106px,1fr))]">
    {receivingPoints(route).map(({name,q,i})=>{
      const output=image?.[q], trip=i?image?.[i]:undefined;
      const state=trip===true?'trip':output===undefined || (i && trip===undefined)?'unknown':output?'on':'off';
      const color={trip:'border-rose-800 text-rose-200',on:'border-emerald-700 text-emerald-200',
        off:'border-slate-700 text-slate-200',unknown:'border-amber-800 text-amber-200'}[state];
      return <li key={q} data-receiving-point={q} data-signal-state={state} className={`rounded-md border bg-slate-950/70 px-2 py-1 ${color}`}>
        <strong className="block">{name}</strong>
        <bdi dir="ltr" className="block font-mono">{q} = {bit(output)}</bdi>
        {i && <span className="block"><bdi dir="ltr" className="font-mono">{i} = {bit(trip)}</bdi>{trip===true?' · أوفرلود':''}</span>}
      </li>;
    })}
  </ul>;
}

export function ReceivingTrace({route,step,image,stale=false}:{route:ChargeRoute;step?:number;image:ImageBits;stale?:boolean}){
  return <section dir="rtl" aria-label="متابعة مسار الشحن" className="space-y-2 border-b border-sky-900 bg-[#0a1c2b] px-4 py-2.5 text-xs">
    <div role="status" data-charge-status={step??0} className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <strong className="text-sm text-sky-200">خزان {route.tank} · {chargeSourceName(route.source)} · <bdi>G{chargeGate(route)}</bdi>{route.grind?' · جرش':''}</strong>
      {step!==undefined && <b className="rounded border border-sky-800 px-1.5 py-0.5 text-sky-200">مرحلة <bdi>{step}</bdi></b>}
      <b className={`whitespace-nowrap transition-opacity duration-300 ${stale?'text-amber-300 opacity-100':'opacity-0 select-none pointer-events-none'}`} aria-hidden={!stale}>
        {stale?'آخر مسار ومرحلة مقروءين · ليست حالة حية':'\u00a0'}
      </b>
      <span className={step===90||step===100?'text-amber-300':'text-slate-200'}>{chargeSteps[step??0]??'لم يبلّغ PLC بمرحلة الشحن بعد'}</span>
    </div>
    <ReceivingBits route={route} image={image}/>
    <p className="text-slate-300">الإطار السماوي يبيّن اختيار PLC. الألوان والحركة تعرض أوامر المخارج وقراءات الأوفرلود فقط؛ لا تؤكد وضع البوابة أو حركة الخامة أو مستوى الامتلاء.</p>
  </section>;
}
