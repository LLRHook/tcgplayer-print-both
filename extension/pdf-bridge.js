(() => {
  // Runs only on sellerportal.tcgplayer.com. It observes the native export's
  // ordinary Blob/fetch/XHR response, never recreates the packing slip.
  if (window.__tcgPrintBridgeInstalled) return;
  window.__tcgPrintBridgeInstalled = true;
  const MAX = 16 * 1024 * 1024;
  const ORDER = /^[A-Z0-9]{8}-[A-Z0-9]{6}-[A-Z0-9]{5}$/;
  const FILE = /^TCGplayer_PackingSlips_[A-Za-z0-9_ -]+(?:\s*\(\d+\))?\.pdf$/i;
  let active = null;
  const blobs = new Map();
  const live = () => active && Date.now() < active.expires;
  function transfer(blob, filename = 'TCGplayer_PackingSlips_native.pdf') {
    const request = active;
    if (!live() || request.sent || !(blob instanceof Blob) || blob.size > MAX || blob.size < 5) return Promise.resolve();
    const run = async () => {
      if (active !== request || !live() || request.sent) return;
      const head = new Uint8Array(await blob.slice(0, 5).arrayBuffer());
      if (head[0] !== 0x25 || head[1] !== 0x50 || head[2] !== 0x44 || head[3] !== 0x46 || head[4] !== 0x2d || active !== request || !live() || request.sent) return;
      const bytes = new Uint8Array(await blob.arrayBuffer());
      if (active !== request || !live() || request.sent) return;
      // Encode 3-byte-aligned chunks directly to base64 to avoid concatenating
      // a single multi-megabyte binary string before calling btoa().
      const chunks = [];
      for (let i = 0; i < bytes.length; i += 32766) {
        chunks.push(btoa(String.fromCharCode(...bytes.subarray(i, i + 32766))));
      }
      request.sent = true;
      window.postMessage({ type: 'TCGPRINT_PDF_BRIDGE', token: request.token, orderId: request.orderId, filename, pdfBase64: chunks.join('') }, location.origin);
    };
    const next = request.queue.then(run, run);
    request.queue = next.catch(() => {});
    return next;
  }
  function candidate(blob) {
    return blob instanceof Blob && blob.size <= MAX && blob.size >= 5 && (!blob.type || /pdf|octet-stream/i.test(blob.type));
  }
  function exportAnchor(anchor) {
    if (!live() || !(anchor instanceof HTMLAnchorElement) || !FILE.test(anchor.download || '')) return false;
    const blob = blobs.get(anchor.href);
    if (!candidate(blob)) return false;
    transfer(blob, anchor.download).catch(() => {});
    return true;
  }
  window.addEventListener('message', event => {
    if (event.source !== window || event.origin !== location.origin) return;
    const msg = event.data;
    if (msg?.type === 'TCGPRINT_ARM_BRIDGE' && /^[a-f0-9-]{36}$/i.test(msg.token) && ORDER.test(msg.orderId)) {
      active = { token: msg.token, orderId: msg.orderId, expires: Date.now() + 90000, sent: false, queue: Promise.resolve() };
      window.postMessage({ type: 'TCGPRINT_BRIDGE_READY', token: msg.token }, location.origin);
    } else if (msg?.type === 'TCGPRINT_DISARM' && active?.token === msg.token) {
      // Let the site's trailing FileSaver click be suppressed after a successful
      // handoff; no new bytes are emitted once sent is true.
      if (active.sent) active.expires = Date.now() + 10000;
      else active = null;
    }
  });
  const originalCreate = URL.createObjectURL;
  URL.createObjectURL = function (blob) {
    const url = originalCreate.call(this, blob);
    if (candidate(blob) && live()) {
      blobs.set(url, blob);
      if (blobs.size > 8) blobs.delete(blobs.keys().next().value);
      if (!active.sent) transfer(blob).catch(() => {});
    }
    return url;
  };
  const originalClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function (...args) {
    if (exportAnchor(this)) return;
    return originalClick.apply(this, args);
  };
  const originalDispatch = EventTarget.prototype.dispatchEvent;
  EventTarget.prototype.dispatchEvent = function (event) {
    if (event?.type === 'click' && exportAnchor(this)) return true;
    return originalDispatch.call(this, event);
  };
  document.addEventListener('click', event => {
    const anchor = event.target?.closest?.('a');
    if (exportAnchor(anchor)) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  const originalFetch = window.fetch;
  window.fetch = async function (...args) {
    const response = await originalFetch.apply(this, args);
    if (live() && !active.sent && /pdf|octet-stream/i.test(response.headers.get('content-type') || '')) {
      const rawLength = response.headers.get('content-length');
      const declared = rawLength && /^\d+$/.test(rawLength.trim()) ? Number(rawLength) : NaN;
      if (!(declared > MAX)) {
        response.clone().blob().then(blob => transfer(blob)).catch(() => {});
      }
    }
    return response;
  };
  const originalSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (...args) {
    if (live() && !active.sent) this.addEventListener('load', () => {
      if (!live() || active.sent) return;
      if (candidate(this.response)) transfer(this.response).catch(() => {});
      else if (this.response instanceof ArrayBuffer && this.response.byteLength <= MAX && this.response.byteLength >= 5) {
        const head = new Uint8Array(this.response, 0, 5);
        if (head[0] === 0x25 && head[1] === 0x50 && head[2] === 0x44 && head[3] === 0x46 && head[4] === 0x2d) {
          transfer(new Blob([this.response])).catch(() => {});
        }
      }
    }, { once: true });
    return originalSend.apply(this, args);
  };
})();
