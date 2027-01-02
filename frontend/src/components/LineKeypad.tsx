import {useEffect,useRef,useState,type CSSProperties,type ReactNode,type RefObject} from 'react';
import {Move,Sliders,PanelRight,CheckCircle2,Maximize,Minimize,Play,Scale,Square,VolumeX,Volume2,Hand,Bot} from 'lucide-react';
import {FloatingPanel} from './FloatingPanel';

type Action=()=>void;

/** Professionally grouped keypad section: titled, softly bordered, uncluttered. */
export function KeypadGroup({title,aside,children}:{title:string;aside?:ReactNode;children:ReactNode}){
  return <section className="keypad-group">
    <div className="keypad-group-head">
      <h4 className="keypad-group-title">{title}</h4>
      {aside}
    </div>
    <div className="keypad-group-body">{children}</div>
  </section>;
}

export function MainControls({isLive,isAuto,allowWrite,sysRun=false,manual,auto,start,stop,ack,mute,hornMuted=false,unackedCount=0,modeSelected=isLive,allowStop=allowWrite,startAllowed=allowWrite,autoLabel="أوتوماتيكي",stages}:{
  isLive:boolean;isAuto:boolean;allowWrite:boolean;sysRun?:boolean;manual?:Action;auto?:Action;
  start?:Action;stop?:Action;ack?:Action;mute?:Action;hornMuted?:boolean;unackedCount?:number;modeSelected?:boolean;allowStop?:boolean;startAllowed?:boolean;autoLabel?:string;stages?:ReactNode;
}){return <>
        {/* مفتاح نمط التشغيل — شكل مفتاح حقيقي بوضعين */}
        <KeypadGroup title="نمط التشغيل" aside={
            <span
              className="text-[12px] font-extrabold"
              style={{ color: !isLive ? "var(--text-muted)" : isAuto ? "#34d399" : "#fbbf24" }}
            >
              {!isLive ? "---" : !modeSelected ? "اختر النمط" : isAuto ? `${autoLabel} ●` : "يدوي ●"}
            </span>}>
          <div
            className="relative grid grid-cols-2 rounded-xl border overflow-hidden min-h-[34px]"
            style={{ borderColor: "var(--line)", background: "var(--surface-2, rgba(15,23,42,.06))" }}
            role="group"
            aria-label="مفتاح نمط التشغيل"
          >
            {/* المؤشر المتحرك */}
            <span
              aria-hidden
              className="absolute top-0 bottom-0 w-1/2 transition-transform duration-300 rounded-md"
              style={{
                visibility: !modeSelected ? "hidden" : "visible", transform: isAuto ? "translateX(-100%)" : "translateX(0%)",
                background: isAuto
                  ? "linear-gradient(180deg, rgba(16,185,129,.35), rgba(16,185,129,.15))"
                  : "linear-gradient(180deg, rgba(245,158,11,.35), rgba(245,158,11,.15))",
                boxShadow: "inset 0 0 0 1px rgba(255,255,255,.12)",
              }}
            />
            <button
              type="button"
              disabled={!allowWrite} aria-pressed={modeSelected && !isAuto}
              onClick={() => (isAuto || !modeSelected) && manual?.()}
              className={`relative z-10 inline-flex items-center justify-center gap-1.5 py-1.5 text-[11.5px] font-extrabold transition-colors disabled:opacity-50 ${
                !isAuto && modeSelected ? "text-amber-300" : "text-slate-400"
              }`}
              title="تشغيل يدوي: كل دائرة تُدار بمفتاحها"
            >
              <Hand className="w-3.5 h-3.5" /> يدوي
            </button>
            <button
              type="button"
              disabled={!allowWrite} aria-pressed={isLive && isAuto}
              onClick={() => !isAuto && auto?.()}
              className={`relative z-10 inline-flex items-center justify-center gap-1.5 py-1.5 text-[11.5px] font-extrabold transition-colors disabled:opacity-50 ${
                isAuto && isLive ? "text-emerald-300" : "text-slate-400"
              }`}
              title="اختيار التشغيل الأوتوماتيكي"
            >
              <Bot className="w-3.5 h-3.5" /> {autoLabel}
            </button>
          </div>
        </KeypadGroup>

        {/* بدء / إيقاف */}
        <KeypadGroup title="التحكم الرئيسي">
        <div className="grid grid-cols-2 gap-1.5">
          <button
            disabled={!start || !startAllowed}
            onClick={start}
            className="hmi-btn hmi-btn-lg kkey hmi-btn-start"
            title={sysRun ? "التشغيل ممكّن بالفعل — اضغط لاستعادة التحكم إن انقطع" : "تمكين التشغيل في النمط المختار"}
          >
            {sysRun ? <><CheckCircle2 className="w-5 h-5" /> التشغيل ممكّن</> : <><Play className="w-5 h-5" /> بدء التشغيل</>}
          </button>
          <button
            onClick={stop}
            disabled={!stop || !allowStop}
            className="hmi-btn hmi-btn-lg kkey hmi-btn-stop"
            title="إيقاف فوري لكل المخارج"
          >
            <Square className="w-5 h-5" /> إيقاف فوري
          </button>
        </div>

        {/* إقرار / كتم / تصفير */}
        <div className="grid grid-cols-2 gap-1.5">
          <button
            onClick={ack}
            disabled={!ack}
            className="hmi-btn hmi-btn-neutral kkey relative"
            title="إقرار الإنذارات وتوثيقها في سجل التشغيل"
          >
            <CheckCircle2 className="w-[18px] h-[18px] text-amber-400" /> إقرار الإنذارات
            {unackedCount > 0 && (
              <span className="absolute top-1 start-1.5 font-mono text-[10px] font-extrabold px-1.5 py-px rounded-full bg-red-500/30 text-red-200 leading-none">
                {unackedCount}
              </span>
            )}
          </button>
          <button onClick={mute} disabled={!mute} className="hmi-btn hmi-btn-neutral kkey" title="كتم السرينة دون إزالة الأوفرلود">
            {hornMuted ? <VolumeX className="w-[18px] h-[18px] text-amber-400" /> : <Volume2 className="w-[18px] h-[18px]" />}
            كتم السارينة
          </button>
        </div>
        </KeypadGroup>

        {stages && <KeypadGroup title="مراحل الخط">{stages}</KeypadGroup>}
</>}

export function DockedControls({stateChip,float,children}:{stateChip:ReactNode;float:Action;children:ReactNode}){return (
    <div className="scada-panel overflow-hidden flex flex-col">
      <div className="scada-panel-header">
        <span className="inline-flex items-center gap-1.5">
          <Sliders className="w-3.5 h-3.5 text-amber-400" /> لوحة مفاتيح التشغيل الرئيسية
        </span>
        <span className="flex items-center gap-1">
          {stateChip}
          <button
            onClick={float}
            className="hmi-btn hmi-btn-neutral hmi-btn-sm"
            title="تحويم اللوحة: اسحبها لأي مكان وكبّرها كما تريد"
          >
            <Move className="w-3 h-3" />
          </button>
        </span>
      </div>
      <div className="overflow-y-auto">{children}</div>
    </div>
)}

export function LineKeypad({bounds,full,expand,mode,onMode,onAck,onMute,onStart,onStop,onZero,armed,stale,pending,hornMuted,overloads,result,tools,stages,children}:{
  bounds:RefObject<HTMLDivElement|null>;full:boolean;expand:Action;mode?:number;onMode?:(n:number)=>void;
  onMute?:Action;onAck?:Action;onStart?:Action;onStop?:Action;onZero?:Action;
  armed?:boolean;stale?:boolean;pending?:boolean;hornMuted?:boolean;overloads?:number;result:string;tools?:ReactNode;stages?:ReactNode;children:ReactNode;
}){
  const [floating,setFloating]=useState(false);
  const [dockW,setDockW]=useState<number>(()=>{try{const v=Number(localStorage.getItem('s7-keypad-dock-width'));return v>=190&&v<=400?v:228}catch{return 228}});
  const startDockResize=(e:{clientX:number;preventDefault:()=>void})=>{e.preventDefault();const x0=e.clientX,w0=dockW;let last=w0;
    const move=(ev:PointerEvent)=>{last=Math.min(400,Math.max(190,Math.round(w0+ev.clientX-x0)));setDockW(last)};
    const up=()=>{window.removeEventListener('pointermove',move);window.removeEventListener('pointerup',up);try{localStorage.setItem('s7-keypad-dock-width',String(last))}catch{}};
    window.addEventListener('pointermove',move);window.addEventListener('pointerup',up)};
  /* ملء الشاشة: اللوحة الثابتة تختفي في الجنب، وتظهر فوق الخط عند الاقتراب من الحافة */
  const autoHide=full&&!floating;
  /* تبديل فوري بالكلاس مباشرة على عنصر الدرج: بلا state وبلا إعادة رسم للمخطط */
  const asideRef=useRef<HTMLElement|null>(null);
  const peekTimer=useRef<number|undefined>(undefined);
  useEffect(()=>()=>window.clearTimeout(peekTimer.current),[]);
  const showPeek=()=>{window.clearTimeout(peekTimer.current);const el=asideRef.current;if(el){el.classList.remove('-translate-x-full');el.classList.add('translate-x-0')}};
  const scheduleHide=()=>{window.clearTimeout(peekTimer.current);peekTimer.current=window.setTimeout(()=>{const el=asideRef.current;if(el){el.classList.add('-translate-x-full');el.classList.remove('translate-x-0')}},250)};
  const screen=<button onClick={expand} className="hmi-btn hmi-btn-amber hmi-btn-sm">{full?<Minimize size={14}/>:<Maximize size={14}/>}{full?'خروج من ملء الشاشة':'ملء الشاشة'}</button>;
  const keys=<div dir="rtl" className="p-1 space-y-1 keypad-compact">
    <span aria-hidden={!stale} className={`block min-h-[12px] text-[10.5px] font-semibold transition-opacity duration-300 ${stale?'text-amber-300 opacity-100':'opacity-0 select-none pointer-events-none'}`}>
      {stale?'نمط وإذن آخر قراءة · لا يؤكدان حالة التشغيل':'\u00a0'}
    </span>
    <MainControls isLive={mode!==undefined} modeSelected={mode===1||mode===2} isAuto={mode===2} autoLabel="أوتوماتيك" allowWrite={!!onMode && !pending}
      sysRun={armed && !stale} startAllowed={!pending && !stale} start={onStart} stop={onStop} allowStop={!!onStop}
      manual={()=>onMode?.(1)} auto={()=>onMode?.(2)} ack={onAck} mute={onMute} hornMuted={hornMuted} unackedCount={overloads} stages={stages}/>
    <KeypadGroup title="الميزان">
      <button type="button" title="تصفير قراءة الميزان (لا يغيّر وزنًا فيزيائيًا في الميزان الفعلي)" disabled={!onZero} onClick={onZero} className="w-full hmi-btn hmi-btn-sm hmi-btn-neutral"><Scale size={14}/>تصفير الميزان</button>
    </KeypadGroup>
    {tools && <KeypadGroup title="بيانات وأدوات الأمر">{tools}</KeypadGroup>}
    {result && <div role="status" className="text-amber-300 text-[12px] font-semibold leading-relaxed"><bdi>{result}</bdi></div>}
  </div>;
  return <div className="relative flex flex-col xl:flex-row gap-2 items-start" dir="ltr" ref={bounds}>
    {autoHide && <div data-keypad-strip="true" aria-hidden="true" className="fixed inset-y-0 left-0 w-[26px] z-[65] cursor-ew-resize" onMouseEnter={showPeek}/>}
    {!floating && <aside ref={asideRef} className={autoHide?'fixed inset-y-0 left-0 z-[70] overflow-y-auto shadow-2xl transition-transform duration-300 ease-out -translate-x-full':'w-full shrink-0 relative xl:w-[var(--s7-dockw)]'} style={(autoHide?{width:dockW}:{'--s7-dockw':`${dockW}px`}) as CSSProperties} onMouseEnter={autoHide?showPeek:undefined} onMouseOver={autoHide?showPeek:undefined} onMouseLeave={autoHide?scheduleHide:undefined} onFocusCapture={autoHide?showPeek:undefined}><DockedControls stateChip={screen} float={()=>setFloating(true)}>{keys}</DockedControls>{!autoHide && <div role="separator" aria-label="تغيير عرض لوحة التحكم" title="اسحب لتغيير عرض اللوحة" onPointerDown={startDockResize} className="hidden xl:block absolute top-0 bottom-0 -right-[5px] w-[10px] cursor-col-resize z-20 touch-none"/>}</aside>}
    <div className="w-full min-w-0 flex-1">{children}</div>
    {floating && <FloatingPanel storageKey={full?'s7-keypad-fs2':'s7-keypad2'} boundsRef={bounds}
      title="لوحة مفاتيح التشغيل الرئيسية" defaultPlacement="bottom-left" defaultWidth={228} defaultHeight={400} minWidth={190} minHeight={320}
      actions={<>{screen}<button className="hmi-btn hmi-btn-neutral hmi-btn-sm" title="تثبيت اللوحة" onClick={()=>setFloating(false)}><PanelRight size={14}/></button></>}>
      {keys}
    </FloatingPanel>}
  </div>;
}
