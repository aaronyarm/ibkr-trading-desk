// Run with node tools/test_viewport.cjs after npm ci in frontend.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('../frontend/node_modules/typescript');
const source = fs.readFileSync(require('node:path').join(__dirname, '../frontend/src/desk/viewport.ts'), 'utf8');
const code = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.CommonJS}}).outputText;
function target(extra = {}) {
  return Object.assign(new EventTarget(), extra);
}
const values = new Map();
const classes = new Set();
const root = {style: {setProperty: (k,v)=>values.set(k,v), removeProperty: k=>values.delete(k)},
  classList: {add: k=>classes.add(k), remove: k=>classes.delete(k)}};
const viewport = target({height: 874, scale: 1});
const win = target({innerHeight: 874, visualViewport: viewport, matchMedia: ()=>({matches:false})});
const nav = {standalone:false};
const doc = target({documentElement: root});
let cleanup;
const exportsObject = {};
vm.runInNewContext(code, {exports: exportsObject, window: win, document: doc, navigator: nav,
  require: ()=>({useLayoutEffect: fn=>{cleanup=fn();}})});
exportsObject.usePhoneViewport(true);
assert.equal(values.get('--desk-height'), '874px');
assert(classes.has('phone-viewport'));
viewport.height = 430;
viewport.dispatchEvent(new Event('resize'));
assert.equal(values.get('--desk-height'), '430px', 'keyboard shrinks shell');
viewport.scale = 2; viewport.height = 200;
viewport.dispatchEvent(new Event('resize'));
assert.equal(values.get('--desk-height'), '430px', 'pinch zoom does not reflow');
viewport.scale = 1; viewport.height = 874;
win.dispatchEvent(new Event('pageshow'));
assert.equal(values.get('--desk-height'), '874px', 'resume restores full height');
viewport.height = 402; win.dispatchEvent(new Event('resize'));
assert.equal(values.get('--desk-height'), '402px', 'rotation updates height');
cleanup();
assert.equal(classes.size, 0); assert.equal(values.size, 0);
viewport.dispatchEvent(new Event('resize'));
assert.equal(values.size, 0, 'listeners removed');
win.visualViewport = null; win.innerHeight = 800;
exportsObject.usePhoneViewport(true);
assert.equal(values.get('--desk-height'), '800px', 'fallback without visualViewport');
cleanup();
exportsObject.usePhoneViewport(false);
assert.equal(values.size, 0, 'desktop untouched');
nav.standalone = true; win.visualViewport = viewport; win.innerHeight = 812; viewport.height = 812;
exportsObject.usePhoneViewport(true);
assert.equal(values.get('--desk-height'), '100lvh', 'cold Home Screen launch must not use the short 812px measurement');
assert(classes.has('phone-standalone'));
doc.activeElement = {matches:()=>true}; viewport.height = 430;
viewport.dispatchEvent(new Event('resize'));
assert.equal(values.get('--desk-height'), '430px', 'Home Screen keyboard stays visible');
doc.activeElement = null; viewport.height = 812;
viewport.dispatchEvent(new Event('resize'));
assert.equal(values.get('--desk-height'), '100lvh', 'Home Screen recovers full screen after keyboard');
cleanup(); assert.equal(classes.size,0);
console.log('Phone viewport: resize, keyboard, zoom, resume, cleanup, desktop passed');
