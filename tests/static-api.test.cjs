const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const row = {id:'SZ000001', name:'测试', trend:'up'};
const latest = {dates:['2026-11-24'], date:'2026-11-24', rows:[row], reviews:{SZ000001:row},
  events:[{id:row.id,day:'2026-11-24',industry:['BK001'],concepts:['BK002']}],
  calendar:['2026-11-24'], poolTaxonomy:{source:'eastmoney-grid'}};
const storage = {};
const urls = [];
const ctx = {window:{}, URL, Intl, Date, location:{pathname:'/stock_dashboard/'}, document:{baseURI:'https://example.github.io/stock_dashboard/'},
  localStorage:{getItem:k=>storage[k],setItem:(k,v)=>{storage[k]=v}},
  fetch:async url=>{urls.push(url.href);return {ok:true,json:async()=>JSON.parse(JSON.stringify(url.href.includes('charts-')?{SZ000001:[[1,2,3,4,5]]}:latest))}}};
vm.runInNewContext(fs.readFileSync('scripts/static-api.js','utf8'),ctx);
(async()=>{
  const api = ctx.window.closebookStaticApi;
  assert.equal(Object.keys((await api('state')).pool).length,0);
  await api('pool',{action:'add',ids:[row.id]});
  let state = await api('state');
  assert.equal(state.pool[row.id].trend,'up');
  assert.equal(state.poolDays.industry.BK001,1);
  await api('pool',{action:'remove',ids:[row.id]});
  assert.equal(Object.keys((await api('state')).pool).length,0);
  await api('pool',{action:'restore',ids:[row.id]});
  assert.equal(Object.keys((await api('state')).pool).length,1);
  assert.equal((await api('chart?id=SZ000001&date=2026-11-24'))[0][4],5);
  await api('state?date=2026-11-24');
  assert.ok(urls.every(u=>u.startsWith('https://example.github.io/stock_dashboard/data/')));
  delete latest.reviews.SZ000001;
  assert.equal((await api('state')).pool[row.id].trend,'pending');
  console.log('Static API: subpath, dates, charts, local pool and missing reviews passed');
})().catch(e=>{console.error(e);process.exitCode=1});
