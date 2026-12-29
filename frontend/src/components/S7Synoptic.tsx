import {useEffect,useRef,useState,type MouseEvent, type KeyboardEvent} from 'react';
import {AlertTriangle, CheckCircle2, Info, Radio, Tag} from 'lucide-react';
import {LineDefs,MachineArt,DoseBin,WeightMeter,meters} from './LineEquipment';
import {a11yProps,SiloArt} from './SynopticPIDCanvas';
import {addresses,chargeGate,chargeSourceName} from './LineReview';
import type {ChargeRoute,DoseReadback,LineQuality} from './LineStream';

export type ImageBits = Record<string,boolean>;

const CHARGE_STEP_LABELS:Readonly<Record<number,string>> = {
  10:'أمر بوابة الخزان',
  20:'أمر بريمة التوزيع',
  30:'أمر ساقية 3',
  40:'أمر المجرشة',
  50:'أمر الفيدر',
  60:'أمر توجيه G1',
  70:'أمر ساقية التغذية',
  80:'تم الوصول لبريمة الاستقبال',
  90:'مسار معلّق جزئيًا (راجع الأوفرلود)',
  95:'متوقف مؤقتًا',
  100:'تم إلغاء المسار',
};

function label(x:number,y:number,text:string,size=13,color='#E2E8F0'){
  return <text x={x} y={y} textAnchor="middle" fontWeight="700" fontFamily="Cairo, system-ui, sans-serif" fill={color} fontSize={size}>{text}</text>;
}
function oilPipe(d:string,active=false){
  return <g pointerEvents="none" data-flow-route="oil-pump-to-mixer-2">
    <title>خط حقن الزيت إلى الخلاط ٢؛ عرض حركة مرتبط بخرج المضخة فقط</title>
    <path d={d} fill="none" stroke="#083f3b" strokeWidth="8" strokeLinejoin="round" strokeLinecap="round"/>
    <path d={d} fill="none" stroke={active?'#fbbf24':'#3f6b66'} strokeWidth="4" strokeLinejoin="round" strokeLinecap="round" className={active?'pipe-flow-oil':''}/>
  </g>;
}
function pipe(d:string,active=false,flowRoute?:string,selected=false){
  return <g pointerEvents="none" data-flow-route={flowRoute} data-selected-route={selected?'true':undefined}>
    {flowRoute && <title>{`${selected?'فرع الخزان المختار · ':''}${flowRoute} · ${active?'حركة حسب صورة PLC':'لا حركة معروضة'}؛ لا يقيس تدفق المادة`}</title>}
    <path d={d} fill="none" stroke={selected?'#facc15':'#083f3b'} strokeWidth={selected?9.5:8.5} strokeLinejoin="round" strokeLinecap="round"/>
    <path d={d} strokeLinecap="round" fill="none" stroke={active?'#65a30d':'#3f6b66'} strokeWidth="4.6" strokeLinejoin="round" className={active?'pipe-flow-grain':''}/>
    {active && <path d={d} fill="none" stroke="#ecfccb" strokeOpacity=".55" strokeWidth="1.6" strokeDasharray="6 14"/>}
  </g>;
}
function silo(x:number,y:number,h:number,name:string){
  return <g transform={`translate(${x},${y})`}>
    <g className="s7-vessel">
      <g transform={`translate(-31 0) scale(.525 ${h/297})`}><SiloArt legs={false}/></g>
      <rect x="-41" y={h*.48-14} width="82" height="23" rx="6" fill="#083f3b" fillOpacity=".95" stroke="#7fd1c8" strokeWidth="1.2"/>
    </g>
    {label(0,h*.48+1.5,name,12,'#F8FAFC')}
  </g>;
}

type Kind='gate'|'lift'|'screw'|'mill'|'mix'|'fan'|'pump'|'screen'|'horn';
export function S7Synoptic({
  quality="DISCONNECTED",
  image,
  weightKg,
  toggle,
  targets,
  names,
  dose,
  charge,
  chargeStep,
  onTankSettings,
  tankMaterials,
  eventText,
  sampledAt,
  emergencyAlarm,
  statusSummary,
  canToggleTags=false,
}:{
  quality?:LineQuality;
  targets?:(number|null)[];
  names?:(string|null)[];
  dose?:DoseReadback|null;
  weightKg?:number|null;
  image?:ImageBits;
  toggle?:(output:string,on:boolean)=>void;
  charge?:ChargeRoute|null;
  chargeStep?:number;
  onTankSettings?:(tank:number)=>void;
  tankMaterials?:(string|null)[];
  eventText?:string;
  sampledAt?:number;
  emergencyAlarm?:number;
  statusSummary?:string;
  canToggleTags?:boolean;
}){
  const selected=image?charge:null;
  type Item={title:string;q:string;i?:string};
  const [hover,setHover]=useState<Item>();
  const [pinned,setPinned]=useState<Item>();
  const [showTags,setShowTags]=useState(false);
  const tagsShown=canToggleTags && showTags;
  const [tankMenu,setTankMenu]=useState<{tank:number;x:number;y:number;trigger:SVGGElement}>();
  const menuButton=useRef<HTMLButtonElement>(null);
  useEffect(()=>{
    if(!tankMenu)return;
    menuButton.current?.focus();
    function dismiss(e:PointerEvent){if(e.target!==menuButton.current)setTankMenu(undefined)}
    function escape(e:globalThis.KeyboardEvent){
      if(e.key==='Escape'){setTankMenu(undefined);tankMenu?.trigger.focus()}
    }
    document.addEventListener('pointerdown',dismiss);
    document.addEventListener('keydown',escape);
    return ()=>{document.removeEventListener('pointerdown',dismiss);document.removeEventListener('keydown',escape)};
  },[tankMenu]);
  function openTankMenu(tank:number,e:MouseEvent<SVGGElement>|KeyboardEvent<SVGGElement>){
    if(!onTankSettings)return;
    e.preventDefault();e.stopPropagation();
    const rect=e.currentTarget.getBoundingClientRect();
    const x='clientX' in e && e.clientX ? e.clientX:rect.right;
    const y='clientY' in e && e.clientY ? e.clientY:rect.top;
    setTankMenu({tank,x:Math.max(8,Math.min(x,window.innerWidth-180)),y:Math.max(8,Math.min(y,window.innerHeight-56)),trigger:e.currentTarget});
  }
  const connection=image?(quality==='DISCONNECTED'?'STALE':quality):'DISCONNECTED';
  const live=connection==='LIVE';
  function reading({q,i}:Item){
    const on=image?.[q], trip=i?image?.[i]:false;
    const known=typeof on==='boolean' && typeof trip==='boolean';
    const fault=known && !!trip, run=known && !!on && !fault;
    const state=!live?connection:!known?'DISCONNECTED':fault?'OVERLOAD_INPUT':run?'OUTPUT_ON':'OUTPUT_OFF';
    const command=live && known && toggle && q!==addresses.sarena && (!fault || on)?()=>toggle(q,!on):undefined;
    const text=(known && !live?'آخر قراءة · ':'')+(fault?'أوفرلود':!known?'قراءة غير متاحة':run?'خرج مفعّل':'خرج غير مفعّل');
    return {on,trip,known,fault,run,state,command,text};
  }
  const item=hover??pinned;
  const current=item && reading(item);
  function machine(name:string,x:number,y:number,title:string,kind:Kind,w=78,liftScale?:number,motorLeft=false){
    const q=addresses[name.toLowerCase()], i=addresses[name.toLowerCase()+'_ov'];
    const info={q,i,title};
    const {known,fault,run,state,command,text}=reading(info);
    const runningColor=kind==='horn'?(name.toLowerCase()==='sarena'?'#ef4444':'#f59e0b'):'#10b981';
    const c=fault?'#e11d48':!known?'#334155':run?runningColor:'#37586b';
    const strokeC=fault?'#fda4af':run?runningColor:'#8fa9ba';
    const dotC=fault?'#ffe4e6':!known?'#fbbf24':run?runningColor:'#64748b';
    const runningCaption=kind==='horn'?(name.toLowerCase()==='sarena'?'#7f1d1d':'#78350f'):'#064e3b';
    const click=()=>{setPinned(info);command?.()};
    const hint=`${title} · ${name} · ${q}${i?' / '+i:''} · ${text}`;
    const size=kind==='gate'?(tagsShown?49:40):kind==='lift'?76:Math.max(68,Math.min(w,106));
    const inspect=()=>setHover(info);
    const longAuger=name==='srw_2'||name==='srw_3';
    const yTag=name==='srw_2'?-22:name==='srw_3'?-20:kind==='gate'?(w>70?0:17):kind==='lift'?-30:kind==='screw'?23:kind==='pump'?-34:name==='mix_1'?67:42;
    return <g onPointerEnter={inspect} onPointerLeave={()=>setHover(undefined)} onFocus={inspect} onBlur={()=>setHover(undefined)} data-q={q} data-i={i} transform={`translate(${x},${y})`} data-state={state} className="pid-machine s7-machine cursor-pointer" onClick={click} {...a11yProps(hint,click)}>
      <title>{hint}</title>
      {(run||fault) && <circle r={kind==='gate'?18:34} fill={c} fillOpacity={fault?.24:.14} pointerEvents="none" filter="url(#softGlow)"/>}
      <g className="s7-housing"><MachineArt liftScale={liftScale} motorLeft={motorLeft} mixerGate={name==='gt_15'} compactMix={name==='mix_2'} kind={kind} w={w} c={c} run={run} fault={fault} live={known}/></g>
      <g className="s7-caption" transform={`translate(${longAuger?235:kind==='gate' && w>70?-w/2-24:0},${yTag})`}>
        <rect x={-size/2} y="-11" width={size} height="22" rx="6" fill={fault?'#881337':run?runningCaption:'#081523'} fillOpacity="0.96" stroke={strokeC} strokeWidth="1.2"/>
        {kind!=='gate' && <circle cx={-size/2+8} cy={0} r="3.2" fill={dotC}/>}
        {label(kind==='gate'?0:4,4.5,fault?'أوفرلود':tagsShown?q:title,kind==='gate'?11:11.6,'#F8FAFC')}
        {tagsShown && i && <g transform="translate(0 17)" pointerEvents="none">
          <rect x="-31" y="-6" width="62" height="13" rx="3" fill="#06121e" stroke="#334d64" strokeWidth="0.7"/>
          {label(0,4,i,10.5,'#fcd34d')}
        </g>}
      </g>
    </g>;
  }
  const gate=(n:number,x:number,y:number)=>machine(`gt_${n}`,x,y,`G${n}`,'gate',n===15?152:n===14?104:68);
  const screw=(n:number,x:number,y:number,w:number)=>machine(`srw_${n}`,x,y,`بريمة ${n}`,'screw',w);
  const lift=(n:number,x:number,y:number,end:number,scale:number,left=false)=>machine(`saq_${n}`,x,y,`ساقية ${n}`,'lift',end-y,scale,left);
  const out=(name:string)=>image?.[addresses[name]];
  const outletRoute=out('gt_16');
  const running=(name:string)=>out(name)===true && out(name+'_ov')===false;
  const transferEnabled=(source:string,gateName:string)=>{
    const sourceQ=addresses[source],gateQ=addresses[gateName];
    const sourceTrip=addresses[source+'_ov'],gateTrip=addresses[gateName+'_ov'];
    return image?.[sourceQ]===true && image?.[gateQ]===true &&
      (!sourceTrip || image?.[sourceTrip]===false) && (!gateTrip || image?.[gateTrip]===false);
  };
  const activeOverloads=Object.entries(addresses).filter(([name,q])=>q.startsWith('%Q')&&image?.[addresses[name+'_ov']]);
  const tripName=(key:string)=>{
    const [name,n]=key.split(/_(?=\d+$)/);
    const labels:Record<string,string>={srw:'بريمة',saq:'ساقية',mill:'مطحنة',f_mill:'فيدر',mix:'خلاط',tk:'تنسيب خزان',vaib:'غربال',blawer:'بلاور'};
    return key==='mill_1'?'مجرشة 1':`${labels[name]??name}${n?' '+n:''}`;
  };
  const emergencyFault = image?.['%I0.0'] === false || (emergencyAlarm !== undefined && emergencyAlarm !== 0);
  const hasAlarms = emergencyFault || activeOverloads.length > 0;
  const qualityBadgeStyle = live
    ? 'text-emerald-300 border-emerald-500/40 bg-emerald-500/10'
    : connection==='STALE'
      ? 'text-amber-300 border-amber-500/40 bg-amber-500/10'
      : 'text-rose-300 border-rose-500/40 bg-rose-500/10';
  const qualityLabel = live ? 'LIVE' : connection==='STALE' ? 'STALE' : connection==='PARTIAL' ? 'PARTIAL' : 'OFFLINE';

  return <div dir="rtl" data-quality={connection} className="s7-stage w-full max-w-full rounded-xl border border-[#0a5c57] bg-[#0f8a84] overflow-hidden text-slate-100 shadow-2xl">
    {/* Full-viewport Industrial P&ID Synoptic Canvas — zero top clutter */}
    <div dir="ltr" className="w-full overflow-x-auto">
      <svg viewBox="-96 -54 1836 794" role="group" aria-label="مخطط خط التنسيب" className="w-full h-auto block select-none" style={{minWidth:960}}>
        <defs><LineDefs/></defs>
        <rect x="-96" y="-54" width="1836" height="794" fill="url(#lineBackdrop)"/>
        <rect x="-96" y="-54" width="1836" height="794" fill="url(#lineGrid)"/>
        {[
          {x:-89,w:376,title:'الاستقبال والجرش'},
          {x:293,w:929,title:'التنسيب والوزن والخلط'},
          {x:1228,w:310,title:'الغربلة والطحن'},
          {x:1544,w:189,title:'التوزيع النهائي'},
        ].map(({x,w,title},i)=><g key={title} transform={`translate(${x} -47)`} pointerEvents="none">
          <rect width={w} height="780" rx="14" fill="#063f3c" fillOpacity=".18" stroke="#0a5c57" strokeWidth="1.2"/>
          <path d={`M0 40V14Q0 0 14 0H${w-14}Q${w} 0 ${w} 14V40Z`} fill="#075a56"/>
          <rect x={w-42} y="8" width="32" height="24" rx="6" fill="#064e4a" stroke="#5cc9bd" strokeWidth="1"/>
          {label(w-26,25,`0${i+1}`,13,'#99f6e4')}
          {label(w/2-14,25,title,15,'#ffffff')}
          <path d={`M12 40H${w-12}`} stroke="#ffffff" strokeOpacity=".35" strokeWidth="1.2"/>
        </g>)}
        {pipe('M-38 635H35V61',running('srw_1')&&running('saq_1'),'corn-intake')}
        {pipe('M35 61H116V173',running('saq_1')&&out('gt_1')===true,'saq_1-to-raw-bin')}
        {pipe('M116 61V50H376',running('saq_1')&&out('gt_1')===false&&running('srw_2'),'corn-fine-bypass')}
        {pipe('M116 289V449',running('f_mill_1')&&running('mill_1'),'raw-bin-to-mill')}
        {pipe('M116 552V558H197V61',running('saq_3'),'fine-bin-to-saq_3')}
        {pipe('M185 679H262V129H376',running('saq_2')&&(running('srw_4')||running('srw_3')),'noodle-intake')}
        {lift(1,35,60,668,.62)}{screw(1,-38,635,84)}{gate(1,116,111)}
        {silo(116,171,118,'خام خشن')}
        {machine('f_mill_1',116,307,'فيدر 1','screw')}
        {machine('mill_1',116,384,'مجرشة 1','mill',94)}
        {silo(116,449,103,'ناعم')}{lift(3,197,60,587,.55)}
        {lift(2,262,135,708,.54,true)}{screw(4,185,679,102)}
        {screw(2,565,50,520)}{screw(3,565,129,520)}
        <rect x="300" y="191" width="540" height="241" rx="12" stroke="#ffffff" strokeOpacity=".45" fill="#ffffff" fillOpacity=".06"/>
        <rect x="850" y="191" width="350" height="241" rx="12" stroke="#fde68a" strokeOpacity=".5" fill="#fbbf24" fillOpacity=".06"/>
        {label(565,22,'الخزانات العلوية',15,'#e6fffa')}
        {label(1015,180,'الخزانات الأرضية',15,'#fde68a')}
        {Array.from({length:10},(_,k)=>{
          const x=340+90*k;
          return <g key={k}>
            {k<6 && <>
              {/* One clean vertical riser per tank; both collectors tap it with their own gate. */}
              {pipe(`M${x} 64V212`,transferEnabled('srw_2',`gt_${k+2}`),
                `srw_2-to-tk_${k+1}`,selected?.tank===k+1 && selected.source===1)}
              {pipe(`M${x} 132V212`,transferEnabled('srw_3',`gt_${k+8}`),
                `srw_3-to-tk_${k+1}`,selected?.tank===k+1 && selected.source===4)}
              {gate(k+2,x,100)}{gate(k+8,x,158)}
            </>}
            {onTankSettings ? <g data-upper-tank={k+1} role="button" tabIndex={0} aria-haspopup="menu"
              aria-label={`إعدادات الخزان ${k+1}`} aria-expanded={tankMenu?.tank===k+1} className="cursor-context-menu"
              onContextMenu={e=>openTankMenu(k+1,e)} onClick={e=>openTankMenu(k+1,e)}
              onKeyDown={e=>{if(e.key==='Enter'||e.key===' '||e.key==='ContextMenu'||(e.shiftKey&&e.key==='F10'))openTankMenu(k+1,e)}}>
              <title>كليك يمين · إعدادات الخزان</title>
              <DoseBin target={targets?.[k]} actual={dose?dose.actual_g[k]/1000:null} flight={dose?dose.flight_g[k]/1000:null} material={tankMaterials?.[k]??names?.[k]} n={k+1} x={x}/>
            </g> : <DoseBin target={targets?.[k]} actual={dose?dose.actual_g[k]/1000:null} flight={dose?dose.flight_g[k]/1000:null} material={tankMaterials?.[k]??names?.[k]} n={k+1} x={x}/>}
            {pipe(`M${x} 378V444`)}
            {machine(`tk_${k+1}`,x,395,`TK ${k+1}`,'screw',62)}
          </g>;
        })}

        {machine('sarena',882,66,'سرينة 1','horn')}
        {machine('Q_SIREN_2',986,66,'سرينة 2','horn')}
        {/* Weigher support frame: legs, cross-bracing and floor beam ground the hopper */}
        <g pointerEvents="none">
          {[318,566,952,1200].map((lx)=><rect key={lx} x={lx-6} y="456" width="12" height="264" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.4"/>)}
          <path d="M324 714L560 580M560 714L324 580M958 714L1194 580M1194 714L958 580" stroke="#546b7d" strokeWidth="5" opacity="0.65" fill="none"/>
          <rect x="302" y="720" width="914" height="10" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.4"/>
        </g>
        {/* Pyramidal weigher hopper: paneled cone faces converging to the outlet neck */}
        <path d="M302 445H1216L728 521H650Z" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.8"/>
        <path d="M302 445H689V521H650Z" fill="#0b3b3a" opacity="0.14" pointerEvents="none"/>
        <path d="M689 445H1216L728 521H689Z" fill="#ffffff" opacity="0.10" pointerEvents="none"/>
        <path d="M450 449L660 519M600 449L675 519M689 447V521M780 449L703 519M950 449L718 519" stroke="#546b7d" strokeWidth="2" opacity="0.55" fill="none" pointerEvents="none"/>
        <rect x="299" y="442" width="920" height="8" rx="2.5" fill="url(#shaftSteel)" stroke="#546b7d" strokeWidth="1"/>
        <rect x="652" y="521" width="74" height="14" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.4"/>
        {/* Precision CW Scale Instrument */}
        <rect x="508" y="449" width="362" height="72" rx="12" fill="url(#scaleBezel)" stroke="#f59e0b" strokeWidth="1.8"/>
        <rect x="515" y="456" width="118" height="58" fill="#0d1e30" rx="8" stroke="#22415c" strokeWidth="1.1"/>
        {[641,859].map(x=><g key={x}><circle cx={x} cy="461" r="2.2" fill="#7c96ad"/><circle cx={x} cy="509" r="2.2" fill="#7c96ad"/></g>)}
        {label(574,479,'ميزان التنسيب',14,'#cbd5e1')}
        {label(574,503,'CW',18,'#fbbf24')}
        <WeightMeter value={weightKg} cached={!live && !!image} title="الوزن الحي CW" x={725} y={485} scale={2.7} color="#fbbf24"/>
        {label(826,491,'كجم',16,'#94a3b8')}
        {/* Compact color legend inside empty canvas space */}
        <g transform="translate(332 540)">
          <rect width="176" height="98" fill="#06423e" fillOpacity=".92" stroke="#7fd1c8" rx="10"/>
          {meters.map(([title,color],i)=><g key={title} transform={`translate(0 ${21+i*28})`}>
            <rect x="16" y="-3" width="24" height="4" fill={color} rx="2"/>
            {label(110,4,title+' (كجم)',14,color)}
          </g>)}
        </g>
        {pipe('M689 521V694H1250V63H1370V621H1510V61H1590V132')}
                <g pointerEvents="none">
          <rect x="632" y="630" width="12" height="90" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.4"/>
          <rect x="774" y="630" width="12" height="90" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.4"/>
          <rect x="632" y="688" width="154" height="8" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.2"/>
        </g>
        {gate(14,689,542)}{machine('mix_1',689,606,'خلاط 1','mix',100)}{gate(15,689,700)}
        {screw(6,1118,694,210)}{lift(4,1250,60,724,.56)}
        {machine('vaib_1',1352,61,'الغربال','screen',95)}
        {silo(1370,130,126,'خزان الطحن')}
        {machine('f_mill_2',1370,278,'فيدر 2','screw')}
        {machine('mill_2',1370,359,'مطحنة 2','mill',76)}
        {pipe('M1397 359H1452V429M1452 501V527H1370')}
        {machine('BLAWER',1452,359,'بلاور','fan',69)}
        <g transform="translate(1452 420)">
          <path d="M-25 0H25V30L6 71H-6L-25 30Z" fill="url(#hopperSteel)" stroke="#546b7d" strokeWidth="1.8"/>
          <path d="M-28 0H28M-26 30H26" stroke="#546b7d" strokeWidth="3.5" strokeLinecap="round"/>
          <circle cy="84" r="13" fill="#08131f" stroke="#89a1b5" strokeWidth="2.8"/>
          <path d="M-10 84H10M0 74V94M-7 77L7 91M-7 91L7 77" stroke="#546b7d" strokeWidth="2"/>
          {label(0,20,'سيكلون',11,'#04111d')}{label(-26,120,'إيرلوك',12,'#ffffff')}
        </g>
        {oilPipe('M1387 468V529',false)}
        <g transform="translate(1360 468)" data-equipment="oil-pump-unmapped">
          <title>مضخة حقن الزيت إلى الخلاط ٢؛ لا يوجد لها عنوان خرج معتمد في خريطة I/O الحالية، لذلك لا تعرض حالة تشغيل</title>
          <MachineArt kind="pump" w={58} c="#475f75" run={false} fault={false} live={true}/>
          <g transform="translate(0 -34)">
            <rect x="-39" y="-11" width="78" height="22" rx="6" fill="#081523" fillOpacity=".96" stroke="#4c677f"/>
            {label(0,4,'مضخة الزيت',11,'#cbd5e1')}
          </g>
          <g transform="translate(0 34)">
            <rect x="-31" y="-8" width="62" height="16" rx="5" fill="#0b1724" stroke="#4c677f"/>
            {label(0,3,'غير مربوطة',9,'#fbbf24')}
          </g>
        </g>
        {machine('mix_2',1370,556,'خلاط 2','mix',100)}{screw(7,1412,621,136)}
        {lift(5,1510,60,653,.60,true)}{screw(8,1562,61,70)}
        {pipe('M1590 132V228',outletRoute===false && out('srw_8'))}
        {pipe('M1590 132H1685V228',outletRoute===true && out('srw_9'))}
        {gate(16,1582,132)}{screw(9,1661,132,88)}
        {silo(1590,228,190,'نهائي 1')}{silo(1685,228,190,'نهائي 2')}
        {label(1590,446,'الإكسترودر',13,'#d9fbf5')}{label(1685,446,'المكبس',13,'#d9fbf5')}
      </svg>
    </div>

    {tankMenu && onTankSettings && <div dir="rtl" role="menu" aria-label={`الخزان ${tankMenu.tank}`}
      className="fixed z-[10000] w-40 rounded-lg border border-teal-500 bg-[#063f3c] p-1.5 shadow-xl" style={{left:tankMenu.x,top:tankMenu.y}}>
      <button ref={menuButton} type="button" role="menuitem" className="hmi-btn hmi-btn-neutral hmi-btn-sm w-full" onClick={()=>{
        onTankSettings(tankMenu.tank);setTankMenu(undefined);
      }}>الإعدادات</button>
    </div>}

    {/* ================= BAR 1: COMPACT EVENT BAR ================= */}
    <div dir="rtl" role="status" className="scada-event-bar s7-console flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 bg-[#063f3c] border-t border-[#0a5c57] text-xs min-h-[38px]">
      <div className="flex flex-wrap items-center gap-2.5 min-w-0">
        <span className={`inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 border font-mono text-[11px] font-bold whitespace-nowrap ${qualityBadgeStyle}`}>
          <Radio className="w-3 h-3"/>
          {qualityLabel}
        </span>

        {item && current ? (
          <div className="flex items-center gap-2 min-w-0" data-inspector={item.q}>
            <strong className="text-slate-100 whitespace-nowrap">{item.title}</strong>
            <code dir="ltr" className="text-sky-300 font-mono">{item.q} · {current.on!==undefined?Number(current.on):'—'}</code>
            {item.i && <code dir="ltr" className="text-amber-300 font-mono">{item.i} · {current.trip===undefined?'—':Number(current.trip)}</code>}
            <b className={current.fault?'text-rose-400':current.run?'text-emerald-300':'text-slate-300'}>{current.text}</b>
            {pinned && <button type="button" className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 text-[11px]" onClick={()=>{setHover(undefined);setPinned(undefined)}}>إغلاق</button>}
          </div>
        ) : (
          <div className="flex items-center gap-2 min-w-0 text-slate-200">
            <Info className="w-3.5 h-3.5 text-sky-400 shrink-0"/>
            <span className="truncate font-semibold">
              {eventText || statusSummary || (live ? 'الخط جاهز للمتابعة' : 'قراءة قديمة محفوظة · أوامر التشغيل مقفلة مؤقتًا')}
            </span>
          </div>
        )}

        {selected && image && (
          <span data-charge-status={chargeStep??0} className="inline-flex items-center gap-1.5 rounded-md border border-sky-700/60 bg-sky-950/60 px-2 py-0.5 text-[11px] text-sky-200 whitespace-nowrap">
            <span>خزان {selected.tank} · {chargeSourceName(selected.source)} · G{chargeGate(selected)}{selected.grind?' · جرش':''}</span>
            <b className="text-sky-300">مرحلة {chargeStep??0}</b>
            <span>{CHARGE_STEP_LABELS[chargeStep??0] ?? ''}</span>
            {!live && <b className="text-amber-300">· ليست حالة حية</b>}
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {sampledAt ? (
          <time dateTime={new Date(sampledAt).toISOString()} className="font-mono text-[11px] text-slate-400 tabular-nums whitespace-nowrap">
            {new Date(sampledAt).toLocaleTimeString('ar-EG')}
          </time>
        ) : null}
        {canToggleTags && <button
          type="button"
          aria-pressed={tagsShown}
          onClick={()=>setShowTags(v=>!v)}
          className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-bold transition-colors ${tagsShown?'border-sky-400 bg-sky-500/20 text-sky-200':'border-[#2f7f78] bg-[#0b5a55] text-teal-100 hover:border-teal-300'}`}
          title="إظهار أو إخفاء عناوين PLC"
        >
          <Tag className="w-3 h-3"/>
          <bdi dir="ltr">%Q / %I</bdi>
        </button>}
      </div>
    </div>

    {/* ================= BAR 2: COMPACT ALARM BAR ================= */}
    <div
      dir="rtl"
      role={hasAlarms && live ? 'alert' : 'status'}
      className={`scada-alarm-bar flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 border-t text-xs min-h-[36px] transition-colors duration-300 ${
        hasAlarms
          ? 'bg-rose-950/75 border-rose-700/80 text-rose-100'
          : 'bg-[#052e2b] border-[#0a5c57] text-emerald-300/90'
      }`}
    >
      <div className="flex flex-wrap items-center gap-2 min-w-0">
        {hasAlarms ? (
          <>
            <AlertTriangle className="w-3.5 h-3.5 text-rose-400 shrink-0"/>
            <strong className="whitespace-nowrap">إنذارات نشطة ({activeOverloads.length + (emergencyFault ? 1 : 0)}):</strong>
            {emergencyFault && (
              <span className="rounded bg-rose-700/70 border border-rose-400/50 px-2 py-0.5 font-bold">
                {!live && 'آخر قراءة · '}{emergencyAlarm===2 ? 'عاد دخل الطوارئ — مطلوب إقرار التنبيه' : 'طوارئ أو فقد إشارة %I0.0'}
              </span>
            )}
            {activeOverloads.length > 0 && (
              <ul aria-label="أعطال الخط" className="flex flex-wrap items-center gap-1.5">
                {activeOverloads.map(([name,q])=>(
                  <li key={q} data-overload={q} className="rounded bg-rose-800/60 border border-rose-500/50 px-2 py-0.5 font-semibold">
                    {!live && 'آخر قراءة · '}أوفرلود في {tripName(name)} · <bdi className="font-mono">{addresses[name+'_ov']}</bdi>
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          <>
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0"/>
            <span className="font-semibold">لا توجد إنذارات نشطة</span>
            <span className="text-slate-400">·</span>
            <span className="text-slate-300 font-mono text-[11px]">
              دخل الطوارئ <bdi>%I0.0</bdi>: {image?.['%I0.0']===true ? 'سليم (1)' : '—'}
            </span>
          </>
        )}
      </div>
      <span className="text-[11px] font-mono text-slate-400 whitespace-nowrap">
        {image ? `أوفرلود: ${activeOverloads.length}` : 'أوفرلود: —'}
      </span>
    </div>
  </div>;
}
