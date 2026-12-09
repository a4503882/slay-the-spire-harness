import test from 'node:test';
import assert from 'node:assert/strict';
import {count,duration,ratio,status,cardName,cardType,cardCost,cardFacts,capabilities,outcome,freshEntries} from '../src/sts_harness/desktop_web/ui_model.mjs';

test('unknown telemetry is never presented as zero',()=>{
  assert.equal(count(null),'—');assert.equal(count(undefined),'—');assert.equal(count(0),'0');
  assert.equal(duration(null),'—');assert.equal(duration(65),'1:05');assert.equal(duration(7200),'2:00:00');
});
test('health stays within valid progress range',()=>{
  assert.equal(ratio(74,80),92.5);assert.equal(ratio(100,80),100);assert.equal(ratio(-2,80),0);assert.equal(ratio(null,80),0);
});
test('controls match the run lifecycle',()=>{
  assert.equal(capabilities(null).start,false);
  assert.equal(capabilities({active:false,status:'idle'}).start,true);
  assert.deepEqual(capabilities({active:true,ready:true,paused:true,status:'paused'}),{start:false,pause:false,resume:true,stop:true,chat:true});
  assert.deepEqual(capabilities({active:true,ready:true,paused:false,status:'playing'}),{start:false,pause:true,resume:false,stop:true,chat:true});
  assert.equal(capabilities({active:true,status:'starting'}).stop,true);
  assert.equal(capabilities({active:true,ready:false,status:'stopping'}).chat,false);
});
test('card details use actual data, including X costs',()=>{
  assert.equal(cardCost({cost:-1}),'X');assert.equal(cardCost({cost:2,cost_for_turn:0}),'0');
  assert.equal(cardFacts({damage:6,block:5}),'6 伤害 · 5 格挡');
  assert.equal(cardType({type:'POWER'}),'能力');assert.equal(cardName({card_id:'Strike_R'}),'Strike_R');
});
test('untrusted descriptions remain literal strings',()=>{
  assert.equal(cardFacts({description:'<script>attack()</script>'}),'<script>attack()</script>');
  assert.equal(cardName({name:'<img onerror="attack()">'}),'<img onerror="attack()">');
});
test('paused and stopped outcomes have distinct presentation',()=>{
  assert.equal(status({status:'pausing'})[0],'等待暂停');
  assert.equal(status({status:'paused'})[0],'已暂停');
  assert.equal(outcome('OPERATOR_STOPPED'),'主动结束');
  assert.equal(outcome('DEFEAT_COMBAT'),'战斗败北');
});
test('overlapping poll responses never duplicate transcript entries',()=>{
  const entries=[{id:4},{id:5},{id:6}];
  assert.deepEqual(freshEntries(entries,5),[{id:6}]);
  assert.deepEqual(freshEntries(entries,6),[]);
});
