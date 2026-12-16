import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { evaluate } from '../web/inference.mjs';
const model = JSON.parse(readFileSync(new URL('../web/model.json', import.meta.url)));
const target = {from:'A',to:'B',hour:3,amount:690000,kind:'TRANSFER'};
const rows = [{from:'A',to:'C',hour:1,amount:100,kind:'PAYMENT'},
  {from:'B',to:'Q',hour:2,amount:440000,kind:'CASH_IN'}];

test('four browser scores match the ONNX replay in scripts/check_scoring_image.py', () => {
  const r = evaluate(model,target,rows);
  for (const [key,expected] of Object.entries({neither:.70993155, senderOnly:.95619839, receiverOnly:.29342639, both:.73268569})) {
    assert.ok(Math.abs(r[key]-expected)<1e-6, key);
  }
  assert.ok(Math.abs(r.neither + r.senderEffect + r.receiverEffect - r.both)<1e-10);
});
test('causal cutoff, attention normalization and empty histories', () => {
  const r = evaluate(model,target,[...rows,target,{...target,hour:4}]);
  assert.equal(r.both,evaluate(model,target,rows).both);
  const empty = evaluate(model,target,[]);
  assert.equal(empty.both,empty.neither);
  const many = evaluate(model,target,Array.from({length:12},(_,i)=>({...rows[0],amount:i+10})));
  assert.equal(many.sender.length,model.neighbors);
  for(let i=0;i<model.heads;i++) assert.ok(Math.abs(1-many.sender.reduce((s,r)=>s+r.attention[i],0))<1e-10);
});
