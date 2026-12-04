/* Daily scans read prebuilt summaries/pages; the complete pool is lazy-loaded. */
(() => {
  if (window.closebookBootstrap?.format !== 3) return;
  let catalog=window.closebookBootstrap, current, serial=0, fullVersion, fullApi, refreshing;
  let memberVersion, memberSelection, memberPool;
  const cache=new Map(), key='closebook.pages.pool.v1:'+location.pathname.replace(/index\.html$/,'');
  const read=()=>{try{const value=JSON.parse(localStorage.getItem(key)||'{}');return value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.entries(value).filter(([,v])=>v&&v.row)):{} }catch{return {}}};
  const clone=value=>JSON.parse(JSON.stringify(value));
  async function fetchJson(file,mode='default') {
    const response=await fetch(new URL('data/'+file,document.baseURI),{cache:mode});
    if(!response.ok)throw Error('数据加载失败，请重试（'+response.status+'）');
    return response.json();
  }
  function get(file,source=catalog) {
    const url=file+'?v='+source.assetVersion;
    if(!cache.has(url)) {
      const promise=fetchJson(url).catch(error=>{if(cache.get(url)===promise)cache.delete(url);throw error});
      if(cache.size>=256)cache.delete(cache.keys().next().value);
      cache.set(url,promise);
    }
    return cache.get(url);
  }
  async function refresh() {
    if(!refreshing)refreshing=(async()=>{
      const manifest=await fetchJson('manifest.json','no-store');
      if(manifest.version===catalog.version)return;
      if(!manifest.scanFile)throw Error('页面快照版本暂不可用');
      const next=await fetchJson(manifest.scanFile);
      if(next.format!==3)throw Error('页面快照格式不符');
      catalog=next;
    })().finally(()=>{refreshing=null});
    return refreshing;
  }
  function membership(source) {
    const selected=read(), selection=JSON.stringify(selected);
    if(memberVersion===source.version&&memberSelection===selection)return memberPool;
    const pool=Object.fromEntries(source.poolIds.map(id=>[id,{id}]));
    for(const [id,entry] of Object.entries(selected)) {
      if(entry.enabled)pool[id]={id};else delete pool[id];
    }
    memberVersion=source.version;memberSelection=selection;memberPool=pool;return pool;
  }
  async function overview(day,source) {
    return day===source.initial.date?source.initial:await get(`daily/${day}/overview.json`,source);
  }
  async function summary(info,dim,high,source) {
    return info.summary.dim===dim&&info.summary.high===high?info.summary:await get(info.summaryFiles[dim+':'+high],source);
  }
  async function matchingIds(query,source) {
    const index=await get(query.searchFile,source);
    const ids=index.lists[query.list]||[];
    return query.q?ids.filter(id=>index.text[id].includes(query.q)):ids;
  }
  async function stock(id,day,source) {
    if(!/^(SH|SZ|BJ)[0-9]{6}$/.test(id||'')||!source.dates.includes(day))throw Error('股票或交易日无效');
    return get(`daily/${day}/stocks/${id}.json`,source);
  }
  async function poolApi(source) {
    if(fullVersion!==source.version) {
      fullVersion=source.version;
      fullApi=get(source.fullFile,source).then(data=>window.closebookCreateStaticApi(clone(data))).catch(error=>{fullVersion=null;throw error});
    }
    return fullApi;
  }
  window.closebookStaticApi=async(path,body)=>{
    const url=new URL(path,'https://static.invalid/'),p=url.searchParams;
    if(url.pathname==='/state') {
      const request=++serial;let warning='';
      if(p.get('refresh')==='1')try{await refresh()}catch(error){warning='网络更新失败，继续显示已有页面快照。'}
      const source=catalog,view=p.get('view')||'scan';
      const day=source.dates.includes(p.get('date'))?p.get('date'):source.date;
      let data;
      if(view==='pool') {
        const api=await poolApi(source);
        data={...await api('state'),scanSnapshot:null,scanPage:null,scanQuery:null,scanSelection:null};
      } else if(view==='hot') {
        data={...await get(source.hotFile,source),format:3,date:source.date,dates:source.dates,report:{},rows:[],pool:membership(source),scanSnapshot:null,scanPage:null,scanSelection:null};
      } else {
        const info=await overview(day,source),dim=p.get('dim')==='concepts'?'concepts':'industry';
        const high=info.report.highSource==='ths-year'?'yearHigh':p.get('win')==='h52'?'h52':'h250';
        const grid=await summary(info,dim,high,source);
        const group=grid.groups.find(g=>g.key===p.get('group'))||grid.all;
        const filter=['limit','high','both'].includes(p.get('filter'))?p.get('filter'):'all';
        const sort=p.get('sort')==='name'?'name':'pct',list=group.views[filter+':'+sort],descriptor=grid.lists[list];
        const query={searchFile:info.searchFile,list,q:(p.get('q')||'').trim().toLowerCase()};
        let total=descriptor.total,rows=[],page=Math.max(0,Number.parseInt(p.get('page'),10)||0);
        if(query.q) {
          const ids=await matchingIds(query,source);total=ids.length;page=Math.min(page,Math.max(0,Math.ceil(total/8)-1));
          rows=await Promise.all(ids.slice(page*8,page*8+8).map(id=>stock(id,day,source)));
          rows=rows.map(r=>Object.fromEntries(['id','name','industry','industries','concepts','conceptsAsOf','pct','limit','yearHigh','h250','h52'].filter(k=>k in r).map(k=>[k,r[k]])));
        } else {
          page=Math.min(page,Math.max(0,descriptor.pages.length-1));
          const first=info.summary.lists[info.summary.all.views['all:pct']].pages[0];
          if(descriptor.pages[page])rows=(descriptor.pages[page]===first?info.page:await get(descriptor.pages[page],source)).rows;
        }
        data={format:3,date:day,dates:source.dates,status:source.status,report:info.report,taxonomy:grid.taxonomy,
          pool:membership(source),rows,scanSnapshot:grid,scanPage:{total,page,size:8},scanQuery:query,
          scanSelection:{dim,group:group.key,filter,sort,page,q:p.get('q')||'',win:p.get('win')||'h250'},
          dim,group:group.key,filter,sort,page};
      }
      if(warning)data.status={...data.status,message:warning};
      if(request===serial)current={...data,_source:source};
      return clone(data);
    }
    const source=current?._source||catalog;
    if(url.pathname==='/chart') {
      const id=p.get('id'),day=p.get('date');
      if(!/^(SH|SZ|BJ)[0-9]{6}$/.test(id||'')||!source.dates.includes(day))return [];
      return get(`charts/${day}/${id}.json`,source);
    }
    if(url.pathname==='/stock')return stock(p.get('id'),p.get('date'),source);
    if(url.pathname==='/scan-ids')return matchingIds(current.scanQuery,source);
    if(url.pathname==='/scan-catalog') {
      const info=await overview(current.date,source),dim=p.get('dim')==='concepts'?'concepts':'industry';
      return (await summary(info,dim,current.scanSnapshot.high,source)).taxonomy[dim]||[];
    }
    if(url.pathname==='/pool'&&body) {
      const selected=read();
      for(const id of body.ids) {
        if(body.action==='add') {
          const row=await stock(id,current.date,source);
          const today=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
          selected[id]={row,first:selected[id]?.first||current.date,joinedAt:selected[id]?.enabled?selected[id].joinedAt:today,enabled:true};
        } else {
          if(!selected[id]&&current.pool[id])selected[id]={row:current.pool[id],first:current.pool[id].first,joinedAt:current.pool[id].joinedAt,enabled:true};
          if(selected[id])selected[id].enabled=body.action==='restore';
        }
      }
      localStorage.setItem(key,JSON.stringify(selected));return {ok:true};
    }
    throw Error('不支持的页面操作');
  };
})();
