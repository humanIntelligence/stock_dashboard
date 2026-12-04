const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const clone=x=>JSON.parse(JSON.stringify(x));
const date='2026-12-03',old='2026-12-02';
const rows=Array.from({length:10},(_,i)=>({id:'SZ'+String(i).padStart(6,'0'),name:'股票'+i,limit:true,industry:'银行',concepts:[],pct:i}));
const views=Object.fromEntries(['all','limit','high','both'].flatMap(f=>['name','pct'].map(s=>[f+':'+s,'list'])));
const summary={date,dim:'industry',high:'yearHigh',stats:{all:10,limit:10,high:0,both:0},peak:10,
  all:{key:'',name:'全部',views},groups:[{key:'银行',name:'银行',total:10,a:10,b:0,views}],
  lists:{list:{total:10,pages:['daily/pages/first.json','daily/pages/second.json']}},taxonomy:{source:'eastmoney-pool',industry:[{name:'银行'}]}};
const overview={date,report:{highSource:'ths-year'},summary,page:{date,rows:rows.slice(0,8)},summaryFiles:{'industry:yearHigh':'summary.json'},searchFile:'search.json'};
const source={format:3,version:'one',assetVersion:'one',dates:[date,old],date,poolIds:rows.map(r=>r.id),status:{state:'ok'},initial:overview,fullFile:'full.json',hotFile:'hot.json'};
const fixtures={
  ['daily/'+old+'/overview.json']:{...overview,date:old,page:{date:old,rows:rows.slice(0,8)}},
  'daily/pages/second.json':{date:old,rows:rows.slice(8)},
  'search.json':{lists:{list:rows.map(r=>r.id)},text:Object.fromEntries(rows.map(r=>[r.id,r.name]))},
  'manifest.json':{version:'one'},
  'full.json':{format:2,date,dates:[date,old],report:{},rows,signalPool:Object.fromEntries(rows.map(r=>[r.id,{...r,trend:'up',ma20:10,first:old,joinedAt:old}])),reviews:{},events:[],calendar:[old,date],poolTaxonomy:{}},
  'hot.json':{hot:{latest:date},hotTaxonomy:{},status:{state:'ok'}}};
for(const d of [date,old])for(const r of rows)fixtures[`daily/${d}/stocks/${r.id}.json`]={...r,ma20:10};
const calls=[],storage={};let pauseOld,started;
const ctx={window:{closebookBootstrap:clone(source)},URL,Date,Intl,location:{pathname:'/stock_dashboard/'},document:{baseURI:'https://example.github.io/stock_dashboard/'},
  localStorage:{getItem:k=>storage[k],setItem:(k,v)=>{storage[k]=v}},
  fetch:async url=>{const file=url.pathname.split('/data/')[1];calls.push(file);if(pauseOld&&file===`daily/${old}/overview.json`)await new Promise(resolve=>{pauseOld=resolve;started()});if(!(file in fixtures))throw Error('Unexpected file '+file);return {ok:true,json:async()=>clone(fixtures[file])}}};
vm.runInNewContext(fs.readFileSync('scripts/static-api.js','utf8'),ctx);
vm.runInNewContext(fs.readFileSync('scripts/scan-api.js','utf8'),ctx);
(async()=>{
  const api=ctx.window.closebookStaticApi;
  let state=await api('state');
  assert.equal(state.rows.length,8);assert.equal(state.scanPage.total,10);assert.equal(calls.length,0);
  const start=new Promise(resolve=>{started=resolve});pauseOld=true;
  const slow=api('state?date='+old);await start;
  await api('state');pauseOld();await slow;
  await api('pool',{action:'add',ids:[rows[0].id]});
  assert.equal(calls.at(-1),`daily/${date}/stocks/${rows[0].id}.json`);
  let before=calls.length;
  state=await api('state?date='+old+'&page=1');
  assert.equal(state.rows.length,2);assert.equal(state.rows[0].id,rows[8].id);assert.equal(calls.length,before+1);
  await api('state?date='+old+'&page=1');assert.equal(calls.length,before+1);
  state=await api('state?q='+encodeURIComponent('股票9'));
  assert.equal(state.scanPage.total,1);assert.equal(state.rows[0].id,rows[9].id);assert.equal(state.rows[0].ma20,undefined);
  assert.equal((await api('stock?id='+rows[9].id+'&date='+date)).ma20,10);
  assert.equal(calls.includes('full.json'),false);
  state=await api('state?view=hot');assert.equal(state.hot.latest,date);assert.equal(calls.includes('full.json'),false);
  state=await api('state?view=pool');assert.equal(state.pool[rows[0].id].trend,'up');assert.equal(calls.filter(f=>f==='full.json').length,1);
  await api('pool',{action:'remove',ids:[rows[0].id]});
  state=await api('state');assert.equal(state.pool[rows[0].id],undefined);
  await api('pool',{action:'restore',ids:[rows[0].id]});
  assert.ok((await api('state')).pool[rows[0].id]);
  before=calls.length;await api('state?refresh=1');assert.equal(calls.length,before+1);assert.equal(calls.at(-1),'manifest.json');
  console.log('Daily snapshots: first page only, pagination, search, lazy details/pool, races and local removals passed');
})().catch(e=>{console.error(e);process.exitCode=1});
