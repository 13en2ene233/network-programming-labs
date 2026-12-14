import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
const source=await readFile(new URL('../frontend/js/pagination.js',import.meta.url),'utf8');
const {pageTarget}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
assert.equal(pageTarget(1,25,'forward10'),11);
assert.equal(pageTarget(21,25,'forward10'),25);
assert.equal(pageTarget(8,25,'back10'),1);
assert.equal(pageTarget(25,25,'back10'),15);
assert.equal(pageTarget(8,25,'last'),25);
assert.equal(pageTarget(8,25,'first'),1);
assert.equal(pageTarget(1,1,'last'),1);
assert.equal(pageTarget(1,1,'previous'),1);
console.log('Pagination boundary checks passed');

// Exercise the actual controller with lightweight button elements.
const {createPager}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const created=[];
function button(){return {dataset:{},insertAdjacentElement(){},disabled:false};}
globalThis.document={createElement(){const el=button();created.push(el);return el;}};
const previous=button(),next=button(),changes=[];
const pager=createPager(previous,next,page=>changes.push(page));
const byAction=action=>created.find(el=>el.dataset.pageAction===action);
pager.update(1,501);
assert.equal(previous.disabled,true);
byAction('forward10').onclick();assert.deepEqual(changes,[11]);
pager.update(26,501);
assert.equal(next.disabled,true);assert.equal(byAction('last').disabled,true);
byAction('back10').onclick();assert.deepEqual(changes,[11,16]);
pager.update(16,501,true);byAction('first').onclick();assert.deepEqual(changes,[11,16]);
assert.ok(created.every(el=>el.disabled));
pager.update(1,0);assert.ok(created.every(el=>el.disabled));
console.log('Pagination controller checks passed');
