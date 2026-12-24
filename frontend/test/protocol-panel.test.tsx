import test from 'node:test';
import assert from 'node:assert/strict';
import {JSDOM} from 'jsdom';
import React, {act} from 'react';
import {createRoot} from 'react-dom/client';

test('protocol selection is exclusive and diagnostics follow activation',async()=>{
  const {window:w}=new JSDOM('<main></main>',{url:'http://plant.test/'});
  const profile={enabled:false,ip:'192.168.0.1',port:102,rack:0,slot:1};
  Object.assign(globalThis,{window:w,document:w.document,localStorage:w.localStorage,
    sessionStorage:w.sessionStorage,IS_REACT_ACT_ENVIRONMENT:true,confirm:()=>true,
    fetch:async(url:string,init:RequestInit)=>Response.json(url.endsWith('status')?
      {motor:true,sensor:false}:init.body?JSON.parse(String(init.body)):profile)});
  const {default:Panel}=await import('../src/components/ProtocolPanel');
  const main=w.document.querySelector('main')!;
  const root=createRoot(main);
  try {
    await act(async()=>root.render(<Panel allowed control advanced={<span>scanner</span>} saveKinco={async()=>{}}>{()=> <input value="502" readOnly/>}</Panel>));
    assert.equal(main.querySelectorAll('input').length,1);
    assert.match(main.textContent!,/Communication Test/);
    const select=main.querySelector('select')!;
    await act(async()=>{select.value='1';select.dispatchEvent(new w.Event('change',{bubbles:true}))});
    assert.deepEqual([...main.querySelectorAll('input')].map(e=>e.value),['192.168.0.1','102','0','1']);
    assert.doesNotMatch(main.textContent!,/scanner/);
    const click=async(label:string)=>act(async()=>{[...main.querySelectorAll('button')].find(b=>b.textContent!.includes(label))!.click()});
    await click('حفظ وتفعيل');
    assert.match(main.textContent!,/Active: Siemens/);
    await click('Communication Test');
    assert.equal(main.querySelector('input'),null);
    assert.match(main.textContent!,/Q0.0 · Active/);
    assert.match(main.textContent!,/Emergency_OK · Inactive/);
  } finally {await act(async()=>root.unmount());w.close()}
});
