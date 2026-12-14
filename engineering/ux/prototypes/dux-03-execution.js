function createDux03Execution(D) {
  const { s, e, api, b, esc, input, select, check, note, form, page, go, save, guard, startPreview, commit, price, clone, minute, time } = D;
  const selected = () => s().activities.find(a => a.id === e().selected) || s().activities[0];
  const protectedItem = a => a.fixed || a.pinned || a.execution === 'DONE';
  const inScope = (a, anchor) => a.day === anchor.day && a.legId === anchor.legId && (a.dayTripId || null) === (anchor.dayTripId || null);
  const end = a => minute(a.time) + a.duration;
  const unscheduledRows = () => s().activities.filter(a => a.unscheduled && a.day === s().day).map(a => `<section class="stack"><h3>${esc(a.name)}</h3><p class="quiet small">Day ${a.day} · Time not set · Needs review</p>${b('Choose a time', `d:reschedule:${a.id}`, 'secondary', s().phase !== 'active')}</section>`).join('');
  function reschedule() {
    const a = selected();
    return page('Choose a new time.', a ? `${a.name} · Day ${a.day}` : 'No activity selected', a ? form('reschedule', `${input('Local start time', 'time', a.time, 'time', 'required')}${input('Duration · minutes', 'duration', a.duration, 'number', 'min="1" required')}${note('The selected day and city visit stay unchanged. Travel and opening details need checking.')}`, 'Preview time') : '', 'today', 'Today');
  }
  function reschedulePreview() {
    const p = e().preview;
    if (p?.kind !== 'reschedule') return reschedule();
    return page('Review the new time.', 'No fixed booking or other activity moves.', `${p.rows.map(r => `<div class="line-item"><span>${esc(r[0])}</span><strong>${esc(r[1])}</strong></div>`).join('')}${note('Travel and opening details remain unverified. This activity stays Needs review until checked.')}${b(e().busy ? 'Saving…' : 'Apply time', 'd:apply-reschedule', 'primary', e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Keep editing', 'go:reschedule', 'secondary')}`, 'reschedule', 'Choose time');
  }
  const activityRows = () => s().activities.filter(a => a.day === s().day && !a.unscheduled).map(a => `<article class="timeline-row"><span class="time">${esc(a.time)}</span><div class="event tight"><h3>${esc(a.name)}</h3><p class="quiet small">${a.duration} min · ${a.execution === 'DONE' ? 'Done' : a.execution === 'SKIPPED' ? 'Skipped' : a.fixed ? 'Fixed booking' : 'Flexible'}${a.needsReview ? ' · Needs review' : ''}</p>${b('View activity', `d:item:${a.id}`, 'plain')}</div></article>`).join('');
  function plan() {
    if (s().phase === 'planning' || s().phase === 'exploring') return api.baseline.plan();
    return page('Your day plan.', `Day ${s().day} of ${s().days} · ${api.dateFor(s().day)} · Asia/Tokyo`, `${b('Choose another day', 'go:days', 'secondary')}${(activityRows() + unscheduledRows()) || note('No activities on this day.')}${s().phase === 'active' ? b('Open Today', 'go:today') : note('This trip is read-only. Original activities and bookings are retained.')}`, 'overview');
  }
  function today() {
    const next = s().activities.find(a => a.day === s().day && !a.unscheduled && !['DONE', 'SKIPPED'].includes(a.execution));
    return page('Today, at your pace.', `${api.dateFor(s().day)} · Day ${s().day} · Tokyo · Asia/Tokyo`, `${api.preview.network === 'unanchored' ? note('Offline time unverified since restart — will re-sync on reconnect. You can still use your saved day plan and record updates.') : ''}${s().phase !== 'active' ? note('This is a saved day plan. Execution updates are available when the trip is active.') : ''}${next ? `<section class="stack"><span class="eyebrow">Next planned activity</span><h2>${esc(next.name)}</h2><p class="quiet small">${next.time}–${time(end(next))} · ${next.fixed ? 'Fixed booking · time stays unchanged' : 'Flexible activity'}</p>${b('Open activity', `d:item:${next.id}`)}</section>` : note('No remaining activities for this day.')}${activityRows()}${unscheduledRows()}${b('Report a delay or disruption', 'd:report', 'secondary', s().phase !== 'active')}${api.row('ticket', 'Fixed bookings', 'Original details and check-in time', 'go:bookings')}${api.row('list-checks', 'Due checklist items', `${e().tasks.filter(t => !['DONE', 'SKIPPED'].includes(t.status)).length} open`, 'go:checklist')}`, 'overview');
  }
  function item() {
    const a = selected();
    if (!a) return today();
    return page(a.name, `Day ${a.day} · ${a.time}–${time(end(a))} · Asia/Tokyo`, `${note(a.fixed ? 'This booking time is protected. Travel to it may change, but the booking itself does not move.' : a.execution === 'DONE' ? 'Completed work stays in history. It is excluded from automatic shifts.' : 'A flexible activity can be shortened, skipped or moved only after preview.')}${b(a.execution === 'DONE' ? 'Recorded as done' : 'Mark as done', `d:done:${a.id}`, 'primary', a.execution === 'DONE' || s().phase !== 'active')}${b('Shift from here', 'go:ripple', 'secondary', protectedItem(a) || s().phase !== 'active')}${a.fixed ? b('Booking details', `d:booking:${a.booking || 'museum'}`, 'secondary') : b('Report a problem here', 'go:disruption', 'secondary', s().phase !== 'active')}${b('Change travel to this activity', 'go:switch', 'plain', s().phase !== 'active')}`, 'today', 'Today');
  }
  function ripple() {
    const a = selected();
    if (s().conflict) return page('Your draft is kept.', 'Review the changed trip before applying.', b('Review this change', 'go:conflict'), 'today', 'Today');
    const delta = s().forms['d-ripple']?.delta ?? '0';
    if (a && (!e().preview || e().preview.kind !== 'ripple' || e().preview.data.anchor !== a.id)) rebuildRipple(delta);
    const p = e().preview?.kind === 'ripple' ? e().preview : null;
    return page('Make room for a delay.', 'Unsaved changes. Save changes updates your day.', a ? `${note(`Starting with ${esc(a.name)} · Day ${a.day}${a.dayTripId ? ' · Return day trip' : ''}. Fixed bookings and completed items stay unchanged.`)}<form data-form="d-ripple" class="stack">${input('Shift by minutes · minus means earlier', 'delta', delta, 'number', 'min="-1440" max="1440" step="1" required data-live-ripple')}</form>${b('Reset changes', 'd:reset-ripple', 'plain')}${p ? `${previewRows(p)}${warnings(p)}${resolutionForm(p)}${b(e().busy ? 'Saving…' : 'Save changes', 'd:apply-ripple', 'primary', !rippleHasChanges(p) || p.model.overflow || unresolved(p).length > 0 || e().rippleDraftInvalid || e().busy, e().busy ? 'aria-busy="true"' : '')}` : ''}${b('Cancel changes', 'd:cancel-ripple', 'secondary')}` : note('Add an activity before shifting a day.'), 'today', 'Cancel changes');
  }
  const rippleHasChanges = p => p.model.shifted.some(x => {
    const current = s().activities.find(a => a.id === x.id);
    return current && (x.newStart !== minute(current.time) || x.duration !== current.duration || x.execution !== current.execution || x.placeId !== current.placeId || x.name !== current.name || (p.decisions?.[x.id]?.resolution === 'KEEP_NEEDS_REVIEW' && !current.needsReview));
  });
  function clearRippleDraft() {
    if (e().preview?.kind === 'ripple') e().preview = null;
    delete s().forms['d-ripple']; delete s().forms['d-ripple-resolution'];
    e().rippleDraftInvalid = false; e().dirtyForm = ''; e().error = '';
  }
  function rebuildRipple(delta) {
    e().rippleDraftInvalid = true;
    if (String(delta).trim() === '') { e().preview = null; e().error = 'Enter a whole-minute shift. Your original schedule is kept.'; return; }
    const data = {delta, anchor: selected()?.id}, model = calculateRipple(data);
    if (!model) { e().preview = null; return; }
    e().returnScreen = 'today';
    startPreview('ripple', data, 'Review day change.', [], {screen: 'ripple', model, sourceModel: clone(model), affectedIds: [...new Set(model.reds.map(x => x.item))]});
    e().rippleDraftInvalid = false;
  }
  function collisionModel(rows, anchor) {
    const live = rows.filter(x => !['SKIPPED', 'DEFERRED'].includes(x.execution));
    const protectedRows = s().activities.filter(x => inScope(x, anchor) && protectedItem(x));
    const reds = [];
    for (const x of live) for (const y of [...protectedRows, ...live.filter(y => y.id !== x.id)]) {
      const from = y.newStart ?? minute(y.time), to = from + y.duration;
      if (x.newStart < to && x.newStart + x.duration > from) reds.push({item: x.id, booking: y.id, minutes: Math.min(x.newStart + x.duration, to) - Math.max(x.newStart, from)});
    }
    return {shifted: rows, reds, overflow: live.some(x => x.newStart < 0 || x.newStart >= 1440 || x.newStart + x.duration > 1440)};
  }
  function calculateRipple(data) {
    const a = s().activities.find(x => x.id === data.anchor), delta = Number(data.delta);
    if (!a || protectedItem(a) || !Number.isInteger(delta) || Math.abs(delta) > 1440) { e().error = 'Choose a future flexible activity and a valid whole-minute shift.'; return null; }
    const rows = s().activities.filter(x => inScope(x, a) && !protectedItem(x) && !['SKIPPED', 'DEFERRED'].includes(x.execution) && minute(x.time) >= minute(a.time)).map(x => ({...x, newStart: minute(x.time) + delta}));
    return collisionModel(rows, a);
  }
  const requiredIds = p => [...new Set([...(p.affectedIds || []), ...(p.kind === 'disruption' ? [p.data.item] : []), ...p.model.reds.map(r => r.item)])];
  const unresolved = p => requiredIds(p).filter(id => p.model.reds.some(r => r.item === id) ? p.decisions?.[id]?.resolution !== 'KEEP_NEEDS_REVIEW' : !p.decisions?.[id]);
  function resolutionForm(p) {
    const ids = requiredIds(p);
    if (!ids.length) return '';
    const live = p.kind === 'ripple', draft = live ? s().forms['d-ripple-resolution'] || {} : {};
    const content = ids.map(id => {
      const x = (p.sourceModel || p.model).shifted.find(x => x.id === id);
      const choice = draft['resolution.' + id] !== undefined ? {resolution: draft['resolution.' + id], duration: draft['duration.' + id], day: draft['day.' + id], backup: draft['backup.' + id]} : p.decisions?.[id] || {};
      const closed = p.kind === 'disruption' && p.data.trigger === 'PLACE_CLOSED' && id === p.data.item;
      const opts = [['', live && choice.resolution ? 'Undo this choice' : 'Choose a decision'], ...(!closed ? [['SHORTEN', 'Shorten this flexible activity']] : []), ['SKIP_TO_BACKUP', 'Skip this activity'], ...(p.kind === 'disruption' ? [['DEFER_TO_DAY', 'Move to another day, unscheduled'], ['SWAP_WITH_BACKUP', 'Choose supplied Backup for this visit']] : []), ...(!closed ? [['KEEP_NEEDS_REVIEW', 'Keep this timing with Needs review']] : [])];
      return `<fieldset class="stack"><legend>${esc(x.name)}</legend>${select('Decision for this activity', 'resolution.' + id, opts, choice.resolution || '', live ? 'data-live-resolution' : '')}${!live || choice.resolution === 'SHORTEN' ? input('Duration if shortening · minutes', 'duration.' + id, choice.duration || Math.max(1, x.duration - 30), 'number', live ? 'min="1" data-live-resolution' : 'min="1"') : ''}${p.kind === 'disruption' ? select('Destination day if moving', 'day.' + id, Array.from({length: s().days}, (_, i) => [String(i + 1), 'Day ' + (i + 1)]), choice.day || String(Math.min(s().days, x.day + 1))) : ''}${!live || choice.resolution === 'SKIP_TO_BACKUP' ? check('backup.' + id, 'Return the previous place to Backup if skipped or replaced', Boolean(choice.backup), live ? 'data-live-resolution' : '') : ''}</fieldset>`;
    }).join('');
    return live ? `<form data-form="d-ripple-resolution" class="stack">${content}</form>` : form(p.kind + '-resolution', content, 'Update decisions');
  }
  function updateRippleDecisions(values) {
    const p = e().preview;
    if (p?.kind !== 'ripple') return;
    e().rippleDraftInvalid = true; e().error = '';
    const v = {...values}, ids = requiredIds(p);
    p.model = clone(p.sourceModel || p.model); p.decisions = {}; p.resolved = false;
    for (const id of ids) if (v['resolution.' + id] === 'SHORTEN' && v['duration.' + id] === undefined) v['duration.' + id] = String(Math.max(1, (p.sourceModel || p.model).shifted.find(x => x.id === id).duration - 30));
    s().forms['d-ripple-resolution'] = v;
    if (ids.some(id => !v['resolution.' + id])) return;
    const next = {...p, model: clone(p.sourceModel || p.model), decisions: {}};
    changeRows(next, v);
    if (!e().error) { p.model = next.model; p.decisions = next.decisions; p.resolved = next.resolved; e().rippleDraftInvalid = false; }
  }
  function changeRows(p, v) {
    const ids = requiredIds(p), rows = clone(p.model.shifted), choices = clone(p.decisions || {});
    for (const id of ids) {
      const resolution = v['resolution.' + id], x = rows.find(x => x.id === id);
      if (!resolution) { e().error = 'Choose a decision for every listed activity.'; return; }
      const closed = p.kind === 'disruption' && p.data.trigger === 'PLACE_CLOSED' && id === p.data.item;
      if (closed && ['SHORTEN', 'KEEP_NEEDS_REVIEW'].includes(resolution)) { e().error = 'A closed place must be skipped, deferred or replaced.'; return; }
      const choice = {resolution, duration: v['duration.' + id], day: v['day.' + id], backup: Boolean(v['backup.' + id])};
      if (resolution === 'SHORTEN') {
        const n = Number(choice.duration);
        if (!Number.isInteger(n) || n <= 0 || n >= x.duration) { e().error = 'A shorter duration must be positive and less than the current duration.'; return; }
        x.duration = n;
      } else if (resolution === 'SKIP_TO_BACKUP') x.execution = 'SKIPPED';
      else if (resolution === 'DEFER_TO_DAY') {
        const day = Number(choice.day);
        if (x.dayTripId || !Number.isInteger(day) || day === x.day || day < 1 || day > s().days || api.dayContext(day).leg.id !== x.legId) { e().error = 'Choose another day in the same city visit. Return day-trip work needs a matching day-trip context.'; return; }
        x.execution = 'DEFERRED'; x.deferredDay = day;
      } else if (resolution === 'SWAP_WITH_BACKUP') {
        x.name = 'Example indoor Backup stop'; x.placeId = 'example-backup-' + x.legId + '-' + (x.dayTripId || 'stay'); x.needsReview = true;
      } else if (resolution !== 'KEEP_NEEDS_REVIEW') { e().error = 'Choose one of the offered decisions.'; return; }
      choices[id] = choice;
    }
    p.decisions = choices;
    p.model = collisionModel(rows, s().activities.find(x => x.id === (p.data.anchor || p.data.item)));
    p.resolved = true;
  }
  function previewRows(p) {
    return p.model.shifted.map(x => `<div class="line-item"><span>${esc(x.name)}</span><strong>${['SKIPPED', 'DEFERRED'].includes(x.execution) ? x.execution === 'DEFERRED' ? 'Day ' + x.deferredDay + ' · Unscheduled' : 'Skipped' : x.time + ' → ' + (x.newStart >= 0 && x.newStart < 1440 ? time(x.newStart) : 'Outside day') + ' · ' + x.duration + ' min'}</strong></div>`).join('');
  }
  function warnings(p) {
    return `${p.model.overflow ? note('This crosses the destination day boundary. Edit the proposal; no time is clipped to 23:59.', 'error') : ''}${p.model.reds.length ? note('Red conflicts remain for ' + [...new Set(p.model.reds.map(x => x.item))].length + ' activities. Each needs its own valid resolution or explicit Needs review decision.', 'error') : ''}${note('Travel and provider opening details still need checking. No route or opening-hours estimate is inferred here.')}${p.model.shifted.some(x => x.needsReview) ? note('The Backup has not been checked for travel time or opening hours. It remains Needs review.') : ''}`;
  }
  function applyRows(p) {
    for (const x of p.model.shifted) {
      const target = s().activities.find(a => a.id === x.id), decision = p.decisions?.[x.id];
      if (!target || protectedItem(target)) continue;
      const oldPlace = target.placeId;
      if (x.execution === 'DEFERRED') { target.day = x.deferredDay; target.unscheduled = true; target.execution = 'PLANNED'; }
      else { Object.assign(target, {time: time(x.newStart), duration: x.duration, execution: x.execution, name: x.name, placeId: x.placeId}); }
      if (x.needsReview || decision?.resolution === 'KEEP_NEEDS_REVIEW' || x.execution === 'DEFERRED') target.needsReview = true;
      if (decision?.backup && oldPlace && ['SKIP_TO_BACKUP', 'SWAP_WITH_BACKUP'].includes(decision.resolution)) s().wishlist[oldPlace] = 'backup';
    }
  }
  function ripplePreview() {
    return ripple();
  }

  function disruption() {
    const a = selected();
    return page('What changed?', 'Review the remaining work in this day and visit.', a ? form('disruption', `${input('Affected activity', 'activity', a.name, 'text', 'readonly')}${select('Problem', 'trigger', [['DELAY', 'Running late'], ['CANCELLATION', 'Transport cancelled'], ['PLACE_CLOSED', 'Place is closed'], ['BAD_WEATHER', 'Bad weather']], 'PLACE_CLOSED')}${input('Additional delay · minutes, if any', 'delay', '0', 'number', 'min="0" max="1440" required')}${select('Location for Backup suggestions', 'location', [['current', 'Use supplied current location'], ['fallback', 'Use last completed or next activity'], ['none', 'No usable location available']], 'fallback')}${note(a.dayTripId ? 'This activity belongs to a return day trip. Suggestions prioritize that destination, not the overnight hotel.' : 'Suggestions keep this city visit and day context.')}`, 'Preview recovery') : note('Choose an activity from the day plan.'), 'today', 'Today');
  }
  function disruptionPreview() {
    const p = e().preview;
    if (p?.kind !== 'disruption') return disruption();
    const anchor = p.data.location === 'none' ? 'No usable location. A supplied Backup can be chosen manually; distance remains unknown.' : p.data.location === 'current' ? 'Using the supplied example location for this visit.' : 'Using the last completed or next planned activity as the example location.';
    return page('A calmer remaining day.', 'Fixed bookings and completed work stay unchanged.', `${note(anchor)}${note('Must-go visits are retained where feasible. The next fixed booking stays protected.')}${previewRows(p)}${warnings(p)}${resolutionForm(p)}${b(e().busy ? 'Saving…' : 'Apply recovery', 'd:apply-disruption', 'primary', !p.resolved || p.model.overflow || unresolved(p).length > 0 || e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Change the report', 'go:disruption', 'secondary')}${b('Cancel', 'd:cancel', 'plain')}`, 'disruption', 'Report');
  }

  function travelSwitch() {
    return page('Change this travel segment.', 'This changes travel to the next activity, not its reservation.', form('switch', `${note('Example segment: checkout → fixed departure. Taxi: 15 min / 150,000 VND. The booking starts at 12:00 with a 30-minute check-in buffer.')}${select('New travel mode', 'mode', [['BUS', 'Bus'], ['TAXI', 'Taxi'], ['WALK', 'Walk']], 'BUS')}${input('New duration · minutes', 'duration', '40', 'number', 'min="0" required')}${input('New cost · VND, optional', 'cost', '20000', 'text', 'inputmode="numeric"')}${input('Current real-time quote · VND, optional', 'quote', '350000', 'text', 'inputmode="numeric"')}${check('combined', 'Also shift eligible flexible activities', false)}${note('A fixed booking cannot move through this option. Unknown amounts remain unknown.')}`, 'Preview travel change') + b('Replace a booked inter-city service instead', 'go:booked-switch', 'secondary'), 'today', 'Today');
  }
  function switchPreview() {
    const p = e().preview;
    if (p?.kind !== 'switch') return travelSwitch();
    const v = p.data;
    const dur = Number(v.duration);
    const late = Math.max(0, dur - 30);
    const money = raw => `${BigInt(raw).toLocaleString('en-US')} VND`;
    const delta = raw => raw === null ? 'Unknown' : `${raw > 0n ? '+' : ''}${raw.toLocaleString('en-US')} VND`;
    return page('Review time and cost.', 'Compare against the plan and the entered quote separately.', `<div class="line-item"><span>Duration change</span><strong>${dur - 15 >= 0 ? '+' : ''}${dur - 15} min</strong></div><div class="line-item"><span>New cost</span><strong>${v.cost ? money(v.cost) : 'Unknown'}</strong></div><div class="line-item"><span>Compared with plan</span><strong>${delta(v.cost ? BigInt(v.cost) - 150000n : null)}</strong></div><div class="line-item"><span>Compared with real-time quote</span><strong>${delta(v.cost && v.quote ? BigInt(v.cost) - BigInt(v.quote) : null)}</strong></div>${late ? note(`Arrival is ${late} minutes beyond the required 11:30 check-in deadline. The fixed 12:00 booking stays unchanged.`, 'error') : note('Arrival meets the supplied booking buffer in this example.')}${v.combined ? note('Combined shift is unavailable when this segment reaches a fixed booking.', 'error') : ''}${late ? check('keepReview', 'Keep the original booking and apply this travel choice with Needs review', e().choices.keepReview, 'data-switch-review') : ''}${b(e().busy ? 'Saving…' : 'Apply travel change', 'd:apply-switch', 'primary', Boolean(v.combined) || (late > 0 && !e().choices.keepReview) || e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Edit choice', 'go:switch', 'secondary')}`, 'switch', 'Travel choice');
  }
  function bookedSwitch() {
    return page('Replace a booked service.', 'The original reservation remains in your history.', form('booked-switch', `${input('Original booking', 'booking', 'Example inter-city train · 9 Apr, 12:00', 'text', 'readonly')}${input('Replacement service', 'service', 'Example inter-city bus', 'text', 'required')}${input('Departure local date', 'departDate', '2027-04-09', 'date', 'required')}${input('Departure local time', 'departTime', '12:40', 'time', 'required')}${input('Arrival local date', 'arriveDate', '2027-04-09', 'date', 'required')}${input('Arrival local time', 'arriveTime', '14:20', 'time', 'required')}${input('New check-in buffer · minutes', 'buffer', '10', 'number', 'min="0" required')}${note('Departure and arrival use their own city timezones. Transfer-day activities will be rechecked.')}`, 'Preview replacement'), 'switch', 'Travel segment');
  }
  function bookedPreview() {
    const p = e().preview;
    if (p?.kind !== 'booked-switch') return bookedSwitch();
    return page('Review the replacement.', 'This is a booking-link decision, not a provider cancellation.', `${p.rows.map(r => `<div class="line-item"><span>${esc(r[0])}</span><strong>${esc(r[1])}</strong></div>`).join('')}${note('The old booking is retained separately in Needs review. Its original dates and times are unchanged.')}${check('detach', 'Keep the old booking separate; I will handle any provider cancellation myself', e().choices.detach, 'data-detach-booking')}${b(e().busy ? 'Saving…' : 'Apply replacement', 'd:apply-booked-switch', 'primary', !e().choices.detach || e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Keep the current service', 'd:cancel', 'secondary')}`, 'booked-switch', 'Replacement');
  }
  function dates() {
    return page('Give your days a date.', 'Dates materialize the plan; fixed booking instants stay protected.', form('dates', `${input('Trip start date', 'date', s().date || '2027-04-09', 'date', 'required')}${select('Time context to inspect', 'context', [['ordinary', 'Tokyo · ordinary local time'], ['gap', 'New York · local time that does not exist'], ['fold', 'New York · local time occurs twice']], 'ordinary')}${note('The exceptional New York examples are separate supplied time scenarios. No date or UTC instant is invented for undated work.')}`, 'Preview calendar dates'), 'plan', 'Day plan');
  }
  function datePreview() {
    const p = e().preview;
    if (p?.kind !== 'dates') return dates();
    return page('Review calendar dates.', 'Before and after, with protected records kept explicit.', `<div class="line-item"><span>Trip start</span><strong>${esc(p.data.date)}</strong></div><div class="line-item"><span>Local timezone</span><strong>Asia/Tokyo</strong></div>${p.data.choice ? note('Separate America/New_York time example: ' + esc(p.data.choice) + '. Fixed instants remain unchanged.') : ''}${e().bookings.length ? e().bookings.map(x => `<section class="stack"><h3>${esc(x.title)}</h3><p class="quiet small">Original: ${x.date} ${x.time} · fixed reservation kept</p>${select('Decision for this booking', `date-${x.id}`, [['', 'Choose a decision'], ...(x.date === p.data.date ? [['REATTACH_IF_VALID', 'Keep attached where still valid']] : []), ['MOVE_TO_NEEDS_REVIEW', 'Keep original details separate for review']], e().choices[x.id] || '', `data-record-choice="${x.id}"`)}</section>`).join('') : note('No fixed bookings are affected.')}${b(e().busy ? 'Saving…' : 'Apply dates', 'd:apply-dates', 'primary', e().bookings.some(x => !e().choices[x.id]) || e().busy, e().busy ? 'aria-busy="true"' : '')}${b('Edit dates', 'go:dates', 'secondary')}`, 'dates', 'Dates');
  }
  function dstChoice() {
    const gap = e().dateContext === 'gap';
    return page(gap ? 'This local time does not exist.' : 'This local time occurs twice.', 'America/New_York · explicit time resolution', gap ? `${note('14 Mar 2027, 02:30 is inside a daylight-saving gap. Choose the supplied valid alternative; no silent correction is made.', 'error')}${b('Use next valid 03:00 · UTC−04:00', 'd:dst:NEXT_VALID')}${b('Shift by the gap to 03:30 · UTC−04:00', 'd:dst:SHIFT_FORWARD', 'secondary')}` : `${note('7 Nov 2027, 01:30 has two different UTC instants. Fixed-instant bookings will keep their original instant.')}${b('First 01:30 · UTC−04:00 · 05:30Z', 'd:dst:EARLIER')}${b('Second 01:30 · UTC−05:00 · 06:30Z', 'd:dst:LATER', 'secondary')}`, 'dates', 'Date preview');
  }
  function change(a) {
    if (a === 'd:reset-ripple') { if (!guard()) return true; clearRippleDraft(); s().forms['d-ripple'] = {delta:'0'}; rebuildRipple('0'); return true; }
    if (a === 'd:cancel-ripple') { clearRippleDraft(); s().toast = 'Changes cancelled. Your saved schedule is unchanged.'; go('today'); return true; }
    if (a.startsWith('d:reschedule:')) { e().selected = a.slice(13); go('reschedule'); return true; }
    if (a === 'd:apply-reschedule') { const p = e().preview; if (!guard() || p?.kind !== 'reschedule') return true; commit(() => { const item = s().activities.find(x => x.id === p.data.item); if (!item || protectedItem(item)) return; Object.assign(item, {time: p.data.time, duration: Number(p.data.duration), unscheduled: false, needsReview: true}); s().day = item.day; save('Activity time saved. Travel and opening details still need review.'); go('today'); }); return true; }
    if (a.startsWith('d:item:')) { e().selected = a.slice(7); e().targetDayTrip = selected()?.dayTripId || null; go('execution-item'); return true; }
    if (a.startsWith('d:done:')) { if (!guard()) return true; const x = s().activities.find(x => x.id === a.slice(7)); if (x && x.execution !== 'DONE') { x.execution = 'DONE'; save('Activity marked done. Booking details are unchanged.'); } go('today'); return true; }
    if (a === 'd:report') { e().selected = s().activities.find(x => !protectedItem(x) && x.execution !== 'SKIPPED')?.id || ''; e().targetDayTrip = selected()?.dayTripId || null; e().returnScreen = 'today'; go('disruption'); return true; }
    if (a === 'd:apply-ripple' || a === 'd:apply-disruption') { const p = e().preview, kind = a === 'd:apply-ripple' ? 'ripple' : 'disruption'; if (!guard() || p?.kind !== kind || p.model.overflow || (kind === 'ripple' && (e().rippleDraftInvalid || !rippleHasChanges(p))) || unresolved(p).length || (kind === 'disruption' && !p.resolved)) return true; commit(() => { applyRows(p); save('Day updates saved. Original fixed bookings and completed items are unchanged.'); if (kind === 'ripple') clearRippleDraft(); go('today'); }); return true; }

    if (a === 'd:apply-switch') { const p = e().preview; const late = p && Number(p.data.duration) > 30; if (!guard() || p?.kind !== 'switch' || p.data.combined || (late && !e().choices.keepReview)) return true; commit(() => { e().travelChoice = clone(p.data); if (late) { const record = e().bookings.find(x => x.type === 'TRANSIT'); if (record) record.status = 'NEEDS_REVIEW'; }; save('Travel choice saved. The destination booking was not cancelled.'); go('today'); }); return true; }
    if (a === 'd:apply-booked-switch') { if (!guard() || !e().choices.detach || e().preview?.kind !== 'booked-switch') return true; commit(() => { const record = e().bookings.find(x => x.type === 'TRANSIT'); if (record) record.status = 'NEEDS_REVIEW'; e().replacementService = clone(e().preview.data); save('Replacement saved; original booking kept separate for review. No provider cancellation was sent.'); go('bookings'); }); return true; }
    if (a.startsWith('d:dst:')) { e().dstChoice = a.slice(6); startPreview('dates', { date: s().forms['d-dates']?.date || '2027-04-09', context: 'ordinary', choice: e().dstChoice }, 'Review dates.', [], { screen: 'date-preview' }); return true; }
    if (a === 'd:apply-dates') { const p = e().preview; if (!guard('dates') || p?.kind !== 'dates' || e().bookings.some(x => !e().choices[x.id])) return true; commit(() => { s().date = p.data.date; for (const x of e().bookings) if (e().choices[x.id] === 'MOVE_TO_NEEDS_REVIEW') x.status = 'NEEDS_REVIEW'; save('Dates saved. Original booking instants are unchanged.'); go(s().plan ? 'plan' : 'overview'); }, 'dates'); return true; }
    return false;
  }
  function submit(id, v) {
    if (!['reschedule', 'ripple', 'ripple-resolution', 'disruption', 'disruption-resolution', 'switch', 'booked-switch', 'dates'].includes(id)) return false;
    if (!guard(id === 'dates' ? 'dates' : 'trip')) return true;
    if (id === 'reschedule') { const item = selected(), start = minute(v.time), duration = Number(v.duration); if (!item || protectedItem(item) || !Number.isInteger(start) || start < 0 || start >= 1440 || !Number.isInteger(duration) || duration <= 0 || start + duration > 1440) { e().error = 'Choose a valid interval within this local day.'; return true; } if (s().activities.some(x => x.id !== item.id && inScope(x, item) && !x.unscheduled && x.execution !== 'SKIPPED' && start < end(x) && start + duration > minute(x.time))) { e().error = 'This time overlaps another activity or protected booking. Choose another interval.'; return true; } startPreview('reschedule', {...v, item: item.id}, 'Review new time.', [['Activity', item.name], ['Day', `Day ${item.day}`], ['Time', `${v.time} · ${duration} min`]], {screen: 'reschedule-preview'}); }
    if (id === 'ripple') rebuildRipple(v.delta);
    if (id === 'ripple-resolution') updateRippleDecisions(v);
    if (id === 'disruption-resolution') { const p = e().preview; if (!p || p.kind !== 'disruption') { e().error = 'Open a new preview first.'; return true; } changeRows(p, v); }
    if (id === 'disruption') { const x = selected(); if (!x || protectedItem(x) || ['DONE', 'SKIPPED'].includes(x.execution)) { e().error = 'Choose a remaining flexible activity. Fixed bookings are protected.'; return true; } if (x.day !== s().day || x.legId !== api.dayContext().leg.id || (x.dayTripId || null) !== (e().targetDayTrip || null)) { e().error = 'This activity belongs to another day, city visit or return day trip.'; return true; } if (!/^\d+$/.test(v.delay) || Number(v.delay) > 1440) { e().error = 'Enter a delay from 0 to 1440 whole minutes.'; return true; } const data = {...v, item: x.id, anchor: x.id, day: x.day, visit: x.legId, dayTrip: x.dayTripId || null}; const model = calculateRipple({anchor: x.id, delta: v.delay}); startPreview('disruption', data, 'Review recovery.', [], {screen: 'disruption-preview', model, decisions: {}}); }

    if (id === 'switch') { if (!/^\d+$/.test(v.duration) || (v.cost && !/^(0|[1-9]\d*)$/.test(v.cost)) || (v.quote && !/^(0|[1-9]\d*)$/.test(v.quote))) { e().error = 'Use whole minutes and non-negative whole VND amounts. Leave unknown prices empty.'; return true; } startPreview('switch', v, 'Review travel.', [], { screen: 'switch-preview' }); }
    if (id === 'booked-switch') { if (v.arriveDate + v.arriveTime <= v.departDate + v.departTime) { e().error = 'Arrival must follow departure after timezone resolution.'; return true; } startPreview('booked-switch', v, 'Review replacement.', [['Old service', 'Keep original record separate'], ['Replacement', v.service], ['Departure', `${v.departDate} ${v.departTime}`], ['Arrival', `${v.arriveDate} ${v.arriveTime}`], ['New check-in buffer', `${v.buffer} minutes`]], { screen: 'booked-preview' }); }
    if (id === 'dates') { if (s().phase === 'active' || ['completed', 'cancelled', 'archived'].includes(s().phase)) { e().error = 'Calendar rematerialization is unavailable here. Review lawful future boundaries instead.'; return true; } e().dateContext = v.context; e().returnScreen = 'plan'; if (v.context !== 'ordinary') go('dst-choice'); else startPreview('dates', v, 'Review dates.', [], { screen: 'date-preview' }); }
    return true;
  }
  return { renderers: { plan, today, reschedule, 'reschedule-preview': reschedulePreview, 'execution-item': item, ripple, 'ripple-preview': ripplePreview, disruption, 'disruption-preview': disruptionPreview, switch: travelSwitch, 'switch-preview': switchPreview, 'booked-switch': bookedSwitch, 'booked-preview': bookedPreview, dates, 'date-preview': datePreview, 'dst-choice': dstChoice }, change, submit, leaveRipple: clearRippleDraft, control(el) { if (el.matches('[data-live-ripple]')) { if (guard()) rebuildRipple(el.value); return true; } if (el.matches('[data-live-resolution]')) { if (guard()) updateRippleDecisions(s().forms['d-ripple-resolution'] || {}); return true; } if (el.matches('[data-switch-review]')) { e().choices.keepReview = el.checked; return true; } if (el.matches('[data-detach-booking]')) { e().choices.detach = el.checked; return true; } return false; } };
}
