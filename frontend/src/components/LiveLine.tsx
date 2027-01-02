import {OrderDesk,DosePlanPanel,type LineOrder} from './OrderDesk';
import {doseBin,trips} from './LineReview';
import {LineKeypad} from './LineKeypad';
import {createPortal} from 'react-dom';
import {useEffect, useRef, useState} from 'react';
import {apiGet, apiPost, apiPut, apiRequest, type FactoryIdentity} from '../api';
import {ConnectionLoss} from './ConnectionLoss';
import {lineKey,lineStream,type ChargeRoute,type LineEndpoint,type LineQuality,type Snapshot} from './LineStream';
import {ChargeDialog} from './ChargeDialog';
import {S7Synoptic} from './S7Synoptic';
import {TankSettingsDialog,tankSettingsPath,type TankSetting,type TankReadback,type UpperTankMaterial} from './TankSettingsDialog';
import {DoseSettingsDialog} from './DoseSettingsDialog';
import {ProcessSettingsDialog} from './ProcessSettingsDialog';
import {Play,Square,SlidersHorizontal,Timer} from 'lucide-react';

type LineAction='manual'|'auto'|'start'|'charge'|'stop'|'ack'|'mute'|'chargePause'|'chargeResume'|'doseMixStart'|'doseMixStop'|'grindStart'|'grindStop';
type Props={
  factory?:FactoryIdentity|null; manage?:boolean; dispatch?:boolean;
  onLink?:(quality:LineQuality)=>void;
  endpoint?:LineEndpoint; control:boolean; configureTanks?:boolean; canToggleTags?:boolean; setup?:()=>void; notify:(s:string,k:'error')=>void;
};
type Reading={frame?:Snapshot;quality:LineQuality;expires?:number};
const noReading:Reading={quality:'DISCONNECTED'};

export default function LiveLine(props:Props){
  // A valid snapshot belongs to this exact CPU endpoint, not just the screen.
  return <LineStation key={props.endpoint?.siemens?lineKey(props.endpoint):'none'} {...props}/>;
}

function LineStation({manage,dispatch,endpoint,control,configureTanks,canToggleTags,setup,notify,onLink}:Props){
  const [speed,setSpeed]=useState(0);
  const [decision,showDecision]=useState('');
  const epoch=useRef(0);
  const latest=useRef<Reading>(noReading);
  const [{frame,quality},setReading]=useState<Reading>(noReading);
  const [pending,setPending]=useState(false);
  const [stopping,setStopping]=useState(false);
  const stopBusy=useRef(false);
  const [chargeOpen,showCharge]=useState(false);
  const [grindExtruder,setGrindExtruder]=useState(false);
  const [chargeError,setChargeError]=useState('');
  const [settingsTank,setSettingsTank]=useState<number>();
  const [doseSettingsOpen,setDoseSettingsOpen]=useState(false);
  const [processSettingsOpen,setProcessSettingsOpen]=useState(false);
  const [tankMaterialNames,setTankMaterialNames]=useState<(string|null)[]>([]);
  async function loadTankNames(signal?:AbortSignal){
    try{
      const rows=await apiRequest<UpperTankMaterial[]>('GET','/api/plc/s7/upper-tank-materials',undefined,signal);
      if(!signal?.aborted && Array.isArray(rows)) setTankMaterialNames(rows.slice(0,10).map(row=>row?.name??null));
    }catch{/* Tags are cosmetic labels; keep the last known names on failure. */}
  }
  const clicked=useRef(0);
  const [full,setFull]=useState(false);
  const bounds=useRef<HTMLDivElement>(null);
  const shell=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    if(!full) return;
    const node=shell.current;
    function change(){if(!document.fullscreenElement) setFull(false)}
    function escape(e:KeyboardEvent){if(e.key==='Escape') setFull(false)}
    document.addEventListener('fullscreenchange',change);
    window.addEventListener('keydown',escape);
    // Embedded previews may deny native fullscreen; retain the viewport overlay.
    node?.requestFullscreen?.().catch(()=>{});
    return ()=>{
      document.removeEventListener('fullscreenchange',change);
      window.removeEventListener('keydown',escape);
      if(node && document.fullscreenElement===node) document.exitFullscreen().catch(()=>{});
    };
  },[full]);
  const busy=useRef(false);
  const active=endpoint?.siemens;
  useEffect(()=>{
    if(!active) return;
    const controller=new AbortController();
    void loadTankNames(controller.signal);
    return ()=>controller.abort();
  },[active]);
  const [revision,reload]=useState(0);
  const [order,setOrder]=useState<LineOrder>();
  useEffect(()=>{
    if(!active) return;
    let disposed=false, timer:number;
    async function refresh(){
      const failed=()=>{if(!disposed)setOrder(previous=>({...previous,error:'تعذر تحديث أمر التشغيل'}))};
      const stale=window.setTimeout(failed,5000);
      try{
        const data=await apiGet<LineOrder>('/api/s7/line-order');
        if(!disposed)setOrder(data);
      }catch{failed()}
      finally{window.clearTimeout(stale);if(!disposed)timer=window.setTimeout(refresh,2500)}
    }
    refresh();
    return ()=>{disposed=true;window.clearTimeout(timer)};
  },[active,revision]);
  // Hold the last coherent frame; do not turn a missing read into an OFF image.
  useEffect(()=>{
    if(!endpoint?.siemens)return;
    function publish(reading:Reading){
      latest.current=reading;
      setReading(reading);
    }
    function markOld(){
      if(latest.current.frame && latest.current.quality!=='STALE'){
        publish({frame:latest.current.frame,quality:'STALE'});
      }
    }
    const stop=lineStream(endpoint,({frame,expires,targetChanged})=>{
      if(targetChanged){
        epoch.current++;
        showCharge(false);
        setSettingsTank(undefined);
        showDecision('تغيّرت وحدة التحكم · انتظر القراءة من العنوان الحالي');
        publish(noReading);
      }else if(frame && expires!==undefined){
        const partial=!frame.monitor || frame.quality==='PARTIAL';
        if(partial && latest.current.frame?.monitor)markOld();
        else publish({frame,expires,quality:partial?'PARTIAL':'LIVE'});
      }else markOld();
    });
    function checkAge(){
      if(latest.current.expires!==undefined && performance.now()>=latest.current.expires)markOld();
    }
    const timer=window.setInterval(checkAge,100);
    document.addEventListener('visibilitychange',checkAge);
    return ()=>{
      stop();window.clearInterval(timer);document.removeEventListener('visibilitychange',checkAge);
      epoch.current++;
    };
    // The component is keyed by endpoint identity, not the refresh's object identity.
  },[endpoint?.siemens,endpoint?.ip,endpoint?.port,endpoint?.rack,endpoint?.slot]);
  useEffect(()=>{
    onLink?.(quality);
  },[quality,onLink]);
  useEffect(()=>()=>onLink?.('DISCONNECTED'),[onLink]);
  const image=frame?.image;
  const monitor=frame?.monitor;
  const live=quality==='LIVE';
  const chg=!!monitor?.lineControl;
  const modeOk=!!(live && control && chg && (monitor?.alarm===0||monitor?.alarm===2)); // 2 = عاد دخل الطوارئ سليمًا ولا يلزم إقرار؛ المنع عند 1 (الزر مضغوط) فقط
  const manualReady=modeOk && !!monitor?.armed && monitor.mode===1;
  const canOrder=modeOk && !!monitor?.armed && monitor.mode===2 && (!monitor.charge || monitor.step===95) && !stopping;
  const canSaveTank=live && chg && monitor?.armed===false && !monitor.charge && !pending && !stopping;
  const canStop=!!(control && active); // The backend checks CHG1 even when no F1 frame exists.
  const chargePaused=monitor?.step===95 && !!monitor?.charge;
  const canDoseMix=modeOk && !!monitor?.armed && monitor?.mode===2 && !!order?.number && !!order?.targets && !order.error && !pending && !stopping;
  const canGrind=modeOk && !!monitor?.armed && monitor?.mode===2 && !pending && !stopping;
  const chargeHint=chargePaused?'الشحن متوقف مؤقتًا — اضغط «بدء شحن» لاختيار خزان ومسار جديد أو تأكيد نفس المسار للاستكمال'
    :monitor?.charge?'الشحن جارٍ بالفعل'
    :!monitor?.armed?'يلزم الضغط على «بدء التشغيل» أولاً'
    :monitor?.mode!==2?'الشحن متاح في الوضع الأوتوماتيك فقط'
    :'بدء شحن خزان من هوبر استقبال';
  const doseMixHint=!live?'لا اتصال بوحدة التحكم (PLC) في هذه النسخة'
    :!chg?'يلزم برنامج PLC بإصدار CHG1'
    :!control?'لا توجد صلاحية تحكم لهذا المستخدم'
    :monitor?.alarm===1?'يوجد إنذار نشط — أزل سبب الإنذار أولًا'
    :!monitor?.armed?'يلزم الضغط على «بدء التشغيل» أولًا'
    :monitor?.mode!==2?'التنسيب والخلط في الوضع الأوتوماتيك فقط'
    :!order?.number||!order?.targets||order.error?'فعّل أمر تشغيل من «اختيار أمر التشغيل» بهدف لكل خزان قبل البدء'
    :'';
  const grindHint=!live?'لا اتصال بوحدة التحكم (PLC) في هذه النسخة'
    :!monitor?.armed?'يلزم الضغط على «بدء التشغيل» أولًا'
    :monitor?.mode!==2?'الطحن في الوضع الأوتوماتيك فقط':'';
  const canStageStop=live && chg && !pending && !stopping;
  function freshFrame(){
    const reading=latest.current;
    return reading.frame===frame && reading.quality==='LIVE' && reading.expires!==undefined &&
      performance.now()<reading.expires;
  }
  useEffect(()=>{
    if(live && !canOrder)showCharge(false);
  },[live,canOrder]);
  useEffect(()=>setSpeed(0),[monitor?.mode]);

  // ---------- أوامر الخط؛ تحقق حديث قبل الكتابة وقرار التنفيذ داخل PLC ----------
  async function command(action:LineAction,route?:ChargeRoute){
    const isStop=action==='stop';
    if(!control || !endpoint?.siemens)return;
    const {ip,port,rack,slot}=endpoint;
    if(isStop){
      if(!canStop || stopBusy.current)return;
      stopBusy.current=true;setStopping(true);showCharge(false);setSettingsTank(undefined);
      epoch.current++; // Ignore UI confirmations from commands overtaken by STOP.
    }else{
      if(!frame || !chg || !freshFrame() || busy.current || stopBusy.current)return;
      if(action==='charge' && (!route || !canOrder))return;
      busy.current=true;setPending(true);setChargeError('');
    }
    const id=epoch.current;
    showDecision(isStop?'إرسال أمر الإيقاف…':'بانتظار قرار PLC');
    try{
      await apiPost('/api/plc/s7/line-command',{
        action,ip,port,rack,slot,...(!isStop && frame?{epoch:frame.epoch,sampledAt:frame.sampledAt}:{}),...route,
        ...(action==='grindStart'?{grind_to_extruder:grindExtruder}:{}),
      });
      if(isStop){showDecision('PLC أكد أمر الإيقاف · راجع حالة المخارج');return}
      if(id!==epoch.current)return;
      if(action==='charge')showCharge(false);
      showDecision({manual:'تم اختيار اليدوي · اضغط بدء التشغيل',auto:'تم اختيار «أوتوماتيك» · اضغط بدء التشغيل',
        start:'التشغيل ممكّن · لا تبدأ أي معدة تلقائياً حتى اختيار أمر التشغيل',charge:'PLC قَبِل طلب المسار · تابع المرحلة؛ القبول ليس تأكيد تغذية',
        ack:'تم إقرار الإنذار؛ الإقرار لا يعيد تشغيل المعدات',mute:'تم كتم السرينة؛ الأوفرلود يظل ظاهرًا',
        chargePause:'تم إيقاف الشحن مؤقتًا؛ اضغط «بدء شحن» للاستكمال من نفس المكان',chargeResume:'تم استكمال الشحن من نفس المكان',
        doseMixStart:'PLC قَبِل بدء التنسيب والخلط بأمر التشغيل المفعّل',doseMixStop:'تم إيقاف التنسيب والخلط',
        grindStart:`PLC قَبِل بدء الطحن إلى ${grindExtruder?'الإكسترودر':'المكبس'}`,grindStop:'تم إيقاف الطحن'}[action]);
    }catch(e){
      if(isStop || id===epoch.current){
        const message=e instanceof Error?e.message:String(e);
        if(action==='charge')setChargeError(message);
        showDecision(isStop?'لم يتأكد الإيقاف؛ استخدم دائرة الإيقاف الميدانية':message);
        notify(message,'error');
      }
    }finally{
      if(isStop){stopBusy.current=false;setStopping(false)}
      else{busy.current=false;setPending(false)}
    }
  }
  function saveTank(expected:TankSetting,setting:TankSetting){
    if(!configureTanks || !settingsTank || !frame || !endpoint?.siemens || !canSaveTank || !freshFrame() || stopBusy.current){
      return Promise.reject(new Error('أوقف الخط وانتظر قراءة حديثة قبل حفظ الإعدادات'));
    }
    const {ip,port,rack,slot}=frame;
    return apiPut<TankReadback>(tankSettingsPath(settingsTank),{
      ip,port,rack:rack??0,slot:slot??1,epoch:frame.epoch,sampledAt:frame.sampledAt,expected,setting,
    });
  }
  async function zeroWeigher(){
    if(!frame || !freshFrame() || busy.current || stopBusy.current)return;
    const id=epoch.current;
    busy.current=true;setPending(true);
    showDecision('جارٍ تصفير الميزان…');
    try{
      await apiPost('/api/plc/s7/weigher-zero',{ip:frame.ip,port:frame.port,rack:frame.rack,slot:frame.slot});
      if(id!==epoch.current)return;
      showDecision('تم تصفير الميزان · راجع قراءة الوزن');
    }catch(e){
      if(id===epoch.current){const message=e instanceof Error?e.message:String(e);showDecision(message);notify(message,'error')}
    }finally{busy.current=false;setPending(false)}
  }
  // ---------- طلب يدوي عبر واجهة CHG1، وليس كتابة مباشرة إلى %Q ----------
  async function submit(output:string,desired:boolean){
    if(!monitor || !image || !frame || !freshFrame() || busy.current || stopBusy.current || output==='%Q5.7')return;
    if(monitor.mode!==1){notify('التحكم اليدوي في «الوضع اليدوي» فقط؛ اختر «يدوي» من لوحة المفاتيح أولاً','error');return}
    if(!monitor.armed){notify('يلزم الضغط على «بدء التشغيل» أولاً لتمكين التحكم','error');return}
    if(Date.now()-clicked.current<500 || image[output]===desired)return;
    clicked.current=Date.now();
    const dose=doseBin(output)!==undefined;
    if(desired && dose && monitor.tk){notify('REJECTED_SEQUENCE · يوجد طلب تنسيب سابق','error');return}
    if(dose && desired && !speed){notify('اختر سرعة الإنفرتر أولاً','error');return}
    const id=epoch.current;
    busy.current=true;setPending(true);
    showDecision('بانتظار قرار PLC');
    const request_id=Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    try {
      const result=await apiPost<{dispatch_ms?:number;decision_ms?:number;total_ms?:number;state:string;message_ar:string;request_id:string}>('/api/plc/s7/manual-request',{
        output,desired,request_id,epoch:frame.epoch,sampledAt:frame.sampledAt,
        speed:dose && desired?speed:undefined,ip:frame.ip,port:frame.port,rack:frame.rack,slot:frame.slot});
      if(id!==epoch.current)return;
      showDecision(result.request_id===request_id?(['OUTPUT_ON','OUTPUT_OFF'].includes(result.state) && result.total_ms!==undefined?`إرسال ${result.dispatch_ms} · قرار ${result.decision_ms} · إجمالي تأكيد Q ${result.total_ms} ms`:result.message_ar):'REJECTED · رد غير مطابق');
    } catch(e){
      if(id===epoch.current){showDecision('لم يتأكد التنفيذ');notify(e instanceof Error?e.message:String(e),'error')}
    } finally {busy.current=false;setPending(false)}
  }
  const overloads=image?trips.filter(([address])=>image[address]===true).length:0;
  const statusSummary = quality==='STALE'
    ? 'قراءة قديمة محفوظة · أوامر التشغيل مقفلة مؤقتًا (الإيقاف متاح)'
    : quality==='PARTIAL'
      ? 'قراءة غير مكتملة · حالة DB_SCADA_CW [DB3] غير متاحة'
      : !live
        ? 'لا توجد قراءة حديثة'
        : !chg
          ? 'عرض فقط · مطلوب PLC بإصدار CHG1'
          : !control
            ? 'مراقبة فقط: لا توجد صلاحية تحكم'
            : monitor?.processFaulted
              ? 'عطل مقفل في تسلسل الخط — أوقف التنسيب والطحن من أزرار المراحل ثم أعد البدء بعد زوال السبب'
              : monitor?.alarm===1
              ? 'زر الطوارئ مضغوط — شرط تشغيل اللوحة'
              : monitor?.armed
                ? 'إذن تشغيل PLC مفعّل'
                : 'اختر النمط ثم اضغط بدء التشغيل';

  // ---------- عرض المخطط مباشرة مع شريط الأحداث وشريط الإنذارات فقط أسفله ----------
  const view=<div ref={shell} dir={full?'ltr':undefined} className={full?'fixed inset-0 z-[9999] bg-[#060f19] p-2 overflow-auto space-y-2':'space-y-2'}>
    {monitor?.mode===1 && (monitor.alarm===0||monitor.alarm===2) && <div className="flex gap-3 items-center text-xs px-3 py-1 rounded-lg bg-[#0b1929] border border-[#1f344a]" dir="rtl">
      <label className="flex items-center gap-2">سرعة إنفرتر التنسيب <select className="bg-[#07121e] border border-[#2a4661] rounded px-2 py-0.5" disabled={!manualReady || !!monitor.tk} value={monitor.speed || speed} onChange={e=>setSpeed(Number(e.target.value))}>
        <option value={0}>اختر السرعة</option><option value={1}>بطيئة</option><option value={2}>متوسطة</option><option value={3}>سريعة</option>
      </select></label>
      {!!monitor.tk && <span className="text-amber-300">طلب TK {monitor.tk} — ليس تأكيد دوران</span>}
    </div>}
    {!image && <ConnectionLoss noReading address={active?`${endpoint.ip}:${endpoint.port}`:'Siemens S7-1200'} onNavigatePlcSetup={setup}/>}
    {chargeOpen && <ChargeDialog allowed={canOrder} image={image} stale={!live} pending={pending} error={chargeError} target={endpoint?.siemens?endpoint:undefined}
      onClose={()=>showCharge(false)} onConfirm={route=>void command('charge',route)} onStop={canStop?()=>void command('stop'):undefined}/>}
    {settingsTank && endpoint?.siemens && <TankSettingsDialog key={settingsTank} tank={settingsTank} target={endpoint}
      editable={!!configureTanks} allowed={canSaveTank} onSave={saveTank}
      onClose={()=>{setSettingsTank(undefined);void loadTankNames()}} onStop={canStop?()=>void command('stop'):undefined}/>}
    {doseSettingsOpen && <DoseSettingsDialog allowed={control} learned_g={monitor?.dose?.learned_g} onClose={()=>setDoseSettingsOpen(false)}/>}
    {processSettingsOpen && <ProcessSettingsDialog allowed={control} onClose={()=>setProcessSettingsOpen(false)}/>}
    <LineKeypad bounds={bounds} mode={monitor?.mode} stale={!!monitor && !live} onMode={modeOk && !stopping?n=>void command(n===1?'manual':'auto'):undefined}
      onStart={modeOk && !!monitor?.mode && !stopping?()=>void command('start'):undefined}
      onStop={canStop && !stopping?()=>void command('stop'):undefined}
      onMute={live && control && chg && !pending && !stopping?()=>void command('mute'):undefined}
      onAck={live && control && chg && !pending && !stopping?()=>void command('ack'):undefined}
      onZero={live && control && chg && !pending && !stopping?()=>void zeroWeigher():undefined}
      armed={monitor?.armed} pending={pending} hornMuted={monitor?.hornMuted} overloads={monitor?.hornMuted?0:overloads}
      result={decision} full={full} expand={()=>setFull(!full)}
      stages={active?<>
        <div className="grid grid-cols-2 gap-1.5">
        <button type="button" title={chargeHint} className="hmi-btn kkey hmi-btn-start" disabled={chargePaused ? (pending || stopping) : (!canOrder || pending)} onClick={()=>{setChargeError('');showCharge(true)}}><Play className="w-5 h-5" />بدء شحن</button>
        <button type="button" className="hmi-btn kkey hmi-btn-stop" disabled={!monitor?.charge || chargePaused || !canStageStop} onClick={()=>void command('chargePause')}><Square className="w-5 h-5" />ايقاف شحن</button>
        <button type="button" title={doseMixHint||undefined} className="hmi-btn kkey hmi-btn-start" disabled={!canDoseMix} onClick={()=>void command('doseMixStart')}><Play className="w-5 h-5" />بدء تنسيب وخلط</button>
        <button type="button" className="hmi-btn kkey hmi-btn-stop" disabled={!canStageStop} onClick={()=>void command('doseMixStop')}><Square className="w-5 h-5" />ايقاف تنسيب وخلط</button>
        </div>
        {doseMixHint && <p dir="rtl" className="text-[11px] leading-snug text-amber-300/90">{doseMixHint}</p>}
        <button type="button" className="hmi-btn hmi-btn-neutral w-full" disabled={!control} onClick={()=>setDoseSettingsOpen(true)}><SlidersHorizontal className="w-4 h-4"/>حدود التنسيب والسرعات لكل خزان</button>
        <button type="button" className="hmi-btn hmi-btn-neutral w-full" disabled={!control} onClick={()=>setProcessSettingsOpen(true)}><Timer className="w-4 h-4"/>أزمنة تفريغ الخلاط</button>
        <fieldset className="space-y-1.5" disabled={pending}>
          <legend className="text-[11px] font-extrabold mb-0.5">وجهة الخام النهائي للطحن</legend>
          <div className="grid grid-cols-2 gap-1.5 grind-pair">
          <label className="grind-opt"><input type="radio" name="grind-destination" value="pellet" checked={!grindExtruder} onChange={()=>setGrindExtruder(false)}/> مكبس</label>
          <label className="grind-opt"><input type="radio" name="grind-destination" value="extruder" checked={grindExtruder} onChange={()=>setGrindExtruder(true)}/> إكسترودر</label>
          </div>
        </fieldset>
        <div className="grid grid-cols-2 gap-1.5">
        <button type="button" title={grindHint||undefined} className="hmi-btn kkey hmi-btn-start" disabled={!canGrind} onClick={()=>void command('grindStart')}><Play className="w-5 h-5" />بدء طحن</button>
        <button type="button" className="hmi-btn kkey hmi-btn-stop" disabled={!canStageStop} onClick={()=>void command('grindStop')}><Square className="w-5 h-5" />ايقاف طحن</button>
        </div>
        {chg && monitor?.mode===2 && <p dir="rtl" className="text-xs text-amber-300">الشحن بمتابعة المشغّل بالنظر. استخدم «إيقاف فوري» قبل الامتلاء.</p>}
      </>:undefined}
      tools={active?<>
        <OrderDesk image={live?image:undefined} alarm={live?monitor?.alarm:undefined} weight={live?frame?.weightKg:null} edit={!!setup} manage={manage} dispatch={dispatch} target={frame&&frame.rack!=null&&frame.slot!=null?{ip:frame.ip,port:frame.port,rack:frame.rack,slot:frame.slot}:undefined} order={order} refresh={()=>{setOrder(undefined);reload(v=>v+1)}}/>
      </>:undefined}>
    <S7Synoptic
      quality={quality}
      targets={active?order?.targets:undefined}
      names={active?order?.names:undefined}
      dose={active?monitor?.dose:null}
      tankMaterials={tankMaterialNames}
      image={image}
      charge={monitor?.charge}
      chargeStep={monitor?.step}
      onTankSettings={active?setSettingsTank:undefined}
      weightKg={image?frame?.weightKg:null}
      toggle={modeOk && monitor?.mode===1 && !pending && !stopping?submit:undefined}
      eventText={decision || undefined}
      sampledAt={frame?.sampledAt}
      emergencyAlarm={monitor?.alarm}
      statusSummary={statusSummary}
      orderCounts={monitor?.orderPlanned!=null && monitor?.orderDone!=null?{planned:monitor.orderPlanned,done:monitor.orderDone}:undefined}
      canToggleTags={canToggleTags}
    />
    </LineKeypad>
    {active && <DosePlanPanel order={order} dose={monitor?.dose} tk={monitor?.tk} speed={monitor?.speed}/>}
  </div>;
  return full?createPortal(view,document.body):view;
}
