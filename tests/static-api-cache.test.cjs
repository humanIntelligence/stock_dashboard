const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const clone = x => JSON.parse(JSON.stringify(x));
const currentRow = {id:'SZ000001',name:'当前股票',industry:'银行',concepts:[]};
const oldRow = {id:'SZ000002',name:'历史股票',industry:'地产',concepts:[]};
let publication = {date:'2026-12-03',dates:['2026-12-03','2026-12-02','2026-12-01'],
  rows:[currentRow],reviews:{},signalPool:{},events:[],calendar:['2026-12-03'],poolTaxonomy:{}};
const history = day => ({date:day,rows:[oldRow],report:{},taxonomy:{}});
const requested = [], storage = {};
let respond = async name => name==='latest.json'?clone(publication):history(name.slice(0,10));
const ctx = {window:{closebookBootstrap:clone(publication)},URL,Intl,Date,
  location:{pathname:'/stock_dashboard/'},document:{baseURI:'https://example.github.io/stock_dashboard/'},
  localStorage:{getItem:k=>storage[k],setItem:(k,v)=>{storage[k]=v}},
  fetch:async url=>{const name=url.pathname.split('/').pop();requested.push(name);return {ok:true,json:()=>respond(name)}}};
vm.runInNewContext(fs.readFileSync('scripts/static-api.js','utf8'),ctx);
(async()=>{
  const api=ctx.window.closebookStaticApi;
  assert.equal((await api('state')).date,publication.date);
  assert.equal(requested.length,0);
  let release, started;
  let requestedHistory=new Promise(resolve=>{started=resolve});
  respond=()=>new Promise(resolve=>{release=resolve;started()});
  const a=api('state?date=2026-12-02'),b=api('state?date=2026-12-02');
  await requestedHistory;
  assert.equal(requested.join(','),'2026-12-02.json');
  release(history('2026-12-02'));
  await Promise.all([a,b]);
  await api('state');
  assert.equal((await api('state?date=2026-12-02')).rows[0].id,oldRow.id);
  assert.equal(requested.length,1); // Return to latest and revisit history without network.

  respond=async name=>name==='latest.json'?clone(publication):history(name.slice(0,10));
  await api('state?refresh=1');
  await api('state?date=2026-12-02');
  assert.equal(requested.length,2); // An unchanged publication retains historical cache.
  publication={...publication,revision:2};
  await api('state?refresh=1');
  await api('state?date=2026-12-02');
  assert.equal(requested.filter(n=>n==='2026-12-02.json').length,2);

  respond=async()=>{throw Error('temporary failure')};
  await assert.rejects(api('state?date=2026-12-01'),/temporary failure/);
  respond=async name=>history(name.slice(0,10));
  assert.equal((await api('state?date=2026-12-01')).date,'2026-12-01');
  assert.equal(requested.filter(n=>n==='2026-12-01.json').length,2);

  publication={...publication,revision:3};
  respond=async()=>clone(publication);
  await api('state?refresh=1');
  requestedHistory=new Promise(resolve=>{started=resolve});
  respond=()=>new Promise(resolve=>{release=resolve;started()});
  const slow=api('state?date=2026-12-02');
  await requestedHistory;
  await api('state');
  release(history('2026-12-02'));
  await slow;
  const before=requested.length;
  await api('pool',{action:'add',ids:[currentRow.id]});
  assert.ok((await api('state')).pool[currentRow.id]);
  await api('pool',{action:'remove',ids:[currentRow.id]});
  assert.equal(Object.keys((await api('state')).pool).length,0);
  assert.equal(requested.length,before); // Local selections never wait for the network.
  console.log('Static API cache: switching, deduplication, refresh, retries and request races passed');
})().catch(e=>{console.error(e);process.exitCode=1});
