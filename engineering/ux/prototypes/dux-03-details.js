/* Synthetic detailed-design model; never imported by the production application. */
function createDux03Details(api) {
  const clone = value => JSON.parse(JSON.stringify(value));
  const s = () => api.state();
  const e = () => s().detail;
  const ensure = () => {
    if (!s().detail) s().detail = {
      task: 'basics', revision: 1, busy: false, saves: 0, error: '', selected: 'walk',
      bookingId: 'museum', taskId: 'ticket', documentId: 'ticket', returnScreen: 'overview',
      release: 'R1.2', clock: 'verified', early: false, archivePrevious: null,
      bookings: [], tasks: [], documents: [],
      expenses: [], reminders: [], preview: null, lastPreview: null, choices: {}, busyToken: 0,
      changeQueue: [], changeId: '',
      lifecycleAction: '', signedOut: false, dirtyForm: '', leaveTarget: '', history: []
    };
    return e();
  };
  const seed = () => {
    Object.assign(e(), { bookings: [
        { id: 'museum', title: 'Museum admission', type: 'ACTIVITY', date: '2027-04-09', time: '13:30', end: '15:30', hard: true, status: 'ACTIVE', cost: '4000', target: 'museum' },
        { id: 'train', title: 'Example inter-city train', type: 'TRANSIT', date: '2027-04-09', time: '12:00', end: '13:20', hard: true, status: 'ACTIVE', cost: '12000', target: 'example-connection' },
        { id: 'hotel', title: 'Tokyo stay', type: 'LODGING', date: '2027-04-09', time: '15:00', end: '11:00', hard: true, status: 'ACTIVE', cost: '60000', target: 'tokyo-a' }
      ],
      tasks: [
        { id: 'ticket', title: 'Keep the museum ticket available', status: 'TODO', due: '2027-04-09', note: '', reminder: false },
        { id: 'entry', title: 'Check official entry requirements', status: 'TODO', due: '', note: 'Eligibility is not inferred from an estimated visa cost.', reminder: false }
      ],
      documents: [{ id: 'ticket', title: 'Example museum ticket', category: 'TICKET', size: '120 KB', offline: false, scan: 'ACCEPTED_UNSCANNED', booking: 'museum' }],
    });
  };
  const b = (label, action, kind = 'primary', disabled = false, attrs = '') => api.btn(label, action, kind, `${disabled ? 'disabled' : ''} ${attrs}`);
  const esc = api.esc;
  const input = (label, name, value = '', type = 'text', extra = '') => `<label class="field">${label}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
  const select = (label, name, options, value, attrs = '') => `<label class="field">${label}<select name="${name}" ${attrs}>${options.map(([id, title]) => `<option value="${esc(id)}" ${id === value ? 'selected' : ''}>${esc(title)}</option>`).join('')}</select></label>`;
  const check = (name, label, checked = false, attrs = '') => `<label class="choice"><input type="checkbox" name="${name}" ${checked ? 'checked' : ''} ${attrs}><span>${label}</span></label>`;
  const note = (text, severity = '') => `<p class="note ${severity}" ${severity === 'error' ? 'role="alert"' : ''}>${text}</p>`;
  const error = () => e().error ? `<p class="note error" id="tp-dux03-form-error" role="alert">${esc(e().error)}</p>` : '';
  const form = (id, body, label = 'Save changes') => `<form data-form="d-${id}" class="stack">${body}<button type="submit" class="primary cursor-interaction" ${e().busy ? 'disabled aria-busy="true"' : ''}>${e().busy ? 'Saving…' : label}</button></form>`;
  const page = (title, sub, body, back = 'overview', label = 'Trip overview', global = false) => api.page(esc(title), esc(sub), error() + body, back, label, global);
  const go = screen => { e().error = ''; s().screen = screen; };
  const save = (message, scope = 'trip') => {
    if (scope === 'trip') e().revision += 1;
    e().saves += 1;
    e().dirtyForm = '';
    api.markSaved(message || 'Saved on this device.');
  };
  const editable = () => ['planning', 'active'].includes(s().phase) && !['locked', 'revoked'].includes(api.preview.network);
  const guard = (scope = 'trip') => {
    if (!editable() && !(s().phase === 'exploring' && ['dates', 'route'].includes(scope))) { e().error = 'This trip is read-only. Your draft is kept.'; return false; }
    if (s().conflict && ['trip', 'dates', 'route'].includes(scope)) { go('conflict'); return false; }
    return true;
  };
  const startPreview = (kind, data, title, rows, options = {}) => {
    e().preview = { kind, data: clone(data), title, rows, basis: e().revision, ...options };
    e().choices = {};
    delete s().forms['d-' + kind + '-resolution'];
    e().error = '';
    go(options.screen || 'detail-preview');
  };
  const validatePreview = () => {
    const p = e().preview;
    if (!p) { e().error = 'Open a new preview before applying.'; return false; }
    if (p.basis !== e().revision || s().conflict) { e().lastPreview = clone(p); s().conflict = true; go('conflict'); return false; }
    return true;
  };
  const commit = (mutate, scope = 'trip') => {
    if (e().busy || !validatePreview()) return;
    e().busy = true;
    const owner = e();
    const token = ++e().busyToken;
    setTimeout(() => {
      ensure();
      if (e() !== owner || !e().busy || token !== e().busyToken) return;
      e().busy = false;
      if (!guard(scope) || !validatePreview()) { api.refresh(); return; }
      mutate();
      e().preview = null;
      api.refresh(); api.persist();
    }, 350);
  };
  const price = raw => {
    const n = BigInt(String(raw)), negative = n < 0n, a = negative ? -n : n;
    const currency = s().currency, scale = currency === 'USD' ? 100n : 1n;
    return `${negative ? '−' : ''}${currency === 'JPY' ? '¥' : currency === 'USD' ? '$' : ''}${(a / scale).toLocaleString('en-US')}${scale === 100n ? '.' + String(a % 100n).padStart(2, '0') : ''}${currency === 'VND' ? ' VND' : ''}`;
  };
  const minute = time => { const [h, m] = String(time).split(':').map(Number); return h * 60 + m; };
  const time = n => `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`;
  const D = { s, e, ensure, api, b, esc, input, select, check, note, error, form, page, go, save, guard, editable, startPreview, validatePreview, commit, clone, price, minute, time };
  ensure();
  const features = [createDux03Preparation(D), createDux03Execution(D), createDux03Recovery(D)];
  const renderers = Object.assign({}, ...features.map(f => f.renderers));
  const tasks = [
    ['basics', 'Trips & overview'], ['routes', 'Compare & edit ideas'], ['places', 'Save & schedule places'],
    ['dates', 'Dates & protected records'], ['today', 'Today & delay'], ['transport', 'Travel & booking impact'],
    ['bookings', 'Bookings & accommodation'], ['checklist', 'Checklist & trip settings'],
    ['recovery', 'Offline & recovery'], ['lifecycle', 'Complete & archive'],
    ['account', 'Account & devices'], ['later', 'Money & documents · R1.3']
  ];
  function loadTask(task) {
    if (!tasks.some(t => t[0] === task)) task = 'basics';
    api.resetFixtures();
    api.scenario(task === 'routes' ? 'exploring' : 'planning');
    ensure();
    if (task !== 'basics' && task !== 'routes') seed();
    e().task = task;
    api.preview.network = 'normal';
    e().error = '';
    if (task === 'basics') { s().date = ''; s().hotel = false; s().screen = 'overview'; }
    if (task === 'routes') s().screen = 'ideas';
    if (task === 'places') s().screen = 'places';
    if (task === 'dates') { s().screen = 'dates'; s().date = ''; }
    if (['today', 'transport', 'lifecycle', 'recovery'].includes(task)) {
      s().phase = 'active';
      s().activities = [
        { id: 'cafe', name: 'Morning coffee', kind: 'rest', city: 'Tokyo', legId: 'tokyo-a', day: 1, time: '10:00', duration: 60, fixed: false, execution: 'PLANNED' },
        { id: 'walk', name: 'Riverside walk', kind: 'place', placeId: 'ueno', city: 'Tokyo', legId: 'tokyo-a', day: 1, time: '11:30', duration: 90, fixed: false, execution: 'PLANNED' },
        { id: 'museum', name: 'Museum admission', kind: 'tour', city: 'Tokyo', legId: 'tokyo-a', day: 1, time: '13:30', duration: 120, fixed: true, execution: 'PLANNED', booking: 'museum' }
      ];
      e().bookings[0].target = 'museum';
      s().screen = task === 'transport' ? 'switch' : task === 'lifecycle' ? 'lifecycle' : task === 'recovery' ? 'sync' : 'today';
      if (task === 'recovery') {
        s().pending = true; s().conflict = true;
        e().changeQueue = [
          {id:'delay',title:'Day plan: one-hour delay',scope:'Trip plan',status:'Needs review',kind:'head'},
          {id:'travel',title:'Travel choice update',scope:'Trip plan',status:'Waiting for the earlier day-plan change',kind:'dependent'},
          {id:'task',title:'Keep the museum ticket ready',scope:'Checklist',status:'Saved on this device · Waiting to sync',kind:'independent'}
        ];
      }
    }
    if (task === 'bookings') s().screen = 'bookings';
    if (task === 'checklist') s().screen = 'checklist';
    if (task === 'account') s().screen = 'profile';
    if (task === 'later') { e().release = 'R1.3'; s().screen = 'money'; }
    e().returnScreen = s().screen;
    syncControls();
  }
  function syncControls() {
    const task = api.root.querySelector('[data-dux3-task]');
    if (task) task.value = e().task;
    const network = api.root.querySelector('[data-dux3-state]');
    if (network) network.value = api.preview.network;
    const caption = api.root.querySelector('[data-dux3-caption]');
    if (caption) caption.textContent = `Monochrome Journeys · DUX-03 · ${e().release} design sample · synthetic data and local simulation`;
  }
  function change(action) {
    ensure();
    if (e().busy) return true;
    if (['locked', 'revoked'].includes(api.preview.network) && action !== 'd:unlock') return true;
    if (['ripple', 'ripple-preview'].includes(s().screen) && !s().conflict && (action.startsWith('nav:') || (action.startsWith('go:') && !['ripple', 'ripple-preview'].includes(action.slice(3))))) {
      features.forEach(f => f.leaveRipple?.());
      s().toast = 'Changes cancelled. Your saved schedule is unchanged.';
    }
    if (action.startsWith('d:')) {
      e().error = '';
      for (const f of features) if (f.change(action)) return true;
      if (action === 'd:cancel') { e().preview = null; e().dirtyForm = ''; go(e().returnScreen || 'overview'); return true; }
      if (action === 'd:unlock') { api.preview.network = 'normal'; e().signedOut = false; go('trips'); return true; }
      throw new Error(`Unmapped design action: ${action}`);
    }
    if (action === 'go:module' || action.startsWith('module:')) return false;
    return false;
  }
  function submit(id, values) {
    if (!id.startsWith('d-')) return false;
    ensure(); e().error = '';
    s().forms[id] = clone(values);
    if (e().busy) return true;
    for (const f of features) if (f.submit(id.slice(2), values)) return true;
    throw new Error(`Unmapped design form: ${id}`);
  }
  function changeControl(el) {
    if (el.matches('[data-dux3-task]')) { loadTask(el.value); return true; }
    if (el.matches('[data-dux3-state]')) {
      const next = el.value;
      if (!['normal', 'offline', 'conflict', 'locked', 'revoked', 'unanchored'].includes(next)) return true;
      if (next === 'revoked') { api.scenario('exploring'); ensure(); e().signedOut = true; s().forms = {}; s().customPlaces = []; s().wishlist = {}; s().activities = []; }
      api.preview.network = next;
      if (next === 'conflict') { s().conflict = true; e().revision += 1; e().lastPreview = e().preview ? clone(e().preview) : null; }
      syncControls(); return true;
    }
    for (const f of features) if (f.control?.(el)) return true;
    return false;
  }
  return {
    renderers, change, submit, changeControl, loadTask, tasks, ensure, syncControls,
    afterCore(before) { ensure(); if (before !== JSON.stringify([s().plan, s().activities, s().date])) e().revision += 1; },
    fingerprint: () => JSON.stringify([s().plan, s().activities, s().date]),
    navFor(screen) {
      if (['today', 'execution-item', 'reschedule', 'reschedule-preview', 'ripple', 'ripple-preview', 'disruption', 'disruption-preview', 'switch', 'switch-preview', 'booked-switch', 'booked-preview', 'dates', 'date-preview', 'dst-choice', 'boundary-transit', 'structure-detail', 'route-builder'].includes(screen)) return 'plan';
      if (['bookings', 'booking-form', 'booking-detail', 'booking-impact', 'checklist', 'task-form', 'trip-settings', 'boundaries', 'lifecycle', 'archive-review', 'documents', 'document', 'document-view', 'document-form', 'reminders', 'reminder-form', 'detail-preview', 'leave-edit', 'pending-change'].includes(screen)) return 'more';
      if (['devices', 'device-detail', 'signout', 'preferences', 'entry-profile'].includes(screen)) return 'profile';
      if (['expense', 'expense-review'].includes(screen)) return 'money';
      return null;
    },
    gate() { return `<main>${api.icon('lock-keyhole')}<h1>${api.preview.network === 'revoked' ? 'Session ended.' : 'Sign in again.'}</h1><p>${api.preview.network === 'revoked' ? 'Account access was removed from this device. Downloaded data and unsent changes cannot be recovered here.' : 'Your trip is hidden until you verify this session.'}</p>${b('Sign in again', 'd:unlock')}</main>`; }
  };
}
