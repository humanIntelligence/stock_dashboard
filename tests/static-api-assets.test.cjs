const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const clone = x => JSON.parse(JSON.stringify(x));
const row={id:'SZ000001',name:'测试',trend:'up',ma20:10,ma60:9,first:'2026-11-26',joinedAt:'2026-11-26'};
let published={format:2,version:'one',assetVersion:'one',date:'2026-11-30',dates:['2026-11-30'],
  rows:[row],signalPool:{[row.id]:row},reviews:{},events:[],poolTaxonomy:{},calendarEncoded:{start:'2026-11-26',open:'11001'}};
const calls=[],storage={};
let failChart=false;
const ctx={window:{closebookBootstrap:clone(published)},URL,Date,Intl,
  location:{pathname:'/stock_dashboard/'},document:{baseURI:'https://example.github.io/stock_dashboard/'},
  localStorage:{getItem:k=>storage[k],setItem:(k,v)=>{storage[k]=v}},
  fetch:async(url,options)=>{
    const path=url.pathname.split('/data/')[1];calls.push({path,query:url.search,cache:options.cache});
    if(path==='manifest.json')return {ok:true,json:async()=>({version:published.version,file:'snapshot-'+published.version+'.json'})};
    if(path.startsWith('snapshot-'))return {ok:true,json:async()=>clone(published)};
    if(path.startsWith('charts/')){if(failChart)throw Error('chart unavailable');return {ok:true,json:async()=>[['2026-11-30',9,12,8,published.version==='one'?10:11]]}};
    throw Error('Unexpected large file: '+path);
  }};
vm.runInNewContext(fs.readFileSync('scripts/static-api.js','utf8'),ctx);
(async()=>{
  const api=ctx.window.closebookStaticApi;
  let state=await api('state');
  assert.equal(calls.length,0);
  assert.equal(state.pool[row.id].trend,'up');
  assert.equal(state.pool[row.id].ma20,10);
  assert.equal(state.pool[row.id].heldDays,3);
  await api('state?refresh=1');
  assert.equal(calls.map(c=>c.path).join(','),'manifest.json');
  const query='chart?id=SZ000001&date=2026-11-30';
  const [a,b]=await Promise.all([api(query),api(query)]);
  assert.equal(a[0][4],10);assert.equal(b[0][4],10);
  await api(query);
  assert.equal(calls.filter(c=>c.path.startsWith('charts/')).length,1);
  assert.equal(calls.at(-1).path,'charts/2026-11-30/SZ000001.json');
  assert.equal(calls.at(-1).cache,'default');
  await api('pool',{action:'remove',ids:[row.id]});
  published={...published,version:'two',assetVersion:'two'};
  state=await api('state?refresh=1');
  assert.equal(Object.keys(state.pool).length,0);
  failChart=true;
  await assert.rejects(api(query),/chart unavailable/);
  failChart=false;
  assert.equal((await api(query))[0][4],11);
  assert.equal(calls.at(-1).query,'?v=two');
  await api('pool',{action:'restore',ids:[row.id]});
  assert.equal((await api('state')).pool[row.id].heldDays,3);
  const count=calls.length;
  assert.equal((await api('chart?id=../../secret&date=2026-11-30')).length,0);
  assert.equal(calls.length,count);
  console.log('Compact assets: calendar, trends, tiny polls, per-stock charts, cache invalidation and retries passed');
})().catch(e=>{console.error(e);process.exitCode=1});
