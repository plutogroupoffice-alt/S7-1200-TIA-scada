import tags from '../../../plc/current/mapping/IO.csv?raw';
import type {ChargeRoute} from './LineStream';

// ---------- خريطة العناوين المشتركة من PLC ----------
// Vite and the test loader consume the same two leading CSV columns.
const rows=tags.trim().split(/\r?\n/).slice(1).map(line=>{
  const [address,name]=line.split(',');
  return [address,name] as const;
});
export const trips=rows.filter(([address])=>address.startsWith('%I'));
export const addresses:Readonly<Record<string,string>>=Object.freeze(
  Object.fromEntries(rows.map(([address,name])=>[name.toLowerCase(),address]))
);
export const doseBin=(q:string)=>{
  const tag=rows.find(([address])=>address===q)?.[1];
  return tag?.toLowerCase().startsWith('tk_') ? Number(tag.slice(3)) : undefined;
};

// ---------- نقاط مراقبة مسار الشحن بترتيب الطلب من PLC ----------
export const chargeSourceName = (source:ChargeRoute['source']) => source===1?'هوبر استقبال خارجي':'هوبر استقبال داخلي';
export const chargeGate = ({tank,source}:ChargeRoute) => source===1 ? tank+1 : tank+7;

export function receivingPoints(route:ChargeRoute){
  const gate=chargeGate(route);
  const points=[{tag:`gt_${gate}`,name:`G${gate} · بوابة الخزان`}];
  const add=(tag:string,name:string)=>points.push({tag,name});
  if(route.source===4){
    add('srw_3','المسار الداخلي');
    add('saq_2','ساقية ٢');
    add('srw_4','هوبر استقبال داخلي');
  }else{
    add('srw_2','المسار الخارجي');
    if(route.grind){
      add('saq_3','ساقية ٣');
      add('mill_1','مجرشة ١');
      add('f_mill_1','فيدر ١');
    }
    add('gt_1','G1 · أمر التوجيه');
    add('saq_1','ساقية ١');
    add('srw_1','هوبر استقبال خارجي');
  }
  return points.map(({tag,name})=>({name,q:addresses[tag],i:addresses[tag+'_ov']}));
}

// ---------- تشخيص التعاقب من البتات المقروءة فقط ----------
// Monitor only the fixed stretches. No inference of motion, gate position or route.
export function sequenceIssues(image:Record<string,boolean>){
  const paths=[
    ['srw_1','saq_1'], ['srw_4','saq_2','srw_3'], ['f_mill_1','mill_1'],
    ['srw_6','saq_4','vaib_1'], ['f_mill_2','mill_2'],
    ['srw_7','saq_5','srw_8'],
  ].map(path=>path.map(name=>addresses[name]));
  return paths.flatMap(path=>path.slice(1).flatMap((next,i)=>image[path[i]]===true && image[next]===false?[`${path[i]} ON / ${next} OFF`]:[]));
}
