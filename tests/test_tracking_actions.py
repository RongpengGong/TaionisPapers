"""New-literature mutations commit to the displayed page only after acceptance."""

from pathlib import Path

from .test_reader_navigation import run_js


def test_candidate_actions_retry_and_ignore_duplicate_clicks():
    script = Path(__file__).parents[1] / "src/papermap/web/static/tracking.js"
    run_js(r"""
const assert = require("node:assert/strict");
const requests = [], notices = [], events = {}, timers = [];
const next = {href:"https://local/track?status=new&offset=25"};
const counts = {new:{textContent:30}, wanted:{textContent:2}, imported:{textContent:4}, later:{textContent:0}};
const waiting = {disabled:true, removeAttribute(key) { assert.equal(key,"data-tr-init"); }};
const root = {dataset:{status:"new"}, addEventListener(name, fn) { events[name] = fn; },
  querySelectorAll(s) { return s === "[data-tr-init]" ? [waiting] : []; }};
const button = {addEventListener() {}};
global.document = {
  body:{dataset:{}},
  getElementById: id => ({tracking:root, "tr-run":button, "tr-author-q":button})[id],
  querySelector: s => counts[s.match(/status="(.*?)"/)[1]],
};
const refreshes = [];
global.window = {pmToast: m => notices.push(m), dispatchEvent: e => { refreshes.push(e.type); return true; }};
global.location = {search:"", hash:""};
global.t = s => s;
global.fetch = (url, opts) => new Promise((resolve, reject) => {
  const reply = (data, status=200) => resolve({status, ok:status===200, json:async () => data});
  requests.push({url, opts, reply, reject});
});
global.requestAnimationFrame = fn => fn();
global.setTimeout = (fn, delay) => timers.push({fn, delay});
require(process.argv[1]);
assert.equal(waiting.disabled,false);
const classes = new Set();
const card = {dataset:{cand:"7"}, style:{}, classList:classes, querySelectorAll: () => controls,
  parentElement:{querySelector: s => s === "[data-next-candidates]" ? next : {}}, remove() { this.removed = true; }};
classes.contains = name => classes.has(name);
const controls = ["take","later"].map(tact => ({dataset:{tact,dest:"trial"},
  closest(s) { return s === "[data-cand]" ? card : this; }}));
const click = i => events.click({target:controls[i]});
const state = () => [...Object.values(counts).map(x => Number(x.textContent)), +new URL(next.href).searchParams.get("offset")];
(async () => {
  for (const fail of [r => r.reply({ok:false, message:"Rejected"}, 403), r => r.reject(Error("offline"))]) {
    const n = requests.length;
    const pending = click(0);
    click(0); click(1);
    assert.equal(requests.length, n+1);
    assert.ok(controls.every(b => b.disabled));
    assert.deepEqual(state(), [30,2,4,0,25]);
    fail(requests.at(-1)); await pending;
    assert.ok(controls.every(b => !b.disabled));
    assert.equal(timers.length, 0);
    assert.deepEqual(state(), [30,2,4,0,25]);
  }
  assert.equal(notices.length, 2);
  assert.deepEqual(refreshes, []);
  const retry = click(0);
  requests.at(-1).reply({ok:true,pending:true}); await new Promise(r=>setImmediate(r));
  assert.deepEqual(state(), [29,3,4,0,24]);
  click(1);
  assert.equal(requests.length, 3); // also ignore clicks during the collapse animation
  assert.deepEqual(refreshes, ["pm-activity"]);
  timers.find(x=>x.delay===320).fn();
  assert.ok(card.removed);
  timers.find(x=>x.delay===1000).fn(); await new Promise(r=>setImmediate(r));
  assert.match(requests.at(-1).url,/candidates\/7\/take$/);
  requests.at(-1).reply({running:false,unknown:true});
  await retry; await new Promise(r=>setImmediate(r));
  assert.deepEqual(state(), [29,3,4,0,24]); // unknown completion must not count as an import
  assert.deepEqual(refreshes, ["pm-activity"]);
})().catch(err => { console.error(err); process.exitCode = 1; });
""", str(script))
