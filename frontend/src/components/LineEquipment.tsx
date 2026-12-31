import {PneumaticGate,FinnedMotor,SegDigit,MachineDefs,ScrewConveyor,BucketElevator,RibbonMixer} from './SynopticPIDCanvas';

export const meters = [['المطلوب','#38bdf8'],['الفعلي','#34d399'],['الطاير','#fb7185']] as const;
const metal='url(#lineSteel)', edge='#546b7d';
const repeat=(n:number)=>Array.from({length:n},(_,i)=>i);

export function LineDefs(){
  return <>
    <MachineDefs/>
    {/* Classic SCADA mimic backdrop: saturated teal like legacy feed-mill screens */}
    <linearGradient id="lineBackdrop" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stopColor="#0e7a72"/>
      <stop offset="50%" stopColor="#095e59"/>
      <stop offset="100%" stopColor="#05423e"/>
    </linearGradient>
    {/* Very subtle technical dot grid over the teal */}
    <pattern id="lineGrid" width="28" height="28" patternUnits="userSpaceOnUse">
      <circle cx="14" cy="14" r="0.8" fill="#ffffff" opacity="0.16"/>
    </pattern>
    {/* Multi-stop brushed stainless steel cylindrical gradients */}
    <linearGradient id="lineSteel" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stopColor="#7d9cae"/>
      <stop offset="18%" stopColor="#bcd2df"/>
      <stop offset="38%" stopColor="#eef4f8"/>
      <stop offset="55%" stopColor="#aec6d4"/>
      <stop offset="82%" stopColor="#829cae"/>
      <stop offset="100%" stopColor="#67808f"/>
    </linearGradient>
    <linearGradient id="lineBeacon" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#cbd8e3"/>
      <stop offset="100%" stopColor="#546b7f"/>
    </linearGradient>
    <linearGradient id="lineGlass" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#527a89"/>
      <stop offset="50%" stopColor="#33545f"/>
      <stop offset="100%" stopColor="#223f49"/>
    </linearGradient>
    <linearGradient id="shaftSteel" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#a8bfd2"/>
      <stop offset="35%" stopColor="#eef4f9"/>
      <stop offset="65%" stopColor="#6d869c"/>
      <stop offset="100%" stopColor="#33465a"/>
    </linearGradient>
    <linearGradient id="binBody" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stopColor="#aebfca"/>
      <stop offset="22%" stopColor="#e6eef3"/>
      <stop offset="50%" stopColor="#ffffff"/>
      <stop offset="78%" stopColor="#d3dfe6"/>
      <stop offset="100%" stopColor="#9fb4c0"/>
    </linearGradient>
    <linearGradient id="binHeaderUpper" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#22b8cf"/>
      <stop offset="100%" stopColor="#0e7fa8"/>
    </linearGradient>
    <linearGradient id="binHeaderFloor" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#fbbf24"/>
      <stop offset="100%" stopColor="#d97706"/>
    </linearGradient>
    <linearGradient id="hopperSteel" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stopColor="#8fa9b8"/>
      <stop offset="32%" stopColor="#d3dfe7"/>
      <stop offset="55%" stopColor="#f4f8fa"/>
      <stop offset="85%" stopColor="#a5bcca"/>
      <stop offset="100%" stopColor="#768fa0"/>
    </linearGradient>
    <linearGradient id="scaleBezel" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stopColor="#102133"/>
      <stop offset="50%" stopColor="#060f1a"/>
      <stop offset="100%" stopColor="#0c1b2c"/>
    </linearGradient>
    <filter id="segGlow" x="-10%" y="-10%" width="120%" height="120%">
      <feGaussianBlur stdDeviation="0.9" result="blur"/>
      <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    <filter id="softGlow" x="-25%" y="-25%" width="150%" height="150%">
      <feGaussianBlur stdDeviation="2.5" result="blur"/>
      <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
    <pattern id="sieveMesh" width="6" height="6" patternUnits="userSpaceOnUse">
      <path d="M0 0H6V6" stroke="#5b7a8c" strokeWidth="0.7" opacity="0.65" fill="none"/>
    </pattern>
  </>;
}

// Dashes distinguish missing data from measured zero (dimmed: a powered-off LED window).
export function WeightMeter({title,color,x,y,scale=1,value,cached=false,glow=true,label}:{title:string;color:string;x:number;y:number;scale?:number;value?:number|null;cached?:boolean;glow?:boolean;label?:string}){
  const text=typeof value==='number' && Number.isFinite(value)?value.toFixed(2):null;
  const digits=text?.replace('.','').padStart(5,' ') ?? '-----';
  const width=digits.length*19+(text?6:0);
  // Labeled readout panel (dose rows): the reading name printed inside the window, like the tank-number badge.
  const px=label?-34:-31, py=label?-17:-12, pw=label?68:62, ph=label?34:24;
  return <g data-meter={title} transform={`translate(${x},${y}) scale(${scale})`}>
    <title>{`${cached?"الوزن CW · آخر قراءة":title} · كجم · ${text??"---"}`}</title>
    <rect x={px} y={py} width={pw} height={ph} rx="5" fill="#02070e" stroke={label?color:"#1e3448"} strokeOpacity={label?.55:1} strokeWidth={label?1.2:1.1}/>
    <path d={`M${px+3} ${py+1.5}H${-px-3}`} stroke="#334f6a" strokeWidth="0.6" opacity="0.5"/>
    <path d={`M${px+2.5} -6v12`} stroke={color} strokeWidth="2.6" strokeLinecap="round" opacity="0.9"/>
    {label && <text y="-9" textAnchor="middle" fill={color} fontSize="10.5" fontWeight="800" fontFamily="Cairo, system-ui, sans-serif">{label}</text>}
    <g transform={label?`translate(-27 -1) scale(${54/width} .58)`:`translate(-25 -9) scale(${53/width} .6)`} opacity={text?1:.32} filter={text&&glow?'url(#segGlow)':undefined}>
      {[...digits].map((ch,i)=><SegDigit key={i} ch={ch} x={i*19+(text && i>=digits.length-2?6:0)} y={0} on={color}/>)}
      {text && <circle cx={(digits.length-2)*19+1} cy={28} r={3.4} fill={color}/>}
    </g>
  </g>;
}

export function DoseBin({x,n,target,actual,flight,material}:{target?:number|null;actual?:number|null;flight?:number|null;material?:string|null;x:number;n:number}){
  const floor=n>6;
  const accent=floor?'url(#binHeaderFloor)':'url(#binHeaderUpper)';
  const ring=floor?'#f59e0b':'#38bdf8';
  // اسم الخامة في شريط مخصص فوق التاج (سطر أو سطران متوازنان) بخط واضح وهالة قراءة، بلا صندوق مزاحم للبوابات.
  const nameLines=(()=>{if(!material)return [] as string[];const words=material.split(/\s+/).filter(Boolean);const est=(s:string)=>s.length*5.9;
    if(est(material)<=76||words.length<2)return [material];
    let best:[string,string]=[words[0],words.slice(1).join(' ')],score=Number.POSITIVE_INFINITY;
    for(let i=1;i<words.length;i++){const a=words.slice(0,i).join(' '),b=words.slice(i).join(' ');const sc=Math.abs(est(a)-est(b))+Math.max(0,est(a)-76)*3+Math.max(0,est(b)-76)*3;if(sc<score){score=sc;best=[a,b]}}
    return best;})();
  return <g className="s7-vessel" transform={`translate(${x},284)`}>
    {material && <g data-material-label={n}>
      <rect x="-40" y="-32" width="80" height="28" rx="7" fill="#063f3c" fillOpacity="0.97" stroke={ring} strokeWidth="1.2"/>
      <line x1="0" y1="-4" x2="0" y2="9" stroke={ring} strokeWidth="1.4" opacity="0.8"/>
      {nameLines.map((line,i)=><text key={i} x="0" y={nameLines.length>1?-21+i*12:-12} textAnchor="middle" fill="#eafffb" fontSize="11" fontWeight="800" fontFamily="Cairo, system-ui, sans-serif" {...(line.length*5.9>74?{textLength:74,lengthAdjust:'spacingAndGlyphs'}:{})}>{line}{i<nameLines.length-1?' ':''}</text>)}
    </g>}
    {/* Discharge cone */}
    <path d="M-33 137H33L10 170H-10Z" fill="url(#hopperSteel)" stroke={edge} strokeWidth="1.2"/>
    {/* Main tank housing with metallic depth */}
    <rect x="-35" y="10" width="70" height="127" rx="7" fill="url(#binBody)" stroke="#3d5a6e" strokeWidth="1.6"/>
    {/* Subtle vertical metallic highlight */}
    <rect x="-31" y="45" width="4" height="86" rx="2" fill="#ffffff" opacity="0.35"/>
    {/* Header badge */}
    <rect x="-32" y="13" width="64" height="24" rx="5" fill={accent}/>
    <rect x="-31" y="14" width="62" height="10" rx="4" fill="#ffffff" opacity="0.18"/>
    <text y="31" textAnchor="middle" fill="#04111d" fontSize="17" fontFamily="JetBrains Mono, monospace" fontWeight="900">{String(n).padStart(2,'0')}</text>
    {/* Flange collar & structural legs */}
    <path d="M-36 137H36" stroke={edge} strokeWidth="3.2" strokeLinecap="round"/>
    <path d="M-13 168H13" stroke={ring} strokeWidth="2" opacity="0.8"/>
    <path d="M-32 138V175H-26M32 138V175H26" stroke="#546b7d" strokeWidth="2.8" fill="none" strokeLinecap="round" opacity="0.8"/>
    {material && <title>{`TK ${n} · ${material}`}</title>}
    {meters.slice(0,2).map(([title],i)=>{const v=[target,actual][i]??null;const shown=typeof v==='number'&&Number.isFinite(v)?v.toFixed(2):null;const deep=i===0?'#1d4ed8':'#c2410c';
      return <g key={title} data-meter={title}>
        <title>{`${title} · ${n} · كجم · ${shown??'---'}`}</title>
        <text x="0" y={56+i*48} textAnchor="middle" fill={deep} fontSize="11" fontWeight="800" fontFamily="Cairo, system-ui, sans-serif">{title}</text>
        <text x="0" y={80+i*48} textAnchor="middle" fill={shown?(i?'#7c2d12':'#172554'):'#8aa0b4'} fontSize="17" fontWeight="900" fontFamily="'JetBrains Mono', monospace">{shown??'–––'}</text>
      </g>})}
    <rect x="-8" y="169" width="16" height="13" rx="2" fill={metal} stroke={edge} strokeWidth="1.1"/>
  </g>;
}

type Props={liftScale?:number;motorLeft?:boolean;mixerGate?:boolean;compactMix?:boolean;motorRight?:boolean;tallScrew?:boolean;beacon?:boolean;kind:'gate'|'lift'|'screw'|'mill'|'mix'|'fan'|'pump'|'screen'|'horn';w:number;c:string;run:boolean;fault:boolean;live:boolean};
export function MachineArt({liftScale=1,motorLeft,mixerGate,compactMix,motorRight,tallScrew,beacon,kind,w,c,run,fault,live}:Props){
  const trim=c;
  const motor=(x:number,y:number,scale:number)=><FinnedMotor x={x} y={y} scale={scale} run={run} fault={fault} isLive={live}/>;
  const spin=run?'anim-gear-cw':'';
  const activeAccent=fault?'#fb7185':run?'#34d399':'#647c92';
  switch(kind){
    case 'lift':return <g transform={`scale(${liftScale}) translate(-260 -62)`} data-lift-height={w}><BucketElevator height={w/liftScale} motorLeft={motorLeft} run={run} fault={fault} isLive={live} stroke={c}/></g>;
    case 'screw':return <g transform={`scale(${w/470} ${tallScrew?.70:.58}) translate(-817 -520)`}><ScrewConveyor run={run} fault={fault} isLive={live} stroke={c} compact motorRight={motorRight}/></g>;
    case 'mix':return <g transform={`scale(${compactMix?.60:.62} ${compactMix?.68:.64}) translate(-670 -396)`}><RibbonMixer run={run} fault={fault} isLive={live} stroke={c}/></g>;
    case 'mill':return <g transform={`scale(${w/94})`} data-machine-art="hammer-mill">
      <path d="M-19 -31H19L13 -18H-13Z" fill="url(#hopperSteel)" stroke={edge} strokeWidth="1.8"/>
      <path d="M-23 -18A23 23 0 1 1 -4 23H-15Q-23 23 -23 15Z" fill="url(#binBody)" stroke={run?'#34d399':fault?'#f43f5e':edge} strokeWidth="2.4"/>
      <circle cx="-2" cy="-1" r="15.5" fill="#07111c" stroke="#9ab2c6" strokeWidth="1.8"/>
      <circle cx="-2" cy="-1" r="12.5" fill="none" stroke={activeAccent} strokeWidth="0.9" strokeDasharray="3 3" opacity="0.7"/>
      <g className={run?'anim-gear-cw':''} transform="translate(-2 -1)">
        <circle r="4" fill="url(#shaftSteel)"/>
        <path d="M0 -13V-4M0 4V13M-13 0H-4M4 0H13M-9 -9L-3 -3M3 3L9 9M9 -9L3 -3M-3 3L-9 9" stroke={activeAccent} strokeWidth="2.4" strokeLinecap="round"/>
      </g>
      <path d="M-13 19V26M13 19V26M-24 26H22" stroke={edge} strokeWidth="2.6" strokeLinecap="round"/>
      <g transform="translate(-27 8) scale(.3)">{motor(0,0,1)}</g>
      {fault && <path d="M-7 -38L0 -29L7 -38" fill="none" stroke="#fda4af" strokeWidth="2.5" strokeLinecap="round"/>}
    </g>;
    case 'fan':return <g data-machine-art="centrifugal-blower">
      <path d="M-22 9A26 26 0 1 1 14 23H-8Q-22 23 -22 9Z" fill="url(#binBody)" stroke={run?'#34d399':fault?'#f43f5e':edge} strokeWidth="2.4"/>
      <path d="M2 -22H24V-8H12" fill="url(#hopperSteel)" stroke={run?'#34d399':fault?'#f43f5e':edge} strokeWidth="2" strokeLinejoin="round"/>
      <circle cx="-3" cy="-1" r="13.5" fill="#07111c" stroke="#9ab2c6" strokeWidth="1.8"/>
      <g className={spin}>{repeat(6).map(i=><path key={i} transform={`rotate(${60*i} -3 -1)`} d="M-3 -1Q-9 -12 -1 -13Q2 -8 -3 -1" fill={run?'#34d399':'#4d6478'} stroke={run?'#a7f3d0':'#7a93a8'} strokeWidth=".6"/>)}</g>
      <circle cx="-3" cy="-1" r="3.8" fill="url(#shaftSteel)"/>
      <g transform="translate(-30 20) scale(.28)">{motor(0,0,1)}</g>
      <path d="M-24 27H27M-15 23V27M17 23V27" stroke={edge} strokeWidth="2.5" strokeLinecap="round"/>
      {fault && <path d="M-8 -31L0 -22L8 -31" fill="none" stroke="#fda4af" strokeWidth="2.5" strokeLinecap="round"/>}
    </g>;
    case 'pump':return <g data-machine-art="oil-gear-pump">
      <path d="M-19 -14H15Q21 -14 21 -8V9Q21 15 15 15H-19Q-24 15 -24 9V-8Q-24 -14 -19 -14Z" fill="url(#binBody)" stroke={c} strokeWidth="2.2"/>
      <path d="M20 -7H28V1H20" fill="url(#hopperSteel)" stroke={edge} strokeWidth="1.6"/>
      {[-7,6].map((cx,index)=><g key={cx} transform={`translate(${cx},0)`}>
        <g className={run?(index===0?'anim-gear-cw':'anim-gear-ccw'):''}>
          <circle r="7" fill="#07111c" stroke={run?'#fbbf24':'#7e96aa'} strokeWidth="1.6"/>
          {repeat(6).map(i=><path key={i} d="M-1 -9H1V-6H-1Z" transform={`rotate(${60*i})`} fill={run?'#fbbf24':'#7e96aa'}/>)}
          <circle r="2.2" fill="url(#shaftSteel)"/>
        </g>
      </g>)}
      <g transform="translate(-28 18) scale(.27)">{motor(0,0,1)}</g>
      <path d="M-22 23H25M-16 15V23M17 15V23" stroke={edge} strokeWidth="2.4" strokeLinecap="round"/>
      {fault && <path d="M-7 -27L0 -19L7 -27" fill="none" stroke="#fda4af" strokeWidth="2.5" strokeLinecap="round"/>}
    </g>;
    case 'screen':return <g transform="rotate(8)">
      <path d="M-48 12l4 6 -4 4 4 6M44 12l4 6 -4 4 4 6" fill="none" stroke="#9ab2c6" strokeWidth="3" strokeLinecap="round"/>
      <g className={run?'anim-screen-vibe':undefined}>
        <rect x="-56" y="-14" width="112" height="28" rx="4" fill="url(#binBody)" stroke={run?'#34d399':fault?'#f43f5e':edge} strokeWidth="2.8"/>
        <rect x="-52" y="-10" width="104" height="20" rx="2" fill="url(#sieveMesh)"/>
        <path d="M-56 0H56" stroke={run?'#34d399':fault?'#f43f5e':edge} strokeWidth="2.6"/>{motor(-15,-9,.5)}
      </g>
    </g>;
    case 'horn':return beacon ? <g data-siren="rotating-beacon">
      {/* Siren 2: ambulance-style rotating beacon — base, dome and a spinning reflector */}
      {run && <circle cx="0" cy="-4" r="27" fill={c} fillOpacity="0.16" pointerEvents="none"/>}
      <rect x="-17" y="9" width="34" height="8" rx="2" fill="url(#lineSteel)" stroke={edge} strokeWidth="1.5"/>
      <path d="M-16 9A16 16 0 0 1 16 9Z" fill={run?c:'url(#lineSteel)'} stroke={run?'#fecaca':edge} strokeWidth="1.8"/>
      <g className={run?'anim-gear-cw':''} transform="translate(0 4)">
        <path d="M0 0L8 -4L8 4Z" fill={run?'#fff1f2':'#9db4c2'} opacity="0.95"/>
        <path d="M0 0L-8 -4L-8 4Z" fill={run?'#fecaca':'#71879a'} opacity="0.95"/>
        <circle r="3" fill="url(#shaftSteel)" stroke={edge} strokeWidth="0.8"/>
      </g>
    </g> : <g data-siren="megaphone">
      {/* Siren 1: big megaphone horn pointing right */}
      {run && [24,32,40].map(r=><path key={r} d={`M${14+r*.55} ${-r*.62}q10 ${r*.62} 0 ${r*1.24}`} fill="none" stroke={c} strokeWidth="2.2" strokeLinecap="round" opacity={1-(r-20)/26}/>)}
      <path d="M-20 -5L13 -13V13L-20 5Z" fill={run?c:'url(#lineSteel)'} stroke={run?'#fde68a':edge} strokeWidth="2" strokeLinejoin="round"/>
      <ellipse cx="14" cy="0" rx="4.5" ry="13" fill={run?'#7f1d1d':'#54707f'} stroke={run?'#fde68a':edge} strokeWidth="1.4"/>
      <path d="M-20 -5V5" stroke={edge} strokeWidth="3" strokeLinecap="round"/>
      <path d="M-13 5L-9 17H3L-3 6Z" fill={run?c:'url(#lineSteel)'} stroke={run?'#fde68a':edge} strokeWidth="1.6" strokeLinejoin="round"/>
    </g>;
    case 'gate':return <>
      <rect x={-w/2} y="-14" width={w} height="28" fill="transparent"/>
      <g transform={mixerGate ? `scale(${w/241} .8) translate(-705 -476)` : `scale(${w/146} ${w<=64?.62:.8}) translate(-445 -285)`}>
        <PneumaticGate mixer={mixerGate} active={run} available={live} stroke={live?(run?'#34d399':'#647c92'):'#f59e0b'}/>
      </g>
    </>;
  }
}
