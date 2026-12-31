// WE Weekends settings page. No dependencies, no inline scripts, no HTML
// strings: every text, including anything that came from the server, is set
// with textContent, so nothing can be injected into the page.
import { LANGS, T } from './i18n.js';
import { API } from './config.js';

const TOKEN_KEY = 'wew.token';
const LOGIN_KEY = 'wew.login';
const LANG_KEY = 'wew.lang';
const BOT = 'WEWeekendsBot';

const store = {
  get(area, key) { try { return window[area].getItem(key); } catch { return null; } },
  set(area, key, value) { try { window[area].setItem(key, value); } catch { /* private mode */ } },
  del(area, key) { try { window[area].removeItem(key); } catch { /* private mode */ } },
};

let lang = pickLang();
let geo = null;
let me = null;
let draft = null;
const DRAFT_KEY = 'wew.draft';
let saved = '';
const root = document.getElementById('app');

function pickLang() {
  const fromUrl = new URLSearchParams(location.search).get('lang');
  if (LANGS.includes(fromUrl)) { store.set('localStorage', LANG_KEY, fromUrl); return fromUrl; }
  const stored = store.get('localStorage', LANG_KEY);
  if (LANGS.includes(stored)) return stored;
  const nav = (navigator.language || '').toLowerCase();
  if (/^(ru|uk|be|kk)/.test(nav)) return 'ru';
  if (/^(sk|cs)/.test(nav)) return 'sk';
  return 'en';
}

const t = (key) => T[lang][key] ?? T.en[key] ?? key;
const fmt = (key, values) => t(key).replace(/\{(\w+)\}/g, (_, k) => String(values[k] ?? ''));

// DOM helper: h('div', {class: 'x', onclick: fn}, child, 'text')
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

const regionNames = () => { try { return new Intl.DisplayNames([lang], { type: 'region' }); } catch { return null; } };
function countryName(code) {
  const names = regionNames();
  if (code === 'XK') return { ru: 'Косово', sk: 'Kosovo', en: 'Kosovo' }[lang];
  return (names && names.of(code)) || code;
}

async function api(method, path, body) {
  const headers = { 'Content-Type': 'application/json' };
  const token = store.get('localStorage', TOKEN_KEY);
  if (token) headers.Authorization = `Bearer ${token}`;
  let res;
  try {
    res = await fetch(API + path, {
      method, headers, body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store',
    });
  } catch {
    return { ok: false, status: 0, data: { error: 'network' } };
  }
  let data = {};
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401 && token) { store.del('localStorage', TOKEN_KEY); }
  return { ok: res.ok, status: res.status, data };
}

function errorText(result) {
  const code = result.data && result.data.error;
  if (result.status === 0) return t('err_network');
  if (result.status === 429) return t('err_rate');
  if (code === 'invalid') return t('err_invalid');
  if (code === 'expired') return t('err_expired');
  if (code === 'pending') return t('err_pending');
  return t('err_generic');
}

// ---------- page frame ----------

function header() {
  const langs = h('nav', { class: 'langs', 'aria-label': 'Language' },
    h('ul', {}, LANGS.map((code) => h('li', {}, h('a', {
      href: `?lang=${code}`, 'aria-current': code === lang ? 'page' : null, lang: code,
      onclick: (e) => { e.preventDefault(); setLang(code); },
    }, code.toUpperCase())))));
  const right = [langs];
  if (me) right.unshift(h('button', { class: 'btn small', type: 'button', onclick: logout }, t('logout')));
  return h('header', { class: 'top' }, h('div', { class: 'wrap' },
    h('a', { class: 'brand', href: './' }, h('img', { src: 'assets/icon.svg', alt: '', width: 32, height: 32 }), 'WE Weekends'),
    h('div', { class: 'top-right' }, right)));
}

function footer() {
  return h('footer', {}, h('div', { class: 'wrap' },
    h('p', { class: 'disclaimer-short' }, t('disclaimer')),
    h('p', { class: 'foot-links' },
      h('a', { href: `privacy.html?lang=${lang}` }, t('privacy')), ' · ',
      h('a', { href: 'https://github.com/JaffarSk24/WE-Weekends', rel: 'noopener' }, t('source')), ' · ',
      h('a', { href: `https://whiteeagles.sk/${lang}/apps/`, rel: 'noopener' }, t('apps'))),
    h('p', { class: 'copy' }, '© 2026 White Eagles & Co. s. r. o.')));
}

function setLang(code) {
  lang = code;
  store.set('localStorage', LANG_KEY, code);
  const url = new URL(location.href);
  url.searchParams.set('lang', code);
  history.replaceState(null, '', url);
  if (document.body.dataset.page === 'privacy') { renderPrivacy(); return; }
  if (me && me.lang !== code) {
    // The bot writes in the page's language: keep it in step right away.
    api('POST', '/v1/lang', { lang: code }).then((res) => { if (res.ok) me.lang = code; });
  }
  render();
}

function render() {
  document.documentElement.lang = lang;
  document.title = t('page_title');
  const main = me ? settingsView() : landingView();
  root.replaceChildren(header(), h('main', { id: 'main' }, main), footer());
  centerTab();
}

// On a phone the tabs are a strip: the open one is brought to its middle.
function centerTab() {
  const active = root.querySelector('.tabs [aria-current="step"]');
  if (active) active.parentNode.scrollLeft = active.offsetLeft - (active.parentNode.clientWidth - active.offsetWidth) / 2;
}

// ---------- landing and login ----------

function landingView() {
  const features = [1, 2, 3, 4].map((n) => h('div', { class: 'card feature' }, h('h3', {}, t(`f${n}_t`)), h('p', {}, t(`f${n}_d`))));
  return h('div', { class: 'wrap' },
    h('section', { class: 'hero' },
      h('p', { class: 'eyebrow' }, t('tagline')),
      h('h1', {}, t('hero_title')),
      h('p', { class: 'lead' }, t('hero_text')),
      loginBox()),
    h('section', { class: 'grid4' }, features),
    h('section', { class: 'card how' }, h('h2', {}, t('how_t')),
      h('ol', {}, h('li', {}, t('how1')), h('li', {}, t('how2')), h('li', {}, t('how3')))));
}

function pendingLogin() {
  try {
    const raw = store.get('sessionStorage', LOGIN_KEY);
    if (!raw) return null;
    const login = JSON.parse(raw);
    if (!login || typeof login.nonce !== 'string' || typeof login.secret !== 'string' || login.until < Date.now()) return null;
    return login;
  } catch { return null; }
}

// The Telegram app is opened from this very tab (tg:// link), so no empty
// browser tab is left behind and the code field stays in front of the user.
const appLink = (nonce) => `tg://resolve?domain=${BOT}&start=l_${nonce}`;
const webLink = (nonce) => `https://t.me/${BOT}?start=l_${nonce}`;

function loginBox() {
  const box = h('div', { class: 'login' });
  const login = pendingLogin();
  if (!login) {
    const msg = h('p', { class: 'error', role: 'alert' });
    const button = h('button', { class: 'btn primary big', type: 'button' }, t('login_btn'));
    button.addEventListener('click', async () => {
      button.disabled = true;
      const res = await api('POST', '/v1/auth/start');
      button.disabled = false;
      if (!res.ok || !/^[A-Za-z0-9_-]{32}$/.test(res.data.nonce || '')) { msg.textContent = errorText(res); return; }
      store.set('sessionStorage', LOGIN_KEY, JSON.stringify({ nonce: res.data.nonce, secret: res.data.secret, until: Date.now() + res.data.expires_in * 1000 }));
      render();
      location.href = appLink(res.data.nonce);
    });
    box.append(button, msg);
    return box;
  }
  const input = h('input', { id: 'code', inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 6, pattern: '[0-9]{6}', required: true, placeholder: '000000' });
  const msg = h('p', { class: 'error', role: 'alert' });
  const submit = h('button', { class: 'btn primary', type: 'submit' }, t('login_verify'));
  const form = h('form', { class: 'code-form' },
    h('label', { for: 'code' }, t('login_code')), h('div', { class: 'row' }, input, submit));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const code = input.value.replace(/\D/g, '');
    if (code.length !== 6) { msg.textContent = t('err_invalid'); return; }
    submit.disabled = true;
    const res = await api('POST', '/v1/auth/verify', { nonce: login.nonce, secret: login.secret, code });
    submit.disabled = false;
    if (!res.ok || typeof res.data.token !== 'string') {
      msg.textContent = errorText(res);
      if (res.data.error === 'expired') { store.del('sessionStorage', LOGIN_KEY); setTimeout(render, 1500); }
      return;
    }
    store.del('sessionStorage', LOGIN_KEY);
    store.set('localStorage', TOKEN_KEY, res.data.token);
    await loadMe();
  });
  input.addEventListener('input', () => { if (input.value.replace(/\D/g, '').length === 6) form.requestSubmit(); });
  box.classList.add('card', 'login-steps');
  box.append(
    h('ol', { class: 'steps' },
      h('li', {}, h('p', {}, t('login_step1')),
        h('a', { class: 'btn', href: appLink(login.nonce) }, t('login_open')),
        h('p', { class: 'hint' }, t('login_no_app'), ' ', h('a', { href: webLink(login.nonce), target: '_blank', rel: 'noopener' }, t('login_web')))),
      h('li', {}, h('p', {}, t('login_step2')), form, msg)),
    h('button', { class: 'linkish', type: 'button', onclick: () => { store.del('sessionStorage', LOGIN_KEY); render(); } }, t('cancel')));
  setTimeout(() => input.focus(), 0);
  return box;
}

// In place of the page while the settings load, or with a way to try again.
function waiting(problem) {
  document.documentElement.lang = lang;
  root.replaceChildren(header(), h('main', { id: 'main' }, h('div', { class: 'wrap waiting' },
    problem ? [h('p', { role: 'alert' }, problem), h('button', { type: 'button', class: 'btn', onclick: () => { waiting(); loadMe(); } }, t('retry'))]
      : h('p', { class: 'hint', role: 'status' }, t('loading')))));
}

async function loadMe() {
  if (!store.get('localStorage', TOKEN_KEY)) { me = null; render(); return; }
  const res = await api('GET', '/v1/me');
  if (!res.ok) {
    me = null;
    // Still signed in, only the server did not answer: the sign-in page would mislead here.
    if (store.get('localStorage', TOKEN_KEY)) waiting(errorText(res)); else render();
    return;
  }
  me = res.data;
  draft = structuredClone(me.settings);
  saved = JSON.stringify(draft);
  const kept = store.get('sessionStorage', DRAFT_KEY);
  if (kept) {
    store.del('sessionStorage', DRAFT_KEY);
    try { draft = JSON.parse(kept); } catch { /* an unreadable draft is dropped */ }
  }
  window.scrollTo(0, 0);
  if (LANGS.includes(me.lang) && !new URLSearchParams(location.search).get('lang') && !store.get('localStorage', LANG_KEY)) lang = me.lang;
  render();
}

async function logout() {
  if (isDirty() && !window.confirm(t('leave_unsaved'))) return;
  await api('POST', '/v1/logout');
  store.del('localStorage', TOKEN_KEY);
  me = null; draft = null;
  render();
}

// ---------- form controls ----------

let uid = 0;
const nextId = () => `f${++uid}`;

function field(label, control, hint) {
  const id = control.id || (control.id = nextId());
  return h('div', { class: 'field' }, h('label', { for: id }, label), control, hint ? h('p', { class: 'hint' }, hint) : null);
}

function group(label, control, hint) {
  return h('fieldset', { class: 'field' }, h('legend', {}, label), control, hint ? h('p', { class: 'hint' }, hint) : null);
}

// A number out of its bounds goes to the nearest one, an emptied field gets
// the kept value back: the field never shows something other than is saved.
function settle(input, min, max, kept) {
  const v = Number(input.value);
  if (input.value !== '' && Number.isFinite(v) && (v < min || v > max)) {
    input.value = String(v < min ? min : max);
    input.dispatchEvent(new Event('input'));
  } else input.value = String(kept ?? '');
}

function numberInput(obj, key, min, max, step = 1, suffix = '') {
  const input = h('input', {
    type: 'number', min, max, step, value: obj[key], inputmode: step < 1 ? 'decimal' : 'numeric',
    oninput: (e) => {
      const v = Number(e.target.value);
      if (e.target.value !== '' && Number.isFinite(v) && v >= min && v <= max) { obj[key] = step < 1 ? Math.round(v * 10) / 10 : Math.round(v); markDirty(); }
    },
    onchange: (e) => settle(e.target, min, max, obj[key]),  // what is shown is what is saved
  });
  return suffix ? h('span', { class: 'with-suffix' }, input, h('span', { class: 'suffix' }, suffix)) : input;
}

// − 2 + : for small counts, easier than typing on a phone
// Children by age, up to six: the ages count for prices.
function kidsEditor(list) {
  const kids = h('div', { class: 'tags' });
  const paint = () => kids.replaceChildren(
    ...list.map((age, i) => h('span', { class: 'tag' },
      h('input', { type: 'number', min: 0, max: 17, value: age, 'aria-label': t('child_age'), class: 'age', oninput: (e) => { const v = Number(e.target.value); if (e.target.value !== '' && v >= 0 && v <= 17) { list[i] = Math.round(v); markDirty(); } }, onchange: (e) => settle(e.target, 0, 17, list[i]) }),
      h('span', { class: 'muted' }, t('years')),
      h('button', { type: 'button', 'aria-label': t('remove'), onclick: () => { list.splice(i, 1); paint(); markDirty(); } }, '×'))),
    list.length < 6 ? h('button', { type: 'button', class: 'btn small', onclick: () => { list.push(8); paint(); markDirty(); } }, `+ ${t('add_child')}`) : '');
  paint();
  return kids;
}

function stepper(obj, key, min, max, label, onchange) {
  const out = h('output', { 'aria-live': 'polite' }, String(obj[key]));
  const set = (v) => { obj[key] = Math.min(max, Math.max(min, v)); out.textContent = String(obj[key]); if (onchange) onchange(); markDirty(); };
  const box = h('div', { class: 'stepper', role: 'group', 'aria-label': label },
    h('button', { type: 'button', 'aria-label': '−', onclick: () => set(obj[key] - 1) }, '−'), out,
    h('button', { type: 'button', 'aria-label': '+', onclick: () => set(obj[key] + 1) }, '+'));
  box.show = () => { out.textContent = String(obj[key]); };  // after the value was changed from outside
  return box;
}

function select(obj, key, options, onchange) {
  return h('select', {
    onchange: (e) => { const raw = e.target.value; obj[key] = raw === '' ? null : (typeof options[0][0] === 'number' ? Number(raw) : raw); markDirty(); if (onchange) onchange(); },
  }, options.map(([value, label]) => h('option', { value: value ?? '', selected: obj[key] === value }, label)));
}

function toggle(obj, key, label, onchange) {
  const id = nextId();
  return h('label', { class: 'switch', for: id },
    h('input', { type: 'checkbox', role: 'switch', id, checked: Boolean(obj[key]), onchange: (e) => { obj[key] = e.target.checked; markDirty(); if (onchange) onchange(); } }),
    h('span', { class: 'track', 'aria-hidden': 'true' }),
    h('span', { class: 'switch-label' }, label));
}

function chips(list, options, { min = 0, max = Infinity } = {}) {
  return h('div', { class: `chips chips-${options.length}` }, options.map(([value, label]) => {
    const btn = h('button', { type: 'button', class: 'chip', 'aria-pressed': String(list.includes(value)) }, label);
    btn.addEventListener('click', () => {
      const i = list.indexOf(value);
      if (i >= 0 && list.length > min) list.splice(i, 1);
      else if (i < 0 && list.length < max) list.push(value);
      btn.setAttribute('aria-pressed', String(list.includes(value)));
      markDirty();
    });
    return btn;
  }));
}

function segmented(obj, key, options, onchange) {
  const wrap = h('div', { class: `segmented seg-${options.length}`, role: 'radiogroup' });
  const paint = () => wrap.querySelectorAll('button').forEach((b, i) => b.setAttribute('aria-checked', String(obj[key] === options[i][0])));
  options.forEach(([value, label]) => wrap.append(h('button', {
    type: 'button', role: 'radio', onclick: () => { obj[key] = value; paint(); markDirty(); if (onchange) onchange(); },
  }, label)));
  paint();
  return wrap;
}

function slider(obj, key, label) {
  const out = h('output', {}, String(obj[key]));
  const id = nextId();
  return h('div', { class: 'slider' },
    h('label', { for: id }, label),
    h('input', { id, type: 'range', min: 0, max: 10, step: 1, value: obj[key], oninput: (e) => { obj[key] = Number(e.target.value); out.textContent = e.target.value; draft.rating.preset = 'custom'; markDirty(); paintPresets(); } }),
    out);
}

// Country search: every country is known by its name in Russian, Slovak and
// English and by its code; only a country picked from the suggestions can be
// added, so a typo never silently turns into an empty search.
const fold = (s) => s.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/ё/g, 'е').trim();
let countryIndex = null;
function countries() {
  if (countryIndex && countryIndex.lang === lang) return countryIndex.list;
  const names = Object.fromEntries(['ru', 'sk', 'en'].map((l) => {
    try { return [l, new Intl.DisplayNames([l], { type: 'region' })]; } catch { return [l, null]; }
  }));
  const list = geo.countries.map((code) => {
    const all = ['ru', 'sk', 'en'].map((l) => (code === 'XK' ? { ru: 'Косово', sk: 'Kosovo', en: 'Kosovo' }[l] : names[l] && names[l].of(code)) || code);
    return { code, name: countryName(code), keys: [...new Set([...all.map(fold), code.toLowerCase()])] };
  }).sort((a, b) => a.name.localeCompare(b.name, lang));
  countryIndex = { lang, list };
  return list;
}

function suggest(query, exclude, source = countries) {
  const q = fold(query);
  if (!q) return [];
  const starts = [], inside = [];
  for (const c of source()) {
    if (exclude.includes(c.code)) continue;
    if (c.keys.some((k) => k.startsWith(q) || k.split(/[\s-]+/).some((w) => w.startsWith(q)))) starts.push(c);
    else if (q.length >= 3 && c.keys.some((k) => k.includes(q))) inside.push(c);
  }
  return [...starts, ...inside].slice(0, 8);
}

function combobox({ placeholder, exclude, onPick, source = countries }) {
  const listId = nextId();
  const input = h('input', { type: 'text', role: 'combobox', 'aria-expanded': 'false', 'aria-controls': listId, 'aria-autocomplete': 'list', autocomplete: 'off', placeholder });
  const list = h('ul', { id: listId, role: 'listbox', class: 'options', hidden: true });
  const msg = h('p', { class: 'error small', role: 'alert' });
  let items = [], active = -1;
  const close = () => { list.hidden = true; input.setAttribute('aria-expanded', 'false'); active = -1; };
  const pick = (c) => { onPick(c.code); input.value = ''; msg.textContent = ''; close(); input.focus(); };
  const paint = () => {
    list.replaceChildren(...items.map((c, i) => {
      const li = h('li', { role: 'option', id: `${listId}-${i}`, 'aria-selected': String(i === active) }, c.name, h('span', { class: 'code' }, c.badge || c.code));
      li.addEventListener('mousedown', (e) => { e.preventDefault(); pick(c); });
      return li;
    }));
    list.hidden = items.length === 0;
    input.setAttribute('aria-expanded', String(!list.hidden));
    if (active >= 0) input.setAttribute('aria-activedescendant', `${listId}-${active}`); else input.removeAttribute('aria-activedescendant');
  };
  input.addEventListener('input', () => {
    items = suggest(input.value, exclude(), source);
    active = items.length ? 0 : -1;
    msg.textContent = input.value.trim() && !items.length ? t(source === countries ? 'no_country' : 'no_place') : '';
    paint();
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); active = (active + 1) % items.length; paint(); }
    else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); active = (active - 1 + items.length) % items.length; paint(); }
    else if (e.key === 'Enter') { e.preventDefault(); if (active >= 0) pick(items[active]); else if (input.value.trim()) msg.textContent = t(source === countries ? 'pick_country' : 'pick_place'); }
    else if (e.key === 'Escape') close();
  });
  input.addEventListener('blur', () => { setTimeout(close, 100); if (input.value.trim()) msg.textContent = t(source === countries ? 'pick_country' : 'pick_place'); });
  input.addEventListener('focus', () => { if (input.value.trim()) { items = suggest(input.value, exclude(), source); paint(); } });
  return h('div', { class: 'combo' }, input, list, msg);
}

function countryPicker(list, max) {
  const tags = h('div', { class: 'tags' });
  const paint = () => tags.replaceChildren(...list.map((code) => h('span', { class: 'tag' }, countryName(code),
    h('button', { type: 'button', 'aria-label': `${t('remove')} ${countryName(code)}`, onclick: () => { list.splice(list.indexOf(code), 1); paint(); markDirty(); } }, '×'))));
  paint();
  return h('div', { class: 'picker' },
    combobox({ placeholder: t('add_country'), exclude: () => list, onPick: (code) => { if (list.length < max) { list.push(code); paint(); markDirty(); } } }),
    tags);
}

// Cities and resorts a user never wants: picked from the known list only.
let placeIndex = null;
function places() {
  if (placeIndex && placeIndex.lang === lang) return placeIndex.list;
  const list = Object.entries(geo.places || {}).map(([id, p]) => ({
    code: id, badge: p.country, name: `${p[lang] || p.en}, ${countryName(p.country)}`,
    keys: [...new Set([p.en, p.ru, p.sk, ...p.match.map((m) => m.replace(/_/g, ' '))].map(fold))],
  })).sort((a, b) => a.name.localeCompare(b.name, lang));
  placeIndex = { lang, list };
  return list;
}

function placePicker(list, max) {
  const label = (id) => { const p = (geo.places || {})[id]; return p ? (p[lang] || p.en) : id; };
  const tags = h('div', { class: 'tags' });
  const paint = () => tags.replaceChildren(...list.map((id) => h('span', { class: 'tag' }, label(id),
    h('button', { type: 'button', 'aria-label': `${t('remove')} ${label(id)}`, onclick: () => { list.splice(list.indexOf(id), 1); paint(); markDirty(); } }, '×'))));
  paint();
  return h('div', { class: 'picker' },
    combobox({ placeholder: t('add_place'), exclude: () => list, source: places, onPick: (id) => { if (list.length < max) { list.push(id); paint(); markDirty(); } } }),
    tags);
}

// One country or none, for citizenship and residence.
function countrySingle(obj, key, allowed, emptyLabel) {
  const box = h('div', { class: 'single' });
  const paint = () => {
    if (obj[key]) {
      box.replaceChildren(h('span', { class: 'tag big' }, countryName(obj[key]),
        h('button', { type: 'button', 'aria-label': t('remove'), onclick: () => { obj[key] = null; paint(); markDirty(); } }, '×')));
    } else {
      box.replaceChildren(combobox({
        placeholder: emptyLabel,
        exclude: () => (allowed ? geo.countries.filter((c) => !allowed.includes(c)) : []),
        onPick: (code) => { obj[key] = code; paint(); markDirty(); },
      }));
    }
  };
  paint();
  return box;
}

// The two dates of a range. A cleared or half-typed date is not taken, the end
// follows the start, and leaving a field shows what is kept: the server takes
// neither an empty date nor a range that ends before it starts or lasts over 120 days.
function dateInputs(item, gap) {
  const real = (value) => /^2\d{3}-\d{2}-\d{2}$/.test(value);
  const fit = () => {
    const first = shiftDay(item.start, gap), last = shiftDay(item.start, 120);
    if (item.end < first) item.end = first;
    if (item.end > last) item.end = last;
  };
  const show = () => {
    fit();
    start.value = item.start; end.value = item.end;
    end.min = shiftDay(item.start, gap); end.max = shiftDay(item.start, 120);
    markDirty();
  };
  const start = h('input', { type: 'date', value: item.start, min: localDay(0), onblur: show,
    onchange: (e) => {
      if (!real(e.target.value)) return;
      const days = Math.round((new Date(item.end) - new Date(item.start)) / 86400000);
      item.start = e.target.value;
      if (item.end < shiftDay(item.start, gap)) item.end = shiftDay(item.start, Math.max(days, gap));  // moved past the end: as long as before
      show();
    } });
  const end = h('input', { type: 'date', value: item.end, min: shiftDay(item.start, gap), max: shiftDay(item.start, 120), onblur: show,
    onchange: (e) => { if (real(e.target.value)) { item.end = e.target.value; markDirty(); } } });
  return [h('label', {}, t('from'), start), h('label', {}, t('to'), end)];
}

function rangeList(list, max, withScope) {
  const box = h('div', { class: 'ranges' });
  const today = localDay(0);
  const paint = () => {
    box.replaceChildren(...list.map((item, i) => h('div', { class: 'range' },
      dateInputs(item, 0),
      withScope ? segmented(item, 'scope', [['all', t('scope_all')], ['family', t('scope_family')]]) : null,
      h('button', { type: 'button', class: 'icon-btn', 'aria-label': t('remove'), onclick: () => { list.splice(i, 1); paint(); markDirty(); } }, '×'))),
    list.length < max ? h('button', { type: 'button', class: 'btn small', onclick: () => { list.push(withScope ? { start: today, end: today, scope: 'all' } : { start: today, end: today }); paint(); markDirty(); } }, `+ ${t('add_range')}`) : '');
  };
  paint();
  return box;
}

// A day as YYYY-MM-DD in the user's own time, some days from today.
function localDay(days) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function shiftDay(day, days) {
  const [y, m, d] = day.split('-').map(Number);
  const x = new Date(y, m - 1, d + days);
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`;
}

function transportOptions() {
  return [['air', t('tr_air')], ['train', t('tr_train')], ['car', t('tr_car')]];
}

// Where car and train trips start: searched by the server, picked from the list.
function homePicker(profile) {
  const box = h('div', { class: 'home' });
  const paint = (found, error) => {
    if (profile.home && !found) {
      box.replaceChildren(h('span', { class: 'tag big' }, profile.home.name,
        h('button', { type: 'button', 'aria-label': t('remove'), onclick: () => { profile.home = null; paint(); markDirty(); } }, '×')));
      return;
    }
    const input = h('input', { type: 'text', maxlength: 120, placeholder: t('home_ph'), 'aria-label': t('home') });
    const search = async () => {
      const q = input.value.trim();
      if (q.length < 3) return;
      const res = await api('GET', `/v1/places?q=${encodeURIComponent(q)}&lang=${lang}`);
      paint(res.ok ? res.data.places : [], res.ok ? (res.data.places.length ? '' : t('home_none')) : errorText(res));
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); search(); } });
    box.replaceChildren(h('div', { class: 'url-row' }, input, h('button', { type: 'button', class: 'btn small', onclick: search }, t('find'))),
      found && found.length ? h('div', { class: 'home-results' }, ...found.map((place) => h('button', { type: 'button', class: 'btn small home-pick',
        onclick: () => { profile.home = place; paint(); markDirty(); } }, place.name))) : '',
      error ? h('p', { class: 'error small', role: 'alert' }, error) : '');
  };
  paint();
  return box;
}

// The car: fuel, consumption, and the user's own price if they know it.
function carSettings(car) {
  const unit = () => (car.fuel === 'electric' ? t('unit_kwh') : t('unit_l'));
  const perBox = h('span', {});
  const priceBox = h('span', {});
  const paint = () => {
    perBox.replaceChildren(numberInput(car, 'per_100', 1, 40, 0.1, `${unit()} / 100 ${t('km')}`));
    const own = h('input', { type: 'number', min: 0.05, max: 5, step: 0.01, inputmode: 'decimal', value: car.price ?? '', placeholder: t('car_price_ph'),
      oninput: (e) => { const v = Number(e.target.value); car.price = e.target.value !== '' && v >= 0.05 && v <= 5 ? Math.round(v * 100) / 100 : null; markDirty(); },
      onchange: (e) => settle(e.target, 0.05, 5, car.price) });
    priceBox.replaceChildren(h('span', { class: 'with-suffix' }, own, h('span', { class: 'suffix' }, `€ / ${unit()}`)));
  };
  paint();
  return h('div', {},
    group(t('car_fuel'), segmented(car, 'fuel', [['petrol', t('fuel_petrol')], ['diesel', t('fuel_diesel')], ['electric', t('fuel_electric')]], paint)),
    h('div', { class: 'two' }, field(t('car_per_100'), perBox), field(t('car_price'), priceBox)),
    h('p', { class: 'hint' }, t('car_hint')));
}

// A warning under a control, said while its rule gives a text; every change of
// the settings asks all of them again, so none goes stale.
const notes = [];
function note(rule) {
  const el = h('p', { class: 'hint warn-text', role: 'status' });
  const paint = () => { const text = rule(); if (el.textContent !== text) el.textContent = text; el.hidden = !text; };
  notes.push(paint);
  paint();
  return el;
}

// The fewest workdays a trip of so many nights can take, leaving after work
// and landing before it: the days in between, from the best weekday.
function leastWorkdays(nights, workdays) {
  const from = [0, 1, 2, 3, 4, 5, 6].map((day) => Array.from({ length: nights - 1 }, (_, i) => (day + i) % 7 + 1).filter((d) => workdays.includes(d)).length);
  return Math.min(...from);
}

function panel(title, intro, ...body) {
  return h('div', { class: 'panel' }, h('h2', {}, title), intro ? h('p', { class: 'intro' }, intro) : null, body);
}

// ---------- settings ----------

// Stops the whole search for this user, or starts it again. It works at once,
// apart from the settings, which wait for "Save".
function runSwitch() {
  const button = h('button', {
    type: 'button', class: me.paused ? 'btn primary' : 'btn',
    onclick: async () => {
      button.disabled = true;
      const paused = !me.paused;
      const res = await api('POST', '/v1/pause', { paused });
      if (res.ok) {
        me.paused = paused;
        render();
        root.querySelector('.run .btn')?.focus();
        return;
      }
      button.disabled = false;
      window.alert(errorText(res));
    },
  }, t(me.paused ? 'run_resume' : 'run_stop'));
  return h('div', { class: me.paused ? 'run stopped' : 'run' },
    h('div', { class: 'run-text', role: 'status' }, h('strong', {}, t(me.paused ? 'run_off' : 'run_on')), h('span', {}, t(me.paused ? 'run_off_d' : 'run_on_d'))),
    button,
    me.paused || me.status !== 'active' ? null : askNow());
}

// A digest right away, by the settings as they are on the page: unsaved ones
// are saved first. Once a day, or up to three times while nothing is found.
let nowTimer = 0;
function askNow() {
  const text = h('span', { role: 'status' });
  const button = h('button', { type: 'button', class: 'btn primary', onclick: ask }, t('now_ask'));
  const box = h('div', { class: 'run-now' }, h('div', { class: 'run-text' }, h('strong', {}, t('now_title')), text), button);
  const paint = (problem) => {
    button.disabled = me.now !== 'ready';
    text.textContent = problem || t(`now_${me.now}`);
    clearTimeout(nowTimer);
    if (me.now === 'pending') nowTimer = setTimeout(check, 15000);
  };
  async function check() {
    if (!me || !box.isConnected) return;
    const res = await api('GET', '/v1/me');
    if (!me) return;
    if (res.ok) me.now = res.data.now;
    paint();
  }
  async function ask() {
    button.disabled = true;
    if (isDirty()) {
      await save();
      if (!me || isDirty()) { if (me) paint(t('now_unsaved')); return; }
    }
    const res = await api('POST', '/v1/now');
    if (!me) return;
    if (!res.ok) { paint(errorText(res)); return; }
    me.now = res.data.now;
    if (box.isConnected) paint(); else render();  // the page was drawn anew while saving
  }
  paint();
  return box;
}

const TABS = ['from', 'where', 'budget', 'calendar', 'feeds', 'score', 'digest'];
let tab = TABS.includes(store.get('sessionStorage', 'wew.tab')) ? store.get('sessionStorage', 'wew.tab') : 'from';
let paintPresets = () => {};
let openTab = null;

function settingsView() {
  const s = draft;
  notes.length = 0;
  // Trips so long that they always take more workdays than allowed: nothing would ever be found.
  const lostNote = () => note(() => {
    const lost = leastWorkdays(s.trip.nights_min, s.calendar.workdays);
    return lost > s.calendar.max_lost_workdays ? fmt('nights_lost', { n: s.trip.nights_min, k: lost, m: s.calendar.max_lost_workdays }) : '';
  });
  const status = [];
  if (me.status === 'waitlist') status.push(h('p', { class: 'banner warn' }, fmt('st_waitlist', { n: me.waitlist_position })));
  const stoppedNote = me.paused ? h('p', { class: 'banner' }, t('st_paused')) : null;
  if (stoppedNote) status.push(stoppedNote);
  if (!me.configured) status.push(h('p', { class: 'banner' }, t('st_new')));

  // 1. From where and who
  const from = panel(t('tab_from'), t('from_intro'),
    me.configured ? runSwitch() : null,
    group(t('origins'), chips(s.profile.origins, Object.entries(geo.airports).map(([code, city]) => [code, `${city} ${code}`]), { min: 1, max: 6 }), t('origins_hint')),
    h('div', { class: 'two' },
      group(t('citizenship'), countrySingle(s.profile, 'citizenship', null, t('add_country'))),
      group(t('residence'), countrySingle(s.profile, 'eu_residence', geo.eu_residence, t('residence_none')))),
    h('p', { class: 'hint' }, t('residence_hint')),
    h('h3', {}, t('s_home')),
    group(t('home'), homePicker(s.profile), t('home_hint')),
    carSettings(s.profile.car));

  // 2. Where
  const prio = (key) => h('div', { class: 'prio-row' }, h('span', { class: 'prio-label' }, t(key)), segmented(s.priorities, key, t('prio').map((label, i) => [i, label])));
  // The shortest trip never passes the longest: moving one stepper past the other takes it along.
  const nightsMin = stepper(s.trip, 'nights_min', 1, 7, t('nights_min'), () => {
    if (s.trip.nights_max < s.trip.nights_min) { s.trip.nights_max = s.trip.nights_min; nightsMax.show(); }
  });
  const nightsMax = stepper(s.trip, 'nights_max', 1, 14, t('nights_max'), () => {
    if (s.trip.nights_min > s.trip.nights_max) { s.trip.nights_min = s.trip.nights_max; nightsMin.show(); }
  });
  const where = panel(t('tab_where'), t('where_intro'),
    group(t('priorities'), h('div', { class: 'prio' }, prio('sea'), prio('mountains'), prio('sights'))),
    group(t('groups'), chips(s.geography.groups, Object.keys(geo.groups).map((g) => [g, t(`g_${g}`)]), { max: 20 })),
    h('div', { class: 'two' },
      group(t('include'), countryPicker(s.geography.include, 250)),
      group(t('exclude'), countryPicker(s.geography.exclude, 250))),
    group(t('exclude_places'), placePicker(s.geography.exclude_places, 50), t('exclude_places_hint')),
    h('h3', {}, t('s_trip')),
    h('div', { class: 'two compact' },
      group(t('nights_min'), nightsMin), group(t('nights_max'), nightsMax)),
    lostNote(),
    group(t('horizon'), segmented(s.trip, 'horizon_days', [[30, '30'], [60, '60'], [90, '90'], [120, '120'], [180, '180']])));

  // 3. Budget and stay
  const fam = s.budgets.family;
  const familyBox = h('div', { class: 'sub', hidden: !fam.enabled });
  const kids = kidsEditor(fam.children);
  familyBox.append(
    h('div', { class: 'two' }, group(t('adults'), stepper(fam, 'adults', 1, 4, t('adults'))), field(t('family_budget'), numberInput(fam, 'budget_eur', 50, 30000, 1, '€'))),
    group(t('children'), kids));
  const budget = panel(t('tab_budget'), t('budget_hint'),
    h('div', { class: 'two' }, field(t('solo_budget'), numberInput(s.budgets.solo, 'budget_eur', 30, 10000, 1, '€'))),
    toggle(s.budgets, 'include_transfer', t('include_transfer')),
    toggle(fam, 'enabled', t('family_enable'), () => { familyBox.hidden = !fam.enabled; }),
    familyBox,
    h('h3', {}, t('s_stay')),
    h('div', { class: 'two' },
      group(t('min_rating'), segmented(s.stay, 'min_rating', [[7, '7+'], [7.5, '7.5+'], [8, '8+'], [8.5, '8.5+'], [9, '9+']])),
      group(t('min_stars'), segmented(s.stay, 'min_stars', [[0, t('stars_any')], [3, '3+'], [4, '4+'], [5, '5']]))),
    h('div', { class: 'two' },
      field(t('min_reviews'), numberInput(s.stay, 'min_reviews', 0, 5000)),
      group(t('breakfast'), segmented(s.stay, 'breakfast', [['any', t('bf_any')], ['prefer', t('bf_prefer')], ['require', t('bf_require')]]))));

  // 4. Calendar
  const school = s.calendar.school;
  const schoolRegion = h('div', { class: 'sub', hidden: school.mode !== 'region' }, h('span', { class: 'sub-label' }, t('region')), segmented(school, 'region', geo.school_regions.SK.map((r) => [r, t(`r_${r.replace('-', '_')}`)])));
  const schoolManual = h('div', { class: 'sub', hidden: school.mode !== 'manual' }, rangeList(school.manual, 12, false));
  const calendar = panel(t('tab_calendar'), t('calendar_intro'),
    group(t('holiday_country'), segmented(s.calendar, 'holiday_country', geo.holiday_countries.map((c) => [c, countryName(c)]))),
    group(t('workdays'), chips(s.calendar.workdays, t('days').map((d, i) => [i + 1, d]), { max: 7 })),
    group(t('max_lost'), segmented(s.calendar, 'max_lost_workdays', [[0, t('lost_0')], [1, t('lost_1')], [2, t('lost_2')]])),
    lostNote(),
    group(t('school'), h('div', {},
      segmented(school, 'mode', [['none', t('school_none')], ['region', t('school_region')], ['manual', t('school_manual')]], () => {
        if (school.mode === 'region' && !school.region) { school.region = 'SK-BL'; schoolRegion.replaceChildren(h('span', { class: 'sub-label' }, t('region')), segmented(school, 'region', geo.school_regions.SK.map((r) => [r, t(`r_${r.replace('-', '_')}`)]))); }
        schoolRegion.hidden = school.mode !== 'region';
        schoolManual.hidden = school.mode !== 'manual';
      }), schoolRegion, schoolManual)),
    group(t('busy'), rangeList(s.calendar.busy, 30, true), t('busy_hint')));

  // 5. Feeds: the digests a user picks, as cards
  const freqOptions = Object.entries(t('freq'));
  const feed = (key, icon, extra) => {
    const b = s.blocks[key];
    const body = h('div', { class: 'feed-body', hidden: !b.enabled }, group(t('how_often'), segmented(b, 'freq', freqOptions)), extra || null);
    const card = h('article', { class: `feed${b.enabled ? ' on' : ''}` });
    const sw = toggle(b, 'enabled', t('enabled'), () => { body.hidden = !b.enabled; card.classList.toggle('on', b.enabled); });
    card.append(h('div', { class: 'feed-head' },
      h('div', { class: 'feed-title' }, h('h3', {}, h('span', { class: 'feed-icon', 'aria-hidden': 'true' }, icon), t(`b_${key}`)), h('p', {}, t(`b_${key}_d`))),
      sw), body);
    return card;
  };
  // Holiday trips: each on its own dates with its own transport, party, places, hotels and suggestions.
  const vac = s.blocks.vacation;
  const tripsBox = h('div', { class: 'trips' });
  const newTrip = () => {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(4)), (b) => b.toString(16).padStart(2, '0')).join('');
    const day = localDay(30);
    return { id, name: '', start: day, end: localDay(37), transport: 'air', party: 'family', family: { adults: fam.adults, children: [...fam.children] },
      countries: [], exclude_places: [], hotels: [], hotel_names: {}, price_alerts: {}, free_cancellation: false, pay_later: false, flexible: false,
      flex_nights: 10, suggest: { enabled: false, max_hotel_eur: 3500, min_stars: 5, all_inclusive: true, aquapark: false, min_rating: 8.5 } };
  };
  const tripCard = (trip, index) => {
    const hotels = h('div', { class: 'hotels' });
    const paintHotels = (polled) => {
      // The status poll repaints every few seconds: not while the user types here,
      // and never at the cost of an address typed but not added yet.
      if (polled === true && hotels.contains(document.activeElement)) return;
      const typed = hotels.querySelector('.url-row input');
      const input = h('input', { type: 'url', inputmode: 'url', placeholder: t('hotel_placeholder'), 'aria-label': t('hotel_url'), value: polled === true && typed ? typed.value : '' });
      const msg = h('p', { class: 'error small', role: 'alert' });
      const add = () => {
        const url = normalizeBooking(input.value);
        if (!url) { msg.textContent = isBookingShare(input.value) ? t('hotel_share') : t('hotel_bad'); return; }
        if (!trip.hotels.includes(url) && trip.hotels.length < 10) { trip.hotels.push(url); markDirty(); }
        paintHotels();
      };
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } });
      const row = (url, i) => {
        const st = hotelStatus[url];
        const status = h('p', { class: `hotel-status ${st ? st.status : 'pending'}` });
        // What the hotel was matched to, with where it stands, so a wrong match shows at once.
        const checks = () => [
          st.place ? ` · ${st.place}` : '',
          st.lat != null ? [' · ', h('a', { href: `https://www.google.com/maps/search/?api=1&query=${st.lat},${st.lon}`, target: '_blank', rel: 'noopener noreferrer' }, t('on_map'))] : '',
          st.ta_url ? [' · ', h('a', { href: st.ta_url, target: '_blank', rel: 'noopener noreferrer' }, 'TripAdvisor')] : ''];
        if (!st || st.status === 'pending') status.textContent = t('hotel_pending');
        else if (st.status === 'found') status.append(fmt('hotel_found', { name: st.name, r: (st.rating || 0).toFixed(1), c: st.reviews || 0 }), ...checks().flat());
        else if (st.status === 'located') status.append(fmt('hotel_located', { name: st.name }), ...checks().flat());
        // Not found on TripAdvisor: its link makes the match exact, and a search finds the page in a click.
        const findTa = () => h('p', { class: 'hint' }, t('hotel_add_ta'), ' ',
          h('a', { href: `https://www.google.com/search?q=${encodeURIComponent(`${(st && st.name) || hotelLabel(url)} ${(st && st.place) || ''} tripadvisor`)}`, target: '_blank', rel: 'noopener noreferrer' }, t('hotel_find_ta')));
        const alias = h('input', { type: 'text', maxlength: 100, value: trip.hotel_names[url] || '', placeholder: t('hotel_alias'), 'aria-label': t('hotel_alias'),
          oninput: (e) => { const v = e.target.value.replace(/[<>\u0000-\u001f]/g, ''); if (v.trim()) trip.hotel_names[url] = v; else delete trip.hotel_names[url]; markDirty(); } });
        // Between full summaries a hotel with a price here writes only once it costs that or less.
        const alert = h('input', { type: 'number', min: 50, max: 50000, step: 10, inputmode: 'numeric', class: 'alert-price', value: trip.price_alerts[url] || '',
          placeholder: t('alert_placeholder'), 'aria-label': t('alert_label'),
          oninput: (e) => { const v = Math.round(Number(e.target.value)); if (v >= 50 && v <= 50000) trip.price_alerts[url] = v; else delete trip.price_alerts[url]; markDirty(); },
          onchange: (e) => settle(e.target, 50, 50000, trip.price_alerts[url]) });
        return h('div', { class: 'hotel-row' },
          h('span', { class: 'tag' },
            h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, hotelLabel(url)),
            h('button', { type: 'button', 'aria-label': `${t('remove')} ${hotelLabel(url)}`, onclick: () => { trip.hotels.splice(i, 1); delete trip.hotel_names[url]; delete trip.price_alerts[url]; paintHotels(); markDirty(); } }, '×')),
          h('label', { class: 'alert' }, t('alert_label'), alert, h('span', { class: 'muted' }, '€')),
          st && st.status === 'not_found' ? h('div', { class: 'hotel-fix' }, h('p', { class: 'hotel-status not_found' }, t('hotel_not_found')), alias, findTa()) : status,
          st && st.status === 'located' && !url.includes('tripadvisor.') ? findTa() : '');
      };
      hotels.replaceChildren(
        trip.hotels.length ? h('div', { class: 'hotel-list' }, ...trip.hotels.map(row)) : '',
        trip.hotels.length < 10 ? h('div', { class: 'url-row' }, input, h('button', { type: 'button', class: 'btn small', onclick: add }, t('add'))) : '',
        trip.hotels.length < 10 ? h('p', { class: 'hint example' }, t('hotel_example'), ' ', h('code', {}, 'https://www.booking.com/hotel/tr/lonicera-resort-spa.html')) : '',
        trip.hotels.length < 10 ? h('p', { class: 'hint' }, t('hotel_ta_hint')) : '', msg);
    };
    paintHotels();
    hotelPainters.push(paintHotels);
    const family = h('div', { class: 'sub', hidden: trip.party !== 'family' },
      group(t('adults'), stepper(trip.family, 'adults', 1, 6, t('adults'))),
      group(t('children'), kidsEditor(trip.family.children)),
      h('p', { class: 'hint' }, t('vac_family_hint')));
    const flex = h('div', { class: 'sub', hidden: !trip.flexible },
      group(t('flex_nights'), stepper(trip, 'flex_nights', 3, 21, t('flex_nights'))),
      h('p', { class: 'hint' }, t('flex_hint')));
    const sug = trip.suggest;
    const sugBox = h('div', { class: 'sub', hidden: !sug.enabled },
      h('div', { class: 'two' },
        field(t('suggest_max'), numberInput(sug, 'max_hotel_eur', 100, 50000, 1, '€')),
        group(t('min_stars'), segmented(sug, 'min_stars', [[0, t('stars_any')], [3, '3+'], [4, '4+'], [5, '5']]))),
      group(t('min_rating'), segmented(sug, 'min_rating', [[7.5, '7.5+'], [8, '8+'], [8.5, '8.5+'], [9, '9+']])),
      toggle(sug, 'all_inclusive', t('all_inclusive')), toggle(sug, 'aquapark', t('aquapark')),
      h('p', { class: 'hint' }, t('suggest_beach')));
    const homeNote = note(() => (trip.transport === 'air' || s.profile.home ? '' : t('needs_home')));
    const title = h('h4', {}, trip.name || fmt('trip_n', { n: index + 1 }));
    // Dates nothing can be found for: gone by, or a period too short for the nights.
    const dateNote = note(() => {
      const nights = Math.round((new Date(trip.end) - new Date(trip.start)) / 86400000);
      if (trip.flexible && nights > trip.flex_nights) return shiftDay(localDay(2), trip.flex_nights) > trip.end ? t('trip_past') : '';
      if (trip.start <= localDay(0)) return t('trip_past');
      return trip.flexible && nights < trip.flex_nights ? fmt('flex_short', { n: trip.flex_nights }) : '';
    });
    return h('article', { class: 'trip' },
      h('div', { class: 'trip-head' }, title,
        h('button', { type: 'button', class: 'btn small danger', onclick: () => { if (window.confirm(t('trip_remove_confirm'))) { vac.trips.splice(index, 1); paintTrips(); markDirty(); } } }, t('trip_remove'))),
      field(t('trip_name'), h('input', { type: 'text', maxlength: 60, value: trip.name, placeholder: t('trip_name_ph'),
        oninput: (e) => { trip.name = e.target.value.replace(/[<>\u0000-\u001f]/g, ''); title.textContent = trip.name || fmt('trip_n', { n: index + 1 }); markDirty(); } })),
      group(t('trip_dates'), h('div', {}, h('div', { class: 'range' }, dateInputs(trip, 1)), dateNote)),
      toggle(trip, 'flexible', t('flexible'), () => { flex.hidden = !trip.flexible; }), flex,
      group(t('transport'), segmented(trip, 'transport', transportOptions())), homeNote,
      group(t('party'), segmented(trip, 'party', [['solo', t('solo')], ['family', t('family')]], () => { family.hidden = trip.party !== 'family'; })), family,
      group(t('vac_countries'), countryPicker(trip.countries, 30)),
      group(t('trip_exclude'), placePicker(trip.exclude_places, 50), t('trip_exclude_hint')),
      group(t('hotels'), hotels),
      toggle(trip, 'free_cancellation', t('free_cancellation')), toggle(trip, 'pay_later', t('pay_later')),
      h('p', { class: 'hint' }, t('terms_hint')),
      toggle(sug, 'enabled', t('suggest'), () => { sugBox.hidden = !sug.enabled; }), sugBox);
  };
  let pageNotes = 0;  // the notes after these belong to the trips and are made anew with them
  const paintTrips = () => {
    hotelPainters.length = 0;
    notes.length = pageNotes;
    tripsBox.replaceChildren(...vac.trips.map(tripCard),
      vac.trips.length < 8 ? h('button', { type: 'button', class: 'btn', onclick: () => { vac.trips.push(newTrip()); paintTrips(); markDirty(); } }, `+ ${t('trip_add')}`) : '');
  };
  // Weekends: by air, by train or by car from home.
  const wk = s.blocks.weekends;
  const driveBox = h('div', { class: 'sub', hidden: wk.transport !== 'car' },
    field(t('max_drive'), select(wk, 'max_drive_hours', Array.from({ length: 9 }, (_, i) => [i + 2, fmt('hours_n', { n: i + 2 })]))));
  const wkNote = note(() => {
    if (wk.transport === 'air') return '';
    if (!s.profile.home) return t('needs_home');
    return s.trip.nights_min > 2 || s.trip.nights_max < 2 ? t('ground_nights') : '';
  });
  const weekendsExtra = h('div', {},
    group(t('transport'), segmented(wk, 'transport', transportOptions(), () => { driveBox.hidden = wk.transport !== 'car'; })),
    driveBox, wkNote);
  pageNotes = notes.length;
  paintTrips();
  refreshHotels();
  hotelsRefresh = () => refreshHotels();
  const feeds = panel(t('tab_feeds'), t('feeds_intro'),
    h('div', { class: 'feeds' },
      feed('weekends', '🌊', weekendsExtra),
      feed('diamonds', '💎', field(t('max_price'), numberInput(s.blocks.diamonds, 'max_price_eur', 10, 300, 1, '€'))),
      feed('wow', '🔥', field(t('max_ppn'), numberInput(s.blocks.wow, 'max_per_person_night', 10, 500, 1, '€'))),
      feed('vacation', '🌴', h('div', {},
        h('p', { class: 'hint' }, t('trips_intro')), tripsBox,
        h('p', { class: 'hint' }, t('hotel_price_note'))))));

  // 6. Scoring: presets as cards, sliders folded away
  const KEYS = ['price', 'times', 'workdays', 'weather', 'stay', 'discount'];
  const PRESETS = { cheap: [10, 5, 6, 3, 3, 6], comfort: [5, 8, 7, 6, 8, 4], kids: [6, 7, 5, 7, 9, 5] };
  const weightsBox = h('div', {});
  const paintWeights = () => weightsBox.replaceChildren(...KEYS.map((k) => slider(s.rating.weights, k, t(`w_${k}`))));
  const presetCards = h('div', { class: 'presets', role: 'radiogroup' });
  paintPresets = () => presetCards.querySelectorAll('button').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.preset === s.rating.preset)));
  for (const p of ['cheap', 'comfort', 'kids', 'custom']) {
    presetCards.append(h('button', {
      type: 'button', role: 'radio', class: 'preset', 'data-preset': p,
      onclick: () => {
        s.rating.preset = p;
        if (PRESETS[p]) KEYS.forEach((k, i) => { s.rating.weights[k] = PRESETS[p][i]; });
        paintWeights(); paintPresets(); markDirty();
        if (p === 'custom') fine.open = true;
      },
    }, h('strong', {}, t(`preset_${p}`)), h('span', {}, t(`preset_${p}_d`))));
  }
  paintWeights(); paintPresets();
  const fine = h('details', { class: 'fine' }, h('summary', {}, t('fine_tune')), weightsBox);
  const score = panel(t('tab_score'), t('rating_hint'), presetCards, fine);

  // 7. Messages and account
  const digest = panel(t('tab_digest'), t('digest_hint'),
    h('div', { class: 'two' },
      field(t('hour'), select(s.digest, 'hour', Array.from({ length: 18 }, (_, i) => [i + 5, `${String(i + 5).padStart(2, '0')}:00`]))),
      group(t('weekly_day'), segmented(s.digest, 'weekly_day', t('days').map((d, i) => [i + 1, d])))),
    h('h3', {}, t('s_account')),
    h('div', { class: 'buttons left' },
      h('button', { type: 'button', class: 'btn small', onclick: async () => { if (isDirty() && !window.confirm(t('leave_unsaved'))) return; await api('POST', '/v1/logout-all'); store.del('localStorage', TOKEN_KEY); me = null; render(); } }, t('logout_all')),
      h('button', { type: 'button', class: 'btn small danger', onclick: async () => {
        if (!window.confirm(t('delete_confirm'))) return;
        const res = await api('DELETE', '/v1/me', { confirm: 'DELETE' });
        if (res.ok) { store.del('localStorage', TOKEN_KEY); me = null; render(); }
      } }, t('delete'))));

  const panels = { from, where, budget, calendar, feeds, score, digest };
  const nav = h('nav', { class: 'tabs', 'aria-label': t('settings_nav') });
  const content = h('div', { class: 'tab-content' });
  const stepLine = h('p', { class: 'step-line' });
  const prev = h('button', { type: 'button', class: 'btn' }, `← ${t('back')}`);
  const next = h('button', { type: 'button', class: 'btn primary' });
  const show = (name, scroll) => {
    tab = name;
    store.set('sessionStorage', 'wew.tab', name);
    const i = TABS.indexOf(name);
    nav.querySelectorAll('button').forEach((b) => b.setAttribute('aria-current', b.dataset.tab === name ? 'step' : 'false'));
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== name;
    if (stoppedNote) stoppedNote.hidden = name === 'from';  // the first tab says it next to the button
    stepLine.textContent = fmt('step_of', { n: i + 1, m: TABS.length });
    prev.hidden = i === 0;
    // On the last step the save bar below does the saving; no second button.
    next.hidden = i === TABS.length - 1;
    if (!next.hidden) next.textContent = `${t('next')}: ${t(`tab_${TABS[i + 1]}`)} →`;
    centerTab();
    if (scroll) window.scrollTo({ top: 0 });
  };
  TABS.forEach((name, i) => nav.append(h('button', { type: 'button', 'data-tab': name, onclick: () => show(name, true) },
    h('span', { class: 'num' }, String(i + 1)), t(`tab_${name}`))));
  prev.addEventListener('click', () => show(TABS[Math.max(0, TABS.indexOf(tab) - 1)], true));
  next.addEventListener('click', () => show(TABS[Math.min(TABS.length - 1, TABS.indexOf(tab) + 1)], true));
  content.append(...Object.values(panels), h('div', { class: 'pager' }, prev, stepLine, next));
  const view = h('div', { class: 'wrap settings' }, status, h('div', { class: 'layout' }, nav, content), saveBar());
  show(tab, false);
  openTab = show;
  return view;
}

// Whether each tracked hotel was found for prices. The server looks a new
// hotel up in the background; the page asks again until it is done.
const hotelStatus = {};
let hotelTimer = null;
let hotelsRefresh = null;
const hotelPainters = [];
async function refreshHotels(tries = 0) {
  clearTimeout(hotelTimer);
  if (!draft || !draft.blocks.vacation.trips.some((trip) => trip.hotels.length)) return;
  const res = await api('GET', '/v1/hotels');
  if (!res.ok || !Array.isArray(res.data.hotels)) return;
  for (const st of res.data.hotels) hotelStatus[st.url] = st;
  for (const paint of hotelPainters) paint(true);
  if (res.data.hotels.some((st) => st.status === 'pending') && tries < 36) hotelTimer = setTimeout(() => refreshHotels(tries + 1), 5000);
}

// A short "share" link of the Booking.com app, which names no hotel: the user is told to open it first.
function isBookingShare(value) {
  try {
    const url = new URL(value.trim());
    return ['www.booking.com', 'booking.com', 'm.booking.com'].includes(url.hostname) && url.pathname.toLowerCase().startsWith('/share-');
  } catch { return false; }
}

// A Booking.com or TripAdvisor hotel page, without its query; the server checks it again.
function normalizeBooking(value) {
  try {
    const url = new URL(value.trim());
    if (url.protocol === 'https:' && /^(www\.|m\.)?tripadvisor\.[a-z]{2,3}(\.[a-z]{2})?$/.test(url.hostname)) {
      return /^\/Hotel_Review-g\d{1,9}-d\d{1,10}-Reviews-[A-Za-z0-9_.%-]{1,200}\.html$/.test(url.pathname) ? `https://www.tripadvisor.com${url.pathname}` : null;
    }
    if (url.protocol !== 'https:' || !['www.booking.com', 'booking.com', 'm.booking.com'].includes(url.hostname)) return null;
    const path = url.pathname.toLowerCase();
    if (!/^\/hotel\/[a-z]{2}\/[a-z0-9-]{1,120}(\.[a-z]{2}(-[a-z]{2})?)?\.html$/.test(path)) return null;
    return `https://www.booking.com${path.replace(/\.[a-z]{2}(-[a-z]{2})?\.html$/, '.html')}`;
  } catch { return null; }
}

function hotelLabel(url) {
  const ta = url.match(/-Reviews-([^-]+)-/);
  if (ta) return ta[1].replace(/_/g, ' ');
  const slug = url.split('/').pop().replace('.html', '');
  return slug.replace(/-/g, ' ');
}

// ---------- saving ----------

let bar = null;
function saveBar() {
  const status = h('span', { class: 'status', role: 'status' });
  const button = h('button', { class: 'btn primary', type: 'button', onclick: () => save() }, me && !me.configured ? t('finish') : t('save'));
  bar = { el: h('div', { class: 'savebar' }, h('div', { class: 'wrap' }, status, button)), status, button };
  paintBar();
  return bar.el;
}

function isDirty() { return draft && JSON.stringify(draft) !== saved; }
function markDirty() { notes.forEach((paint) => paint()); paintBar(); }
function paintBar(text) {
  if (!bar) return;
  const dirty = isDirty() || !me.configured;
  bar.el.classList.toggle('dirty', dirty);
  bar.status.textContent = text || (dirty ? t('unsaved') : t('saved'));
}

// Where a field the server refused stands on the page, from its path like
// settings.blocks.vacation.trips.0.end
const SECTION_TAB = { profile: 'from', geography: 'where', priorities: 'where', trip: 'where', budgets: 'budget', stay: 'budget',
  calendar: 'calendar', blocks: 'feeds', rating: 'score', digest: 'digest' };
const fieldTab = (path) => SECTION_TAB[path.split('.')[1]];
function fieldPlace(path) {
  const name = fieldTab(path);
  if (!name) return path;
  const n = path.match(/\.trips\.(\d+)/);
  const trip = n && draft.blocks.vacation.trips[Number(n[1])];
  return trip ? `${t(`tab_${name}`)}, ${trip.name || fmt('trip_n', { n: Number(n[1]) + 1 })}` : t(`tab_${name}`);
}

// Three versions of the settings into one: what was changed here since the
// last save wins, everything else is as saved elsewhere. Lists of names and
// addresses take the additions and removals of both, trips go by their id.
function merged(base, mine, theirs) {
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  if (same(mine, base)) return theirs;
  if (same(theirs, base) || same(mine, theirs)) return mine;
  const lists = [base, mine, theirs].every(Array.isArray);
  if (lists && [...base, ...mine, ...theirs].every((x) => typeof x === 'string')) {
    return [...theirs.filter((x) => mine.includes(x) || !base.includes(x)), ...mine.filter((x) => !base.includes(x) && !theirs.includes(x))];
  }
  if (lists && [...base, ...mine, ...theirs].every((x) => x && x.id)) {
    const by = (list, id) => list.find((x) => x.id === id);
    return [...mine.filter((x) => by(theirs, x.id) || !by(base, x.id)).map((x) => (by(base, x.id) && by(theirs, x.id) ? merged(by(base, x.id), x, by(theirs, x.id)) : x)),
      ...theirs.filter((x) => !by(base, x.id) && !by(mine, x.id))];
  }
  const objects = [base, mine, theirs].every((x) => x && typeof x === 'object' && !Array.isArray(x));
  if (!objects) return mine;
  const out = {};
  for (const key of new Set([...Object.keys(theirs), ...Object.keys(mine)])) {
    const value = merged(base[key], mine[key], theirs[key]);
    if (value !== undefined) out[key] = value;
  }
  return out;
}

async function save(again) {
  bar.button.disabled = true;
  paintBar(t('saving'));
  const res = await api('PUT', '/v1/settings', { version: me.version, lang, settings: draft });
  bar.button.disabled = false;
  if (res.ok) {
    const firstSave = !me.configured;
    me.version = res.data.version;
    me.configured = true;
    me.lang = lang;
    saved = JSON.stringify(draft);
    if (firstSave) render();  // the "check and save" note goes, the button that stops the search comes
    bar.button.textContent = t('save');
    paintBar();
    if (hotelsRefresh) hotelsRefresh();
    return;
  }
  if (res.status === 409 && !again) {
    // Saved elsewhere meanwhile, most often a hotel added by a button in the bot:
    // this page's changes go on top of that, and the save is tried once more.
    const fresh = await api('GET', '/v1/me');
    if (!fresh.ok) { paintBar(errorText(fresh)); return; }
    draft = merged(JSON.parse(saved), draft, fresh.data.settings);
    saved = JSON.stringify(fresh.data.settings);
    me = fresh.data;
    render();
    await save(true);
    return;
  }
  if (res.status === 409) { window.alert(t('err_conflict')); await loadMe(); return; }
  if (res.status === 422 && Array.isArray(res.data.fields)) {
    const bad = [...new Set(res.data.fields.map(fieldPlace))];
    const first = res.data.fields.map(fieldTab).find(Boolean);
    if (first && openTab) openTab(first, true);
    paintBar(fmt('err_fields', { f: bad.slice(0, 3).join(', ') }));
    return;
  }
  if (res.status === 401) {
    // The session ended: the edits wait in this tab and come back after signing in.
    store.set('sessionStorage', DRAFT_KEY, JSON.stringify(draft));
    me = null; render(); return;
  }
  paintBar(errorText(res));
}

window.addEventListener('beforeunload', (e) => { if (isDirty()) { e.preventDefault(); } });

// ---------- start ----------

async function start() {
  try {
    const res = await fetch('assets/geo.json', { cache: 'force-cache' });
    geo = await res.json();
  } catch {
    root.textContent = t('err_network');
    return;
  }
  if (document.body.dataset.page === 'privacy') { renderPrivacy(); return; }
  if (location.hash.includes('tgWebAppData') || store.get('localStorage', TOKEN_KEY)) waiting(); else render();
  await telegramSignIn();
  await loadMe();
}

// Opened from the bot's menu inside Telegram: the page gets init data signed
// with the bot token in the URL fragment, and the server turns it into a
// session, so no code is needed. No Telegram script is loaded for this.
async function telegramSignIn() {
  const data = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
  if (!data) return;
  history.replaceState(null, '', location.pathname + location.search);
  telegramEvent('web_app_ready');
  telegramEvent('web_app_expand');
  // A session kept from the last opening is used again: a new one each time
  // would push the user's browser sessions out of the ten the server keeps.
  if (store.get('localStorage', TOKEN_KEY) && (await api('GET', '/v1/me')).ok) return;
  const res = await api('POST', '/v1/auth/telegram', { init_data: data });
  if (res.ok && typeof res.data.token === 'string') store.set('localStorage', TOKEN_KEY, res.data.token);
}

function telegramEvent(name) {
  try {
    if (window.TelegramWebviewProxy) window.TelegramWebviewProxy.postEvent(name, '');
    else if (window.parent !== window) window.parent.postMessage(JSON.stringify({ eventType: name, eventData: '' }), 'https://web.telegram.org');
  } catch { /* not inside Telegram */ }
}

function renderPrivacy() {
  document.documentElement.lang = lang;
  document.title = `${t('privacy_title')} · WE Weekends`;
  root.replaceChildren(header(), h('main', { id: 'main' }, h('article', { class: 'wrap narrow doc' },
    h('p', {}, h('a', { href: `./?lang=${lang}` }, `← ${t('back')}`)),
    h('h1', {}, t('privacy_title')),
    t('privacy_body').map((p) => h('p', {}, p)),
    h('h2', {}, t('disclaimer_t')), h('p', {}, t('disclaimer')))), footer());
}

start();
