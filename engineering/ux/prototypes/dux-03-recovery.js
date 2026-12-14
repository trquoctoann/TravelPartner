function createDux03Recovery(D) {
  const { s, e, api, b, esc, input, select, check, note, form, page, go, save, guard, startPreview, commit, price, clone } = D;
  const queue = () => e().changeQueue?.length ? e().changeQueue : s().pending || s().conflict ? [{id:'local',title:e().lastPreview?.title || e().preview?.title || 'Changes from this device',scope:'This trip',status:s().conflict?'Needs review':'Waiting to sync',kind:s().conflict?'head':'independent'}] : [];
  function queueRows() {
    const rows = queue();
    return rows.length ? `<section class="stack"><h2>Changes on this device</h2>${rows.map(x => api.row('list-checks', esc(x.title), `${esc(x.scope)} · ${esc(x.kind === 'head' && !s().conflict ? 'Waiting for updated preview or confirmation' : x.status)}`, x.kind === 'head' ? 'go:conflict' : 'd:queued-change:' + x.id)).join('')}</section>` : '';
  }
  function pendingChange() {
    const x = queue().find(x => x.id === e().changeId);
    if (!x) return sync();
    return page(x.title, x.scope, `${note(x.status)}${note(x.reason || (x.kind === 'dependent' ? 'This change depends on the earlier day-plan change. It stays saved while that earlier item is reviewed and confirmed. It is not applied against an old plan.' : 'This change is saved locally and still needs server confirmation. An unrelated trip-plan conflict does not stop independent checklist work.'))}${x.scope === 'Checklist' ? b('Continue checklist', 'go:checklist') : ''}${b('Back to changes', 'go:sync', 'secondary')}`, 'sync', 'Offline & sync');
  }
  function sync() {
    const offline = api.preview.network === 'offline' || api.preview.network === 'unanchored';
    return page('Offline & sync.', 'Local saves and server confirmation are different.', `${note(s().conflict ? 'A trip change needs a new preview. Its draft is kept; unrelated checklist updates can continue.' : s().pending ? 'Changes are saved on this device and waiting for server acknowledgment.' : offline ? 'You are offline. Open saved trip information and keep valid changes on this device.' : 'All changes synced.')}${api.preview.network === 'unanchored' ? note('Offline time unverified since restart — will re-sync on reconnect. Today and offline updates remain usable.') : ''}${queueRows()}<div class="line-item"><span>Trip plan</span><strong>Available on this device</strong></div><div class="line-item"><span>Document files</span><strong>Checked separately per file</strong></div>${b('Check for updates', 'd:sync-check', 'secondary', offline)}${offline ? note('Reconnect before fetching a new preview or downloading a file. Saved local data is still available.') : ''}${b('Continue checklist', 'go:checklist', 'secondary')}`, 'more', 'More');
  }
  function conflict() {
    const p = e().lastPreview || e().preview;
    return page('Your draft is kept.', 'The trip changed before this operation could be accepted.', `${note('Review the latest trip and generate a new preview. The earlier preview cannot be forced through.', 'error')}<div class="line-item"><span>Kept draft</span><strong>${esc(p?.title || 'Trip plan changes')}</strong></div>${b('Review latest trip', 'd:refresh-preview', 'primary', ['offline', 'unanchored'].includes(api.preview.network))}${['offline', 'unanchored'].includes(api.preview.network) ? note('Reconnect to fetch the latest authoritative basis.') : ''}${b('Keep draft and return', 'go:plan', 'secondary')}${b('Discard this local draft', 'go:discard', 'plain')}`, 'sync', 'Offline & sync');
  }
  function discard() {
    return page('Discard this local draft?', 'This does not delete the trip, its bookings or other queued updates.', `${note('Only the draft named in the conflict is removed. The latest accepted trip is retained.')}${b('Discard this draft', 'd:discard-draft')}${b('Keep draft', 'go:conflict', 'secondary')}`, 'conflict', 'Kept draft');
  }
  function profile() {
    return page('Make it feel familiar.', 'Traveler · example account', `${api.row('sliders-horizontal', 'Preferences', 'English · device text size · trip currency is separate', 'go:preferences')}${api.row('shield-check', 'Entry profile', 'Optional nationality and residence; official requirements still need checking', 'go:entry-profile')}${api.row('smartphone', 'Signed-in devices', 'Manage this session and other devices', 'go:devices')}${api.row('log-out', 'Sign out', 'Review unsent local changes first', 'go:signout')}`, 'trips', 'Trips', true);
  }
  function preferences() {
    return page('Your preferences.', 'Each trip keeps its own currency and destination timezones.', form('preferences', `<p class="quiet small">Language · English</p>${select('Preferred currency for new trips', 'currency', [['JPY', 'JPY'], ['VND', 'VND'], ['USD', 'USD']], e().preferredCurrency || 'JPY')}${note('Text size follows your device. Destination-local times do not change when the device timezone changes.')}`), 'profile', 'Profile', true);
  }
  function entryProfile() {
    return page('Entry profile.', 'Optional details for checking travel requirements.', form('entry-profile', `${select('Nationality', 'nationality', [['', 'Not provided'], ['VN', 'Vietnam'], ['US', 'United States'], ['GB', 'United Kingdom']], e().nationality || '')}${input('Country of residence · optional', 'residence', e().residence || '')}${note('A route estimate or visa allowance does not establish entry eligibility. Check official sources for the destination, transit and re-entry conditions.')}`), 'profile', 'Profile', true);
  }
  function devices() {
    return page('Signed-in devices.', 'Removing a device ends its sessions on reconnect.', `${api.row('smartphone', 'This phone', 'Current example session', 'd:device:current')}${api.row('tablet', 'Example tablet', 'Another example session', 'd:device:other')}${note('A device that stays offline cannot receive a remote revocation until it reconnects.')}`, 'profile', 'Profile', true);
  }
  function deviceDetail() {
    return page(e().device === 'current' ? 'This phone.' : 'Example tablet.', 'Remove access deliberately.', `${note(e().device === 'current' ? 'Ending this session removes account access and downloaded data from this device.' : 'The next authenticated request from this device will be refused. Offline cached access ends when revocation is received.')}${b(e().device === 'current' ? 'End this session' : 'Remove this device', 'd:revoke-device')}${b('Keep signed in', 'go:devices', 'secondary')}`, 'devices', 'Devices', true);
  }
  function signout() {
    return page('Sign out of this device?', 'Online account data remains in your account.', `${s().pending ? note('You have unsent changes. Sync first if you want them kept on the server.', 'error') : ''}${note('Signing out removes this account’s local access and downloaded data. Unsent local changes cannot be restored here after removal.')}${b('Sign out and remove local data', 'd:signout')}${b('Stay signed in', 'go:profile', 'secondary')}${s().pending ? b('Review sync first', 'go:sync', 'plain') : ''}`, 'profile', 'Profile', true);
  }
  function money() {
    const base = s().plan?.complete ? BigInt(String(s().plan.total)) : null;
    const actual = e().expenses.reduce((n, x) => n + BigInt(x.tripMinor), 0n);
    const unplanned = e().expenses.filter(x => !x.booking).reduce((n, x) => n + BigInt(x.tripMinor), 0n);
    const extra = e().bookings.reduce((n, bk) => { const paid = e().expenses.filter(x => x.booking === bk.id).reduce((v, x) => v + BigInt(x.tripMinor), 0n); return n + (bk.cost !== null && paid > BigInt(bk.cost) ? paid - BigInt(bk.cost) : 0n); }, 0n);
    const forecast = base === null ? null : base + unplanned + extra;
    return page('Keep the whole picture.', 'Original budget, current forecast and recorded spending.', `<div class="line-item"><span>Original budget</span><strong>${s().baseline === null ? 'Not set' : price(String(s().baseline))}</strong></div><div class="line-item"><span>Current forecast</span><strong>${forecast === null ? 'Incomplete estimate' : price(String(forecast))}</strong></div><div class="line-item"><span>Actual recorded</span><strong>${e().expenses.length ? price(String(actual)) : 'No spending recorded'}</strong></div>${note('A linked payment replaces the corresponding commitment portion. It is not added twice. Original budget is never overwritten.')}${e().bookings.map(bk => `<div class="line-item"><span>${esc(bk.title)}</span><strong>${bk.cost === null ? 'Cost not entered' : price(bk.cost)}</strong></div>`).join('')}${e().release === 'R1.3' ? `${b('Record spending', 'go:expense')}${e().expenses.map(x => `<div class="line-item"><span>${esc(x.title)}${x.booking ? ' · Linked payment' : ' · Unplanned cost'}</span><strong>${price(x.tripMinor)}</strong></div>`).join('')}${b('Private documents', 'go:documents', 'secondary')}` : b('Review estimate basis', 'go:costs', 'secondary')}`, 'overview');
  }
  function expense() {
    return page('Record spending.', 'Use the actual amount and link it to an existing commitment where relevant.', form('expense', `${input('What was paid?', 'title', '', 'text', 'required')}${select('Currency', 'currency', [['JPY', 'JPY'], ['USD', 'USD'], ['VND', 'VND']], s().currency)}${input('Amount', 'amount', '', 'text', 'inputmode="decimal" required')}${input('Rate into trip currency if different · optional until preview', 'rate', '', 'text', 'inputmode="decimal"')}${select('Link to a booking estimate', 'booking', [['', 'Unplanned cost'], ...e().bookings.map(x => [x.id, x.title])], '')}${note('A missing exchange rate remains unknown. Use the rate shown on your receipt or statement.')}`, 'Preview spending'), 'money', 'Money');
  }
  function expenseReview() {
    const p = e().preview;
    if (p?.kind !== 'expense') return expense();
    return page('Review this payment.', 'The original budget stays unchanged.', `<div class="line-item"><span>Payment</span><strong>${esc(p.data.title)}</strong></div><div class="line-item"><span>In trip currency</span><strong>${price(p.tripMinor)}</strong></div><div class="line-item"><span>Forecast treatment</span><strong>${p.data.booking ? 'Replace linked commitment portion' : 'Add unplanned cost once'}</strong></div>${b(e().busy ? 'Saving…' : 'Save payment', 'd:apply-expense', 'primary', e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Keep editing', 'go:expense', 'secondary')}`, 'expense', 'Payment');
  }
  const doc = () => e().documents.find(x => x.id === e().documentId) || e().documents[0];
  function documents() {
    return page('Documents for this trip.', 'Private records; file availability is checked per device.', `${e().documents.length ? e().documents.map(x => api.row('file-text', esc(x.title), `${x.category} · ${x.size} · ${x.offline ? 'Available on this device' : 'Not saved on this device'}`, `d:document:${x.id}`)).join('') : note('No documents yet.')}${b('Add document', 'go:document-form')}`, 'more', 'More');
  }
  function document() {
    const x = doc();
    if (!x) return documents();
    const offline = ['offline', 'unanchored'].includes(api.preview.network);
    return page(x.title, `${x.category} · ${x.size}`, `${note('Private document. File type accepted; not malware-scanned.')}${note(x.offline ? 'Available on this device. Protected by the current native account and device security.' : 'Metadata is saved. The file itself is not available offline.')}${b(x.offline ? 'Open saved file' : 'Save file on this device', x.offline ? 'd:open-document' : 'd:save-document', 'primary', !x.offline && offline)}${!x.offline && offline ? note('Reconnect to obtain this file. Trip metadata being available does not mean its documents are downloaded.') : ''}${x.offline ? b('Remove file from this device', 'd:remove-document', 'secondary') : ''}${x.booking ? b('Related booking', `d:booking:${x.booking}`, 'secondary') : ''}`, 'documents', 'Documents');
  }
  function documentView() { const x = doc(); if (!x?.offline) return document(); return page(x.title, 'Saved file · Private', '<section class="file-preview stack"><h2>Example ticket</h2><p>Synthetic document preview</p><p class="quiet small">Museum admission · 9 Apr 2027 · 13:30</p></section>' + note('File type accepted; not malware-scanned.'), 'document', 'Document details'); }
  function documentForm() {
    return page('Add a private document.', 'Only supplied sample-file metadata is used here.', form('document', `${input('Document title', 'title', '', 'text', 'required')}${select('Category', 'category', [['TICKET', 'Ticket'], ['VISA', 'Visa'], ['PASSPORT', 'Passport'], ['INSURANCE', 'Insurance'], ['OTHER', 'Other']], 'TICKET')}${select('File', 'file', [['sample', 'Example PDF · 120 KB'], ['oversized', 'Example PDF · 12 MB'], ['unsupported', 'Unsupported executable example']], 'sample')}${note('Files must be at most 10 MB and pass the supported file-type checks. Acceptance is not a malware-safety certificate.')}`, 'Save document record'), 'documents', 'Documents');
  }
  function reminders() {
    return page('Reminders.', 'Keep useful prompts tied to the actual trip and task.', `${note(e().reminderPermission === 'granted' ? 'Device permission is available in this example. Delivery still depends on the native scheduler.' : 'Notification permission is not granted. Saved tasks remain usable without notifications.')}${e().reminderPermission !== 'granted' ? b('Review device permission', 'd:reminder-permission', 'secondary') : ''}${e().reminders.map(x => `<div class="line-item"><span>${esc(x.title)}</span><strong>${x.stopped ? 'Stopped' : e().reminderPermission === 'granted' ? 'Requested' : 'Saved · permission needed'}</strong></div>`).join('')}${b('Add reminder', 'go:reminder-form')}`, 'more', 'More');
  }
  function reminderForm() {
    return page('A useful prompt.', 'Local time, timezone and the linked task stay visible.', form('reminder', `${input('Reminder', 'title', '', 'text', 'required')}${input('Local date', 'date', '2027-04-09', 'date', 'required')}${input('Local time', 'time', '09:00', 'time', 'required')}${input('Timezone', 'zone', 'Asia/Tokyo', 'text', 'readonly')}${select('Linked task', 'task', [['', 'No task'], ...e().tasks.map(t => [t.id, t.title])], '')}${note('Completing the task or cancelling/archiving the trip stops the relevant future reminder requests.')}`), 'reminders', 'Reminders');
  }
  function change(a) {
    if (a.startsWith('d:queued-change:')) { e().changeId = a.slice('d:queued-change:'.length); go('pending-change'); return true; }
    if (a === 'd:sync-check') { if (['offline', 'unanchored'].includes(api.preview.network)) return true; s().toast = 'Changes are still waiting to sync. Your saved work is kept on this device.'; return true; }
    if (a === 'd:refresh-preview') { if (['offline', 'unanchored'].includes(api.preview.network)) { e().error = 'Reconnect before requesting a fresh preview.'; return true; } const old = e().lastPreview || e().preview; s().conflict = false; api.preview.network = 'normal'; if (old) { e().preview = { ...clone(old), basis: e().revision }; e().choices = {}; go({ reschedule: 'reschedule-preview', ripple: 'ripple-preview', disruption: 'disruption-preview', switch: 'switch-preview', dates: 'date-preview', expense: 'expense-review', 'booked-switch': 'booked-preview' }[old.kind] || 'detail-preview'); } else go('plan'); s().toast = 'Your draft is ready to review again. Confirm the updated preview before applying.'; return true; }
    if (a === 'd:discard-draft') { if (e().changeQueue?.length) e().changeQueue = e().changeQueue.filter(x => x.kind !== 'head').map(x => x.kind === 'dependent' ? {...x, status:'Needs review · Earlier draft discarded', reason:'The earlier draft was discarded. This dependent change is still kept and must be checked against the latest plan before it can continue.'} : x); e().preview = null; e().lastPreview = null; e().choices = {}; s().conflict = false; api.preview.network = 'normal'; save('Only this local draft was discarded. Accepted records and other queued changes remain.', 'draft'); go('plan'); return true; }
    if (a.startsWith('d:device:')) { e().device = a.slice(9); go('device-detail'); return true; }
    if (a === 'd:revoke-device' || a === 'd:signout') { if (a === 'd:signout' || e().device === 'current') { api.scenario('exploring'); D.ensure(); s().forms = {}; s().activities = []; s().customPlaces = []; s().wishlist = {}; e().signedOut = true; api.preview.network = 'revoked'; } else { s().toast = 'Example tablet access removed. An offline device receives revocation on reconnect.'; go('devices'); } return true; }
    if (a.startsWith('d:document:')) { e().documentId = a.slice(11); go('document'); return true; }
    if (a === 'd:save-document') { if (['offline', 'unanchored'].includes(api.preview.network)) { e().error = 'Reconnect to save the file on this device.'; return true; } doc().offline = true; s().toast = 'File saved on this device.'; return true; }
    if (a === 'd:remove-document') { doc().offline = false; s().toast = 'Device copy removed. The private document record is retained.'; return true; }
    if (a === 'd:open-document') { if (doc()?.offline) go('document-view'); else e().error = 'Save this file on the device before opening offline.'; return true; }
    if (a === 'd:reminder-permission') { e().reminderPermission = 'granted'; s().toast = 'Permission is available. Reminder delivery still depends on your device.'; return true; }
    if (a === 'd:apply-expense') { if (!guard() || e().preview?.kind !== 'expense') return true; commit(() => { const p = e().preview; e().expenses.push({ id: `expense-${e().expenses.length + 1}`, title: p.data.title, booking: p.data.booking || '', tripMinor: p.tripMinor }); save('Payment saved on this device; linked commitment counted once.'); go('money'); }); return true; }
    return false;
  }
  function submit(id, v) {
    if (id === 'preferences') { e().preferredCurrency = v.currency; save('Preferences saved for new trips. Existing trip currencies are unchanged.', 'profile'); go('profile'); return true; }
    if (id === 'entry-profile') { e().nationality = v.nationality; e().residence = v.residence; save('Optional entry profile saved.', 'profile'); go('profile'); return true; }
    if (id === 'document') { if (!guard('documents')) return true; if (!v.title?.trim() || v.file !== 'sample') { e().error = v.file === 'oversized' ? 'This example exceeds the 10 MB file limit. Choose a smaller supported file; your metadata is kept.' : 'Choose a supported file and enter a title. Your metadata is kept.'; return true; } const x = { id: `doc-${e().documents.length + 1}`, title: v.title.trim(), category: v.category, size: '120 KB', offline: false, scan: 'ACCEPTED_UNSCANNED', booking: '' }; e().documents.push(x); e().documentId = x.id; save('Private document metadata saved. File download is a separate action.', 'documents'); go('document'); return true; }
    if (id === 'reminder') { if (!guard('checklist') || !v.title?.trim()) { e().error ||= 'Enter a reminder title.'; return true; } e().reminders.push({ id: `reminder-${e().reminders.length + 1}`, ...v, stopped: ['cancelled', 'archived'].includes(s().phase) }); save('Reminder request saved; delivery is not confirmed.', 'checklist'); go('reminders'); return true; }
    if (id === 'expense') {
      if (!guard('money')) return true;
      const places = v.currency === 'USD' ? 2 : 0;
      const re = places ? /^(0|[1-9]\d*)(?:\.(\d{1,2}))?$/ : /^(0|[1-9]\d*)$/;
      const m = re.exec(v.amount || '');
      if (!m || !v.title?.trim()) { e().error = 'Enter a title and an exact non-negative amount with the currency’s allowed decimal places.'; return true; }
      const minor = BigInt(m[1]) * (places ? 100n : 1n) + BigInt((m[2] || '').padEnd(places, '0') || '0');
      let tripMinor = minor;
      if (v.currency !== s().currency) { const rate = /^(0|[1-9]\d*)(?:\.(\d{1,6}))?$/.exec(v.rate || ''); if (!rate || Number(v.rate) <= 0) { e().error = 'Enter a supplied exchange rate before converting. Unknown conversion is not zero.'; return true; } const scale = 10n ** BigInt((rate[2] || '').length); const num = BigInt(rate[1]) * scale + BigInt(rate[2] || '0'); const divisor = scale * (places ? 100n : 1n), targetScale = s().currency === 'USD' ? 100n : 1n; tripMinor = (minor * num * targetScale + divisor / 2n) / divisor; }
      startPreview('expense', v, 'Review payment.', [], { screen: 'expense-review', tripMinor: String(tripMinor) }); return true;
    }
    return false;
  }
  return { renderers: { sync, conflict, discard, 'pending-change': pendingChange, profile, preferences, 'entry-profile': entryProfile, devices, 'device-detail': deviceDetail, signout, money, expense, 'expense-review': expenseReview, documents, document, 'document-view': documentView, 'document-form': documentForm, reminders, 'reminder-form': reminderForm }, change, submit };
}
