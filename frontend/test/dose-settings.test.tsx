import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {DoseSettingsDialog,gramsToKgText,kgToGrams} from '../src/components/DoseSettingsDialog';

test('DTS1 kg/grams conversion for per-tank dose settings',()=>{
  assert.equal(kgToGrams('100'),100_000);
  assert.equal(kgToGrams('2.5'),2_500);
  assert.equal(kgToGrams('0.001'),1);
  assert.equal(kgToGrams(' 12.250 '),12_250);
  assert.equal(kgToGrams(''),undefined);
  assert.equal(kgToGrams('1.0001'),undefined);
  assert.equal(kgToGrams('-5'),undefined);
  assert.equal(kgToGrams('abc'),undefined);
  assert.equal(gramsToKgText(20000),'20');
  assert.equal(gramsToKgText(2500),'2.5');
  assert.equal(gramsToKgText(0),'0');
});

test('dose settings dialog renders the per-tank limits table headings',()=>{
  const html=renderToStaticMarkup(<DoseSettingsDialog allowed={true} onClose={()=>undefined}/>);
  assert.match(html,/حدود التنسيب وسرعات الخزانات/);
  assert.match(html,/SP1/);
  assert.match(html,/SP2/);
  assert.match(html,/الوزن الطاير الافتراضي/);
  assert.match(html,/المتعلّم الآن/);
  assert.match(html,/تسامح/);
  assert.match(html,/حفظ الإعدادات وبثّها للـPLC/);
});
