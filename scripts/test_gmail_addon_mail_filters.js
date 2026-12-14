#!/usr/bin/env node
/** Mail filter timer: filters read, queries run read-only, reports posted; Gmail and TJAI stubbed.
 * node scripts/test_gmail_addon_mail_filters.js
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const vm = require('vm');
const CODE = path.join(__dirname, '..', 'gmail_addon', 'Code.gs');

const calls = [];
const posted = [];
const gmailCalls = [];
const pages = {
  undefined: { messages: [{ id: 'm1' }], nextPageToken: 'p2' },
  p2: { messages: [{ id: 'm2' }] },
};
const sandbox = {
  console: { log: () => {} },
  Logger: { log: () => {} },
  PropertiesService: { getUserProperties: () => ({ getProperty: () => 'key' }) },
  Gmail: { Users: {
    getProfile: () => ({ emailAddress: 'me@example.org' }),
    Messages: {
      list: (user, opts) => {
        gmailCalls.push(['list', opts.q, opts.pageToken]);
        if (opts.q === 'broken') throw new Error('Invalid query');
        return pages[opts.pageToken];
      },
      get: (user, id, opts) => {
        gmailCalls.push(['get', id, opts.format]);
        return { id, threadId: 't' + id, internalDate: '1797281232000', snippet: 'hi',
                 payload: { headers: [{ name: 'Subject', value: 'S ' + id }, { name: 'From', value: 'F' }] } };
      },
    },
  } },
  UrlFetchApp: { fetch: (url, options) => {
    calls.push([options.method, url]);
    assert.equal(options.headers.Authorization, 'Bearer key');
    let body = { status: 'ok' };
    if (url.endsWith('/api/mail-filters')) {
      body.filters = [{ name: 'ops', query: 'label:ops' }, { name: 'bad', query: 'broken' }];
    } else {
      posted.push(JSON.parse(options.payload));
      body.outcome = 'checked';
    }
    return { getResponseCode: () => 200, getContentText: () => JSON.stringify(body) };
  } },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(CODE, 'utf8'), sandbox);
sandbox.runMailFilters();

assert.deepEqual(calls.map(c => c[0]), ['get', 'post', 'post']);
assert.equal(posted.length, 2);
const [ops, bad] = posted;
assert.equal(ops.name, 'ops');
assert.equal(ops.ok, true);
assert.deepEqual(ops.messages.map(m => m.id), ['m1', 'm2'], 'every result page is read');
assert.deepEqual(ops.messages[0], {
  id: 'm1', thread_id: 'tm1', subject: 'S m1', from: 'F', date_ms: 1797281232000, snippet: 'hi',
  link: 'https://mail.google.com/mail/?authuser=me%40example.org#all/tm1',
});
assert.ok(gmailCalls.filter(c => c[0] === 'get').every(c => c[2] === 'metadata'), 'metadata only');
assert.deepEqual(bad, { name: 'bad', ok: false, messages: [], error: 'Invalid query' });
console.log('test_gmail_addon_mail_filters: ok');
