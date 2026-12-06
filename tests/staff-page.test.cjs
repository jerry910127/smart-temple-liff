// 廟務工作頁（staff.html）測試：語法、跳脫、名冊與疏文的產生。
// 執行：node tests/staff-page.test.cjs
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const html = fs.readFileSync(path.join(__dirname, '../staff.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.strictEqual(scripts.length, 1, 'staff.html should have one inline script');
const source = scripts[0].replace(/\n\s*start\(\);\s*$/, '\n');
assert.notStrictEqual(source, scripts[0], 'auto-start call should be stripped for the test');

const context = {
  location: { hostname: 'example.com', search: '', href: 'https://example.com/staff.html' },
  URLSearchParams,
  console,
  setTimeout,
  clearTimeout,
  document: { getElementById: () => ({ classList: { toggle() {} }, style: {}, innerHTML: '', innerText: '' }) },
  window: { scrollTo() {} },
};
vm.createContext(context);
vm.runInContext(source + '\nthis.api = { esc, fillTemplate, buildRoster, buildPetitions, NEXT_STATUS, DEMO };', context);
const { esc, fillTemplate, buildRoster, buildPetitions, NEXT_STATUS, DEMO } = context.api;

// 本機預覽模式只在 localhost 開啟
assert.strictEqual(DEMO, false);

// 跳脫：信眾自己填的姓名不能變成 HTML 或程式
assert.strictEqual(esc(`<img src=x onerror="a('b')">`), '&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;');

// 狀態流程：待確認 → 已收款 → 已安燈
assert.strictEqual(NEXT_STATUS['待確認'], '已收款');
assert.strictEqual(NEXT_STATUS['已收款'], '已安燈');

const items = [
  { registration_no: 'L1', light_type: '光明燈', name: '王小明', birth: '甲子年', address: '台中', wish: '' },
  { registration_no: 'L2', light_type: '太歲燈', name: '<b>林</b>', birth: '丙寅年', address: '北區', wish: '健康' },
  { registration_no: 'L3', light_type: '光明燈', name: '陳志強', birth: '庚午年', address: '西區', wish: '順利' },
];
const templates = { '名冊標題': '萬春宮點燈名冊', '疏文': '信士{姓名}，生於{生辰}，奉安{燈種}，祈求{祈願}' };

// 範本：沒填祈願時補「闔家平安」
assert.strictEqual(fillTemplate(templates['疏文'], items[0]), '信士王小明，生於甲子年，奉安光明燈，祈求闔家平安');

// 名冊：依燈種分頁，每頁有標題與盞數，姓名經過跳脫
const roster = buildRoster(items, templates);
assert.strictEqual((roster.match(/class="roster"/g) || []).length, 2);
assert.ok(roster.includes('光明燈・共 2 盞'));
assert.ok(roster.includes('&lt;b&gt;林&lt;/b&gt;') && !roster.includes('<b>林</b>'));

// 疏文：每人一張
const petitions = buildPetitions(items, templates);
assert.strictEqual((petitions.match(/class="petition"/g) || []).length, 3);
assert.ok(petitions.includes('祈求健康'));

// 疏文直書：半形數字與英文轉全形，避免橫躺；名冊維持半形
const numbered = buildPetitions([{ ...items[0], address: '台中市中區民權路12-3號B1' }], { '疏文': '現居{地址}' });
assert.ok(numbered.includes('民權路１２－３號Ｂ１'));
assert.ok(buildRoster([{ ...items[0], address: '民權路12號' }], templates).includes('民權路12號'));

console.log('PASS: staff page syntax, escaping, status flow, roster and petitions.');
