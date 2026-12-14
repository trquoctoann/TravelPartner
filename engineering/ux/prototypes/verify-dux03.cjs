/* Isolated synthetic design contracts + real JSDOM events; no API/native/user evidence. */
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const {JSDOM, VirtualConsole} = require('../../../apps/mobile/node_modules/jsdom');
const html = fs.readFileSync(path.join(__dirname, 'dux-03-review.fragment.html'), 'utf8');
let checks = 0, saved, timers = [], errors = [];
const vc = new VirtualConsole();
vc.on('jsdomError', error => { if (error.type !== 'css parsing') errors.push(error.message); });
const dom = new JSDOM(html, {runScripts: 'dangerously', virtualConsole: vc, beforeParse(w) {
  w.TextEncoder = TextEncoder; w.__TP_DESIGN_TEST__ = true;
  w.setTimeout = fn => { timers.push(fn); return timers.length; };
  w.openai = {widgetState: null, setWidgetState(value) { saved = value; return Promise.resolve(); }};
}});
const w = dom.window, doc = w.document, api = w.__TP_DESIGN_TEST__;
const check = (value, message) => { assert(value, message); checks++; };
const text = () => doc.querySelector('#tp-dux03-app').textContent;
const state = () => api.state, detail = () => api.state.detail;
const flush = () => { const work = timers; timers = []; work.forEach(fn => fn()); };
const render = () => api.render();
const task = value => { const el = doc.querySelector('[data-dux3-task]'); el.value = value; el.dispatchEvent(new w.Event('change', {bubbles: true})); };
const condition = value => { const el = doc.querySelector('[data-dux3-state]'); el.value = value; el.dispatchEvent(new w.Event('change', {bubbles: true})); };
const act = action => { const el = [...doc.querySelectorAll('[data-action]')].find(el => el.dataset.action === action); check(el && !el.disabled, 'Reachable action: ' + action); el.click(); };
const go = screen => { api.change('go:' + screen); render(); };
const field = (name, value) => {
  const el = [...doc.querySelectorAll('#tp-dux03-app [name]')].find(el => el.name === name);
  check(el, 'Visible field: ' + name);
  if (el.type === 'checkbox') el.checked = Boolean(value); else el.value = String(value);
  el.dispatchEvent(new w.Event(el.type === 'checkbox' || el.tagName === 'SELECT' ? 'change' : 'input', {bubbles: true}));
};
const submit = (id, values) => { for (const [name, value] of Object.entries(values)) field(name, value); const f = doc.querySelector(`[data-form="${id}"]`); check(f, 'Reachable form: ' + id); f.dispatchEvent(new w.Event('submit', {bubbles: true, cancelable: true})); };

check(typeof api === 'object' && errors.length === 0, 'Initial render has no script error');
check(Buffer.byteLength(html) < 1024 * 1024, 'Fragment below one MiB');
check(!/<(?:html|head|body)\b|<!doctype/i.test(html), 'Literal fragment, no document wrapper');
check(!/\bfetch\s*\(|XMLHttpRequest|WebSocket|localStorage|sessionStorage|@import/.test(html), 'No network/storage/import execution');
check(!/Tweak|Warm Journeys|Subtle control/.test(html), 'No rejected visual variants or styling knobs');
const frozen = {'dux-01-base.css': '622f53c871b2b90ef0e11c385d9c3a7331525c9d2001d651fb027db5d7f84625', 'dux-01-review.fragment.html': '223390efae4bffefaaa4c4bd76ca629a6030135233f339f7e8ab3ee7ce4d15df', 'dux-01-journeys.js': '33d88b4d09f65a192e4333afe859e86e5176e409f4b2d198ddb930c1ee55cf3d'};
for (const [file, hash] of Object.entries(frozen)) check(crypto.createHash('sha256').update(fs.readFileSync(path.join(__dirname, file))).digest('hex') === hash, 'Frozen accepted bytes: ' + file);

// Create -> essentials -> pairwise comparison -> choose -> real place -> day plan.
task('basics'); go('trips');
check(!doc.querySelector('main [data-action="go:saved"]') && !doc.querySelector('main [data-action="go:profile"]'), 'No duplicate Saved/Profile shortcuts');
act('go:new'); submit('new', {name: 'Spring journey', days: 8, people: 1, currency: 'JPY'});
check(state().activities.length === 0 && detail().bookings.length === 0 && detail().tasks.length === 0, 'New trip has no fabricated arrangements');
act('go:essentials'); submit('essentials', {origin: 'Tokyo', end: 'Kyoto'});
act('go:ideas');
check(doc.querySelectorAll('.idea-card').length === 4, 'N ideas visible; mobile pair is not a domain cap');
act('go:compare'); check(text().includes('Per person / day'), 'Comparison preserves denominators');
check(state().plan === null && state().baseline === null, 'Browse/compare is pure');
go('ideas'); act('idea:scenic'); act('use:scenic'); act('finalize');
check(state().plan.id === 'scenic' && state().baseline === 186000 && state().activities.length === 0 && !state().date, 'Choose creates only relative structure');
go('places'); act('place:sensoji'); act('save:must');
check(state().wishlist.sensoji === 'must' && state().activities.length === 0, 'Must-go is saved, not scheduled');
go('plan'); act('go:add'); act('pick-place'); act('place:sensoji'); submit('schedule', {day: 1, time: '10:00', duration: 90});
check(state().activities.length === 1 && state().screen === 'plan', 'Ordinary place save validates and returns to the day without a separate preview page');
check(state().activities[0].placeId === 'sensoji' && state().activities[0].legId === 'tokyo-a', 'Schedule retains identity and visit');
go('days'); check(doc.querySelectorAll('[data-action^="day:"]').length === 8, 'Every relative day reachable');
act('day:8'); check(state().day === 8, 'Final day selected');

task('routes'); act('idea:scenic'); act('go:route-builder');
submit('d-route-builder',{name:'Independent idea',nights:2,total:'175000'}); act('d:apply-detail'); flush();
check(api.routes[0].name==='Independent idea' && state().plan===null && state().baseline===null,'Candidate edit stays independent of chosen plan and original budget');
api.persist(); const ideaSnapshot=JSON.parse(JSON.stringify(saved)); task('today');
check(api.routes[0].name==='Cities & a mountain stay','Switching walkthrough resets sample fixtures');
check(api.restore(ideaSnapshot) && api.routes[0].name==='Independent idea','Host snapshot restores edited candidate fixture');

// Per-record structural decisions, immutable budget, stale basis and repeat protection.
task('bookings'); const originalBookings = JSON.stringify(detail().bookings), baseline = state().baseline;
go('edit'); submit('edit', {nights: 2});
check(state().screen === 'impact' && detail().preview.records.length === 3, 'Structural impact lists each protected record');
check(doc.querySelector('[data-action="d:apply-detail"]').disabled, 'Apply blocked until every record decision');
for (const record of detail().bookings) field('decision-' + record.id, 'MOVE_TO_NEEDS_REVIEW');
const saves = detail().saves; act('d:apply-detail');
check(doc.querySelector('[data-action="d:apply-detail"]').disabled && doc.querySelector('[aria-busy="true"]'), 'Busy prevents repeat and stays explicit');
api.change('d:apply-detail'); flush();
check(detail().saves === saves + 1 && state().baseline === baseline, 'One apply, immutable original budget');
check(detail().bookings.every(x => x.status === 'NEEDS_REVIEW'), 'All record decisions applied');
check(JSON.parse(originalBookings).every(old => detail().bookings.find(x => x.id === old.id).time === old.time), 'Booking source times retained');

// Dates and DST choices are supplied UI examples, not a second temporal engine.
task('dates'); submit('d-dates', {date: '2027-04-10', context: 'fold'});
check(text().includes('05:30Z') && text().includes('06:30Z'), 'Fold choices show distinct instants');
act('d:dst:LATER'); check(text().includes('LATER'), 'Chosen fold resolution remains visible');
for (const bk of detail().bookings) field('date-' + bk.id, 'MOVE_TO_NEEDS_REVIEW');
act('d:apply-dates'); flush(); check(state().date === '2027-04-10' && detail().bookings[0].time === '13:30', 'Dates do not rewrite fixed bookings');
task('dates'); submit('d-dates', {date: '2027-03-14', context: 'gap'});
check(text().includes('03:00') && text().includes('03:30'), 'Gap choices explicit');

// Ripple: per-item red decisions; fixed, pinned, done and cross-scope protected.
task('today'); const fixed = JSON.stringify(state().activities[2]);
state().activities.push({id:'other-visit',name:'Other stay',day:1,legId:'tokyo-b',time:'11:40',duration:40,fixed:false});
state().activities.push({id:'pinned',name:'Pinned work',day:1,legId:'tokyo-a',time:'18:00',duration:30,pinned:true});
act('d:item:walk'); act('go:ripple'); submit('d-ripple', {delta: 60});
check(doc.querySelector('[data-action="d:apply-ripple"]').disabled, 'Red blocks unresolved shift');
submit('d-ripple-resolution', {'resolution.walk':'SHORTEN','duration.walk':60});
check(!doc.querySelector('[data-action="d:apply-ripple"]').disabled, 'Shortening recalculates collision');
condition('offline'); act('d:apply-ripple'); flush();
check(state().activities.find(x=>x.id==='walk').time === '12:30' && state().activities.find(x=>x.id==='walk').duration === 60, 'Offline shift applies selected timing');
check(JSON.stringify(state().activities.find(x=>x.id==='museum')) === fixed, 'Fixed source activity unchanged');
check(state().activities.find(x=>x.id==='other-visit').time === '11:40' && state().activities.find(x=>x.id==='pinned').time === '18:00', 'Other visit and pinned work unchanged');
check(state().pending && !text().includes('All changes synced'), 'Local save does not imply acknowledgment');
const savedShift = JSON.stringify(state().activities), shiftSaves = detail().saves;
act('d:item:walk'); act('go:ripple'); submit('d-ripple', {delta:10}); act('d:reset-ripple');
check(state().screen === 'ripple' && doc.querySelector('[name="delta"]').value === '0', 'Reset stays in the delay editor');
api.change('d:apply-ripple'); flush();
check(detail().saves === shiftSaves && JSON.stringify(state().activities) === savedShift, 'Reset/zero-change apply cannot overwrite an earlier saved adjustment');
act('d:cancel-ripple');
check(state().screen === 'today' && state().pending && JSON.stringify(state().activities) === savedShift, 'Cancel preserves earlier saved timing and pending state');
task('today'); act('d:item:walk'); act('go:ripple'); submit('d-ripple', {delta:60});
submit('d-ripple-resolution', {'resolution.walk':'SKIP_TO_BACKUP','backup.walk':true});
check(state().activities.find(x=>x.id==='walk').execution !== 'SKIPPED', 'Skip remains a proposal before Save changes');
act('d:apply-ripple'); api.change('d:apply-ripple'); flush();
check(detail().saves === 1 && state().activities.find(x=>x.id==='walk').execution === 'SKIPPED' && state().wishlist.ueno === 'backup', 'One Save marks skip and returns the place to Backup only on explicit choice');
check(JSON.stringify(state().activities.find(x=>x.id==='museum')) === fixed && state().screen === 'today', 'Skipped flexible activity keeps the fixed booking and returns to Today');

task('today'); state().activities.find(x=>x.id==='walk').time='23:30'; act('d:item:walk'); act('go:ripple'); submit('d-ripple', {delta:60});
check(text().includes('23:59') && doc.querySelector('[data-action="d:apply-ripple"]').disabled, 'Cross-day shift cannot silently clamp');
check(state().activities.find(x=>x.id==='walk').time==='23:30', 'Overflow proposal leaves original intact');
task('today'); act('d:item:cafe'); act('go:ripple'); submit('d-ripple',{delta:180});
check(new Set(detail().preview.model.reds.map(r=>r.item)).size === 2,'Multiple red activities appear');
check([...doc.querySelectorAll('[name^="resolution."]')].every(el=>el.value===''), 'A new preview cannot reuse previous per-item decisions');
submit('d-ripple-resolution',{'resolution.cafe':'KEEP_NEEDS_REVIEW','resolution.walk':''});
check(doc.querySelector('[data-action="d:apply-ripple"]').disabled && !detail().preview.decisions?.walk, 'One acknowledgment cannot cover another affected activity');
submit('d-ripple-resolution',{'resolution.cafe':'KEEP_NEEDS_REVIEW','resolution.walk':'KEEP_NEEDS_REVIEW'});
act('d:apply-ripple'); flush();
check(state().activities.find(x=>x.id==='cafe').needsReview && state().activities.find(x=>x.id==='walk').needsReview, 'Acknowledgments recorded separately for both activities');

// Disruption delay actually shifts remaining flexible work, never protected records.
task('today'); act('d:item:walk'); act('go:disruption'); submit('d-disruption',{trigger:'DELAY',delay:60,location:'none'});
check(detail().preview.model.shifted[0].newStart === 750, 'Delay included in proposal');
submit('d-disruption-resolution',{'resolution.walk':'SHORTEN','duration.walk':60,'day.walk':2});
act('d:apply-disruption'); flush();
check(state().activities.find(x=>x.id==='walk').time==='12:30', 'Delay applied as shown');
task('today'); act('d:item:walk'); act('go:disruption'); submit('d-disruption',{trigger:'PLACE_CLOSED',delay:0,location:'fallback'});
check(![...doc.querySelector('[name="resolution.walk"]').options].some(x=>x.value==='SHORTEN'), 'Closed place cannot be reopened by shortening');
submit('d-disruption-resolution',{'resolution.walk':'SKIP_TO_BACKUP','backup.walk':true}); act('d:apply-disruption'); flush();
check(state().activities.find(x=>x.id==='walk').execution==='SKIPPED' && state().wishlist.ueno==='backup', 'Skip and explicit Backup choice applied');
task('today'); act('d:item:walk'); act('go:disruption'); submit('d-disruption',{trigger:'BAD_WEATHER',delay:0,location:'fallback'});
submit('d-disruption-resolution',{'resolution.walk':'DEFER_TO_DAY','day.walk':2}); act('d:apply-disruption'); flush();
check(state().activities.find(x=>x.id==='walk').unscheduled && state().activities.find(x=>x.id==='walk').day===2,'Deferred item keeps explicit unscheduled state');
go('plan'); act('go:days'); act('day:2'); act('d:reschedule:walk'); submit('d-reschedule',{time:'10:00',duration:60}); act('d:apply-reschedule'); flush();
check(!state().activities.find(x=>x.id==='walk').unscheduled && state().activities.find(x=>x.id==='walk').time==='10:00' && state().day===2,'Deferred work can be found, timed and returned to its day');
task('today'); state().activities[1].dayTripId='different-day-trip'; go('disruption'); submit('d-disruption',{trigger:'DELAY',delay:10,location:'fallback'});
check(text().includes('another day, city visit or return day trip') && !detail().preview, 'Wrong day-trip scope rejected before preview');

// Travel: plan vs quote; buffer breach; booking replacement is a separate decision.
task('transport'); submit('d-switch',{mode:'BUS',duration:40,cost:'20000',quote:'350000'});
check(text().includes('−130,000') || text().includes('-130,000'), 'Plan cost delta exact');
check(text().includes('-330,000') && text().includes('10 minutes'), 'Quote delta and check-in breach separate');
field('keepReview', true); act('d:apply-switch'); flush();
check(detail().bookings.find(x=>x.id==='train').status==='NEEDS_REVIEW', 'Late travel keeps original destination booking for review');
check(detail().bookings.find(x=>x.id==='museum').status==='ACTIVE', 'Unrelated booking untouched');
go('booked-switch'); submit('d-booked-switch',{service:'Replacement bus',departDate:'2027-04-09',departTime:'12:40',arriveDate:'2027-04-09',arriveTime:'14:20',buffer:10});
check(doc.querySelector('[data-action="d:apply-booked-switch"]').disabled,'Booked replacement requires explicit old-record choice');
field('detach',true); act('d:apply-booked-switch'); flush();
check(detail().replacementService.service==='Replacement bus' && detail().bookings.find(x=>x.id==='train').time==='12:00', 'Replacement retains original service history');

// Stale preview survives offline, blocks trip writes, checklist remains independent.
task('today'); act('d:item:walk'); act('go:ripple'); submit('d-ripple',{delta:10});
const proposal = JSON.stringify(detail().preview.data); condition('conflict'); condition('offline');
check(state().conflict,'Going offline does not clear a conflict');
go('conflict'); check(doc.querySelector('[data-action="d:refresh-preview"]').disabled,'Fresh authoritative preview requires connection');
go('checklist'); act('d:new-task'); submit('d-task',{title:'Unrelated task',status:'TODO'});
check(detail().tasks.some(t=>t.title==='Unrelated task') && state().conflict,'Checklist save independent of trip conflict');
condition('normal'); go('conflict'); act('d:refresh-preview');
check(!state().conflict && JSON.stringify(detail().preview.data)===proposal && Object.keys(detail().choices).length===0,'Refresh preserves draft, clears obsolete decisions');

// Lifecycle, terminal protection and exact restoration; no automatic checklist completion.
task('lifecycle'); const openTasks = JSON.stringify(detail().tasks); act('d:lifecycle:complete'); act('d:confirm-lifecycle');
check(state().phase==='completed' && JSON.stringify(detail().tasks)===openTasks,'Completion retains incomplete tasks');
go('bookings'); check(doc.querySelector('[data-action="d:new-booking"]').disabled,'Terminal trip read-only');
go('lifecycle'); act('d:lifecycle:archive'); act('d:confirm-lifecycle');
check(state().phase==='archived' && detail().archivePrevious==='completed','Archive stores exact prior status');
act('d:lifecycle:restore'); act('d:confirm-lifecycle'); check(state().phase==='completed','Restore does not reactivate terminal trip');
task('bookings'); condition('unanchored'); go('lifecycle'); check(doc.querySelector('[data-action="d:lifecycle:activate"]').disabled,'Unanchored activation waits for authoritative clock');
task('today'); condition('unanchored'); check(text().includes('can still use'),'Unanchored Today remains usable');

// Forms preserve typing/unchecked state without destroying DOM focus on every input.
task('checklist'); go('trip-settings'); const originalInput = doc.querySelector('[name="travel"]'); field('travel',120);
check(originalInput === doc.querySelector('[name="travel"]'),'Typing does not replace focused field');
field('peak',false); go('more'); go('trip-settings'); check(!doc.querySelector('[name="peak"]').checked,'Unchecked draft survives navigation');
submit('d-settings',{travel:120,density:4,peak:false,meal:true}); check(detail().longTravel===120 && detail().peak===false,'Valid settings save retains unchecked preference');
task('bookings'); act('d:new-booking'); submit('d-booking',{title:'Overnight train',type:'TRANSIT',date:'2027-04-09',time:'23:00',outDate:'2027-04-10',end:'06:00',cost:'12000',hard:true});
act('d:apply-detail'); flush(); check(detail().bookings.find(x=>x.title==='Overnight train').outDate==='2027-04-10','Overnight record retains explicit arrival date');
task('checklist'); act('d:new-task'); submit('d-task',{title:'<strong>Plain task title</strong>',status:'TODO'});
check(!doc.querySelector('.action-row strong strong') && text().includes('<strong>Plain task title</strong>'),'Typed names stay text rather than injecting interface markup');

// R1.3 design only: exact minor units, FX scale, linked commitments, file states and reminders.
task('later'); go('expense'); submit('d-expense',{title:'Admission',currency:'JPY',amount:'1000',booking:'museum'});
act('d:apply-expense'); flush(); check(detail().expenses[0].tripMinor==='1000' && state().baseline===186000,'Linked actual preserves baseline');
check(text().includes('¥186,000'),'Partial linked payment not double-counted in forecast');
state().currency='USD'; go('expense'); submit('d-expense',{title:'Cash',currency:'JPY',amount:'1000',rate:'0.01',booking:''});
check(detail().preview.tripMinor==='1000' && text().includes('$10.00'),'FX includes target currency exponent');
act('d:apply-expense'); flush();
go('expense'); submit('d-expense',{title:'Large exact amount',currency:'USD',amount:'9007199254740993.01',booking:''});
check(detail().preview.tripMinor==='900719925474099301','Canonical amount beyond Number safe range stays exact');
go('documents'); act('d:document:ticket'); condition('offline');
check(doc.querySelector('[data-action="d:save-document"]').disabled,'Metadata availability does not imply file is offline');
condition('normal'); act('d:save-document'); condition('offline'); act('d:open-document');
check(state().screen==='document-view' && text().includes('Synthetic document preview'),'Saved-file branch has a real returnable screen');
go('document-form'); submit('d-document',{title:'Large file',category:'TICKET',file:'oversized'});
check(text().includes('10 MB') && doc.querySelector('[name="title"]').value==='Large file','File rejection preserves metadata draft');
go('reminder-form'); submit('d-reminder',{title:'Bring ticket',date:'2027-04-09',time:'09:00',zone:'Asia/Tokyo',task:'ticket'});
go('checklist'); act('d:task:ticket'); submit('d-task',{title:'Keep ticket',status:'DONE'});
check(detail().reminders[0].stopped,'Task completion stops linked future request');
task('bookings'); go('documents'); check(state().screen==='more','R1.3 surface not exposed by R1.2 branch');

// Lock retains synthetic state, revocation/signout remove it before any protected DOM.
task('today'); const retained=JSON.stringify(state().activities); condition('locked');
check(!text().includes('Museum') && !doc.querySelector('.nav-wrap'),'Locked gate hides trip and navigation');
act('d:unlock'); check(JSON.stringify(state().activities)===retained,'Unlock retains temporary-lock data');
condition('revoked'); check(state().activities.length===0 && detail().bookings.length===0 && !text().includes('Museum'),'Revocation resets model before gate render');
act('d:unlock'); check(state().plan===null,'Revoked session cannot restore earlier plan by unlock');

// A pending timer cannot apply an old preview after switching to a different sample.
task('today'); act('d:item:walk'); act('go:ripple'); submit('d-ripple',{delta:10}); act('d:apply-ripple'); task('bookings'); flush();
check(state().activities.length===0 && !detail().preview,'Abandoned busy callback cannot mutate the new case');
api.persist(); check(saved.privateContent?.schema==='tp-dux03-v1','Versioned host snapshot');
check(api.restore(saved) && detail().busy===false,'Restored snapshot cannot remain stuck Saving');

// Audit every renderer in a populated design context, including action destinations.
task('later');
const code = ['core','details','preparation','execution','recovery'].map(n=>fs.readFileSync(path.join(__dirname,`dux-03-${n}.js`),'utf8')).join('\n');
const direct = [...code.matchAll(/(?:a|action) === '([^']+)'/g)].map(x=>x[1]);
const keys = new Set([...code.matchAll(/key === '([^']+)'/g)].map(x=>x[1]));
const prefixes = [...code.matchAll(/(?:a|action)\.startsWith\('([^']+)'\)/g)].map(x=>x[1]);
const audited = [];
for (const name of Object.keys(api.renderers)) {
  state().screen=name; render();
  check(doc.querySelector('main') && doc.querySelector('h1'), 'Renderer has meaningful content: '+name);
  check(!doc.querySelector('button button, button input, button select, a button'), 'No nested interactive controls: '+name);
  for (const el of doc.querySelectorAll('#tp-dux03-app [data-action]')) {
    const action=el.dataset.action;
    if (/^(go|nav):/.test(action)) check(api.renderers[action.split(':')[1]], 'Navigation destination exists: '+action);
    else check(direct.includes(action) || prefixes.some(p=>action.startsWith(p)) || keys.has(action.split(':')[0]),'Action has a dispatch branch: '+action);
  }
  audited.push(name);
}
check(errors.length===0,'All interactions/renderers have no runtime errors: '+errors.join('; '));
const matrix = JSON.parse(fs.readFileSync(path.join(__dirname,'../dux-03-screen-matrix.json'),'utf8'));
check(JSON.stringify(matrix.screens.map(x=>x.renderer).sort()) === JSON.stringify(audited.sort()), 'Machine inventory exactly matches registered renderers');
for (const row of matrix.screens) check(row.family && row.flow && row.visible_contract && row.states.includes('offline'), 'Required screen contract: ' + row.renderer);
console.log(JSON.stringify({checks,renderers:audited.length,tasks:api.details.tasks.length,bytes:Buffer.byteLength(html),runtimeErrors:errors.length,evidence:'Synthetic source and JSDOM only; no pixel/native/user validation'},null,2));
dom.window.close();
