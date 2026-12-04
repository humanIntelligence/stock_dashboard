/* Personal selections stay in this browser; market data is a daily static snapshot. */
window.closebookCreateStaticApi = bootstrap => {
  const key = 'closebook.pages.pool.v1:' + location.pathname.replace(/index\.html$/, '');
  const read = () => {try {const value=JSON.parse(localStorage.getItem(key) || '{}');return value && typeof value==='object' && !Array.isArray(value) ? Object.fromEntries(Object.entries(value).filter(([,v])=>v && typeof v==='object' && v.row)) : {}} catch {return {}}};
  const save = value => localStorage.setItem(key, JSON.stringify(value));
  function unpack(data) {
    if (data?.calendarEncoded) {
      const {start,open} = data.calendarEncoded, epoch = Date.parse(start+'T00:00:00Z');
      data.calendar = [];
      for (let i=0;i<open.length;i++) if (open[i]==='1') data.calendar.push(new Date(epoch+i*86400000).toISOString().slice(0,10));
      delete data.calendarEncoded;
    }
    return data;
  }
  let current, snapshot = unpack(bootstrap || null), refreshing, stateRequest = 0;
  let personalSource, personalSelection, personalCache;
  const days = new Map();
  const charts = new Map();
  async function json(file, cache='no-store') {
    const response = await fetch(new URL('data/' + file, document.baseURI), {cache});
    if (!response.ok) throw Error('行情文件加载失败，请稍后刷新（' + response.status + '）');
    return response.json();
  }
  function historical(day) {
    if (!days.has(day)) {
      const suffix = snapshot?.assetVersion ? '?v='+snapshot.assetVersion : '';
      const pending = json(day + '.json'+suffix, suffix?'default':'no-store').catch(error => {
        if (days.get(day) === pending) days.delete(day);
        throw error;
      });
      days.set(day, pending);
    }
    return days.get(day);
  }
  function refresh() {
    if (!refreshing) refreshing = (async () => {
      let next;
      if (snapshot?.format === 2) {
        const manifest = await json('manifest.json');
        if (manifest.version === snapshot.version) return;
        next = unpack(await json(manifest.file, 'default'));
      } else next = await json('latest.json');
      // Retain historical cache across polls of the same publication. A changed
      // publication can include corrected history or updated classifications.
      if (JSON.stringify(next) !== JSON.stringify(snapshot)) {
        days.clear();
        charts.clear();
        snapshot = next;
      }
    })().finally(() => {refreshing = null});
    return refreshing;
  }
  function personal(data, overrides) {
    const selected = Object.fromEntries(Object.entries(data.signalPool || {}).map(([id,row])=>[id,{row,first:row.first,joinedAt:row.joinedAt,enabled:true}]));
    Object.assign(selected, overrides);
    const pool = {}, sets = {all:new Set(), industry:{}, concepts:{}};
    const datesById = new Map();
    for (const event of data.events) {
      if (!datesById.has(event.id)) datesById.set(event.id, []);
      datesById.get(event.id).push(event.day);
    }
    const calendarIndex = (day, inclusive=false) => {
      let low=0, high=data.calendar.length;
      while(low<high){const mid=(low+high)>>>1;if(data.calendar[mid]<day||(inclusive&&data.calendar[mid]===day))low=mid+1;else high=mid}
      return low;
    };
    const through = calendarIndex(data.dates[0], true);
    for (const [id, entry] of Object.entries(selected)) {
      if (!entry.enabled) continue;
      const row = data.reviews[id] || (data.format===2 ? data.signalPool?.[id] : null);
      const latest = {...(row || {...entry.row, trend:'pending', ma20:null, ma60:null, dataDate:null})};
      const classified=data.signalPool?.[id];
      // Reviews and saved selections may predate classification collection. Keep
      // selection/trend state, but always use the published pool's classification.
      if (classified) {
        for (const field of ['industry','industries','industryCode','industryCodes','concepts','conceptCodes','conceptsAsOf','classificationStatus','taxonomySource']) {
          delete latest[field];
          if (Object.hasOwn(classified, field)) latest[field]=classified[field];
        }
      }
      if (!latest.industries?.length && latest.industry) latest.industries=[latest.industry];
      const dates = (datesById.get(id) || []).sort();
      pool[id] = {...latest, first:dates[0] || entry.first, last:dates.at(-1) || entry.first,
        joinedAt:entry.joinedAt, heldDays:entry.joinedAt?Math.max(0,through-calendarIndex(entry.joinedAt)):0,
        heldDaysEstimated:!data.calendar.length || !entry.joinedAt};
    }
    const coded = data.poolTaxonomy?.source === 'eastmoney-grid';
    for (const event of data.events) {
      if (!pool[event.id]) continue;
      sets.all.add(event.day);
      for (const kind of ['industry','concepts']) for (let group of event[kind].length ? event[kind] : [null]) {
        const grid = group === '__em_unmatched' || /^BK\d+$/.test(group || '');
        if (grid !== coded) continue;
        group = !group || group === '__em_unmatched' ? '未匹配' : group;
        (sets[kind][group] ||= new Set()).add(event.day);
      }
    }
    return {pool, poolDays:{all:sets.all.size, ...Object.fromEntries(['industry','concepts'].map(k => [k,Object.fromEntries(Object.entries(sets[k]).map(([g,s]) => [g,s.size]))]))}};
  }
  return async (path, body) => {
    const url = new URL(path, 'https://static.invalid/');
    if (url.pathname === '/state') {
      const request = ++stateRequest;
      let warning = '';
      if (url.searchParams.get('refresh') === '1' || !snapshot) {
        try {await refresh()}
        catch (error) {
          if (!snapshot) throw error;
          warning = `网络更新失败，继续显示 ${snapshot.date || '已有'} 快照。`;
        }
      }
      const source = snapshot;
      const data = JSON.parse(JSON.stringify(source));
      if (warning) data.status = {...data.status, message:warning + (data.status?.message || '')};
      const day = url.searchParams.get('date');
      if (day && day !== source.date && data.dates.includes(day)) Object.assign(data, JSON.parse(JSON.stringify(await historical(day))));
      const overrides = read(), selection = JSON.stringify(overrides);
      if (personalSource !== source || personalSelection !== selection) {
        personalCache = personal(source, overrides);
        personalSource = source;
        personalSelection = selection;
      }
      Object.assign(data, personalCache);
      // A slower earlier selection must not replace the active day's pool API state.
      if (request === stateRequest) current = data;
      return data;
    }
    if (url.pathname === '/chart') {
      const day = url.searchParams.get('date'), id = url.searchParams.get('id');
      if (!current?.dates.includes(day) || !/^(SH|SZ|BJ)[0-9]{6}$/.test(id || '')) return [];
      const separate = current.format===2;
      const file = separate ? `charts/${day}/${id}.json?v=${current.assetVersion}` : 'charts-' + day + '.json';
      if (!charts.has(file)) {
        const pending = json(file, 'default').catch(error => {
          if (charts.get(file)===pending) charts.delete(file);
          throw error;
        });
        if(charts.size>=64)charts.delete(charts.keys().next().value);
        charts.set(file,pending);
      }
      const result = await charts.get(file);
      return separate ? result : result[id] || [];
    }
    if (url.pathname === '/pool' && body) {
      const selected = read();
      for (const id of body.ids) {
        if (body.action === 'add') {
          const row = current.rows.find(r => r.id === id);
          if (!row) throw Error('该股票不在当前交易日信号中');
          const today = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
          selected[id] = {row, first:selected[id]?.first || current.date,
            joinedAt:selected[id]?.enabled ? selected[id].joinedAt : today, enabled:true};
        } else {
          if (!selected[id] && current.pool[id]) selected[id]={row:current.pool[id],first:current.pool[id].first,joinedAt:current.pool[id].joinedAt,enabled:true};
          if (selected[id]) selected[id].enabled = body.action === 'restore';
        }
      }
      save(selected);
      return {ok:true};
    }
    throw Error('不支持的静态页面操作');
  };
};
window.closebookStaticApi = window.closebookCreateStaticApi(window.closebookBootstrap);
