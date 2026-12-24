import test from 'node:test';
import assert from 'node:assert/strict';
import {recipeCapacity} from '../src/components/RecipeCapacity';

test('separate counts and weights exclude oil and paused rows',()=>{
  const silo={enabled:true,manual:false,oil:false,kg:'40'};
  const manual={...silo,manual:true,kg:'0.5'};
  const rows=[...Array(10).fill(silo),...Array(10).fill(manual),{...manual,oil:true},{...silo,enabled:false}];
  assert.deepEqual(recipeCapacity(rows),{silo:10,manual:10,siloKg:400,manualKg:5,error:''});
  for(const row of [silo,manual]){
    assert.ok(recipeCapacity([row]).error);
    assert.ok(recipeCapacity([...rows,row]).error);
  }
  assert.equal(recipeCapacity([silo,manual]).error,'');
});
