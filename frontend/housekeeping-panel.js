// Housekeeping-Panel: Inbox, Regeln, Batterien, Werkzeuge, Protokoll
import { STYLE } from "./style.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const TILE = { bat: "Batterien", off: "Offline", areas: "Ohne Bereich", scenes: "Hue-Szenen", dup: "Doppelte IDs" };
const ORDER = ["bat", "off", "areas", "scenes", "dup", "glob"];
const MODES = { show: "Nur anzeigen", click: "Per Klick", auto: "Automatisch" };
const TABS = [["inbox", "Inbox"], ["rules", "Regeln"], ["bats", "Batterien"], ["tools", "Werkzeuge"], ["log", "Protokoll"]];
const PAGE = 50;
const day = (ts) => new Date(ts * 1000).toLocaleDateString("de-AT", { day: "numeric", month: "long", year: "numeric" });
const stamp = (ts) => new Date(ts * 1000).toLocaleString("de-AT", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
const span = (sec) => {
  const h = sec / 3600, d = h / 24;
  if (h < 48) return `${Math.max(1, Math.round(h))} Std.`;
  if (d < 60) return `${Math.round(d)} Tagen`;
  return d < 700 ? `${Math.round(d / 30.4)} Monaten` : `${(d / 365).toFixed(1).replace(".", ",")} Jahren`;
};
const pct = (v) => `${Math.round(v)} %`;

class HousekeepingPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.s = { tab: "inbox", view: "open", sel: new Set(), fold: new Set(), shown: {}, edit: null, tool: "area", q: "", bq: "", hist: null,
      glob: "", want: true, globRes: null, toast: null, choice: {}, names: {}, pv: null, busy: false };
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><header></header><main><div class="in"><div class="card empty">Lädt …</div></div></main><div id="over"></div>`;
    for (const type of ["click", "change", "input", "focusout"]) this.shadowRoot.addEventListener(type, (e) => this[`on_${type}`](e));
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first && this.isConnected) this.start();
  }
  set narrow(v) { this.toggleAttribute("narrow", !!v); }
  connectedCallback() { if (this._hass) this.start(); }
  disconnectedCallback() { this.unsub?.then((u) => u()).catch(() => {}); this.unsub = null; clearTimeout(this.retry); }

  ws(type, data = {}) { return this._hass.connection.sendMessagePromise({ type: `housekeeping/${type}`, ...data }); }

  start() {
    if (this.unsub) return;
    this.unsub = this._hass.connection.subscribeMessage(() => this.reload(), { type: "housekeeping/subscribe" });
    this.unsub.catch(() => { this.unsub = null; this.retry = setTimeout(() => this.isConnected && this.start(), 5000); });
    this.load();
  }
  reload() { clearTimeout(this.timer); this.timer = setTimeout(() => this.load(), 250); }

  async load() {
    try { this.d = await this.ws("get"); } catch (e) {
      this.$("main").innerHTML = `<div class="in"><div class="card empty">Daten konnten nicht geladen werden: ${esc(e.message)}</div></div>`;
      return;
    }
    const domains = new Set([...Object.keys(this.d.new), ...this.d.rules.flatMap((r) => [...r.ignored, ...r.hits.map((h) => h.domain)]), ...this.d.batteries.map((b) => b.domain)]);
    await this.loadNames([...domains]);
    // Auswahl nur behalten, solange der Eintrag noch offen ist
    const open = new Set(this.d.rules.flatMap((r) => r.hits.filter((h) => h.st === "open").map((h) => `${r.id}:${h.key}`)));
    for (const k of this.s.sel) if (!open.has(k)) this.s.sel.delete(k);
    this.draw();
  }
  async loadNames(domains) {
    const miss = domains.filter((d) => !(d in this.s.names));
    if (miss.length) try { Object.assign(this.s.names, await this.ws("names", { domains: miss })); } catch { /* Domain statt Name genügt */ }
  }

  $(q) { return this.shadowRoot.querySelector(q); }
  int(d) { return this.s.names[d] || d; }
  area(id) { return this.d.areas.find((a) => a.id === id)?.name; }
  hits(r, st = "open") { return r.hits.filter((h) => h.st === st); }
  rule(id) { return this.d.rules.find((r) => r.id === id); }
  sorted() {
    const lvl = (r) => "rog".indexOf(this.level(r));
    return this.d.rules.filter((r) => r.enabled).sort((a, b) => lvl(a) - lvl(b) || ORDER.indexOf(a.type) - ORDER.indexOf(b.type));
  }
  level(r) {
    const open = this.hits(r);
    if (!open.length) return "g";
    if (!r.red) return "o";
    return (r.type === "bat" ? open.some((h) => h.level !== null && h.level <= r.red) : open.length >= r.red) ? "r" : "o";
  }
  /* Vom Nutzer gewählter oder vorgeschlagener Bereich und Name eines Treffers */
  pick(h) { return this.s.choice[h.key]?.area ?? h.area ?? ""; }
  newName(r, h) {
    const own = this.s.choice[h.key]?.name;
    if (own !== undefined) return own;
    const area = this.area(this.pick(h));
    if (!r.strip || !area || !h.name.toLowerCase().startsWith(area.toLowerCase())) return h.name;
    const rest = h.name.slice(area.length);
    return /^[ \-_:,]/.test(rest) ? rest.replace(/^[ \-_:,]+|[ \-_:,]+$/g, "") || h.name : h.name;
  }

  // --- Ansicht ------------------------------------------------------------------------------------------------------

  draw() {
    if (!this.d) return;
    const s = this.s, act = this.shadowRoot.activeElement;
    // Während einer Eingabe nicht unter den Fingern neu aufbauen
    if (act?.matches?.("input[type=text],input[type=number],input[type=date],select") && !this.force) { this.pending = true; return; }
    this.pending = false; this.force = false;
    const total = this.d.rules.filter((r) => r.enabled).reduce((a, r) => a + this.hits(r).length, 0);
    this.$("header").innerHTML = `<button class="menu" data-a="menu" aria-label="Seitenleiste">☰</button><h1>Housekeeping</h1><nav class="tabs">${TABS.map(([k, l]) =>
      `<button class="tab ${s.tab === k ? "on" : ""}" data-tab="${k}">${l}${k === "inbox" ? ` <span class="badge">${total}</span>` : ""}</button>`).join("")}</nav>`;
    const main = this.$("main"), y = main.scrollTop;
    main.innerHTML = `<div class="in">${s.edit ? this.editor() : this[`view_${s.tab}`]()}</div>`;
    main.scrollTop = y;
    this.overlay();
  }
  redraw() { this.force = true; this.draw(); }
  overlay() {
    const s = this.s;
    this.$("#over").innerHTML = (s.tab === "inbox" && s.sel.size ? `<div class="bulk"><span>${s.sel.size} ausgewählt</span><button class="btn p" data-bulk="fix">Beheben</button><button class="btn" data-bulk="later">Später</button><button class="btn t" data-bulk="ignored">Ignorieren</button></div>` : "")
      + (s.toast ? `<div class="toast ${s.toast.err ? "e" : ""}" role="status"><span>${esc(s.toast.t)}</span>${s.toast.undo ? `<button data-undo="${s.toast.undo}">Rückgängig</button>` : ""}</div>` : "");
  }
  toast(t, opt = {}) { this.s.toast = { t, ...opt }; clearTimeout(this.tt); this.tt = setTimeout(() => { this.s.toast = null; this.overlay(); }, opt.err ? 9000 : 6000); this.overlay(); }

  areaSelect(h) {
    const v = this.pick(h);
    return `<select data-area="${esc(h.key)}" aria-label="Bereich für ${esc(h.name)}"><option value="">Bereich wählen</option>${this.d.areas.map((a) => `<option value="${esc(a.id)}" ${a.id === v ? "selected" : ""}>${esc(a.name)}</option>`).join("")}</select>`;
  }
  link(h) {
    const where = h.area_name ? `${esc(h.area_name)} · ` : "";
    return h.device_id || h.entity_id ? `${where}<button class="lnk" data-open="${esc(h.device_id ? `d:${h.device_id}` : `e:${h.entity_id}`)}">${esc(h.name)}</button>` : where + esc(h.name);
  }
  sub(r, h) {
    if (r.type === "off") return `${this.int(h.domain)} · offline seit ${span(Date.now() / 1000 - h.since)}`;
    if (r.type === "bat") return `${this.int(h.domain)} · ${h.replaced ? `zuletzt gewechselt am ${day(h.replaced)}` : "noch kein Wechsel erfasst"}`;
    if (r.type === "dup") return `Kürzer wäre: ${h.info}`;
    if (r.type === "scenes") return `Hue-Raum: ${h.info}`;
    if (r.type === "areas") return [this.int(h.domain), h.info].filter(Boolean).join(" · ");
    return `${this.int(h.domain)} · ist ${r.want === "enabled" ? "deaktiviert" : "aktiviert"}`;
  }
  row(r, h) {
    const id = `${r.id}:${h.key}`, withArea = r.type === "areas" || r.type === "scenes", open = h.st === "open", on = this.s.sel.has(id);
    const fix = withArea ? `${this.areaSelect(h)}<button class="btn p" data-fix="${esc(id)}" ${this.pick(h) ? "" : "disabled"}>Setzen</button>`
      : r.type === "glob" ? `<button class="btn p" data-fix="${esc(id)}">${r.want === "enabled" ? "Aktivieren" : "Deaktivieren"}</button>` : "";
    const act = open ? `${fix}<button class="btn t" data-st="later" data-id="${esc(id)}">Später</button><button class="btn t" data-st="ignored" data-id="${esc(id)}">Ignorieren</button>`
      : `<button class="btn" data-st="open" data-id="${esc(id)}">Wieder öffnen</button>`;
    const name = this.newName(r, h), own = this.s.choice[h.key]?.name !== undefined;
    return `<div class="it ${on ? "sel" : ""}">${open ? `<input type="checkbox" data-sel="${esc(id)}" ${on ? "checked" : ""} aria-label="${esc(h.name)} auswählen">` : ""}
      ${r.type === "bat" ? `<span class="lvl ${h.level === null || h.level > r.red ? "w" : ""}">${h.level === null ? "leer" : pct(h.level)}</span>` : ""}
      <div class="grow"><div class="nm">${this.link(h)}</div><div class="sub">${withArea ? `<span class="kind">${r.type === "areas" ? "Gerät" : "Nur Entity"}</span>` : ""}${esc(this.sub(r, h))}</div>
      ${r.type === "areas" && open && this.pick(h) && (own || name !== h.name) ? `<label class="rename">Neuer Name <input type="text" data-nn="${esc(h.key)}" value="${esc(name)}"></label>` : ""}</div><div class="act">${act}</div></div>`;
  }
  tiles() {
    return `<div class="tiles">${this.d.rules.filter((r) => r.enabled).sort((a, b) => ORDER.indexOf(a.type) - ORDER.indexOf(b.type)).map((r) => {
      const l = this.level(r), later = this.hits(r, "later").length, ign = this.hits(r, "ignored").length;
      return `<button class="tile ${l}" data-jump="${esc(r.id)}"><span class="l">${esc(TILE[r.type] ?? r.name)}</span><b>${this.hits(r).length}</b><span class="s">${l === "r" ? "● Kritisch" : l === "o" ? "▲ Zu tun" : `✓ ${later ? `${later} später` : ign ? `${ign} ignoriert` : "In Ordnung"}`}</span></button>`;
    }).join("")}</div>`;
  }
  view_inbox() {
    const s = this.s, all = this.d.rules.filter((r) => r.enabled), n = (st) => all.reduce((a, r) => a + this.hits(r, st).length, 0);
    let h = this.tiles() + `<div class="bar"><div class="seg">${[["open", "Offen"], ["later", "Später"], ["ignored", "Ignoriert"]].map(([k, l]) => `<button class="${s.view === k ? "on" : ""}" data-view="${k}">${l}${k === "open" ? "" : ` ${n(k)}`}</button>`).join("")}</div><span class="grow"></span>
      <span class="sub">${this.d.last_scan ? `Geprüft: ${stamp(this.d.last_scan)}` : "Noch nicht geprüft"}</span><button class="btn" data-a="scan">Jetzt prüfen</button></div>`;
    if (s.view === "open") {
      h += Object.entries(this.d.new).map(([d, v]) => `<div class="card q"><div class="grow"><div class="nm">Neue Integration: ${esc(this.int(d))}</div><div class="sub">${v.n} ${v.n === 1 ? "Gerät" : "Geräte"} ohne Bereich, z. B. ${esc(v.ex.join(", "))}. Sollen Geräte dieser Integration beachtet werden?</div></div><button class="btn p" data-ask="${esc(d)}">Beachten</button><button class="btn" data-askno="${esc(d)}">Ignorieren</button></div>`).join("");
      h += all.filter((r) => r.paused).map((r) => `<div class="card alert"><b>Automatik angehalten:</b> „${esc(r.name)}“ hat mehr als 20 Treffer auf einmal. Bitte prüfen und von Hand beheben.</div>`).join("");
    }
    let any = false;
    for (const r of this.sorted()) {
      const list = this.hits(r, s.view);
      if (!list.length) continue;
      any = true;
      const folded = s.fold.has(r.id), max = s.shown[r.id] ?? PAGE, ready = r.type === "glob" ? list : r.type === "areas" || r.type === "scenes" ? list.filter((x) => this.pick(x)) : [];
      h += `<section class="card" id="g-${esc(r.id)}"><div class="gh"><button class="fold" data-fold="${esc(r.id)}" aria-expanded="${!folded}" aria-label="${esc(r.name)} ein- oder ausklappen">${folded ? "▶" : "▼"}</button><h2>${esc(r.name)}</h2><span class="badge">${list.length}</span><span class="grow"></span>
        ${s.view === "open" && ready.length ? `<button class="btn" data-all="${esc(r.id)}">${r.type === "glob" ? `Alle ${r.want === "enabled" ? "aktivieren" : "deaktivieren"}` : `${ready.length} Vorschläge übernehmen`}</button>` : ""}<button class="btn t" data-edit="${esc(r.id)}">Regel bearbeiten</button></div>
        ${folded ? "" : list.slice(0, max).map((x) => this.row(r, x)).join("") + (list.length > max ? `<div class="more">${list.length - max} weitere<button class="btn" data-more="${esc(r.id)}">Mehr anzeigen</button></div>` : "")}</section>`;
    }
    return h + (any ? "" : `<div class="card empty">${s.view === "open" ? "Alles erledigt. Neue Treffer erscheinen hier automatisch." : "Hier ist nichts abgelegt."}</div>`);
  }
  view_rules() {
    return `<div class="bar"><span class="grow sub">Regeln laufen dauerhaft und füllen die Inbox.</span><button class="btn p" data-a="new">Neue Muster-Regel</button></div><div class="card">${this.d.rules.map((r) => `<div class="it"><div class="grow"><div class="nm">${esc(r.name)}</div><div class="sub">${r.enabled ? MODES[r.mode] : "Ausgeschaltet"}${r.type === "glob" ? ` · ${esc(r.patterns.join(", "))}` : ""}</div></div>${r.enabled ? `<span class="badge">${this.hits(r).length}</span>` : ""}<button class="btn" data-edit="${esc(r.id)}">Bearbeiten</button></div>`).join("")}</div>`;
  }

  // --- Regel-Editor -------------------------------------------------------------------------------------------------

  openEditor(rule) {
    const { hits, paused, fixable, ...cfg } = structuredClone(rule);
    this.s.edit = cfg; this.s.pv = null; this.s.q = ""; this.s.sel.clear();
    this.redraw(); this.$("main").scrollTop = 0; this.preview();
  }
  async preview() {
    const rule = this.s.edit, run = (this.pvRun = (this.pvRun ?? 0) + 1);
    if (rule.type === "glob" && !rule.patterns.length) { this.s.pv = { count: 0, names: [], domains: {} }; this.updatePreview(); return; }
    try {
      const pv = await this.ws("preview", { rule: { ...rule, name: rule.name || "Neu" } });
      await this.loadNames(Object.keys(pv.domains));
      if (run !== this.pvRun || this.s.edit !== rule) return;
      this.s.pv = pv; this.updatePreview();
    } catch (e) { this.toast(e.message, { err: true }); }
  }
  updatePreview() {
    const a = this.$("#pv"), b = this.$("#ints");
    if (a) a.innerHTML = this.pvHtml();
    if (b) b.innerHTML = this.intHtml();
  }
  pvHtml() {
    const p = this.s.pv;
    if (!p) return `<div class="sub">Wird berechnet …</div>`;
    return `<div class="big">${p.count}</div><div class="sub">Treffer mit diesen Einstellungen</div><div class="pvl">${p.names.slice(0, 40).map((n) => `<div class="pl">${esc(n)}</div>`).join("")}${p.count > 40 ? `<div class="pl sub">und ${p.count - 40} weitere</div>` : ""}</div>`;
  }
  intHtml() {
    const e = this.s.edit, p = this.s.pv, q = this.s.q.toLowerCase();
    if (!p) return `<div class="sub">Wird geladen …</div>`;
    const list = Object.entries(p.domains).map(([d, v]) => ({ d, ...v, name: this.int(d) })).filter((x) => `${x.name} ${x.d} ${x.ex.join(" ")}`.toLowerCase().includes(q)).sort((a, b) => b.n - a.n || a.name.localeCompare(b.name));
    return list.map((x) => { const on = !e.ignored.includes(x.d); return `<label class="ir ${on ? "" : "off"}"><input type="checkbox" data-int="${esc(x.d)}" ${on ? "checked" : ""}><span class="tx"><span class="nm">${esc(x.name)}</span><br><span class="sub">${esc(x.ex.join(", ")) || "derzeit keine Treffer"}</span></span><span class="n">${x.n}</span></label>`; }).join("") || `<div class="sub">Keine Integration gefunden.</div>`;
  }
  check(key, title, sub = "") { return `<label class="opt"><input type="checkbox" data-flag="${key}" ${this.s.edit[key] ? "checked" : ""}><span>${title}${sub ? `<br><span class="sub">${sub}</span>` : ""}</span></label>`; }
  chips(key, hint) {
    return `${this.s.edit[key].map((v, i) => `<span class="chip">${esc(v)}<button data-chip="${key}" data-i="${i}" aria-label="${esc(v)} entfernen">✕</button></span>`).join("")}<div class="bar" style="margin:6px 0 0"><input class="grow" type="text" id="add-${key}" placeholder="${hint}" autocapitalize="off" autocorrect="off" spellcheck="false"><button class="btn" data-add="${key}">Hinzufügen</button></div>`;
  }
  editor() {
    const e = this.s.edit, t = e.type, fixable = ["areas", "scenes", "glob"].includes(t);
    const num = (key, min, max) => `<input type="number" data-num="${key}" min="${min}" max="${max}" value="${e[key]}">`;
    let f = `<div class="card sec"><div class="bar" style="margin:0"><input class="grow" type="text" id="rname" value="${esc(e.name)}" aria-label="Name der Regel" placeholder="Name der Regel"></div>${this.check("enabled", "Regel eingeschaltet")}</div>`;
    if (t === "glob") f += `<div class="card sec"><h2>Muster</h2><div class="sub">Gilt auch für Entities, die später dazukommen. <code>*</code> steht für beliebige Zeichen.</div>${this.chips("patterns", "z. B. sensor.*_rssi")}<div class="bar" style="margin:12px 0 0"><span>Sollen immer</span><select data-set="want"><option value="disabled" ${e.want === "disabled" ? "selected" : ""}>deaktiviert</option><option value="enabled" ${e.want === "enabled" ? "selected" : ""}>aktiviert</option></select><span>sein</span></div></div>`;
    if (t === "areas") f += `<div class="card sec"><h2>Dienste</h2>${this.check("hide_services", "HA-Dienste ausblenden", "z. B. HACS-Einträge, Sonne, Backup")}</div>`;
    if (t === "bat") f += `<div class="card sec"><h2>Schwelle</h2><div class="sub">Melden unter <b id="thr">${e.threshold} %</b></div><input type="range" min="2" max="60" value="${e.threshold}" data-range="threshold" aria-label="Schwelle in Prozent"></div>
      <div class="card sec"><h2>Batteriewechsel erkennen</h2><div class="sub">Steigt der Stand um mindestens so viel und hält das eine Stunde, wird es als Wechsel mit Datum gespeichert.</div><div class="bar" style="margin:0"><span>Ab</span>${num("rise", 10, 80)}<span>Prozentpunkten</span></div></div>`;
    if (t === "off") f += `<div class="card sec"><h2>Mindestdauer</h2><div class="bar" style="margin:8px 0 0"><span>Melden, wenn offline seit</span>${num("hours", 1, 8760)}<span>Stunden</span></div></div>`;
    if (t === "scenes") f += `<div class="card sec"><h2>Bereich setzen auf</h2><div class="sub">Immer nur die Szene. Am Hue-Raum hängt auch das Raumlicht, mit Bereich am Gerät würde eine neu erzeugte ID doppelt:</div><table class="idt"><tr><td>Bereich an der Szene</td><td class="good"><code>light.computerraum</code> bleibt</td></tr><tr><td>Bereich am Gerät</td><td class="bad"><code>light.computerraum_computerraum</code></td></tr></table></div>`;
    if (t === "dup") f += `<div class="card sec"><h2>Suche</h2><div class="sub" style="margin:0">Entity-IDs, in denen der Bereich zweimal hintereinander steht. Das Ändern einer ID kann Automationen und Dashboards beschädigen, deshalb zeigt die Regel die Treffer nur an.</div></div>`;
    if (t === "areas") f += `<div class="card sec"><h2>Bereich und Name</h2><div class="sub">Der Bereich kommt ans Gerät, die Entities übernehmen ihn. Bestehende Entity-IDs bleiben immer gleich. Geräte, die genauso heißen wie ein Bereich, werden übersprungen.</div>${this.check("strip", "Bereich aus dem Gerätenamen entfernen", "„Computerraum Switch Ost“ wird zu „Switch Ost“. Vor dem Setzen änderbar.")}<div class="bar" style="margin:12px 0 0"><span>Neue Geräte melden nach</span>${num("delay", 0, 10080)}<span>Minuten</span></div></div>`;
    if (t !== "scenes") f += `<div class="card sec"><h2>Integrationen</h2><div class="sub">Ohne Häkchen wird die Integration ignoriert, auch bei künftigen Treffern.</div><div class="bar"><input class="grow" type="text" id="q" placeholder="Integration oder Gerät suchen" value="${esc(this.s.q)}"><button class="btn" data-ints="1">Alle</button><button class="btn" data-ints="0">Keine</button></div><div id="ints">${this.intHtml()}</div></div>`;
    f += `<div class="card sec"><h2>Ausnahmen</h2><div class="sub">Namen oder Muster, z. B. <code>*Bridge*</code></div>${this.chips("exclude", "Name oder Muster")}</div>`;
    const reds = t === "bat" ? [[0, "nie"], [5, "ab 5 % oder weniger"], [10, "ab 10 % oder weniger"], [15, "ab 15 % oder weniger"]] : [[0, "nie"], [1, "ab 1 Treffer"], [5, "ab 5 Treffern"], [20, "ab 20 Treffern"]];
    f += `<div class="card sec"><h2>Ampel</h2><div class="sub">Orange bei offenen Treffern, grün bei keinen oder wenn alle ignoriert sind.</div><div class="bar" style="margin:0"><span>Rot</span><select data-red>${reds.map(([v, l]) => `<option value="${v}" ${e.red === v ? "selected" : ""}>${l}</option>`).join("")}</select></div></div>`;
    if (fixable) f += `<div class="card sec"><h2>Beheben</h2><div class="sub">${e.mode === "auto" ? `${t === "glob" ? "Treffer werden" : "Nur Treffer mit eindeutigem Vorschlag werden"} sofort geändert. Alles steht im Protokoll und lässt sich rückgängig machen. Bei mehr als 20 auf einmal hält die Automatik an.` : "Was mit Treffern passieren soll."}</div><div class="seg">${Object.entries(MODES).map(([k, l]) => `<button class="${e.mode === k ? "on" : ""}" data-mode="${k}">${l}</button>`).join("")}</div></div>`;
    if (t === "glob" && e.id) f += `<div class="bar"><button class="btn d" data-a="del">Regel löschen</button></div>`;
    return `<div class="bar"><button class="btn" data-a="back">← Zurück</button><span class="grow"></span><button class="btn p" data-a="save">Speichern</button></div><div class="ed"><div>${f}</div><aside class="card sec pv"><h2>Vorschau</h2><div id="pv">${this.pvHtml()}</div></aside></div>`;
  }

  // --- Batterien, Werkzeuge, Protokoll ------------------------------------------------------------------------------

  view_bats() {
    return `<div class="bar"><input class="grow" type="text" id="bq" placeholder="Batterie oder Bereich suchen" value="${esc(this.s.bq)}"></div><p class="sub">Wechsel werden automatisch erkannt, sobald der Stand deutlich steigt. Geladene Akkus zählen ebenfalls als Wechsel.</p><div class="card" id="bl">${this.batList()}</div>`;
  }
  batList() {
    const q = this.s.bq.toLowerCase(), bat = this.d.rules.find((r) => r.type === "bat"), now = Date.now() / 1000;
    const list = this.d.batteries.filter((b) => `${b.area_name ?? ""} ${b.name} ${b.entity_id}`.toLowerCase().includes(q)).sort((a, b) => (a.level ?? 101) - (b.level ?? 101) || `${a.area_name} ${a.name}`.localeCompare(`${b.area_name} ${b.name}`));
    return list.map((b) => {
      const ev = b.events, last = ev.at(-1), open = this.s.hist === b.key, low = b.warn || (b.level !== null && b.level < bat.threshold);
      const level = b.level === null ? "?" : b.binary ? (b.level < 50 ? "leer" : "ok") : pct(b.level);
      return `<div class="it"><span class="lvl ${b.level === null ? "w" : b.level <= bat.red ? "" : low ? "w" : "g"}">${level}</span><div class="grow"><div class="nm">${this.link(b)}</div><div class="sub">${last ? `${last.manual ? "Gewechselt (eingetragen)" : "Gewechselt"} am ${day(last.ts)}, vor ${span(now - last.ts)}` : `Kein Wechsel erfasst seit ${day(b.since ?? now)}`}${b.online ? "" : " · derzeit nicht erreichbar"}</div></div><div class="act"><button class="btn t" data-hist="${esc(b.key)}" aria-expanded="${open}">${open ? "Schließen" : `Verlauf${ev.length ? ` (${ev.length})` : ""}`}</button></div></div>
        ${open ? `<div class="hist">${[...ev].reverse().map((e, i, a) => `<div><span class="grow">${stamp(e.ts)}${e.to !== null && e.to !== undefined && !b.binary ? ` · ${pct(e.from)} → ${pct(e.to)}` : e.manual ? " · eingetragen" : ""}${a[i + 1] ? ` · hielt ${span(e.ts - a[i + 1].ts).replace(/(Tage|Monate|Jahre)n$/, "$1")}` : ""}</span><button class="btn t" data-evdel="${e.ts}" data-key="${esc(b.key)}">Löschen</button></div>`).join("")}
          <div><input type="date" id="evd" max="${new Date().toISOString().slice(0, 10)}" aria-label="Datum des Wechsels"><button class="btn" data-evadd="${esc(b.key)}">Wechsel nachtragen</button></div></div>` : ""}`;
    }).join("") || `<div class="empty">Keine Batterie gefunden.</div>`;
  }
  view_tools() {
    const s = this.s;
    let h = `<div class="bar"><div class="seg"><button class="${s.tool === "area" ? "on" : ""}" data-tool="area">Bereiche zuweisen</button><button class="${s.tool === "glob" ? "on" : ""}" data-tool="glob">Entities per Muster</button></div></div>`;
    if (s.tool === "glob") return `${h}<div class="card sec"><div class="bar" style="margin:0"><input class="grow" type="text" id="glob" value="${esc(s.glob)}" placeholder="z. B. *_rssi" aria-label="Muster" autocapitalize="off" autocorrect="off" spellcheck="false" style="font-family:ui-monospace,monospace"><select id="want" aria-label="Aktion"><option value="1" ${s.want ? "selected" : ""}>deaktivieren</option><option value="0" ${s.want ? "" : "selected"}>aktivieren</option></select></div><div class="sub" style="margin:8px 0 0">Beispiele: <code>*_rssi</code>, <code>button.*_restart</code>, <code>*_overheating</code></div></div><div class="card" id="gr">${this.globHtml()}</div>`;
    const by = new Map();
    for (const r of this.d.rules) if (r.enabled && (r.type === "areas" || r.type === "scenes")) for (const x of this.hits(r)) { const a = this.pick(x); if (!by.has(a)) by.set(a, []); by.get(a).push([r, x]); }
    const groups = [...by].sort(([a], [b]) => (a === "") - (b === "") || (this.area(a) ?? "").localeCompare(this.area(b) ?? ""));
    return h + `<p class="sub">Geräte und Szenen, sortiert nach vorgeschlagenem Bereich.</p>` + (groups.map(([a, l]) => `<section class="card"><div class="gh"><h2>${a ? esc(this.area(a)) : "Ohne Vorschlag"}</h2><span class="badge">${l.length}</span><span class="grow"></span>${a ? `<button class="btn p" data-aall="${esc(a)}">Alle zuweisen</button>` : ""}</div>${l.map(([r, x]) => { const nn = r.type === "areas" ? this.newName(r, x) : x.name; return `<div class="it"><div class="grow"><div class="nm">${this.link(x)}</div><div class="sub"><span class="kind">${r.type === "areas" ? "Gerät" : "Nur Entity"}</span>${r.type === "areas" ? esc(this.int(x.domain)) : "Hue-Szene"}${nn !== x.name ? ` · neuer Name: ${esc(nn)}` : ""}</div></div><div class="act">${this.areaSelect(x)}</div></div>`; }).join("")}</section>`).join("") || `<div class="card empty">Alles hat einen Bereich.</div>`);
  }
  globHtml() {
    const r = this.s.globRes, w = this.s.want ? "deaktivieren" : "aktivieren";
    if (!this.s.glob) return `<div class="more" style="border:0">Muster eingeben, dann erscheinen hier die Treffer.</div>`;
    if (!r) return `<div class="more" style="border:0">Wird gesucht …</div>`;
    if (r.invalid) return `<div class="more" style="border:0">Zu allgemein. Bitte mindestens drei feste Zeichen angeben.</div>`;
    return `<div class="gh"><h2>${r.count} Treffer</h2><span class="grow"></span><button class="btn" data-a="globrule">Als Regel speichern</button><button class="btn p" data-a="globrun" ${r.count ? "" : "disabled"}>${this.s.sure ? `Wirklich ${r.count} ${w}?` : `${r.count} ${w}`}</button></div>${r.names.map((n) => `<div class="it"><code class="grow" style="overflow-wrap:anywhere">${esc(n)}</code></div>`).join("")}${r.count > r.names.length ? `<div class="more">und ${r.count - r.names.length} weitere</div>` : ""}`;
  }
  async searchGlob() {
    const pattern = this.s.glob, disable = this.s.want;
    this.s.sure = false; this.s.globRes = null;
    if (pattern) { const r = await this.ws("glob", { pattern, disable }); if (pattern !== this.s.glob || disable !== this.s.want) return; this.s.globRes = r; }
    const box = this.$("#gr"); if (box) box.innerHTML = this.globHtml();
  }
  view_log() {
    return this.d.log.length ? `<div class="card">${this.d.log.map((l) => `<div class="it"><div class="grow"><div class="nm">${esc(l.changes.length === 1 ? `${l.changes[0].name}: ${l.changes[0].text}` : `${l.title}: ${l.changes.length} Änderungen`)}</div><div class="sub">${stamp(l.ts)} · ${l.auto ? "automatisch" : "manuell"}${l.changes.length > 1 ? ` · ${esc(l.changes.slice(0, 6).map((c) => c.name).join(", "))}${l.changes.length > 6 ? " …" : ""}` : ""}${l.errors.length ? `<br><span class="bad">${esc(l.errors.join("; "))}</span>` : ""}</div></div>${l.undone ? `<span class="sub">Rückgängig gemacht</span>` : `<button class="btn" data-undo="${esc(l.id)}">Rückgängig</button>`}</div>`).join("")}</div>`
      : `<div class="card empty">Noch keine Änderungen. Alles, was du behebst, steht hier und lässt sich rückgängig machen.</div>`;
  }

  // --- Aktionen -----------------------------------------------------------------------------------------------------

  async run(fn) {
    if (this.s.busy) return;
    this.s.busy = true;
    try { await fn(); } catch (e) { this.toast(e.message || "Das hat nicht geklappt", { err: true }); }
    this.s.busy = false;
  }
  fix(pairs) {
    return this.run(async () => {
      const by = new Map();
      for (const [r, h] of pairs) {
        if (r.type !== "glob" && !this.pick(h)) continue;
        if (!by.has(r)) by.set(r, []);
        by.get(r).push(r.type === "glob" ? { key: h.key } : { key: h.key, area_id: this.pick(h), ...(r.type === "areas" ? { name: this.newName(r, h) } : {}) });
      }
      if (!by.size) { this.toast("Dafür fehlt ein Bereich, oder die Regel zeigt nur an", { err: true }); return; }
      let done = 0; const errors = []; let last;
      for (const [r, items] of by) { last = await this.ws("fix", { rule_id: r.id, items }); done += last.changes.length; errors.push(...last.errors); for (const i of items) this.s.sel.delete(`${r.id}:${i.key}`); }
      const one = done === 1 && last.changes[0];
      this.toast(errors.length ? `${done} erledigt, ${errors.length} nicht: ${errors.slice(0, 2).join("; ")}` : one ? `${one.name}: ${one.text}` : `${done} Einträge erledigt`, { err: !!errors.length, undo: by.size === 1 && done ? last.id : null });
      await this.load();
    });
  }
  status(ids, status) {
    return this.run(async () => {
      const by = {};
      for (const id of ids) { const i = id.indexOf(":"); (by[id.slice(0, i)] ??= []).push(id.slice(i + 1)); }
      for (const [rule_id, keys] of Object.entries(by)) await this.ws("status", { rule_id, keys, status });
      ids.forEach((i) => this.s.sel.delete(i));
      this.toast(`${ids.length === 1 ? "Eintrag" : `${ids.length} Einträge`} ${{ later: "für 7 Tage ausgeblendet", ignored: "ignoriert", open: "wieder geöffnet" }[status]}`);
      await this.load();
    });
  }
  find(id) { const i = id.indexOf(":"), r = this.rule(id.slice(0, i)); return [r, r?.hits.find((h) => h.key === id.slice(i + 1))]; }
  hit(key) { for (const r of this.d.rules) for (const h of r.hits) if (h.key === key && (r.type === "areas" || r.type === "scenes")) return h; return null; }
  go(path) { history.pushState(null, "", path); window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } })); }

  on_click(ev) {
    const b = ev.target.closest("button");
    if (!b || !this.d) return;
    const d = b.dataset, s = this.s;
    if (d.tab) { Object.assign(s, { tab: d.tab, edit: null }); s.sel.clear(); this.redraw(); this.$("main").scrollTop = 0; }
    else if (d.view) { s.view = d.view; s.sel.clear(); this.redraw(); }
    else if (d.jump) { s.view = "open"; s.fold.delete(d.jump); this.redraw(); const g = this.$(`#g-${CSS.escape(d.jump)}`); if (g) g.scrollIntoView({ behavior: "smooth" }); else this.toast("Hier ist nichts offen"); }
    else if (d.fold) { s.fold.has(d.fold) ? s.fold.delete(d.fold) : s.fold.add(d.fold); this.redraw(); }
    else if (d.more) { s.shown[d.more] = (s.shown[d.more] ?? PAGE) + 100; this.redraw(); }
    else if (d.edit) this.openEditor(this.rule(d.edit));
    else if (d.fix) this.fix([this.find(d.fix)]);
    else if (d.all) { const r = this.rule(d.all); this.fix(this.hits(r).map((h) => [r, h])); }
    else if (d.aall) this.fix(this.d.rules.filter((r) => r.enabled && (r.type === "areas" || r.type === "scenes")).flatMap((r) => this.hits(r).filter((h) => this.pick(h) === d.aall).map((h) => [r, h])));
    else if (d.st) this.status([d.id], d.st);
    else if (d.bulk) d.bulk === "fix" ? this.fix([...s.sel].map((i) => this.find(i)).filter(([r, h]) => h && ["areas", "scenes", "glob"].includes(r.type))) : this.status([...s.sel], d.bulk);
    else if (d.undo) this.run(async () => { const r = await this.ws("undo", { log_id: d.undo }); this.toast(r.errors.length ? `Teilweise rückgängig: ${r.errors.slice(0, 2).join("; ")}` : "Rückgängig gemacht", { err: !!r.errors.length }); await this.load(); });
    else if (d.ask || d.askno) this.run(async () => { await this.ws("answer", { domain: d.ask || d.askno, ignore: !!d.askno }); await this.load(); });
    else if (d.open) { const [k, id] = [d.open[0], d.open.slice(2)]; if (k === "d") this.go(`/config/devices/device/${id}`); else this.dispatchEvent(new CustomEvent("hass-more-info", { bubbles: true, composed: true, detail: { entityId: id } })); }
    else if (d.tool) { s.tool = d.tool; this.redraw(); }
    else if (d.mode) { s.edit.mode = d.mode; this.redraw(); }
    else if (d.chip) { s.edit[d.chip].splice(+d.i, 1); this.redraw(); this.preview(); }
    else if (d.add) this.addChip(d.add);
    else if (d.ints) { const all = Object.keys(s.pv?.domains ?? {}); s.edit.ignored = d.ints === "1" ? s.edit.ignored.filter((x) => !all.includes(x)) : [...new Set([...s.edit.ignored, ...all])]; this.updatePreview(); this.preview(); }
    else if (d.hist) { s.hist = s.hist === d.hist ? null : d.hist; this.redraw(); }
    else if (d.evdel) this.run(async () => { await this.ws("battery", { key: d.key, ts: +d.evdel, remove: true }); await this.load(); });
    else if (d.evadd) this.run(async () => { const v = this.$("#evd").value; if (!v) throw new Error("Bitte ein Datum wählen"); await this.ws("battery", { key: d.evadd, ts: new Date(`${v}T12:00`).getTime() / 1000, remove: false }); await this.load(); this.redraw(); });
    else this.action(d.a);
  }
  addChip(key) { const v = this.$(`#add-${key}`).value.trim(); if (!v) return; if (!this.s.edit[key].includes(v)) this.s.edit[key].push(v); this.redraw(); this.preview(); }
  action(a) {
    const s = this.s, blank = { id: null, type: "glob", name: "", enabled: true, mode: "click", red: 0, ignored: [], exclude: [], patterns: [], want: "disabled" };
    if (a === "menu") this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    else if (a === "scan") this.run(async () => { await this.ws("scan"); await this.load(); this.toast("Geprüft"); });
    else if (a === "back") { s.edit = null; this.redraw(); }
    else if (a === "new") this.openEditor(blank);
    else if (a === "globrule") this.openEditor({ ...blank, name: `${s.glob} ${s.want ? "deaktiviert" : "aktiviert"} halten`, patterns: [s.glob], want: s.want ? "disabled" : "enabled" });
    else if (a === "save") this.run(async () => { if (s.edit.type === "glob" && this.$("#add-patterns").value.trim()) this.addChip("patterns"); await this.ws("save_rule", { rule: s.edit }); Object.assign(s, { edit: null, tab: "rules" }); this.force = true; await this.load(); this.toast("Regel gespeichert"); });
    else if (a === "del") this.run(async () => { await this.ws("delete_rule", { rule_id: s.edit.id }); Object.assign(s, { edit: null, tab: "rules" }); this.force = true; await this.load(); this.toast("Regel gelöscht"); });
    else if (a === "globrun") {
      if (!s.sure) { s.sure = true; this.$("#gr").innerHTML = this.globHtml(); return; }
      this.run(async () => { const r = await this.ws("glob", { pattern: s.glob, disable: s.want, run: true, expected: s.globRes.count }); this.toast(`${r.changes.length} Entities ${s.want ? "deaktiviert" : "aktiviert"}`, { undo: r.id }); await this.searchGlob(); await this.load(); });
    }
  }
  on_change(ev) {
    const t = ev.target, d = t.dataset, s = this.s, e = s.edit;
    if (d.sel) { s.sel.has(d.sel) ? s.sel.delete(d.sel) : s.sel.add(d.sel); t.closest(".it").classList.toggle("sel", t.checked); this.overlay(); }
    else if (d.area) { s.choice[d.area] = { area: t.value }; this.redraw(); }
    else if (d.nn) { (s.choice[d.nn] ??= {}).name = t.value.trim() || this.hit(d.nn)?.name; }
    else if (d.int) { e.ignored = t.checked ? e.ignored.filter((x) => x !== d.int) : [...e.ignored, d.int]; this.updatePreview(); this.preview(); }
    else if (d.flag) { e[d.flag] = t.checked; this.preview(); }
    else if (d.num) { const v = Math.round(Number(t.value)); if (v >= +t.min && v <= +t.max) { e[d.num] = v; this.preview(); } else t.value = e[d.num]; }
    else if (d.set) { e[d.set] = t.value; this.preview(); }
    else if ("red" in d) e.red = +t.value;
    else if (t.id === "want") { s.want = t.value === "1"; this.searchGlob(); }
  }
  on_input(ev) {
    const t = ev.target, s = this.s;
    if (t.id === "q") { s.q = t.value; this.$("#ints").innerHTML = this.intHtml(); }
    else if (t.id === "bq") { s.bq = t.value; this.$("#bl").innerHTML = this.batList(); }
    else if (t.id === "rname") s.edit.name = t.value;
    else if (t.id === "glob") { s.glob = t.value.trim(); clearTimeout(this.gt); this.gt = setTimeout(() => this.searchGlob().catch((e) => this.toast(e.message, { err: true })), 300); }
    else if (t.dataset.range) { s.edit[t.dataset.range] = +t.value; this.$("#thr").textContent = `${t.value} %`; clearTimeout(this.rt); this.rt = setTimeout(() => this.preview(), 200); }
  }
  on_focusout() { if (this.pending) setTimeout(() => this.pending && this.draw(), 150); }
}
customElements.get("housekeeping-panel") || customElements.define("housekeeping-panel", HousekeepingPanel);
