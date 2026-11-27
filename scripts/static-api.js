/* Personal selections stay in this browser; market data is a daily static snapshot. */
(() => {
  const key = 'closebook.pages.pool.v1:' + location.pathname.replace(/index\.html$/, '');
  const read = () => {try {return JSON.parse(localStorage.getItem(key) || '{}')} catch {return {}}};
  const save = value => localStorage.setItem(key, JSON.stringify(value));
  let current;
  async function json(file) {
    const response = await fetch(new URL('data/' + file, document.baseURI), {cache:'no-store'});
    if (!response.ok) throw Error('行情文件加载失败，请稍后刷新（' + response.status + '）');
    return response.json();
  }
  function personal(data) {
    const selected = read(), pool = {}, sets = {all:new Set(), industry:{}, concepts:{}};
    for (const [id, entry] of Object.entries(selected)) {
      if (!entry.enabled) continue;
      const row = data.reviews[id];
      const latest = row || {...entry.row, trend:'pending', ma20:null, ma60:null, dataDate:null};
      const dates = data.events.filter(e => e.id === id).map(e => e.day).sort();
      pool[id] = {...latest, first:dates[0] || entry.first, last:dates.at(-1) || entry.first,
        joinedAt:entry.joinedAt, heldDays:data.calendar.filter(d => d >= entry.joinedAt && d <= data.dates[0]).length,
        heldDaysEstimated:!data.calendar.length};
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
  window.closebookStaticApi = async (path, body) => {
    const url = new URL(path, 'https://static.invalid/');
    if (url.pathname === '/state') {
      const data = await json('latest.json');
      const day = url.searchParams.get('date');
      if (day && data.dates.includes(day)) Object.assign(data, await json(day + '.json'));
      Object.assign(data, personal(data));
      current = data;
      return data;
    }
    if (url.pathname === '/chart') {
      const day = url.searchParams.get('date');
      if (!current?.dates.includes(day)) return [];
      return (await json('charts-' + day + '.json'))[url.searchParams.get('id')] || [];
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
        } else if (selected[id]) selected[id].enabled = body.action === 'restore';
      }
      save(selected);
      return {ok:true};
    }
    throw Error('不支持的静态页面操作');
  };
})();
