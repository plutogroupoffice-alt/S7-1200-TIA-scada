import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import type {LineQuality} from '../src/components/LineStream';
import {S7Synoptic} from '../src/components/S7Synoptic';
import {LineKeypad} from '../src/components/LineKeypad';
import {addresses,receivingPoints} from '../src/components/LineReview';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {JSDOM} from 'jsdom';

test('F1 machinery animation follows healthy live Q and leaves unmapped oil pump uncommanded',()=>{
  const image:Record<string,boolean>=Object.fromEntries(Object.values(addresses).map(address=>[address,false]));
  for(const name of ['mix_2','srw_7','saq_5','mill_2','BLAWER','vaib_1'])image[addresses[name.toLowerCase()]]=true;
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={image}/>)).window.document;
  assert.ok(doc.querySelector('[data-q="%Q5.2"] .anim-ribbon-mix'));
  assert.ok(doc.querySelector('[data-q="%Q5.3"] .anim-auger-compact'));
  assert.ok(doc.querySelector('[data-q="%Q5.4"] .anim-buckets-up'));
  assert.ok(doc.querySelector('[data-q="%Q5.0"] [data-machine-art="hammer-mill"] .anim-gear-cw'));
  assert.ok(doc.querySelector('[data-q="%Q8.0"] [data-machine-art="centrifugal-blower"] .anim-gear-cw'));
  assert.ok(doc.querySelector('[data-q="%Q4.7"] .anim-screen-vibe'));   // الغربال يهتز أثناء التشغيل
  const stopped=new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={Object.fromEntries(Object.values(addresses).map(address=>[address,false]))}/>)).window.document;
  assert.equal(stopped.querySelector('[data-q="%Q4.7"] .anim-screen-vibe'),null);
  const oil=doc.querySelector('[data-equipment="oil-pump-unmapped"]')!;
  assert.match(oil.textContent!,/غير مربوطة/);
  assert.equal(oil.querySelector('.anim-gear-cw, .anim-gear-ccw'),null);
});

test('F1 marks the screw-to-bin route only when source and gate Q are active and healthy',()=>{
  const blank:Record<string,boolean>=Object.fromEntries(Object.values(addresses).map(address=>[address,false]));
  const route='srw_2-to-tk_1';
  const render=(image:Record<string,boolean>)=>new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={image}/>)).window.document;
  const gated={...blank,[addresses.gt_2]:true};
  assert.equal(render(gated).querySelector(`[data-flow-route="${route}"] .pipe-flow-grain`),null);
  // The gate has a command bit only; no gate feedback is needed to show it.
  const transfer={...gated,[addresses.srw_2]:true,[addresses.srw_2_ov]:false};
  assert.ok(render(transfer).querySelector(`[data-flow-route="${route}"] .pipe-flow-grain`));
  const tripped={...transfer,[addresses.srw_2_ov]:true};
  assert.equal(render(tripped).querySelector(`[data-flow-route="${route}"] .pipe-flow-grain`),null);
});

test('receiving trace resolves the existing I/O addresses for all 18 route choices',()=>{
  for(let tank=1;tank<=6;tank++){
    const gateQ=(offset:number)=>`%Q${6+Math.floor(offset/8)}.${offset%8}`;
    const coarse=receivingPoints({tank,source:1,grind:true});
    const fine=receivingPoints({tank,source:1,grind:false});
    const noodle=receivingPoints({tank,source:4,grind:false});
    assert.deepEqual(coarse.map(p=>p.q),[gateQ(tank),'%Q2.2','%Q4.3','%Q4.0','%Q4.1','%Q6.0','%Q2.1','%Q2.0']);
    assert.deepEqual(coarse.map(p=>p.i),[undefined,'%I2.2','%I3.0','%I2.6','%I4.3',undefined,'%I2.1','%I2.0']);
    assert.deepEqual(fine.map(p=>p.q),[gateQ(tank),'%Q2.2','%Q6.0','%Q2.1','%Q2.0']);
    assert.deepEqual(noodle.map(p=>p.q),[gateQ(tank+6),'%Q2.3','%Q2.4','%Q2.5']);
  }
});

test('F1 distinguishes selected branch, live Q, overload, and lost readback',()=>{
  const charge={tank:3,source:1 as const,grind:true};
  const gate='[data-flow-route="srw_2-to-tk_3"]';
  const render=(image:Record<string,boolean>,quality:LineQuality='LIVE',step=10)=>new JSDOM(renderToStaticMarkup(
    <S7Synoptic image={image} quality={quality} charge={charge} chargeStep={step}/>,
  )).window.document;
  const gated={'%Q6.3':true,'%Q2.2':false,'%I2.2':false};
  const off=render(gated);
  assert.equal(off.querySelectorAll('[data-selected-route]').length,1);
  assert.ok(off.querySelector(gate+'[data-selected-route]'));
  assert.equal(off.querySelector(gate+' .pipe-flow-grain'),null);
  assert.match(off.querySelector('[data-charge-status="10"]')!.textContent!,/أمر بوابة الخزان/);
  assert.match(off.querySelector('.scada-event-bar')!.textContent!,/خزان 3.*G4/);

  const running={...gated,'%Q2.2':true};
  assert.ok(render(running).querySelector(gate+' .pipe-flow-grain'));
  const tripped=render({...running,'%I2.2':true},'LIVE',90);
  assert.equal(tripped.querySelector(gate+' .pipe-flow-grain'),null);
  assert.ok(tripped.querySelector('[data-charge-status="90"]'));
  assert.match(tripped.querySelector('.scada-alarm-bar')!.textContent!,/أوفرلود في بريمة 2/);

  const stale=render(running,'STALE');
  assert.ok(stale.querySelector(gate+'[data-selected-route]'));
  assert.ok(stale.querySelector('[data-quality=STALE] '+gate+' .pipe-flow-grain'));
  assert.match(stale.querySelector('[data-charge-status]')!.textContent!,/ليست حالة حية/);
});

test('F1 covers exactly the physical I/O image; fault takes priority over run',async()=>{
    const image:Record<string,boolean>={};
    for(const [prefix,n] of [['I',32],['Q',49]] as const){
      for(let j=0;j<n;j++) image[`%${prefix}${2+Math.floor(j/8)}.${j%8}`]=false;
    }
    image['%Q8.4']=false;
    delete image['%Q4.2'];
    delete image['%I2.7'];
    image['%Q4.1']=image['%I4.3']=image['%Q8.0']=true;
    const render=(data?:typeof image)=>new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={data} toggle={()=>{}}/>)).window.document;
    const doc=render(image);
    assert.equal(doc.querySelectorAll("[data-meter]").length,21);
    assert.equal(doc.querySelectorAll("[data-meter] polygon").length,0); // قيم الخزانات نصية واضحة بلا نوافذ LED سوداء
    assert.doesNotMatch(doc.body.textContent!,/صويا|إندومي|جلوتين/);
    const tags=[...doc.querySelectorAll('[data-q]')].flatMap(el=>[el.getAttribute('data-q'),el.getAttribute('data-i')].filter(Boolean));
    assert.deepEqual(tags.sort(),Object.keys(image).sort());
    assert.match(doc.querySelector('[data-q="%Q4.1"] title')!.textContent!,/أوفرلود/);
    assert.match(doc.querySelector('[data-q="%Q8.0"] title')!.textContent!,/خرج مفعّل/);
    assert.match(doc.querySelector('[data-q="%Q3.7"] title')!.textContent!,/خرج غير مفعّل/);
    assert.equal(render().querySelectorAll('[data-q][role=button]').length,49);

});

test('click requests the inverse of Q, not local optimistic state',async()=>{
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const calls:unknown[]=[];
  try {
    for(const [on,trip] of [[false,false],[true,false],[false,true]]){
      await React.act(async()=>root.render(<S7Synoptic quality="LIVE" image={{'%Q4.1':on,'%I4.3':trip}} toggle={(q,v)=>calls.push([q,v])}/>));
      await React.act(async()=>{w.document.querySelector('[data-q="%Q4.1"]')!.dispatchEvent(new w.MouseEvent('click',{bubbles:true}))});
    }
    assert.deepEqual(calls,[['%Q4.1',true],['%Q4.1',false]]);
  } finally {await React.act(async()=>root.unmount());w.close()}
});

test('F1 keypad is docked left and contains the line-order tools under the controls',()=>{
  const html=renderToStaticMarkup(<LineKeypad bounds={{current:null}} full={false} expand={()=>{}} result="" stages={<div data-stage-buttons="true">أزرار المراحل</div>} tools={<div data-line-tools="true">بيانات الباتشة</div>}><div data-synoptic="true">المخطط</div></LineKeypad>);
  const doc=new JSDOM(html).window.document;
  const layout=doc.querySelector('[dir="ltr"]')!;
  assert.ok(layout.querySelector('aside'));
  assert.ok(layout.querySelector('aside [data-stage-buttons="true"]'));
  assert.ok(layout.querySelector('aside [data-line-tools="true"]'));
  assert.ok(layout.querySelector('[data-synoptic="true"]'));
  assert.equal(layout.getAttribute('dir'),'ltr');
});

test('F1 keypad auto-hides at the side in fullscreen with a hover strip at the edge',()=>{
  const html=renderToStaticMarkup(<LineKeypad bounds={{current:null}} full expand={()=>{}} result=""><div data-synoptic="true">المخطط</div></LineKeypad>);
  const doc=new JSDOM(html).window.document;
  const aside=doc.querySelector('aside')!;
  assert.ok(aside.className.includes('fixed'));
  assert.ok(aside.className.includes('-translate-x-full'));   // مختفية في الجنب افتراضيًا
  assert.ok(doc.querySelector('[data-keypad-strip="true"]')!.className.includes('w-[26px]')); // شريط حافة واسع لإظهارها بالماوس فورًا
});

test('F1 names the auto mode أوتوماتيك on its switch and active indicator',()=>{
  const html=renderToStaticMarkup(<LineKeypad bounds={{current:null}} full={false} expand={()=>{}} mode={2} result=""><div/></LineKeypad>);
  const doc=new JSDOM(html).window.document;
  const selected=doc.querySelector('[role=group] button[aria-pressed=true]');
  assert.equal(selected?.textContent?.trim(),'أوتوماتيك');
  assert.match(doc.body.textContent!,/أوتوماتيك ●/);
  assert.doesNotMatch(doc.body.textContent!,/مراجعة أوتو|أوتوماتيكي/);
});

test('line fullscreen fallback opens and closes without changing hardware state',async()=>{
  const {default:LiveLine}=await import('../src/components/LiveLine');
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  try {
    await React.act(async()=>root.render(<LiveLine control={false} notify={()=>{}}/>));
    function checkSinglePanel(){
      const text=w.document.body.textContent!;
      assert.equal(text.split('لوحة مفاتيح التشغيل الرئيسية').length,2);
      assert.equal(text.split('كتم السارينة').length,2);
      assert.equal(w.document.querySelectorAll('[data-q]').length,49);
      const ids=Array.from(w.document.querySelectorAll('svg [id]'),el=>el.id);
      assert.equal(ids.length,new Set(ids).size);
    }
    checkSinglePanel();
    const button=()=>w.document.querySelector<HTMLButtonElement>('button:not(:disabled)')!;
    await React.act(async()=>button().click());
    checkSinglePanel();
    assert.match(button().textContent!,/خروج/);
    await React.act(async()=>w.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape'})));
    assert.equal(button().textContent,'ملء الشاشة');
  } finally {await React.act(async()=>root.unmount());w.close()}
});

test('CW alone displays live hundredths and drops invalid data',()=>{
  for(const value of [39.62,0,-1.05,1500,null]){
    const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic weightKg={value}/>)).window.document;
    const meter=doc.querySelector('[data-meter="الوزن الحي CW"]')!;
    assert.equal(meter.querySelector("title")?.textContent,`الوزن الحي CW · كجم · ${value===null?"---":value.toFixed(2)}`);
    assert.equal(doc.querySelectorAll('[data-meter] circle').length,0);
  }
});

test('fixed path diagnostic requires both actual Q states',async()=>{
  const {sequenceIssues}=await import('../src/components/LineReview');
  assert.deepEqual(sequenceIssues({'%Q2.0':true}),[]);
  assert.deepEqual(sequenceIssues({'%Q2.0':true,'%Q2.1':false}),['%Q2.0 ON / %Q2.1 OFF']);
  assert.deepEqual(sequenceIssues({'%Q2.0':true,'%Q2.1':true}),[]);
});

test('S7 order assigns planned kilograms only to blue target meters',()=>{
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic targets={[null,150,300]}/>)).window.document;
  const meters=doc.querySelectorAll('[data-meter]');
  assert.match(meters[2].textContent!,/150\.00/);
  assert.match(meters[4].textContent!,/300\.00/);
  assert.equal(doc.querySelectorAll('[data-meter] circle').length,0);
});

test('S7 synoptic dose meters show live target and actual per tank',()=>{
  const dose={net_g:45000,actual_g:[12500,0,0,0,0,0,0,0,0,0],error_g:[0,0,0,0,0,0,0,0,0,0],
    flight_g:[1250,0,0,0,0,0,0,0,0,0],learned_g:[1100,0,0,0,0,0,0,0,0,0],
    medium_g:[30000,0,0,0,0,0,0,0,0,0],slow_g:[5000,0,0,0,0,0,0,0,0,0]};
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic targets={[150]} dose={dose}/>)).window.document;
  const meters=doc.querySelectorAll('[data-meter]');
  assert.match(meters[0].textContent!,/150\.00/);  // المطلوب
  assert.match(meters[1].textContent!,/12\.50/);   // الفعلي من DOS1
  assert.doesNotMatch(doc.body.textContent!,/الطاير/);
});

import {BatchSheet,DosePlanPanel} from '../src/components/OrderDesk';
test('batch review keeps unused silos blank and additives separate',()=>{
  const html=renderToStaticMarkup(<BatchSheet data={{number:'WO9',targets:[null,150],names:[null,'صويا'],remaining:3,manual:[{name:'ملح',kg:5}]}}/>);
  assert.match(html,/150.00 kg/);
  assert.match(html,/المتبقي 3/);
  assert.match(html,/ملح /);
  assert.doesNotMatch(html,/تفريغ الشحنة/);
});

test('dose plan panel lists recipe targets, live dosing values and inverter speeds per tank',()=>{
  const dose={net_g:45000,actual_g:[45000,0,0,0,0,0,0,0,0,0],error_g:[-50,0,0,0,0,0,0,0,0,0],
    flight_g:[1250,0,0,0,0,0,0,0,0,0],learned_g:[1100,0,0,0,0,0,0,0,0,0],
    medium_g:[30000,0,0,0,0,0,0,0,0,0],slow_g:[5000,0,0,0,0,0,0,0,0,0]};
  const doc=new JSDOM(renderToStaticMarkup(<DosePlanPanel
    order={{number:'WO-7',recipe:'علف تسمين',batch:500,targets:[150,null],names:['كسب فول صويا 46%','ذرة صفراء']}}
    dose={dose} tk={1} speed={2}/>)).window.document;
  const text=doc.body.textContent!;
  assert.match(text,/تنسيب أمر التشغيل على الخزانات العشرة/);
  assert.match(text,/WO-7/);
  assert.match(text,/كسب فول صويا 46%/);
  assert.match(text,/ذرة صفراء · ليست في التركيبة/);
  assert.match(text,/150\.00/);       // مطلوب الخزان الأول من التركيبة
  assert.match(text,/45\.00/);        // فعلي DOS1
  assert.match(text,/1\.25/);         // طاير مطبّق
  assert.match(text,/1\.10/);         // طاير متعلّم
  assert.match(text,/30\.00/);        // عتبة المتوسطة
  assert.match(text,/5\.00/);         // عتبة البطيئة
  assert.match(text,/السرعة متوسطة \(٢\)/);  // سرعة الخزان النشط الحالي
  assert.match(text,/صافي الباتشة الحالية من PLC: 45\.00 كجم/);
  // من غير DOS1: المطلوب والخامات من السيستم يظهروا مع تنبيه القراءة الحية
  const stale=new JSDOM(renderToStaticMarkup(<DosePlanPanel
    order={{number:'WO-7',targets:[150],names:['كسب فول صويا 46%']}}/>)).window.document;
  assert.match(stale.body.textContent!,/قراءة التنسيب الحية من PLC \(DOS1\) غير متاحة/);
  assert.match(stale.body.textContent!,/150\.00/);
});

test('F1 distinguishes overload, Q and missing quality without motor feedback',()=>{
  const render=(quality:LineQuality,image?:Record<string,boolean>)=>new JSDOM(renderToStaticMarkup(<S7Synoptic quality={quality} image={image}/>)).window.document;
  for(const [quality,on,trip,state,color] of [
    ['LIVE',true,true,'OVERLOAD_INPUT','#881337'],['LIVE',true,false,'OUTPUT_ON','#064e3b'],
    ['LIVE',false,false,'OUTPUT_OFF','#081523'],['STALE',true,false,'STALE','#064e3b'],
    ['DISCONNECTED',undefined,undefined,'DISCONNECTED','#081523'],
  ] as const){
    const doc=render(quality,on===undefined || trip===undefined?undefined:{'%Q2.0':on,'%I2.0':trip});
    const machine=doc.querySelector('[data-q="%Q2.0"]')!;
    assert.equal(machine.getAttribute('data-state'),state);
    assert.equal(machine.querySelector('.s7-caption rect')?.getAttribute('fill'),color);
    if(quality==='STALE')assert.match(machine.querySelector('title')!.textContent!,/آخر قراءة/);
    if(quality==='DISCONNECTED')assert.equal(machine.querySelector('.s7-caption circle')?.getAttribute('fill'),'#fbbf24');
    assert.doesNotMatch(doc.body.textContent!,/RUNNING/);
  }
});

test('F1 mapped overloads stay red after Q drops and clear to idle',()=>{
  const outputs=Object.entries(addresses).filter(([,a])=>a.startsWith('%Q'));
  const pairs=outputs.filter(([tag])=>addresses[tag+'_ov']);
  assert.equal(pairs.length,31);
  assert.equal(addresses.srw_1,'%Q2.0');
  assert.equal(addresses.srw_1_ov,'%I2.0');
  for(const [on,trip] of [[true,false],[true,true],[false,true],[false,false]]){
    const image=Object.fromEntries(Object.values(addresses).map(a=>[a,a.startsWith('%Q')?on:trip]));
    const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={image}/>)).window.document;
    for(const [tag,q] of outputs){
      const machine=doc.querySelector(`[data-q="${q}"]`)!;
      const input=addresses[tag+'_ov'];
      assert.equal(machine.getAttribute('data-i'),input??null);
      const color=input && trip?'#881337':on?(tag==='sarena'?'#7f1d1d':tag==='q_siren_2'?'#78350f':'#064e3b'):'#081523';
      const floatGate=/^gt_(\d+)$/.test(tag)&&Number(tag.slice(3))>=2&&Number(tag.slice(3))<=13;
      if(floatGate)assert.equal(machine.querySelector('.s7-caption rect'),null,tag);
      else assert.equal(machine.querySelector('.s7-caption rect')?.getAttribute('fill'),color,tag);
    }
  }
});

test('F1 uses one reference gate per Q, without assumed position signals',()=>{
  for(const quality of ['DISCONNECTED','STALE','LIVE'] as const){
    const hasImage=quality!=='DISCONNECTED';
    const image=hasImage?Object.fromEntries(Array.from({length:16},(_,i)=>[addresses[`gt_${i+1}`],i%2===0])):undefined;
    const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic image={image} quality={quality}/>)).window.document;
    assert.equal(doc.querySelectorAll('[data-gate]').length,16);
    for(let n=1;n<=16;n++){
      const gate=doc.querySelector(`[data-q="${addresses[`gt_${n}`]}"] [data-gate]`)!;
      assert.equal(gate.getAttribute('data-gate'),(n===14||n===15)?'flap':'slide');
      const blade=gate.querySelector('rect[visibility]')!;
      assert.equal(blade.getAttribute('visibility'),hasImage?'visible':'hidden');
      if(hasImage)assert.equal(blade.getAttribute('fill'),n%2?'#22C55E':((n===14||n===15)?'#475569':'#F59E0B'));
    }
  }
});

test('F1 pinned inspector follows current readings and tag display never issues a command',async()=>{
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const calls:string[]=[];
  const render=(quality:LineQuality,trip:boolean)=>React.act(async()=>root.render(<S7Synoptic quality={quality} image={{'%Q2.0':!trip,'%I2.0':trip}} canToggleTags toggle={q=>calls.push(q)}/>));
  const click=(selector:string)=>React.act(async()=>{w.document.querySelector(selector)!.dispatchEvent(new w.MouseEvent('click',{bubbles:true}))});
  try{
    await render('LIVE',false);
    await click('button[aria-pressed]');
    assert.match(w.document.querySelector('[data-q="%Q2.0"] .s7-caption')!.textContent!,/%Q2.0%I2.0/);
    assert.equal(calls.length,0);
    await click('[data-q="%Q2.0"]');
    await render('LIVE',true);
    assert.match(w.document.querySelector('[data-inspector]')!.textContent!,/أوفرلود/);
    assert.match(w.document.querySelector('.scada-alarm-bar')!.textContent!,/أوفرلود: 1/);
    await render('STALE',true);
    assert.match(w.document.querySelector('[data-inspector]')!.textContent!,/آخر قراءة · أوفرلود/);
    await click('[data-q="%Q2.0"]');
    await click('[data-inspector] button');
    assert.equal(w.document.querySelector('[data-inspector]'),null);
    assert.deepEqual(calls,['%Q2.0']);
  }finally{await React.act(async()=>root.unmount());w.close()}
});

test('F1 tag toggle and PLC addresses stay hidden without tag-toggle permission',()=>{
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={{'%Q2.0':true,'%I2.0':false}}/>)).window.document;
  assert.equal(doc.querySelector('.scada-event-bar button[aria-pressed]'),null);
  const caption=doc.querySelector('[data-q="%Q2.0"] .s7-caption')!.textContent!;
  assert.match(caption,/بريمة 1/);
  assert.equal(/%Q2\.0/.test(caption),false);
});

test('F1 elevators scale uniformly and adapt leg length to each discharge',()=>{
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic/>)).window.document;
  const lifts=[...doc.querySelectorAll('[data-lift-height]')];
  assert.equal(lifts.length,5);
  for(const lift of lifts){
    const scale=Number(lift.getAttribute('transform')!.match(/^scale\(([\d.]+)\)/)?.[1]);
    const leg=Number(lift.querySelector('rect[x="228"]')!.getAttribute('height'));
    assert.ok(Math.abs((leg+146)*scale-Number(lift.getAttribute('data-lift-height')))<.01);
    assert.ok(lift.querySelectorAll('polygon').length>12);
  }
});

test('charge dialog requires one tank and source; only corn can be ground',async()=>{
  const {ChargeDialog}=await import('../src/components/ChargeDialog');
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const routes:unknown[]=[];
  let stops=0;
  const click=(selector:string)=>React.act(async()=>w.document.querySelector<HTMLInputElement>(selector)!.click());
  try{
    await React.act(async()=>root.render(<ChargeDialog allowed pending={false} onClose={()=>{}} onStop={()=>stops++} onConfirm={x=>routes.push(x)}/>));
    assert.equal(w.document.querySelectorAll('input[name=tank]').length,6);
    assert.equal(w.document.querySelector<HTMLButtonElement>('[type=submit]')!.disabled,true);
    await click('input[name=tank][value="1"]');
    await click('input[name=source][value="1"]');
    await click('input[type=checkbox]');
    assert.match(w.document.querySelector('dialog')!.textContent!,/G2/);
    await click('[type=submit]');
    await click('input[name=source][value="4"]');
    assert.equal(w.document.querySelector('input[type=checkbox]'),null);
    assert.match(w.document.querySelector('dialog')!.textContent!,/G8/);
    await click('[type=submit]');
    await click('.hmi-btn-stop');
    assert.equal(stops,1);
    assert.deepEqual(routes,[{tank:1,source:1,grind:true},{tank:1,source:4,grind:false}]);
  }finally{await React.act(async()=>root.unmount());w.close()}
});

test('charge dialog shows the assigned material in parentheses next to each tank',async()=>{
  const {ChargeDialog}=await import('../src/components/ChargeDialog');
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const fetchOriginal=globalThis.fetch;
  globalThis.fetch=async (url:string)=>{
    if(url==='/api/plc/s7/upper-tank-materials'){
      return Response.json([
        {tank:1,material_id:7,name:'كسب فول صويا 46%',code:'SOY46'},
        {tank:2,material_id:8,name:'ذرة صفراء',code:'MAIZE'},
      ]);
    }
    return Response.json({detail:'غير متاح'},{status:503});
  };
  try{
    await React.act(async()=>root.render(<ChargeDialog allowed pending={false} target={{ip:'192.0.2.12',port:102}} onClose={()=>{}} onConfirm={()=>{}}/>));
    const text=w.document.querySelector('dialog')!.textContent!;
    assert.match(text,/خزان 1 \(كسب فول صويا 46%\)/);
    assert.match(text,/خزان 2 \(ذرة صفراء\)/);
    assert.match(text,/خزان 4/);
    assert.equal(/خزان 3 \(/.test(text),false);
    assert.match(text,/هوبر استقبال خارجي/);
    assert.match(text,/هوبر استقبال داخلي/);
    assert.doesNotMatch(text,/بريمة الذرة|بريمة الإندومي|\(1\)|\(4\)/);
  }finally{await React.act(async()=>root.unmount());globalThis.fetch=fetchOriginal;w.close()}
});

test('F1 explains visual supervision and shows the PLC rejection only after an explicit request',async()=>{
  const {default:LiveLine}=await import('../src/components/LiveLine');
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const fetchOriginal=globalThis.fetch;
  const endpoint={siemens:true,ip:'192.0.2.12',port:102};
  const sent:unknown[]=[];
  globalThis.fetch=async (url,init)=>{
    if(url==='/api/s7/line-order') return Response.json({});
    if(url==='/api/plc/s7/line-io') return Response.json({...endpoint,epoch:1,sampledAt:Date.now(),weightKg:39.62,
      image:{'%I0.0':true,'%I2.2':false,'%Q2.2':false,'%Q6.1':false},
      monitor:{lineControl:true,armed:true,mode:2,alarm:0,autoReady:false,charge:null,step:0,tk:0,speed:0},
    });
    if(url==='/api/plc/s7/upper-tank-materials'){
      return Response.json([{tank:1,material_id:7,name:'كسب فول صويا 46%',code:'SOY46'},{tank:2,material_id:8,name:'ذرة صفراء',code:'MAIZE'}]);
    }
    if(typeof url==='string' && url.startsWith('/api/plc/s7/upper-tank-settings/')){
      const tank=Number(url.split('/').pop()?.split('?')[0]);
      return Response.json({tank,material:tank===1?1:4,default_flight_g:1275});
    }
    assert.equal(url,'/api/plc/s7/line-command');
    sent.push(JSON.parse(init?.body as string));
    return Response.json({detail:'الشحن مرفوض: الخزان غير مخصّص للخامة المختارة'},{status:409});
  };
  const click=(selector:string)=>React.act(async()=>w.document.querySelector<HTMLElement>(selector)!.click());
  try{
    await React.act(async()=>root.render(<LiveLine endpoint={endpoint} control notify={()=>{}}/>));
    await React.act(async()=>{
      const picker=[...w.document.querySelectorAll('button')].find(b=>b.textContent==='بدء شحن');
      assert.ok(picker && !picker.disabled);
      picker.click();
    });
    // Linked material names float above their tanks on the synoptic.
    assert.match(w.document.querySelector('[data-material-label="1"]')!.textContent!,/كسب فول صويا 46%/);
    assert.match(w.document.querySelector('[data-material-label="2"]')!.textContent!,/ذرة صفراء/);
    assert.equal(w.document.querySelector('[data-material-label="3"]'),null);
    assert.match(w.document.querySelector('dialog')!.textContent!,/المتابعة بالنظر.*إيقاف فوري.*لا يوجد قياس أو إيقاف تلقائي حسب المستوى/);
    assert.match(w.document.querySelector('dialog')!.textContent!,/خزان 1 \(كسب فول صويا 46%\)/);
    assert.doesNotMatch(w.document.body.textContent!,/AutoHardwareReady|سماح الموقع غير جاهز/);
    assert.equal(w.document.querySelector<HTMLButtonElement>('[type=submit]')!.disabled,true);
    await click('input[name=tank][value="1"]');
    await click('input[name=source][value="1"]');
    await click('input[type=checkbox]');
    assert.deepEqual(sent,[]);
    assert.match(w.document.querySelector('dialog [data-receiving-point="%Q6.1"]')!.textContent!,/%Q6\.1 = 0/);
    assert.equal(w.document.querySelector<HTMLButtonElement>('[type=submit]')!.disabled,false);
    await click('[type=submit]');
    assert.equal(sent.length,1);
    assert.match(w.document.querySelector('dialog [role=alert]')!.textContent!,/الخزان غير مخصّص للخامة المختارة/);
    const {sampledAt,...command}=sent[0] as Record<string,unknown>;
    assert.ok(typeof sampledAt==='number');
    assert.deepEqual(command,{action:'charge',ip:endpoint.ip,port:102,epoch:1,tank:1,source:1,grind:true});
    assert.equal(w.document.querySelector('[data-selected-route], [data-charge-status]'),null);
  }finally{
    await React.act(async()=>root.unmount());
    globalThis.fetch=fetchOriginal;
    w.close();
  }
});

test('F1 stage buttons pause and resume charge and start dose-mix and grinding', {timeout:7000}, async()=>{
  const f=await mountPollingLine({order:{number:'WO-7',targets:[100,50,0,0,0,0,0,0,0,0],remaining:2}});
  const action=(index:number)=>(f.writes[index] as Record<string,unknown>).action;
  try{
    await f.render();
    await f.reply(Response.json(f.frame({armed:false})));
    // An active order does not dead-end the operator: Start stays available to re-arm.
    assert.equal(f.button('بدء التشغيل').disabled,false);
    await f.reply(Response.json(f.frame()));
    assert.equal(f.button('التشغيل ممكّن').disabled,false); // Pressable to re-attach the lease after a restart.
    await f.click(f.button('ايقاف شحن'));
    assert.equal(action(0),'chargePause');
    await f.reply(Response.json(f.frame({step:95})));
    await f.click(f.button('بدء شحن'));
    // While paused the picker reopens so the operator can choose a new tank/source
    // (PLC accepts cmd 4 during the hold) instead of resuming the old route only.
    assert.ok(f.w.document.querySelector('dialog'));
    await f.click(f.w.document.querySelector('input[name=tank][value="2"]')!);
    await f.click(f.w.document.querySelector('input[name=source][value="4"]')!);
    await React.act(async()=>f.w.document.querySelector<HTMLButtonElement>('dialog [type=submit]')!.click());
    assert.equal(action(1),'charge');
    assert.equal((f.writes[1] as Record<string,unknown>).tank,2);
    assert.equal((f.writes[1] as Record<string,unknown>).source,4);
    await f.click(f.button('بدء تنسيب وخلط'));
    assert.equal(action(2),'doseMixStart');
    await f.click(f.button('ايقاف تنسيب وخلط'));
    assert.equal(action(3),'doseMixStop');
    const pellet=f.w.document.querySelector<HTMLInputElement>('input[name=grind-destination][value=pellet]')!;
    const extruder=f.w.document.querySelector<HTMLInputElement>('input[name=grind-destination][value=extruder]')!;
    assert.ok(pellet.checked && !extruder.checked); // Default final destination: مكبس.
    await f.click(extruder);
    assert.ok(extruder.checked);
    await f.click(f.button('بدء طحن'));
    assert.equal(action(4),'grindStart');
    assert.equal((f.writes[4] as Record<string,unknown>).grind_to_extruder,true);
    await f.click(f.button('ايقاف طحن'));
    assert.equal(action(5),'grindStop');
  }finally{await f.cleanup()}
});

test('F1 renders both selected transfers, no screw 5, and named overload below the process image',()=>{
  const image=Object.fromEntries(Object.values(addresses).map(a=>[a,false]));
  for(const tag of ['srw_3','gt_8','saq_1','gt_1','saq_3','sarena','srw_2_ov'])image[addresses[tag]]=true;
  const doc=new JSDOM(renderToStaticMarkup(<S7Synoptic quality="LIVE" image={image} weightKg={39.62}/>)).window.document;
  assert.ok(doc.querySelector('[data-flow-route="saq_1-to-raw-bin"] .pipe-flow-grain'));
  assert.ok(doc.querySelector('[data-flow-route="fine-bin-to-saq_3"] .pipe-flow-grain'));
  assert.ok(doc.querySelector('[data-flow-route="saq_3-to-srw_2"] .pipe-flow-grain'));   // خرج ساقية 3 إلى بريمة 2 أثناء تشغيلها
  assert.ok(doc.querySelector('[data-flow-route="elevator-to-srw_2"] .pipe-flow-grain')); // الجذع المشترك يتدفق من ساقية 3
  assert.equal(doc.querySelector('[data-flow-route="corn-fine-bypass"] .pipe-flow-grain'),null); // مقطع ساقية 1 مطفأ لأن G1 موجّه للخام الخشن
  assert.ok(doc.querySelector('[data-flow-route="srw_3-to-tk_1"] .pipe-flow-grain'));
  assert.equal(doc.querySelector('[data-q="%Q4.2"]'),null);
  assert.match(doc.querySelector('[data-overload="%Q2.2"]')!.textContent!,/أوفرلود في بريمة 2/);
  assert.equal(doc.querySelector('[data-q="%Q5.7"] .s7-caption rect')!.getAttribute('fill'),'#7f1d1d');
  assert.match(doc.querySelector('[data-meter="الوزن الحي CW"]')!.textContent!,/39\.62/);
});

async function mountPollingLine({configureTanks=false,tankFetch,order}:{configureTanks?:boolean;tankFetch?:(url:string,init?:RequestInit)=>Response;order?:Record<string,unknown>}={}){
  const {default:LiveLine}=await import('../src/components/LiveLine');
  const {window:w}=new JSDOM('<main></main>');
  Object.assign(globalThis,{window:w,document:w.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(w.document.querySelector('main')!);
  const fetchOriginal=globalThis.fetch;
  const endpoint={siemens:true,ip:'192.168.0.1',port:102,rack:0,slot:1};
  const writes:unknown[]=[];
  type Poll={respond:(res:Response)=>void;signal:AbortSignal};
  const queued:Poll[]=[];
  let waiting:((poll:Poll)=>void)|undefined;
  globalThis.fetch=async (url,init)=>{
    if(url==='/api/s7/line-order')return Response.json(order??{});
    if(url==='/api/plc/s7/line-io')return new Promise<Response>((respond,reject)=>{
      const signal=init!.signal!;
      signal.addEventListener('abort',()=>reject(signal.reason),{once:true});
      const poll={respond,signal};
      if(waiting){waiting(poll);waiting=undefined}else queued.push(poll);
    });
    if(url==='/api/materials'){
      return Response.json([
        {id:7,code:'SOY46',name:'كسب فول صويا 46%',category_name:'خامات بروتين'},
        {id:8,code:'MAIZE',name:'ذرة صفراء',category_name:'خامات طاقة'},
        {id:9,code:'SUN36',name:'كسب عباد شمس 36%',category_name:'خامات بروتين'},
      ]);
    }
    if(url==='/api/plc/s7/upper-tank-materials'){
      return Response.json([1,2,3,4,5,6].map(tank=>({tank,material_id:tank===4?7:null,name:tank===4?'كسب فول صويا 46%':null,code:tank===4?'SOY46':null})));
    }
    if(typeof url==='string' && url.startsWith('/api/plc/s7/upper-tank-materials/')){
      const tank=Number(url.split('/').pop());
      const body=init?.body?JSON.parse(String(init.body)):undefined;
      return Response.json({tank,material_id:body?.material_id??null,name:body?.material_id===7?'كسب فول صويا 46%':null,code:body?.material_id===7?'SOY46':null});
    }
    if(typeof url==='string' && url.startsWith('/api/plc/s7/upper-tank-settings/')){
      if(tankFetch)return tankFetch(url,init);
      return Response.json({tank:Number(url.split('/').pop()?.split('?')[0]),material:0,default_flight_g:0});
    }
    assert.ok(url==='/api/plc/s7/line-command' || url==='/api/plc/s7/manual-request');
    writes.push(JSON.parse(init!.body as string));
    return Response.json({ok:true});
  };
  const render=(target={...endpoint})=>React.act(async()=>root.render(<LiveLine endpoint={target} control configureTanks={configureTanks} notify={()=>{}}/>));
  function poll(){
    return queued.length?Promise.resolve(queued.shift()!):new Promise<Poll>(resolve=>{waiting=resolve});
  }
  const reply=(res:Response)=>React.act(async()=>(await poll()).respond(res));
  const machine=(q='%Q2.0')=>w.document.querySelector(`[data-q="${q}"]`)!;
  const button=(text:string)=>[...w.document.querySelectorAll('button')].find(b=>b.textContent!.trim()===text)!;
  const click=(elm:Element)=>React.act(async()=>{elm.dispatchEvent(new w.MouseEvent('click',{bubbles:true}))});
  const quality=()=>w.document.querySelector('.s7-stage')!.getAttribute('data-quality');
  const sampledAt=Date.now()-3600_000; // Wall clocks may differ. Age is relative to the request.
  function frame({mode=2,armed=true,route=true,running=true,stamp=sampledAt,slot=1,step}:{mode?:number;armed?:boolean;route?:boolean;running?:boolean;stamp?:number;slot?:number;step?:number}={}){
    return {...endpoint,slot,epoch:98,sampledAt:stamp,ageMs:20,weightKg:39.62,
      image:{'%I0.0':true,'%I2.0':false,'%I2.1':false,'%I2.2':false,'%Q2.0':running,'%Q2.1':running,'%Q2.2':running,'%Q6.1':running},
      monitor:{lineControl:true,armed,mode,alarm:0,autoReady:false,charge:route?{tank:1,source:1,grind:true}:null,
        step:step??(route?80:0),tk:0,speed:0}};
  }
  const cleanup=async()=>{await React.act(async()=>root.unmount());globalThis.fetch=fetchOriginal;w.close()};
  return {w,endpoint,writes,render,poll,reply,machine,button,click,quality,frame,sampledAt,cleanup};
}

test('one failed F1 read keeps the same equipment, route, weight and age; Stop bypasses freshness', {timeout:7000}, async()=>{
  const f=await mountPollingLine();
  try{
    await f.render();
    assert.equal(f.quality(),'DISCONNECTED');
    assert.equal(f.machine().getAttribute('data-state'),'DISCONNECTED');
    await f.reply(Response.json(f.frame()));
    const motor=f.machine(), branch=f.w.document.querySelector('[data-selected-route]');
    const stamp=()=>f.w.document.querySelector('.s7-console time')?.getAttribute('datetime');
    const when=stamp();
    assert.equal(when,new Date(f.sampledAt).toISOString());
    assert.equal(motor.getAttribute('data-state'),'OUTPUT_ON');
    assert.equal(f.quality(),'LIVE');
    assert.ok(branch);
    // Use the actual F1 animation rules in the DOM test, without loading the app's Tailwind bundle.
    const css=readFileSync(new URL('../src/index.css',import.meta.url),'utf8');
    const rule=css.match(/\.s7-stage:is\(\[data-quality="STALE"\][^{]+\{[^}]+\}/)![0];
    const style=f.w.document.createElement('style');
    style.textContent=`.anim-auger-compact {animation-play-state:running} ${rule}`;
    f.w.document.head.append(style);
    const motion=motor.querySelector('.anim-auger-compact')!;
    assert.equal(f.w.getComputedStyle(motion).animationPlayState,'running');

    await f.reply(Response.json({detail:'one read failed'},{status:503}));
    assert.equal(f.quality(),'STALE');
    assert.equal(f.machine(),motor);
    assert.equal(f.w.document.querySelector('[data-selected-route]'),branch);
    assert.equal(stamp(),when);
    assert.equal(f.w.getComputedStyle(motion).animationPlayState,'paused');
    assert.match(f.w.document.querySelector('[data-meter="الوزن الحي CW"] title')!.textContent!,/آخر قراءة.*39\.62/);
    assert.match(f.w.document.body.textContent!,/قراءة قديمة محفوظة/);
    assert.ok(f.button('بدء التشغيل').disabled && f.button('بدء شحن').disabled);
    await f.click(motor); // Still inspectable, never a toggle while stale.
    assert.ok(f.w.document.querySelector('[data-inspector="%Q2.0"]'));
    assert.deepEqual(f.writes,[]);

    await f.reply(Response.json({...f.frame({running:false,route:false,stamp:f.sampledAt+500}),monitor:null,quality:'PARTIAL'}));
    assert.equal(f.quality(),'STALE');
    assert.equal(f.w.document.querySelector('[data-selected-route]'),branch);
    assert.equal(stamp(),when);
    assert.equal(f.button('إيقاف فوري').disabled,false);
    await f.click(f.button('إيقاف فوري'));
    const {siemens,...target}=f.endpoint;
    assert.deepEqual(f.writes,[{action:'stop',...target}]);

    await f.reply(Response.json(f.frame({armed:false,route:false,running:false,stamp:f.sampledAt+1100})));
    assert.equal(f.quality(),'LIVE');
    assert.equal(f.machine().getAttribute('data-state'),'OUTPUT_OFF');
    assert.equal(f.w.document.querySelector('[data-selected-route]'),null);
    assert.notEqual(stamp(),when);
    assert.equal(f.button('بدء التشغيل').disabled,false);
    assert.deepEqual(f.writes,[{action:'stop',...target}]); // No automatic Start or heartbeat.
  }finally{await f.cleanup()}
});

test('F1 times out a hung poll, blocks a stale manual toggle, and cannot reuse the frame for another CPU', {timeout:7000}, async()=>{
  const f=await mountPollingLine();
  try{
    await f.render();
    await f.reply(Response.json(f.frame({mode:1,route:false})));
    const motor=f.machine();
    assert.equal(f.quality(),'LIVE');
    await f.render(); // The same profile returned by /active-endpoint does not remount F1.
    assert.equal(f.machine(),motor);
    await React.act(async()=>{
      const hung=await f.poll();
      await new Promise(resolve=>hung.signal.addEventListener('abort',resolve,{once:true}));
    });
    assert.equal(f.quality(),'STALE');
    assert.equal(f.machine(),motor);
    await f.click(motor);
    assert.deepEqual(f.writes,[]);

    await f.render({...f.endpoint,slot:2}); // Same IP and port, different rack/slot identity.
    assert.equal(f.quality(),'DISCONNECTED');
    assert.equal(f.machine().getAttribute('data-state'),'DISCONNECTED');
    assert.equal(f.w.document.querySelector('.s7-console time'),null);
    await f.reply(Response.json(f.frame({mode:1,route:false}))); // Response from prior slot is unusable.
    assert.equal(f.quality(),'DISCONNECTED');
    await f.reply(Response.json(f.frame({slot:2,mode:1,route:false,armed:false,running:false})));
    assert.equal(f.quality(),'LIVE');
    assert.deepEqual(f.writes,[]);
  }finally{await f.cleanup()}
});

test('F1 distinguishes the charge request acknowledgment from the next PLC phase', {timeout:7000}, async()=>{
  const f=await mountPollingLine();
  try{
    await f.render();
    await f.reply(Response.json(f.frame({route:false,running:false})));
    await f.click(f.button('بدء شحن'));
    for(const selector of ['input[name=tank][value="1"]','input[name=source][value="1"]']){
      await f.click(f.w.document.querySelector(selector)!);
    }
    await React.act(async()=>f.w.document.querySelector<HTMLButtonElement>('dialog [type=submit]')!.click());
    assert.equal(f.writes.length,1);
    assert.match(f.w.document.body.textContent!,/قَبِل طلب المسار.*القبول ليس تأكيد تغذية/);
    assert.equal(f.w.document.querySelector('[data-charge-status]'),null);
    assert.equal(f.machine('%Q6.1').getAttribute('data-state'),'OUTPUT_OFF');

    const frame=f.frame({running:false});
    await f.reply(Response.json({...frame,image:{...frame.image,'%Q6.1':true},
      monitor:{...frame.monitor,charge:{tank:1,source:1,grind:false},step:10}}));
    const trace=f.w.document.querySelector('[data-charge-status="10"]')!;
    assert.match(trace.textContent!,/مرحلة 10.*أمر بوابة الخزان/);
    assert.equal(f.machine('%Q6.1').getAttribute('data-state'),'OUTPUT_ON');
    assert.equal(f.machine('%Q2.2').getAttribute('data-state'),'OUTPUT_OFF');
    assert.equal(f.button('بدء شحن').disabled,true);
    assert.match(f.w.document.body.textContent!,/الشحن بمتابعة المشغّل بالنظر/);
    assert.equal(f.button('إيقاف فوري').disabled,false);
    assert.equal(f.writes.length,1);
  }finally{await f.cleanup()}
});

test('F1 retains an unsent charge selection while old, and recovery does not submit it', {timeout:7000}, async()=>{
  const f=await mountPollingLine();
  try{
    await f.render();
    await f.reply(Response.json(f.frame({route:false})));
    await f.click(f.button('بدء شحن'));
    const select=(selector:string)=>f.w.document.querySelector<HTMLInputElement>(selector)!;
    await f.click(select('input[name=tank][value="3"]'));
    await f.click(select('input[name=source][value="4"]'));
    const submit=()=>f.w.document.querySelector<HTMLButtonElement>('dialog [type=submit]')!;
    assert.equal(submit().disabled,false);
    await f.reply(Response.json({detail:'STALE'},{status:504}));
    assert.equal(submit().disabled,true);
    assert.equal(select('input[name=tank][value="3"]').checked,true);
    assert.equal(select('input[name=source][value="4"]').checked,true);
    await f.reply(Response.json(f.frame({route:false,stamp:f.sampledAt+1000})));
    assert.equal(submit().disabled,false);
    assert.deepEqual(f.writes,[]);
  }finally{await f.cleanup()}
});

test('right-clicking an upper tank opens PLC settings and stores only the selected material and manual default', {timeout:7000}, async()=>{
  const requests:{url:string;method:string|undefined;body?:Record<string,unknown>}[]=[];
  let setting={material:1,default_flight_g:2500};
  const f=await mountPollingLine({configureTanks:true,tankFetch:(url,init)=>{
    const body=init?.body?JSON.parse(String(init.body)):undefined;
    requests.push({url,method:init?.method,body});
    if(init?.method==='PUT')setting=body.setting;
    return Response.json({tank:4,...setting});
  }});
  try{
    await f.render();
    await f.reply(Response.json(f.frame({armed:false,route:false,running:false})));
    const doc=f.w.document;
    assert.equal(doc.querySelectorAll('[data-upper-tank]').length,10);
    assert.ok(doc.querySelector('[data-upper-tank="7"]'));
    assert.ok(doc.querySelector('[data-upper-tank="10"]'));
    const tank=doc.querySelector('[data-upper-tank="4"]')!;
    await React.act(async()=>tank.dispatchEvent(new f.w.MouseEvent('contextmenu',{button:2,bubbles:true,cancelable:true})));
    assert.deepEqual(requests,[]); // Right-click by itself doesn't read, save, charge or toggle.
    await f.click(doc.querySelector('[role=menuitem]')!);
    assert.match(requests[0].url,/^\/api\/plc\/s7\/upper-tank-settings\/4\?ip=192\.168\.0\.1&port=102&rack=0&slot=1$/);
    assert.equal(requests[0].method,'GET');
    const form=doc.querySelector('dialog form')!;
    assert.match(doc.querySelector('dialog')!.textContent!,/إعدادات الخزان العلوي 4.*ليست القيمة المرصودة أو المحسوبة/);
    const selects=form.querySelectorAll('select');
    assert.equal(selects.length,2);
    const catalogSelect=selects[0] as HTMLSelectElement;
    assert.match(catalogSelect.textContent!,/كسب فول صويا 46%/);
    assert.match(catalogSelect.textContent!,/ذرة صفراء/);
    assert.equal(catalogSelect.value,'7');
    const select=form.querySelectorAll('select')[1] as HTMLSelectElement;
    const weight=()=>form.querySelector<HTMLInputElement>('[name="default-flight-kg"]')!;
    const submit=()=>form.querySelector<HTMLButtonElement>('[type=submit]')!;
    assert.equal(select.value,'1');assert.equal(weight().value,'2.5');assert.ok(submit().disabled);
    await React.act(async()=>{select.value='4';select.dispatchEvent(new f.w.Event('change',{bubbles:true}))});
    assert.equal(weight().value,''); // Never copy the old material's weight into the new row.
    assert.ok(submit().disabled);
    await React.act(async()=>{
      Object.getOwnPropertyDescriptor(f.w.HTMLInputElement.prototype,'value')!.set!.call(weight(),'1.375');
      weight().dispatchEvent(new f.w.Event('input',{bubbles:true}));
    });
    assert.equal(submit().disabled,false);
    await f.reply(Response.json({detail:'STALE'},{status:504}));
    assert.ok(submit().disabled);
    assert.equal(requests.length,1);
    await f.reply(Response.json(f.frame({armed:false,route:false,running:false,stamp:f.sampledAt+1000})));
    assert.equal(submit().disabled,false);
    await React.act(async()=>submit().click());
    assert.equal(requests.length,2);
    assert.deepEqual(requests[1],{method:'PUT',url:'/api/plc/s7/upper-tank-settings/4',body:{
      ip:'192.168.0.1',port:102,rack:0,slot:1,epoch:98,sampledAt:f.sampledAt+1000,
      expected:{material:1,default_flight_g:2500},setting:{material:4,default_flight_g:1375},
    }});
    assert.match(form.textContent!,/تم الحفظ وتأكيد قراءة الإعداد/);
    assert.deepEqual(f.writes,[]);
  }finally{await f.cleanup()}
});

test('upper tank keyboard settings are read-only without configuration permission', {timeout:7000}, async()=>{
  const methods:string[]=[];
  const f=await mountPollingLine({tankFetch:(_url,init)=>{
    methods.push(init!.method!);
    return Response.json({tank:1,material:0,default_flight_g:0});
  }});
  try{
    await f.render();
    await f.reply(Response.json(f.frame({armed:false,route:false,running:false})));
    const tank=f.w.document.querySelector('[data-upper-tank="1"]')!;
    await React.act(async()=>tank.dispatchEvent(new f.w.KeyboardEvent('keydown',{key:'F10',shiftKey:true,bubbles:true,cancelable:true})));
    await f.click(f.w.document.querySelector('[role=menuitem]')!);
    const dialog=f.w.document.querySelector('dialog')!;
    assert.match(dialog.textContent!,/للقراءة فقط/);
    assert.ok(dialog.querySelector('fieldset')!.disabled);
    assert.equal(dialog.querySelector('button[type=submit]'),null);
    assert.deepEqual(methods,['GET']);assert.deepEqual(f.writes,[]);
  }finally{await f.cleanup()}
});
