// Every page works as plain HTML. This adds search, filters, and the bill and state pickers.
const base = document.querySelector('.logo').getAttribute('href');
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const day = (iso) => {
  if (!iso) return '';
  const [y, m, d] = iso.split('-').map(Number);
  return `${MONTHS[m - 1]} ${d}, ${y}`;
};
const count = (n) => n.toLocaleString('en-US');

const loaded = {};
function load(kind) {
  loaded[kind] ??= fetch(`${base}data/${kind}.json`).then((r) => {
    if (!r.ok) throw new Error(`${kind} index: ${r.status}`);
    return r.json();
  }).then((rows) => rows.map((row) => ({ row, title: row[1].toLowerCase(), all: `${row[1]} ${row[2]} ${row[5]}`.toLowerCase() })))
    .catch((error) => { delete loaded[kind]; throw error; });
  return loaded[kind];
}

/** "H.R. 7866", "hr7866" and "HR 7866" all mean the same bill. */
const billNumber = (text) => /^\s*(h|s)\W*(r|j\W*res|con\W*res|res)?\W*(\d+)\s*$/i.exec(text)?.slice(1).filter(Boolean).join('').replace(/\W/g, '').toLowerCase();

function match(rows, text) {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  const number = billNumber(text);
  if (number) {
    const exact = rows.filter((r) => r.row[5].split(' ')[0] === number);
    if (exact.length) return exact;
  }
  const found = rows.filter((r) => words.every((w) => r.all.includes(w)));
  // Titles first. The rows are already in date order within each part.
  return [...found.filter((r) => words.every((w) => r.title.includes(w))), ...found.filter((r) => !words.every((w) => r.title.includes(w)))];
}

/** The witness that made a hearing match, so the reader sees why it is listed. */
function because(row, text) {
  if (!row[0].startsWith('hearings/')) return '';
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.every((w) => `${row[1]} ${row[2]}`.toLowerCase().includes(w))) return '';
  return row[5].split(' | ').find((name) => words.some((w) => name.toLowerCase().includes(w))) ?? '';
}

for (const form of document.querySelectorAll('[data-search]')) {
  const input = form.querySelector('input');
  const hits = form.parentElement.querySelector('[data-hits]');
  const limit = form.dataset.search === 'all' ? 40 : 6;
  let turn = 0;
  const run = async () => {
    const text = input.value.trim();
    const mine = ++turn;
    if (text.length < 2) { hits.replaceChildren(); return; }
    try {
      const [bills, hearings] = await Promise.all([load('bills'), load('hearings')]);
      if (mine !== turn) return;
      const [b, h] = [match(bills, text), match(hearings, text)];
      const half = Math.ceil(limit / 2);
      const shownB = b.slice(0, Math.max(half, limit - h.length));
      const shown = [...shownB, ...h.slice(0, limit - shownB.length)];
      const list = el('ul', { className: 'hits', ariaLabel: 'Results' }, ...shown.map(({ row }) => {
        const who = because(row, text);
        return el('li', {}, el('a', { href: base + row[0] }, row[1], el('span', {}, [day(row[3]), who || row[2]].filter(Boolean).join('. '))));
      }));
      const total = b.length + h.length;
      const note = el('p', { className: 's after' }, total ? `Found ${count(b.length)} ${b.length === 1 ? 'bill' : 'bills'} and ${count(h.length)} ${h.length === 1 ? 'hearing' : 'hearings'}.` : 'Nothing matches. Try fewer words, or a bill number such as H.R. 1.');
      if (total > shown.length) note.append(' ', el('a', { href: `${base}bills/?q=${encodeURIComponent(text)}` }, 'All matching bills'), ' ', el('a', { href: `${base}hearings/?q=${encodeURIComponent(text)}` }, 'All matching hearings'));
      hits.replaceChildren(...(total ? [list, note] : [note]));
      hits.setAttribute('role', 'status');
    } catch {
      if (mine === turn) hits.replaceChildren(el('p', { className: 's after' }, 'Search could not load. Check your connection and try again.'));
    }
  };
  input.addEventListener('focus', () => { load('bills').catch(() => {}); load('hearings').catch(() => {}); }, { once: true });
  input.addEventListener('input', run);
  if (form.dataset.search === 'all') {
    input.value = new URLSearchParams(location.search).get('q') ?? '';
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      history.replaceState(null, '', `?q=${encodeURIComponent(input.value.trim())}`);
      run();
    });
    run();
  }
}

for (const form of document.querySelectorAll('[data-list]')) {
  const [input, select] = [form.querySelector('input'), form.querySelector('select')];
  const [note, list, next] = ['[data-count]', '[data-rows]', '[data-next]'].map((s) => document.querySelector(s));
  const params = new URLSearchParams(location.search);
  input.value = params.get('q') ?? '';
  if ([...select.options].some((o) => o.value === params.get('group'))) select.value = params.get('group');
  let [found, shown] = [[], 0];
  const more = () => {
    list.append(...found.slice(shown, shown + 50).map(({ row }) => el('li', {}, el('span', { className: 's' }, day(row[3])), el('a', { href: base + row[0] }, row[1]), el('span', { className: 's' }, because(row, input.value) || row[2]))));
    shown = Math.min(shown + 50, found.length);
    next.hidden = shown >= found.length;
    note.textContent = found.length ? `${count(found.length)} found. ${count(shown)} shown.` : 'Nothing matches. Try fewer words or another choice.';
  };
  let turn = 0;
  const run = async () => {
    const mine = ++turn;
    try {
      const rows = await load(form.dataset.list);
      if (mine !== turn) return;
      found = match(select.value ? rows.filter((r) => r.row[4] === select.value) : rows, input.value.trim());
      shown = 0;
      list.replaceChildren();
      more();
      const now = new URLSearchParams([['q', input.value.trim()], ['group', select.value]].filter(([, v]) => v));
      history.replaceState(null, '', now.size ? `?${now}` : location.pathname);
    } catch {
      if (mine === turn) note.textContent = 'The full list could not load. The newest records are shown.';
    }
  };
  form.addEventListener('submit', (event) => event.preventDefault());
  input.addEventListener('input', run);
  select.addEventListener('change', run);
  next.addEventListener('click', more);
  run();
}

for (const picker of document.querySelectorAll('[data-picker]')) {
  const buttons = [...picker.querySelectorAll('[data-pick]')];
  picker.addEventListener('click', (event) => {
    const button = event.target.closest('[data-pick]');
    if (!button) return;
    for (const b of buttons) b.setAttribute('aria-pressed', String(b === button));
    for (const panel of picker.querySelectorAll('[data-panel]')) panel.hidden = panel.dataset.panel !== button.dataset.pick;
    // On a phone the panel sits below the list, out of sight.
    if (matchMedia('(max-width: 820px)').matches) picker.querySelector('.pb').scrollIntoView({ block: 'start' });
  });
}

for (const group of document.querySelectorAll('[data-filter]')) {
  const table = document.getElementById(group.dataset.filter);
  const more = document.querySelector(`[data-more="${table.id}"]`);
  const rows = [...table.tBodies[0].rows];
  const buttons = [...group.querySelectorAll('button')];
  const size = Number(table.dataset.page ?? 8);
  const matching = (kind) => rows.filter((r) => kind === 'All' || r.dataset.kind.split(' ').includes(kind));
  let [kind, limit] = ['All', size];
  const draw = () => {
    const found = matching(kind);
    const visible = new Set(found.slice(0, limit));
    for (const row of rows) row.hidden = !visible.has(row);
    for (const b of buttons) b.setAttribute('aria-pressed', String(b.dataset.show === kind));
    more.hidden = found.length <= limit;
    if (!table.dataset.page) more.textContent = `Show all ${count(found.length)} votes`;
  };
  for (const b of buttons) b.append(` ${count(matching(b.dataset.show).length)}`);
  group.addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (button) { kind = button.dataset.show; limit = size; draw(); }
  });
  more.addEventListener('click', () => { limit = table.dataset.page ? limit + size : Infinity; draw(); });
  draw();
}

const select = document.querySelector('[data-state]');
if (select) {
  const { votes, states } = JSON.parse(document.getElementById('senators').textContent);
  const box = document.querySelector('[data-senators]');
  const mark = { Yea: ['sq y', 'Yes'], Nay: ['sq', 'No'] };
  const draw = () => {
    const pair = states[select.value] ?? [];
    if (!pair.length) { box.replaceChildren(el('p', { className: 's' }, 'No votes are on record for this state’s senators.')); return; }
    box.replaceChildren(el('table', {},
      el('thead', {}, el('tr', {}, el('th', {}, 'Vote'), ...pair.map((p) => el('th', {}, p.name)))),
      el('tbody', {}, ...votes.map((v, i) => el('tr', {}, el('td', {}, v.url ? el('a', { className: 't', href: v.url }, v.title) : v.title), ...pair.map((p) => {
        const [className, text] = mark[p.votes[i]] ?? ['sq a', p.votes[i] ? 'Did not vote' : 'Not in office'];
        return el('td', {}, el('span', { className: 'nw' }, el('i', { className }), text));
      }))))));
  };
  select.addEventListener('change', draw);
  draw();
}
