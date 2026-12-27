// Kør alle Varmemodel-kort fra en dashboard-dump mod rigtige tilstande (uden browser) og meld fejl.
// Brug: node tools/render_check.js <hassdump.json> [kort.js]
// hassdump.json: [get_states, entity_registry/list_for_display, device_registry/list, lovelace/config] som WS-svar.
'use strict';
const fs = require('fs');
// --expect fil.json: funktionslisten – hver korttype skal vise sine afsnit (overskrifter); --write-expect fil.json skriver den
const argv = process.argv.slice(2); const flag = (n) => { const i = argv.indexOf(n); return i < 0 ? null : argv.splice(i, 2)[1]; };
const expectPath = flag('--expect'); const writeExpect = flag('--write-expect'); const svgDir = flag('--svg');
// --html fil.json: det, hvert kort tegnede – [{bredde, fane, type, html}] – så teksterne kan læses og prøves
const htmlPath = flag('--html'); const drawn = [];
const [dumpPath, jsPath = __dirname + '/../custom_components/varmemodel/frontend/varmemodel-cards.js'] = argv;
const dump = JSON.parse(fs.readFileSync(dumpPath, 'utf8')).map((x) => x.result);
const [states, ereg, dreg, dash] = dump;

class FakeEl { constructor() { this.dataset = {}; } attachShadow() { this.shadowRoot = { innerHTML: '', addEventListener() {}, getElementById() { return null; }, querySelectorAll() { return []; } }; return this.shadowRoot; }
  dispatchEvent() {} addEventListener() {} get clientWidth() { return global.__W || 1400; } }
const defs = {};
global.HTMLElement = FakeEl;
global.ResizeObserver = class { observe() {} disconnect() {} };
global.window = { customCards: [], addEventListener() {}, dispatchEvent() {} };
global.customElements = { get: (t) => defs[t], define: (t, c) => { defs[t] = c; } };
global.CustomEvent = class { constructor(t, d) { this.type = t; this.detail = d; } };
global.history = { pushState() {} };
eval(fs.readFileSync(jsPath, 'utf8'));

const hass = {
  states: Object.fromEntries(states.map((s) => [s.entity_id, s])),
  entities: Object.fromEntries(ereg.entities.map((e) => [e.ei, { entity_id: e.ei, platform: e.pl, device_id: e.di, translation_key: e.tk }])),
  devices: Object.fromEntries(dreg.map((d) => [d.id, d])),
  callWS: () => Promise.resolve({}), callService: () => Promise.resolve(),
  language: 'da',
};

const cards = [];
const walk = (o, where) => {
  if (Array.isArray(o)) o.forEach((x) => walk(x, where));
  else if (o && typeof o === 'object') {
    if (typeof o.type === 'string' && o.type.startsWith('custom:varmemodel')) cards.push([where, o]);
    for (const v of Object.values(o)) walk(v, where);
  }
};
for (const v of dash.views) walk(v, v.title);

// Dashboardet på ét klik (strategy): dens kort tegnes også
const strat = defs['ll-strategy-dashboard-varmemodel'];
const stratViews = [];
if (strat) { strat.generate({}, hass).then((d) => stratViews.push(...d.views)); }
let bad = 0;
// Afsnittenes overskrifter: .h2, .pvh og fold-ud-titler, uden tal og uden navne fra opsætningen (rum/kilder)
const seen = {};
const titles = (type, html, mask) => {
  const out = seen[type] || (seen[type] = new Set());
  const re = /<(?:div class="(?:h2|pvh)"[^>]*|summary[^>]*)>([\s\S]*?)<\/(?:div|summary)>/g; let m;
  while ((m = re.exec(html))) {
    let t = m[1].replace(/<[^>]*>/g, ' ').replace(/&[a-z#0-9]+;/gi, ' ');
    for (const n of mask) t = t.split(n).join(' ');
    t = t.replace(/[·▾◆:]/g, ' ').split(/\s[-–]\s|\(|[0-9]/)[0].replace(/\s+/g, ' ').trim();
    if (t.length >= 4) out.add(t);
  }
};
const mask = [...new Set(states.flatMap((s) => [s.attributes && s.attributes.friendly_name, ...Object.keys((s.attributes && s.attributes.rooms) || {})]).filter(Boolean)
  .concat(cards.flatMap(([, c]) => Object.keys(c.sources || {}))))].sort((a, b) => b.length - a.length);
(async () => {
await Promise.resolve(); await Promise.resolve();
for (const v of stratViews) walk(v, `strategy: ${v.title}`);
for (const W of [1400, 420]) {
  global.__W = W;
  for (const [where, cfg] of cards) {
    const C = defs[cfg.type.slice(7)];
    if (!C) { console.log(`MANGLER ${cfg.type}`); bad++; continue; }
    const el = new C(); el._tall = W < 700; el.setConfig(cfg); el.hass = hass; el._draw();
    for (const k of [0, 3]) {
      if (el._setK) { el._k = k; el._draw(); }
      const html = el.shadowRoot ? el.shadowRoot.innerHTML : '';
      const m = html.match(/Fejl i kortet: ([^<]*)/);
      if (m) { console.log(`FEJL [${W}px, k=${k}] ${where} · ${cfg.type}: ${m[1]}`); bad++; }
      if (W === 1400) titles(cfg.type, html, mask);
      if (htmlPath && k === 0) drawn.push({ bredde: W, fane: where, type: cfg.type, html });
      // --svg mappe: anlægskortets tegning gemmes, så layoutet kan ses (bred og smal)
      if (svgDir && k === 0 && cfg.type === 'custom:varmemodel-anlaeg-card') { const sv = html.match(/<svg class="an"[\s\S]*?<\/svg>/); if (sv) fs.writeFileSync(`${svgDir}/anlaeg-${W}-${cards.indexOf(cards.find((x) => x[1] === cfg))}.svg`, sv[0]); }
      // og fremløbsgrafen (0.66.0)
      if (svgDir && k === 0) { const fc = html.match(/<svg viewBox="[^"]*"[^>]*aria-label="Fremløb[\s\S]*?<\/svg>/); if (fc) fs.writeFileSync(`${svgDir}/fremlob-${W}.svg`, fc[0].replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" style="background:#1c1c1c" ')); }
    }
  }
}
if (htmlPath) fs.writeFileSync(htmlPath, JSON.stringify(drawn));
if (writeExpect) {
  fs.writeFileSync(writeExpect, JSON.stringify(Object.fromEntries(Object.keys(seen).sort().map((t) => [t, [...seen[t]].sort()])), null, 1) + '\n');
  console.log(`funktionslisten skrevet: ${writeExpect}`);
}
if (expectPath) {
  const exp = JSON.parse(fs.readFileSync(expectPath, 'utf8'));
  for (const [t, list] of Object.entries(exp)) for (const x of t.startsWith('_') ? [] : list) {
    if (![...(seen[t] || [])].some((y) => y.startsWith(x))) { console.log(`MANGLER AFSNIT ${t}: »${x}«`); bad++; }
  }
}
console.log(bad ? `${bad} fejl` : `alle ${cards.length} kort tegnet uden fejl (bred og smal, inkl. ${stratViews.length} strategy-faner)`);
process.exit(bad ? 1 : 0);
})();
