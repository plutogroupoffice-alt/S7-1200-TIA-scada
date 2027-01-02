import {apiRequest} from '../api';
import type {ImageBits} from './S7Synoptic';

export const LINE_FRESH_MS=1800;
const POLL_MS=250, RETRY_MS=500;
export type LineTarget={ip:string;port:number;rack?:number|null;slot?:number|null};
export type LineEndpoint=LineTarget&{siemens:boolean};
export type LineQuality='LIVE'|'STALE'|'PARTIAL'|'DISCONNECTED';
export type ChargeRoute={tank:number; source:1|4; grind:boolean};
// DOS1 live dosing readback from PLC (grams per dosing tank 1..10).
export interface DoseReadback{net_g:number;actual_g:number[];error_g:number[];flight_g:number[];learned_g:number[];medium_g:number[];slow_g:number[]}
export type Snapshot=LineTarget&{epoch:number;sampledAt:number;ageMs?:number;quality?:'LIVE'|'PARTIAL';monitor?:{marker?:boolean;dualHorn?:boolean;lamps?:boolean;bench?:boolean;watchdog?:boolean;lineControl?:boolean;armed?:boolean;charge?:ChargeRoute|null;step?:number;hornMuted?:boolean;processFaulted?:boolean;orderPlanned?:number;orderDone?:number;mode:number;alarm:number;tk:number;speed:number;dose?:DoseReadback|null}|null;weightKg?:number|null;image:ImageBits};
type Update={frame?:Snapshot;expires?:number;targetChanged?:boolean};
export const lineKey=({ip,port,rack,slot}:LineTarget)=>`${ip}:${port}/${rack??0}/${slot??1}`;

// Each open F1 can read without depending on a hidden tab. The Runtime coalesces
// these requests into one S7 sample and never uses polling to renew permission.
export function lineStream(target:LineTarget,receive:(event:Update)=>void){
  let disposed=false,timer:number,request:AbortController|undefined,failures=0;
  async function poll(){
    if(disposed)return;
    const began=performance.now();
    request=new AbortController();
    const current=request;
    const signal=current.signal;
    const timeout=window.setTimeout(()=>current.abort(),LINE_FRESH_MS);
    let delay=RETRY_MS;
    try{
      const frame=await apiRequest<Snapshot>('GET','/api/plc/s7/line-io',undefined,signal);
      if(disposed)return;
      if(!frame || typeof frame.ip!=='string' || typeof frame.port!=='number')throw new Error('Invalid PLC response');
      if(lineKey(frame)!==lineKey(target)){
        failures=0;
        receive({targetChanged:true});
      }else{
        // Include cache age and conservatively budget the whole request. Do not
        // rely on the HMI and Runtime sharing the same wall clock.
        const expires=began+LINE_FRESH_MS-Math.max(0,frame.ageMs??0);
        if(signal.aborted || !(performance.now()<expires) || !frame.image ||
            !Number.isSafeInteger(frame.sampledAt) || frame.sampledAt<=0 || frame.sampledAt>8.64e15 ||
            !Number.isSafeInteger(frame.epoch))throw new Error('Stale PLC response');
        failures=0;
        receive({frame,expires});
        delay=frame.monitor && frame.quality!=='PARTIAL'?Math.max(20,POLL_MS-(performance.now()-began)):RETRY_MS;
      }
    }catch{
      failures=Math.min(failures+1,4);
      delay=Math.min(2000,RETRY_MS*failures);
      if(!disposed)receive({});
    }
    finally{
      window.clearTimeout(timeout);
      request=undefined;
      if(!disposed)timer=window.setTimeout(poll,delay);
    }
  }
  void poll();
  return ()=>{disposed=true;request?.abort();window.clearTimeout(timer)};
}
