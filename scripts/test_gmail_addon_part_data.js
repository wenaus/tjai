#!/usr/bin/env node
/** Mail part bodies read in every form Gmail returns: the byte array of Apps Script's
 * advanced Gmail service, the REST base64url string, and an empty part. A part that
 * should hold data and has none still fails. Gmail calls are stubbed.
 * node scripts/test_gmail_addon_part_data.js
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const vm = require('vm');
const CODE = path.join(__dirname, '..', 'gmail_addon', 'Code.gs');

let payload;
const sandbox = {
  console,
  Logger: { log: () => {} },
  Utilities: {
    base64DecodeWebSafe: text => Array.from(Buffer.from(text, 'base64url')),
    newBlob: bytes => ({ getDataAsString: () => Buffer.from(bytes).toString('utf8') }),
  },
  Gmail: { Users: { Messages: { get: () => ({ id: 'm', payload }) } } },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(CODE, 'utf8'), sandbox);

payload = { mimeType: 'multipart/alternative', parts: [
  { mimeType: 'text/plain', body: { size: 2, data: Array.from(Buffer.from('hi')) } },
  { mimeType: 'text/html', body: { size: 11, data: Array.from(Buffer.from('<p>array</p>')) } },
] };
assert.equal(sandbox.currentMailParts_('m').html, '<p>array</p>');

payload = { mimeType: 'text/html', body: { size: 11, data: Buffer.from('<p>string</p>').toString('base64url') } };
assert.equal(sandbox.currentMailParts_('m').html, '<p>string</p>');

payload = { mimeType: 'multipart/alternative', parts: [
  { mimeType: 'text/plain', body: { size: 5, data: Buffer.from('hello').toString('base64url') } },
  { mimeType: 'text/html', body: { size: 0 } },
] };
assert.equal(sandbox.currentMailParts_('m').html, '');

payload = { mimeType: 'text/html', body: { size: 12 } };
assert.throws(() => sandbox.currentMailParts_('m'), /no data for text\/html \(12 bytes\)/);
console.log('test_gmail_addon_part_data: ok');
