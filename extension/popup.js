const BUILD_VERSION='1.1.0';
const get = id => document.getElementById(id);
let revision = 0;

async function lastResult(ticket) {
  let text;
  try {
    const {lastResult: result} = await chrome.storage.local.get('lastResult');
    const fields = ['ok','state','orderId','job','requestId','reusedRequest','pages','error','time'];
    text = result
      ? JSON.stringify(Object.fromEntries(fields.filter(key => result[key] !== undefined)
          .map(key => [key, result[key]])), null, 2)
      : 'No print result yet.';
  } catch (error) {
    text = error.message || 'Last result unavailable.';
  }
  if (ticket === revision) get('last-result').textContent = text;
}

function diagnostic(id, run) {
  const button = get(id);
  let pending;
  function check() {
    if (pending) return pending;
    button.disabled = true;
    pending = run().finally(() => {
      pending = null;
      button.disabled = false;
    });
    return pending;
  }
  button.addEventListener('click', check);
  return check;
}

async function checkStatus(type, describe) {
  const ticket = ++revision;
  let text, timer;
  try {
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('No status update. Check the printer queue before retrying.')), 10000);
    });
    text = describe(await Promise.race([chrome.runtime.sendMessage({type}), timeout]));
  } catch (error) {
    text = error.message || 'Helper unavailable';
  } finally {
    clearTimeout(timer);
  }
  // A slower helper check must not overwrite a newer job check.
  if (ticket === revision) {
    get('status').textContent = text;
    await lastResult(ticket);
  }
}

const check = diagnostic('check', () => checkStatus('TCGPRINT_PING', result => {
  if (!result?.ok) return result?.error || 'Helper unavailable';
  return result.buildVersion === BUILD_VERSION ? 'Ready · ' + result.printer : 'Reload extension';
}));

diagnostic('job', () => checkStatus('TCGPRINT_CHECK_JOB', result => {
  if (!result?.ok) return result?.error || 'Status unavailable';
  if (result.state === 'completed') return 'Printed ✓';
  if (result.state === 'resolved') return 'Ready to reprint';
  if (result.state === 'submitted') return 'Queued';
  return 'Printer needs attention';
}));

diagnostic('context', async () => {
  const el = get('context-result');
  el.textContent = 'Checking page…';
  let timer;
  try {
    const probe = (async () => {
      const [tab] = await chrome.tabs.query({active:true, lastFocusedWindow:true});
      if (!tab) throw new Error('No active order tab.');
      return chrome.tabs.sendMessage(tab.id, {type:'TCGPRINT_CONTEXT_PROBE'});
    })();
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('Page did not respond. Reload extension and refresh page.')), 3500);
    });
    const result = await Promise.race([probe, timeout]);
    el.textContent = result ? JSON.stringify(result, null, 2) : 'Page did not respond. Reload extension and refresh page.';
  } catch (error) {
    el.textContent = error.message || 'Reload extension and refresh page.';
  } finally {
    clearTimeout(timer);
  }
});

function estimate() {
  const pages = get('pages').value.trim();
  const orders = get('orders').value.trim();
  const result = get('estimate');
  let warning = false;
  let text = 'Enter both counts. This estimate stays in the popup.';
  if ([pages, orders].some(value => value && !/^[1-9]\d{0,5}$/.test(value))) {
    warning = true;
    text = 'Use positive whole numbers without leading zeros.';
  } else if (Number(pages) > 64) {
    warning = true;
    text = 'Over 64 input pages. Export smaller groups of complete orders. Keep every order together.';
  } else if (pages && orders) {
    if (Number(orders) > Number(pages)) {
      warning = true;
      text = 'Each order needs at least one slip page.';
    } else {
      text = (Number(pages) + Number(orders)) + ' sheets · ' + (64 - Number(pages)) + ' input pages left.';
    }
  }
  result.className = warning ? 'warning' : '';
  result.textContent = text;
}

get('pages').addEventListener('input', estimate);
get('orders').addEventListener('input', estimate);
check();
