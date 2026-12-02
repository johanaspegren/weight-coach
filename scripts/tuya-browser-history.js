/* Run in the Tuya developer website's browser console, then click Search
 * on the scale's Device Logs page. Authentication stays inside the browser.
 * Read-only requests; exports raw responses, never cookies or headers.
 */
(() => {
  const endpoint = '/micro-app/cloud/api/v10/device/log/list';
  const firstDate = '2026-07-27T00:00:00+02:00';
  const marker = '__weightCoachHistoryCapture';
  if (window[marker]) throw new Error('Already armed. Reload the page before trying again.');
  window[marker] = true;
  const proto = XMLHttpRequest.prototype;
  const original = { open: proto.open, setRequestHeader: proto.setRequestHeader, send: proto.send };
  const info = new WeakMap();
  let started = false;

  function restore() {
    Object.assign(proto, original);
    delete window[marker];
  }
  proto.open = function (method, url, ...args) {
    info.set(this, { method, url: String(url), headers: {} });
    return original.open.call(this, method, url, ...args);
  };
  proto.setRequestHeader = function (name, value) {
    const entry = info.get(this);
    // Only retain the CSRF header in memory, never cookies or authorization.
    if (entry && ['csrf-token', 'x-csrf-token', 'x-xsrf-token'].includes(name.toLowerCase())) {
      entry.headers[name] = value;
    }
    return original.setRequestHeader.call(this, name, value);
  };
  proto.send = function (body) {
    const entry = info.get(this);
    if (!started && entry && entry.method.toUpperCase() === 'POST' && entry.url.includes(endpoint)) {
      let payload;
      try { payload = JSON.parse(body); } catch (_) { /* wait for a JSON request */ }
      if (payload && payload.deviceId && payload.projectCode && String(payload.code) === '103') {
        started = true;
        restore();
        // Delay until the original Search request has been dispatched.
        setTimeout(() => download(payload, entry.headers), 0);
      }
    }
    return original.send.call(this, body);
  };

  async function download(template, csrfHeaders) {
    if (!confirm('Read weight logs from July 27 through today and download raw JSON? No database will be changed.')) return;
    const exportData = {
      exportedAt: new Date().toISOString(),
      requestedStart: firstDate,
      requestedEnd: new Date().toISOString(),
      complete: false,
      note: 'Empty windows do not prove there were no readings; server retention may limit history. Units are unverified. Headers and cookies are not exported.',
      windows: [],
    };
    const end = Date.now();
    const step = 6 * 86400000;
    try {
      // Work backwards so recent readings are saved even if older queries fail.
      for (let stop = end; stop >= Date.parse(firstDate);) {
        const start = Math.max(Date.parse(firstDate), stop - step + 1);
        const windowData = { startTime: start, endTime: stop, complete: false, pages: [] };
        exportData.windows.push(windowData);
        let cursor = '';
        const seen = new Set();
        for (let page = 1; page <= 100; page++) {
          const payload = {
            ...template, startTime: start, endTime: stop,
            pageNo: page, pageSize: 10, startRowId: cursor, pageStartRow: cursor,
          };
          const response = await fetch(endpoint, {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest', ...csrfHeaders },
            body: JSON.stringify(payload),
          });
          if (!response.ok) throw new Error(`HTTP ${response.status}; stopped without bypassing access restrictions.`);
          const data = await response.json();
          windowData.pages.push(data);
          if (data.success !== true || !Array.isArray(data.result?.datas)) {
            throw new Error(`API rejected query: ${data.msg || data.message || data.status || 'unexpected response'}`);
          }
          const result = data.result;
          console.log(`${new Date(start).toISOString().slice(0, 10)} page ${page}: ${result.datas.length} readings`);
          if (typeof result.hasNext !== 'boolean') throw new Error('Missing pagination flag; inspect raw response.');
          if (!result.hasNext) { windowData.complete = true; break; }
          const next = result.nextPageStartRowKey;
          if (!next || seen.has(next)) throw new Error('Missing or repeated pagination cursor.');
          seen.add(next);
          cursor = next;
          if (page === 100) throw new Error('Pagination safety limit reached.');
          await new Promise(resolve => setTimeout(resolve, 500));
        }
        stop = start - 1;
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      exportData.complete = true;
    } catch (error) {
      exportData.error = String(error);
      console.error('Stopped. Downloading partial results:', error);
    } finally {
      const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `tuya-weight-history-${exportData.complete ? 'queried' : 'partial'}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      console.log('Export saved. Empty old windows may reflect retention, not absence of measurements.');
    }
  }
  console.log('Ready. Click Search on the scale Device Logs page with weight / DP 103 selected. Reload to cancel.');
})();
