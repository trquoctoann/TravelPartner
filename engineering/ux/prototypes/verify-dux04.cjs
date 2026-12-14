/* DUX-04 accessibility/interaction source and DOM checks, never a user/native pass. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {JSDOM,VirtualConsole}=require('../../../apps/mobile/node_modules/jsdom');
const source=fs.readFileSync(path.join(__dirname,'dux-03-review.fragment.html'),'utf8');
const errors=[],vc=new VirtualConsole();vc.on('jsdomError',e=>{if(e.type!=='css parsing')errors.push(e.message);});
const dom=new JSDOM(source,{runScripts:'dangerously',virtualConsole:vc,beforeParse(w){w.TextEncoder=TextEncoder;w.__TP_DESIGN_TEST__=true;w.openai={setWidgetState:()=>Promise.resolve()};}});
const w=dom.window,d=w.document,api=w.__TP_DESIGN_TEST__;let checks=0;
function check(ok,message){assert(ok,message);checks++;}
function task(name){api.details.loadTask(name);api.render();}
function act(action){const el=[...d.querySelectorAll('#tp-dux03-app [data-action]')].find(x=>x.dataset.action===action);check(el&&!el.disabled,'Reachable '+action);el.focus();el.click();}
function change(el,value){if(el.type==='checkbox')el.checked=value;else el.value=value;el.dispatchEvent(new w.Event('change',{bubbles:true}));}
task('dates');api.submit('d-dates',{date:'2027-04-10',context:'ordinary'});api.render();
let el=d.querySelector('[data-record-choice="museum"]');el.focus();change(el,'MOVE_TO_NEEDS_REVIEW');
check(d.activeElement?.getAttribute('data-record-choice')==='museum','Choice refresh retains keyboard focus');
check(d.querySelector('[role="status"][aria-live="polite"]')?.textContent,'Live region announces the current screen/action');
task('places');act('place:sensoji');act('save:must');
check(d.activeElement?.dataset.action==='save:must','Saving keeps focus on the same action');
api.change('go:overview');api.render();
check(d.querySelector('main').textContent.includes('Cities & a mountain stay'),'Overview names the chosen idea, not just its city path');
api.change('go:ideas');api.render();
const chosen=[...d.querySelectorAll('.idea-card')].find(el=>el.textContent.includes('Cities & a mountain stay'));
check(chosen?.textContent.includes('Current route'),'The matching idea has the same Chosen identity');
const retainedPlan=api.state.plan;api.state.plan=null;api.state.phase='archived';api.state.screen='overview';api.render();
check(d.querySelector('main').textContent.includes('No chosen route'),'An archived Exploring trip cannot invent a chosen candidate');
api.state.plan=retainedPlan;api.state.phase='planning';
api.change('go:place');api.render();
act('begin-schedule');
check(d.querySelector('#tp-dux03-app').contains(d.activeElement),'Navigation returns focus to a visible product control');
task('today');api.change('nav:places');api.render();act('place:sensoji');act('save:must');
check(api.state.wishlist.sensoji==='must'&&api.state.pending,'Visible Active-trip save action works rather than refusing silently');
task('checklist');api.change('go:trip-settings');api.render();
api.submit('d-settings',{travel:'5',density:'5',peak:true,meal:true});api.render();
const alert=d.querySelector('[role="alert"]');
check(alert?.id&&d.querySelector('form')?.getAttribute('aria-describedby')?.split(' ').includes(alert.id),'Validation error associated with the form');
check(d.querySelector('[name="travel"]').value==='5','Invalid entry is kept for correction');
task('places');api.state.day=2;api.change('go:plan');api.change('go:add');api.change('pick-place');api.render();
check(d.querySelector('[data-action="filter:must"]')&&d.querySelector('[data-action="category:Culture"]'),'Place picker combines normal categories and Must-go');
act('place:sensoji');
check(api.state.screen==='schedule'&&api.state.schedule.day===2,'Plan selection opens scheduling directly on the current day');
check(d.querySelector('[name="day"]').type==='hidden'&&!d.querySelector('select[name="day"]'),'Plan entry does not ask the selected day again');
api.submit('schedule',{day:'1',time:'10:00',duration:'90'});api.render();
check(api.state.screen==='schedule'&&!api.state.draft,'A tampered Plan-day input cannot move the visit to another day silently');
api.submit('schedule',{day:'2',time:'10:00',duration:'90'});api.render();
check(api.state.activities[0]?.day===2&&api.state.screen==='plan','A valid ordinary visit saves directly to the retained day after checks');
api.submit('schedule',{day:'2',time:'10:00',duration:'90'});api.render();check(api.state.activities.length===1,'A stale duplicate submit from the retired form cannot create another visit');
task('places');api.state.day=2;api.change('go:plan');api.change('go:add');api.change('pick-place');api.state.includeDayTrips=true;api.render();
act('place:nikko');check(api.state.screen==='daytrip'&&d.querySelector('[name="day"]').type==='hidden','Plan out-of-city branch retains its day while asking required return-travel facts');
api.submit('daytrip',{legId:'tokyo-a',day:'1',depart:'07:30',return:'19:00',travel:'240',feasible:'on'});api.render();
check(api.state.screen==='daytrip'&&!api.state.tripDraft,'A return-day-trip form cannot silently move Plan Day 2 to Day 1');
api.submit('daytrip',{legId:'tokyo-a',day:'2',depart:'07:30',return:'19:00',travel:'240',feasible:'on'});api.render();
check(api.state.screen==='schedule'&&api.state.schedule.day===2,'Valid return travel converges on the same selected-day time form');
task('places');api.state.plan=JSON.parse(JSON.stringify(api.routes.find(r=>r.id==='return')));api.state.day=6;
api.change('go:plan');api.change('go:add');api.change('pick-place');api.render();act('place:sensoji');
api.submit('schedule',{day:'6',time:'10:00',duration:'90'});api.render();
check(api.state.activities[0]?.day===6&&api.state.activities[0]?.legId==='tokyo-b','Fast Plan save preserves the second visit identity for a repeated city');
task('today');act('d:item:walk');act('go:ripple');
check(d.querySelector('[data-action="d:apply-ripple"]').disabled,'Opening a zero-minute draft cannot write an unchanged schedule');
change(d.querySelector('[name="delta"]'),'60');
check(d.querySelector('[data-live-ripple]')&&d.querySelector('[data-action="d:apply-ripple"]')&&!d.querySelector('[data-form="d-ripple"] button[type="submit"]'),'Delay input and impact share one workspace without a Preview click');
change(d.querySelector('[name="resolution.walk"]'),'SHORTEN');
check(!d.querySelector('[data-action="d:apply-ripple"]').disabled&&!d.querySelector('[data-form="d-ripple-resolution"] button[type="submit"]'),'A valid per-item choice updates the preview without Update decisions');
change(d.querySelector('[name="duration.walk"]'),'0');check(d.querySelector('[data-action="d:apply-ripple"]').disabled,'Invalid live choice cannot apply a previously valid preview');
change(d.querySelector('[name="duration.walk"]'),'60');check(!d.querySelector('[data-action="d:apply-ripple"]').disabled&&api.state.activities.find(x=>x.id==='walk').duration===90,'Restored decision recomputes from original data without changing the schedule');
change(d.querySelector('[name="resolution.walk"]'),'');
check(d.querySelector('[data-action="d:apply-ripple"]').disabled,'Clearing a decision undoes shortening and blocks the unresolved draft');
change(d.querySelector('[name="resolution.walk"]'),'SKIP_TO_BACKUP');
check(!d.querySelector('[data-action="d:apply-ripple"]').disabled&&!api.state.activities.find(x=>x.id==='walk').unscheduled,'Skipping is a draft choice, not an immediate schedule write');
const originalDay=JSON.stringify(api.state.activities),originalSaves=api.state.detail.saves;
act('d:reset-ripple');
check(api.state.screen==='ripple'&&d.querySelector('[name="delta"]').value==='0'&&d.querySelector('[data-action="d:apply-ripple"]').disabled,'Reset stays in the workspace and clears delay/decisions');
check(JSON.stringify(api.state.activities)===originalDay&&api.state.detail.saves===originalSaves,'Reset preserves all saved activities and writes nothing');
act('d:cancel-ripple');
check(api.state.screen==='today'&&api.state.detail.preview===null&&!api.state.forms['d-ripple']&&api.state.detail.saves===originalSaves,'Cancel returns to Today with no saved draft or write');
act('d:item:walk');act('go:ripple');change(d.querySelector('[name="delta"]'),'60');change(d.querySelector('[name="resolution.walk"]'),'SHORTEN');act('go:today');
check(api.state.detail.preview===null&&!api.state.forms['d-ripple-resolution']&&JSON.stringify(api.state.activities)===originalDay,'Back leaves no stale delay choice and retains the saved day');
task('recovery');
check(d.querySelectorAll('.action-row').length===3,'Recovery lists distinct head/dependent/independent sample changes');
act('d:queued-change:travel');check(d.querySelector('main').textContent.includes('depends on the earlier')&&!d.querySelector('[data-action^="d:apply"]'),'Dependent change explains why it waits and cannot force Apply');
api.change('go:discard');api.render();act('d:discard-draft');
check(api.state.detail.changeQueue.length===2&&api.state.detail.changeQueue.find(x=>x.id==='travel').status.includes('Needs review'),'Discard removes only the identified head draft; dependent intent stays for revalidation');
api.change('go:sync');api.render();act('d:queued-change:task');act('go:checklist');
check(api.state.screen==='checklist','Independent checklist remains reachable after queue recovery');
task('later');
for(const screen of Object.keys(api.renderers)){
 api.state.screen=screen;api.render();
 for(const control of d.querySelectorAll('#tp-dux03-app button,#tp-dux03-app input,#tp-dux03-app select')){
  check(Boolean(control.getAttribute('aria-label')||control.textContent.trim()||control.closest('label')?.textContent.trim()),'Accessible name: '+screen+' '+control.outerHTML.slice(0,110));
 }
 check(d.querySelectorAll('#tp-dux03-app nav').length<=1,'Single navigation landmark '+screen);
}
check(!d.querySelector('[tabindex]'),'No synthetic tab order');
check(errors.length===0,'No runtime errors: '+errors.join('; '));
console.log(JSON.stringify({checks,evidence:'DOM/source only; participant, browser pixels, native focus/TalkBack and scaled bounds are separate receipts'},null,2));
dom.window.close();
