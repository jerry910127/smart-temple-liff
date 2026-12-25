// 擲筊結果頁（toss.html）測試：語法與畫面文字。
// 執行：node tests/toss-page.test.cjs
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const html = fs.readFileSync(path.join(__dirname, '../toss.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.strictEqual(scripts.length, 1);
const source = scripts[0].replace(/\n\s*start\(\);\s*$/, '\n');
assert.notStrictEqual(source, scripts[0], 'auto-start call should be stripped for the test');

function load(hostname, search) {
  const context = {
    location: { hostname, search, href: `https://${hostname}/toss.html${search}` },
    URLSearchParams, setTimeout, clearTimeout,
    document: { getElementById: () => ({}), addEventListener() {} },
  };
  vm.createContext(context);
  vm.runInContext(source + '\nthis.api = { describe, BACKEND_API_BASE };', context);
  return context.api;
}

// 正式網址不能用參數把 LINE 身分送到別的伺服器
assert.strictEqual(load('jerry910127.github.io', '?api=https://evil.example').BACKEND_API_BASE, 'https://smart-temple-liff.onrender.com');
assert.strictEqual(load('127.0.0.1', '?api=http://127.0.0.1:8000').BACKEND_API_BASE, 'http://127.0.0.1:8000');

const { describe } = load('example.com', '');
const toss = (result, label) => ({ result, label });
const plain = value => JSON.parse(JSON.stringify(value));
assert.strictEqual(describe({ session_status: 'active', tosses: [], sheng_streak: 0 }).title, '請擲筊');
assert.strictEqual(describe({ session_status: 'ended', tosses: [], sheng_streak: 0 }).title, '已結束');
assert.deepStrictEqual(plain(describe({ session_status: 'active', tosses: [toss('xiao', '笑杯')], sheng_streak: 0 })),
  { title: '笑杯', hint: '第 1 次', sheng: false });
assert.deepStrictEqual(plain(describe({ session_status: 'ended', tosses: [toss('sheng', '聖杯'), toss('sheng', '聖杯')], sheng_streak: 2 })),
  { title: '聖杯', hint: '連續 2 個聖杯，本次擲筊已結束', sheng: true });

console.log('toss-page tests passed');
