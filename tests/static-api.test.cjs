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
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,0);
  await api('pool',{action:'add',ids:[row.id]});
  let state = await api('state?refresh=1');
  assert.equal(state.pool[row.id].trend,'up');
  assert.equal(state.poolDays.industry.BK001,1);
  await api('pool',{action:'remove',ids:[row.id]});
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,0);
  await api('pool',{action:'restore',ids:[row.id]});
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,1);
  assert.equal((await api('chart?id=SZ000001&date=2026-11-24'))[0][4],5);
  await api('state?date=2026-11-24');
  assert.ok(urls.every(u=>u.startsWith('https://example.github.io/stock_dashboard/data/')));
  delete latest.reviews.SZ000001;
  assert.equal((await api('state?refresh=1')).pool[row.id].trend,'pending');
  latest.signalPool={SZ000001:{...row,first:'2026-11-24',last:'2026-11-24',joinedAt:'2026-11-24'}};
  for (const key of Object.keys(storage)) delete storage[key];
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,1);
  await api('pool',{action:'remove',ids:[row.id]});
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,0);
  await api('pool',{action:'restore',ids:[row.id]});
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,1);
  // A saved selection and a newer review can both carry obsolete classification.
  // Published classification wins without losing removal preferences or trend.
  latest.reviews[row.id]={...row,industry:'旧行业',industries:[],industryCodes:['BK999'],concepts:['旧概念'],conceptCodes:['BK998']};
  Object.assign(latest.signalPool[row.id],{industry:'银行',industries:[],concepts:['金融科技'],conceptsAsOf:'2026-12-03',taxonomySource:'eastmoney-pool',classificationStatus:{industry:'ready',concepts:'ready'}});
  state=await api('state?refresh=1');
  assert.equal(state.pool[row.id].industry,'银行');
  assert.equal(JSON.stringify(state.pool[row.id].industries),'["银行"]');
  assert.equal(state.pool[row.id].industryCodes,undefined);
  assert.equal(JSON.stringify(state.pool[row.id].concepts),'["金融科技"]');
  assert.equal(state.pool[row.id].conceptCodes,undefined);
  assert.equal(state.pool[row.id].trend,'up');
  latest.signalPool[row.id].concepts=[];
  assert.equal((await api('state?refresh=1')).pool[row.id].concepts.length,0);
  await api('pool',{action:'remove',ids:[row.id]});
  latest.signalPool[row.id].concepts=['新概念'];
  assert.equal(Object.keys((await api('state?refresh=1')).pool).length,0);
  await api('pool',{action:'restore',ids:[row.id]});
  assert.equal((await api('state?refresh=1')).pool[row.id].concepts[0],'新概念');
  // Embedded first load works without any JSON request; later failure retains the snapshot.
  const offline = {...ctx, window:{closebookBootstrap:latest}, localStorage:{getItem:()=> 'null'}};
  let attempted=0;offline.fetch=async()=>{attempted++;throw Error('network unavailable')};
  vm.runInNewContext(fs.readFileSync('scripts/static-api.js','utf8'),offline);
  assert.equal((await offline.window.closebookStaticApi('state')).rows.length,1);
  assert.equal(attempted,0);
  const retained=await offline.window.closebookStaticApi('state?refresh=1');
  assert.equal(retained.rows.length,1);
  assert.match(retained.status.message,/网络更新失败/);
  console.log('Static API: subpath, dates, charts, local pool and missing reviews passed');
})().catch(e=>{console.error(e);process.exitCode=1});
