import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { orderFromUrl, eligibleDownload } from '../extension/core.js';
const pdf = fs.readFileSync(new URL('./generated/native-default.pdf', import.meta.url));
const source = fs.readFileSync(new URL('../extension/pdf-bridge.js', import.meta.url), 'utf8');
const oid = 'TEST0001-ABCDEF-12345', token = 'd712e9fa-35c3-4f84-8812-a4b69f8918b7';
let tests = 0;
function environment() {
  const listeners = new Map(), messages = []; let clicks = 0, dispatches = 0;
  class Target { dispatchEvent() { dispatches++; return true; } }
  class Anchor extends Target { constructor() { super(); this.download = 'TCGplayer_PackingSlips_test.pdf'; } click() { clicks++; } }
  class XHR extends Target { addEventListener(event, callback) { this.callback = callback; } send() { this.callback?.(); } }
  const window = { addEventListener(type, callback) { const a = listeners.get(type) || []; a.push(callback); listeners.set(type, a); }, postMessage(data) { messages.push(data); } };
  const url = { createObjectURL: () => 'blob:https://sellerportal.tcgplayer.com/native' };
  const document = { addEventListener() {} };
  const response = { headers: { get: () => 'application/pdf' }, clone: () => ({ blob: async () => new Blob([pdf], { type: 'application/pdf' }) }) };
  window.fetch = async () => response;
  const context = { window, location: { origin: 'https://sellerportal.tcgplayer.com' }, URL: url, document, EventTarget: Target, HTMLAnchorElement: Anchor, XMLHttpRequest: XHR, Blob, ArrayBuffer, Uint8Array, Date, btoa, String, Map };
  vm.runInNewContext(source, context);
  function arm() { for (const fn of listeners.get('message')) fn({ source: window, origin: context.location.origin, data: { type: 'TCGPRINT_ARM_BRIDGE', token, orderId: oid } }); }
  return { arm, Anchor, XHR, window, url, messages, response, clicks: () => clicks, dispatches: () => dispatches };
}
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
{
 const e = environment(); const a = new e.Anchor(); a.href = e.url.createObjectURL(new Blob([pdf], { type: 'application/pdf' })); a.click(); await settle();
 assert.equal(e.clicks(), 1); assert.equal(e.messages.length, 0); tests++;
}
{
 const e = environment(); e.arm(); const a = new e.Anchor(); a.href = e.url.createObjectURL(new Blob([pdf], { type: 'application/pdf' })); a.click(); await settle();
 const messages = e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE'); assert.equal(messages.length, 1); assert.deepEqual(Buffer.from(messages[0].pdfBase64, 'base64'), pdf); assert.equal(e.clicks(), 0); assert.equal(messages[0].orderId, oid); tests++;
}
{
 const e = environment(); e.arm(); const a = new e.Anchor(); a.href = e.url.createObjectURL(new Blob([pdf], { type: 'application/pdf' })); a.dispatchEvent({ type: 'click' }); await settle();
 assert.equal(e.dispatches(), 0); assert.equal(e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE').length, 1); tests++;
}
{
 const e = environment(); e.arm(); assert.equal(await e.window.fetch('/native/export'), e.response); await settle();
 assert.deepEqual(Buffer.from(e.messages.find(x => x.type === 'TCGPRINT_PDF_BRIDGE').pdfBase64, 'base64'), pdf); tests++;
}
{
 const e = environment(); e.arm(); const xhr = new e.XHR(); xhr.response = new Blob([pdf], { type: 'application/pdf' }); xhr.send(); await settle();
 assert.equal(e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE').length, 1); tests++;
}
{
 const e = environment(); e.arm(); const a = new e.Anchor(); a.download = 'unrelated.pdf'; a.href = e.url.createObjectURL(new Blob([pdf], { type: 'application/pdf' })); a.click(); await settle();
 assert.equal(e.clicks(), 1); tests++;
}
{
 const e = environment(); e.arm(); await e.window.fetch('/native/export'); const a = new e.Anchor(); a.href = e.url.createObjectURL(new Blob([pdf], { type: 'application/pdf' })); a.click(); await settle();
 assert.equal(e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE').length, 1); tests++;
}
{
 const e = environment(); e.arm(); e.url.createObjectURL(new Blob(['not a pdf'], { type: 'application/pdf' })); await settle();
 assert.equal(e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE').length, 0); tests++;
}
{
 // Non-PDF blobs must only read the 5-byte header slice instead of buffering the full blob.
 const e = environment(); e.arm();
 let readBytes = 0;
 class SpyBlob extends Blob {
  async arrayBuffer() { const b = await super.arrayBuffer(); readBytes += b.byteLength; return b; }
  slice(start, end, type) {
   const sub = super.slice(start, end, type);
   const orig = sub.arrayBuffer.bind(sub);
   sub.arrayBuffer = async () => { const b = await orig(); readBytes += b.byteLength; return b; };
   return sub;
  }
 }
 e.url.createObjectURL(new SpyBlob([new Uint8Array(256 * 1024)], { type: 'application/octet-stream' }));
 await settle();
 assert.equal(readBytes, 5);
 assert.equal(e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE').length, 0); tests++;
}
{
 // Oversized fetch responses and trailing fetches after capture must not clone the body.
 const e = environment(); e.arm();
 let clones = 0;
 e.response.headers = { get: k => k.toLowerCase() === 'content-type' ? 'application/pdf' : k.toLowerCase() === 'content-length' ? String(20 * 1024 * 1024) : null };
 e.response.clone = () => { clones++; return { blob: async () => new Blob([pdf], { type: 'application/pdf' }) }; };
 await e.window.fetch('/oversized'); await settle();
 assert.equal(clones, 0);
 e.response.headers = { get: k => k.toLowerCase() === 'content-type' ? 'application/pdf' : String(pdf.length) };
 await e.window.fetch('/real'); await settle();
 assert.equal(clones, 1);
 await e.window.fetch('/trailing'); await settle();
 assert.equal(clones, 1); tests++;
}
{
 // Chunked 3-byte-aligned base64 encoding must round-trip exact bytes across chunk boundaries (len % 3 = 0, 1, 2).
 for (const extra of [0, 1, 2]) {
  const e = environment(); e.arm();
  const body = Buffer.alloc(32766 * 2 + extra);
  for (let i = 0; i < body.length; i++) body[i] = i & 0xff;
  body.set(Buffer.from('%PDF-'), 0);
  e.url.createObjectURL(new Blob([body], { type: 'application/pdf' })); await settle();
  const msg = e.messages.find(x => x.type === 'TCGPRINT_PDF_BRIDGE');
  assert.ok(msg); assert.equal(Buffer.from(msg.pdfBase64, 'base64').compare(body), 0);
 }
 tests++;
}
{
 // F3 regression: a concurrent slow non-PDF blob must not cause fetch() to miss the real PDF,
 // regardless of whether fetch resolves before or after the decoy blob finishes peeking.
 for (const [decoyTicks, fetchTicks] of [[5, 10], [10, 2]]) {
  const e = environment(); e.arm();
  class SlowDecoy extends Blob {
   slice(...args) {
    const sub = super.slice(...args);
    const orig = sub.arrayBuffer.bind(sub);
    sub.arrayBuffer = async () => {
     for (let i = 0; i < decoyTicks; i++) await new Promise(r => setImmediate(r));
     return orig();
    };
    return sub;
   }
  }
  e.response.headers = { get: k => k.toLowerCase() === 'content-type' ? 'application/pdf' : String(pdf.length) };
  e.response.clone = () => ({
   blob: async () => {
    for (let i = 0; i < fetchTicks; i++) await new Promise(r => setImmediate(r));
    return new Blob([pdf], { type: 'application/pdf' });
   }
  });
  e.url.createObjectURL(new SlowDecoy([new Uint8Array(4096)], { type: 'application/octet-stream' }));
  await e.window.fetch('/native/export');
  for (let i = 0; i < 30; i++) await new Promise(r => setImmediate(r));
  const captured = e.messages.filter(x => x.type === 'TCGPRINT_PDF_BRIDGE');
  assert.equal(captured.length, 1);
  assert.deepEqual(Buffer.from(captured[0].pdfBase64, 'base64'), pdf);
 }
 tests++;
}
assert.equal(orderFromUrl('https://sellerportal.tcgplayer.com/orders/'+oid), oid);
assert.equal(orderFromUrl('https://evil.example/orders/'+oid), null);
const pending = { phase: 'armed', created: Date.now(), expires: Date.now()+1000 };
const download = { filename:'/tmp/example/TCGplayer_PackingSlips_20260101_120000.pdf',state:'complete',exists:true,startTime:new Date().toISOString(),url:'blob:https://sellerportal.tcgplayer.com/abc' };
assert.equal(eligibleDownload(download,pending),true);assert.equal(eligibleDownload({...download,startTime:'2026-01-01'},pending),false);assert.equal(eligibleDownload({...download,url:'https://evil.example/file'},pending),false);tests+=2;
console.log(`PASS: ${tests} PDF capture, suppression, exact-byte and origin/download checks; no printer invoked.`);
