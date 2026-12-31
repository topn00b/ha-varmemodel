/* Varmemodel-kort til Home Assistant.
 *
 * Kortene finder selv Varmemodels entiteter (platform "varmemodel") og enhedstræet
 * Hus → varmekilde → rum. Alt husspecifikt står i kortets opsætning (se README):
 * buffer, kortslutning (T-stykke), cirkulationspumpe og ekstra følere.
 *
 *   custom:varmemodel-anlaeg-card   anlægget: nu, planen og afvigelser
 *   custom:varmemodel-rum-card      rummene: målt, forudsagt og om forudsigelsen holdt
 *   custom:varmemodel-kilde-card    varmekildernes tal: effektivitet, bygning, anlæg
 *   custom:varmemodel-tiltag-card   energitiltag: afkøling, vaner, vind og før/efter
 *   custom:varmemodel-hus-card      Varmemodels status, planen og indstillingerne
 *
 * Pålidelighed: sikre tal vises som de er, foreløbige med »≈«, usikre nedtonet med »≈«,
 * manglende som »–«. Tryk på et tal for detaljer.
 */
(() => {
  'use strict';
  const VERSION = '0.100.7';

  // ------------------------------------------------------------------ hjælpere
  const num = (v) => { const x = parseFloat(v); return Number.isFinite(x) ? x : null; };
  const fmt = (v, d = 1) => (v === null || v === undefined || !Number.isFinite(+v) ? '–' : (+v).toFixed(d).replace('.', ','));
  // COP-modellens kurve over el-effekten (0.76.0): ret linje mellem knækkene [{el, d}, …], fladt uden for de yderste
  const curveAt = (kn, x) => {
    if (x <= kn[0].el) return kn[0].d;
    for (let i = 1; i < kn.length; i++) if (x <= kn[i].el) return kn[i - 1].d + (kn[i].d - kn[i - 1].d) * (x - kn[i - 1].el) / ((kn[i].el - kn[i - 1].el) || 1);
    return kn[kn.length - 1].d;
  };
  const sgn = (v, d = 1) => (v === null || v === undefined ? '–' : (v > 0 ? '+' : v < 0 ? '−' : '±') + fmt(Math.abs(v), d));
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const st = (h, e) => (e && h.states[e]) || null;
  // Følere der falder kortvarigt ud: vis seneste kendte værdi i op til 30 min. i stedet for »–«
  const LASTV = {};
  const sv = (h, e) => {
    const s = st(h, e); const v = s ? num(s.state) : null;
    if (v !== null) { LASTV[e] = [v, Date.now()]; return v; }
    const l = LASTV[e]; return l && Date.now() - l[1] < 1800e3 ? l[0] : null;
  };
  const at = (h, e) => (st(h, e) || {}).attributes || {};
  // Husets priszone pr. time (0.52.0): {ms: 'g'|'y'|'r'} fra zone-sensorens »schedule« (timer siden 1970 i UTC | én kode pr.
  // time) – samme zone som boksen øverst og planen, så alle kortets prisfarver siger det samme
  const zoneHours = (h, e) => {
    const [s0, codes] = String(at(h, e).schedule || '').split('|'); const out = {};
    if (codes && Number.isFinite(+s0)) for (let i = 0; i < codes.length; i++) out[(+s0 + i) * 3600e3] = codes[i];
    return out;
  };
  const isOn = (h, e) => (st(h, e) || {}).state === 'on';
  // Tal i tekster fra integrationen (Python skriver punktum): vis dansk komma – kun mellem to cifre
  const da = (s) => String(s ?? '').replace(/(\d)\.(\d)/g, '$1,$2');
  // Forklaring i en fold-ud: kortet viser status, tal og valg; »hvorfor« og »sådan virker det« ligger her. Fast id, så Base
  // åbner den igen efter en gentegning
  const how = (id, title, html, cls = 'sm mut') => `<details id="${esc(id)}"><summary class="sm">${esc(title)}</summary><div class="${cls}" style="margin-top:4px">${html}</div></details>`;
  // Planens begrundelse (tekst fra integrationen, led adskilt af » – « og »; «): første led fremme, resten som punkter
  const reasonParts = (r) => da(r || '').split(/ – |; /).map((x) => x.trim()).filter(Boolean);
  const whyMore = (id, r) => { const p = reasonParts(r); return p.length > 1 ? how(id, `Planens begrundelse (${p.length - 1} punkter)`, p.slice(1).map((x) => `• ${esc(x)}`).join('<br>')) : ''; };
  // Tal-indstilling som synlig dropdown inden for entitetens min/max/step (højst ca. 40 valg)
  const numSel = (h, e, u) => {
    const x = st(h, e); if (!x) return '–';
    const xa = x.attributes || {}; const cur = num(x.state);
    const lo = num(xa.min) ?? 0, hi = num(xa.max) ?? 10; let step = num(xa.step) || 1;
    while ((hi - lo) / step > 40) step *= 2;
    const d = Number.isInteger(step) ? 0 : String(step).split('.')[1].length;
    const vals = []; for (let v = lo; v <= hi + 1e-9; v += step) vals.push(Math.round(v * 1000) / 1000);
    if (cur !== null && !vals.some((v) => Math.abs(v - cur) < 1e-6)) vals.push(cur);
    vals.sort((p, q) => p - q);
    return `<select data-svc="number.set_value" data-eid="${esc(e)}">${vals.map((v) => `<option value="${v}"${cur !== null && Math.abs(v - cur) < 1e-6 ? ' selected' : ''}>${fmt(v, d)} ${esc(u)}</option>`).join('')}</select>`;
  };
  const hh = (n) => String(n).padStart(2, '0');
  // Hvor langt rummene må gå under gulvet i røde timer: økonomiens tal (kun på økonomi) og tallet for røde timer – det største
  // gælder. Mens der må varmes, er grænsen gulvet (0.49.2)
  const allowTxt = (pa) => {
    const eco = num(pa.economy) || 0; const red = num(pa.red_allowance) || 0;
    return `må gå ${fmt(Math.max(eco, red), 1)} °C under gulvet i røde timer${eco > red ? ' (økonomi)' : ''}`;
  };
  // Et klokkeslæt som dropdown med hele timer (en gemt værdi uden for de hele timer vises som sig selv): synligt valg, ikke et tidsfelt
  const hourSel = (e, state) => {
    const cur = String(state).slice(0, 5);
    const opts = [...new Set([...Array.from({ length: 24 }, (_, n) => `${hh(n)}:00`), cur])].sort();
    return `<select data-svc="time.set_value" data-eid="${esc(e)}">${opts.map((o) => `<option value="${o}"${o === cur ? ' selected' : ''}>kl. ${o.endsWith(':00') ? o.slice(0, 2) : o}</option>`).join('')}</select>`;
  };
  const dayTxt = (d) => {
    const a = new Date(d); a.setHours(0, 0, 0, 0); const b = new Date(); b.setHours(0, 0, 0, 0);
    const k = Math.round((a - b) / 864e5);
    const day = { '-1': 'i går ', 0: '', 1: 'i morgen ', 2: 'i overmorgen ' }[k];
    return day ?? `${d.getDate()}/${d.getMonth() + 1} `;
  };
  // »kl. 10« på hele timer, »kl. 10:15« midt i en time (rød og starttider følger kvartererne)
  // Navnene på de tal, der kan mangle (sensor.*_status → venter)
  const WAIT_NAMES = { wind_effect: 'vind og sol for huset', sun: 'sol i rummene', heat_loss: 'husets varmetab', emission: 'gulvenes afgivelse',
    max_power: 'største effekt', min_power: 'laveste effekt', flow_learned: 'lært fremløb', floor: 'gulvets varmelager', defrost: 'afrimning', cooling: 'husets afkøling',
    cop_steady: 'COP i stabil drift', cop_plan: 'COP i stabil drift (planens varmemåling)', cop_loss: 'ekstra el ved start og stop', start_loss: 'ekstra el pr. start', heat_unit: 'rørfølernes varme mod varmemålerens',
    out_gain: 'varme pr. kWh el efter udetemperaturen' };
  const when = (iso) => { const d = new Date(iso); return isNaN(d) ? '–' : `${dayTxt(d)}kl. ${hh(d.getHours())}${d.getMinutes() ? ':' + hh(d.getMinutes()) : ''}`; };
  const whenM = (iso) => { const d = new Date(iso); return isNaN(d) ? '–' : `${dayTxt(d)}kl. ${hh(d.getHours())}:${hh(d.getMinutes())}`; };
  const kW = (h, e) => { const v = sv(h, e); if (v === null) return null; return String(at(h, e).unit_of_measurement || '').toLowerCase() === 'w' ? v / 1000 : v; };
  const GR = '#2e9e5b', YE = '#d29b12', RE = '#d6453d', BL = '#3b82c4', OR = '#f2711c', ORT = '#e8890c', PU = '#8b5cf6';
  const mixCol = (v) => (v === null ? null : v > 1.5 ? RE : v > 0.5 ? YE : v < -0.5 ? BL : GR);

  // ------------------------------------------------------------------ Varmemodels entiteter
  let cache = { ents: null, devs: null, vm: null };
  function discover(h) {
    if (cache.ents === h.entities && cache.devs === h.devices) return cache.vm;
    const ents = Object.values(h.entities || {}).filter((e) => e.platform === 'varmemodel');
    const status = ents.find((e) => e.translation_key === 'status');
    let vm = null;
    if (status) {
      const tk = (dev, key) => (ents.find((e) => e.device_id === dev && e.translation_key === key) || {}).entity_id;
      const devs = Object.values(h.devices || {});
      const name = (d) => d.name_by_user || d.name || '';
      const sources = devs.filter((d) => d.via_device_id === status.device_id && ents.some((e) => e.device_id === d.id)).map((d) => {
        const plan = tk(d.id, 'plan_now');
        const rooms = devs.filter((r) => r.via_device_id === d.id)
          .map((r) => ({ id: r.id, name: name(r), model: tk(r.id, 'room_device') || tk(r.id, 'room'), heat: tk(r.id, 'room_heat_device') || tk(r.id, 'room_heat') }))
          .filter((r) => r.model);
        // Luft-luft har også en plan (fra 0.6): typen afgøres af enhedens model, ellers af fremløbsplanen
        const hydro = d.model ? d.model !== 'Luft-luft' : !!tk(d.id, 'plan_flow');
        return { id: d.id, name: name(d), kind: hydro ? 'hydronic' : 'air_air', plan, rooms, e: (k) => tk(d.id, k) };
      });
      sources.forEach((s) => s.rooms.forEach((r) => { r.src = s; }));
      const hyd = sources.find((s) => s.kind === 'hydronic');
      vm = { status: status.entity_id, e: (k) => tk(status.device_id, k), sources, rooms: sources.flatMap((s) => s.rooms), plan: hyd ? hyd.plan : null };
    }
    cache = { ents: h.entities, devs: h.devices, vm };
    return vm;
  }
  const sensorsOf = (h, s) => at(h, s.kind === 'hydronic' ? s.plan : s.e('el_yesterday'))['følere'] || {};

  // Rummets præcision over 6 timer: den afprøvede (modellen kørt frem med målt tilførsel), ellers fittets
  // Afprøvet uden varme (0.43.0): 4 timer, hvor kilden stod (fx rødt). Over 0,3 °C skævhed markeres – så ville rummet falde
  // hurtigere (negativ) eller langsommere (positiv) i pauserne, end planen regner med
  const offTip = (a) => (a.uden_varme_vinduer ? ` · uden varme (${a.uden_varme_vinduer} gange 4 t): ±${fmt(a['uden_varme_præcision_4_timer'], 2)}, skævhed ${sgn(a['uden_varme_skævhed_4_timer'], 2)} °C` : '');
  const offWarn = (a) => (a.uden_varme_vinduer && Math.abs(num(a['uden_varme_skævhed_4_timer']) ?? 0) >= 0.3
    ? ` <span class="amber" title="Uden varme falder rummet ${num(a['uden_varme_skævhed_4_timer']) < 0 ? 'hurtigere' : 'langsommere'} end modellen regner med (skævhed ${sgn(a['uden_varme_skævhed_4_timer'], 2)} °C på 4 timer)">⚠ uden varme ${sgn(a['uden_varme_skævhed_4_timer'], 1)}</span>` : '');
  // Tidskonstant: over 1000 timer kan ikke måles af rummets data (afkølingen mod ude er for lille til at skille fra resten)
  const TK = (h, e, v) => (num(v) !== null && num(v) > 1000 ? `<span class="v mut" data-e="${esc(e)}" title="Afkølingen mod ude er for lille til at måle en tidskonstant (${fmt(v, 0)} t)">over 1000 t</span>` : A(h, e, v, 0, 't'));
  const P6 = (a) => (a['præcision_6_timer_afprøvet'] != null ? Math.max(a['præcision_6_timer_afprøvet'], a['præcision_6_timer'] ?? 0) : a['præcision_6_timer']);
  // Pålidelighed for et tal fra Varmemodel
  function rel(s) {
    if (!s || num(s.state) === null) return 'mangler';
    const a = s.attributes || {};
    const r2 = a.forklaringsgrad, p6 = P6(a);
    if ((r2 != null && r2 < 0.3) || (p6 != null && p6 > 0.6) || a.kilde === 'prior') return 'usikker';
    const lim = String(a['begrænsning'] ?? 'ok');
    if (lim.startsWith('ny model') || (a.blokke != null && a.blokke < 100) || (a['målinger'] != null && a['målinger'] < 20)) return 'forel';
    return 'sikker';
  }
  const RELTXT = { sikker: 'sikker', forel: 'foreløbig', usikker: 'usikker', mangler: 'mangler data' };
  // Tal fra en entitet: pålidelighed, pil når vagten har holdt tallet tilbage, tryk = detaljer
  function V(h, e, d = 1, unit = '') {
    const s = st(h, e); const r = rel(s);
    if (r === 'mangler') {
      const why = s ? (s.attributes.note || s.attributes['begrænsning'] || 'for lidt data') : 'ikke fundet';
      return `<span class="v mangler" data-e="${esc(e || '')}" title="${esc(why)}">–</span>`;
    }
    const a = s.attributes; const v = num(s.state);
    const lim = String(a['begrænsning'] ?? 'ok'); const bv = num(a['beregnet_værdi']);
    const arrow = bv !== null && lim !== 'ok' && !lim.startsWith('ny model') && Math.abs(bv - v) > 5e-4 ? (bv > v ? ' ↗' : ' ↘') : '';
    return `<span class="v ${r}" data-e="${esc(e)}" title="${RELTXT[r]}">${r !== 'sikker' ? '≈' : ''}${fmt(v, d)}${unit ? ' ' + unit : ''}${arrow}</span>`;
  }
  // Tal fra en attribut, med entitetens pålidelighed
  function A(h, e, v, d = 1, unit = '') {
    const r = rel(st(h, e));
    if (v === null || v === undefined || !Number.isFinite(+v)) return `<span class="v mangler" data-e="${esc(e || '')}">–</span>`;
    const c = r === 'mangler' ? '' : r;
    return `<span class="v ${c}" data-e="${esc(e)}" title="${RELTXT[r]}">${c && c !== 'sikker' ? '≈' : ''}${fmt(v, d)}${unit ? ' ' + unit : ''}</span>`;
  }
  // Almindelig måling (ingen model): tryk = historik
  const M = (h, e, d = 1, unit = '', cls = '') => `<span class="v ${cls}" data-e="${esc(e || '')}">${fmt(sv(h, e), d)}${unit ? ' ' + unit : ''}</span>`;

  // Rummets luftfugtighed (0.100.7): sidder der en fugtføler i samme enhed som temperaturføleren, er det den. Er der flere,
  // er det ikke til at vide hvilken – så skal den vælges på rummet
  function rhOf(h, tE) {
    const dev = tE && ((h.entities || {})[tE] || {}).device_id; if (!dev) return null;
    const l = Object.values(h.entities).filter((e) => e.device_id === dev && ((h.states[e.entity_id] || {}).attributes || {}).device_class === 'humidity');
    return l.length === 1 ? l[0].entity_id : null;
  }
  const rhTxt = (d) => `RF ${d.rh === null ? '–' : fmt(d.rh, 0)} %`;

  // Et rum: målt, forudsagt for 6 timer siden (ramt/over/under) og de næste timer
  function room(h, vm, r) {
    const a = at(h, r.model); const pa = at(h, vm.plan);
    const tE = a['temperaturføler']; let t = sv(h, tE);
    // Føleren har været væk i over 30 min.: planen bruger rummets forudsigelse – vis den med »≈«
    const est = t === null ? ((pa.rooms_estimated || {})[r.name] || null) : null;
    if (est) t = num(est['forudsagt']);
    const fc = (pa.rooms_forecast || {})[r.name] || null; const pl = pa.plan || [];
    const chk = (pa.rooms_check || {})[r.name] || null;
    let low = null, lowT = null;
    if (fc && fc.length && pl.length >= fc.length) { let k = 0; fc.forEach((v, i) => { if (v < fc[k]) k = i; }); low = fc[k]; lowT = pl[k].t; }
    const status = chk ? chk.status || (Math.abs(chk['afvigelse']) <= 0.2 ? 'ramt' : chk['afvigelse'] > 0 ? 'over' : 'under') : null;
    const cls = status === 'over' ? 'orange' : status === 'under' ? 'blue' : '';
    const valve = a.telestat || null;
    const vs = valve === 'altid åben' ? 'on' : valve ? (st(h, valve) || {}).state : null;
    const passive = a.i_plan === false && !valve && r.src.kind === 'hydronic';
    const hE = a['fugtføler'] || rhOf(h, tE); const rh = hE ? sv(h, hE) : null;
    return { r, a, tE, t, hE, rh, est, fc, pl, f3: fc && fc.length > 2 ? fc[2] : null, f6: fc && fc.length > 5 ? fc[5] : null, low, lowT, chk, status, cls, valve, vs, passive };
  }
  // Planens næste skift (on/off) inden for forudsigelsen og rummets temperatur i det øjeblik (0.94.0)
  function turns(d, max = 2) {
    const fc = d.fc || [], pl = d.pl || [], out = [];
    const on = (p) => !!p && !p.blocked && (num(p.heat_kw) || 0) > 0.05;
    for (let i = 1; i < Math.min(pl.length, fc.length + 1) && out.length < max; i++) {
      if (on(pl[i]) !== on(pl[i - 1]) && fc[i - 1] != null) out.push({ t: pl[i].t, v: fc[i - 1], on: on(pl[i]) });
    }
    return out;
  }
  const turnTxt = (x) => `${x.on ? 'on' : 'off'} kl. ${hh(new Date(x.t).getHours())}: ${fmt(x.v)}°`;
  const turnTip = 'Rummets forudsagte temperatur, når planen næste gang tænder (on) eller slukker (off) for varmen';
  // Rummets temperatur nu som tekst: målt, eller »≈« forudsagt, når føleren er væk
  const tTxt = (d) => (d.t === null ? '–' : `${d.est ? '≈' : ''}${fmt(d.t)} °C`);
  const estTip = (d) => (d.est ? `forudsagt – føleren har ikke målt siden ${whenM(d.est['sidste_måling'])}; planen bruger forudsigelsen` : '');
  const statusTxt = (d) => (d.est ? 'uden måling' : !d.chk ? (d.fc ? 'tjekkes efter 6 t' : 'ingen forudsigelse') : d.status === 'ramt' ? 'ramt' : `${d.status} ${sgn(d.chk['afvigelse'])}`);
  // Hvor meget et rum varmer eller køler sine naborum lige nu (fx en kælder under et køkken)
  function pulls(h, vm, r, t) {
    let best = null;
    for (const o of vm.rooms) {
      if (o === r) continue;
      const nb = (at(h, o.model).nabozoner || {})[r.name]; if (!nb) continue;
      const to = sv(h, at(h, o.model)['temperaturføler']); if (to === null || t === null) continue;
      const eff = nb.per_h_k * (t - to);
      if (!best || Math.abs(eff) > Math.abs(best.eff)) best = { name: o.name, eff };
    }
    return best;
  }

  // ------------------------------------------------------------------ fælles kort
  const CSS = `
  :host{display:block}
  ha-card{padding:12px 14px;overflow:hidden}
  .h{font-size:16px;font-weight:600;margin:4px 0 8px}
  .h2{font-size:13px;font-weight:600;margin:14px 0 6px;color:var(--secondary-text-color);text-transform:uppercase;letter-spacing:.04em}
  .mut{color:var(--secondary-text-color)}.sm{font-size:12px}
  .v{cursor:pointer;white-space:nowrap}.v:hover{text-decoration:underline dotted}
  .v.usikker{opacity:.5}.v.mangler{color:var(--secondary-text-color)}
  .wrap{overflow-x:auto}
  .upd{background:var(--warning-color,#f5a623);color:#000;border-radius:8px;padding:8px 10px;margin-bottom:10px;font-size:14px;cursor:pointer}
  table{border-collapse:collapse;width:100%;font-size:14px}
  th{font-weight:500;color:var(--secondary-text-color);text-align:left;padding:4px 6px;border-bottom:1px solid var(--divider-color);white-space:nowrap}
  td{padding:6px;border-bottom:1px solid var(--divider-color);vertical-align:top;white-space:nowrap}
  .n{text-align:right}
  .blue{color:${BL}}.orange{color:${ORT}}.red{color:${RE}}.green{color:${GR}}.amber{color:${YE}}
  .flag{color:#fff;background:${RE};border-radius:8px;padding:0 6px;font-weight:700;margin-left:4px;cursor:pointer}
  .leg{font-size:12px;color:var(--secondary-text-color);margin-top:10px;line-height:1.6}
  .grid{display:grid;grid-template-columns:1fr auto;gap:5px 14px;font-size:14px;align-items:baseline}
  .grid>div:nth-child(odd){color:var(--secondary-text-color)}
  button.lnk{font:inherit;color:var(--primary-color);background:none;border:0;padding:0;cursor:pointer}
  .bars text{fill:var(--secondary-text-color);font-size:11px}
  `;
  const LEG = '<details id="vmLeg" class="leg"><summary>Tegnforklaring</summary>≈ foreløbig · <span style="opacity:.5">≈ usikker</span> · – mangler data · ↗/↘ holdt tilbage af vagten · '
    + '<span class="orange">over</span>/<span class="blue">under</span> forudsigelsen fra 6 timer før · <span class="flag">!</span> afviger mere end dobbelt så meget som normalt · tryk på et tal for detaljer</details>';

  // Kører browseren en ældre udgave af kortene end integrationen (opdateret, men appen er ikke genindlæst)? Så vises en
  // linje øverst i kortene, der genindlæser siden. Tjekkes højst hvert 10. minut for alle kort tilsammen.
  let verT = 0, verNew = null;
  const checkVersion = (h, redraw) => {
    if (!h || !h.callWS || Date.now() - verT < 600000) return;
    verT = Date.now();
    Promise.resolve(h.callWS({ type: 'manifest/get', integration: 'varmemodel' })).then((m) => {
      const was = verNew; verNew = m && m.version && m.version !== VERSION ? String(m.version) : null;
      if (verNew !== was) redraw();
    }).catch(() => {});
  };

  // Kortenes egne valg huskes i browserfanen (0.53.0 – brugeren 30/11-2026: »fanerne hopper tilbage når man navigerer rundt«):
  // Home Assistant bygger kortene forfra, når dashboardet genindlæses, og så stod knapperne og afsnittene tilbage på start
  const hashStr = (x) => { let n = 0; for (let i = 0; i < x.length; i++) n = (n * 31 + x.charCodeAt(i)) | 0; return (n >>> 0).toString(36); };
  const SCROLLS = new Map();
  class Base extends HTMLElement {
    setConfig(c) { this._c = c || {}; this._open = this._open || new Set(); this._restore(); if (this._h) this._draw(); }
    _sk() { return `vmcard:${this.localName}:${hashStr(JSON.stringify(this._c || {}))}`; }
    _restore() {
      try {
        const v = JSON.parse(sessionStorage.getItem(this._sk()) || 'null');
        if (v && Array.isArray(v.open)) for (const id of v.open) this._open.add(id);
        if (v && v.k != null && this._k == null) this._k = v.k;
      } catch (e) { /* ingen lager i browseren: kortet virker uden */ }
    }
    _persist() { try { sessionStorage.setItem(this._sk(), JSON.stringify({ k: this._k ?? null, open: [...this._open] })); } catch (e) { /* ingen lager */ } }
    set hass(h) {
      this._h = h;
      const t = Date.now();
      if (t - (this._last || 0) > 2500) { this._last = t; this._draw(); }
      else if (!this._tm) this._tm = setTimeout(() => { this._tm = null; this._last = Date.now(); this._draw(); }, 2500);
    }
    get hass() { return this._h; }
    getCardSize() { return 8; }
    getGridOptions() { return { columns: 'full', min_columns: 6 }; }
    _draw(force) {
      if (!this._h || !this._c) return;
      if (!this.shadowRoot) {
        const r = this.attachShadow({ mode: 'open' });
        r.addEventListener('click', (ev) => {
          const path = ev.composedPath();
          if (path.find((x) => x.dataset && x.dataset.reload)) { location.reload(); return; }
          const act = path.find((x) => x.dataset && x.dataset.act);
          if (act) { this._h.callService('homeassistant', 'toggle', { entity_id: act.dataset.act }); return; }
          const kk = path.find((x) => x.dataset && x.dataset.k !== undefined);
          if (kk && this._setK) { this._setK(kk.dataset.k); return; }
          const nav = path.find((x) => x.dataset && x.dataset.nav);
          if (nav) { history.pushState(null, '', nav.dataset.nav); window.dispatchEvent(new CustomEvent('location-changed')); return; }
          const t = path.find((x) => x.dataset && x.dataset.e);
          if (t) { ev.stopPropagation(); this.dispatchEvent(new CustomEvent('hass-more-info', { detail: { entityId: t.dataset.e }, bubbles: true, composed: true })); }
        });
        // Indstillinger: dropdowns, tal og tider skriver straks til Varmemodels entiteter
        r.addEventListener('change', (ev) => {
          const el = ev.target;
          if (el && el.dataset && el.dataset.multi) {
            // flervalg (»Varmer for«): de afkrydsede rum → den valgmulighed, der er netop den kombination
            const eid = el.dataset.multi;
            const picked = [...r.querySelectorAll('input[data-multi]')].filter((b) => b.dataset.multi === eid && b.checked).map((b) => b.value);
            const opts = ((this._h.states[eid] || {}).attributes || {}).options || [];
            const opt = picked.length ? opts.find((o) => { const p = o.split(' + '); return p.length === picked.length && picked.every((x) => p.includes(x)); }) : 'none';
            if (opt) this._h.callService('select', 'select_option', { entity_id: eid, option: opt });
            return;
          }
          if (!el || !el.dataset || !el.dataset.svc) return;
          const [dom, svc] = el.dataset.svc.split('.'); const eid = el.dataset.eid; let data = { entity_id: eid };
          if (svc === 'select_option') data.option = el.value;
          else if (svc === 'set_value' && dom === 'time') data.time = el.value.length === 5 ? el.value + ':00' : el.value;
          else if (svc === 'set_value') data.value = +el.value;
          this._h.callService(dom, svc, data); el.blur();
        });
        r.addEventListener('toggle', (ev) => { const d = ev.target; if (d && d.id) { if (d.open) this._open.add(d.id); else this._open.delete(d.id); this._persist(); } }, true);
        // Mobil (0.52.0 – brugeren 30/11-2026: »Hvorfor kan jeg ikke holde på timerne og se prisen på mobil? På pc kan jeg
        // mouse hover«): en telefon viser ikke hover-teksten (title). Tryk eller hold på et felt – en time, en søjle, et
        // punkt – og teksten står over fingeren; glid hen over timerne for at se dem efter hinanden. Musen bruger stadig hover.
        const tipText = (el) => {
          for (let x = el; x && x !== r && x.nodeType === 1; x = x.parentNode) {
            const t = x.getAttribute('title'); if (t) return t;
            const c = [...x.children].find((y) => String(y.tagName).toLowerCase() === 'title'); if (c) return c.textContent;
            if (x.tagName === 'HA-CARD') break;
          }
          return null;
        };
        const hideTip = (ms) => {
          clearTimeout(this._tipT);
          this._tipT = setTimeout(() => { const t = r.querySelector('.vmtip'); if (t) t.style.display = 'none'; this._tipUntil = 0; }, ms);
        };
        const showTip = (ev) => {
          const el = (r.elementFromPoint && r.elementFromPoint(ev.clientX, ev.clientY)) || ev.target;
          const txt = el && tipText(el); const card = r.querySelector('ha-card');
          if (!txt || !card) return false;
          let tip = card.querySelector('.vmtip');
          if (!tip) { tip = document.createElement('div'); tip.className = 'vmtip'; card.appendChild(tip); }
          tip.textContent = txt; tip.style.display = 'block';
          const cr = card.getBoundingClientRect(); const tw = tip.offsetWidth; const th = tip.offsetHeight;
          const x = Math.min(cr.width - tw - 4, Math.max(4, ev.clientX - cr.left - tw / 2));
          const y = ev.clientY - cr.top - th - 22;
          tip.style.left = `${x}px`; tip.style.top = `${y >= 0 ? y : ev.clientY - cr.top + 24}px`;
          clearTimeout(this._tipT); this._tipUntil = Date.now() + 4000;
          return true;
        };
        r.addEventListener('pointerdown', (ev) => {
          if (ev.pointerType === 'mouse') return;
          this._tipOn = showTip(ev); if (!this._tipOn) hideTip(0);
        }, { passive: true });
        r.addEventListener('pointermove', (ev) => { if (ev.pointerType !== 'mouse' && this._tipOn) showTip(ev); }, { passive: true });
        for (const e of ['pointerup', 'pointercancel']) {
          r.addEventListener(e, (ev) => { if (ev.pointerType !== 'mouse' && this._tipOn) { this._tipOn = false; hideTip(2500); } }, { passive: true });
        }
        // hold på et felt: ingen telefonmenu oven i teksten
        r.addEventListener('contextmenu', (ev) => { if (this._tipOn || Date.now() < (this._tipUntil || 0)) ev.preventDefault(); });
        // Brugeren ruller (i en bred tabel eller hen over kortet): vent med at tegne om, ellers hopper tabellen tilbage
        const move = () => { this._moved = Date.now(); };
        for (const ev of ['touchmove', 'wheel']) r.addEventListener(ev, move, { passive: true });
        r.addEventListener('scroll', move, { passive: true, capture: true });
      }
      // Tegn ikke om, mens en dropdown eller et felt er i brug (ellers lukker den) – eller mens der rulles
      const ae = this.shadowRoot.activeElement;
      if (ae && ['SELECT', 'INPUT'].includes(ae.tagName)) { clearTimeout(this._tmE); this._tmE = setTimeout(() => this._draw(), 1500); return; }
      if (!force && Date.now() - (this._moved || 0) < 1200) { clearTimeout(this._tmE); this._tmE = setTimeout(() => this._draw(), 1300); return; }
      if (!force && Date.now() < (this._tipUntil || 0)) { clearTimeout(this._tmE); this._tmE = setTimeout(() => this._draw(), 1000); return; }
      checkVersion(this._h, () => this._draw(true));
      const vm = discover(this._h);
      let body;
      try { body = vm ? this.body(this._h, vm) : '<div class="mut">Varmemodel er ikke sat op endnu.</div>'; }
      catch (e) { body = `<div class="red">Fejl i kortet: ${esc(e && e.message)}</div>`; }
      // Uændret indhold tegnes ikke om: tabeller, markeret tekst og åbne afsnit får lov at stå (de fleste tilstands-
      // ændringer i huset rører ikke kortet)
      const html = `<style>${CSS}${this.css || ''}</style><ha-card>${verNew ? `<div class="upd" data-reload="1">Kortene er opdateret til ${esc(verNew)} (du ser ${VERSION}) – tryk her for at genindlæse</div>` : ''}${this._c.title ? `<div class="h">${esc(this._c.title)}</div>` : ''}${body}</ha-card>`;
      if (!force && html === this._html) return;
      this._html = html;
      // Kortets egne rulleområder (brede tabeller på mobil) beholder deres position hen over en gentegning
      // (og hen over, at Home Assistant bygger hele kortet forfra: positionerne huskes pr. kort uden for elementet)
      const was = [...this.shadowRoot.querySelectorAll('.wrap')];
      const sc = was.length ? was.map((e) => [e.scrollLeft, e.scrollTop]) : (SCROLLS.get(this._sk()) || []);
      SCROLLS.set(this._sk(), sc);
      this.shadowRoot.innerHTML = html;
      for (const id of this._open) { const d = this.shadowRoot.getElementById(id); if (d) d.open = true; }
      const put = () => this.shadowRoot.querySelectorAll('.wrap').forEach((e, i) => { if (sc[i] && (sc[i][0] || sc[i][1])) { e.scrollLeft = sc[i][0]; e.scrollTop = sc[i][1]; } });
      put();
      // … og igen, når browseren har lagt kortet ud (er bredden ikke kendt endnu, bliver positionen ellers 0)
      if (sc.some((p) => p && (p[0] || p[1])) && typeof requestAnimationFrame === 'function') requestAnimationFrame(() => { if (this._html === html) put(); });
    }
  }


  // ------------------------------------------------------------------ plantegning (heatmap)
  // Rummene tegnes efter din plantegning (cm) og farves efter temperaturen i forhold til rummets gulv og loft:
  // blå under gulvet, lyseblå tæt på, grøn godt, gul tæt på loftet, rød over. Knapper viser forudsigelsen de næste timer.
  const TCOL = (t, lo, hi) => {
    if (t === null) return '#e0e0e0';
    const fl = lo ?? 19.5, cap = hi ?? fl + 3;
    if (t < fl) return '#7fb2e5';
    if (t < fl + 0.5) return '#b9dcf2';
    if (t <= cap - 0.5) return '#a8dbb5';
    if (t <= cap) return '#f6d98b';
    return '#ef9a8f';
  };
  // Glidende farve: blå under gulvet → grøn i komfort → rav ved loftet → rød over
  const HCOL = (t, lo, hi) => {
    if (t === null) return '#8a9198';
    const fl = lo ?? 19.5, cap = hi ?? fl + 3;
    const stops = [[fl - 1, 212], [fl, 200], [fl + 0.5, 150], [cap - 0.5, 140], [cap, 42], [cap + 1, 4]];
    let hue = t <= stops[0][0] ? stops[0][1] : stops[stops.length - 1][1];
    for (let i = 0; i < stops.length - 1; i++) { const [a, ha] = stops[i], [b, hb] = stops[i + 1]; if (t >= a && t <= b) { hue = ha + ((t - a) / (b - a || 1)) * (hb - ha); break; } }
    return `hsl(${Math.round(hue)} 62% 52%)`;
  };
  const pts = (x) => (x.points || (x.rect ? [[x.rect[0], x.rect[1]], [x.rect[0] + x.rect[2], x.rect[1]], [x.rect[0] + x.rect[2], x.rect[1] + x.rect[3]], [x.rect[0], x.rect[1] + x.rect[3]]] : []));
  const mid = (p) => [p.reduce((a, q) => a + q[0], 0) / (p.length || 1), p.reduce((a, q) => a + q[1], 0) / (p.length || 1)];

  // Opvarmning før rød: tekst ud fra planens preload_window
  function preText(h, s, short) {
    const w = at(h, s.plan).preload_window; if (!w || !w.fra) return '';
    const u = s.kind === 'hydronic' ? 'kWh varme' : 'kWh el'; const k = (t) => { const d = new Date(t); return `${hh(d.getHours())}:${hh(d.getMinutes())}`; };
    const now = Date.now(); const on = Date.parse(w.fra) <= now && now < Date.parse(w.til);
    const t = `opvarmning før rød kl. ${k(w.fra)}–${k(w.til)}${on ? ' (nu)' : ''}` + (w.blokering_fra ? ` · rød ${k(w.blokering_fra)}–${k(w.blokering_til)}` : '');
    return short ? t : `${t} (${fmt(w.kwh)} ${u})`;
  }

  // Hvorfor planen er off lige nu (0.100.3, brugeren 27/12-2026: off i en grøn time, og grunden lå kun i fold-ud'en).
  // Integrationen siger, hvad planens tal kan bære (»pause« på Plan nu). Prisen holdes op mod den, der står i boksen: den
  // følger kvarteret, planen regner med timen – er de vendt om, er prisen ikke grunden lige nu
  function pauseText(h, s, price) {
    const a = at(h, s.plan), w = a.pause; if (!w) return '';
    const kr = num(w.pris);
    if (kr !== null && price !== null && +kr.toFixed(2) < +price.toFixed(2)) {
      return `venter på billigere strøm: i snit ${w['anslået'] ? 'ca. ' : ''}${fmt(kr, 2)} kr mod ${fmt(price, 2)} nu`
        + (w.holder ? ', og rummene holder grænsen' : w.rum ? `, men ${w.rum} kommer under grænsen (${fmt(w.temp)} °C)` : '');
    }
    // luft-luft skriver selv sin opvarmning før rød i boksen – så er det den, der ventes på
    return w.holder && !(s.kind !== 'hydronic' && preText(h, s)) ? `rummene er varme nok${a.next_on ? ' så længe' : ''}` : '';
  }

  // Indstillinger for en Varmemodel-enhed som rigtige kontroller (dropdown, tal, tid, kontakt), grupperet
  const SET_GROUPS = [
    ['Styring', ['air_control', 'air_boost', 'air_priority', 'air_rooms', 'air_economy', 'hydro_control', 'flow_control']],
    ['Blæser: laveste og højeste (støj)', ['air_fan_min', 'air_fan_day', 'air_fan_night', 'air_night_start', 'air_night_end']],
    ['Stigens temperaturer', ['air_ref', 'air_sp_low', 'air_sp_top', 'air_ref_max']],
    ['Lameller', ['air_swing_v', 'air_swing_h']],
  ];
  // Kortets egne navne (uafhængigt af HA's systemsprog)
  const SET_NAMES = {
    air_control: 'Varmemodel styrer varmepumpen', air_boost: 'Jeg fryser', flow_control: 'Varmemodel styrer fremløb', hydro_control: 'Varmemodel styrer varmepumpen', air_fan_day: 'Maks. blæser dag', air_fan_night: 'Maks. blæser nat',
    air_night_start: 'Nat begynder', air_night_end: 'Nat slutter', air_swing_v: 'Lameller op/ned', air_swing_h: 'Lameller side',
    air_priority: 'Prioritet', air_fan_min: 'Min. blæser', air_economy: 'Økonomi: må gå under gulvet i røde timer med',
    air_ref: 'Føler ved enheden', air_sp_low: 'Laveste setpunkt', air_sp_top: 'Højeste setpunkt', air_ref_max: 'Varmest ved enheden',
    air_vent_control: 'Varmemodel styrer ventilationen', air_vent_rooms: 'Henter varme til', air_vent_day: 'Maks. hastighed dag', air_vent_night: 'Maks. hastighed nat',
    air_vent_speed: 'Hastighed', air_vent_red: 'Kører også i blokerede timer', air_rooms: 'Varmer for',
  };
  // Valgenes navne på kortet (værdien, der gemmes, er uændret)
  const OPT_NAMES = { economy: 'økonomi', balance: 'balance', comfort: 'komfort', enheden: 'enhedens egen føler', setpoint: 'efter højeste setpunkt' };
  // Prioritet (husets valg): dropdown + hvad hvert trin ville vælge lige nu – planen regner selv pris og virkning ud for
  // hver hævning af fremløbet (ingen faste prisgrænser), så man kan se, hvad et trin koster, før man vælger det
  function priorityBox(h, vm, src) {
    const eid = vm && vm.e('priority'); const s0 = st(h, eid); if (!s0) return '';
    const rows = ((at(h, src.plan).prioritet || {}).trin) || [];
    const sel = `<select data-svc="select.select_option" data-eid="${esc(eid)}">${((s0.attributes || {}).options || []).map((x) => `<option value="${esc(x)}"${x === s0.state ? ' selected' : ''}>${esc(OPT_NAMES[x] || x)}</option>`).join('')}</select>`;
    const base = rows.find((x) => x.trin === 'economy');
    const roomTxt = (x) => (x.rum == null ? 'rummene holder deres grænser' : x.temp == null ? `${esc(x.rum)} holder sin grænse`
      : `${esc(x.rum)} i snit ${fmt(x.snit, 2)} °C under grænsen i ${x.timer} t <span class="mut">(lavest ${fmt(x.temp, 1)} °C ${x.kl ? when(x.kl) : ''})</span>`);
    // Giver alle trin samme plan, ville tabellen være tre ens rækker: vis én linje i stedet
    const key = (x) => JSON.stringify({ ...x, trin: null });
    const same = rows.length > 1 && rows.every((x) => key(x) === key(rows[0]));
    // Fremløbskolonnen kun, når et trin hæver fremløbet (ellers en kolonne af »–«)
    const raised = rows.some((x) => x['hævet']);
    const tr = rows.map((x) => {
      const d = base && x !== base ? x.kr - base.kr : null;
      return `<tr><td>${x.trin === s0.state ? '<b>' : ''}${esc(OPT_NAMES[x.trin] || x.trin)}${x.trin === s0.state ? ' ◆</b>' : ''}</td><td class="n">${fmt(x.kr, 0)} kr${d === null ? '' : ` <span class="mut">(${sgn(d, 0)})</span>`}</td>`
        + `${raised ? `<td class="n">${x['hævet'] ? `+${x['hævet']} °C` : '–'}</td>` : ''}<td>${roomTxt(x)}</td></tr>`;
    }).join('');
    const body = !rows.length ? '<div class="sm mut">Alle tre trin giver samme plan lige nu.</div>'
      : same ? `<div class="sm">Alle tre trin giver samme plan nu: ${fmt(rows[0].kr, 0)} kr${rows[0]['hævet'] ? ` · fremløb +${rows[0]['hævet']} °C` : ''} · ${roomTxt(rows[0])}</div>`
        : `<div class="wrap"><table><tr><th>trin</th><th class="n">planens pris</th>${raised ? '<th class="n">fremløb</th>' : ''}<th>rummet, der afgør det</th></tr>${tr}</table></div>`;
    // Fremløbet efter start følger prioriteten: økonomi og balance søger det laveste fremløb, komfort bruger planens
    const fm = at(h, src.e('command')).flow_mode;
    const fmNu = fm === 'lavest' ? 'søger det laveste, der holder rummene' : fm === 'plan'
      ? (s0.state === 'comfort' ? 'planens fremløb direkte' : 'planens fremløb direkte (ingen rum med en grænse at søge efter)') : null;
    const fmRow = fmNu ? `<div class="sm" style="margin-top:6px"><b>Fremløb efter start:</b> ${esc(fmNu)}.</div>` : '';
    return `<div class="b"><div class="pvh">Prioritet ${sel}<span class="mut sm"> · gemmes i Varmemodel</span></div>${body}${fmRow}`
      + how('prHow', 'Sådan virker prioriteten', 'Planen regner hver gang alle hævninger af fremløbet igennem – op til det, varmepumpen kan yde. '
        + '<b>Økonomi:</b> den billigste plan (der hæves kun, når et rum derved kan holde sin grænse), og varmepumpen holdes i sit rolige område – planen regner kun med den effekt. '
        + '<b>Balance:</b> halvdelen af det, der kan hentes. <b>Komfort:</b> det hele.<br>'
        + 'Efter en start søger økonomi og balance det laveste fremløb, der holder rummene over gulvet (aldrig under gulvenes neutrale retur + 3 °C); komfort skriver planens fremløb med det samme. '
        + 'Prioriteten bestemmer også, hvor hårdt varmepumpen presses på vej mod planens fremløb (»Opvarmning« under fremløbet). Forskelle under følernes 0,1 °C tæller ikke.') + '</div>';
  }
  // Rød, gul og grøn og prisloftet (0.47.0: begge i Varmemodel). Zonerne: døgnets billigste tredjedel grøn, dyreste rød,
  // over loftet altid rød. Loftet er Varmemodels eget tal – eller en hjælper, hvis der er valgt en i opsætningen.
  // Prisloftet og zonerne (1/12-2026: samlet med tidslinjen øverst – før en egen boks »Rød, gul og grøn«)
  function priceCapParts(h, vm) {
    const f = (vm && at(h, vm.status)['følere']) || {}; const own = !f.prisloft;
    const eid = f.prisloft || (vm && vm.e('price_cap')); const s0 = st(h, eid);
    let sel = '';
    if (s0) {
      const cur = num(s0.state); const a = s0.attributes || {};
      const lo = Math.max(num(a.min) ?? 0, 1), hi = Math.min(num(a.max) ?? 10, 8);
      const vals = []; for (let v = lo; v <= hi + 1e-9; v += 0.25) vals.push(Math.round(v * 100) / 100);
      if (cur !== null && !vals.some((v) => Math.abs(v - cur) < 0.005)) vals.push(cur);
      vals.sort((x, y) => x - y);
      const optTxt = (v) => (own && v === 0 ? 'intet loft' : `${fmt(v, 2)} kr`);
      sel = `<select data-svc="${esc(String(eid).split('.')[0])}.set_value" data-eid="${esc(eid)}" title="Prisloft pr. kWh el${own ? '' : ' – gemmes i din egen hjælper'}">${vals.map((v) => `<option value="${v}"${cur !== null && Math.abs(v - cur) < 0.005 ? ' selected' : ''}>${optTxt(v)}</option>`).join('')}</select>`;
    }
    const pl = (vm && at(h, vm.status).prisloft) || {};
    const q = st(h, f.kvarterer_over_loft); const nq = q ? num(q.state) : (pl.kvarterer ?? null);
    const over = nq === null || !s0 ? '' : nq > 0 ? `<span class="amber">${fmt(nq, 0)} kvarterer over loftet</span>` : '';
    const many = nq !== null && nq >= 48 ? 'Sæt loftet op, hvis høje priser er blevet det normale – ellers er huset blokeret en stor del af døgnet. ' : '';
    const ze = vm && vm.e('price_zone'); const zs = st(h, ze); const za = (zs && zs.attributes) || {};
    const ZN = { green: 'grøn', yellow: 'gul', red: 'rød' };
    const next = zs && za.next_change ? `${ZN[za.next_zone] || za.next_zone} ${when(za.next_change)}` : '';
    const legacy = zs && !za.used_by_plan ? ' (planen følger stadig en tidsplan-entitet)' : '';
    const how = `${many}Døgnets billigste tredjedel er grøn og den dyreste rød. Kvarterer over prisloftet (inkl. tariffer og afgifter) er altid røde – ingen varme, uanset prioritet.${legacy}`;
    return { sel, over, next, how };
  }
  // Varmemodel mod jævn drift: hvad samme varme havde kostet leveret jævnt over døgnet – og jævnt med pause kl. 17–21
  function compareBox(h, src) {
    const c = at(h, src.e('plan_cost')).sammenligning; if (!c) return '';
    const m = c['måned'], u = c.uge;
    const cols = [['i går', c['i_går']], [u ? `seneste ${u.dage} døgn` : null, u], [m && u && m.dage > u.dage ? `seneste ${m.dage} døgn` : null, m]].filter((x) => x[0] && x[1]);
    if (!cols.length) return '';
    const kr = (v) => (v == null ? '–' : `${fmt(v, 0)} kr`);
    const dif = (v, b) => (v == null || !b ? '' : ` <span class="mut">(${sgn(100 * (v - b) / b, 0)} %)</span>`);
    const row = (navn, key) => `<tr><td>${navn}</td>${cols.map(([, x]) => `<td class="n">${key === 'kr' ? `<b>${kr(x.kr)}</b>` : `${kr(x[key])}${dif(x[key], x.kr)}`}</td>`).join('')}</tr>`;
    const x = cols[cols.length - 1][1];
    const el = `${fmt(x.varme_kwh, 0)} kWh varme · el målt ${fmt(x.el_kwh, 1)}, jævnt ${fmt(x['jævn_el_kwh'], 1)}, med pause ${fmt(x.pause_el_kwh, 1)} kWh el (${cols[cols.length - 1][0]}).`;
    const kontrol = x.model_kr != null && x.kr
      ? ` Varmemodels egne timer er målt, de to jævne er regnet – derfor er de justeret døgn for døgn, så samme model rammer den målte el på Varmemodels egne timer${x.faktor != null ? ` (i snit ×${fmt(x.faktor, 2)}` : ' ('}; uden justeringen giver modellen ${fmt(x.model_kr, 0)} kr mod målt ${fmt(x.kr, 0)} kr).`
      : '';
    return `<div class="b"><div class="pvh">Varmemodel mod jævn drift</div>`
      + `<div class="wrap"><table><tr><th>samme varme leveret</th>${cols.map(([n]) => `<th class="n">${esc(n)}</th>`).join('')}</tr>`
      + `${row('som Varmemodel kørte (målt)', 'kr')}${row('jævnt over døgnet', 'jævn_kr')}${row('jævnt, off kl. 17–21', 'pause_kr')}</table></div>`
      + `<div class="sm mut" style="margin-top:4px">${esc(el)}</div>`
      + how('cmpHow', 'Sådan er det regnet', `Rumvarme i timerne uden varmt vand, timens elpris inkl. tariffer og afgifter. De to jævne er regnet, som planen regner: husets egen COP-model ved timens udetemperatur og fremløb, med gulvet som varmelager (mindst varmepumpens laveste effekt).${esc(kontrol)} Jævn drift holder rummene varmere om dagen; her sammenlignes kun prisen for den samme varme.`) + '</div>';
  }
  // Isvagt: varmepumpens seneste driftscyklusser mod husets egne tidligere – bliver lamelfladen ren efter afrimningen?
  // Enkelte lave cyklusser er almindelige (tung rim en fugtig aften); det usædvanlige er, at det bliver ved.
  function iceBox(h, src) {
    const eid = src.e('ice_watch'); const s0 = st(h, eid); if (!s0) return '';
    const a = s0.attributes || {};
    const SC = { ok: ['normal', '#2e9e5b'], watch: ['følg', '#e0702a'], ice: ['is?', '#d6453d'], learning: ['lærer', '#8a9198'] };
    const [txt, col] = SC[s0.state] || [s0.state || '–', '#8a9198'];
    const chip = `<span class="pill" style="background:${col};color:#fff;border-color:${col}">${esc(txt)}</span>`;
    const p = (v) => (v == null ? '–' : `${fmt(v, 0)} %`);
    let line;
    if (s0.state === 'ice') line = `Usædvanligt lav ydelse i ${fmt(a.lav_i_timer, 0)} timer (${a['lave_i_træk']} cyklusser i træk) – se efter is eller sne på udedelens lameller.`;
    else if (s0.state === 'watch') line = `${a['lave_i_træk']} cyklusser i træk med lav ydelse siden ${when(a.siden)} – følger, om afrimningen får fladen ren.`;
    else if (s0.state === 'learning') line = `Lærer varmepumpens normale ydelse at kende (${a.sammenlignet_med_cyklusser ?? 0} af 20 cyklusser).`;
    else if (s0.state === 'ok') line = `Fladen bliver ren efter afrimning: ${p(a.ren_pct)} af modellens ydelse i den seneste cyklus.`;
    else line = 'Ingen måling endnu.';
    const df = a.afrimninger_24t ? `Afrimninger det seneste døgn: ${a.afrimninger_24t}${a.afrimning_hver_min ? `, ca. hver ${a.afrimning_hver_min}. min.` : ''}${a.afrimning_varer_min ? `, ${fmt(a.afrimning_varer_min, 1)} min. ad gangen` : ''}.` : 'Ingen afrimninger det seneste døgn.';
    const ref = a.ren_normal_pct != null ? ` Normalt ${p(a.ren_normal_pct)} lige efter en afrimning; lavt er under ${p(a.ren_lav_pct)} (ringere end ni ud af ti af husets egne tidligere cyklusser).` : '';
    // Rimens pris: hvad afrimningerne tager fra gulvvandet (varmemåleren tæller ikke baglæns) – og planens faktor pr. ude
    let rim = '';
    if (a.afrimning_tager_kwh_varme != null) {
      const rf = (a.rim_faktor || []).map((x) => `${fmt(x.ude, 0).replace('-', '−')} °C: ${sgn(x.pct - 100, 0)} %`).join(' · ');
      rim = `<div style="margin-top:4px"><b>Rimens pris:</b> hver afrimning tager ca. ${fmt(a.afrimning_tager_kwh_varme, 2)} kWh varme fra gulvvandet`
        + `${a.rim_24t_kwh_varme != null ? ` – det seneste døgn ${fmt(a.rim_24t_kwh_varme, 1)} kWh varme (${a['rim_24t_afrimninger_målt']} afrimninger)` : ''}. `
        + (a['rim_i_målt_varme']
          ? '<span class="mut">Rørfølerne måler også, mens varmepumpen afrimer, så det er allerede trukket fra i den varme, planen regner med.</span>'
          : `<span class="mut">Varmemåleren tæller ikke baglæns, så det ses ikke i COP.${rf ? ` Planen regner med det: varmen, huset får, i forhold til gennemsnittet – ${esc(rf)}.` : ' Planen regner med det, når afrimninger pr. kWh varme er lært for udetemperaturen.'}</span>`)
        + '</div>';
    }
    // Faldet i ydelse frem mod afrimningen: rå COP de første 15 min. → de sidste 10 min., rolige mod hårde cyklusser
    const fd = a.ydelse_mod_afrimning;
    if (fd && fd.rolig && fd['hård']) {
      const g = (x, navn) => `${navn} (${fmt(x.kw, 1)} kW, ${x.min} min. pr. cyklus): COP ${fmt(x.cop_ren, 1)} → ${fmt(x.cop_slut, 1)} (−${fmt(x.fald_pct, 0)} %)`;
      rim += `<div style="margin-top:4px"><b>Ydelsen falder frem mod afrimningen:</b> ${esc(g(fd.rolig, 'rolig drift'))} · ${esc(g(fd['hård'], 'hård drift'))}. `
        + `<span class="mut">De første 15 min. efter en afrimning mod de sidste 10 min. før den næste, i rimvejr. Hård drift begynder lavere og når bunden hurtigere – derfor holder økonomi varmepumpen i dens rolige område.</span></div>`;
    }
    const tr = (a.cyklusser || []).slice(-6).reverse().map((c) => `<tr><td>${esc(when(c.start).replace('kl. ', ''))}</td><td class="n">${c.min} min.</td><td class="n">${fmt(c.ude, 1)} °C</td><td class="n">${fmt(c.kw, 1)} kW</td>`
      + `<td class="n">${c.lav ? `<b style="color:${RE}">${p(c.ren_pct)}</b>` : p(c.ren_pct)}</td><td class="n">${p(c.slut_pct)}</td></tr>`).join('');
    const tbl = tr ? `<div class="wrap" style="margin-top:4px"><table><tr><th>start</th><th class="n">længde</th><th class="n">ude</th><th class="n">varme</th><th class="n">ren flade</th><th class="n">sidst</th></tr>${tr}</table></div>`
      + '<div class="sm mut" style="margin-top:4px">En cyklus går fra en afrimning eller start til den næste. »Ren flade« er ydelsen de første 15 minutter i procent af husets egen COP-model, »sidst« de sidste 10 minutter, når rimen har sat sig. Tre lave i træk vises som »følg«; bliver det ved i seks timer, kommer der én besked.</div>' : '';
    const hold = a['fremløb_holdes'] ? '<div class="sm amber" style="margin-top:4px">Fremløbet hæves ikke over loftet, før fladen bliver ren igen.</div>' : '';
    const det = ref || rim || tbl ? how('iceCy', 'Rim, afrimning og seneste cyklusser', `${ref ? `<div class="mut">${esc(ref.trim())}</div>` : ''}${rim}${tbl}`, 'sm') : '';
    return `<div class="b"><div class="pvh">Isvagt ${chip}</div><div style="margin:4px 0 6px;font-size:14px">${esc(line)}</div><div class="sm mut">${esc(df)}</div>${hold}${det}</div>`;
  }
  // Varmt vand: Varmemodels anbefaling ud fra tankens lærte model, priserne og blokeringerne – ved siden af det,
  // varmepumpen faktisk står på. Varmemodel skriver kun, når »Varmemodel styrer« er on; de tre temperaturer er brugerens.
  function hotWaterBox(h, vm, src, open) {
    const eid = src.e('hot_water'); const s0 = st(h, eid); if (!s0) return '';
    const a = s0.attributes || {};
    const SC = { off: ['off', '#8a9198'], normal: [`varm til ${fmt(a['mål'], 0)} °C`, '#e0702a'], high: [`højt: ${fmt(a['mål'], 0)} °C`, '#d6453d'] };
    const [txt, col] = SC[s0.state] || ['–', '#8a9198'];
    const chip = `<span class="pill" style="background:${col};color:#fff;border-color:${col}">${esc(txt)}</span>`;
    const nr = a['næste_opvarmning']; const low = a.laveste;
    let line = a.tank == null ? 'Tankføleren svarer ikke.' : `Tanken er ${fmt(a.tank, 1)} °C. `;
    if (a.tank != null) {
      line += nr ? `Næste opvarmning ${when(nr.kl)} til ${fmt(nr['mål'], 0)} °C (ca. ${nr.min} min., ${fmt(nr.kwh_el, 1)} kWh el, ${fmt(nr.kr, 1)} kr).` : 'Ingen opvarmning i planen.';
      if (a.bad_nu) line += ' »Bad nu« er slået til.';
      // Varmepumpen er stoppet ved sin egen grænse, men tanken stiger stadig mod målet (fx en elpatron): kører færdig (0.44.3)
      if (a['kører_færdig']) line += ` Varmepumpen er stoppet, men tanken stiger stadig mod ${fmt(a.varmepumpens_mål, 0)} °C – opvarmningen kører færdig.`;
      // Elpatronen (0.47.0): on/off og dens el i dag – den kan varme alene, når varmepumpen ikke går i gang
      const ep = a.elpatron;
      if (ep) line += ` Elpatron: ${ep.tilstand}${ep.tilstand === 'on' ? ` (${fmt(ep.kw, 1)} kW)` : ''}, ${fmt(ep.kwh_el_i_dag, 1)} kWh el i dag${ep['målt'] ? '' : ' (regnet af effekten)'}.`;
    }
    const under = a.timer_under_mindst ? `<span class="amber">Under »mindst« (${fmt(a.mindst, 0)} °C) fra ${when(a.under_fra)} i ${a.timer_under_mindst} t af brugstiden – der kan ikke varmes i blokerede timer.</span> ` : '';
    // Vagten: varmt vand er slået til, men varmepumpen varmer ikke (0.45.0)
    const stall = a.varmer_ikke ? `<div class="amber" style="margin:0 0 6px">Varmt vand har været slået til siden ${esc(when(a.varmer_ikke.siden))}, men varmepumpen varmer ikke: tanken er ${fmt(a.varmer_ikke.tank, 1)} °C, og målet er ${fmt(a.varmer_ikke['mål'], 0)} °C. Dens egen startgrænse ligger formentlig lavere.</div>` : '';
    const lo = low ? `Laveste i brugstiden: ${fmt(low.tank, 1)} °C ${when(low.kl)}. ` : '';
    const AN = { off: 'off', normal: 'on', high: 'on (højt)' };
    // Varmepumpens tilstand nævnes kun, når den afviger fra planen (det almindelige er, at den følger den)
    const act = a.varmepumpen_nu && !a.enig ? `Varmepumpen: ${AN[a.varmepumpen_nu] || a.varmepumpen_nu}${a.varmepumpens_mål != null && a.varmepumpen_nu !== 'off' ? ` (mål ${fmt(a.varmepumpens_mål, 0)} °C)` : ''} – ${a.opvarmning_i_gang ? 'en opvarmning kører færdig' : 'planen er en anden'}. ` : '';
    // Brugstiden: sat af brugeren (fra–til) eller lært af tankens fald; uden for den må tanken gerne være kold
    const spans = (hrs) => { const o = []; for (const x of hrs) { const l = o[o.length - 1]; if (l && l[1] === x) l[1] = x + 1; else o.push([x, x + 1]); } if (o.length > 1 && o[0][0] === 0 && o[o.length - 1][1] === 24) { o[0][0] = o.pop()[0]; } return o.map(([x, y]) => `${hh(x)}–${hh(y % 24)}`).join(', '); };
    const useTxt = Array.isArray(a.brugstid) ? (a.brugstid.length === 24 ? 'Varmt vand bruges hele døgnet' : a.brugstid.length ? `Varmt vand bruges kl. ${spans(a.brugstid)} (${a.brugstid_sat ? 'sat' : 'lært af tankens fald'})` : 'Intet forbrug lært') : 'Brugstiden er ikke lært endnu – planen regner med hele døgnet';
    const pe = vm && vm.e('dhw_priority'); const ps = st(h, pe);
    const sel = ps ? `<select data-svc="select.select_option" data-eid="${esc(pe)}">${((ps.attributes || {}).options || []).map((x) => `<option value="${esc(x)}"${x === ps.state ? ' selected' : ''}>${esc(OPT_NAMES[x] || x)}</option>`).join('')}</select>` : '';
    const ce = src.e('dhw_control'); const cs = st(h, ce);
    const tog = cs ? `<button class="tg2${cs.state === 'on' ? ' on' : ''}" data-act="${esc(ce)}">Varmemodel styrer: ${cs.state === 'on' ? 'on' : 'off'}</button>` : '';
    const lw = a.seneste_skrivning;
    const wr = a.styrer ? (lw ? `Senest skrevet ${whenM(lw.kl)}: ${(lw.skrev || []).join(', ')}${lw.via === 'fallback' ? ' (via reserven)' : ''}. ` : 'Intet skrevet endnu. ') : '';
    const runs = (a.plan || []).filter((x) => x.varmer).slice(0, 8).map((x) => `<tr><td>${esc(when(x.t).replace('kl. ', ''))}</td><td class="n">${fmt(x['mål'], 0)} °C</td><td class="n">${x.min} min.</td><td class="n">${fmt(x.kwh_el, 1)} kWh el</td><td class="n">${fmt(x.kr, 1)} kr</td><td class="n">${fmt(x.slut, 1)} °C</td></tr>`).join('');
    const m = a.tank_model || {};
    const top = (m.forbrug_pr_time || []).map((v, i) => [i, v]).filter((x) => x[1] >= 0.3).sort((x, y) => y[1] - x[1]).slice(0, 4).map(([i, v]) => `kl. ${hh(i)} (${fmt(v, 1)} °C)`).join(', ');
    const learned = m['lært_af_timer'] || m['lært_af_opvarmninger']
      ? `Lært af ${m['lært_af_timer']} timer og ${m['lært_af_opvarmninger']} opvarmninger: taber ${fmt(m.tab_pct_pr_time, 1)} % af overtemperaturen pr. time${m.tab_uden_vandforbrug ? ` (${m.tab_uden_vandforbrug} perioder uden vandforbrug)` : ''}, varmes ${fmt(m.opvarmning_grader_pr_min, 2)} °C pr. minut for ${fmt(m.kwh_el_pr_grad, 2)} kWh el pr. grad${m.el_pct_pr_grad_ude ? ` (${m.el_pct_pr_grad_ude > 0 ? '+' : '−'}${fmt(Math.abs(m.el_pct_pr_grad_ude), 1)} % pr. °C ude – planen regner med vejrudsigten)` : ''}, og varmepumpen går i gang ${fmt(m['startgrænse'], 1)} °C under målet.${top ? ` Størst forbrug ${top}.` : ''}`
      : 'Tanken er ikke lært endnu – planen regner med standardtal, til der er nogle døgns målinger.';
    // Tankens tre temperaturer som synlige dropdowns (hele grader inden for entitetens grænser) – ikke gemt i fold-ud
    const tSel = ['dhw_min', 'dhw_normal', 'dhw_high'].map((k) => {
      const e = vm && vm.e(k); const x = st(h, e); if (!x) return '';
      const xa = x.attributes || {}; const cur = num(x.state);
      const lo = Math.ceil(num(xa.min) ?? 25), hi = Math.floor(num(xa.max) ?? 65);
      const opts = [...new Set([...Array.from({ length: hi - lo + 1 }, (_, n) => lo + n), cur].filter((v) => v !== null))].sort((p, q) => p - q);
      return `<select data-svc="number.set_value" data-eid="${esc(e)}">${opts.map((v) => `<option value="${v}"${v === cur ? ' selected' : ''}>${fmt(v, v % 1 ? 1 : 0)} °C</option>`).join('')}</select>`;
    });
    const tRow = tSel[0] && tSel[1] && tSel[2]
      ? `<div class="sr" style="margin:2px 0 6px"><span>Tanken: mindst ${tSel[0]} · normalt ${tSel[1]} · højt ${tSel[2]}</span><span class="mut sm">højt: altid ved »bad nu«; før lange blokeringer kun på balance og komfort</span></div>` : '';
    const ctl = '';
    // Brugstiden som to dropdowns (hele timer) – synlige i boksen, ikke i fold-ud: fra og til; ens = lær den af forbruget
    const useSel = ['dhw_use_start', 'dhw_use_end'].map((k) => {
      const e = vm && vm.e(k); const x = st(h, e); if (!x) return '';
      return hourSel(e, x.state);
    });
    const useRow = useSel[0] && useSel[1]
      ? `<div class="sr" style="margin:2px 0 6px"><span>Varmt vand bruges fra ${useSel[0]} til ${useSel[1]}</span>${a.brugstid_sat ? '' : '<span class="mut sm">ens = lært af tankens fald</span>'}</div>` : '';
    const det = `<details id="vvPlan"${open ? ' open' : ''}><summary class="sm">Plan, tank og indstillinger</summary>`
      + (runs ? `<div class="wrap"><table><tr><th>opvarmning</th><th class="n">mål</th><th class="n">varer</th><th class="n">el</th><th class="n">pris</th><th class="n">tank efter timen</th></tr>${runs}</table></div>` : '')
      + `<div class="sm mut" style="margin:4px 0">${esc(wr)}${esc(learned)}</div>${ctl ? `<div class="sg">${ctl}</div>` : ''}`
      + '<div class="sm mut" style="margin-top:4px">Planen lægger opvarmningerne i de billigste frie timer, så tanken er mindst »mindst«, når en time i brugstiden begynder – og fylder op tæt på en lang blokering. Uden for brugstiden varmes der ikke (kun med »bad nu«) – undtagen i timen lige før brugstiden, så tanken er klar, når den begynder. Økonomi varmer kun til »normalt«; balance må også bruge »højt«; komfort holder desuden tanken tæt på »normalt« i brugstiden og aldrig under »mindst«. Varmeplanen regner med opvarmningerne: i de timer rummer den mindre rumvarme.</div></details>';
    return `<div class="b"><div class="pvh">Varmt vand ${chip}${sel ? ` <span class="mut sm">prioritet</span> ${sel}` : ''} ${tog}</div><div style="margin:4px 0 6px;font-size:14px">${esc(line)}</div>${stall}${tRow}${useRow}`
      + `<div class="sm">${under}<span class="mut">${esc(`${a.brugstid_sat ? '' : `${useTxt}. `}${lo}${act}`)}${a.styrer ? '' : 'Varmemodel skriver ikke til varmepumpen, før styringen slås til.'}</span></div>${det}</div>`;
  }
  function settingsPanel(h, src, title = 'Indstillinger') {
    let o = '';
    for (const [g, keys] of SET_GROUPS) {
      const rows = keys.map((k) => {
        const eid = src.e(k); const s0 = st(h, eid); if (!s0) return '';
        const a = s0.attributes || {}; const dom = eid.split('.')[0]; const name = SET_NAMES[k] || String(a.friendly_name || k).replace(src.name, '').trim();
        let ctl = '';
        // (et setpunkt vises som temperatur; værdien, der gemmes, er uændret)
        const on = (x) => ((k === 'air_sp_top' || k === 'air_sp_low' || k === 'air_ref_max' || k === 'air_economy') && num(x) !== null ? `${fmt(num(x), 1)} °C`
          : k === 'air_economy' && x === 'house' ? 'som huset' : (OPT_NAMES[x] || x));
        if (k === 'air_rooms') {
          // (0.78.0) flervalg: et hak pr. rum – valget gemmes som den tilsvarende kombination i valg-entiteten
          const all = String((a.options || [])[0] || '').split(' + ').filter((x) => x && x !== 'none');
          const cur = s0.state === 'none' ? [] : String(s0.state).split(' + ');
          const sum = !cur.length ? 'ingen rum – varmer ikke' : cur.length === all.length ? 'alle rum' : cur.join(', ');
          ctl = `<details id="vmRooms-${esc(src.id)}" class="ms"><summary>${esc(sum)}</summary>${all.map((n) => `<label><input type="checkbox" data-multi="${esc(eid)}" value="${esc(n)}"${cur.includes(n) ? ' checked' : ''}>${esc(n)}</label>`).join('')}</details>`;
          return `<div class="sr"><span title="De rum, varmepumpen skal holde på deres gulv med det, den har: sin egen varme og ventilationen. Et rum, der er valgt fra, vises og læres som før, og ventilationen betjener det stadig – men det får ikke varmepumpen til at varme.">${esc(name)}</span><span>${ctl}</span></div>`;
        }
        if (dom === 'select') ctl = `<select data-svc="select.select_option" data-eid="${esc(eid)}">${(a.options || []).map((x) => `<option value="${esc(x)}"${x === s0.state ? ' selected' : ''}>${esc(on(x))}</option>`).join('')}</select>`;
        else if (dom === 'number') ctl = `<input type="number" data-svc="number.set_value" data-eid="${esc(eid)}" value="${esc(s0.state)}" min="${a.min}" max="${a.max}" step="${a.step}"><span class="mut sm"> ${esc(a.unit_of_measurement || '')}</span>`;
        else if (dom === 'time') ctl = hourSel(eid, s0.state);
        else if (dom === 'switch') ctl = `<button class="tg2${s0.state === 'on' ? ' on' : ''}" data-act="${esc(eid)}">${s0.state === 'on' ? 'on' : 'off'}</button>`;
        return `<div class="sr"><span>${esc(name)}</span><span>${ctl}</span></div>`;
      }).join('');
      if (rows) o += `<div class="sg"><div class="sgh">${esc(g)}</div>${rows}</div>`;
    }
    return o ? `<div class="b"><div class="pvh">${esc(title)}<span class="mut sm"> · gemmes i Varmemodel</span></div>${o}</div>` : '';
  }

  // Én etage som heatmap (cm-koordinater). o.unit: varmepumpens tilstand nu ('heat' | 'idle' | 'defrost' | 'off'),
  // så luftpilene strømmer, når den varmer. o.detail: gulv (klik = gulv-hjælperen) og forudsigelse i hvert rum.
  function floorSvg(h, vm, f, k, o = {}) {
    const W = f.width || 700, H = f.height || 500;
    // Samme glidende farveskala som rumkortene, dæmpet fyld, så tekst i temaets farve kan læses (lyst og mørkt tema)
    const op = f.image ? (f.room_opacity ?? 0.6) : 0.45;
    let g = f.image ? `<image href="${esc(f.image)}" x="0" y="0" width="${W}" height="${H}" preserveAspectRatio="none" opacity="${f.image_opacity ?? 1}"/>` : '';
    const labels = [];
    for (const rr of f.rooms || []) {
      const p = pts(rr); if (!p.length) continue;
      const poly = p.map((q) => q.join(',')).join(' ');
      const r = vm.rooms.find((x) => x.name === (rr.room || rr.name));
      if (!r) { g += `<polygon points="${poly}" fill="none" stroke="var(--divider-color,#888)" stroke-width="3" stroke-dasharray="10 8"/>`; const [cx, cy] = mid(p); labels.push(`<text x="${cx}" y="${cy}" class="pn" text-anchor="middle">${esc(rr.label || rr.name || '')}</text>`); continue; }
      const d = room(h, vm, r); const a = d.a;
      const t = k === 0 ? d.t : (d.fc && d.fc.length >= k ? d.fc[k - 1] : null);
      const col = HCOL(t, num(a.gulv), num(a.loft));
      g += `<polygon points="${poly}" fill="${col}" fill-opacity="${op}" stroke="${col}" stroke-width="4" data-e="${esc(d.tE || r.model)}"/>`;
      if (rr.sensor) g += `<circle cx="${rr.sensor[0]}" cy="${rr.sensor[1]}" r="10" fill="#d9534f" stroke="#fff" stroke-width="3"><title>føler</title></circle>`;
      if (rr.room) continue;  // del af et andet rum: kun farven
      const [cx, cy] = rr.label_at || mid(p);
      const est = k === 0 && d.est;
      let l = `<text x="${cx}" y="${cy - 8}" class="pn" text-anchor="middle" data-e="${esc(d.tE || r.model)}">${esc(rr.label || r.name)}</text>`
        + `<text x="${cx}" y="${cy + 30}" class="pt" text-anchor="middle" data-e="${esc(d.tE || r.model)}">${t === null ? '–' : `${est ? '≈' : ''}${fmt(t)} °C`}</text>`;
      if (o.detail && !rr.compact) {
        const gE = a.min_entitet || r.model; const gv = a.min_entitet ? sv(h, a.min_entitet) : num(a.gulv);
        if (a.i_plan !== false && gv !== null) l += `<text x="${cx}" y="${cy + 62}" class="ps gl" text-anchor="middle" data-e="${esc(gE)}">gulv ${fmt(gv)} ✎</text>`;
        if (d.fc && d.fc.length > 5) l += `<text x="${cx}" y="${cy + 92}" class="ps" text-anchor="middle">3 t ${fmt(d.fc[2])} · 6 t ${fmt(d.fc[5])}</text>`;
      } else {
        const lim = [num(a.gulv) !== null ? `gulv ${fmt(a.gulv)}` : '', num(a.loft) !== null ? `loft ${fmt(a.loft)}` : ''].filter(Boolean).join(' · ');
        if (lim && !rr.compact) l += `<text x="${cx}" y="${cy + 58}" class="ps" text-anchor="middle">${lim}</text>`;
      }
      labels.push(l);
    }
    for (const dd of f.doors || []) g += `<line x1="${dd[0]}" y1="${dd[1]}" x2="${dd[2]}" y2="${dd[3]}" stroke="#fff" stroke-width="9"/>`;
    const UC = { heat: OR, defrost: BL, idle: '#8a9198', off: '#8a9198' };
    for (const u of f.units || []) {
      const w = u.w || 90, hh2 = u.h || 26;
      const live = o.unit && u.entity && o.unitEntity === u.entity ? o.unit : null;
      // En anden enhed med egen entitet (fx en ventilator): kører den, er den grøn med bevægelse i pilene
      const oth = u.entity && !live && o.unitEntity !== u.entity ? st(h, u.entity) : null;
      const othOn = oth ? !['off', 'unavailable', 'unknown', '0'].includes(String(oth.state).toLowerCase()) && (u.speed ? sv(h, u.speed) !== 0 : true) : null;
      const fill = live ? UC[live] || '#5b9bd5' : oth ? (othOn ? GR : '#8a9198') : '#5b9bd5';
      g += `<rect x="${u.x - w / 2}" y="${u.y - hh2 / 2}" width="${w}" height="${hh2}" rx="4" fill="${fill}" stroke="#2c6aa0" stroke-width="2"${u.entity ? ` data-e="${esc(u.entity)}"` : ''}/>`
        + `<text x="${u.x}" y="${u.y + 6}" class="pu" text-anchor="middle"${u.entity ? ` data-e="${esc(u.entity)}"` : ''}>${esc(u.name || '')}${othOn && u.speed && sv(h, u.speed) !== null ? ' ' + fmt(sv(h, u.speed), 0) : ''}</text>`;
      const sc = live === 'heat' ? OR : live === 'defrost' ? BL : live ? '#9aa0a6' : oth ? (othOn ? GR : '#9aa0a6') : '#2c6aa0';
      for (const path of u.paths || (u.to ? [u.to] : [])) {
        if (path.length) g += `<polyline points="${[[u.x, u.y], ...path].map((q) => q.join(',')).join(' ')}" fill="none" stroke="${sc}" stroke-width="5" stroke-dasharray="14,8" class="${live === 'heat' || othOn ? 'flow' : ''}" marker-end="url(#vmpil)"/>`;
      }
    }
    return `<svg viewBox="-10 -10 ${W + 20} ${H + 20}" class="psvg">`
      + '<defs><marker id="vmpil" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="context-stroke"/></marker></defs>'
      + `${g}${labels.join('')}</svg>`;
  }
  const PCSS = `.pl{display:flex;flex-wrap:wrap;gap:14px}.pf{flex:1 1 320px;min-width:280px}.psvg{width:100%;height:auto;display:block}
        .pn{font-size:30px;fill:var(--primary-text-color)}.pt{font-size:40px;font-weight:700;fill:var(--primary-text-color)}.ps{font-size:22px;fill:var(--secondary-text-color)}.pu{font-size:18px;fill:#fff}
        .bleg{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.grad{width:120px;height:10px;border-radius:5px;background:linear-gradient(90deg,hsl(212 62% 52%),hsl(150 62% 52%),hsl(140 62% 52%),hsl(42 62% 52%),hsl(4 62% 52%))}
        .gl{fill:#1c5fa8;cursor:pointer;text-decoration:underline dotted}.psvg [data-e]{cursor:pointer}
        .flow{animation:vmflow 1.1s linear infinite}@keyframes vmflow{to{stroke-dashoffset:-44}}
        .pill{display:inline-block;padding:2px 10px;border-radius:12px;border:1px solid var(--divider-color,#ccc);cursor:pointer;margin-right:4px}
        .pill.on{background:var(--primary-color,#03a9f4);color:#fff;border-color:transparent}
        .sw{display:inline-block;width:12px;height:12px;border-radius:3px;margin:0 4px 0 10px;vertical-align:-1px}`;

  class PlanCard extends Base {
    static getStubConfig() { return { floors: [{ name: 'Stueplan', width: 700, height: 500, rooms: [{ name: 'Stue', rect: [0, 0, 400, 300] }] }] }; }
    _setK(k) { this._k = +k || 0; this._persist(); this._draw(true); }
    body(h, vm) {
      const c = this._c; const k = this._k || 0; const hrs = c.hours || [0, 3, 6, 12];
      let o = `<div class="sm" style="margin:2px 0 8px">${hrs.map((x) => `<span class="pill${x === k ? ' on' : ''}" data-k="${x}">${x === 0 ? 'nu' : `om ${x} t`}</span>`).join(' ')}</div>`;
      const tval = (r) => { const d = room(h, vm, r); return { d, t: k === 0 ? d.t : (d.fc && d.fc.length >= k ? d.fc[k - 1] : null) }; };
      if (!(c.floors || []).length) {
        // Ingen plantegning: rummene som felter pr. varmekilde – virker i ethvert hus uden opsætning
        for (const src of vm.sources.filter((x) => !c.source || x.name === c.source)) {
          o += `<div class="h2">${esc(src.name)}</div><div class="tg">` + src.rooms.map((r) => {
            const { d, t } = tval(r); const a = d.a;
            const lim = [num(a.gulv) !== null ? `gulv ${fmt(a.gulv)}` : '', num(a.loft) !== null ? `loft ${fmt(a.loft)}` : ''].filter(Boolean).join(' · ');
            return `<div class="tile" style="background:${TCOL(t, num(a.gulv), num(a.loft))}" data-e="${esc(d.tE || r.model)}"><div>${esc(r.name)}</div>`
              + `<div class="tv">${t === null ? '–' : `${k === 0 && d.est ? '≈' : ''}${fmt(t)} °C`}</div><div class="tsm">${lim}</div></div>`;
          }).join('') + '</div>';
        }
      }
      o += '<div class="pl">';
      for (const f of c.floors || []) o += `<div class="pf"><div class="h2">${esc(f.name || '')}</div>${floorSvg(h, vm, f, k)}</div>`;
      o += '</div>';
      o += `<div class="sm mut bleg" style="margin-top:6px"><span class="grad"></span><span>under gulvet</span><span>godt</span><span>loftet</span>${k ? ' · forudsigelse' : ''} · rød prik = føler</div>`;
      // Valgfri varmekilde: planen time for time og den anbefalede styring (anlæg pr. varmepumpe)
      const s = c.source ? vm.sources.find((x) => x.name === c.source) : null;
      if (s && s.plan) {
        const pa = at(h, s.plan); const ca = at(h, s.e('command')); const cst = (st(h, s.e('command')) || {}).state;
        const pl = (pa.plan || []).slice(0, 24); const mx = Math.max(0.1, ...pl.map((x) => x.heat_kw || 0));
        o += `<div class="h2">${esc(s.name)}: plan</div><div class="tl">${pl.map((x) => `<div class="tc${x.blocked ? ' rd' : ''}"${x.est ? ' style="opacity:.55"' : ''} title="${esc(`${when(x.t)}: ${fmt(x.heat_kw, 2)} ${s.kind === 'hydronic' ? 'kW varme' : 'kW el'} · ${x.est ? '≈ ' : ''}${fmt(x.price, 2)} kr${x.est ? ' (anslået: samme time i dag)' : ''}${x.ude_faktor != null && Math.abs(x.ude_faktor - 1) >= 0.02 ? ` · ude ${fmt(x.t_out, 0)} °C: varme pr. kWh el ×${fmt(x.ude_faktor, 2)}` : ''}${x.blocked ? ' · blokeret' : ''}${x.hold ? ' · holder rummene i rød' : ''}${x.free ? ' · kun timens frie del (resten er rød)' : ''}${x.preload ? ` · opvarmning før rød` : ''}`)}"><div class="tb" style="height:${Math.round(100 * (x.heat_kw || 0) / mx)}%${x.preload ? `;background:repeating-linear-gradient(135deg,${PU} 0 4px,${OR} 4px 8px)` : ''}"></div><div class="tt">${hh(new Date(x.t).getHours())}</div></div>`).join('')}</div>`;
        o += `<div class="sm" style="margin-top:4px"><span class="v" data-e="${esc(s.e('command'))}">Anbefalet: ${cst === 'heat' ? 'on' : cst === 'off' ? 'off' : '–'}${ca.setpoint != null ? ` · setpunkt ${fmt(ca.setpoint)} °C` : ''}</span> · ${esc(ca.reason || '')}<br>${preText(h, s) ? `<b>${esc(preText(h, s))}</b><br>` : ''}${esc(reasonParts(pa.reason)[0] || '')}</div>${whyMore(`plWhy-${s.id}`, pa.reason)}`;
      }
      return o;
    }
    get css() {
      return PCSS + `
        .tg{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-bottom:8px}
        .tile{border-radius:10px;padding:8px 10px;cursor:pointer;color:#111}.tv{font-size:20px;font-weight:700}.tsm{font-size:11px;color:#333}
        .tl{display:flex;gap:2px;height:52px;align-items:flex-end}.tc{flex:1;position:relative;height:100%;background:var(--secondary-background-color,#f4f4f4);border-radius:3px;display:flex;flex-direction:column;justify-content:flex-end}
        .tc.rd{box-shadow:inset 0 0 0 2px #d6453d}.tb{background:#5b9bd5;border-radius:3px 3px 0 0}.tt{font-size:9px;text-align:center;color:var(--secondary-text-color,#666)}`;
    }
  }

  // ------------------------------------------------------------------ rum
  class RumCard extends Base {
    static getStubConfig() { return {}; }
    body(h, vm) {
      const c = this._c; const compact = !!c.compact;
      const groups = c.groups
        ? c.groups.map((g) => ({ name: g.name, rooms: (g.rooms || []).map((n) => vm.rooms.find((r) => r.name === n)).filter(Boolean) }))
        : vm.sources.map((s) => ({ name: s.name + (s.kind === 'hydronic' ? ' · vandbåren' : ' · luft-luft'), rooms: s.rooms }));
      let o = '';
      for (const g of groups) {
        const ds = g.rooms.map((r) => room(h, vm, r));
        const checked = ds.filter((d) => d.chk); const hit = checked.filter((d) => d.status === 'ramt').length;
        // Enheden for virkningen: vandbåren kWh varme, luft-luft kWh el – kun begge, når gruppen blander kilderne
        const kinds = new Set(g.rooms.map((r) => r.src.kind));
        const perU = kinds.size > 1 ? '°C pr. kWh varme (luft-luft: kWh el)' : kinds.has('hydronic') ? '°C pr. kWh varme' : '°C pr. kWh el';
        o += `<div class="h2">${esc(g.name)}${checked.length ? ` <span class="mut sm" style="text-transform:none;letter-spacing:0">· forudsigelsen ramt i ${hit} af ${checked.length}</span>` : ''}</div><div class="wrap"><table>`;
        o += '<tr><th>Rum</th><th class="n">Nu</th><th class="n">Ventet nu</th><th>Holdt?</th><th class="n">Om 3 t</th><th class="n">Om 6 t</th>'
          + (compact ? '' : `<th class="n">Laveste ventet</th><th class="n">Afkøling °C/t ved 20 K</th><th class="n">Tidskonstant</th><th class="n">${perU}</th><th class="n">Varme pr. døgn</th><th class="n">Præcision 6 t</th><th>Telestat</th>`) + '</tr>';
        for (const d of ds) {
          const a = d.a; const per = a.varmekilder_grader_pr_kwh || {};
          o += `<tr><td><span class="v" data-e="${esc(d.r.model)}">${esc(d.r.name)}</span>${d.chk && d.chk.flag ? `<span class="flag" data-e="${esc(d.r.model)}" title="afviger mere end dobbelt så meget som normalt">!</span>` : ''}</td>`
            + `<td class="n">${d.est ? `<span class="v amber" data-e="${esc(d.tE)}" title="${esc(estTip(d))}">${tTxt(d)}</span>` : M(h, d.tE, 1, '°C', d.cls)}</td>`
            + `<td class="n">${d.chk ? `<span title="${esc(String(d.chk.grundlag || '').startsWith('målt') ? `regnet med ${d.chk.grundlag === 'målt el' ? 'den målte el' : 'den målte varme'} · planen ventede ${fmt(d.chk.ventet_med_plan)} °C` : 'regnet med planens varme')}">${fmt(d.chk.ventet)}</span>` : '–'}</td><td class="${d.cls}">${statusTxt(d)}</td>`
            + `<td class="n">${fmt(d.f3)}</td><td class="n">${fmt(d.f6)}</td>`;
          if (!compact) {
            o += `<td class="n">${d.low === null ? '–' : `${fmt(d.low)} <span class="mut sm">${when(d.lowT)}</span>`}</td>`
              + `<td class="n">${V(h, d.r.model, 3)}</td>`
              + `<td class="n">${a.tidskonstant_timer != null ? TK(h, d.r.model, a.tidskonstant_timer) : '–'}</td>`
              + `<td class="n">${Object.entries(per).map(([k, v], _i, all) => `${A(h, d.r.model, v, 3)}${all.length > 1 ? ` <span class="mut sm">${esc(k)}</span>` : ''}${((a.varmekilder_detaljer || {})[k] || {}).run != null ? `<br><span class="mut sm" title="Blæseren flytter varm luft, også på lave trin – ud over virkningen pr. kWh el">${sgn(a.varmekilder_detaljer[k].run, 2)} °C/t når den kører</span>` : ''}`).join('<br>') || '–'}</td>`
              + `<td class="n">${d.r.heat ? `${V(h, d.r.heat, 1, 'kWh varme')} <span class="mut sm">${fmt(at(h, d.r.heat).andel_af_gulvvarmen_pct, 0)} %</span>` : '–'}</td>`
              + `<td class="n">${P6(a) != null ? `<span title="${a['præcision_6_timer_afprøvet'] != null ? `afprøvet på ${a['afprøvede_vinduer']} gange 6 timer · skævhed ${sgn(a['skævhed_6_timer_afprøvet'], 2)} °C · fittet ±${fmt(a['præcision_6_timer'], 2)}` : 'fra fittet'}${offTip(a)}">±${A(h, d.r.model, P6(a), 2, '°C')}</span>${offWarn(a)}` : '–'}</td>`
              + `<td>${d.valve === 'altid åben' ? 'altid åben' : d.valve ? `<span class="v ${d.vs === 'on' ? 'orange' : ''}" data-e="${esc(d.valve)}">${d.vs === 'on' ? 'åben' : d.vs === 'off' ? 'lukket' : '–'}</span>` : '–'}</td>`;
          }
          o += '</tr>';
        }
        o += '</table></div>';
      }
      return o + (this._c.legend === false ? "" : LEG);  // legend: false skjuler tegnforklaringen (fx på alle undtagen det nederste kort)
    }
  }

  // ------------------------------------------------------------------ varmekilder
  function copBars(days, e) {
    const ds = [...days].reverse(); if (!ds.length) return '';
    const W = 640, Hh = 150, n = ds.length, bw = (W - 40) / n;
    const mx = Math.max(4, ...ds.map((d) => Math.max(d.cop || 0, d.stabil || 0)));
    const y = (v) => Hh - 22 - ((Hh - 40) * v) / mx;
    let g = '';
    ds.forEach((d, i) => {
      const x = 30 + i * bw;
      if (d.cop != null) g += `<rect x="${x + 3}" y="${y(d.cop)}" width="${bw - 6}" height="${Hh - 22 - y(d.cop)}" rx="2" fill="${GR}"><title>${esc(d.dato)}: COP ${fmt(d.cop, 2)} · forventet ${fmt(d.stabil, 2)} · ude ${fmt(d.ude)} °C</title></rect>`;
      if (d.stabil != null) g += `<line x1="${x + 2}" x2="${x + bw - 2}" y1="${y(d.stabil)}" y2="${y(d.stabil)}" stroke="${OR}" stroke-width="3"/>`;
      g += `<text x="${x + bw / 2}" y="${Hh - 8}" text-anchor="middle">${esc(String(d.dato).slice(8, 10))}</text>`;
    });
    for (let v = 1; v <= mx; v++) g += `<text x="22" y="${y(v) + 4}" text-anchor="end">${v}</text><line x1="26" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="var(--divider-color)" stroke-width="1"/>`;
    return `<div class="h2">COP pr. døgn – 14 døgn</div><svg class="bars" viewBox="0 0 ${W} ${Hh}" style="width:100%;cursor:pointer" data-e="${esc(e)}">${g}</svg>`
      + `<div class="leg"><span style="color:${GR}">■</span> COP · <span style="color:${OR}">▬</span> forventet ved stabil drift</div>`;
  }
  class KildeCard extends Base {
    static getStubConfig() { return {}; }
    body(h, vm) {
      const only = this._c.source; let o = '';
      for (const s of vm.sources.filter((x) => !only || x.name === only)) {
        o += `<div class="h">${esc(s.name)} <span class="mut sm">${s.kind === 'hydronic' ? 'vandbåren' : 'luft-luft'}</span></div>`;
        o += s.kind === 'hydronic' ? this.hyd(h, s) : this.air(h, vm, s);
      }
      return o + (this._c.legend === false ? "" : LEG);  // legend: false skjuler tegnforklaringen (fx på alle undtagen det nederste kort)
    }
    hyd(h, s) {
      const y = s.e('cop_yesterday'), ya = at(h, y), sd = s.e('cop_steady'), sa = at(h, sd), hl = s.e('heat_loss'), ha = at(h, hl);
      const td = s.e('cop_today'), ta = at(h, td);
      const row = (k, v) => `<div>${k}</div><div class="n">${v}</div>`;
      let o = '<div class="h2">Effektivitet</div><div class="grid">';
      // »COP i dag« står i anlæg-diagrammet (»Energi i dag«) – ikke gentaget her
      o += row('COP i går', `${V(h, y, 2)} <span class="mut sm">${fmt(ya.varme_kwh, 0)} kWh varme / ${fmt(ya.el_kwh, 1)} kWh el · ude ${fmt(ya.ude_snit)} °C</span>`);
      o += row('– uden varmt vand / forventet', `${A(h, y, ya.cop_uden_varmt_vand, 2)} / ${A(h, sd, ya.forventet_stabil_cop, 2)} <span class="mut sm">(${sgn(num(ya.forskel_fra_stabil_pct))} %)</span>`);
      o += row('COP 7 døgn', V(h, s.e('cop_week'), 2));
      // COP-modellen i planens egen varmeenhed (0.76.0), når kilden har rørfølere – ellers varmemålerens
      const pm = sa.planens_model || sa;
      o += row('COP ved 0 °C ude og fremløb 35 °C', sa.planens_model ? A(h, sd, pm.value, 2) : V(h, sd, 2));
      o += row('Pr. grad lavere fremløb', A(h, sd, pm.per_k_flow_pct, 1, '% bedre COP'));
      { // Én varmeenhed (0.71.0): rørfølernes varme ÷ varmemålerens – planens COP er omregnet med det
        const hu = s.e('heat_unit'), ua = at(h, hu);
        if (sv(h, hu) !== null) {
          const tip = `Timernes varme måles med rørfølerne, COP-modellen er lært af varmemåleren. De seneste ${fmt(ua['døgn'], 0)} døgn (${fmt(ua.timer, 0)} timer uden varmt vand): rørfølerne ${fmt(ua['kwh_rør'], 0)} kWh varme mod varmemålerens ${fmt(ua['kwh_måler'], 0)}. Planen ganger COP-modellen med forholdet, så dens el passer med den målte.`;
          o += row('Rørfølernes varme ÷ varmemålerens', `${M(h, hu, 2)} <span class="mut sm" title="${esc(sa.planens_model ? 'Timernes varme måles med rørfølerne, og planens COP-model er lært af rørfølernes varme portion for portion – forholdet bruges kun til tal, der er lært af varmemåleren.' : tip)}">${sa.planens_model ? 'planens COP er lært af rørfølerne' : 'planens COP er omregnet'}</span>`);
        }
      }
      o += row('Ekstra el ved opstart, afrimning og standby (10 dage)', V(h, s.e('cop_loss'), 1, '%'));
      { // Hvad en start koster (0.75.0): målt på husets egne starter – planen regner med det, når den vælger mellem én lang og to korte kørsler
        const sl = s.e('start_loss'), la = at(h, sl);
        if (sv(h, sl) !== null) {
          const tip = `Opstarten (de første 10 minutter) og efterløbet efter stoppet, sat mod kørslens egen stabile drift. Median over ${fmt(la.starter, 0)} starter med stilstand før og efter og uden varmt vand: opstarten ${fmt(la.opstart, 2)} kWh el, efterløbet ${fmt(la['efterløb'], 2)} kWh el (midterste halvdel ${fmt(la.nedre, 2)} til ${fmt(la['øvre'], 2)}).`;
          o += row('En start koster', `${M(h, sl, 2, 'kWh el')} <span class="mut sm" title="${esc(tip)}">målt på ${fmt(la.starter, 0)} starter</span>`);
        }
      }
      o += row('Afrimninger pr. kompressortime', V(h, s.e('defrost'), 2));
      o += '</div>' + this.copPower(h, sd, pm) + copBars(ya['seneste_14_døgn'] || [], y);
      o += '<div class="h2">Bygning</div><div class="grid">';
      o += row('Varmetab', `${V(h, hl, 1, 'W/K')} <span class="mut sm">målt ved ${fmt(ha.ude_fra)} til ${fmt(ha.ude_til)} °C ude</span>`);
      // Det faste led i varmebehovet: positivt = tilskud (sol, mennesker, apparater); negativt = varme, der går andre steder hen
      const gw = num(ha.gains_w);
      o += gw !== null && gw < 0
        ? row('Varme ud over varmetabet', `${A(h, hl, -gw, 0, 'W')} <span class="mut sm" title="Varmemåleren viser mere, end varmetabet til ude forklarer: fx rør, buffer og varme, der stiger op til etagen over">fx rør og etagen over</span>`)
        : row('Tilskud uden for varmepumpen', `${A(h, hl, ha.gains_w, 0, 'W')} <span class="mut sm">sol, mennesker og apparater</span>`);
      o += row('Afkølingstid', V(h, s.e('cooling'), 0, 'timer'));
      // Vinden i planen (0.40.0): »i planen«, når planen regner vejrudsigtens vind med – ellers hvorfor ikke (kun når tallet findes)
      const wi = at(h, s.plan).vind || {};
      const wTxt = wi.brugt ? ' <span class="mut sm">i planen</span>' : (wi.pct_pr_ms != null && wi.grund ? ` <span class="mut sm">ikke i planen: ${esc(wi.grund)}</span>` : '');
      void wTxt;  // vinden står på Energitiltag › Vind sammen med retningerne
      // Solen i planen (0.41.0): husets gratis varme ved klar himmel og de rum, hvis forudsigelse regner solen med
      const so = at(h, s.plan).sol || {};
      if (so.kw_klar != null) o += row('Gratis varme fra solen ved klar himmel', `${fmt(so.kw_klar, 1)} kW`
        + (so.hus ? ' <span class="mut sm">i planen</span>' : so.grund ? ` <span class="mut sm">ikke i planen: ${esc(so.grund)}</span>` : ''));
      if ((so.rum || []).length) o += row('Sol i rummenes forudsigelse', esc(so.rum.join(', ')));
      o += '</div><div class="h2">Anlæg</div><div class="grid">';
      o += row('Største effekt', V(h, s.e('max_power'), 2, 'kW'));
      o += row('Laveste stabile effekt', V(h, s.e('min_power'), 2, 'kW'));
      o += row('Gulvets afgivelse', V(h, s.e('emission'), 3, 'kW/K'));
      o += row('Lært fremløb ved 0 °C ude', V(h, s.e('flow_learned'), 1, '°C'));
      // Gulvet som lager (0.70.0): fremløbet følger den varme, der er lagt i gulvet – ikke timens effekt alene
      const fl = s.e('floor'), fa = at(h, fl);
      if (st(h, fl)) o += row('Gulvets varmelager', num(fa.c) ? `${A(h, fl, fa.c, 1, 'kWh/K')} <span class="mut sm" title="Fremløb = rum + gulvets temperatur over rummet + ${fmt(fa.kp, 1)} °C pr. kW. Lært af ${fmt(fa['målinger'], 0)} fulde driftstimer; typisk fejl ${fmt(fa.typisk_fejl, 1)} °C mod ${fmt(fa.rmse_steady, 1)} °C, når fremløbet regnes af effekten alene.">afgiver ${fmt(fa.h, 2)} kW/K · ${fmt(fa.kp, 1)} °C pr. kW</span>`
        : `<span class="mut sm">${num(st(h, fl).state) === 0 ? 'ikke set i målingerne' : 'ikke lært endnu'}</span>`);
      return o + '</div>';
    }
    // COP efter effekt (0.76.0): husets egen kurve over el-effekten – hvert trin, som varmepumpen har kørt det
    copPower(h, sd, pm) {
      const kn = pm.knots || [];
      if (kn.length < 2) return '';
      const best = Math.max(...kn.map((k) => num(k.cop) ?? 0));
      const tip = 'COP i stabil drift ved hvert effekttrin, som varmepumpen har kørt det – med trinnets eget fremløb, regnet til samme udetemperatur. ± er usikkerheden, regnet pr. kørsel. ★ er det bedste trin. »måler« er gulvkredsens energimåler mod planens varmemåling ved samme trin (i forhold til forholdet i alt) – står der intet, har måleren ikke målt ved den effekt endnu. Planen bruger kurven, når den vælger effekt.';
      let o = `<div class="h2" title="${esc(tip)}">COP efter effekt <span class="mut sm">målt · ved ${fmt(pm.ude_ref, 0)} °C ude</span></div><div class="grid">`;
      for (const k of kn) {
        const kn1 = Math.round(num(k.kontrol_kørsler) ?? 0);
        const kt = k.kontrol != null ? ` · måler ${sgn((k.kontrol - 1) * 100, 0)} % (${kn1} ${kn1 === 1 ? 'kørsel' : 'kørsler'})` : (pm.kontrol ? ' · måler: ikke målt her' : '');
        o += `<div>${fmt(k.kw, 1)} kW varme <span class="mut sm">${fmt(k.el, 2)} kW el · fremløb ${fmt(k['fremløb'], 0)} °C</span></div>`
          + `<div class="n">${A(h, sd, k.cop, 2)}${num(k.cop) === best ? ' ★' : ''} <span class="mut sm">± ${fmt(k.se, 2)} · ${fmt(k['kørsler'], 0)} kørsler${kt}</span></div>`;
      }
      return o + '</div>';
    }
    air(h, vm, s) {
      const y = s.e('el_yesterday'), f = sensorsOf(h, s);
      const row = (k, v) => `<div>${k}</div><div class="n">${v}</div>`;
      let o = '<div class="grid">';
      o += row('El i går', `${V(h, y, 1, 'kWh el')} <span class="mut sm">ude ${fmt(at(h, y).ude_snit)} °C</span>`);
      { // i går mod planen og det normale for udetemperaturen (0.49.0)
        const ya = at(h, y);
        if (ya.normalt != null || ya.planlagt != null) {
          const dv = ya.afvigelse_pct;
          o += row('I går mod normalt', `${ya.planlagt != null ? `plan ${fmt(ya.planlagt, 1)} kWh el` : ''}${ya.planlagt != null && ya.normalt != null ? ' · ' : ''}`
            + `${ya.normalt != null ? `normalt ved ${fmt(ya.ude_snit)} °C ude ${fmt(ya.normalt, 1)} kWh el` : ''}`
            + `${dv != null ? ` <span class="${dv > 30 ? 'amber' : 'mut'} sm">(${dv > 0 ? '+' : ''}${fmt(dv, 0)} %)</span>` : ''}`);
        }
      }
      o += row('El pr. døgn, 7 døgn', V(h, s.e('el_week'), 1, 'kWh el'));
      if (f.unit_temp) o += row('Luft ind i enheden', M(h, f.unit_temp, 1, '°C'));
      { // Varme pr. kWh el efter udetemperaturen (0.71.0): planen regner med mere varme pr. kWh el i milde timer
        const og = s.e('out_gain'), oa = at(h, og);
        if (sv(h, og) !== null) {
          const w = num(oa['målingernes_vægt_pct']) ?? 0; const rum = Object.entries(oa.rum || {});
          const tip = `Planen og rummenes modeller regner med, at en kWh el giver ${fmt(sv(h, og), 1)} % mere varme for hver grad, det er varmere ude (i forhold til ved ${fmt(oa.reference_ude, 1)} °C, hvor strømmen typisk er brugt). Standardtal for luft-luft-varmepumper: ${fmt(oa.standardtal_pct_pr_grad, 1)} %. Husets målinger tæller ${fmt(w, 0)} %${rum.length ? ` (rummenes egne skøn: ${rum.map(([k, v]) => `${k} ${fmt(v.pct_pr_grad, 1)} ± ${fmt(v.usikkerhed, 1)}`).join(', ')})` : ''}.`;
          o += row('Varme pr. kWh el', `${M(h, og, 1, '%')} mere pr. °C varmere ude <span class="mut sm" title="${esc(tip)}">${w >= 50 ? 'lært af rummene' : 'standardtal'}</span>`);
        }
      }
      // rummene står i rum-kortet (samme tal) – ikke gentaget her
      return o + '</div>';
    }
  }

  // ------------------------------------------------------------------ energitiltag
  // ------------------------------------------------------------------ gulvkreds og ændringer (0.42.0)
  // Nat for nat (kl. 21 → 06): hvert rums stigning i forhold til rummenes snit, med kalenderens ændringer som nummererede
  // markeringer – så det ses, hvad en justering på fordeleren gjorde. Flowet er regnet af varmen og fordelerens ΔT.
  const RCOL = [GR, BL, OR, PU, RE, YE, ORT];
  function loopBox(h, s) {
    const e = s.e('floor_loop'); const x = st(h, e); if (!x) return '';
    const a = x.attributes || {}; const nts = a['nætter'] || []; const chg = (a['ændringer'] || []).filter((c) => !c.ignorer);
    const now = num(x.state);
    const typ = Object.entries(a.typisk || {}).sort((p, q) => q[1].timer - p[1].timer);
    let o = `<div class="h2">${esc(s.name)}: fordeler og rum</div>`;
    o += `<div class="sm">Gulvkredsen nu: <span class="v" data-e="${esc(e)}">${now === null ? '–' : fmt(now, 1) + ' L/min'}</span>`
      + (a['mønster'] ? ` (${esc(a['mønster'])})` : (a.seneste ? ` <span class="mut">· seneste rolige time ${esc(when(a.seneste.tid))}: ${fmt(a.seneste.flow, 1)} L/min (${esc(a.seneste['mønster'])})</span>` : ''))
      + (typ.length ? ` · <span class="mut">7 døgn: ${typ.map(([k, v]) => `${esc(k)} ${fmt(v.flow, 1)}`).join(' · ')} L/min</span>` : '') + '</div>';
    // Kredsenes åbne-andel (0.45.0): så stor en del af rumvarme-tiden kaldte hver telestat på varme – til at holde øje med balancen
    const op = a['åben'] || {}; const od = op['døgn'] || []; const ou = (op.uge || {}).rum || {};
    if (od.length && Object.keys(ou).length) {
      const today = new Date(); const iso = (d) => `${d.getFullYear()}-${hh(d.getMonth() + 1)}-${hh(d.getDate())}`;
      const tIso = iso(today); const yIso = iso(new Date(today.getTime() - 864e5));
      const dayOf = (k) => od.find((x) => x.dag === k) || null;
      const chgDays = new Set(chg.map((c) => String(c.tid).slice(0, 10)));
      const pct = (d, nm) => (d && d.rum && d.rum[nm] != null ? `${fmt(d.rum[nm], 0)} %` : '–');
      const cellS = 'display:inline-block;width:9px;height:14px;margin-right:2px;border-radius:2px;vertical-align:middle;';
      const names = Object.keys(ou).sort((p, q) => ou[q] - ou[p]); const sim = new Set(op.simuleret || []);
      o += '<div class="h2" style="margin-top:10px">Kredsenes åbne-andel</div>'
        + `<div class="sm mut" style="margin-bottom:4px">Så stor en del af tiden med rumvarme kaldte rummets telestat på varme (seneste 7 døgn: ${fmt((op.uge || {}).timer, 0)} timers drift). Kredse, der skal følges ad, bør ligge nogenlunde ens.</div>`
        + `<div class="wrap"><table><tr><th>Rum</th><th>7 døgn</th><th class="n">I går</th><th class="n">I dag</th><th>${od.length} døgn, ældst først</th></tr>`;
      for (const nm of names) {
        const cells = od.map((d) => {
          const v = d.rum ? d.rum[nm] : null; const mark = chgDays.has(d.dag) ? `box-shadow:0 -3px 0 ${ORT};` : '';
          const tip = `${String(d.dag).slice(8, 10)}/${String(d.dag).slice(5, 7)}: ${v == null ? 'ingen data' : fmt(v, 0) + ' %'} af ${fmt(d.timer, 1)} t`;
          return v == null ? `<span style="${cellS}${mark}background:var(--divider-color)" title="${esc(tip)}"></span>`
            : `<span style="${cellS}${mark}background:${BL};opacity:${(0.12 + (0.88 * v) / 100).toFixed(2)}" title="${esc(tip)}"></span>`;
        }).join('');
        o += `<tr><td>${esc(nm)}${sim.has(nm) ? ' <span class="mut sm" title="Rummet har ingen telestat: tallet viser, hvor stor en del af tiden det var under gulvet + båndet – så meget ville en telestat have kaldt">simuleret</span>' : ''}</td><td style="white-space:nowrap"><span style="display:inline-block;width:90px;height:8px;border-radius:4px;background:var(--divider-color);vertical-align:middle;overflow:hidden">`
          + `<span style="display:block;height:8px;width:${Math.max(0, Math.min(100, ou[nm]))}%;background:${BL};border-radius:4px"></span></span> ${fmt(ou[nm], 0)} %</td>`
          + `<td class="n">${pct(dayOf(yIso), nm)}</td><td class="n">${pct(dayOf(tIso), nm)}</td><td style="white-space:nowrap">${cells}</td></tr>`;
      }
      for (const nm of (op.altid || []).filter((x) => ou[x] == null)) o += `<tr><td>${esc(nm)}</td><td colspan="4" class="mut">altid åben (ingen telestat)</td></tr>`;
      o += `</table></div><div class="sm mut">${sim.size ? `Simuleret: rummet har ingen telestat og får altid vand. Tallet viser, hvor stor en del af tiden det var under gulvet + ${fmt(op['bånd'], 1)} °C – så meget ville en telestat have kaldt. ` : ''}Mørkere felt = åben en større del af døgnets drift${chgDays.size ? ` · <span style="color:${ORT}">▔</span> = ændring i kalenderen den dag` : ''} · hold musen over et felt for tallet.</div>`;
    }
    // Hvem bestemmer fremløbet (0.47.0): det rum, der holder »søg laveste« oppe, i procent af søgningens driftstid – og
    // reglerne i brug. Så kan en justering af fordeleren aflæses dagen efter.
    const wd = a.bestemmer || null;
    if (wd && wd.uge && Object.keys(wd.uge.rum || {}).length) {
      const dd = wd['døgn'] || []; const today2 = new Date(); const iso2 = (d) => `${d.getFullYear()}-${hh(d.getMonth() + 1)}-${hh(d.getDate())}`;
      const t2 = iso2(today2); const y2 = iso2(new Date(today2.getTime() - 864e5));
      const day2 = (k) => dd.find((x) => x.dag === k) || null;
      const p2 = (d, nm) => (d && d.rum && d.rum[nm] != null ? `${fmt(d.rum[nm], 0)} %` : '–');
      const cellS2 = 'display:inline-block;width:9px;height:14px;margin-right:2px;border-radius:2px;vertical-align:middle;';
      const wr = wd.uge.rum; const names2 = Object.keys(wr);
      o += '<div class="h2" style="margin-top:10px">Hvem bestemmer fremløbet</div>'
        + `<div class="sm mut" style="margin-bottom:4px">Det rum, der holder »søg laveste« oppe (under gulvet, på vej under det eller tættest på det), i procent af søgningens driftstid – seneste 7 døgn: ${fmt(wd.uge.timer, 0)} timer. Ligger ét rum højt, er det dén kreds, der skal have mere flow.</div>`
        + `<div class="wrap"><table><tr><th>Rum</th><th>7 døgn</th><th class="n">I går</th><th class="n">I dag</th><th>${dd.length} døgn, ældst først</th></tr>`;
      for (const nm of names2) {
        const cells = dd.map((d) => {
          const v = d.rum ? d.rum[nm] : null;
          const tip = `${String(d.dag).slice(8, 10)}/${String(d.dag).slice(5, 7)}: ${v == null ? '0 %' : fmt(v, 0) + ' %'} af ${fmt(d.timer, 1)} t`;
          return `<span style="${cellS2}background:${ORT};opacity:${(0.08 + (0.92 * (v || 0)) / 100).toFixed(2)}" title="${esc(tip)}"></span>`;
        }).join('');
        o += `<tr><td>${esc(nm)}</td><td style="white-space:nowrap"><span style="display:inline-block;width:90px;height:8px;border-radius:4px;background:var(--divider-color);vertical-align:middle;overflow:hidden">`
          + `<span style="display:block;height:8px;width:${Math.max(0, Math.min(100, wr[nm]))}%;background:${ORT};border-radius:4px"></span></span> ${fmt(wr[nm], 0)} %</td>`
          + `<td class="n">${p2(day2(y2), nm)}</td><td class="n">${p2(day2(t2), nm)}</td><td style="white-space:nowrap">${cells}</td></tr>`;
      }
      const rl = Object.entries(wd.uge.regel || {}).map(([k, v]) => `${esc(k)} ${fmt(v, 0)} %`).join(' · ');
      o += `</table></div>${rl ? `<div class="sm mut">Reglerne i brug, 7 døgn: ${rl}.</div>` : ''}`;
    }
    if (nts.length >= 2) {
      const names = [...new Set(nts.flatMap((n) => Object.keys(n.rel || {})))];
      const W = 640, H1 = 170, H2 = 70, L = 34, R = 10, n = nts.length;
      const xs = (i) => L + (n === 1 ? 0 : (i * (W - L - R)) / (n - 1));
      const vals = nts.flatMap((nn) => Object.values(nn.rel || {})); const mx = Math.max(0.5, ...vals.map((v) => Math.abs(v)));
      const ys = (v) => 12 + ((H1 - 34) * (mx - v)) / (2 * mx);
      let g = `<line x1="${L}" x2="${W - R}" y1="${ys(0)}" y2="${ys(0)}" stroke="var(--divider-color)"/>`;
      for (const v of [mx, -mx]) g += `<text x="${L - 4}" y="${ys(v) + 4}" text-anchor="end">${sgn(v, 1)}</text>`;
      nts.forEach((nn, i) => { if (i % Math.ceil(n / 7) === 0 || i === n - 1) g += `<text x="${xs(i)}" y="${H1 - 8}" text-anchor="middle">${esc(String(nn.nat).slice(8, 10))}/${esc(String(nn.nat).slice(5, 7))}</text>`; });
      // ændringerne som lodrette streger: placeret mellem nætterne efter tidspunktet
      const tx = (t) => { let i = nts.findIndex((nn) => nn.fra > t); if (i < 0) i = n; return i === 0 ? xs(0) - 8 : i >= n ? xs(n - 1) + 8 : (xs(i - 1) + xs(i)) / 2; };
      chg.forEach((c, k) => { const t = Date.parse(c.tid) / 1000; const X = tx(t); g += `<line x1="${X}" x2="${X}" y1="8" y2="${H1 - 20}" stroke="${ORT}" stroke-dasharray="4 3"/><text x="${X + 3}" y="16" fill="${ORT}">${k + 1}</text>`; });
      names.forEach((nm, j) => {
        const col = RCOL[j % RCOL.length];
        const pts = nts.map((nn, i) => (nn.rel && nn.rel[nm] != null ? [xs(i), ys(nn.rel[nm]), nn] : null)).filter(Boolean);
        if (pts.length > 1) g += `<polyline fill="none" stroke="${col}" stroke-width="2" points="${pts.map((p) => p[0] + ',' + p[1]).join(' ')}"/>`;
        pts.forEach((p) => { g += `<circle cx="${p[0]}" cy="${p[1]}" r="3" fill="${col}"><title>${esc(nm)} ${esc(p[2].nat)}: ${sgn(p[2].rel[nm], 2)} °C i forhold til snittet (steg ${sgn(p[2].stigning[nm], 2)} °C, ${fmt(p[2].kwh, 0)} kWh varme, ${fmt(p[2].ude, 1)} °C ude)</title></circle>`; });
      });
      // flowet med alle kredse åbne (eller det hyppigste mønster) pr. nat
      const pcount = {}; nts.forEach((nn) => Object.keys(nn.flow || {}).forEach((k) => { pcount[k] = (pcount[k] || 0) + 1; }));
      const pat = (Object.entries(pcount).sort((x, y) => y[1] - x[1] || (x[0] === 'alle åbne' ? -1 : 1))[0] || [null])[0];
      let g2 = '';
      if (pat) {
        const fv = nts.map((nn) => (nn.flow || {})[pat] ?? null); const fx = fv.filter((v) => v !== null);
        if (fx.length) {
          const lo = Math.min(...fx) - 1, hi = Math.max(...fx) + 1; const yf = (v) => 8 + ((H2 - 24) * (hi - v)) / (hi - lo || 1);
          fv.forEach((v, i) => { if (v !== null) g2 += `<circle cx="${xs(i)}" cy="${yf(v)}" r="3" fill="${BL}"><title>${esc(nts[i].nat)}: ${fmt(v, 1)} L/min (${esc(pat)})</title></circle>`; });
          const fp = fv.map((v, i) => (v === null ? null : xs(i) + ',' + yf(v))).filter(Boolean);
          if (fp.length > 1) g2 += `<polyline fill="none" stroke="${BL}" stroke-width="1.5" points="${fp.join(' ')}"/>`;
          g2 += `<text x="${L - 4}" y="${yf(hi - 1) + 4}" text-anchor="end">${fmt(hi - 1, 1)}</text>` + (hi - lo > 2.05 ? `<text x="${L - 4}" y="${yf(lo + 1) + 4}" text-anchor="end">${fmt(lo + 1, 1)}</text>` : '');
          chg.forEach((c) => { const X = tx(Date.parse(c.tid) / 1000); g2 += `<line x1="${X}" x2="${X}" y1="4" y2="${H2 - 16}" stroke="${ORT}" stroke-dasharray="4 3"/>`; });
          g2 += `<text x="${W - R}" y="${H2 - 4}" text-anchor="end">L/min, ${esc(pat)}</text>`;
        }
      }
      o += `<svg viewBox="0 0 ${W} ${H1}" style="width:100%">${g}</svg>` + (g2 ? `<svg viewBox="0 0 ${W} ${H2}" style="width:100%">${g2}</svg>` : '');
      o += `<div class="leg">${names.map((nm, j) => `<span style="color:${RCOL[j % RCOL.length]}">●</span> ${esc(nm)}`).join(' · ')} · rummets stigning kl. 21 → 06 i forhold til snittet (°C)`
        + `${chg.length ? ' · <span style="color:' + ORT + '">┆</span> ændring' : ''}</div>`;
    } else {
      o += '<div class="mut sm">Nætterne vises, når der er mindst to hele nætter med data.</div>';
    }
    // før/efter for hver ændring (nyeste først) – hver ændring er et fold-ud med forskellen i overskriften (0.44.0)
    const u = (txt, v, unit) => (v == null ? '–' : `${txt} ${unit}`);
    [...chg].map((c, k) => [c, k]).reverse().forEach(([c, k]) => {
      const rows = [];
      for (const [nm, r] of Object.entries(c.rum || {})) {
        if (r.rel_efter == null) continue;
        const d = r.rel_før != null ? r.rel_efter - r.rel_før : null;
        rows.push(`<td>${esc(nm)} <span class="mut sm">i forhold til snittet</span></td><td class="n">${u(sgn(r.rel_før, 2), r.rel_før, '°C')}</td><td class="n">${u(sgn(r.rel_efter, 2), r.rel_efter, '°C')}</td><td class="n ${d > 0.05 ? 'green' : d < -0.05 ? 'amber' : ''}">${sgn(d, 2)}</td>`);
        if (r.åben_før != null && r.åben_efter != null) rows.push(`<td class="mut sm">${esc(nm)}: telestat åben om natten</td><td class="n sm">${fmt(r.åben_før, 1)} t</td><td class="n sm">${fmt(r.åben_efter, 1)} t</td><td class="n sm">${sgn(r.åben_efter - r.åben_før, 1)}</td>`);
      }
      const fl = Object.entries(c.flow || {}).filter(([, f]) => f.før != null && f.efter != null).sort((x, y) => (x[0] === 'alle åbne' ? -1 : y[0] === 'alle åbne' ? 1 : 0));
      for (const [pk, f] of fl) rows.push(`<td>Gulvkreds: ${esc(pk)} <span class="mut sm">(${f.timer_før}/${f.timer_efter} timer)</span></td><td class="n">${fmt(f.før, 1)} L/min</td><td class="n">${fmt(f.efter, 1)} L/min</td><td class="n">${sgn(f.efter - f.før, 1)}</td>`);
      const deltas = Object.entries(c.rum || {}).map(([nm, r]) => [nm, r.rel_før != null && r.rel_efter != null ? r.rel_efter - r.rel_før : null]).filter((x) => x[1] !== null).sort((x, y) => Math.abs(y[1]) - Math.abs(x[1]));
      const sum = !rows.length ? 'venter på første nat efter ændringen'
        : [...deltas.slice(0, 2).map(([nm, d]) => `${esc(nm)} ${sgn(d, 2)} °C`), ...fl.slice(0, 1).map(([pk, f]) => `${esc(pk)} ${sgn(f.efter - f.før, 1)} L/min`)].join(' · ');
      o += `<details id="lpC-${esc(s.id)}-${k}"><summary class="sm"><b>${k + 1}</b> ${esc(c.navn)} <span class="mut">· ${esc(whenM(c.tid))} · ${c['nætter_før']} nætter før, ${c['nætter_efter']} efter · ${sum}</span></summary>`
        + (rows.length ? `<div class="wrap"><table><tr><th>Rum / kreds</th><th class="n">Før</th><th class="n">Efter</th><th class="n">Forskel</th></tr>${rows.map((r) => `<tr>${r}</tr>`).join('')}</table></div>` : '') + '</details>';
    });
    o += how(`lpHow-${s.id}`, 'Sådan er det regnet', 'Gulvkredsens flow måles ikke direkte. Det regnes af varmen: flow = timens varme ÷ (4,18 × fordelerens ΔT), '
      + 'kun i timer med rolig drift (kompressoren kørte hele timen og timen før, intet varmt vand, gulvkredsens pumpe kørte, hver telestat helt åben eller lukket, fordelerens ΔT mindst 1,5 °C og mindst 2 kWh varme). '
      + 'Nætterne (kl. 21 → 06) viser hvert rums stigning i forhold til rummenes snit, så en koldere nat med mere varme ikke ligner en forbedring. '
      + 'Før og efter sammenligner op til fire hele nætter på hver side af ændringen (medianer) og flowet pr. mønster af åbne kredse i fire døgn på hver side. '
      + 'Ændringerne kommer fra tiltagskalenderen – skriv dem dér med klokkeslæt. En nat varierer en del, så se på flere nætter før en ny justering.');
    return o;
  }
  // Rummenes varmekald på en luft-luft-kilde (0.49.0): så stor en del af kildens driftstid var hvert rum under gulvet + båndet
  // – det, en telestat ville have kaldt – med rummodellens afkøling og vindens tillæg ved siden af (hvor slipper varmen ud?)
  function callsBox(h, s) {
    const a = at(h, s.e('el_week')); const op = a.kald || null;
    if (!op) return '';
    const od = op['døgn'] || []; const ou = (op.uge || {}).rum || {}; const nums = op.rum_tal || {};
    if (!od.length || !Object.keys(ou).length) return '';
    const today = new Date(); const iso = (d) => `${d.getFullYear()}-${hh(d.getMonth() + 1)}-${hh(d.getDate())}`;
    const tIso = iso(today); const yIso = iso(new Date(today.getTime() - 864e5));
    const dayOf = (k) => od.find((x) => x.dag === k) || null;
    const pct = (d, nm) => (d && d.rum && d.rum[nm] != null ? `${fmt(d.rum[nm], 0)} %` : '–');
    const cellS = 'display:inline-block;width:9px;height:14px;margin-right:2px;border-radius:2px;vertical-align:middle;';
    const names = Object.keys(ou).sort((p, q) => ou[q] - ou[p]);
    let o = `<div class="h2" style="margin-top:10px">${esc(s.name)}: rummenes varmekald</div>`
      + `<div class="sm mut" style="margin-bottom:4px">Så stor en del af ${esc(s.name)}s driftstid var rummet under gulvet + ${fmt(op['bånd'], 1)} °C – det, en telestat ville have kaldt (seneste 7 døgn: ${fmt((op.uge || {}).timer, 0)} timers drift). Afkøling og vind er fra rummodellen: det rum, der falder hurtigst og mest i blæst, har mest at hente ved isolering og tætning.</div>`
      + `<div class="wrap"><table><tr><th>Rum</th><th>7 døgn</th><th class="n">I går</th><th class="n">I dag</th><th class="n">Afkøling °C/t ved 20 K</th><th class="n">Vind % pr. m/s</th><th>${od.length} døgn, ældst først</th></tr>`;
    for (const nm of names) {
      const cells = od.map((d) => {
        const v = d.rum ? d.rum[nm] : null;
        const tip = `${String(d.dag).slice(8, 10)}/${String(d.dag).slice(5, 7)}: ${v == null ? 'ingen data' : fmt(v, 0) + ' %'} af ${fmt(d.timer, 1)} t`;
        return v == null ? `<span style="${cellS}background:var(--divider-color)" title="${esc(tip)}"></span>`
          : `<span style="${cellS}background:${BL};opacity:${(0.12 + (0.88 * v) / 100).toFixed(2)}" title="${esc(tip)}"></span>`;
      }).join('');
      const n = nums[nm] || {};
      o += `<tr><td>${esc(nm)}</td><td style="white-space:nowrap"><span style="display:inline-block;width:90px;height:8px;border-radius:4px;background:var(--divider-color);vertical-align:middle;overflow:hidden">`
        + `<span style="display:block;height:8px;width:${Math.max(0, Math.min(100, ou[nm]))}%;background:${BL};border-radius:4px"></span></span> ${fmt(ou[nm], 0)} %</td>`
        + `<td class="n">${pct(dayOf(yIso), nm)}</td><td class="n">${pct(dayOf(tIso), nm)}</td>`
        + `<td class="n">${n['afkøling_20k'] != null ? fmt(n['afkøling_20k'], 2) : '–'}</td><td class="n">${n.vind_pct_pr_ms != null ? fmt(n.vind_pct_pr_ms, 1) : '–'}</td>`
        + `<td style="white-space:nowrap">${cells}</td></tr>`;
    }
    return o + '</table></div><div class="sm mut">Mørkere felt = under gulvet + båndet en større del af døgnets drift · hold musen over et felt for tallet.</div>';
  }
  class TiltagCard extends Base {
    static getStubConfig() { return {}; }
    body(h, vm) {
      let o = '';
      // før/efter – fanen hedder Energitiltag, så tiltagene står først
      const ms = vm.e('measures'); const ma = at(h, ms); const list = ma.tiltag || [];
      o += '<div class="h2">Før og efter tiltag</div>';
      if (!ma['kalender']) o += '<div class="mut">Vælg en kalender med tiltag under Varmemodels <i>Konfigurer</i>.</div>';
      else {
        // (0.99.0) alt, der blev ændret – tiltag, indstillinger, udgaver – målt før/efter på måletavlens tal: én række pr. dato og
        // varmekilde, og et svar på, om virkningen er større end husets egen støj. Farve får den kun, når den er
        const rows = ma['ændringer'] || [];
        const pr = (p, nd, u) => (p ? `${fmt(p['før'], nd)} → ${fmt(p.efter, nd)}${u || ''}` : '–');
        const seen = (p) => p['grænse'] != null && Math.abs(p.pct) > p['grænse'];
        const pc = (p) => (p && p.pct != null ? `<span class="${seen(p) ? (p.pct < 0 ? 'green' : 'red') : 'mut'}">${sgn(p.pct, 0)} %</span>` : '');
        const what = (m) => {
          const all = [...m.tiltag.map((x) => esc(x)), ...m['ændret'].map((x) => `<span class="mut">${esc(x)}</span>`)];
          return all.length <= 6 ? all.join('<br>') : `${all.slice(0, 5).join('<br>')}<br><details><summary class="sm">og ${all.length - 5} andre</summary>${all.slice(5).join('<br>')}</details>`;
        };
        const dom = (t) => {
          const g = (t.el_gd || {})['grænse'];
          if (t.dom === 'kan ses') return `<b>kan ses</b><div class="mut sm">el flyttede sig mere end ±${g} %</div>`;
          return `${esc(t.dom || '–')}${t.dom === 'kan ikke ses endnu' ? `<div class="mut sm">husets egen støj er ±${g} %</div>` : ''}`;
        };
        const got = rows.filter((m) => m.tavle && m.tavle.status !== 'for få døgn');
        o += `<div class="wrap"><table><tr><th>Dato</th><th>Ændret</th><th>Varmekilde</th><th class="n">kWh el pr. graddag</th><th class="n">Kr pr. graddag</th><th class="n">Leveret</th><th>Timer under gulvet pr. døgn</th><th>Kan det ses?</th><th>Data</th></tr>`;
        for (const m of got) {
          const t = m.tavle;
          const rum = Object.entries(t.rum || {}).filter(([, r]) => r.under_t && (r.under_t['før'] > 0.05 || r.under_t.efter > 0.05))
            .map(([n, r]) => `${esc(n)} ${pr(r.under_t, 1)}`).join(' · ') || 'ingen';
          o += `<tr><td style="white-space:nowrap">${esc(m.dato)}</td><td>${what(m)}</td><td>${esc(m.kilde || '')}</td><td class="n">${pr(t.el_gd, 2)} ${pc(t.el_gd)}</td><td class="n">${pr(t.kr_gd, 2)} ${pc(t.kr_gd)}</td>`
            + `<td class="n">${pr(t.leveret, 0, ' %')}</td><td>${rum}</td><td>${dom(t)}</td>`
            + `<td class="mut sm">${t['døgn_før']} døgn før · ${t['døgn_efter']} efter${t.status === 'foreløbig' ? ' · foreløbig' : ''}${m.andre ? ` · ${m.andre} andre ændringer i de døgn` : ''}</td></tr>`;
        }
        if (!rows.length) o += '<tr><td colspan="9" class="mut">Intet er ændret endnu – hverken tiltag i kalenderen eller indstillinger.</td></tr>';
        else if (!got.length) o += '<tr><td colspan="9" class="mut">Ingen ændringer har døgn nok på begge sider endnu.</td></tr>';
        o += '</table></div>';
        o += how('tlDom', 'Sådan afgøres, om det kan ses', '»kWh el pr. graddag« er kildens el, når vejret er trukket fra. Samme regning lagt på husets øvrige datoer giver også udslag, uden at noget blev ændret. En virkning kan først ses, når den er større end det dobbelte af deres spredning. Et tiltag i et enkelt rum flytter få procent af kildens el og kan derfor sjældent ses på 14 døgn. '
          + '»Kr pr. graddag« følger også elprisen: falder den, falder kronerne, selv om huset bruger det samme. Ændringer samme dag på samme varmekilde kan ikke skilles ad.');
        // (0.93.2) de ventende står med navn, så man kan se, at de er med – brugeren 12/12-2026: »jeg kan ikke se det på listen«
        const wait = rows.filter((m) => !got.includes(m));
        if (wait.length) {
          o += `<div class="sm" style="margin-top:8px"><b>Venter på data</b> – før/efter vises, når der er mindst 3 døgn på hver side</div><div class="wrap"><table><tr><th>Dato</th><th>Ændret</th><th>Varmekilde</th><th>Data</th></tr>`;
          for (const m of wait) {
            const t = m.tavle || {}; const ef = t['døgn_efter'] ?? 0, fo = t['døgn_før'] ?? 0; const miss = Math.max(0, 3 - ef);
            o += `<tr><td style="white-space:nowrap">${esc(m.dato)}</td><td>${what(m)}</td><td>${esc(m.kilde || '')}</td><td class="mut sm">${fo} døgn før · ${ef} efter${miss ? ` · mangler ${miss} døgn efter` : ''}</td></tr>`;
          }
          o += '</table></div>';
        }
        const lg = (ma.log || []).slice().reverse();
        if (lg.length) {
          o += `<details id="tlLog"><summary>Ændringslog – indstillinger og udgaver (${lg.length} seneste)</summary><div class="wrap"><table><tr><th>Hvornår</th><th>Ændring</th><th>Gælder</th></tr>`
            + lg.map((x) => `<tr><td style="white-space:nowrap">${esc(String(x.t || '').slice(0, 16).replace('T', ' kl. '))}</td><td>${esc(x.tekst)}</td><td>${esc(x.kilde || 'hele huset')}</td></tr>`).join('') + '</table></div></details>';
        }
        o += `<div class="mut sm" style="margin-top:4px">Tiltagene læses af kalenderen hver nat${ma['beregnet'] ? ` (sidst ${esc(String(ma['beregnet']).slice(0, 16).replace('T', ' kl. '))})` : ''}: nye hændelser i kalenderen kommer med næste nat. Hændelser med »ignorer« er ikke tiltag – de perioder springes over i læringen.</div>`;
        o += '<details id="tlOld"><summary>Varmetab før og efter (W/K)</summary>';
        o += `<div class="wrap"><table><tr><th>Tiltag</th><th>Varmekilde</th><th>Dato</th><th class="n">Før</th><th class="n">Efter</th><th class="n">Ændring</th><th>Data</th></tr>`;
        for (const m of list) {
          const u = m.enhed || 'W/K';
          o += `<tr><td>${esc(m.navn)}</td><td>${esc(m.kilde || '')}</td><td>${esc(m.dato)}</td><td class="n">${A(h, ms, m['før_w_k'], 1, u)}</td><td class="n">${A(h, ms, m.efter_w_k, 1, u)}</td>`
            + `<td class="n ${m['ændring_pct'] < 0 ? 'green' : m['ændring_pct'] > 0 ? 'red' : ''}">${m['ændring_pct'] == null ? '–' : sgn(m['ændring_pct']) + ' %'}</td>`
            + `<td class="mut sm">${m.dage_før} døgn før · ${m.dage_efter} efter${m.note ? ' · ' + esc(m.note) : ''}</td></tr>`;
        }
                o += '</table></div></details>';
        o += `<div class="leg"><button class="lnk" data-nav="/calendar">Tilføj et tiltag i kalenderen</button></div>` + how('tlCal', 'Sådan måles et tiltag', `Skriv varmekildens navn, et rums navn eller »1. sal« i titel eller beskrivelse, så måles tiltaget på den etage – ellers på den vandbårne. Tallene er måletavlens: kroner og kWh el pr. graddag for varmekilden, timer under gulvet pr. døgn for dens rum og leveret mod bestilt – op til 14 døgn før og 14 døgn efter datoen, selve dagen ikke med. Mindst 3 døgn på hver side, foreløbig under 7. Graddage retter for udetemperaturen, ikke for vind og sol. Døgn før måletavlen begyndte er regnet af statistikken: uden bestilling, og med rummenes nuværende gulve. Tiltag tæt på hinanden kan ikke skilles ad. Varmetabet (vandbåren: W/K varme; luft-luft: W el/K) står i fold-ud-afsnittet og kræver ca. 16 døgn på hver side.`);
      }
      o += vm.sources.filter((x) => x.kind === 'hydronic').map((s) => loopBox(h, s)).join('');
      o += vm.sources.filter((x) => x.kind !== 'hydronic').map((s) => callsBox(h, s)).join('');
      o += '<div class="h2">Hvor taber rummene varmen hurtigst?</div><div class="wrap"><table><tr><th>Rum</th><th class="n">Afkøling °C/t ved 20 K</th><th class="n">Tidskonstant</th><th class="n">Brat afkøling pr. døgn</th><th class="n">Udluftninger</th><th>Varmekilde</th></tr>';
      const rows = vm.rooms.map((r) => ({ r, a: at(h, r.model), v: sv(h, r.model) })).filter((x) => x.v !== null).sort((x, y) => y.v - x.v);
      for (const x of rows) {
        const ha = x.r.heat ? at(h, x.r.heat) : {};
        o += `<tr><td><span class="v" data-e="${esc(x.r.model)}">${esc(x.r.name)}</span></td><td class="n">${V(h, x.r.model, 3)}</td>`
          + `<td class="n">${x.a.tidskonstant_timer != null ? TK(h, x.r.model, x.a.tidskonstant_timer) : '–'}</td>`
          + `<td class="n">${ha['brat_afkøling_pr_døgn'] != null ? A(h, x.r.heat, ha['brat_afkøling_pr_døgn'], 1) : '–'}</td>`
          + `<td class="n">${x.a.udeladt_udluftning != null ? A(h, x.r.model, x.a.udeladt_udluftning, 0) : '–'}</td><td>${esc(x.r.src.name)}</td></tr>`;
      }
      o += '</table></div>' + how('tlHow', 'Forklaring', 'Tidskonstant: timer før rummet uden varme er faldet ca. 2/3 af vejen mod udetemperaturen – lav betyder, at rummet taber varmen hurtigt (utæt, kolde flader eller lille varmelager). '
        + 'Brat afkøling: gange pr. døgn temperaturen falder pludseligt (døre, vinduer, vaner). Udluftninger: 6-timers perioder med udluftning, som modellen har sprunget over.');
      // hvad er en grad og et tiltag værd
      for (const s of vm.sources.filter((x) => x.kind === 'hydronic')) {
        const H = sv(h, s.e('heat_loss')); const cop = sv(h, s.e('cop_week')) || 2.5; const pa = at(h, s.plan);
        const pris = pa.el_kwh ? pa.cost_kr / pa.el_kwh : null; const ude = num(at(h, s.e('cop_yesterday')).ude_snit) ?? 3;
        if (H === null) continue;
        const k1 = (H * 24) / 1000, k10 = (0.1 * H * (20.5 - ude) * 24) / 1000;
        o += `<div class="h2">${esc(s.name)}: hvad er en grad eller et tiltag værd?</div><div class="wrap"><table><tr><th>Hvis …</th><th class="n">Varme pr. døgn</th><th class="n">El pr. døgn</th><th class="n">Pr. måned</th></tr>`
          + `<tr><td>1 °C lavere inde</td><td class="n">${fmt(k1)} kWh varme</td><td class="n">${fmt(k1 / cop)} kWh el</td><td class="n">${pris ? 'ca. ' + fmt((k1 / cop) * pris * 30, 0) + ' kr' : '–'}</td></tr>`
          + `<tr><td>10 % mindre varmetab</td><td class="n">${fmt(k10)} kWh varme</td><td class="n">${fmt(k10 / cop)} kWh el</td><td class="n">${pris ? 'ca. ' + fmt((k10 / cop) * pris * 30, 0) + ' kr' : '–'}</td></tr></table></div>`
          + `<div class="leg">Varmetab ${V(h, s.e('heat_loss'), 0, 'W/K')} · COP ${fmt(cop, 2)} (7 døgn) · elpris ${fmt(pris, 2)} kr/kWh el (planens snit) · ${fmt(ude)} °C ude (i går).</div>`;
      }
      // vind
      for (const s of vm.sources.filter((x) => x.kind === 'hydronic')) {
        const we = s.e('wind_effect'); const sec = at(h, we).sectors;
        o += `<div class="h2">Vind</div><div class="grid"><div>Ekstra varmetab pr. m/s vind</div><div class="n">${V(h, we, 1, '%')}</div>`;
        const items = sec && typeof sec === 'object' ? Object.entries(sec).filter(([, v]) => v !== null && typeof v !== 'object') : [];
        if (items.length) for (const [k, v] of items) o += `<div>Fra ${esc(k)}</div><div class="n">${A(h, we, v, 3)}</div>`;
        o += '</div>' + (items.length ? '' : '<div class="leg">Vindretningerne er ikke lært endnu.</div>');
      }
      return o + (this._c.legend === false ? "" : LEG);  // legend: false skjuler tegnforklaringen (fx på alle undtagen det nederste kort)
    }
  }

  // ------------------------------------------------------------------ hus
  const STATUS = { waiting: 'venter', ok: 'ok', partial: 'delvis', insufficient: 'for lidt data', frozen: 'frosset', error: 'fejl' };
  const PS = { heat: 'on', off: 'off', blocked: 'blokeret', unknown: 'ingen plan' };
  // Måletavlen (0.90.0): døgnets fem tal pr. varmekilde og rum – i går og de seneste døgn samlet
  const scoreBoard = (h, vm) => {
    const e = vm.e('scoreboard'); if (!st(h, e)) return '';
    const a = at(h, e); const dm = (iso) => { const p = String(iso || '').split('-'); return p.length === 3 ? `${+p[2]}/${+p[1]}` : '–'; };
    const under = (t, g) => (t > 0 ? `<span class="amber">${fmt(t, 1)} t · ${fmt(g, 1)} °C·t</span>` : '0');
    const tabs = (x) => {
      const ks = Object.entries(x.kilder || {}); const rs = Object.entries(x.rum || {});
      let t = '';
      if (ks.length) {
        t += '<div class="wrap"><table><tr><th>varmekilde</th><th class="n">kr</th><th class="n">kWh el</th><th class="n">kr pr. kWh el</th><th class="n">døgnets snit</th><th class="n">fanget</th><th class="n">bestilt</th><th class="n">leveret</th><th class="n">starter</th><th class="n">skrivninger</th></tr>';
        for (const [n, k] of ks) {
          const pct = k.leveret_pct; const off = pct != null && Math.abs(pct - 100) > 20;
          t += `<tr><td>${esc(n)}</td><td class="n">${fmt(k.kr, 1)}</td><td class="n">${fmt(k.el_kwh, 1)}</td><td class="n">${fmt(k.betalt, 2)}</td><td class="n">${fmt(k.snit, 2)}</td><td class="n">${k.fanget_pct == null ? '–' : fmt(k.fanget_pct, 0) + ' %'}</td>`
            + `<td class="n">${k.bestilt == null ? '–' : fmt(k.bestilt, 1) + ' ' + esc(k.enhed)}</td><td class="n">${k.leveret == null ? '–' : `<span${off ? ' class="amber"' : ''}>${fmt(k.leveret, 1)}${pct == null ? '' : ` (${fmt(pct, 0)} %)`}</span>`}</td>`
            + `<td class="n">${k.starter ?? '–'}${k.egne_stop ? ` <span class="amber" title="Så mange gange stoppede og startede varmepumpen selv, mens Varmemodel havde den tændt">+ ${k.egne_stop} egne</span>` : ''}</td><td class="n">${k.skrivninger ?? '–'}</td></tr>`;
          const hz = k.elpatron; // varmt vand på elpatronen: sidder ikke på varmepumpens måler (0.97.0)
          if (hz) {
            const nd = x['døgn'] && hz['døgn'] < x['døgn'] ? ` <span class="mut sm">(${hz['døgn']} døgn)</span>` : '';
            t += `<tr><td>${esc(n)} · elpatron${nd}</td><td class="n">${fmt(hz.kr, 1)}</td><td class="n">${fmt(hz.el_kwh, 1)}</td><td class="n">${hz.el_kwh > 0 ? fmt(hz.kr / hz.el_kwh, 2) : '–'}</td>${'<td class="n">–</td>'.repeat(6)}</tr>`;
          }
        }
        t += '</table></div>';
      }
      if (rs.length) {
        t += '<div class="wrap" style="margin-top:6px"><table><tr><th>rum</th><th class="n">gulv</th><th class="n">under gulvet, frie timer</th><th class="n">under gulvet, røde timer</th><th class="n">laveste mod gulv</th><th class="n">forudsigelse 6 t</th></tr>';
        for (const [n, r] of rs) {
          t += `<tr><td>${esc(n)}</td><td class="n">${r.gulv == null ? '–' : fmt(r.gulv, 1) + ' °C'}</td><td class="n">${r.timer ? under(r.under_fri_t, r.under_fri_gt) : '–'}</td><td class="n">${r.timer ? under(r.under_rød_t, r.under_rød_gt) : '–'}</td>`
            + `<td class="n">${r.laveste == null ? '–' : (r.laveste > 0 ? '+' : '') + fmt(r.laveste, 1) + ' °C'}</td><td class="n">${r.fejl_6t == null ? '–' : '± ' + fmt(r.fejl_6t, 2) + ' °C'}</td></tr>`;
        }
        t += '</table></div>';
      }
      return t;
    };
    const y = a['i_går']; const u = a.uge;
    let o = `<div class="h2">Måletavle${y ? ` · i går ${dm(y.dato)}` : ''}</div>`;
    o += y ? tabs(y) : '<div class="sm mut">Måletavlen samler data. Det første hele døgn vises i morgen.</div>';
    if (u) o += `<details id="mtUge"><summary class="sm">Seneste døgn samlet</summary><div class="sm mut" style="margin:4px 0">${u['døgn']} døgn, ${dm(u.fra)}–${dm(u.til)}</div>${tabs(u)}</details>`;
    o += how('mtHow', 'Sådan er måletavlen regnet', 'Kr er målt el gange timens pris. »Fanget« er den del af afstanden fra døgnets gennemsnitspris til det billigst mulige, der er hentet. Det billigst mulige er døgnets eget timeforbrug med den største time lagt i den billigste time og så fremdeles: 100 % er, at timerne ikke kunne ligge bedre, 0 % er som jævnt over døgnet. '
      + '»Bestilt« er det, planen lovede ved hver times start, »leveret« det målte i de samme timer (varme til rummene uden varmt vand, eller el for luft-luft). '
      + '»Elpatron« er varmt vand på elpatronen: den sidder ikke på varmepumpens måler, men tæller med i gårsdagens kroner. '
      + '»Starter« er dem, Varmemodel har bestilt; »+ egne« er, hvor tit varmepumpen selv stoppede og startede igen imens. '
      + '»Under gulvet« er timer og gradtimer under rummets gulv, delt på timer, hvor der måtte varmes, og blokerede (røde) timer. '
      + '»Forudsigelse 6 t« er rummodellens gennemsnitlige fejl 6 timer frem med den varme, der faktisk kom. Måletavlen måler kun – den styrer intet.');
    return o;
  };

  class HusCard extends Base {
    static getStubConfig() { return {}; }
    body(h, vm) {
      const sa = at(h, vm.status); const sst = (st(h, vm.status) || {}).state;
      const row = (k, v) => `<div>${k}</div><div class="n">${v}</div>`;
      let o = '<div class="h2">Varmemodel</div><div class="grid">';
      o += row('Kalibrering', `<span class="v ${sst === 'ok' ? 'green' : 'amber'}" data-e="${esc(vm.status)}">${esc(STATUS[sst] || sst)}</span> · ${esc((st(h, vm.e('mode')) || {}).state === 'frozen' ? 'tallene er frosset' : 'lærer løbende')}`);
      o += row('Seneste kalibrering', sa.seneste_kalibrering ? when(sa.seneste_kalibrering) : '–');
      o += row('Data', `${sa.opsamlede_timer ?? '–'} timer siden ${sa.opsamlet_fra ? (() => { const d = new Date(sa.opsamlet_fra); return `${d.getDate()}/${d.getMonth() + 1}-${d.getFullYear()}`; })() : '–'}`);
      o += row('Holdt tilbage af vagten', esc((sa['begrænsede_tal'] || []).join(', ') || 'intet'));
      o += row('Ude nu', M(h, (sa['følere'] || {}).ude, 1, '°C'));
      o += '</div>';
      o += scoreBoard(h, vm);
      for (const s of vm.sources.filter((x) => x.kind === 'hydronic')) {
        const pa = at(h, s.plan); const ps = (st(h, s.plan) || {}).state;
        const up = pa.updated ? Math.round((Date.now() - Date.parse(pa.updated)) / 60000) : null;
        o += `<div class="h2">Plan · ${esc(s.name)}</div><div class="grid">`;
        // Kun det, anlæg-kortet ikke viser: om planen er frisk og har sine input – resten står i anlæg-båndet (gennemgang 1/12-2026)
        o += row('Opdateret', up === null ? '–' : `${up} min. siden · input ${pa.inputs_ok ? 'ok' : '<span class="amber">mangler ' + esc((pa.missing || []).join(', ')) + '</span>'}`);
        if (pa.est_from) o += row('Priser', `fra ${when(pa.est_from)} anslået (samme time dagen før), til de rigtige kommer`);
        if (pa.boost) o += row('Jeg fryser', `on: +${fmt(pa.boost_delta)} °C til ${when(pa.boost_until)}`);
        const ca = at(h, s.e('command'));
        if (ca.within_limits === false) o += row('I dag', `<span class="amber">${ca.written_today ?? ca.writes_today ?? 0} skrivninger · ${ca.switches_today ?? 0} tænd/sluk – over grænsen</span>`);
        o += '</div>'; void ps;
      }
      // Huset (0.47.0): drift og fyringssæson, rød, ferie, »jeg fryser«, termostater og cirkulation – alt i Varmemodel
      o += '<div class="h2">Huset</div><div class="grid">';
      const sw = (k, lbl) => { const e = vm.e(k); const x = st(h, e); if (!x) return; const u = (x.attributes || {}).until;
        o += row(lbl, `<button class="tg2${x.state === 'on' ? ' on' : ''}" data-act="${esc(e)}">${x.state === 'on' ? 'on' : 'off'}</button>${x.state === 'on' && u ? ` <span class="mut sm">til ${esc(when(u))}</span>` : ''}`); };
      const DN = { auto: 'auto (fyringssæsonen afgør)', heating: 'varme', off: 'off', cooling: 'køling' };
      const om = vm.e('operating_mode'); const oms = st(h, om);
      if (oms) o += row('Drift', `<select data-svc="select.select_option" data-eid="${esc(om)}">${((oms.attributes || {}).options || []).map((x) => `<option value="${esc(x)}"${x === oms.state ? ' selected' : ''}>${esc(DN[x] || x)}</option>`).join('')}</select>`);
      const se = st(h, vm.e('season'));
      if (se) { const sa = se.attributes || {}; o += row('Fyringssæson', `${se.state === 'heating' ? 'fyring' : 'neutral'}${sa['døgnets_middel'] != null ? ` · døgnets middel ${fmt(sa['døgnets_middel'], 1)} °C` : ''}${sa.skifter ? ` · skifter til ${sa.skifter.til === 'heating' ? 'fyring' : 'neutral'} ${when(sa.skifter.kl)}` : ''}${sa.varmer === false ? ' · <span class="amber">varmer ikke</span>' : ''}`); }
      for (const [k, n, u] of [['season_on_below', 'Fyringssæson under', '°C'], ['season_off_above', 'Ingen fyringssæson over', '°C']]) { const e = vm.e(k); if (e) o += row(n, numSel(h, e, u)); }
      sw('red_blocks', 'Rød: ingen varme'); sw('im_cold', 'Jeg fryser'); sw('vacation', 'Ferie');
      { const e = vm.e('vacation_drop'); if (e) o += row('Ferie sænker gulvene med', numSel(h, e, '°C')); }
      for (const s2 of vm.sources.filter((x) => x.kind === 'hydronic')) {
        for (const [k, n] of [['thermostat_control', 'Varmemodel styrer termostaterne'], ['circulation_stop', 'Cirkulation efter stop'], ['bath_now', 'Bad nu'], ['loop_pump_test', 'Test gulvkredsens pumpe (1 time)'], ['loop_pump_off_test', 'Sluk gulvkredsens pumpe (test, 1 time)']]) {
          const e = s2.e(k); const x = st(h, e); if (!x) continue; const u = (x.attributes || {}).until;
          o += row(n, `<button class="tg2${x.state === 'on' ? ' on' : ''}" data-act="${esc(e)}">${x.state === 'on' ? 'on' : 'off'}</button>${x.state === 'on' && u ? ` <span class="mut sm">til ${esc(when(u))}</span>` : ''}`);
        }
        const cs2 = st(h, s2.e('circulation_stopped'));
        if (cs2) { const ca2 = cs2.attributes || {}; o += row('Cirkulation', cs2.state === 'on' ? `stoppet ${when(ca2.stoppet_kl)} – pumpen står` : (ca2.slukket_siden ? `cirkulerer siden ${when(ca2.slukket_siden)}${ca2.fordeler_dt != null ? ` · fordeler ΔT ${fmt(ca2.fordeler_dt, 1)} °C` : ''}` : 'varmepumpen varmer'));
          const th = (ca2.termostater || []).filter((x) => x['mål'] != null);
          if (th.length) o += row('Termostaterne', th.map((x) => `${esc(x.rum)} ${fmt(x['står'], 1)}${Math.abs((x['står'] ?? -99) - x['mål']) >= 0.25 ? ` → ${fmt(x['mål'], 1)}` : ''} °C${x['åben'] ? ' (altid åben)' : ''}`).join(' · ')); }
      }
      for (const [k, n, u] of [['thermostat_open', 'Termostaterne sættes over gulvet med, når varmepumpen er off', '°C'], ['circulation_stop_dt', 'Cirkulation slut under fordelerens ΔT', '°C'],
        ['circulation_stop_min', 'Cirkulation slut efter lav ΔT i', 'min'], ['circulation_max_h', 'Cirkulation højst', 't'], ['dhw_boost_hours', 'Bad nu gælder højst', 't']]) { const e = vm.e(k); if (e) o += row(n, numSel(h, e, u)); }
      o += '</div>';
      o += '<div class="h2">Planens indstillinger</div><div class="grid">';
      const pe = vm.e('priority'); if (st(h, pe)) o += row('Prioritet', `<select data-svc="select.select_option" data-eid="${esc(pe)}">${((st(h, pe).attributes || {}).options || []).map((x) => `<option value="${esc(x)}"${x === st(h, pe).state ? ' selected' : ''}>${esc(OPT_NAMES[x] || x)}</option>`).join('')}</select>`);
      for (const [k, n, u] of [['max_pause', 'Længst uden varme (derefter nødvarme)', 't'], ['comfort_offset', 'Rum må svinge over gulvet med', '°C'], ['boost_delta', 'Jeg fryser hæver med', '°C'],
        ['boost_hours', 'Jeg fryser gælder højst', 't'], ['red_allowance', 'Må gå under gulvet i røde timer med', '°C'], ['economy', 'Økonomi: må gå under gulvet i røde timer med', '°C'], ['dear_allowance', 'Økonomi: må gå under gulvet i dyre timer med', '°C'], ['cold_caution', 'Ekstra varmetab, når det er koldere end målt', '%']]) {
        const e = vm.e(k); o += row(n, e ? numSel(h, e, u) : '–');
      }
      // Hvad de to tal for »under gulvet« giver tilsammen – de lægges ikke sammen (0.45.0)
      const prio = (st(h, pe) || {}).state; const eco = num((st(h, vm.e('economy')) || {}).state) || 0; const red = num((st(h, vm.e('red_allowance')) || {}).state) || 0;
      const ecoNow = prio === 'economy' ? eco : 0;
      o += `</div><div class="sm mut" style="margin-top:6px">Lige nu må rummene gå ${fmt(Math.max(ecoNow, red), 1)} °C under gulvet i røde timer – ellers holdes gulvet. `
        + 'I røde timer gælder det største af de to tal – de lægges ikke sammen. Økonomi-tallet gælder kun på prioriteten økonomi. '
        + 'En luft-luft-kilde kan have sit eget tal på sin egen fane.';
      return o + '</div>';
    }
  }

  // ------------------------------------------------------------------ anlæg
  const ACSS = `
  .band{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:6px;font-size:14px;line-height:1.35}
  .b{background:var(--secondary-background-color);border:1px solid var(--divider-color);border-radius:10px;padding:7px 12px}
  .zb{color:#fff;font-weight:700}.zb .z{font-size:16px}.zb .sub{font-weight:500;font-size:13px;opacity:.95}
  .afv{flex:1 1 240px}.zn{flex:1 1 380px}.note{flex:1 1 220px}
  .zl{display:grid;grid-template-columns:86px 1fr;align-items:center;column-gap:8px;margin-top:3px}
  .zr{display:flex;gap:1px;height:13px;touch-action:pan-y;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}.zr.v{height:8px}.zr i{flex:1;border-radius:2px}
  ha-card{position:relative}.vmtip{position:absolute;z-index:9;display:none;pointer-events:none;max-width:min(320px,90%);background:var(--card-background-color,#1c1c1c);color:var(--primary-text-color,#e1e1e1);border:1px solid var(--divider-color,#8886);border-radius:8px;padding:5px 9px;font-size:13px;line-height:1.35;box-shadow:0 3px 10px rgba(0,0,0,.35);white-space:normal}
  .zr i.p{filter:saturate(.35) brightness(.85)}.zr i.n{outline:2px solid var(--primary-text-color)}
  .zt{position:relative;height:13px;font-size:11px;color:var(--secondary-text-color)}.zt span{position:absolute;transform:translateX(-50%)}
  details summary{cursor:pointer;color:var(--secondary-text-color);font-size:12px;margin-top:4px}
  .acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
  .acts button{font:inherit;font-size:13px;font-weight:600;color:var(--primary-text-color);background:var(--card-background-color);border:2px solid var(--primary-color);border-radius:8px;padding:5px 10px;cursor:pointer}
  .acts button.on{background:${OR};border-color:${OR};color:#fff}
  svg.an{width:100%;height:auto;display:block}
  svg.an text{fill:var(--primary-text-color);font-size:15px}
  svg.an .m{fill:var(--secondary-text-color);font-size:13px}
  svg.an .c{text-anchor:middle}svg.an .r{text-anchor:end}
  svg.an .ttl{font-size:18px;font-weight:600;text-anchor:middle}
  svg.an .hdr{font-size:17px;font-weight:600}
  svg.an .box{fill:none;stroke:var(--secondary-text-color);stroke-width:2}
  svg.an .comp{fill:var(--card-background-color);stroke:var(--secondary-text-color);stroke-width:2}
  svg.an .room{fill:var(--secondary-background-color);stroke:var(--divider-color);stroke-width:1.5}
  svg.an .hot{stroke:${OR};stroke-width:5;fill:none}
  svg.an .cold{stroke:#3d9be0;stroke-width:5;fill:none}
  svg.an .idle{stroke:var(--divider-color);stroke-width:3;fill:none}
  svg.an .ovl{stroke:${OR};stroke-width:3;fill:none;stroke-dasharray:9 6}
  svg.an .air{stroke:#8fc9ef;stroke-width:3;fill:none;stroke-dasharray:4 5}
  svg.an .pill rect{fill:var(--card-background-color);stroke:var(--divider-color);stroke-width:1.5}
  svg.an .pill text{font-size:17px;font-weight:600;text-anchor:middle}
  svg.an .pill.usikker{opacity:.45}
  svg.an [data-e]{cursor:pointer}
  svg.an .sen{fill:#14a89a}svg.an .tag{fill:#fff;font-size:14px;font-weight:700;text-anchor:middle}
  svg.an .rn{font-size:17px;font-weight:600}svg.an .rt{font-size:21px;font-weight:700}
  svg.an .vt{fill:var(--secondary-text-color);font-size:13px}svg.an .rf{font-size:15px;font-weight:600}
  svg.an .rt.st{font-size:27px}svg.an .rf.st{font-size:19px}svg.an .vt.st{font-size:14px}
  svg.an .gulv{fill:var(--primary-color);cursor:pointer;text-decoration:underline dotted}
  svg.an .act{cursor:pointer}svg.an .act rect{fill:var(--card-background-color);stroke:var(--primary-color);stroke-width:2}
  svg.an .act text{font-size:14px;font-weight:600}svg.an .act.on rect{fill:${OR};stroke:${OR}}svg.an .act.on text{fill:#fff}
  svg.an .flg{fill:${RE};font-weight:800;font-size:19px}
  `;
  const TX = (x, y, s, cls = '', ex = '') => `<text x="${x}" y="${y}" class="${cls}"${ex}>${esc(s)}</text>`;
  const BOX = (x, y, w, ht, t, sub) => `<rect x="${x}" y="${y}" width="${w}" height="${ht}" rx="8" class="box"/>` + (t ? TX(x + w / 2, y + 26, t, 'ttl') : '') + (sub ? TX(x + w / 2, y + 44, sub, 'm c') : '');
  const PATH = (d, cls, a1, a0) => `<path d="${d}" class="${cls}"${a1 ? ' marker-end="url(#vmah)"' : ''}${a0 ? ' marker-start="url(#vmah)"' : ''}/>`;
  const PILL = (x, y, w, ht, s, e, o = {}) => `<g class="pill${o.cls ? ' ' + o.cls : ''}"${e ? ` data-e="${esc(e)}"` : ''}><rect x="${x - w / 2}" y="${y - ht / 2}" width="${w}" height="${ht}" rx="8"${o.bg ? ` style="fill:${o.bg};stroke:${o.bg}"` : ''}/><text x="${x}" y="${y + 6}"${o.bg ? ' style="fill:#fff"' : ''}>${esc(s)}</text></g>`;
  const SEN = (x, y, l) => `<circle cx="${x}" cy="${y}" r="14" class="sen"/>` + TX(x, y + 5, l, 'tag');
  const TEE = (x, y) => `<circle cx="${x}" cy="${y}" r="13" class="comp"/>`;

  class AnlaegCard extends Base {
    static getStubConfig() { return { buffer: false, bypass: false }; }
    constructor() {
      super();
      this.css = ACSS + PCSS + `
  .pv{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-start}.pvl{flex:1 1 300px;max-width:460px;display:flex;flex-direction:column;gap:8px;min-width:0}
  .pvr{flex:2 1 420px;min-width:0}@container (max-width:700px){.pvr{order:-1}}
  .pvh{font-weight:600;margin-bottom:4px}.pvs{font-size:15px;display:flex;align-items:center;gap:6px}.dot{width:12px;height:12px;border-radius:50%;display:inline-block}
  svg.kw{width:100%;height:auto;display:block}svg.kw text{font-size:10px;fill:var(--secondary-text-color);text-anchor:middle}
  .dbs{display:flex;gap:6px;align-items:flex-end;margin-top:8px}.db{flex:1;display:flex;flex-direction:column;align-items:center;font-size:11px}
  .db i{display:block;width:70%;background:#8fc9ef;border-radius:3px 3px 0 0;min-height:1px}
  .trs{display:flex;flex-direction:column;gap:2px;cursor:pointer}.tr{display:grid;grid-template-columns:22px minmax(120px,1.2fr) 1fr auto;gap:6px;align-items:center;font-size:12px;padding:1px 4px;border-radius:5px}
  .tr.on{background:var(--primary-color);color:#fff}.tr.mt{outline:2px dashed var(--primary-color);outline-offset:-2px}.tr.on .mut{color:#fff}.tn{font-weight:700;text-align:right}
  .tbar{height:8px;background:var(--divider-color);border-radius:4px;overflow:hidden}.tbar i{display:block;height:100%;background:${OR}}.tr.on .tbar i{background:#fff}
  .tw{white-space:nowrap;text-align:right}
  .sg{margin-top:6px}.sgh{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--secondary-text-color);margin:6px 0 2px}
  .sr{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:3px 0;font-size:13px;border-bottom:1px solid var(--divider-color)}
  .sr select,.sr input{font:inherit;font-size:13px;color:var(--primary-text-color);background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:6px;padding:3px 6px}
  .sr input[type=number]{width:70px}
  .ms{text-align:right}.ms summary{display:inline-block;margin-top:0;font-size:13px;color:var(--primary-text-color);border:1px solid var(--divider-color);border-radius:6px;padding:3px 8px}
  .ms label{display:block;padding:5px 0 1px;font-size:13px;cursor:pointer}.ms input{margin:0 6px 0 0;vertical-align:middle;border:0;padding:0}
  .tg2{font:inherit;font-size:13px;font-weight:600;border-radius:12px;padding:3px 14px;border:1px solid var(--divider-color);background:var(--card-background-color);color:var(--primary-text-color);cursor:pointer}
  .tg2.on{background:${OR};border-color:${OR};color:#fff}
  .ax{font-size:11px;fill:var(--secondary-text-color,#999)}
  .fsr{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:6px}.fsc{border:1px solid var(--divider-color);border-radius:8px;padding:4px 8px}.fsv{font-size:18px;font-weight:600}
  .pv2{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:8px;margin-top:10px;align-items:start}
  .bento{display:grid;gap:8px}
  .bt{position:relative;border-radius:12px;padding:10px 12px;background:color-mix(in srgb,var(--c) 16%,var(--card-background-color));border:1px solid color-mix(in srgb,var(--c) 45%,transparent);border-left:5px solid var(--c);min-height:118px;display:flex;flex-direction:column;gap:4px;min-width:0}
  .bh{display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap}.bn{font-weight:600;cursor:pointer}
  .bv{font-size:30px;font-weight:700;line-height:1.1;cursor:pointer;color:var(--primary-text-color)}
  .bvr{display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap}.brf{font-size:18px;font-weight:600;cursor:pointer;white-space:nowrap}
  .sp{width:100%;height:44px;display:block}.spm{fill:none;stroke-width:2.2}.spc{fill:none;stroke-width:2.2;stroke-dasharray:4 3;opacity:.85}
  .spf{stroke:var(--secondary-text-color);stroke-width:1;stroke-dasharray:2 3;opacity:.7}.spn{stroke:var(--divider-color);stroke-width:1}
  .bf{display:flex;justify-content:space-between;gap:6px;font-size:12px;color:var(--secondary-text-color);margin-top:auto;flex-wrap:wrap}
  .gl2{color:var(--primary-color);cursor:pointer;text-decoration:underline dotted}
  .uchip{font-size:12px;font-weight:600;border-radius:12px;padding:2px 9px;background:#9aa0a6;color:#fff;cursor:pointer;white-space:nowrap}
  .uchip.heat{background:${OR}}.uchip.defrost{background:${BL}}.fan{display:inline-block;margin-right:4px}
  .fan.spin{animation:vmspin 1.6s linear infinite}@keyframes vmspin{to{transform:rotate(360deg)}}
  .bleg{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.grad{width:120px;height:10px;border-radius:5px;background:linear-gradient(90deg,hsl(212 62% 52%),hsl(150 62% 52%),hsl(140 62% 52%),hsl(42 62% 52%),hsl(4 62% 52%))}
  @container (max-width:640px){.bento{grid-template-columns:1fr 1fr !important}.bt{grid-column:auto !important;grid-row:auto !important}}
  :host{container-type:inline-size}`;
      this._ro = new ResizeObserver(() => { const w = this.clientWidth; if (w && (w < 700) !== this._tall) { this._tall = w < 700; this._draw(); } });
    }
    connectedCallback() { this._ro.observe(this); }
    disconnectedCallback() { this._ro.disconnect(); }
    sc(name) { return (this._c.sources || {})[name] || {}; }
    // Knapperne: kortets egne + »Test pumpe« (0.62.1), når Varmemodel har kontakten til gulvkredsens pumpe
    acts(h, vm, c) {
      const out = [...(c.actions || [])];
      const hyd = vm && vm.sources.find((x) => x.kind === 'hydronic');
      const e = hyd ? hyd.e('loop_pump_test') : null;
      if (e && st(h, e) && !out.some((a) => a.entity === e)) out.push({ entity: e, name: `Test ${(this.sc(hyd.name).pump_name || 'pumpe').toLowerCase()}` });
      // 0.65.0: og »Sluk pumpe« – forsøg med varmepumpens egen pumpe alene (slår sig selv fra efter en time)
      const eo = hyd ? hyd.e('loop_pump_off_test') : null;
      if (eo && st(h, eo) && !out.some((a) => a.entity === eo)) out.push({ entity: eo, name: `Sluk ${(this.sc(hyd.name).pump_name || 'pumpe').toLowerCase()}` });
      return out;
    }
    body(h, vm) {
      // source: én varmekilde pr. visning (fx én pr. etage) – kun den kilde, dens rum, plan og afvigelser
      if (this._c.source) {
        const sources = vm.sources.filter((s) => s.name === this._c.source);
        if (!sources.length) return `<div class="mut">Varmekilden »${esc(this._c.source)}« findes ikke</div>`;
        this._all = vm.sources;
        vm = { ...vm, sources, rooms: sources.flatMap((s) => s.rooms), plan: sources[0].plan };
      }
      const main = vm.sources.find((s) => s.kind === 'hydronic') || null;
      const air = vm.sources.filter((s) => s.kind !== 'hydronic');
      const D = this.data(h, vm, main);
      if (!main && air.length === 1) return this.band(h, vm, main, D) + this.airView(h, vm, air[0]);
      this._fs = main ? at(h, main.e('command')).flow_search || null : null;
      return this.band(h, vm, main, D) + this.svg(h, vm, main, air, D) + this.flowPanel(h, main, vm);
    }
    data(h, vm, main) {
      const D = { outdoor: (at(h, vm.status)['følere'] || {}).ude || null, out24: vm.e ? vm.e('outdoor_24h') || null : null, f: {}, cfg: {}, pa: {}, pst: 'unknown' };
      if (!main) return D;
      const f = sensorsOf(h, main), cfg = this.sc(main.name), pa = at(h, main.plan);
      const pst = (st(h, main.plan) || {}).state || 'unknown';
      const flow = sv(h, f.flow_temp), ret = sv(h, f.return_temp);
      const comp = st(h, f.compressor); const compOn = !!comp && comp.state === 'on';
      // Stabil drift tælles fra kompressorens rigtige start (Varmemodel læser den i historikken), ikke fra last_changed,
      // som en genstart af HA nulstiller – medmindre kompressoren er skiftet efter Varmemodels seneste tjek
      const cmdA = at(h, main.e('command'));
      const lc = comp ? Date.parse(comp.last_changed) : NaN, cs = cmdA.compressor_on_since ? Date.parse(cmdA.compressor_on_since) : NaN;
      const cc = cmdA.compressor_checked ? Date.parse(cmdA.compressor_checked) : NaN;
      const runStart = !isNaN(cs) && !isNaN(cc) && lc <= cc ? Math.min(cs, lc) : lc;
      const onMin = compOn ? (Date.now() - runStart) / 60e3 : 0;
      const defr = isOn(h, f.defrost), dhw = isOn(h, f.dhw);
      const clim = cfg.climate ? st(h, cfg.climate) : null;
      const hpE = cfg.heat_power || main.e('heat_flow_power');  // varmeeffekten: kortets valg, ellers Varmemodels egen (0.53.0)
      const hpk = kW(h, hpE), ep = kW(h, cfg.el_power);
      const steady = compOn && onMin >= 10 && !defr && !dhw && hpk !== null && ep !== null && ep > 0.15;
      const live = steady ? hpk / ep : null;
      const sa = at(h, main.e('cop_steady')); const tout = sv(h, D.outdoor);
      // modellens COP lige nu: effektens virkning er kurven over el-effekten (0.76.0) – en ældre model har et led pr. kW varme
      const exp = steady && num(sa.a) !== null && tout !== null && flow !== null
        ? sa.a + sa.b * tout + sa.c * flow + ((sa.knots || []).length ? curveAt(sa.knots, ep) : (num(sa.d) || 0) * hpk) : null;
      this._low = this._low || {};
      if (live !== null && exp !== null && live < exp - 0.5) this._low[main.name] = this._low[main.name] || Date.now(); else delete this._low[main.name];
      const lowMin = this._low[main.name] ? (Date.now() - this._low[main.name]) / 60e3 : 0;
      const planHeat = pst === 'heat', actHeat = compOn && !dhw;
      // varmt vand er ikke en afvigelse: rumvarmen holder pause, mens tanken varmes (planen regner med det)
      // Måles mod den anbefalede styring (med dens mindste tænd- og sluktid), ikke mod planens time: at Varmemodel selv holder
      // varmepumpen tændt i mindst 60 min., er ikke en afvigelse (0.44.0)
      const cmdS = st(h, main.e('command')); const wantHeat = cmdS && (cmdS.state === 'heat' || cmdS.state === 'off') ? cmdS.state === 'heat' : planHeat;
      const differs = pst !== 'unknown' && !dhw && (wantHeat !== actHeat);
      const pumpOn = cfg.pump_running ? isOn(h, cfg.pump_running) : null;
      const bal = compOn && onMin >= 15 && !defr && !dhw && pumpOn !== false;
      // Rørfølerne A–D: kortets egne valg, ellers Varmemodels rørfølere (holdt over korte udfald, 0.51.0)
      const pipe = { a: cfg.a || main.e('pipe_hp_out') || null, b: cfg.b || main.e('pipe_loop_supply') || null,
        c: cfg.c || main.e('pipe_loop_return') || null, d: cfg.d || main.e('pipe_hp_in') || null };
      Object.assign(D, { f, cfg, pa, pst, flow, ret, compOn, onMin, defr, dhw, clim, hpk, ep, steady, live, exp, lowMin, differs, pumpOn, bal, pipe,
        A_: sv(h, pipe.a), B_: sv(h, pipe.b), C_: sv(h, pipe.c), D_: sv(h, pipe.d) });
      return D;
    }
    band(h, vm, main, D) {
      const c = this._c, pa = D.pa, pst = D.pst;
      const z = c.zone ? (st(h, c.zone) || {}).state || '' : ''; const zl = z.toLowerCase();
      const zc = !z ? null : zl.startsWith('r') ? RE : zl.startsWith('gu') || zl.startsWith('y') ? YE : zl.startsWith('g') ? GR : '#6b7278';
      const ico = zc === RE ? '🔴' : zc === YE ? '🟡' : zc === GR ? '🟢' : '';
      const price = c.price ? sv(h, c.price) : num(pa.price);
      const air0 = !main ? vm.sources[0] : null;
      let plan = main ? `${PS[pst] || pst}` : air0 ? this.airPlan(h, air0).replace(/^plan: /, '') : 'ingen varmekilde';
      if (pst === 'heat') plan += ` ${fmt(pa.heat_kw)} kW` + (pa.flow != null ? ` · fremløb ${fmt(pa.flow, 1)} °C` : '') + (pa.next_off ? ` · stop ${when(pa.next_off)}` : '');
      else if (pa.next_on) plan += ` · start ${when(pa.next_on)}`;
      const why = main || air0 ? pauseText(h, main || air0, price) : '';
      if (why) plan += ` · ${why}`;
      if (pa.boost) plan += ' · jeg fryser' + (pa.boost_until && pa.boost_until !== 'udløbet' ? ` til ${when(pa.boost_until)}` : '');
      const flags = (c.flags || []).filter((x) => (st(h, x.entity) || {}).state === String(x.state ?? 'on')).map((x) => x.text || x.entity);
      const ce = main && main.e('command'); const cs = st(h, ce);
      if (cs && cs.state !== 'unknown' && (cs.state === 'heat') !== (pst === 'heat')) plan += ` · styring: ${cs.state === 'heat' ? 'on' : 'off'}${cs.attributes.bound_until ? ` til ${when(cs.attributes.bound_until)}` : ''} (${cs.attributes.reason || ''})`;
      const bg = zc || 'var(--primary-color)';
      const zDa = { green: 'grøn', yellow: 'gul', red: 'rød' }[zl] || z;
      const zone = `<div class="b zb" style="background:${bg};border-color:${bg}"><div class="z">${z ? `${ico} ${esc(zDa.toUpperCase())} · ` : ''}${fmt(price, 2)} kr/kWh el</div>`
        + `<div class="sub">Plan: ${esc(plan)}${this.dry(h, vm) ? ' (styrer ikke endnu)' : ''}${flags.length ? ' · ' + esc(flags.join(' · ')) : ''}</div></div>`;
      // Noter i båndet: kortets valg, ellers Varmemodels udluftningsråd (0.53.0)
      const airE = vm.e('airing');
      const notes = (c.notes || (airE ? [{ entity: airE, attribute: 'tekst' }] : [])).map((n) => { const v = n.attribute ? at(h, n.entity)[n.attribute] : (st(h, n.entity) || {}).state; return v ? `<div>${esc(v).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')}</div>` : ''; }).join('');
      // Bred skærm med vandbåren kilde: knapperne står i diagrammets øverste række (se wideSvg)
      const svgActs = !!main && !(this._tall ?? ((this.clientWidth || 1000) < 700));
      const acts = svgActs ? '' : this.acts(h, vm, c).map((a) => {
        const s = st(h, a.entity); const on = !!s && s.state === 'on';
        // »siden« kun for husets egne kontakter – Varmemodels egne får ny tid ved hver genindlæsning; dens kontakter med
        // udløb viser i stedet »til« (0.62.1)
        const since = on && (h.entities[a.entity] || {}).platform !== 'varmemodel';
        const until = on && !since && (s.attributes || {}).until ? ' · til ' + when(s.attributes.until).replace(/^.*kl\. /, '') : '';
        return `<button class="${on ? 'on' : ''}" data-act="${esc(a.entity)}">${esc(a.name || a.entity)}${since ? ' · siden ' + new Date(s.last_changed).toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' }) : until}</button>`;
      }).join('');
      return `<div class="band">${zone}<div class="b zn">${this.timeline(h, vm)}</div><div class="b afv">${this.alerts(h, vm, D)}</div>`
        + `${notes ? `<div class="b note">${notes}</div>` : ''}${acts ? `<div class="acts">${acts}</div>` : ''}</div>`;
    }
    timeline(h, vm) {
      const hyd = vm.sources.filter((s) => s.kind === 'hydronic'); const air = vm.sources.filter((s) => s.kind !== 'hydronic');
      if (!hyd.length && !air.length) return '<span class="mut">Ingen plan (ingen varmekilde)</span>';
      const pa0 = at(h, (hyd[0] || air[0]).plan);
      const P = {};
      for (const p of pa0.history || []) P[Date.parse(p.t)] = { price: p.price, blocked: p.blocked };
      for (const p of pa0.plan || []) P[Date.parse(p.t)] = p;
      const keys = Object.keys(P).map(Number);
      if (!keys.length) return '<span class="mut">Ingen plan endnu</span>';
      const pr = keys.map((k) => P[k].price).filter((x) => x != null).sort((a, b) => a - b);
      const q1 = pr[Math.floor(pr.length / 3)], q2 = pr[Math.floor((2 * pr.length) / 3)];
      // Husets zone pr. time (0.52.0): samme zone som boksen øverst og planen – billigste tredjedel af hvert døgn grøn,
      // dyreste rød (og over prisloftet). Før farvede strimlen selv efter tredjedele af alle viste priser (i dag og i morgen
      // tilsammen), så en billig morgendag gjorde aftenens grønne timer gule. Uden husets zone: den gamle regel
      const ZN = zoneHours(h, this._c.zone || vm.e('price_zone'));
      const ZC = { g: [GR, 'grøn'], y: [YE, 'gul'], r: [RE, 'rød'] };
      // Nuancer (0.78.5, brugeren 7/12-2026: »så jeg kan se hvor de er billigst og dyrest«): inden for hver farve er den
      // billigste time lysest og den dyreste mørkest – regnet over de timer, strimlen viser
      const grp = (k) => (P[k].blocked ? 'r' : ZN[k] || (P[k].price <= q1 ? 'g' : P[k].price <= q2 ? 'y' : 'r'));
      const span = {};
      for (const k of keys) { const x = P[k].price; if (x == null) continue; const g = grp(k); const s0 = span[g] || (span[g] = [x, x]); s0[0] = Math.min(s0[0], x); s0[1] = Math.max(s0[1], x); }
      const shade = (c, g, x) => {
        const s0 = span[g]; if (!s0 || x == null || s0[1] - s0[0] < 0.01) return c;
        const f = (x - s0[0]) / (s0[1] - s0[0]);  // 0 = billigst i farven, 1 = dyrest
        return f < 0.5 ? `color-mix(in srgb, ${c}, #fff ${Math.round((0.5 - f) * 80)}%)` : `color-mix(in srgb, ${c}, #000 ${Math.round((f - 0.5) * 70)}%)`;
      };
      // Vandbårne kilder i kW varme; luft-luft-kilder i kW el (deres varme måles ikke)
      const HM = [...hyd, ...air].map((s) => {
        const a = at(h, s.plan); const m = {}; const isAir = s.kind !== 'hydronic';
        for (const p of a.history || []) m[Date.parse(p.t)] = p.plan;
        const pre = {};
        for (const p of a.plan || []) { m[Date.parse(p.t)] = isAir ? (p.el_kw ?? p.heat_kw) : p.heat_kw; if (p.preload) pre[Date.parse(p.t)] = p.preload; }
        return { s, m, pre, unit: isAir ? 'kW el' : 'kW varme', none: !(a.plan || []).length, mx: Math.max(isAir ? 0.1 : 1, ...Object.values(m).filter((x) => x != null)) };
      });
      const d0 = new Date(); d0.setHours(0, 0, 0, 0); const nowH = new Date(); nowH.setMinutes(0, 0, 0); const nk = nowH.getTime();
      const cells = (day, fn) => { let o = ''; for (let i = 0; i < 24; i++) { const t = new Date(day); t.setHours(i); const k = t.getTime(); o += fn(k, i, (k < nk ? 'p' : '') + (k === nk ? ' n' : '')); } return o; };
      const pc = priceCapParts(h, vm);
      let rows = (pc.sel || pc.next || pc.over) ? `<div class="sr sm" style="margin:0 0 4px;gap:6px;flex-wrap:wrap;align-items:center">${pc.sel ? `<span>Prisloft ${pc.sel}</span>` : ''}${pc.next ? `<span>· næste: <b>${esc(pc.next)}</b></span>` : ''}${pc.over ? `<span>· ${pc.over}</span>` : ''}</div>` : '';
      for (let dd = 0; dd < 3; dd++) {
        const day = new Date(d0); day.setDate(day.getDate() + dd); const s0 = day.getTime(), s1 = s0 + 864e5;
        if (!keys.some((k) => k >= s0 && k < s1)) continue;
        const lbl = dd === 0 ? 'I dag' : dd === 1 ? 'I morgen' : day.toLocaleDateString('da-DK', { weekday: 'long' });
        rows += `<div class="zl"><span>${lbl} · pris</span><div class="zr">${cells(day, (k, i, cl) => {
          const p = P[k]; const z = ZC[ZN[k]];
          const col = !p ? 'var(--divider-color)' : shade(p.blocked ? RE : z ? z[0] : p.price <= q1 ? GR : p.price <= q2 ? YE : OR, grp(k), p.price);
          return `<i class="${cl}" style="background:${col}" title="${hh(i)}:00 · ${p ? fmt(p.price, 2) + ' kr/kWh el' + (z ? ` · ${z[1]}` : '') + (p.blocked ? ' · blokeret' : '') : 'ingen pris'}"></i>`;
        })}</div></div>`;
        for (const x of HM) {
          if (x.none) { rows += `<div class="zl"><span class="mut sm">↳ ${esc(x.s.name)}</span><span class="mut sm">ingen plan endnu</span></div>`; continue; }
          rows += `<div class="zl"><span class="mut sm">↳ ${esc(x.s.name)}</span><div class="zr v">${cells(day, (k, i, cl) => {
            const v = x.m[k]; const pv = x.pre[k];
            const bg = pv ? `repeating-linear-gradient(135deg,${PU} 0 4px,${OR} 4px 8px)` : v ? OR : 'var(--divider-color)';
            return `<i class="${cl}" style="background:${bg};${v ? `opacity:${(0.35 + (0.65 * v) / x.mx).toFixed(2)}` : ''}" title="${hh(i)}:00 · ${v ? fmt(v) + ' ' + x.unit : 'ingen varme'}${pv ? ` · opvarmning før rød` : ''}"></i>`;
          })}</div></div>`;
        }
      }
      const pre = HM.map((x) => [x.s, preText(h, x.s)]).filter(([, t]) => t);
      if (pre.length) rows += `<div class="zl"><span></span><span class="sm"><span class="sw" style="background:repeating-linear-gradient(135deg,${PU} 0 4px,${OR} 4px 8px)"></span>${pre.map(([x, t]) => `${esc(x.name)}: ${esc(t)}`).join(' · ')}</span></div>`;
      rows += `<div class="zl"><span></span><div class="zt">${[0, 6, 12, 18, 24].map((x) => `<span style="left:${(x / 24) * 100}%">${hh(x)}</span>`).join('')}</div></div>`;
      const pa = pa0;
      return rows + `<details id="vmzd"><summary>planens begrundelse og farverne ▾</summary><div class="sm" style="margin-top:4px">${esc(da(pa.reason || ''))}<br>`
        + (hyd[0] ? `Behov ${fmt(pa.demand_kwh, 0)} kWh varme · plan ${fmt(pa.heat_kwh, 0)} kWh varme · ${fmt(pa.el_kwh, 0)} kWh el` : `Plan ${fmt(pa.el_kwh, 0)} kWh el`) + ` · ca. ${fmt(pa.cost_kr, 0)} kr over ${pa.horizon_h ?? '–'} timer<br>`
        + `Rum må svinge ${fmt(pa.comfort_offset)} °C over gulvet (forvarmes højst så meget før rød) · ${allowTxt(pa)}${pa.max_pause != null ? ` · maks. pause ${pa.max_pause} timer` : ''}<br>`
        + (() => { if (!hyd[0]) return ''; const ca = at(h, hyd[0].e('command')); return ca.reason !== undefined ? `Anbefalet styring: ${esc(ca.reason)} · i dag ${ca.written_today ?? ca.writes_today ?? 0} skrivninger til varmepumpen og ${ca.switches_today ?? 0} tænd/sluk (højst 8)<br>` : ''; })()
        + `Frisk plan i dag: ${fmt(pa.fresh_pct_today, 0)} % af kvartererne<br>`
        + `Nuancer: inden for hver farve er den billigste time lysest og den dyreste mørkest${['g', 'y', 'r'].filter((g) => span[g]).map((g) => ` · ${ZC[g][1]} ${fmt(span[g][0], 2)}–${fmt(span[g][1], 2)} kr`).join('')}<br><span class="mut">${esc(pc.how)}</span></div></details>`;
    }
    alerts(h, vm, D) {
      const w = []; const now = Date.now();
      const sa = at(h, vm.status); const sst = (st(h, vm.status) || {}).state;
      if (!['ok', 'frozen'].includes(sst)) w.push([sst === 'partial' ? 'ℹ️' : '❗', `Varmemodel: ${STATUS[sst] || sst || 'mangler'}${sa.note ? ' – ' + sa.note : ''}`]);
      // Hvad mangler, og hvornår ventes det (0.48.0): tallene, der endnu ikke kunne regnes ud, og rummenes sol
      for (const x of sa.venter || []) {
        const navn = WAIT_NAMES[x.tal] || x.tal;
        const har = x.har == null ? (x.mangler || 'mangler data')
          : x.enhed === '% af timerne' ? `vejrdata i ${x.har} % af timerne (kræver over ${x.af} %)` : `${x.har} af ${x.af} ${x.enhed}`;
        w.push(['ℹ️', `Mangler: ${navn}${x.rum ? ` (${x.rum} rum)` : ''} – ${har}${x.ventes ? ` – ventes ${when(x.ventes)}` : ''}`]);
      }
      // Luft-luft brugte mere end normalt for udetemperaturen i går (0.49.0): planens tal står ved siden af
      for (const s of vm.sources.filter((x) => x.kind !== 'hydronic')) {
        const ya = at(h, s.e('el_yesterday'));
        if (ya.afvigelse_pct != null && ya.afvigelse_pct > 30) {
          w.push(['⚠️', `${s.name} brugte ${fmt(sv(h, s.e('el_yesterday')), 1)} kWh el i går – normalt ved ${fmt(ya.ude_snit)} °C ude er ${fmt(ya.normalt, 1)} (+${fmt(ya.afvigelse_pct, 0)} %)`
            + (ya.planlagt != null ? `. Planen lagde ${fmt(ya.planlagt, 1)} kWh el.` : '.')]);
        }
      }
      const lc = sa.seneste_kalibrering ? Date.parse(sa.seneste_kalibrering) : 0;
      if (!lc || now - lc > 26 * 3600e3) w.push(['❗', 'Varmemodel er ikke kalibreret i 26 timer']);
      for (const s of vm.sources.filter((x) => x.kind === 'hydronic')) {
        const a = at(h, s.plan); const up = a.updated ? Date.parse(a.updated) : 0;
        if (!up || now - up > 30 * 60e3) w.push(['❗', `${s.name}: planen er over 30 min. gammel`]);
        if (a.inputs_ok === false) w.push(['❗', `${s.name}: planen mangler ${(a.missing || []).join(', ')}`]);
        // Priskilden afviger fra de kendte priser (fx uden tariffer lige efter en genstart): planen holder de kendte (0.45.0)
        if (a.pris_holdt) w.push(['ℹ️', `Priskilden afviger ${fmt(a.pris_holdt.afvigelse_pct, 0)} % fra de kendte priser – planen bruger de sidst kendte, til kilden er på plads (højst 30 min.)`]);
        if (a.safety) w.push(['❗', `${s.name}: nødplan uden priser`]);
        if (a.flow_raise) w.push(['ℹ️', `${s.name}: fremløbsgrænsen er hævet ${fmt(a.flow_raise, 0)} °C, fordi modellen forudser, at rummene ellers kommer under gulvet`]);
        const fb = a.flow_boost;
        if (fb && fb.rum && fb.rum.length) w.push(['⚠️', `Fremløb for lavt: ${fb.rum.join(', ')} har kaldt på varme i over 6 timer og er under gulvet og under det forventede – fremløbsgrænsen er hævet ${fmt(fb.grader, 0)} °C`]);
        else if (fb && fb.grader > 0) w.push(['ℹ️', `${s.name}: fremløbsgrænsen er stadig hævet ${fmt(fb.grader, 0)} °C (reserve) og sænkes 1 °C pr. 6 timer`]);
        if ((a.rooms_held || []).length) w.push(['⚠️', `${s.name}: bruger sidst kendte temperatur for ${a.rooms_held.join(', ')} (føleren svarer ikke)`]);
        for (const [r, e] of Object.entries(a.rooms_estimated || {})) w.push(['❗', `Mangler data: ${r} har ikke målt siden ${whenM(e['sidste_måling'])} (${e.minutter} min.) – planen bruger forudsigelsen ≈${fmt(e['forudsagt'])} °C. Tjek føleren.`]);
        if ((a.rooms_skipped || []).length) w.push(['❗', `${s.name}: ${a.rooms_skipped.join(', ')} er ikke med i planen (føler eller rummodel mangler)`]);
        const ca = at(h, s.e('command')); if (ca.within_limits === false) w.push(['⚠️', `${s.name}: styringen har i dag ${ca.switches_today} tænd/sluk (grænse 8)`]);
      }
      // Retningen afgør forklaringen: koldere end ventet = varme der slipper ud; varmere = varme der kommer udefra.
      // (0.93.1) For hver varmekilde kun dens egne rum – planens tjek rummer alle husets rum, så 1. sals rum stod på
      // luft-vand-fanen og manglede på luft-luft-fanen
      for (const s of vm.sources) {
        const own = new Set((s.rooms || []).map((r) => r.name));
        for (const [r, k] of Object.entries(at(h, s.plan).rooms_check || {})) {
          if (!k.flag || !own.has(r)) continue;
          const base = `${r}: ${fmt(k['målt'])} °C, ventet ${fmt(k.ventet)} °C`;
          if (k.status === 'under') w.push(['❗', `${base} – koldere end ventet: åben dør eller vindue?`]);
          else w.push(['ℹ️', `${base} – varmere end ventet: ekstra varme fra sol, mennesker, et bad eller en varmekilde uden om planen`]);
        }
      }
      if (D.lowMin >= 30) w.push(['⚠️', `COP ${fmt(D.live, 2)} mod forventet ${fmt(D.exp, 2)} i ${Math.round(D.lowMin)} min.`]);
      // Står gulvkredsen (alle telestater lukket), kan varmen ikke komme ud – så er det ikke varmepumpen, der ikke følger planen
      const hyd0 = vm.sources.find((x) => x.kind === 'hydronic'); const lpE = hyd0 ? hyd0.e('loop_pump_running') : null; const loopOff = lpE ? (st(h, lpE) || {}).state === 'off' : D.pumpOn === false;
      if (D.differs && !this.dry(h, vm)) w.push(loopOff ? ['⏸', 'Gulvkredsen står – alle telestater er lukket, rummene er varme nok'] : ['⚠️', 'Varmepumpen følger ikke planen']);
      const ids = [...Object.entries(D.f).filter(([k, v]) => typeof v === 'string' && v.includes('.') && !k.endsWith('_attribute')).map(([, v]) => v),
        D.outdoor, ...vm.rooms.map((r) => at(h, r.model)['temperaturføler'])].filter(Boolean);
      // Datapunkter væk i over 30 min. står for sig (»Mangler data«); resten under »Svarer ikke«
      const md = at(h, vm.e('missing_data')); const out = md['udeføler'];
      if (out) w.push(['❗', `Mangler data: udeføleren har ikke målt ${out['sidste_måling'] ? 'siden ' + whenM(out['sidste_måling']) : 'endnu'} – planen bruger ${out.bruger}. Tjek føleren.`]);
      for (const [r, x] of Object.entries(md.rum || {})) if (x['forudsagt'] === null || x['forudsagt'] === undefined) w.push(['❗', `Mangler data: ${r} har ikke målt ${x['sidste_måling'] ? 'siden ' + whenM(x['sidste_måling']) : 'endnu'} og kan ikke forudsiges – rummet er ude af planen. Tjek føleren.`]);
      const known = new Set([...Object.values(md.rum || {}).map((x) => x['føler']), out && out['føler']].filter(Boolean));
      const bad = [...new Set(ids)].filter((e) => { const s = st(h, e); return !known.has(e) && (!s || ['unavailable', 'unknown'].includes(s.state)); });
      if (bad.length) w.push(['❗', 'Svarer ikke: ' + bad.map((e) => (at(h, e).friendly_name || e)).join(', ')]);
      // Egne advarsler: `state` (præcis tilstand, standard 'on') eller `not` (alt andet end de nævnte tilstande); {state} i teksten
      for (const x of this._c.alerts || []) {
        const s = st(h, x.entity); if (!s) continue;
        const hit = x.not !== undefined ? ![].concat(x.not, ['unavailable', 'unknown']).map(String).includes(s.state) : s.state === String(x.state ?? 'on');
        if (hit) w.push([x.icon || '⚠️', String(x.text || x.entity).replace('{state}', s.state)]);
      }
      return w.length ? w.map(([i, t]) => `<div>${i} ${esc(t)}</div>`).join('') : '<div>✅ Ingen afvigelser</div>';
    }
    pills(h, D, main) {
      const p = {}; if (!main) return p;
      const f = D.f, cfg = D.cfg, pa = D.pa;
      let s0, bg = null;
      if (D.clim && D.clim.state === 'off') s0 = 'off';
      else if (D.defr) { s0 = '❄ afrimer'; bg = BL; }
      else if (D.dhw) s0 = 'varmt vand';
      else s0 = (D.compOn ? 'on' : 'pause');
      p.status = [s0, cfg.climate || f.compressor, { bg }];
      const fsq = at(h, main.e('command')).flow_search;
      p.plan = fsq ? (fsq.slukket ? (fsq.næste_start ? `starter kl. ${fsq.næste_start} ved ca. ${fmt(fsq.mål, 0)} °C` : `starter ved ca. ${fmt(fsq.mål, 0)} °C, når planen varmer`)
        : `søger laveste · mål ${fmt(fsq.mål, 0)} °C · loft ${fmt(fsq.loft, 0)} °C`)
        : `plan: ${PS[D.pst] || D.pst}${D.pst === 'heat' && pa.flow != null ? ` · fremløb ${fmt(pa.flow, 1)} °C` : ''}`;
      p.ind = [`ind ${fmt(D.ret)} °C`, f.return_temp];
      // Målet, der faktisk står i varmepumpen (fremløbsmålet), ikke planens
      const tgE = f.flow_target, tg = tgE ? (tgE.startsWith('climate.') ? at(h, tgE).temperature : sv(h, tgE)) : null;
      const running = !(D.clim && D.clim.state === 'off');
      const fsx = at(h, main.e('command')).flow_search;
      const mål = tg != null && (fsx || running) ? fmt(tg, 0) : (D.pst === 'heat' && pa.flow != null ? fmt(pa.flow) : null);
      p.ud = [`ud ${fmt(D.flow)} °C${mål != null ? ' · mål ' + mål : ''}`, tgE || f.flow_temp];
      p.cop = [D.steady ? `${fmt(D.hpk)} kW · COP ${fmt(D.live)} (forv. ${fmt(D.exp)})` : `${fmt(D.hpk)} kW · COP –`, cfg.heat_power || main.e('heat_flow_power') || f.heat_energy, { bg: D.lowMin >= 30 ? YE : null }];
      const fr = sv(h, cfg.flow_rate);
      p.flow = [`${fr === null ? '–' : fmt(fr)} L/min · ΔT ${D.flow !== null && D.ret !== null ? fmt(D.flow - D.ret) : '–'} K`, cfg.flow_rate || f.flow_temp];
      p.tank = cfg.tank ? [`${fmt(sv(h, cfg.tank))} °C`, cfg.tank] : null;
      p.vv = [D.dhw ? 'on' : 'off', f.dhw];
      // Én kilde: Varmemodels »COP i dag« (5-minutters portioner siden midnat)
      const ct = main.e('cop_today'), ca = at(h, ct);
      p.vdag = [fmt(num(ca.kwh_varme)), ct]; p.edag = [fmt(num(ca.kwh_el)), ct];
      p.copd = [fmt(sv(h, ct), 2), ct];
      p.igaar = `i dag u. varmt vand ${fmt(num(ca.cop_uden_varmt_vand), 2)} · stabil drift ${fmt(num(ca.cop_stabil_drift), 2)}`;
      // 0.59.0/0.59.1: tre COP'er uden varmt vand – hver med sit navn; energimålerens tal står med »sidst kl.«, når det er gammelt
      const cc = ca.cop_sammenligning || {}, cd = cc.i_dag || cc.i_går;
      if (cd) {
        const cv = (k) => num((cd[k] || {}).cop), old = cc['måler_gammel'] && cc['måler_sidst'];
        p.cmpT = `COP uden varmt vand ${cc.i_dag ? 'i dag' : 'i går'}`;
        // 0.64.0: energitællerens døgn mod den talte varme – skal følges ad
        const tl = cd['tæller'];
        p.cmpCnt = tl ? `tæller ${fmt(num(tl.kwh_varme), 0)} / talt ${fmt(num(tl.talt), 1)} kWh` : null;
        p.cmp = [['LG-følere', [fmt(cv('lg'), 2), ct]], ['rørfølere VP', [fmt(cv('central'), 2), ct]],
          ['energimåler', [old ? `${cv('måler') == null ? '–' : fmt(cv('måler'), 2)} · ${whenM(cc['måler_sidst'])}` : fmt(cv('måler'), 2), ct, { cls: old ? 'usikker' : '' }]]];
      } else p.cmp = null;
      // Dagens driftstal: starter og korte kørsler slider på kompressoren – korte kørsler fremhæves
      const dr = ca.drift;
      if (dr) {
        const tm = dr.drift_min != null ? `${Math.floor(dr.drift_min / 60)} t ${dr.drift_min % 60} min` : null;
        const ko = dr['korte_kørsler'] ?? 0;
        const n = (v, en, fl) => (v === null || v === undefined ? `– ${fl}` : `${v} ${v === 1 ? en : fl}`);
        p.drift = { kort: `i dag: ${n(dr.starter, 'start', 'starter')} · ${ko} ${ko === 1 ? 'kort' : 'korte'} · ${n(dr.afrimninger, 'afrimn.', 'afrimn.')}`,
          lang: `i dag: ${n(dr.starter, 'start', 'starter')} · ${n(ko, 'kort kørsel', 'korte kørsler')} · ${n(dr.afrimninger, 'afrimning', 'afrimninger')}${tm ? ' · drift ' + tm : ''}`,
          ex: ` data-e="${esc(ct)}"${ko > 0 ? ` style="fill:${OR};font-weight:700"` : ''}` };
      }
      const P2 = (v, e) => (v === null ? null : [`${fmt(v)} °C`, e]);
      p.a = P2(D.A_, D.pipe.a); p.b = P2(D.B_, D.pipe.b); p.c = P2(D.C_, D.pipe.c); p.d = P2(D.D_, D.pipe.d);
      p.dthus = D.B_ !== null && D.C_ !== null ? [`ΔT hus ${fmt(D.B_ - D.C_)} K`, main.e('dt_loop') || D.pipe.c, { cls: D.pumpOn === false ? 'usikker' : '' }]
        : [`ΔT ${D.flow !== null && D.ret !== null ? fmt(D.flow - D.ret) : '–'} K`, f.flow_temp];
      const mix = (v, e) => [`${v.label} ${fmt(v.v)} K`, e, { bg: D.bal ? mixCol(v.v) : null, cls: D.bal ? '' : 'usikker' }];
      p.ab = D.A_ !== null && D.B_ !== null ? mix({ label: 'A−B', v: D.A_ - D.B_ }, main.e('mix_supply') || D.pipe.b) : null;
      p.dc = D.D_ !== null && D.C_ !== null ? mix({ label: 'D−C', v: D.D_ - D.C_ }, main.e('mix_return') || D.pipe.d) : null;
      p.balTxt = D.bal ? '✓ retvisende' : `⏸ ${D.pumpOn === false ? 'pumpe off' : !D.compOn ? 'kompressor off' : D.defr ? 'afrimer' : D.dhw ? 'laver varmt vand' : 'indsvinger'}`;
      if (cfg.pump || cfg.pump_running) {
        const ps = cfg.pump ? (st(h, cfg.pump) || {}).state || '' : ''; const k = (ps.match(/(\d)/) || [])[1];
        // pumpen er til eller fra; trinnet kun, når der ikke er en kører-føler
        const txt = D.pumpOn === false ? 'off' : D.pumpOn ? 'on' : (k ? 'trin ' + k : ps);
        p.pump = [txt.trim() || '–', cfg.pump_running || cfg.pump, { bg: D.pumpOn ? GR : null }];
      }
      // Gulvkredsens flow ved pumpen (0.43.0): regnet af varmen og fordelerens ΔT i den seneste rolige time – klik viser historikken
      const fe = main.e && main.e('floor_loop'); const fs0 = st(h, fe);
      if (fs0) {
        const fv = num(fs0.state); const fa = fs0.attributes || {}; const mt = fa['målt'];
        // Varmemåler (0.57.0): målt flow og effekt; er målingen for gammel, vises skønnet som før
        // 0.59.1: er energimålerens tal gammelt, står skønnet med »måler sidst kl.«, og målerens temperaturer vises nedtonet med tiden
        const mOld = mt && mt.gammel && mt.kl ? ` · måler sidst ${whenM(mt.kl)}` : '';
        p.loopflow = fa.kilde === 'varmemåler' && fv !== null
          ? [`målt ${fmt(fv, 1)} L/min${mt && mt.kw != null ? ' · ' + fmt(mt.kw, 1) + ' kW' : ''}`, fe, { bg: BL }]
          : fv !== null ? [`flow ≈ ${fmt(fv, 1)} L/min${mOld}`, fe, { bg: BL }]
          : [fa.seneste ? `flow sidst ${fmt(fa.seneste.flow, 1)} L/min` : 'flow –', fe, { cls: 'usikker' }];
        if (fa.kilde === 'varmemåler' && mt && mt.dt != null) p.dthus = [`ΔT hus ${fmt(mt.dt)} K`, fe, { cls: D.pumpOn === false ? 'usikker' : '' }];
        // Varmemålerens egne følere (hele grader) ved fordelerens fremløb (B) og retur (C) – 0.57.1
        if (fa.kilde === 'varmemåler' && mt) {
          if (mt.ind != null) p.mb = [`måler ${fmt(mt.ind, 0)} °C`, fe, { bg: BL }];
          if (mt.retur != null) p.mc = [`måler ${fmt(mt.retur, 0)} °C`, fe, { bg: BL }];
          // 0.63.0: flowet i kortslutningen = gulvkredsens målte flow − varmepumpens flow (varmepumpen melder ca. 5 L/min, når der intet flow er)
          const lg = fr === null ? null : fr > 6 ? fr : 0;
          if (fv !== null && lg !== null) {
            const df = fv - lg;
            // 0.64.0: korte linjer, så teksten står fri af stregen ned til bufferen
            p.byp = Math.abs(df) < 0.8 ? { t1: 'intet flow', t2: `${fmt(fv, 1)} ≈ ${fmt(lg, 1)} L/min`, on: false }
              : df > 0 ? { t1: 'retur → fremløb', t2: `${fmt(df, 1)} L/min · ${Math.round((100 * df) / fv)} %`, on: true }
              : { t1: 'fremløb → retur', t2: `${fmt(-df, 1)} L/min · ${Math.round((-100 * df) / lg)} %`, on: true };
          }
        } else if (mt && mt.gammel && mt.kl) {
          const tt = whenM(mt.kl).replace('kl. ', '');
          if (mt.ind != null) p.mb = [`måler ${fmt(mt.ind, 0)} °C · ${tt}`, fe, { cls: 'usikker' }];
          if (mt.retur != null) p.mc = [`måler ${fmt(mt.retur, 0)} °C · ${tt}`, fe, { cls: 'usikker' }];
        }
      }
      return p;
    }
    // Et rum: navn, telestat, målt mod forudsigelsen fra 6 timer før, og de næste timer
    roomRow(h, vm, d, x, y, w, ht, tall) {
      const col = d.cls === 'blue' ? BL : d.cls === 'orange' ? ORT : '';
      let g = `<rect x="${x}" y="${y}" width="${w}" height="${ht}" rx="8" class="room"${d.passive ? ' style="opacity:.75"' : ''}/>`;
      if (d.valve) g += `<rect x="${x}" y="${y}" width="8" height="${ht}" rx="3" fill="${d.vs === 'on' ? OR : d.vs === 'off' ? '#6b7278' : 'transparent'}"/>`;
      const flag = d.chk && d.chk.flag;
      const nameEx = ` data-e="${esc(d.r.model)}"`;
      const sub1 = d.passive ? (() => { const pl = pulls(h, vm, d.r, d.t); return pl && Math.abs(pl.eff) >= 0.005 ? `${pl.eff >= 0 ? 'varmer' : 'køler'} ${pl.name} ${fmt(Math.abs(pl.eff), 2)} °C/t` : 'opvarmes passivt'; })()
        : d.valve ? (d.valve === 'altid åben' ? 'altid åben' : d.vs === 'on' ? 'telestat åben' : d.vs === 'off' ? 'telestat lukket' : '') : '';
      // Søg laveste fremløb: rummets målte tendens (pil) og ◆ ved rummet, der bestemmer fremløbet
      const fr = this._fs && (this._fs.rum || []).find((x) => x.navn === d.r.name);
      const arrow = fr ? ` · ${fr.tendens >= 0.05 ? '↗' : fr.tendens <= -0.05 ? '↘' : '→'} ${fr.tendens >= 0 ? '+' : ''}${fmt(fr.tendens, 2)}/t` : '';
      const bindsFlow = !!(this._fs && this._fs.bestemmer === d.r.name);
      const sub2 = d.chk ? `ventet ${fmt(d.chk.ventet)} · ${statusTxt(d)}` : 'ingen forudsigelse endnu';
      const tn = turns(d);
      const fc = tn.length ? tn.map(turnTxt) : d.f3 !== null ? [`om 3 t ${fmt(d.f3)}`, `om 6 t ${fmt(d.f6)}`] : [];
      // Gulvet (rummets mindste temperatur) – klik åbner hjælperen, så det kan justeres
      const gE = d.a.min_entitet || d.r.model; const gv = d.a.min_entitet ? sv(h, d.a.min_entitet) : num(d.a.gulv);
      const G = (gx, gy, cls) => (d.a.i_plan === false || gv === null ? '' : TX(gx, gy, `gulv ${fmt(gv)} °C ✎`, `${cls} gulv`, ` data-e="${esc(gE)}"`));
      if (!tall) {
        const two = !!sub1;
        g += TX(x + 22, y + (two ? 20 : 24), d.r.name, 'rn', nameEx);
        if (flag) g += TX(x + 30 + d.r.name.length * 9.5, y + (two ? 20 : 24), '!', 'flg', nameEx);
        if (bindsFlow) g += `<text x="${x + 30 + d.r.name.length * 9.5 + (flag ? 10 : 0)}" y="${y + (two ? 20 : 24)}" fill="${OR}" font-size="14"><title>Bestemmer fremløbet (tættest på gulvet)</title>◆</text>`;
        if (sub1) g += TX(x + 22, y + 37, sub1 + arrow, 'vt');
        g += TX(x + 22, y + (two ? 51 : 41), sub2, 'vt', col ? ` style="fill:${col}"` : '');
        // (0.100.7) til højre: temperatur og fugt på samme linje og planens næste skift under dem; gulvet står i venstre side
        g += TX(x + 196, y + 31, tTxt(d), 'rt', ` data-e="${esc(d.tE)}"${d.est ? ` style="fill:${YE}"` : col ? ` style="fill:${col}"` : ''}`);
        if (d.hE) g += TX(x + w - 12, y + 30, rhTxt(d), 'rf r', ` data-e="${esc(d.hE)}"`);
        g += G(x + 22, y + (two ? 68 : 59), 'vt');
        fc.forEach((s, i) => { g += TX(x + w - 12, y + 51 + i * 17, s, 'vt r', nameEx); });
      } else {
        g += TX(x + 16, y + 26, d.r.name, 'rn', nameEx);
        if (flag) g += TX(x + 24 + d.r.name.length * 9.5, y + 26, '!', 'flg', nameEx);
        // (0.100.7) højere felt: temperatur og fugt stort på samme linje, så gulvet og planens næste skift, og nederst forudsigelsen
        if (sub1) g += TX(x + w - 12, y + 26, sub1.replace('telestat ', ''), 'vt r');
        g += TX(x + 16, y + 61, tTxt(d), 'rt st', ` data-e="${esc(d.tE)}"${d.est ? ` style="fill:${YE}"` : col ? ` style="fill:${col}"` : ''}`);
        if (d.hE) g += TX(x + w - 12, y + 60, rhTxt(d), 'rf st r', ` data-e="${esc(d.hE)}"`);
        if (tn.length) tn.forEach((z, i) => { g += TX(x + w - 12, y + 85 + i * 17, `${z.on ? 'on' : 'off'} ${hh(new Date(z.t).getHours())}: ${fmt(z.v)}°`, 'vt st r', nameEx); });
        else if (fc.length) g += TX(x + w - 12, y + 85, `${fmt(d.f3)} → ${fmt(d.f6)}`, 'vt st r', nameEx);
        g += G(x + 16, y + 85, 'vt st');
        g += TX(x + 16, y + ht - 11, sub2, 'vt st', col ? ` style="fill:${col}"` : '');
      }
      return g;
    }
    legend(x, y, cols, air) {
      const c = this._c;
      const it = [['line', 'hot', 'fremløb'], ['line', 'cold', 'retur']];
      if (c.bypass) it.push(['line', 'ovl', 'kortslutning']);
      if (air) it.push(['line', 'air', 'luft']);
      it.push(['bar', OR, 'telestat åben'], ['bar', '#6b7278', 'telestat lukket']);
      let cx = x, cy = y, n = 0, g = '';
      for (const [k, cl, l] of it) {
        g += k === 'line' ? `<line x1="${cx}" y1="${cy}" x2="${cx + 26}" y2="${cy}" class="${cl}"/>` : `<rect x="${cx + 9}" y="${cy - 10}" width="8" height="20" rx="3" fill="${cl}"/>`;
        g += TX(cx + 32, cy + 5, l, 'm'); cx += 32 + l.length * 8 + 26; n++;
        if (n === cols) { n = 0; cx = x; cy += 30; }
      }
      return g;
    }
    svg(h, vm, main, air, D) {
      const tall = this._tall ?? ((this.clientWidth || 1000) < 700);
      const r = tall ? this.tallSvg(h, vm, main, air, D) : this.wideSvg(h, vm, main, air, D);
      return `<svg class="an" viewBox="0 0 ${r.w} ${r.h}" preserveAspectRatio="xMidYMin meet"><defs><marker id="vmah" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="context-stroke"/></marker></defs>${r.g}</svg>`;
    }
    wideSvg(h, vm, main, air, D) {
      const c = this._c, p = this.pills(h, D, main); let g = '';
      const P = (x, y, w, v, ht = 36) => (v ? PILL(x, y, w, ht, v[0], v[1], v[2] || {}) : '');
      // Ude nu, snit de næste 24 timer (Varmemodels egen sensor, 0.50.2) og kortets ekstra følere – højst tre tal
      const ex = (c.extra || []).map((x) => ({ n: x.name, e: x.entity }));
      const cols = [{ n: 'ude nu', e: D.outdoor }, ...(D.out24 ? [{ n: 'snit 24 t', e: D.out24 }] : []), ...ex].slice(0, 3);
      g += BOX(20, 20, 260, 116, ex.length ? 'Ude og andre steder' : 'Ude');
      cols.forEach((x, i) => { const cx = Math.round(20 + (260 * (i + 0.5)) / cols.length); g += TX(cx, 64, x.n, 'm c') + PILL(cx, 92, 230 / cols.length, 32, `${fmt(sv(h, x.e))} °C`, x.e); });
      if (main) {
        const sc = this.sc(main.name);
        g += BOX(20, 140, 260, 420, main.name, sc.model || 'varmepumpe');
        g += P(150, 211, 236, p.status, 30) + TX(150, 241, p.plan, 'm c', D.differs ? ` style="fill:${YE};font-weight:700"` : '');
        // ud ud for fremløbet (y 260), ind ud for returen (y 470)
        g += P(150, 260, 236, p.ud) + P(150, 330, 236, p.cop) + P(150, 400, 236, p.flow) + P(150, 470, 236, p.ind);
        if (p.drift) g += TX(150, 524, p.drift.kort, 'm c', p.drift.ex);
        // Øverste række ved siden af »Ude«: varmt vand og energi i dag (jævner skærmen ud på bred skærm)
        if (D.f.dhw || p.tank) {
          g += BOX(300, 20, 260, 116, 'Varmt vand') + TX(370, 64, 'beholder', 'm c') + TX(495, 64, 'laver nu', 'm c');
          g += (p.tank ? P(370, 92, 110, p.tank) : TX(370, 98, '–', 'c')) + P(495, 92, 130, p.vv) + PATH('M430 136 V160 H284', D.dhw ? 'hot' : 'idle', true);
        }
        // Knapperne i samme række (slår til/fra)
        const acts = this.acts(h, vm, c);
        if (acts.length) {
          // Én eller to rækker under overskriften; teksten forkortes, så den altid er inde i knappen
          const two = acts.length > 3;
          g += BOX(900, 20, 590, 116, two ? '' : 'Knapper');
          const n = Math.min(acts.length, 3), bw = (550 - (n - 1) * 12) / n, bh = two ? 40 : 38;
          acts.slice(0, 6).forEach((a, i) => {
            const s0 = st(h, a.entity); const on = !!s0 && s0.state === 'on';
            const x = 920 + (i % 3) * (bw + 12), y = two ? 30 + Math.floor(i / 3) * 52 : 64;
            const tid = on && (h.entities[a.entity] || {}).platform !== 'varmemodel' ? ' · ' + new Date(s0.last_changed).toLocaleTimeString('da-DK', { hour: '2-digit', minute: '2-digit' })
              : on && (s0.attributes || {}).until ? ' · til ' + when(s0.attributes.until).replace(/^.*kl\. /, '') : '';
            const max = Math.floor((bw - 16) / 8.2);
            let lbl = (a.name || a.entity) + tid;
            if (lbl.length > max) lbl = (a.name || a.entity).length > max ? (a.name || a.entity).slice(0, max - 1) + '…' : (a.name || a.entity);
            g += `<g class="act${on ? ' on' : ''}" data-act="${esc(a.entity)}"><title>${esc((a.name || a.entity) + tid)}</title><rect x="${x}" y="${y}" width="${bw}" height="${bh}" rx="8"/>`
              + TX(x + bw / 2, y + bh / 2 + 5, lbl, 'c') + '</g>';
          });
        }
        g += BOX(580, 20, 300, 116, 'Energi i dag') + TX(636, 64, 'kWh varme', 'm c') + TX(730, 64, 'kWh el', 'm c') + TX(824, 64, 'COP', 'm c');
        g += P(636, 88, 88, p.vdag, 28) + P(730, 88, 88, p.edag, 28) + P(824, 88, 80, p.copd, 28) + TX(730, 124, p.igaar, 'm c');
        // 0.59.1: de tre COP'er i egen boks under diagrammet (fri plads til venstre for luft-luft-boksene)
        if (p.cmp) { g += BOX(20, 578, 860, 84, p.cmpT); p.cmp.forEach(([l, v], i) => { g += TX(160 + i * 290, 614, i === 2 && p.cmpCnt ? `${l} · ${p.cmpCnt}` : l, 'm c') + P(160 + i * 290, 642, 220, v, 28); }); }
        // kredsløb: fremløb øverst, retur nederst; buffer, kortslutning og pumpe efter opsætningen
        const bp = !!c.bypass, bf = !!c.buffer;
        g += PATH('M280 260 H928', 'hot', true) + PATH('M930 470 H284', 'cold', true);
        if (bp) {
          g += PATH(bf ? 'M480 273 V370 H670 V428' : 'M480 273 V457', p.byp && !p.byp.on ? 'idle' : 'ovl', true, true) + TEE(480, 260) + TX(480, 236, c.bypass_name || 'kortslutning', 'm c');
          g += p.byp ? TX(492, bf ? 392 : 360, p.byp.t1, 'm', p.byp.on ? ` style="fill:${YE};font-weight:700"` : '') + TX(492, bf ? 410 : 378, p.byp.t2, 'm')
            : TX(492, bf ? 392 : 360, 'fremløb → retur', 'm') + TX(492, bf ? 410 : 378, 'eller baglæns træk', 'm');
        }
        if (p.pump) g += '<rect x="560" y="220" width="160" height="80" rx="40" class="comp"/>' + TX(640, 252, sc.pump_name || 'Pumpe', 'ttl') + P(640, 280, 136, p.pump, 28);
        if (p.loopflow) g += p.pump ? P(640, 322, 224, p.loopflow, 26) : P(1015, 470, 150, p.loopflow, 26);
        if (bf) g += '<rect x="580" y="430" width="180" height="80" rx="8" class="comp"/>' + TX(670, 464, sc.buffer_name || 'Buffer', 'ttl') + TX(670, 486, 'i returen', 'm c');
        // lodret over returens følere (D/C), så ud og ind står over for hinanden
        if (p.a) g += SEN(380, 260, 'A') + TX(380, 188, 'VP ud', 'm c') + P(380, 214, 96, p.a);
        if (p.b) g += SEN(840, 260, 'B') + TX(840, 188, 'manifold ind', 'm c') + P(840, 214, 96, p.b);
        if (p.d) g += SEN(380, 470, 'D') + P(380, 516, 96, p.d) + TX(380, 550, 'VP ind', 'm c');
        if (p.c) g += SEN(840, 470, 'C') + P(840, 516, 96, p.c) + TX(840, 550, 'manifold retur', 'm c');
        if (p.mb) g += P(840, 306, 150, p.mb, 24);
        if (p.mc) g += P(840, 424, 150, p.mc, 24);
        g += BOX(930, 140, 170, 420, sc.manifold_name || 'Manifold', 'gulvvarme');
        g += P(1015, 222, 150, p.dthus) + P(1015, 290, 150, p.ab) + P(1015, 358, 150, p.dc);
        if (p.ab || p.dc) g += TX(1015, 406, p.balTxt, 'm c', D.bal ? ` style="fill:${GR};font-weight:700"` : '');
      }
      // rummene, opdelt efter varmekilde
      // Rumlisten starter under knap-boksen i øverste række (den går til y 136)
      let y = main && this.acts(h, vm, c).length ? 166 : 136;
      const block = (s, rowH) => {
        const ds = s.rooms.map((r) => room(h, vm, r)); const chk = ds.filter((d) => d.chk); const hit = chk.filter((d) => d.status === 'ramt').length;
        g += TX(1150, y, `${s.name}${chk.length ? ` · forudsigelse ramt ${hit}/${chk.length}` : ''}`, 'hdr'); y += 14;
        const rows = [];
        // Alle rum samme højde (også passive rum), så de tre linjer altid er inde i rammen
        for (const d of ds) { const ht = rowH; g += this.roomRow(h, vm, d, 1150, y, 340, ht, false); rows.push({ d, y: y + ht / 2 }); y += ht + 8; }
        y += 26; return rows;
      };
      if (!main && air.length) {
        // Kun luft-luft (fx én etage): varmepumpen til venstre, rummene ved siden af
        const rx = 330;
        const blockAt = (s) => {
          const ds = s.rooms.map((r) => room(h, vm, r)); const chk = ds.filter((d) => d.chk); const hit = chk.filter((d) => d.status === 'ramt').length;
          g += TX(rx, y, `${s.name}${chk.length ? ` · forudsigelse ramt ${hit}/${chk.length}` : ''}`, 'hdr'); y += 14;
          const rows = [];
          for (const d of ds) { const ht = 76; g += this.roomRow(h, vm, d, rx, y, 400, ht, false); rows.push(y + ht / 2); y += ht + 8; }
          y += 26; return rows;
        };
        for (const s of air) {
          const by = Math.max(y, 140); y = by + 10; const sc = this.sc(s.name);
          g += BOX(20, by, 260, 200, s.name, sc.model || 'luft-luft');
          const cl = sc.climate ? st(h, sc.climate) : null;
          const ctx = !cl ? '–' : cl.state === 'off' ? 'off' : `${cl.state === 'heat' ? 'on' : cl.state}${cl.attributes.temperature != null ? ' · mål ' + fmt(num(cl.attributes.temperature)) : ''}`;
          g += PILL(150, by + 80, 236, 34, ctx, sc.climate) + PILL(150, by + 126, 236, 34, `el ${fmt(sc.el_power ? kW(h, sc.el_power) * 1000 : null, 0)} W`, sc.el_power) + TX(150, by + 170, this.airPlan(h, s), 'm c');
          const ys = blockAt(s);
          if (ys.length) { g += PATH(`M280 ${by + 40} H305 V${Math.max(...ys)}`, 'air'); for (const yy of ys) g += PATH(`M305 ${yy} H${rx - 2}`, 'air', true); }
          y = Math.max(y, by + 220);
        }
        g += this.legend(20, y + 10, 3, air.length) + TX(20, y + 80, 'Tryk på en værdi for detaljer og historik', 'm');
        return { w: 760, h: y + 100, g };
      }
      if (main) for (const rw of block(main, 76)) if (rw.d.valve && rw.d.valve !== 'altid åben') g += PATH(`M1100 ${rw.y} H1148`, rw.d.vs === 'on' ? 'hot' : 'idle');
      for (const s of air) {
        y = Math.max(y, 600);
        const by = y - 6; const sc = this.sc(s.name);
        const rows = block(s, 76);
        g += BOX(900, by, 200, 170, s.name, sc.model || 'luft-luft');
        const cl = sc.climate ? st(h, sc.climate) : null;
        const ctx = !cl ? '–' : cl.state === 'off' ? 'off' : `${cl.state === 'heat' ? 'on' : cl.state}${cl.attributes.temperature != null ? ' · mål ' + fmt(num(cl.attributes.temperature)) : ''}`;
        g += PILL(1000, by + 76, 184, 34, ctx, sc.climate) + PILL(1000, by + 120, 184, 34, `el ${fmt(sc.el_power ? kW(h, sc.el_power) * 1000 : null, 0)} W`, sc.el_power) + TX(1000, by + 156, this.airPlan(h, s), 'm c');
        if (rows.length) { const ys = rows.map((r) => r.y); g += PATH(`M1100 ${by + 40} H1125 V${Math.max(...ys)}`, 'air'); for (const yy of ys) g += PATH(`M1125 ${yy} H1148`, 'air', true); }
      }
      // 0.63.0: står de tre COP'er i boksen under diagrammet (y 578–662), kommer forklaringen under den – før lå de oven i hinanden
      const cmpB = main && p.cmp ? 1 : 0;
      const H = Math.max(main ? (cmpB ? 770 : 680) : 840, y + 10);
      const ly = Math.max(cmpB ? 692 : main ? 590 : 740, H - 90);
      g += this.legend(cmpB ? 20 : 300, ly, 4, air.length) + TX(cmpB ? 20 : 300, ly + 60, 'Tryk på en værdi for detaljer og historik', 'm');
      return { w: 1500, h: H, g };
    }
    _setK(k) { this._k = +k || 0; this._persist(); this._draw(true); }
    // Styrer Varmemodel? En luft-luft-kilde siger det selv (kontakten »Varmemodel styrer«); ellers kortets dry_run
    dry(h, vm) {
      const air = vm.sources.length === 1 && vm.sources[0].kind !== 'hydronic' ? vm.sources[0] : null;
      const hyd = vm.sources.find((x) => x.kind === 'hydronic');
      const hs = hyd ? (st(h, hyd.e('hydro_control')) || {}).state === 'on' : false;
      const sw = air ? st(h, air.e('air_control')) : hyd ? (hs ? st(h, hyd.e('hydro_control')) : st(h, hyd.e('flow_control'))) : null;
      return sw ? sw.state !== 'on' : !!this._c.dry_run;
    }
    // Timeforbruget (kWh el) fra statistikken – hentes højst hvert 10. minut
    kwh(h, eid) {
      const c = this._kw && this._kw.eid === eid ? this._kw : null;
      if (eid && !this._kwBusy && (!c || Date.now() - c.t > 600e3)) {
        this._kwBusy = true;
        const start = new Date(); start.setHours(0, 0, 0, 0); start.setDate(start.getDate() - 7);
        h.callWS({ type: 'recorder/statistics_during_period', start_time: start.toISOString(), statistic_ids: [eid], period: 'hour', types: ['change'], units: { energy: 'kWh' } })
          .then((r) => { this._kw = { eid, t: Date.now(), d: (r[eid] || []).map((x) => ({ t: typeof x.start === 'number' ? x.start : Date.parse(x.start), v: x.change })).filter((x) => x.v !== null && x.v >= 0) }; })
          .catch(() => { this._kw = { eid, t: Date.now(), d: [] }; })
          .finally(() => { this._kwBusy = false; this._draw(); });
      }
      return c ? c.d : null;
    }
    // Rumtemperaturer de sidste 12 timer (til kurverne) – hentes højst hvert 10. minut
    hist(h, eids) {
      const key = eids.join(','); const c = this._hi && this._hi.key === key ? this._hi : null;
      if (eids.length && !this._hiBusy && (!c || Date.now() - c.t > 600e3)) {
        this._hiBusy = true;
        h.callWS({ type: 'history/history_during_period', start_time: new Date(Date.now() - 12 * 3600e3).toISOString(), entity_ids: eids, minimal_response: true, no_attributes: true, significant_changes_only: false })
          .then((r) => { const d = {}; for (const e of eids) d[e] = (r[e] || []).map((x) => [((x.lu ?? x.lc) || 0) * 1000, num(x.s)]).filter((x) => x[1] !== null); this._hi = { key, t: Date.now(), d }; })
          .catch(() => { this._hi = { key, t: Date.now(), d: {} }; })
          .finally(() => { this._hiBusy = false; this._draw(); });
      }
      return c ? c.d : {};
    }
    // Bento-plan: rummene som kort, placeret som på plantegningen (rækker efter indhold, ikke efter cm).
    // Hvert kort: temperatur, kurve (12 t målt + forudsigelse stiplet), gulv og retning. Farven = afstand til gulv/loft.
    bento(h, vm, f, k, o = {}) {
      // Uden plantegning: kildens rum som kort i et gitter (virker uden opsætning)
      if (!f || !(f.rooms || []).length) {
        const units = o.unitEntity ? [{ entity: o.unitEntity, name: o.unitName }] : [];
        f = { rooms: vm.rooms.map((r, i) => ({ name: r.name, rect: [i % 2 * 100, Math.floor(i / 2) * 100, 100, 100] })), units };
        if (units.length && f.rooms.length) { units[0].x = 50; units[0].y = 50; }
      }
      const named = (f.rooms || []).filter((rr) => !rr.room && vm.rooms.find((x) => x.name === rr.name));
      const box = (rr) => { const p = pts(rr); const xs = p.map((q) => q[0]), ys = p.map((q) => q[1]); return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]; };
      const bx = named.map(box);
      const X = [...new Set(bx.flatMap((b) => [b[0], b[2]]))].sort((a, b) => a - b), Y = [...new Set(bx.flatMap((b) => [b[1], b[3]]))].sort((a, b) => a - b);
      const cols = X.slice(1).map((x, i) => `${Math.max(1, x - X[i])}fr`).join(' ');
      // varmepumpen hører til det rum, dens punkt ligger i (også en del af et rum)
      const inside = (rr, x, y) => { const [a, b, c2, d] = box(rr); return x >= a && x <= c2 && y >= b && y <= d; };
      const unitRoom = {};
      for (const u of f.units || []) { if (!u.entity) continue; const hit = (f.rooms || []).find((rr) => inside(rr, u.x, u.y)); if (hit) unitRoom[hit.room || hit.name] = u; }
      const ds = named.map((rr) => room(h, vm, vm.rooms.find((x) => x.name === rr.name)));
      const hist = this.hist(h, ds.map((d) => d.tE).filter(Boolean));
      // (0.93.0) som rummene på LV-tegningen: ◆ ved det rum i planen, der er tættest på sit gulv
      const gvOf = (d) => (d.a.min_entitet ? sv(h, d.a.min_entitet) : num(d.a.gulv));
      let bind = null, bindM = Infinity;
      const inPlan = (d) => (o.heatFor ? o.heatFor.includes(d.r.name) : d.a.i_plan !== false);
      for (const d of ds) { const g0 = gvOf(d); if (inPlan(d) && g0 !== null && d.t !== null && d.t - g0 < bindM) { bindM = d.t - g0; bind = d.r.name; } }
      const UT = { heat: 'on', idle: 'pause', defrost: 'afrimer', off: 'off' };
      const tiles = named.map((rr, i) => {
        const d = ds[i], a = d.a, b = bx[i];
        const lo = num(a.gulv), hi = num(a.loft);
        const t = k === 0 ? d.t : (d.fc && d.fc.length >= k ? d.fc[k - 1] : null);
        const col = HCOL(t, lo, hi);
        // kurve: målt 12 t + forudsigelse 6 t
        const now = Date.now(), t0 = now - 12 * 3600e3, t1 = now + 6 * 3600e3;
        const ms = (hist[d.tE] || []).filter((x) => x[0] >= t0);
        const nowH = new Date(); nowH.setMinutes(0, 0, 0);
        const fs = (d.fc || []).slice(0, 6).map((v, j) => [nowH.getTime() + (j + 1) * 3600e3, v]);
        if (d.t !== null) fs.unshift([now, d.t]);
        const all = [...ms, ...fs].map((x) => x[1]).concat(lo !== null ? [lo] : []);
        let spark = '';
        if (all.length > 1) {
          const vmin = Math.min(...all) - 0.2, vmax = Math.max(...all) + 0.2, W = 200, HH = 44;
          const px = (x) => ((x - t0) / (t1 - t0)) * W, py = (v) => HH - ((v - vmin) / (vmax - vmin)) * HH;
          const line = (arr) => arr.map((x, j) => `${j ? 'L' : 'M'}${px(x[0]).toFixed(1)} ${py(x[1]).toFixed(1)}`).join(' ');
          spark = `<svg class="sp" viewBox="0 0 ${W} ${HH}" preserveAspectRatio="none">`
            + (lo !== null ? `<line x1="0" x2="${W}" y1="${py(lo).toFixed(1)}" y2="${py(lo).toFixed(1)}" class="spf"/>` : '')
            + `<line x1="${px(now).toFixed(1)}" x2="${px(now).toFixed(1)}" y1="0" y2="${HH}" class="spn"/>`
            + (ms.length > 1 ? `<path d="${line(ms)}" class="spm" style="stroke:${col}"/>` : '')
            + (fs.length > 1 ? `<path d="${line(fs)}" class="spc" style="stroke:${col}"/>` : '') + '</svg>';
        }
        const gE = a.min_entitet || d.r.model; const gv = gvOf(d);
        const f3 = d.f3, f6 = d.f6, tn = turns(d);
        // målt tendens de sidste 2 timer (°C pr. time), som pilen ved rummene på LV-tegningen
        const m2 = ms.filter((x) => x[0] >= now - 2 * 3600e3);
        const tend = m2.length > 1 && m2[m2.length - 1][0] - m2[0][0] >= 3600e3 ? (m2[m2.length - 1][1] - m2[0][1]) / ((m2[m2.length - 1][0] - m2[0][0]) / 3600e3) : null;
        const tr = tend === null ? '' : `${tend >= 0.05 ? '↗' : tend <= -0.05 ? '↘' : '→'} ${tend >= 0 ? '+' : ''}${fmt(tend, 2)}/t`;
        const scol = d.cls === 'blue' ? BL : d.cls === 'orange' ? ORT : '';
        const chk = d.chk ? `ventet ${fmt(d.chk.ventet)} · ${statusTxt(d)}` : statusTxt(d);
        const flag = d.chk && d.chk.flag ? '<span class="flag" title="Afviger mere end dobbelt så meget som normalt">!</span>' : '';
        const dia = bind === d.r.name ? `<span title="Tættest på gulvet – det rum, der bestemmer" style="color:${OR}">◆</span>` : '';
        // gulvet vises altid, når rummet har et; et rum, der ikke er valgt i »Varmer for«, står med gråt
        const gTxt = gv === null ? '<span></span>' : `<span class="gl2${inPlan(d) ? '' : ' mut'}" data-e="${esc(gE)}"${inPlan(d) ? '' : ` title="${o.heatFor ? 'Rummet er ikke valgt i »Varmer for« – gulvet gælder, når det vælges' : 'Rummet styrer ikke varmen – gulvet vises kun'}"`}>gulv ${fmt(gv)} ✎</span>`;
        const u = unitRoom[rr.name]; const live = u && o.unitEntity === u.entity ? o.unit : null;
        const chip = u ? `<span class="uchip ${live || ''}" data-e="${esc(u.entity)}"><span class="fan${live === 'heat' ? ' spin' : ''}">✻</span>${esc(o.unitName || u.name || '')} · ${UT[live] || '–'}</span>` : '';
        const ci = X.indexOf(b[0]) + 1, ce = X.indexOf(b[2]) + 1, ri = Y.indexOf(b[1]) + 1, re = Y.indexOf(b[3]) + 1;
        return `<div class="bt" style="grid-column:${ci}/${ce};grid-row:${ri}/${re};--c:${col}">`
          + `<div class="bh"><span class="bn" data-e="${esc(d.r.model)}">${esc(rr.label || rr.name)}${flag}${dia ? ' ' + dia : ''}</span>${chip}</div>`
          + `<div class="bvr"><div class="bv" data-e="${esc(d.tE || d.r.model)}">${t === null ? '–' : `${k === 0 && d.est ? '≈' : ''}${fmt(t)}°`}${k ? `<span class="mut sm"> om ${k} t</span>` : ''}</div>`
          + `${d.hE && !k ? `<span class="brf" data-e="${esc(d.hE)}">${rhTxt(d)}</span>` : ''}</div>`
          + `<div class="sm"${scol ? ` style="color:${scol}"` : ''}>${esc(chk)}${tr ? ` <span class="mut">· ${tr}</span>` : ''}</div>`
          + spark
          + `<div class="bf">${gTxt}`
          + `${tn.length ? `<span data-e="${esc(d.r.model)}" title="${turnTip}">${tn.map(turnTxt).join(' · ')}</span>` : f3 !== null ? `<span data-e="${esc(d.r.model)}">om 3 t ${fmt(f3)}°${f6 !== null ? ` · 6 t ${fmt(f6)}°` : ''}</span>` : ''}</div></div>`;
      }).join('');
      return `<div class="bento" style="grid-template-columns:${cols}">${tiles}</div>`;
    }
    // Luft-luft på sin etage: varmepumpen, kWh el over tid og trinene til venstre – etagen som heatmap til højre
    airView(h, vm, s) {
      const c = this._c, k = this._k || 0;
      // Klimaentitet og eleffekt: fra kortets opsætning, ellers fra integrationen (plug and play)
      const sc = { climate: at(h, s.e('air_step')).klima || undefined, ...this.sc(s.name) };
      const cl = sc.climate ? st(h, sc.climate) : null; const pa = at(h, s.plan);
      const elW = sc.el_power ? kW(h, sc.el_power) : null;
      const running = elW !== null ? elW * 1000 >= (sc.running_w ?? 150) : cl ? (cl.attributes.hvac_action ? cl.attributes.hvac_action === 'heating' : cl.state === 'heat') : false;
      const unit = !cl || cl.state === 'off' ? 'off' : (sc.defrost && isOn(h, sc.defrost)) ? 'defrost' : running ? 'heat' : 'idle';
      const UT = { heat: 'on', idle: 'pause', defrost: '❄ afrimer', off: 'off' };
      // varmepumpen
      let L = `<div class="b pvb"><div class="pvh">${esc(s.name)}<span class="mut sm"> · ${esc(sc.model || 'luft-luft')}</span></div>`
        + `<div class="pvs"><span class="dot" style="background:${unit === 'heat' ? OR : unit === 'defrost' ? BL : '#9aa0a6'}"></span><span class="v" data-e="${esc(sc.climate || '')}">${UT[unit]}`
        + `${cl && cl.attributes.temperature != null ? ` · setpunkt ${fmt(num(cl.attributes.temperature))} °C` : ''}${cl && cl.attributes.fan_mode ? ` · blæser ${esc(cl.attributes.preset_mode && !['none', 'None'].includes(cl.attributes.preset_mode) ? cl.attributes.preset_mode : cl.attributes.fan_mode)}` : ''}</span></div>`
        + '<div style="margin-bottom:6px"></div>';  // planen står i båndet øverst (samme tekst)
      // Rækkerne under enheden: kortets valg, ellers Varmemodels egne (afrimninger i dag, læst af effekten – 0.53.0)
      const defE = s.e('defrosts_today');
      const stats = (c.stats || (defE ? [{ name: 'Afrimninger i dag', entity: defE }] : [])).map((x) => {
        const v = x.attribute ? at(h, x.entity)[x.attribute] : (st(h, x.entity) || {}).state;
        const nv = num(v); const txt = v === undefined || v === null ? '–' : v === 'on' ? 'on' : v === 'off' ? 'off' : nv !== null && x.digits !== undefined ? fmt(nv, x.digits) : String(v);
        return `<div>${esc(x.name || x.entity)}</div><div><span class="v" data-e="${esc(x.entity)}">${esc(txt)}${x.unit ? ' ' + esc(x.unit) : ''}</span></div>`;
      }).join('');
      if (stats) L += `<div class="grid">${stats}</div>`;
      L += '</div>';
      // Ventilationen, der fordeler varmen (valgt i kildens opsætning): tilstand og hastighed kan ændres her
      const va = at(h, s.e('air_step'));
      if (va.ventilation_entitet) {
        const ctl = (eid, names) => {
          const s0 = st(h, eid); if (!s0) return '–'; const a2 = s0.attributes || {}; const dom = eid.split('.')[0];
          if (dom === 'select' || dom === 'input_select') return `<select data-svc="${dom}.select_option" data-eid="${esc(eid)}">${(a2.options || []).map((x) => `<option value="${esc(x)}"${x === s0.state ? ' selected' : ''}>${esc((names || {})[x] || x)}</option>`).join('')}</select>`;
          if (dom === 'number' || dom === 'input_number') return `<input type="number" data-svc="${dom}.set_value" data-eid="${esc(eid)}" value="${esc(s0.state)}" min="${a2.min}" max="${a2.max}" step="${a2.step}">`;
          if (['fan', 'switch', 'input_boolean'].includes(dom)) return `<button class="tg2${s0.state === 'on' ? ' on' : ''}" data-act="${esc(eid)}">${s0.state === 'on' ? 'on' : 'off'}</button>`;
          return `<span class="v" data-e="${esc(eid)}">${esc(s0.state)}</span>`;
        };
        // Styrer Varmemodel ventilationen, vises dens valg og status her (ingen håndbetjening, den skrives over hvert kvarter)
        const vs = va.ventilation_styring;
        const VENT_OPT = { need: 'efter behov', max: 'altid højeste' };
        const sel = (k, lbl) => { const e = s.e(k); const s0 = st(h, e); return s0 ? `<div class="sr"><span>${lbl}</span><span>${ctl(e, VENT_OPT)}</span></div>` : ''; };
        const vctl = vs && vs.styrer;
        // Ventilatorens egen tilstand lige nu (ikke kun Varmemodels beslutning): tilstand, hastighed og en temperaturføler
        // på samme enhed, hvis den har en
        const ve = va.ventilation_entitet, vse = va.ventilation_hastighed_entitet;
        const vst = (st(h, ve) || {}).state, vsp = sv(h, vse), vmax = num(at(h, vse).max);
        const vOff = vst == null || ['off', 'unavailable', 'unknown'].includes(String(vst).toLowerCase()) || vsp === 0;
        const vMode = vst && !['on', 'off'].includes(String(vst).toLowerCase()) && !vOff ? ` (${esc(String(vst).toLowerCase())})` : '';
        const vdev = ve && h.entities && h.entities[ve] ? h.entities[ve].device_id : null;
        const vtE = vdev ? Object.keys(h.entities).find((x) => x.startsWith('sensor.') && h.entities[x].device_id === vdev && at(h, x).device_class === 'temperature') : null;
        // (0.78.4, brugeren 7/12-2026: lige så tydeligt som rummenes tabel) tilstand og temperaturer som rækker, ikke småtekst
        const vAir = va.ventilation_styring ? num(va.ventilation_styring.luft_nu) : null;
        const vNow = ve ? `<div class="sr"><span>Nu</span><span><b class="v${vOff ? '' : ' green'}" data-e="${esc(ve)}">${vOff ? 'off' : 'on'}${vMode}</b>`
          + `${vsp !== null && !vOff ? ` · <span class="v" data-e="${esc(vse)}">hastighed ${fmt(vsp, 0)}${vmax ? ` af ${fmt(vmax, 0)}` : ''}</span>` : ''}</span></div>`
          + (vAir !== null ? `<div class="sr"><span title="Føleren ved enheden – den luft, ventilationen henter">Luft ved enheden</span><span><b>${fmt(vAir, 1)} °C</b></span></div>` : '')
          + (vtE ? `<div class="sr"><span title="Ventilatorens egen føler (grov – kun til visning)">Luft ved ventilatoren</span><span><b>${M(h, vtE, 1, '°C')}</b></span></div>` : '') : '';
        // Den lærte virkning (0.74.0): hvilken hastighed, der holder hvert rum på dets gulv med luften ved enheden, som den er nu
        // – det tal, »Maks. hastighed« for dag og nat kan vælges efter – eller hvor langt læringen er
        const vv = va.ventilation_virkning;
        const vFit = (() => {
          if (!vv || !vv.rum) return vv && vv.note ? esc(vv.note) : 'Virkningen læres af de kommende døgns drift';
          const hold = (vs && vs.holder_gulvet_ved) || {};
          const no = (vs && vs['hjælper_ikke']) || {};
          const sd = vv.siden ? new Date(vv.siden) : null;
          const since = sd && !Number.isNaN(sd.getTime()) ? ` siden ${sd.getDate()}/${sd.getMonth() + 1}` : '';
          // Den luft ved enheden, der holder hvert rum på dets gulv ved den højeste tilladte hastighed (0.77.1) – kun når den
          // skal være varmere, end den er nu
          const airNeed = (vs && vs['kræver_luft']) || {};
          const airNow = vs ? num(vs.luft_nu) : null;
          const part = (x, label) => (x === undefined ? '' : x === null ? `kan ikke holdes ${label}` : `${fmt(x, 1)} °C ${label}`);
          // (0.78.3, brugeren 7/12-2026: »præsentation af data er vigtigt«) én række pr. rum i stedet for løbende tekst
          const nowR = (vs && vs.rum_nu) || {};
          const names = Object.keys(vv.rum);
          const cell = (n) => {
            const f = vv.rum[n]; const rn = nowR[n];
            const state = f.tilstand || (f.sikker ? 'sikker' : 'læres');
            const x = hold[n];
            const fan = no[n] ? `<span title="${esc(no[n])}">hjælper ikke</span>`
              : state === 'ingen' ? 'ingen virkning målt'
                : state === 'læres' ? `<span title="${fmt(f['målinger_til'], 0)} målinger med ventilation">læres endnu</span>`
                  : x === undefined ? 'lært'
                    : x === null ? 'luften er for kold'
                      : vmax && Math.ceil(x - 1e-9) > vmax ? 'kræver varmere luft' : `hastighed ${Math.max(1, Math.ceil(x - 1e-9))}`;
            const an = airNeed[n];
            const air = an ? [part(an.dag, 'dag'), part(an.nat, 'nat')].filter(Boolean).join(' · ') : '–';
            const jump = num(f.spring) === null ? '–'
              : `<span title="${num(f['spring_tænd']) !== null ? `Selve starten ${sgn(f['spring_tænd'], 1)} °C, og ${sgn(f.spring_pr_trin, 2)} °C for hvert hastighedstrin. ` : ''}Målt ${fmt(f.spring_antal, 0)} gang${f.spring_antal === 1 ? '' : 'e'}.">${sgn(f.spring, 1)} °C${f.spring_sikker ? '' : ' (læres)'}</span>`;
            const under = rn && num(rn.t) !== null && num(rn.gulv) !== null && rn.t < rn.gulv - 0.05;
            return `<tr><td><b>${esc(n)}</b></td>`
              + `<td class="n">${rn && num(rn.t) !== null ? `${under ? '<b>' : ''}${fmt(rn.t, 1)} °C${under ? '</b>' : ''} <span class="mut sm">gulv ${fmt(rn.gulv, 1)}</span>` : '–'}</td>`
              + `<td><span title="Koblingen til luften ved enheden uden ventilation de seneste timer: ${fmt(f.kobling_nu, 3)} pr. time pr. °C – rummodellens normale er ${fmt(f.kobling_normal, 3)}. Under det halve: lukket.">${f['dør'] ? `<b>${esc(f['dør'])}</b>` : '–'}</span></td>`
              + `<td>${fan}</td><td>${air}</td><td class="n">${jump}</td></tr>`;
          };
          return `<div class="wrap"><table><tr><th>rum</th><th class="n">nu</th>`
            + `<th title="Udledt af målingerne de seneste 2–6 timer – opdateres hver time">dør</th>`
            + `<th title="Den hastighed, der holder rummet på dets gulv med luften ved enheden, som den er nu (målt${since})">holder gulvet ved</th>`
            + `<th title="Den temperatur ved enheden, der holder rummet på dets gulv ved den højeste tilladte hastighed (dag ${esc(vs ? vs.maks_dag : '')}, nat ${esc(vs ? vs.maks_nat : '')}), med vejret som nu">kræver ved enheden${airNow !== null ? ` (nu ${fmt(airNow, 1)} °C)` : ''}</th>`
            + `<th class="n" title="Det, rummets føler flytter sig i den første time efter, at ventilationen starter (og det modsatte, når den stopper) – luften i rummet røres rundt. Tallet gælder den højeste hastighed om dagen.">føler ved start</th></tr>`
            + `${names.map(cell).join('')}</table></div>`;
        })();
        L += `<div class="b"><div class="pvh">Ventilation<span class="mut sm"> · fordeler varmen</span></div>${vNow}`
          + sel('air_vent_control', 'Varmemodel styrer ventilationen')
          + (vctl
            ? sel('air_vent_rooms', 'Henter varme til') + sel('air_vent_speed', 'Hastighed') + sel('air_vent_day', 'Maks. hastighed dag') + sel('air_vent_night', 'Maks. hastighed nat')
              + sel('air_vent_red', 'Kører også i blokerede timer')
              + `<div class="sm" style="margin-top:4px">Varmemodel: ${vs.til ? `<b>on</b> · hastighed ${esc(vs.hastighed ?? vs.maks)}${vs.hastighed_efter === 'behov' ? ` af højst ${esc(vs.maks)}` : vs.hastighed_efter && vs.hastighed_efter !== 'højeste' ? ` (${esc(vs.hastighed_efter)})` : ' (højeste)'} · ${vs.nat ? 'nat' : 'dag'}` : '<b>off</b>'} · ${esc(da(vs.grund || ''))}</div>`
              // Ventilationens rum, der lige nu måles ved enheden (0.69.0): varmepumpen går efter luften dér, ikke efter rummene
              + (() => {
                const ve2 = va.ved_enheden; const ks = ve2 ? Object.keys(ve2) : [];
                if (!ks.length) return '';
                const low = Math.min(...ks.map((k) => num(ve2[k].margen)));
                // (0.78.0) det, rummene kræver af luften ved enheden: lært af ventilationens virkning – ellers gulv + 1 °C
                const req = Math.max(...ks.map((k) => num(ve2[k]['kræver'])).filter((x) => x !== null));
                return `<div class="sm" style="margin-top:4px">${esc(ks.join(' og '))} måles ved ${esc(ve2[ks[0]].rum)} (${Number.isFinite(req) ? `kræver ${fmt(req, 1)} °C dér` : 'gulv + 1 °C'}): ${Number.isFinite(low) ? sgn(low, 1) : '–'} °C</div>`;
              })()
            : `<div class="sr"><span>Tilstand</span><span>${ctl(va.ventilation_entitet)}</span></div>`
              + (va.ventilation_hastighed_entitet ? `<div class="sr"><span>Hastighed</span><span>${ctl(va.ventilation_hastighed_entitet)}</span></div>` : ''))
          + `<div style="margin-top:6px">${vFit}</div>`
          + (c.assist_automation && !vctl ? `<div class="sm mut">Styres af <span class="v" data-e="${esc(c.assist_automation)}">${esc(at(h, c.assist_automation).friendly_name || c.assist_automation)}</span> (${(st(h, c.assist_automation) || {}).state === 'on' ? 'on' : 'off'})</div>` : '') + '</div>';
      }
      // kWh el over tid: sidste 24 timer (farvet efter pris) og planen de næste 12 timer, dagene under
      const eid = sensorsOf(h, s).electricity_energy; const rows = this.kwh(h, eid);
      const P = {};
      for (const o of this._all || []) { const oa = at(h, o.plan); for (const x of [...(oa.history || []), ...(oa.plan || [])]) P[Date.parse(x.t)] = { price: x.price, blocked: x.blocked }; }
      for (const x of pa.history || []) P[Date.parse(x.t)] = { ...P[Date.parse(x.t)], ...x }; for (const x of pa.plan || []) P[Date.parse(x.t)] = { ...P[Date.parse(x.t)], ...x };
      const prs = Object.values(P).map((x) => x.price).filter((x) => x != null).sort((a, b) => a - b);
      const q1 = prs[Math.floor(prs.length / 3)], q2 = prs[Math.floor((2 * prs.length) / 3)];
      const ZN = zoneHours(h, this._c.zone || vm.e('price_zone')); const ZC = { g: GR, y: YE, r: RE };
      const pc = (x, t) => (!x ? '#9aa0a6' : x.blocked ? RE : ZC[ZN[t]] || (x.price <= q1 ? GR : x.price <= q2 ? YE : OR));
      const nowH = new Date(); nowH.setMinutes(0, 0, 0); const nk = nowH.getTime();
      const got = {}; for (const r of rows || []) got[r.t] = r.v;
      const slots = []; for (let i = -23; i <= 12; i++) { const t = nk + i * 3600e3; slots.push({ t, past: i <= 0, v: i <= 0 ? got[t] ?? null : (P[t] ? (P[t].el_kw ?? P[t].heat_kw ?? 0) : null), p: P[t] }); }
      const mx = Math.max(0.3, ...slots.map((x) => x.v || 0));
      const W = 420, HB = 90, bw = W / slots.length;
      let svg = `<svg viewBox="0 0 ${W} ${HB + 20}" class="kw">`;
      slots.forEach((x, i) => {
        if (x.v === null) return; const ht = Math.max(1, (HB * x.v) / mx); const col = pc(x.p, x.t);
        svg += `<rect x="${(i * bw + 1).toFixed(1)}" y="${(HB - ht).toFixed(1)}" width="${(bw - 2).toFixed(1)}" height="${ht.toFixed(1)}" rx="1.5" fill="${x.past ? col : 'none'}" stroke="${col}" stroke-width="${x.past ? 0 : 1.5}"${x.past ? '' : ' stroke-dasharray="3 2"'}><title>${hh(new Date(x.t).getHours())}:00 · ${fmt(x.v, 2)} kWh el${x.past ? '' : ' (plan)'}${x.p && x.p.price != null ? ` · ${fmt(x.p.price, 2)} kr/kWh el` : ''}</title></rect>`;
      });
      svg += `<line x1="${(24 * bw).toFixed(1)}" y1="0" x2="${(24 * bw).toFixed(1)}" y2="${HB}" stroke="var(--primary-text-color)" stroke-width="1" stroke-dasharray="2 2"/>`;
      for (const i of [0, 6, 12, 18, 24, 30]) svg += `<text x="${(i * bw).toFixed(1)}" y="${HB + 14}">${hh(new Date(nk + (i - 23) * 3600e3).getHours())}</text>`;
      svg += '</svg>';
      const d0 = new Date(); d0.setHours(0, 0, 0, 0); const t0 = d0.getTime();
      const today = rows ? rows.filter((r) => r.t >= t0).reduce((a, r) => a + r.v, 0) : null;
      const days = []; for (let i = 6; i >= 0; i--) { const a = t0 - i * 864e5; days.push({ a, v: rows ? rows.filter((r) => r.t >= a && r.t < a + 864e5).reduce((x, r) => x + r.v, 0) : null }); }
      const dm = Math.max(0.5, ...days.map((x) => x.v || 0));
      // Samme farve alle dage (orange forveksles med »dyr« i forklaringen; »i dag« står under søjlen)
      const dbar = days.map((x, i) => `<div class="db"><i style="height:${Math.round((48 * (x.v || 0)) / dm)}px"></i><span>${fmt(x.v, 1)}</span><span class="mut">${i === 6 ? 'i dag' : new Date(x.a).toLocaleDateString('da-DK', { weekday: 'short' }).replace('.', '')}</span></div>`).join('');
      let K = '', S = '';
      // Evnen (0.100.0): det, enheden har brugt i hele driftstimer ved samme udetemperatur – det er det, planen regner med
      const ev = at(h, s.plan).evne;
      const evne = ev && ev.nu ? `<div class="sm">Når den kører, bruger den ca. <b>${fmt(ev.nu[0], 2)} kWh el</b> i timen${ev.ude != null ? ` ved ${fmt(Math.round(ev.ude) || 0, 0)} °C ude` : ''}${ev.nu[1] > ev.nu[0] * 1.1 ? ` – op til ${fmt(ev.nu[1], 2)}, når planen beder om mere` : ''} <span class="mut">· lært af ${ev.timer} hele timer</span></div>` : '';
      K += `<div class="b"><div class="pvh">kWh el<span class="mut sm"> · pr. time, 24 t tilbage og planen 12 t frem</span></div>${rows ? svg : '<div class="mut sm">henter …</div>'}`
        + `<div class="sm">${Object.keys(ZN).length ? `<span class="sw" style="background:${GR}"></span>grøn <span class="sw" style="background:${YE}"></span>gul <span class="sw" style="background:${RE}"></span>rød (husets zone)` : `<span class="sw" style="background:${GR}"></span>billig <span class="sw" style="background:${YE}"></span>middel <span class="sw" style="background:${OR}"></span>dyr <span class="sw" style="background:${RE}"></span>rød`} · stiplet = plan</div>`
        + `<div class="sm" style="margin-top:6px">I dag <b>${fmt(today, 1)} kWh el</b> · i går ${M(h, s.e('el_yesterday'), 1, 'kWh el')} · snit 7 døgn ${M(h, s.e('el_week'), 1, 'kWh el')}</div>`
        + evne
        + `<div class="dbs">${dbar}</div>`;
      { // Planens valg af måde (0.71.0): billigste timer først eller varmen tæt på behovet – begge regnet, den billigste bruges
        const mt = at(h, s.plan).metode;
        if (mt && mt.billigst && mt.behov) {
          const mRow = (n, x, b) => `<tr><td>${b ? '<b>' : ''}${n}${b ? ' ◆</b>' : ''}</td><td class="n">${x.timer} t</td><td class="n">${fmt(x.kwh, 1)} kWh el</td><td class="n"><b>${fmt(x.kr, 1)} kr</b></td></tr>`;
          K += how(`airWay-${s.id}`, 'Planen: billigste timer eller tæt på behovet?', `Planen regner begge ud for de samme rum og bruger den billigste, der holder dem.<div class="wrap"><table>${mRow('billigste timer først', mt.billigst, mt.valg === 'billigst')}${mRow('varmen tæt på behovet', mt.behov, mt.valg === 'behov')}</table></div>${esc(da((mt.grund || '').replace(/^./, (c) => c.toUpperCase())))}. Varme lagt længe før behovet er delvist væk, når den skal bruges; til gengæld er de billigste timer billigere. Der skiftes kun, når det sparer mindst 0,5 kr og 3 %.`, 'sm');
        }
      }
      K += '</div>';
      // trinene: hvad hvert trin gør og hvad det lærte trin bruger
      const ase = s.e('air_step'); const asa = at(h, ase);
      if (asa.trin_liste) {
        const cur = num(asa.trin); const L2 = asa.trin_liste; const wmx = Math.max(100, ...L2.map((x) => num(x.w) || 0));
        const eb = Math.max(0, ...L2.map((x) => num(x.grader_pr_kwh_el) || 0));
        let tr = ''; let prevSp = null;
        for (const x of [...L2].reverse()) {
          const w = num(x.w);
          // kilde: egne målinger på trinnet, delt (samme setpunkt med en anden blæser – nat og dag deler viden) eller skøn
          const KS = { delt: ['delt', 'samme temperatur, målt med en anden blæser'], 'skøn': ['skøn', 'skønnet mellem de nærmeste lærte temperaturer'] };
          const mk = (k) => (KS[k] ? ` <span class="mut" title="${KS[k][1]}">(${KS[k][0]})</span>` : '');
          // en ny temperatur begynder med højeste blæser (listen står med højeste trin øverst): tynd streg mellem temperaturerne
          const sep = !asa.efter_data && prevSp !== null && prevSp !== x.setpunkt ? ' style="border-top:1px solid var(--divider-color,#8884);margin-top:2px;padding-top:2px"' : '';
          prevSp = x.setpunkt;
          const nv = num(x.niveau); const nk = asa.trin != null && x.trin === asa.ikke_nok;
          const lowSp = num(asa.laveste); const up = lowSp !== null && num(x.setpunkt) !== null && x.setpunkt < lowSp;
          tr += `<div class="tr${x.trin === cur ? ' on' : ''}${x.trin === asa.mål_trin ? ' mt' : ''}"${sep}><span class="tn">${x.trin}</span><span class="tl2"${nk ? ' title="var ikke nok for lidt siden – prøves ikke igen med det samme"' : ''}>${esc(x.blæser || '')} · ${up ? `<span title="trinnets eget setpunkt er ${fmt(x.setpunkt, 1)} °C – holdes på stigens laveste setpunkt">${fmt(lowSp, 1)} °C ↑</span>` : `${fmt(x.setpunkt, 1)} °C`}${asa['føler'] && nv !== null ? ` <span class="mut">(${sgn(nv, 1)})</span>` : ''}${nk ? ' <span class="mut">✕</span>' : ''}</span>`
            + `<span class="tbar"><i style="width:${w !== null ? Math.round((100 * w) / wmx) : 0}%${x.w_kilde && x.w_kilde !== 'trin' ? ';opacity:.45' : ''}"></i></span><span class="tw">${w !== null ? `${fmt(w, 0)} W${mk(x.w_kilde)}${x['w_målinger'] != null ? ` <span class="mut" title="målinger af forbruget på denne blæser og temperatur">n=${x['w_målinger']}</span>` : ''}${num(x.w_brugt) !== null ? ` <span class="mut" title="samme blæser er målt lavere på en højere temperatur – stigen regner med snittet">→ ${fmt(x.w_brugt, 0)} W</span>` : ''}` : `<span class="mut">ikke målt${x['w_målinger'] ? ` (${x['w_målinger']} af 3 målinger)` : ''}</span>`}${num(x.varme_c_t) !== null ? ` · <b title="varme pr. time til de rum, der mangler den (stigen er sorteret efter det)">${fmt(x.varme_c_t, 2)} °C/t</b>` : num(x.grader_pr_kwh_el) !== null && eb > 0 ? ` · <b title="rummenes varme pr. kWh el i forhold til det bedste trin">${fmt((100 * x.grader_pr_kwh_el) / eb, 0)} %</b>${mk(x.virkning_kilde)}` : ''}</span></div>`;
        }
        // Rummenes varme pr. kWh el for hver blæser: viser, om et fjernt rum får del i varmen ved lav blæser
        const rf = asa.rum_pr_blæser; let rft = '';
        if (rf) {
          const fansL = Object.keys(rf); const roomsL = [...new Set(fansL.flatMap((f) => Object.keys(rf[f])))];
          rft = `<details id="rumBlaeser-${esc(s.id)}"${this._open.has(`rumBlaeser-${s.id}`) ? ' open' : ''}><summary class="sm">°C i rummene pr. kWh el for hver blæser</summary><div class="wrap"><table><tr><th>rum</th>${fansL.map((f) => `<th class="n">${esc(f)}</th>`).join('')}</tr>`
            + roomsL.map((r) => `<tr><td>${esc(r)}</td>${fansL.map((f) => { const v = rf[f][r]; return `<td class="n">${v ? `${fmt(v.grader_pr_kwh_el, 2)}${num(v.usikkerhed) !== null ? ` <span class="mut">±${fmt(v.usikkerhed, 2)}</span>` : ''} <span class="mut">(${v['målinger']}${v['døgn'] != null ? ` kv., ${v['døgn']} døgn` : ''})</span>` : '–'}</td>`; }).join('')}</tr>`).join('')
            + '</table></div><div class="sm mut">°C pr. kWh el (antal kvarterer). ± = usikkerheden (2 standardfejl). Stigen bygger kun på fakta: en blæser tæller først, når den er målt på mindst 3 døgn, og en forskel først, når den er større end usikkerheden – målt pr. driftstime, for det er luftstrømmen, der når ud til et fjernt rum. Rummet ved enheden vælger kun blæseren, når det er det eneste, der mangler varme. Så sorterer tallene stigen efter den varme, trinene giver de rum, der mangler den – fx powerful frem for højeste blæser på en højere temperatur, når kun powerful når et fjernt rum. Rummenes varme læres ikke den første time efter en start; forbruget læres, når trinnet har holdt et kvarter.</div></details>';
        }
        // Hvor langt når varmen? (0.100.5) Varmen i rummene pr. driftstime på hver blæser. Rummet ved enheden står sidst: dér
        // bliver varmen på lav blæser. Det er synligt, for det er det, stigen vælger blæser efter
        if (rf) {
          const per = (f, r) => { const v = (rf[f] || {})[r]; return v && num(v.grader_pr_time) !== null ? v : null; };
          const unitR = asa['føler']; const ls = asa['luftstrøm'] || {};
          const roomsH = [...new Set(Object.keys(rf).flatMap((f) => Object.keys(rf[f]).filter((r) => per(f, r))))].sort((x, y) => (x === unitR) - (y === unitR));
          const fansH = Object.keys(rf).filter((f) => roomsH.some((r) => per(f, r)));
          if (fansH.length > 1) {
            const cell = (f, r) => { const v = per(f, r); const b = ls[r] && ls[r].sikker && ls[r].bedst === f; return `<td class="n">${v ? `${b ? '<b>' : ''}${fmt(v.grader_pr_time, 2)} °C${b ? '</b>' : ''} <span class="mut">±${fmt(v.usikkerhed_t, 2)}</span>` : '–'}</td>`; };
            const rows = roomsH.map((r) => `<tr><td>${esc(r)}${r === unitR ? ' (ved enheden)' : ''}</td>${fansH.map((f) => cell(f, r)).join('')}</tr>`).join('');
            const barred = (f) => fansH.includes(asa.maks_blæser) && fansH.indexOf(f) > fansH.indexOf(asa.maks_blæser);
            const say = Object.entries(ls).map(([r, x]) => (!x.sikker ? `<b>${esc(r)}</b>: ingen sikker forskel mellem blæserne endnu.`
              : `<b>${esc(r)}</b> får mest på ${esc(x.bedst)}: ${fmt(x.bedst_c_t, 2)} °C i timen mod ${fmt(x.mindst_c_t, 2)} på ${esc(x.mindst)}. ${barred(x.bedst) ? `Maks. blæser er sat til ${esc(asa.maks_blæser)}, så ${esc(x.bedst)} bruges ikke nu.` : `Mangler rummet varme, vælges ${esc(x.bedst)}.`}`)).join('<br>');
            S += `<div class="b" data-s="reach"><div class="pvh">Hvor langt når varmen?<span class="mut sm"> · °C pr. driftstime på hver blæser</span></div><div class="wrap"><table><tr><th>rum</th>${fansH.map((f) => `<th class="n">${esc(f)}</th>`).join('')}</tr>${rows}</table></div>${say ? `<div style="margin-top:4px">${say}</div>` : ''}</div><!--/reach-->`;
          }
        }
        S += `<div class="b"><div class="pvh">Stigen<span class="mut sm"> · ${asa.nat ? 'nat' : 'dag'}, ${asa.min_blæser ? `blæser ${esc(asa.min_blæser)}–${esc(asa.maks_blæser || '–')}` : `maks. blæser ${esc(asa.maks_blæser || '–')}`}${asa.prioritet ? ` · ${esc(OPT_NAMES[asa.prioritet] || asa.prioritet)}` : ''} · nu trin ${cur ?? '–'}${asa.efter_data ? ` · sorteret efter varme til ${esc(Object.keys(asa.efter_data.rum || {}).join(' og '))}${asa.efter_data.fravalgt ? ` (${asa.efter_data.fravalgt} af ${asa.efter_data.trin_i_alt} trin fravalgt)` : ''}` : asa['venter_på_data'] ? ` · fast stige – ${esc(asa['venter_på_data'])}` : ''}${asa.el_mål_w ? ` · planens el-mål ${fmt(asa.el_mål_w / 1000, 1)} kW el${asa.mål_trin != null ? ` (trin ${asa.mål_trin})` : ' (lærer stadig trinene)'}` : ''}${asa.kører_nu ? ` · kører nu: ${esc(String(asa.kører_nu).replace(/\s*[+−-]+\d+([.,]\d+)?$/, ''))}${cl && cl.attributes.temperature != null ? `, setpunkt ${fmt(num(cl.attributes.temperature), 1)} °C` : ''}` : ''}${asa.afrimninger_24t ? ` · ${asa.afrimninger_24t} afrimning${asa.afrimninger_24t === 1 ? '' : 'er'} det seneste døgn${asa.seneste_afrimning ? ` (seneste ${when(asa.seneste_afrimning)})` : ''}` : ''}</span></div>`
          + `<div class="sm" style="margin-bottom:4px">${esc(da(asa.grund || ''))}${asa.styrer ? '' : ' <span class="mut">(anbefaling – Varmemodel styrer ikke)</span>'}</div><div class="trs" data-e="${esc(ase)}">${tr}</div><div class="sm mut" style="margin-top:4px"><b style="color:var(--info-color,#3b82c4)">Fyldt blå</b> = trinnet nu · <b>stiplet ramme</b> = planens mål-trin · <span style="color:#f2711c">orange bjælke</span> = lært forbrug (W) · ✕ = var ikke nok for lidt siden</div>${how(`stHow-${s.id}`, 'Sådan virker stigen', `${asa['føler'] ? `• Trinene måles fra føleren ved enheden (nu ${fmt(asa['føler_temp'], 1)} °C); (±x) = trinnets afstand til den. Laveste trin = varmepumpens laveste effekt${num(asa.laveste) !== null ? `, aldrig under ${fmt(asa.laveste, 1)} °C (↑)` : ''}; højeste ${fmt(asa.top, 1)} °C.<br>• Laveste trin ligger ${fmt(asa['laveste_under_føleren'], 1)} °C under føleren${num(asa['stopper_selv_under_føleren']) !== null ? ` – målt: ${fmt(asa['stopper_selv_under_føleren'], 1)} °C under stopper varmepumpen selv (${asa['stop_målt']} stop)` : ' (aftalt tal, til varmepumpens egne stop er målt)'}${num(asa['løft_ved_enheden']) !== null ? `. Dens egen luft løfter føleren ${fmt(asa['løft_ved_enheden'], 1)} °C, mens den kører` : ''}.<br>` : ''}`
            + '• <b>Pause</b>: er der så varmt ved enheden, at varmepumpen selv ville stoppe på højeste setpunkt, slukker Varmemodel og starter først, når der er plads til en lang kørsel. En start varer mindst 60 min., et stop 30 min.<br>'
            + '• <b>Op</b>, når et rum er under sit gulv: blæseren først, så temperaturen. <b>Ned</b>, når alle rum har overskud: ét trin ad gangen. Et trin, der lige var for lidt, prøves først igen efter dobbelt så lang tid med overskud.<br>'
            + '• Forbruget (W) er trinnets egne målinger (n = antal, mindst 3). % = varme i rummene pr. kWh el mod det bedste trin.<br>'
            + '• <b>Efter data</b>: når mindst to blæsere er målt i 3 døgn, og forskellen er større end usikkerheden, sorteres trinene efter varmen til de rum, der mangler den. Ellers kører den faste stige.<br>'
            + '• Prioritet: <b>økonomi</b> prøver et trin i 30 min.; <b>balance</b> skruer op under 0,2 °C/t; <b>komfort</b> et trin op hvert kvarter.')}${rft}</div>`;
      }
      L += settingsPanel(h, s);
      const ck = Object.entries(pa.rooms_check || {}).filter(([n]) => (s.rooms || []).some((r) => r.name === n));
      const ckHit = ck.filter(([, x]) => (x.status || (Math.abs(x['afvigelse']) <= 0.2 ? 'ramt' : '')) === 'ramt').length;
      const R = `<div class="pvh">${esc(s.name)}${ck.length ? `<span class="mut sm"> · forudsigelse ramt ${ckHit}/${ck.length}</span>` : ''}</div><div class="sm" style="margin-bottom:6px">${(c.hours || [0, 3, 6, 12]).map((x) => `<span class="pill${x === k ? ' on' : ''}" data-k="${x}">${x === 0 ? 'nu' : `om ${x} t`}</span>`).join(' ')}</div>`
        + this.bento(h, vm, c.floor, k, { unit, unitEntity: sc.climate, unitName: s.name, heatFor: (() => { const r0 = st(h, s.e('air_rooms')); return r0 ? (r0.state === 'none' ? [] : String(r0.state).split(' + ')) : null; })() })
        + `<div class="sm mut bleg" style="margin-top:8px"><span class="grad"></span><span>under gulvet</span><span>godt</span><span>loftet</span></div>`
        + `<div class="sm mut" style="margin-top:4px;line-height:1.6">Kurve: 12 t målt, stiplet = forudsigelse. Ventet = forudsagt for 6 t siden (<span class="orange">over</span> / <span class="blue">under</span>). <b style="color:${RE}">!</b> = afviger mere end normalt. <span style="color:${OR}">◆</span> = tættest på gulvet. ✎ = ret gulvet. Tryk på et rum for detaljer.</div>`;
      // Venstre: varmepumpen, ventilationen og indstillingerne. Højre: etagen og under den kWh og stigen side om side
      return `<div class="pv"><div class="pvl">${L}</div><div class="pvr">${R}<div class="pv2">${K}${S}</div></div></div>`;
    }
    // Historik til fremløbsgrafen (12 t): målt fremløb og retur, kompressoren og målet i varmepumpen – hentes højst hvert 5. min.
    flowHist(h, main, f) {
      const key = main.id, now = Date.now(); this._fhc = this._fhc || {};
      const c = this._fhc[key];
      if ((!c || now - c.t > 300000) && !(c && c.loading)) {
        const ids = [f.flow_temp, f.return_temp, f.compressor, f.flow_target, main.e('loop_pump_running')].filter(Boolean);
        this._fhc[key] = { ...(c || {}), t: c ? c.t : 0, loading: true };
        if (ids.length && h.callWS) h.callWS({ type: 'history/history_during_period', start_time: new Date(now - 12 * 3600000).toISOString(),
          entity_ids: ids, minimal_response: false, no_attributes: false, significant_changes_only: false })
          .then((r) => { this._fhc[key] = { t: Date.now(), data: r || {}, loading: false }; if (this._draw) this._draw(); })
          .catch(() => { this._fhc[key] = { t: Date.now(), data: {}, loading: false }; });
      }
      return (this._fhc[key] || {}).data || {};
    }
    // Graf 12 t tilbage og 12 t frem: målt fremløb (ud) og retur (ind), målet som trappe, planens timer frem, loftet,
    // og tre spor forneden: blokeret, kompressor on og gulvkredsens pumpe (0.66.0)
    flowChart(h, main, fs, f) {
      const hist = this.flowHist(h, main, f);
      const now = Date.now(), t0 = now - 12 * 3600000, t1 = now + 12 * 3600000;
      const ser = (eid, attr) => (hist[eid] || []).map((x) => ({ t: (x.lu ?? x.lc ?? 0) * 1000, v: attr ? num((x.a || {})[attr]) : num(x.s), s: x.s }));
      const ud = ser(f.flow_temp).filter((x) => x.v !== null), ind = ser(f.return_temp).filter((x) => x.v !== null);
      const tg = f.flow_target ? ser(f.flow_target, 'temperature').filter((x) => x.v !== null) : [];
      const comp = ser(f.compressor);
      const pump = main.e('loop_pump_running') ? ser(main.e('loop_pump_running')) : [];
      const pa = at(h, main.plan); const fut = (pa.plan || []).map((x) => ({ t: Date.parse(x.t), v: x.heat_kw > 0 ? num(x.flow) : null, b: !!x.blocked }));
      const past = (pa.history || []).map((x) => ({ t: Date.parse(x.t), b: !!x.blocked }));
      // Røde perioder med kvarterer (fx 06:30–10:15); ældre versioner har kun timerne
      const reds = (pa['røde_perioder'] || []).map((x) => [Date.parse(x.fra), Date.parse(x.til)]).filter((x) => !isNaN(x[0]) && !isNaN(x[1]));
      const vals = [...ud, ...ind, ...tg].map((x) => x.v).concat(fut.map((x) => x.v), [fs.loft, fs.mål, fs.bund]).filter((x) => x !== null && x !== undefined);
      const lo = Math.floor((Math.min(...vals) - 1) / 2) * 2, hi = Math.ceil((Math.max(...vals) + 1) / 2) * 2;
      // 0.66.0: mindre lærred (større tekst på mobil), og tilstande som tre spor under grafen i stedet for baggrundsstriber
      const W = 480, L = 78, R = 8, T = 8, P = 170, PB = T + P, LN = PB + 26, LH = 10, LG = 15, H = LN + 3 * LG + 2;
      const B = H - PB;
      const X = (t) => L + ((Math.min(Math.max(t, t0), t1) - t0) / (t1 - t0)) * (W - L - R), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * P;
      const hhmm = (t) => { const d = new Date(t); return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
      let g = '<style>.fx{font-size:13px;fill:var(--secondary-text-color,#999)}.fl{font-size:12px;fill:var(--secondary-text-color,#999)}</style>';
      for (let v = lo; v <= hi; v += 2) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--divider-color,#888)" stroke-width="0.5" opacity="${v % 4 === 0 ? 0.8 : 0.35}"/>` + (v % 4 === 0 ? `<text x="${L - 5}" y="${Y(v) + 4}" text-anchor="end" class="fx">${v}°</text>` : '');
      const h0 = Math.ceil(t0 / (3 * 3600000)) * 3 * 3600000;
      for (let t = h0; t <= t1; t += 3 * 3600000) g += `<line x1="${X(t)}" x2="${X(t)}" y1="${T}" y2="${PB}" stroke="var(--divider-color,#888)" stroke-width="0.4" opacity="0.6"/><text x="${X(t)}" y="${PB + 16}" text-anchor="middle" class="fx">${hhmm(t)}</text>`;
      // Spor: blokeret (rød), kompressor on (orange), gulvkredsens pumpe kører (blå)
      const lane = (i, label, segs, col) => {
        const y = LN + i * LG;
        let r = `<text x="${L - 5}" y="${y + LH - 1}" text-anchor="end" class="fl">${label}</text><rect x="${L}" y="${y}" width="${W - L - R}" height="${LH}" fill="var(--divider-color,#888)" opacity="0.15" rx="2"/>`;
        for (const [a, b] of segs) if (b > t0 && a < t1) r += `<rect x="${X(a)}" y="${y}" width="${Math.max(1.5, X(b) - X(a))}" height="${LH}" fill="${col}" rx="1"/>`;
        return r;
      };
      const runs = (ev, want) => { const out = []; let st = null; for (const x of [...ev, { t: now, s: 'end' }]) { if (st !== null && x.t > st) out.push([st, x.t]); st = x.s === want ? Math.max(x.t, t0) : null; } return out; };
      const blk = reds.length ? reds : [...past, ...fut].filter((x) => x.b).map((x) => [x.t, x.t + 3600000]);
      g += lane(0, 'blokeret', blk, '#d6453d') + lane(1, 'kompressor', runs(comp, 'on'), OR);
      if (pump.length) g += lane(2, 'gulvkreds', runs(pump, 'on'), BL);
      const line = (pts, col, w, dash) => { const p2 = pts.filter((x) => x.t >= t0 - 3600000); if (p2.length < 1) return ''; return `<polyline points="${p2.map((x) => `${X(x.t)},${Y(x.v)}`).join(' ')} ${X(now)},${Y(p2[p2.length - 1].v)}" fill="none" stroke="${col}" stroke-width="${w}"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`; };
      const step = (pts, col, w, dash, end) => { if (!pts.length) return ''; let d = ''; let last = null; for (const x of pts) { const xx = X(x.t), yy = Y(x.v); d += last === null ? `M${xx},${yy}` : `H${xx}V${yy}`; last = yy; } d += `H${X(end)}`; return `<path d="${d}" fill="none" stroke="${col}" stroke-width="${w}"${dash ? ` stroke-dasharray="${dash}"` : ''}/>`; };
      g += line(ind, BL, 1.6) + line(ud, OR, 2.4);
      g += step(tg.filter((x) => x.t >= t0 - 12 * 3600000), 'var(--primary-text-color,#ddd)', 2, '6 3', now);
      // Planens timer frem (fremløb i varmetimerne)
      let fp = ''; for (const x of fut) if (x.v !== null && x.t + 3600000 > now) fp += `<line x1="${X(Math.max(x.t, now))}" x2="${X(x.t + 3600000)}" y1="${Y(x.v)}" y2="${Y(x.v)}" stroke="var(--secondary-text-color,#999)" stroke-width="2.2" stroke-dasharray="4 3"/>`;
      g += fp;
      // Bunden: gulvenes neutrale retur + løftet – søgningen går aldrig under den (under den køler vandet gulvene)
      if (fs.bund != null) g += `<line x1="${L}" x2="${W - R}" y1="${Y(fs.bund)}" y2="${Y(fs.bund)}" stroke="#2e9e5b" stroke-width="1.2" stroke-dasharray="4 3"/><text x="${L + 4}" y="${Y(fs.bund) + 14}" class="fx" style="fill:#2e9e5b">bund ${fmt(fs.bund, 0)}</text>`;
      if (fs.loft != null) g += `<line x1="${L}" x2="${W - R}" y1="${Y(fs.loft)}" y2="${Y(fs.loft)}" stroke="var(--secondary-text-color,#999)" stroke-width="1" stroke-dasharray="1 3"/><text x="${W - R - 2}" y="${Y(fs.loft) - 4}" text-anchor="end" class="fx">loft ${fmt(fs.loft, 0)}</text>`;
      g += `<line x1="${X(now)}" x2="${X(now)}" y1="${T}" y2="${LN + 3 * LG - 4}" stroke="var(--primary-text-color,#ddd)" stroke-width="1" stroke-dasharray="2 2"/><text x="${X(now) + 4}" y="${T + 12}" class="fx">nu</text>`;
      const loading = !Object.keys(hist).length;
      return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;margin-top:6px" role="img" aria-label="Fremløb: målt, mål og planens timer 12 timer tilbage og frem">${g}</svg>`
        + `<div class="sm mut">${loading ? 'henter historik … · ' : ''}<span style="color:${OR}">━</span> fremløb (ud) · <span style="color:${BL}">━</span> retur (ind) · ╍ mål i varmepumpen · ╌ planens timer frem · <span style="color:#2e9e5b">╌</span> bund${fs.bund_fra ? ` (${esc(fs.bund_fra)})` : ''} · ┄ loft</div>`;
    }
    // Søg laveste fremløb: status i klart sprog, mål/målt/loft, graf, lært pr. udetemperatur og »Sådan virker det«
    flowPanel(h, main, vm) {
      if (!main) return '';
      const set = hotWaterBox(h, vm, main, this._open && this._open.has('vvPlan')) + priorityBox(h, vm, main) + settingsPanel(h, main, 'Indstillinger') + iceBox(h, main) + compareBox(h, main);
      const ca = at(h, main.e('command')); const fs = ca.flow_search;
      if (!fs) {
        // Planens fremløb gælder (komfort, eller ingen rum at søge efter): sig det, så boksen ikke bare mangler
        const prio = (st(h, vm && vm.e('priority')) || {}).state;
        const planBox = ca.flow_mode === 'plan' ? `<div class="b"><div class="pvh">Fremløb · planens fremløb</div><div class="sm">${prio === 'comfort'
          ? 'Prioriteten er komfort: planens fremløb skrives direkte til varmepumpen. På økonomi og balance søger Varmemodel i stedet det laveste fremløb, der holder rummene.'
          : 'Ingen rum med en grænse at søge efter: planens fremløb skrives direkte til varmepumpen. Giv rummene en mindste-temperatur, så søger Varmemodel det laveste fremløb på økonomi og balance.'}${ca.flow_setpoint != null ? ` Planens fremløb nu: ${fmt(ca.flow_setpoint, 0)} °C.` : ''}</div></div>` : '';
        return planBox || set ? `<div class="pv2">${planBox}${set}</div>` : '';
      }
      const f = sensorsOf(h, main);
      const SC = { forvarmer: ['forvarmer', '#d6453d'], holder: ['holder', '#2e9e5b'], hæver: ['hæver', '#e0702a'], loft: ['ved loftet', '#e0702a'], sænker: ['sænker', '#3b8ad8'], løfter: ['løfter', '#e0a02a'], start: ['starter', '#e0a02a'], slukket: ['off', '#8a9198'] };
      const [stxt, scol] = SC[fs.forvarmer && !fs.slukket ? 'forvarmer' : fs.status] || [fs.status || '–', '#8a9198'];
      const chip = `<span class="pill" style="background:${scol};color:#fff;border-color:${scol}">${esc(stxt)}</span>`;
      const ud = sv(h, f.flow_temp), ind = sv(h, f.return_temp);
      const n3 = (lbl, v, sub) => `<div class="fsc"><div class="mut sm">${lbl}</div><div class="fsv">${v}</div>${sub ? `<div class="mut sm">${sub}</div>` : ''}</div>`;
      const værn = fs.værn && !fs.slukket ? `${fs.værn.grund === 'opstart' ? 'opstartsløft' : 'stopværn'} (søgning ${fmt(fs.mål, 0)})` : null;
      // Målet, der faktisk står i varmepumpen; venter et nyt (fx forvarmning, der højst ændres hvert kvarter): »→ 35 °C kl. 13:47«
      const want = fs.mål_nu ?? fs.mål, inVp = fs.mål_vp;
      const op = fs.opvarmning || null;
      const opNu = op && op.aktiv && !fs.slukket ? `opvarmning (${op.plan_nu ? 'planens effekt i timen' : (OPT_NAMES[op.trin] || op.trin) + (op.fuld_nu ? ' – mere effekt, billigere' : '')}): retur + ${fmt((op['løft'] ?? 0) + (op.plan_nu ? 0 : op.trim || 0), 0)} °C` : null;
      const why = værn || opNu || (fs.forvarmer ? `forvarmer +${fmt(fs.forvarmer, 0)} °C (søgning ${fmt(fs.mål, 0)})` : 'søger laveste');
      // Opvarmning: prioritetens løft over returen (lært) – så hårdt presses varmepumpen på vej mod planens fremløb
      let opBox = '';
      if (op) {
        const lv = (k) => { const x = (op.valg || {})[k]; const b = op.trin === k; return `${b ? '<b>' : ''}${OPT_NAMES[k]}${b ? ' ◆</b>' : ''} ${x ? `retur + ${fmt(x['løft'], 0)} °C ≈ ${fmt(x.kw, 1)} kW` : 'direkte (intet loft)'}`; };
        const komf = `${op.trin === 'comfort' ? '<b>komfort ◆</b>' : 'komfort'} målet direkte${op.fuld ? ` (alt, hvad den kan: ≈ ${fmt(op.fuld.kw, 1)} kW fra retur + ${fmt(op.fuld['løft'], 0)} °C)` : ''}`;
        const nu = op.aktiv && !fs.slukket ? ` Nu: højst ${fmt(op.loft_nu, 0)} °C på vej mod ${fmt(op['mål'], 0)} °C${op.kw_målt != null ? `, målt ${fmt(op.kw_målt, 1)} kW` : ''}${op.trim ? ` (løftet hævet ${op.trim} °C: effekten lå under den laveste stabile)` : ''}.` : '';
        const tab = (op.tabel || []).map((r) => `<tr><td class="n">+${fmt(r[0], 0)} °C</td><td class="n"><b>${fmt(r[1], 1)} kW</b></td><td class="n mut">${r[2]}</td></tr>`).join('');
        const cv = (op.valg || {})[op.trin];
        const head = 'Opvarmning efter prioritet'; void cv;
        // Økonomi og effekt (0.70.0): planens eget regnestykke – rolig drift mod mere effekt i billigere timer
        const ef = op.trin === 'economy' ? op.effekt : null;
        const efRow = (n, x, b) => `<tr><td>${b ? '<b>' : ''}${n}${b ? ' ◆</b>' : ''}</td><td class="n">${x.timer} t</td><td class="n">${fmt(x.kwh, 1)} kWh varme</td><td class="n"><b>${fmt(x.kr, 1)} kr</b></td></tr>`;
        const efBox = ef ? `<div class="sm" style="margin-top:6px"><b>Økonomi: rolig drift eller mere effekt?</b> Planen regner begge ud med gulvet, som det står, og de samme rum.</div><div class="wrap"><table>${efRow(`rolig drift (højst ca. ${fmt(ef.kw, 1)} kW)`, ef.rolig, ef.valg === 'rolig')}${efRow(ef.fuld.timer_fuld ? `mere effekt i ${ef.fuld.timer_fuld} ${ef.fuld.timer_fuld === 1 ? 'time' : 'timer'} (op til ${fmt(ef.fuld.kw, 1)} kW)` : 'mere effekt i billigere timer', ef.fuld, ef.valg === 'fuld')}</table></div><div class="sm mut">${ef.valg === 'fuld' && ef.holder ? `Mere effekt er valgt, så rummene er varme, før de dyre timer kommer: ${fmt(ef.under_gulv.fuld, 1)} gradtimer under gulvet mod ${fmt(ef.under_gulv.rolig, 1)} med rolig drift.` : ef.valg === 'fuld' ? `Mere effekt sparer ${fmt(ef.spar, 1)} kr.` : esc(da((ef.grund || '').replace(/^./, (c) => c.toUpperCase())) + '.')} Mere effekt bruges, når den sparer mindst 1 kr og 5 % – eller når et rum ellers går under gulvet ind i de dyre timer.</div>` : '';
        opBox = (op.rummene_bestemmer ? `<div class="sm amber" style="margin-top:6px">Trinnets effekt dækker ikke husets behov nu (${fmt(op.behov_kw, 1)} kW) med margen – rummene bestemmer selv.</div>` : '')
          + `<details id="fsLift"><summary class="sm">${esc(head)}</summary><div class="sm" style="margin-top:4px">Så højt står målet over returen på vej mod planens fremløb: ${lv('economy')} · ${lv('balance')} · ${komf}.${esc(nu)}</div><div class="wrap"><table><tr><th class="n">mål over retur</th><th class="n">varme</th><th class="n">portioner</th></tr>${tab}</table></div>`
          + `<div class="sm mut" style="margin-top:4px">Varmepumpen regulerer selv fremløbet til målet, så løftet over returen bestemmer effekten. Median af husets egne 5-minutters portioner i stabil drift${op['lært'] ? `, lært ${esc(when(op['lært']))}` : ''}. Økonomi: løftet, der giver effekten midt i varmepumpens område – mellem den laveste, den holder stabilt, og den største. Har planen lagt mindre i timen, følger løftet planens effekt ned; mere bruges kun, når det er billigere. Balance: midt imellem økonomiens effekt og den største. Fremløbet følger returen op, til planens mål er nået; opstartsløft og stopværn gælder stadig.</div>${efBox}</details>`;
      }
      const pend = !fs.slukket && inVp != null && want != null && Math.abs(want - inVp) >= 1;
      // Gulvenes neutrale retur: returen ved fordeleren, når gulvkredsen cirkulerer uden varme – bunden for målet er den + 3 °C
      const nr = fs.neutral_retur, fd = fs.fordeler;
      const nrSub = nr ? (nr.v != null ? `bund ${fmt(fs.bund, 0)} °C${fs.bund_fra ? ' = ' + esc(fs.bund_fra) : ''} · målt ${esc(when(nr['målt']))}${nr.via ? ' (' + esc(nr.via === 'slukket' || nr.via === 'off' ? 'kompressor off' : 'under ' + nr.via) + ')' : ''}`
        : nr.for_gammel ? `seneste ${fmt(nr.seneste, 1)} °C er over et døgn gammel – venter på en ny måling` : 'måles, når gulvkredsen har cirkuleret 10 min. uden varme') : '';
      const fdTxt = fd && fd.ind != null ? `<br>fordeler ind / retur ${fmt(fd.ind, 1)} / ${fmt(fd.retur, 1)} °C${fd.uden_varme_min != null ? ` · <span class="amber">næsten ingen varme til gulvene i ${fd.uden_varme_min} min.</span>` : ''}` : '';
      const nrBox = nr ? n3('Gulvenes neutrale retur', `${nr.v != null ? fmt(nr.v, 1) : '–'} °C`, nrSub + fdTxt) : '';
      const nums = `<div class="fsr">${n3('Mål i varmepumpen', `${fmt(fs.slukket || inVp == null ? want : inVp, 0)} °C`,
        fs.slukket ? 'ved næste start' : pend ? `→ ${fmt(want, 0)} °C${fs.mål_kl ? ` kl. ${fs.mål_kl}` : ''} · ${why}` : why)}`
        + `${n3('Loft', `${fmt(fs.loft, 0)} °C`, fs.mål != null && fs.loft != null && fs.loft > fs.mål ? `${fmt(fs.loft - fs.mål, 0)} °C over målet` : 'det lærte fremløb + margen')}`
        + `${nrBox}</div>`;
      const lært = Object.entries(fs.lært || {}).sort((a, b) => +a[0] - +b[0]).map(([k, v]) => `<tr><td>${String(+k).replace('-', '−')}…${String(+k + 5).replace('-', '−')} °C ude</td><td class="n"><b>${fmt(v, 0)} °C</b></td></tr>`).join('');
      const box = `<div class="b"><div class="pvh">Fremløb · søg laveste ${chip}</div>`
        + `<div style="margin:4px 0 6px;font-size:14px">${esc(da(fs.tekst || ''))}</div>` + nums + this.flowChart(h, main, fs, f) + opBox
        + (lært ? `<div class="sm" style="margin-top:6px"><b>Lært laveste fremløb</b><div class="wrap"><table>${lært}</table></div></div>` : '<div class="sm mut" style="margin-top:6px">Lært laveste fremløb: endnu intet.</div>')
        + `<details id="fsHow"${this._open && this._open.has('fsHow') ? ' open' : ''}><summary class="sm">Sådan virker det</summary><div class="sm mut" style="margin-top:4px">`
        + `På økonomi og balance starter varmepumpen ved retur + 3 °C og holder målet lavt (på komfort skrives planens fremløb direkte, og søgningen er slået fra). Planen regner med samme mål, så forudsigelser og »ventet« passer med det, der kører, og den lægger flere timer med lavt fremløb.<br>`
        + `<b>Varmemodel bestemmer start og stop</b> – varmepumpens egen termostat skal ikke nå at stoppe kompressoren (start/stop slider):<br>`
        + `• opstartsløft: når kompressoren står, de første 20 min. efter en start og under og 20 min. efter en afrimning skrives mindst retur + startløftet (nu ${fmt(fs.startløft ?? 3, 1)} °C) – varmepumpen kører lavt flow i opstarten, så fremløbet skyder over målet<br>`
        + `• stopværn: mens kompressoren kører, holdes målet højst 2 °C under fremløbet, så det aldrig når varmepumpens stopgrænse (målet + ca. 4 °C) – også på laveste effekt. Aldrig over loftet<br>`
        + `• startløftet læres af korte kørsler (stop inden for 20 min. efter en start eller afrimning): målet dengang − returen + 1 °C; en start, der kommer igennem opstarten, sænker det 0,25 °C<br>`
        + `• +1 °C pr. time, når et rum er på vej under gulvet inden for 3 timer (målt tendens over 2 timer)<br>• +2 °C pr. halve time, når et rum er under gulvet og ikke på vej op<br>`
        + `• +1 °C, når kompressoren alligevel stopper efter længere drift (målet er under varmepumpens laveste ydelse)<br>• −1 °C hver anden time, når alle rum er mindst 0,5 °C over gulvet og stabile<br>`
        + `• opvarmning: på vej mod planens fremløb holdes målet højst prioritetens løft over returen (økonomi og balance) og følger den op, mens gulvet varmes – komfort går direkte til målet. Dækker trinnets effekt ikke husets behov med en fjerdedel i margen, bestemmer rummene selv<br>`
        + `• forvarmning: kan flere timer ved søgningens mål ikke holde rummene gennem en blokering, hæver planen fremløbet – vist som »forvarmer«. Op til loftet på alle trin; derover afgør »Prioritet«, hvor meget af det opnåelige der købes (højst det fremløb, varmepumpens største effekt giver)<br>`
        + `• søgningen går aldrig over loftet: det fremløb, huset selv brugte ved udetemperaturen. Planen hæver selv over det efter »Prioritet«, når det hjælper rummene. Timer, hvor Varmemodel selv satte fremløbet, tæller ikke med i det lærte – ellers ville loftet lære af sig selv og falde. Beder et rum om mere, mens målet står ved loftet, vises »ved loftet«<br>`
        + `• bund: målet går aldrig under gulvenes neutrale retur + 3 °C. Den neutrale retur er fordelerens retur, når gulvkredsen har cirkuleret mindst 10 min. uden at få varme (kompressoren står eller laver varmt vand) og ind og retur ligger inden for 0,3 °C – så er det gulvenes egen varme, der kommer tilbage. Under den køler vandet gulvene i stedet for at varme dem. Starten regnes også fra den, ikke fra varmepumpens egen føler, der efter stilstand viser vandet, der har stået koldt i udedelen<br>`
        + `• under drift følger bunden gulvene op: mindst fordelerens retur lige nu + 1 °C; ved næste måling af den neutrale retur kan den falde igen<br>`
        + `• +1 °C, når fordelerens ind − retur er under 0,3 °C i 20 min. under drift: gulvkredsen får næsten ingen varme – højst 3 °C i alt. Varer det en time (eller står gulvkredsens pumpe, mens kompressoren kører), kommer der en besked: så er det pumpen eller en ventil, ikke fremløbet<br>`
        + `• det laveste fremløb pr. udetemperatur læres, når målet har holdt alle rum over gulvet i 3 timer<br>`
        + `• rummet, der bestemmer, er markeret med ◆ i rumlisten; pilen viser rummets tendens.</div></details></div>`;
      return `<div class="pv2">${box}${set}</div>`;
    }
    airPlan(h, s) {
      const ps = st(h, s.plan); if (!ps) return 'plan: –';
      const pa = ps.attributes || {}; const k = ps.state;
      let t = `plan: ${PS[k] || k}`;
      if (k === 'heat') t += ` ${fmt(pa.el_kw ?? pa.heat_kw)} kW el` + (pa.next_off ? ` · stop ${when(pa.next_off)}` : '');
      else if (pa.next_on) t += ` · start ${when(pa.next_on)}`;
      const pt = preText(h, s, true);
      return pt ? `${t} · ${pt}` : t;
    }
    tallSvg(h, vm, main, air, D) {
      const c = this._c, p = this.pills(h, D, main); let g = '';
      const P = (x, y, w, v, ht = 34) => (v ? PILL(x, y, w, ht, v[0], v[1], v[2] || {}) : '');
      const ex = (c.extra || []).map((x) => ({ n: x.name, e: x.entity }));
      const cols = [{ n: 'ude nu', e: D.outdoor }, ...(D.out24 ? [{ n: 'snit 24 t', e: D.out24 }] : []), ...ex].slice(0, 3);
      const vv = main && (D.f.dhw || p.tank); const uw = vv ? 245 : 500;
      g += BOX(10, 10, uw, 100, ex.length ? 'Ude og andre' : 'Ude');
      cols.forEach((x, i) => { const cx = Math.round(10 + (uw * (i + 0.5)) / cols.length); g += TX(cx, 56, x.n, 'm c') + PILL(cx, 84, Math.min(110, uw / cols.length - 8), 32, `${fmt(sv(h, x.e))} °C`, x.e); });
      let y = 125;
      if (main) {
        const sc = this.sc(main.name);
        if (vv) g += BOX(265, 10, 245, 100, 'Varmt vand') + TX(327, 56, 'beholder', 'm c') + TX(447, 56, 'laver nu', 'm c') + (p.tank ? P(327, 84, 105, p.tank) : '') + P(447, 84, 110, p.vv);
        g += BOX(10, 125, 500, 235, `${main.name} · ${sc.model || 'varmepumpe'}`);
        g += P(135, 180, 230, p.status) + TX(135, 212, p.plan, 'm c', D.differs ? ` style="fill:${YE};font-weight:700"` : '');
        // Varmepumpens egne ind → ud står samlet i midten (de måler inde i varmepumpen – ved varmt vand tankens kreds),
        // ikke lodret over rørenes følere D og A, så de ikke ligner to målinger af samme rør; flowet nederst mod rørene
        g += P(385, 180, 230, p.cop) + P(160, 250, 170, p.ind) + TX(260, 256, '→', 'm c') + P(370, 250, 200, p.ud) + P(260, 320, 230, p.flow);
        if (p.drift) g += TX(260, 353, p.drift.lang, 'm c', p.drift.ex);
        const bp = !!c.bypass, bf = !!c.buffer;
        g += PATH('M440 360 V776', 'hot', true) + PATH('M80 780 V364', 'cold', true);
        if (bp) {
          g += PATH(bf ? 'M427 450 H300 V560 H152' : 'M427 450 H93', p.byp && !p.byp.on ? 'idle' : 'ovl', true, true) + TEE(440, 450) + TX(424, 482, c.bypass_name || 'kortslutning', 'm r');
          g += p.byp ? TX(bf ? 170 : 200, bf ? 632 : 440, p.byp.t1, 'm', p.byp.on ? ` style="fill:${YE};font-weight:700"` : '') + TX(bf ? 170 : 200, bf ? 650 : 458, p.byp.t2, 'm')
            : TX(bf ? 170 : 200, bf ? 632 : 440, 'fremløb ↔ retur', 'm');
        }
        if (p.pump) g += '<rect x="370" y="500" width="140" height="70" rx="35" class="comp"/>' + TX(450, 530, sc.pump_name || 'Pumpe', 'ttl') + P(440, 554, 112, p.pump, 24);
        // 0.61.1: gulvkredsens flow (»målt … L/min · … kW«, ca. 220 px tekst) til venstre for røret under pumpen – før 150 bred
        // midt under pumpen, så teksten løb ind i pumpens ramme og ud over kortets kant
        if (p.loopflow && p.pump) g += P(312, 600, 236, p.loopflow, 24);
        if (bf) g += '<rect x="10" y="520" width="140" height="80" rx="8" class="comp"/>' + TX(80, 556, sc.buffer_name || 'Buffer', 'ttl') + TX(80, 578, 'i returen', 'm c');
        // Følerne i samme søjler som varmepumpens ind (x 135) og ud (x 385); smalle, så de går fri af cirklerne på rørene
        if (p.a) g += SEN(440, 405, 'A') + TX(385, 381, 'VP ud', 'm c') + P(385, 405, 74, p.a);
        if (p.b) g += SEN(440, 715, 'B') + TX(385, 691, 'manifold ind', 'm c') + P(385, 715, 74, p.b);
        if (p.d) g += SEN(80, 405, 'D') + TX(135, 381, 'VP ind', 'm c') + P(135, 405, 74, p.d);
        if (p.c) g += SEN(80, 715, 'C') + TX(135, 691, 'manifold retur', 'm c') + P(135, 715, 74, p.c);
        if (p.mb) g += P(385, 748, 150, p.mb, 22);
        if (p.mc) g += P(135, 748, 150, p.mc, 22);
        g += BOX(10, 780, 500, 120, `${sc.manifold_name || 'Manifold'} · gulvvarme`);
        g += P(95, 846, 160, p.dthus) + P(260, 846, 150, p.ab) + P(425, 846, 150, p.dc);
        if (p.ab || p.dc) g += TX(260, 886, p.balTxt, 'm c', D.bal ? ` style="fill:${GR};font-weight:700"` : '');
        // titlen står ved y+26 (stor skrift) – etiketterne under den med luft, ellers rører de hinanden
        g += BOX(10, 915, 500, p.cmp ? (p.cmpCnt ? 224 : 210) : 122, 'Energi i dag') + TX(95, 966, 'kWh varme', 'm c') + TX(260, 966, 'kWh el', 'm c') + TX(425, 966, 'COP', 'm c');
        g += P(95, 992, 140, p.vdag, 30) + P(260, 992, 120, p.edag, 30) + P(425, 992, 100, p.copd, 30) + TX(260, 1026, p.igaar, 'm c');
        if (p.cmp) { g += TX(260, 1054, p.cmpT, 'm c'); p.cmp.forEach(([l, v], i) => { g += TX(95 + i * 165, 1076, l, 'm c') + P(95 + i * 165, 1100, 150, v, 24); }); if (p.cmpCnt) g += TX(260, 1122, `energimåler: ${p.cmpCnt}`, 'm c'); }
        y = p.cmp ? (p.cmpCnt ? 1170 : 1156) : 1070;
      }
      const block = (s) => {
        const ds = s.rooms.map((r) => room(h, vm, r)); const chk = ds.filter((d) => d.chk); const hit = chk.filter((d) => d.status === 'ramt').length;
        g += TX(18, y, `${s.name}${chk.length ? ` · ramt ${hit}/${chk.length}` : ''}`, 'hdr'); y += 14;
        let i = 0;
        // to skift i planen fylder en linje mere: så er alle felter lige høje
        const ht = ds.some((d) => turns(d).length > 1) ? 134 : 118;
        for (const d of ds) { g += this.roomRow(h, vm, d, 10 + (i % 2) * 255, y + Math.floor(i / 2) * (ht + 8), 245, ht, true); i++; }
        y += Math.ceil(ds.length / 2) * (ht + 8) + 30;
      };
      if (main) block(main);
      for (const s of air) {
        const sc = this.sc(s.name); const cl = sc.climate ? st(h, sc.climate) : null;
        g += BOX(10, y, 500, 120, `${s.name} · ${sc.model || 'luft-luft'}`);
        const ctx = !cl ? '–' : cl.state === 'off' ? 'off' : `${cl.state === 'heat' ? 'on' : cl.state}${cl.attributes.temperature != null ? ' · mål ' + fmt(num(cl.attributes.temperature)) : ''}`;
        g += PILL(135, y + 70, 230, 34, ctx, sc.climate) + PILL(385, y + 70, 230, 34, `el ${fmt(sc.el_power ? kW(h, sc.el_power) * 1000 : null, 0)} W`, sc.el_power) + TX(260, y + 106, this.airPlan(h, s), 'm c');
        y += 150; block(s);
      }
      g += this.legend(10, y, 3, air.length) + TX(10, y + 70, 'Tryk på en værdi for detaljer og historik', 'm');
      return { w: 520, h: y + 90, g };
    }
  }

  const DEFS = [
    ['varmemodel-anlaeg-card', AnlaegCard, 'Varmemodel: anlæg', 'Anlægget nu, planen og afvigelser – med eller uden buffer og kortslutning'],
    ['varmemodel-rum-card', RumCard, 'Varmemodel: rum', 'Rummene: målt, forudsagt og om forudsigelsen holdt'],
    ['varmemodel-kilde-card', KildeCard, 'Varmemodel: varmekilder', 'Effektivitet, bygning og anlæg for hver varmekilde'],
    ['varmemodel-tiltag-card', TiltagCard, 'Varmemodel: energitiltag', 'Afkøling, vaner, vind og før/efter for tiltag'],
    ['varmemodel-hus-card', HusCard, 'Varmemodel: hus', 'Status, plan og indstillinger'],
    ['varmemodel-plan-card', PlanCard, 'Varmemodel: plantegning', 'Rummene på din plantegning farvet efter temperatur – nu og de næste timer'],
  ];
  // ------------------------------------------------------------------ dashboard på ét klik
  // strategy: {type: custom:varmemodel} – et dashboard bygget af det, integrationen kender: én fane pr. varmekilde
  // (anlæg + indstillinger), rum, varmekilder, energitiltag og hus. »Tag kontrol« i HA gør det til almindelig YAML.
  class VarmemodelStrategy {
    static async generate(config, hass) {
      const vm = discover(hass);
      if (!vm) return { title: 'Varme', views: [{ title: 'Varmemodel', cards: [{ type: 'markdown', content: 'Varmemodel er ikke sat op endnu.' }] }] };
      const ov = (config && config.sources) || {};
      const slug = (n) => n.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'kilde';
      const views = vm.sources.map((s) => ({
        title: s.name, path: slug(s.name), icon: s.kind === 'hydronic' ? 'mdi:water-boiler' : 'mdi:fan', type: 'panel',
        cards: [{ type: 'custom:varmemodel-anlaeg-card', source: s.name, ...(config && config.anlaeg || {}), ...(ov[s.name] || {}) }],
      }));
      views.push(
        { title: 'Rum', path: 'rum', icon: 'mdi:home-thermometer', type: 'panel', cards: [{ type: 'custom:varmemodel-rum-card' }] },
        { title: 'Varmekilder', path: 'varmekilder', icon: 'mdi:heat-pump', type: 'sections', max_columns: 2,
          sections: vm.sources.map((s) => ({ type: 'grid', cards: [{ type: 'custom:varmemodel-kilde-card', source: s.name }] })) },
        { title: 'Energitiltag', path: 'energitiltag', icon: 'mdi:leaf', type: 'panel', cards: [{ type: 'custom:varmemodel-tiltag-card' }] },
        { title: 'Hus', path: 'hus', icon: 'mdi:home-cog', type: 'sections', sections: [{ type: 'grid', cards: [{ type: 'custom:varmemodel-hus-card' }] }] },
      );
      return { title: (config && config.title) || 'Varme', views };
    }
  }
  if (!customElements.get('ll-strategy-dashboard-varmemodel')) customElements.define('ll-strategy-dashboard-varmemodel', class extends HTMLElement { static generate(c, h) { return VarmemodelStrategy.generate(c, h); } });

  window.customCards = window.customCards || [];
  for (const [tag, cls, name, description] of DEFS) {
    if (!customElements.get(tag)) { customElements.define(tag, cls); window.customCards.push({ type: tag, name, description, preview: false }); }
  }
  console.info(`%c VARMEMODEL-KORT %c ${VERSION} `, 'background:#e8833a;color:#fff;font-weight:700', '');
})();
