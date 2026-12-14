function createDux03Preparation(D) {
  const { s, e, api, b, esc, input, select, check, note, form, page, go, save, guard, startPreview, commit, price, clone } = D;
  const phaseLabel = () => ({ exploring: 'Exploring', planning: 'Planning', active: 'Active', completed: 'Completed', cancelled: 'Cancelled', archived: 'Archived' }[s().phase]);
  const booking = () => e().bookings.find(x => x.id === e().bookingId) || e().bookings[0];
  const bookingRow = x => api.row('ticket', esc(x.title), `${x.date} · ${x.time} · ${x.hard ? 'Fixed booking' : 'Flexible record'}${x.status === 'NEEDS_REVIEW' ? ' · Needs review' : ''}`, `d:booking:${x.id}`);
  const reviewRows = p => p.rows.map(r => `<div class="line-item"><span>${esc(r[0])}</span><strong>${esc(r[1])}</strong></div>`).join('');
  function overview() {
    if (['exploring', 'planning'].includes(s().phase)) return api.baseline.overview();
    const archived = s().phase === 'archived';
    const primary = s().phase === 'active' ? b('Open Today', 'go:today') : archived ? b('Restore trip', 'd:lifecycle:restore') : b('Review trip summary', 'go:money');
    return page(s().name, `${phaseLabel()} · ${s().days} days · ${s().people} traveler${s().people > 1 ? 's' : ''}`, `<div class="overview-photo photo" role="img" aria-label="Illustrative Japan landscape"></div><div class="facts"><div><span class="quiet small">Dates</span><strong>${api.dateFor(1)} – ${api.dateFor(s().days)}</strong></div><div><span class="quiet small">Chosen route</span><strong>${s().plan ? esc(s().plan.name) : 'No chosen route'}</strong>${s().plan ? `<span class="quiet small">${esc(api.routeText())}</span>` : ''}</div><div><span class="quiet small">Currency</span><strong>${esc(s().currency)}</strong></div><div><span class="quiet small">Review items</span><strong>${e().bookings.filter(x => x.status === 'NEEDS_REVIEW').length}</strong></div></div>${s().phase !== 'active' ? note(archived ? 'Archived trips are kept for reference. Restoring returns the exact previous status.' : 'Bookings and recorded spending are retained. This trip will not restart automatically.') : ''}${primary}${api.row('ticket', 'Bookings & review', 'Original booking details stay available', 'go:bookings')}${api.row('settings-2', 'Trip status & settings', 'Dates, boundaries, archive and cancellation', 'go:lifecycle')}`, 'trips', 'Trips');
  }
  function trips() {
    return api.baseline.trips().replace(/(<span class="image-label">)(Exploring|Planning)/, '$1' + phaseLabel());
  }
  function more() {
    return page('The other essentials.', 'Useful preparation, without crowding the day plan.', `${api.row('sun', 'Today', 'Next activity, travel and your fixed bookings', 'go:today')}${api.row('ticket', 'Bookings & review', `${e().bookings.length} recorded bookings`, 'go:bookings')}${api.row('list-checks', 'Checklist', 'Small tasks before and during the trip', 'go:checklist')}${api.row('sliders-horizontal', 'Trip settings', 'Warning preferences and trip details', 'go:trip-settings')}${api.row('calendar-clock', 'Trip status & dates', phaseLabel(), 'go:lifecycle')}${e().release === 'R1.3' ? api.row('files', 'Documents', 'Private files and availability on this device', 'go:documents') + api.row('bell', 'Reminders', 'Delivery depends on device permission', 'go:reminders') : ''}${api.row('cloud-check', 'Offline & sync', 'Saved data, pending changes and recovery', 'go:sync')}`, 'overview');
  }
  function settings() {
    return page('Trip settings.', 'Warnings are specific to this trip.', form('settings', `${input('Long travel warning · minutes', 'travel', e().longTravel || 60, 'number', 'min="15" max="300" required')}${input('Continuous activity warning · hours', 'density', e().density || 5, 'number', 'min="2" max="12" required')}${check('peak', 'Warn about peak visiting hours', e().peak !== false)}${check('meal', 'Warn when meals are missing', e().meal !== false)}${note('Red conflicts stay visible. These preferences cannot hide a closed venue, impossible travel or a fixed-booking conflict.')}`), 'more', 'More');
  }
  function lifecycle() {
    const terminal = ['completed', 'cancelled'].includes(s().phase);
    return page('Trip status & dates.', phaseLabel(), `<div class="facts"><div><span class="quiet small">Starts</span><strong>${s().date ? `${s().date} · ${e().boundaries?.startTime || '08:00'} · ${esc(s().origin)}` : 'Dates not set'}</strong></div><div><span class="quiet small">Ends</span><strong>${s().date ? `${e().boundaries?.endDate || api.dateFor(s().days)} · ${e().boundaries?.endTime || '18:00'} · ${esc(s().end)}` : 'Dates not set'}</strong></div></div>${note(s().phase === 'active' ? 'The actual start is protected. An earlier finish needs decisions for affected fixed bookings.' : terminal ? 'Completed and cancelled trips are terminal. Archiving does not delete them.' : 'Trip dates use the local time at each boundary. A date alone is not a flight time.')} ${api.row('calendar-days', 'Calendar dates', 'Preview date changes before applying', 'go:dates')}${api.row('map-pin', 'Departure & finish', 'Place, local time and destination timezone', 'go:boundaries')}${s().phase === 'planning' ? b('Start trip', 'd:lifecycle:activate', 'primary', !s().date || e().early || api.preview.network === 'unanchored') + (!s().date ? note('Add real dates and timezones first.') : e().early ? note('Starting early is available within 24 hours of departure.') : api.preview.network === 'unanchored' ? note('Reconnect to verify the start window. Your day plan is still usable offline.') : note('Example departure is within the 24-hour start window.')) : ''}${s().phase === 'active' ? b('Complete trip', 'd:lifecycle:complete') : ''}${['exploring', 'planning', 'active'].includes(s().phase) ? b('Cancel trip', 'd:lifecycle:cancel', 'secondary') : ''}${s().phase !== 'active' && s().phase !== 'archived' ? b('Archive trip', 'd:lifecycle:archive', 'secondary') : ''}${s().phase === 'archived' ? b('Restore trip', 'd:lifecycle:restore') : ''}`, 'more', 'More');
  }
  function boundaries() {
    return page('Departure & finish.', 'Each boundary keeps its own place and local timezone.', form('boundaries', `${input('Departure place', 'origin', s().origin, 'text', s().phase === 'active' ? 'readonly' : 'required')}${input('Departure local date', 'startDate', s().date || '2027-04-09', 'date', s().phase === 'active' ? 'readonly' : 'required')}${input('Departure local time', 'startTime', '08:00', 'time', s().phase === 'active' ? 'readonly' : 'required')}${input('Departure timezone', 'startZone', 'Asia/Tokyo', 'text', 'readonly')}${input('Finish place', 'end', s().end, 'text', 'required')}${input('Finish local date', 'endDate', '2027-04-16', 'date', 'required')}${input('Finish local time', 'endTime', '18:00', 'time', 'required')}${input('Finish timezone', 'endZone', 'Asia/Tokyo', 'text', 'readonly')}${s().phase === 'active' ? note('The actual start cannot be edited. Future protected bookings must remain inside the resulting finish boundary.') : ''}`, 'Preview boundary changes'), 'lifecycle', 'Trip status');
  }
  function archiveReview() {
    const action = e().lifecycleAction;
    const copy = {
      activate: ['Start this trip?', 'Today becomes your next action. The server checks the 24-hour start window.'],
      complete: ['Complete this trip?', 'Keep bookings, spending and notes. Incomplete checklist items are not marked done.'],
      cancel: ['Cancel this trip?', 'Stop trip reminders. Keep your records; external reservations are not cancelled.'],
      archive: ['Archive this trip?', 'Keep its exact current status for restoration. This does not delete trip data.'],
      restore: ['Restore this trip?', `Return to ${e().archivePrevious || 'its previous status'}. Completed trips will not become active.`]
    }[action] || ['Review trip change', 'Return to choose a valid action.'];
    return page(copy[0], copy[1], `${note('Any reservation cancellation or refund must be handled separately with its provider.')}${b('Confirm', 'd:confirm-lifecycle')}${b('Keep current status', 'go:lifecycle', 'secondary')}`, 'lifecycle', 'Trip status');
  }
  function bookings() {
    return page('Bookings & review.', 'Records of arrangements you have already made.', `${e().bookings.length ? e().bookings.map(bookingRow).join('') : note('No bookings recorded. Add details after making your own reservation.')}${b('Add booking record', 'd:new-booking', 'primary', !D.editable())}${api.row('bed-double', 'Accommodation', 'Stay segments, check-in and luggage gaps', 'go:stay-list')}`, 'more', 'More');
  }
  function bookingDetail() {
    const x = booking();
    if (!x) return bookings();
    return page(x.title, `${x.hard ? 'Fixed booking' : 'Flexible record'} · ${x.status === 'NEEDS_REVIEW' ? 'Needs review' : 'Recorded'}`, `<div class="facts"><div><span class="quiet small">Date</span><strong>${esc(x.date)}${x.outDate ? ' → ' + esc(x.outDate) : ''}</strong></div><div><span class="quiet small">Time</span><strong>${esc(x.time)}–${esc(x.end)}</strong></div><div><span class="quiet small">Recorded cost</span><strong>${x.cost === null ? 'Not entered' : price(x.cost)}</strong></div><div><span class="quiet small">Linked to</span><strong>${esc(x.target)}</strong></div></div>${x.status === 'NEEDS_REVIEW' ? note('Original booking details have been kept. Choose a valid new link or leave this record separate for review.') : ''}${x.status === 'NEEDS_REVIEW' ? b('Resolve this record', 'go:booking-impact') : ''}${b('Edit record', 'go:booking-form', 'secondary', !D.editable())}${e().release === 'R1.3' ? b('Linked documents', 'go:documents', 'secondary') : ''}${note('Editing this record does not change a reservation with its provider.')}`, 'bookings', 'Bookings');
  }
  function bookingForm() {
    const x = e().newBooking ? {} : booking() || {};
    return page(e().newBooking ? 'Add booking record.' : 'Edit booking record.', 'Keep fixed times and original booking history explicit.', form('booking', `${input('Name', 'title', x.title || '', 'text', 'required')}${select('Record type', 'type', [['ACTIVITY', 'Activity or tour'], ['LODGING', 'Accommodation'], ['TRANSIT', 'Inter-city transport']], x.type || 'ACTIVITY')}${input('Local date', 'date', x.date || '2027-04-09', 'date', 'required')}${input('Starts · local time', 'time', x.time || '13:30', 'time', 'required')}${input('End local date', 'outDate', x.outDate || x.date || '2027-04-09', 'date', 'required')}${input('Ends · local time', 'end', x.end || '15:30', 'time', 'required')}${input('Timezone', 'zone', 'Asia/Tokyo', 'text', 'readonly')}${input('Cost · JPY, optional', 'cost', x.cost ?? '', 'text', 'inputmode="numeric"')}${check('hard', 'This time cannot be moved automatically', x.hard !== false)}`, 'Preview booking changes'), 'bookings', 'Bookings');
  }
  function bookingImpact() {
    const x = booking();
    if (!x) return bookings();
    return page('Review this booking.', x.title, `${note('The original booking record stays intact. A new link is offered only when the preview says it is valid.')}${select('How should this record be kept?', 'resolution', [['', 'Choose a decision'], ['MOVE_TO_NEEDS_REVIEW', 'Keep separate with original details'], ...(x.canReattach === true && x.date === s().date && s().activities.some(a => a.id === x.target) ? [['REATTACH_IF_VALID', 'Attach to Day 1 · Tokyo']] : [])], e().choices[x.id] || '', `data-record-choice="${x.id}"`)}${b('Save review decision', 'd:resolve-booking', 'primary', !e().choices[x.id])}${note('No external cancellation is sent.')}`, 'booking-detail', 'Booking record');
  }
  function checklist() {
    return page('A little preparation.', 'Tasks stay independent of schedule conflicts.', `${e().tasks.length ? e().tasks.map(t => api.row(t.status === 'DONE' ? 'circle-check' : 'circle', esc(t.title), `${{ TODO: 'To do', IN_PROGRESS: 'In progress', DONE: 'Done', SKIPPED: 'Skipped' }[t.status]}${t.due ? ' · ' + t.due : ''}`, `d:task:${t.id}`)).join('') : note('No tasks yet. Add one when it is useful.')}${b('Add task', 'd:new-task', 'primary', !D.editable())}`, 'more', 'More');
  }
  function taskForm() {
    const t = e().tasks.find(t => t.id === e().taskId) || {};
    return page(t.id ? 'Task details.' : 'A small thing to remember.', 'Assigned to you for this solo trip.', form('task', `${input('Task', 'title', t.title || '', 'text', 'required')}${select('Status', 'status', [['TODO', 'To do'], ['IN_PROGRESS', 'In progress'], ['DONE', 'Done'], ['SKIPPED', 'Skipped']], t.status || 'TODO')}${input('Due date · optional', 'due', t.due || '', 'date')}${input('Notes · optional', 'note', t.note || '')}${e().release === 'R1.3' ? check('reminder', 'Add a device reminder', Boolean(t.reminder)) : ''}`), 'checklist', 'Checklist');
  }
  function stayList() {
    return page('Where you are staying.', 'Multiple stays can belong to the same city visit.', `${e().bookings.filter(x => x.type === 'LODGING').map(bookingRow).join('') || note('No stay recorded. Overnight transport does not require a hotel.')}${b('Add accommodation', 'go:stay')}${note('A checkout-to-check-in gap keeps luggage and resting time visible in the day plan.')}`, 'bookings', 'Bookings');
  }
  function stay() {
    return page('Add accommodation.', 'Record your arrangement; no reservation is made here.', form('stay', `${input('Stay name', 'name', '', 'text', 'required')}${select('City visit', 'visit', api.current().legs.map(l => [l.id, api.visitLabel(l)]), s().visit)}${input('Check-in date', 'inDate', '2027-04-09', 'date', 'required')}${input('Check-in time', 'inTime', '15:00', 'time', 'required')}${input('Check-out date', 'outDate', '2027-04-12', 'date', 'required')}${input('Check-out time', 'outTime', '11:00', 'time', 'required')}${input('Address or meeting point', 'address', '', 'text', 'required')}${input('Estimated total · JPY, optional', 'cost', '', 'text', 'inputmode="numeric"')}`, 'Preview stay'), 'stay-list', 'Accommodation');
  }
  function routeBuilder() {
    const r = api.candidate();
    return page('Edit this route idea.', 'Your chosen plan stays unchanged until you confirm a route.', form('route-builder', `${input('Idea name', 'name', r.name, 'text', 'required')}${input(`Nights in ${r.legs[0].city}`, 'nights', r.legs[0].nights, 'number', 'min="0" max="80" required')}${input('Group estimate · JPY', 'total', r.total, 'text', 'inputmode="numeric" required')}${note('A zero-night visit is a purposeful stop, not a waypoint or a return day trip. Connections and overnight rest are reviewed separately.')}`, 'Preview idea changes'), 'route', 'Route idea');
  }
  function detailPreview() {
    const p = e().preview;
    if (!p) return page('No pending preview.', 'Return to the form to make a change.', b('Back to trip', 'go:overview'));
    return page(p.title, 'Only the changes below will be applied.', `${reviewRows(p)}${p.warning ? note(p.warning) : ''}${p.records ? p.records.map(x => `<section class="stack"><h3>${esc(x.title)}</h3><p class="quiet small">Original dates and reservation details are retained.</p>${select('Decision for this record', `decision-${x.id}`, [['', 'Choose a decision'], ...x.allowed.map(id => [id, id === 'REATTACH_IF_VALID' ? 'Attach where still valid' : 'Keep separate in Needs review'])], e().choices[x.id] || '', `data-record-choice="${x.id}"`)}</section>`).join('') : ''}${b(e().busy ? 'Saving…' : api.preview.network === 'offline' ? 'Save on this device' : 'Apply changes', 'd:apply-detail', 'primary', Boolean(p.records?.some(x => !e().choices[x.id])) || e().busy, e().busy ? 'aria-busy="true"' : '')}${p.records?.some(x => !e().choices[x.id]) ? note('Choose a decision for every affected fixed booking before applying.') : ''}${b('Keep editing', `go:${p.back || 'overview'}`, 'secondary')}${b('Cancel this change', 'd:cancel', 'plain')}`, p.back || 'overview', 'Keep editing');
  }
  function structureImpact() {
    const data = api.proposed(), signature = JSON.stringify(data);
    if (e().preview?.kind !== 'structure' || e().preview.signature !== signature) {
      e().preview = {kind: 'structure', signature, data: clone(data), basis: e().revision, title: 'Review route structure', records: e().bookings.map(x => ({id: x.id, title: x.title, allowed: ['MOVE_TO_NEEDS_REVIEW']})), rows: [['Duration', `${s().days} → ${data.days} days`], ['Travelers', `${s().people} → ${data.people}`], ['Original budget', s().baseline === null ? 'Not set' : price(s().baseline)]], back: s().impactKind === 'route' ? 'route' : 'edit', warning: 'Affected activities and arrangements keep their original details in Needs review. This conservative example offers no unverified reattachment.'};
      e().choices = {};
    }
    return detailPreview();
  }
  const renderers = { saved: () => page('Your personal collection.', 'Reusable places across trips.', note('Your personal collection is unavailable right now. Places saved for each trip are still available from its Places tab.') + b('Back to your trip', 'go:overview', 'secondary'), 'trips', 'Trips', true), trips, overview, more, 'trip-settings': settings, lifecycle, boundaries, 'archive-review': archiveReview, bookings, 'booking-detail': bookingDetail, 'booking-form': bookingForm, 'booking-impact': bookingImpact, checklist, 'task-form': taskForm, 'stay-list': stayList, stay, 'route-builder': routeBuilder, 'detail-preview': detailPreview,
    impact: structureImpact,
    route: () => api.baseline.route().replace(api.syncLine(), `${b('Edit this idea', 'go:route-builder', 'secondary')}${api.syncLine()}`),
    reservation: () => s().activities.some(x => x.kind === 'tour' && x.id !== 'museum') ? api.baseline.reservation() : bookingDetail()
  };
  function change(a) {
    if (a.startsWith('d:booking:')) { e().bookingId = a.slice(10); e().newBooking = false; go('booking-detail'); return true; }
    if (a === 'd:new-booking') { e().newBooking = true; e().returnScreen = 'bookings'; delete s().forms['d-booking']; go('booking-form'); return true; }
    if (a.startsWith('d:task:')) { e().taskId = a.slice(7); delete s().forms['d-task']; go('task-form'); return true; }
    if (a === 'd:new-task') { e().taskId = ''; delete s().forms['d-task']; go('task-form'); return true; }
    if (a.startsWith('d:lifecycle:')) {
      const action = a.slice(12);
      if (action === 'activate' && (!s().date || e().early || api.preview.network === 'unanchored' || s().phase !== 'planning')) { e().error = 'The start window cannot be verified. Your draft is kept.'; return true; }
      if (action === 'archive' && s().phase === 'active') { e().error = 'Complete or cancel this active trip before archiving.'; return true; }
      if (s().conflict) { go('conflict'); return true; } e().lifecycleAction = action; e().lifecycleBasis = e().revision; go('archive-review'); return true;
    }
    if (a === 'd:confirm-lifecycle') {
      if (s().conflict || e().lifecycleBasis !== e().revision) { s().conflict = true; go('conflict'); return true; }
      const action = e().lifecycleAction;
      if (action === 'activate' && s().phase === 'planning' && s().date && !e().early && api.preview.network !== 'unanchored') s().phase = 'active';
      else if (action === 'complete' && s().phase === 'active') s().phase = 'completed';
      else if (action === 'cancel' && ['exploring', 'planning', 'active'].includes(s().phase)) s().phase = 'cancelled';
      else if (action === 'archive' && !['active', 'archived'].includes(s().phase)) { e().archivePrevious = s().phase; s().phase = 'archived'; }
      else if (action === 'restore' && s().phase === 'archived' && e().archivePrevious) s().phase = e().archivePrevious;
      else { e().error = 'This status change is no longer available.'; return true; }
      if (['completed', 'cancelled', 'archived'].includes(s().phase)) for (const r of e().reminders) r.stopped = true;
      save('Trip status saved on this device. Provider reservations are unchanged.'); go('overview'); return true;
    }
    if (a === 'd:resolve-booking') {
      if (!guard()) return true;
      const x = booking(); const choice = x && e().choices[x.id];
      if (!x || !['REATTACH_IF_VALID', 'MOVE_TO_NEEDS_REVIEW'].includes(choice) || (choice === 'REATTACH_IF_VALID' && !(x.canReattach === true && x.date === s().date && s().activities.some(a => a.id === x.target)))) { e().error = 'Choose a valid record decision.'; return true; }
      x.status = choice === 'REATTACH_IF_VALID' ? 'ACTIVE' : 'NEEDS_REVIEW';
      save('Booking link saved; original reservation details kept.'); go('booking-detail'); return true;
    }
    if (a === 'd:apply-detail') {
      const p = e().preview;
      if (!p || !guard(p.kind === 'structure' || p.kind === 'route-builder' ? 'route' : 'trip') || p.records?.some(x => !x.allowed.includes(e().choices[x.id]))) return true;
      commit(() => {
        const v = p.data;
        if (p.kind === 'structure') { s().decision = true; api.applyCoreImpact(); }
        if (p.kind === 'booking') {
          const x = { id: e().newBooking ? `booking-${e().bookings.length + 1}` : booking().id, title: v.title, type: v.type, date: v.date, time: v.time, end: v.end, outDate: v.outDate || v.date, cost: v.cost || null, hard: Boolean(v.hard), target: 'tokyo-a', status: 'ACTIVE' };
          e().bookings = e().newBooking ? [...e().bookings, x] : e().bookings.map(old => old.id === x.id ? x : old);
          e().bookingId = x.id; e().newBooking = false; go('booking-detail');
        }
        if (p.kind === 'stay') { e().bookings.push({ id: `stay-${e().bookings.length + 1}`, title: v.name, type: 'LODGING', date: v.inDate, time: v.inTime, end: v.outTime, outDate: v.outDate, hard: true, status: 'ACTIVE', cost: v.cost || null, target: v.visit, address: v.address }); s().hotel = true; go('stay-list'); }
        if (p.kind === 'boundaries') { s().origin = v.origin; s().end = v.end; s().date = v.startDate; e().boundaries = clone(v); go('lifecycle'); }
        if (p.kind === 'route-builder') { const r = api.candidate(); r.name = v.name; r.legs[0].nights = Number(v.nights); r.days = 1 + r.legs.reduce((n, l) => n + l.nights, 0); r.total = Number(v.total); r.complete = true; go('route'); }
        if (p.records) for (const x of p.records) { const record = e().bookings.find(r => r.id === x.id); if (record && e().choices[x.id] === 'MOVE_TO_NEEDS_REVIEW') record.status = 'NEEDS_REVIEW'; }
        save();
      }, p.kind === 'structure' || p.kind === 'route-builder' ? 'route' : 'trip'); return true;
    }
    return false;
  }
  function submit(id, v) {
    if (!['settings', 'task', 'booking', 'stay', 'boundaries', 'route-builder'].includes(id)) return false;
    if (!guard(id === 'task' ? 'checklist' : id === 'route-builder' ? 'route' : 'trip')) return true;
    if (id === 'settings') {
      if (!Number.isInteger(Number(v.travel)) || Number(v.travel) < 15 || Number(v.travel) > 300 || !Number.isInteger(Number(v.density)) || Number(v.density) < 2 || Number(v.density) > 12) { e().error = 'Travel must be 15–300 minutes; continuous activity must be 2–12 hours.'; return true; }
      e().longTravel = Number(v.travel); e().density = Number(v.density); e().peak = Boolean(v.peak); e().meal = Boolean(v.meal); save('Trip warning preferences saved. Red errors stay visible.'); go('more');
    }
    if (id === 'task') { if (!v.title?.trim()) { e().error = 'Enter a task name.'; return true; } const old = e().tasks.find(x => x.id === e().taskId); const t = { id: old?.id || `task-${e().tasks.length + 1}`, title: v.title.trim(), status: v.status, due: v.due || '', note: v.note || '', reminder: Boolean(v.reminder) }; e().tasks = old ? e().tasks.map(x => x.id === old.id ? t : x) : [...e().tasks, t]; if (['DONE', 'SKIPPED'].includes(t.status)) for (const r of e().reminders) if (r.task === t.id) r.stopped = true; save('Task saved on this device.', 'checklist'); go('checklist'); }
    if (['booking', 'stay', 'route-builder'].includes(id) && v.cost && !/^(0|[1-9]\d*)$/.test(v.cost)) { e().error = 'Enter a non-negative whole JPY amount.'; return true; }
    if (id === 'booking') { if (!v.title?.trim() || (v.outDate || v.date) + v.end <= v.date + v.time) { e().error = 'Enter a name and an end after the start. Overnight transport uses its separate arrival date.'; return true; } startPreview('booking', v, 'Review booking changes.', [['Record', v.title], ['Date and timezone', `${v.date} · Asia/Tokyo`], ['Time', `${v.date} ${v.time} → ${v.outDate || v.date} ${v.end}`], ['Fixed time', v.hard ? 'Kept fixed' : 'Flexible record']], { back: 'booking-form', warning: 'No provider reservation or cancellation is made.' }); }
    if (id === 'stay') { if (v.outDate + v.outTime <= v.inDate + v.inTime) { e().error = 'Check-out must follow check-in.'; return true; } startPreview('stay', v, 'Review accommodation.', [['Stay', v.name], ['Check in', `${v.inDate} ${v.inTime}`], ['Check out', `${v.outDate} ${v.outTime}`]], { back: 'stay' }); }
    if (id === 'boundaries') { if (v.endDate + v.endTime <= v.startDate + v.startTime) { e().error = 'Finish must follow departure in the resolved timezone.'; return true; } const records = e().bookings.filter(x => x.date > v.endDate).map(x => ({ id: x.id, title: x.title, allowed: ['MOVE_TO_NEEDS_REVIEW'] })); startPreview('boundaries', v, 'Review trip boundaries.', [['Departure', `${v.origin} · ${v.startDate} ${v.startTime}`], ['Finish', `${v.end} · ${v.endDate} ${v.endTime}`]], { back: 'boundaries', records, warning: 'Original booking details are retained. Past start boundaries cannot change.' }); }
    if (id === 'route-builder') { const total = Number(v.total); const nights = Number(v.nights); const days = 1 + nights + api.candidate().legs.slice(1).reduce((n, l) => n + l.nights, 0); if (!v.name?.trim() || !/^(0|[1-9]\d*)$/.test(v.total) || !Number.isSafeInteger(total) || !Number.isInteger(nights) || nights < 0 || days > 90) { e().error = 'Use a name, whole JPY estimate and a route of at most 90 days.'; return true; } startPreview('route-builder', v, 'Review idea changes.', [['Idea', v.name], ['Duration', `${days} days`], ['Group estimate', price(v.total)], ['Chosen plan', 'Unchanged']], { back: 'route-builder' }); }
    return true;
  }
  return { renderers, change, submit, control(el) { if (!el.matches('[data-record-choice]')) return false; e().choices[el.dataset.recordChoice] = el.value; return true; } };
}
