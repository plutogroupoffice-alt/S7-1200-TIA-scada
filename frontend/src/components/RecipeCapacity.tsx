import React from 'react';

export const MAX_PER_GROUP = 10;
type Row = {enabled:boolean; manual:boolean; oil:boolean; kg:string};
export function recipeCapacity(rows: Row[]) {
  const silo = rows.filter(r=>r.enabled && !r.oil && !r.manual);
  const manual = rows.filter(r=>r.enabled && !r.oil && r.manual);
  const sum = (group: Row[]) => group.reduce((kg,r)=>kg + Math.max(0,Number(r.kg)||0),0);
  const error = silo.length>MAX_PER_GROUP ? 'الحد الأقصى 10 خامات للخزانات' :
    manual.length>MAX_PER_GROUP ? 'الحد الأقصى 10 إضافات يدوية' :
    !silo.length ? 'أضف خامة واحدة على الأقل للخزانات' : !manual.length ? 'أضف إضافة يدوية واحدة على الأقل' : '';
  return {silo:silo.length, manual:manual.length, siloKg:sum(silo), manualKg:sum(manual), error};
}

export function RecipeCapacity({counts}:{counts:ReturnType<typeof recipeCapacity>}){
  return <div aria-live="polite" className="grid gap-2 sm:grid-cols-2">
    {(['silo','manual'] as const).map(key=>{
      const count=counts[key];
      const tone=count>MAX_PER_GROUP?'#ff8585':key==='silo'?'#56d6ee':'#f6bb63';
      return <div key={key} className="rounded-xl px-3 py-2 border border-slate-600/50 bg-slate-950/40">
        <div className="flex items-center justify-between gap-2 text-xs font-bold">
          <span style={{color:tone}}>{key==='silo'?'خامات الخزانات':'الإضافات اليدوية'}</span>
          <span className="text-slate-200">{Number(counts[`${key}Kg`].toFixed(3))} كجم</span>
          <bdi dir="ltr" style={{color:tone}}>{count} / {MAX_PER_GROUP}</bdi>
        </div>
        <div className="flex gap-1 mt-2" aria-hidden>{Array.from({length:MAX_PER_GROUP},(_,i)=>
          <span key={i} className="flex-1 rounded-sm h-1.5 transition-colors" style={{background:i<count?tone:'#34465b'}}/>)}</div>
      </div>;
    })}
    {counts.error && <div role="alert" className="col-span-full text-xs text-amber-300">{counts.error}</div>}
  </div>;
}
