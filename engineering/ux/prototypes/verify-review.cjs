/* Design-state verification only. This is not a DOM, usability or native test. */
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'dux-01-journeys.js'),'utf8').replace('__TP_WIREFRAME_DEFAULT__','false');
const handlers={};let saved;let writes=0;let markup='';let renderedForms=[];
const app={get innerHTML(){return markup;},set innerHTML(value){writes++;markup=value;},querySelectorAll(){return renderedForms;},insertAdjacentHTML(position,value){this.innerHTML=value+this.innerHTML;}};
const root={addEventListener(type,handler){handlers[type]=handler;},querySelectorAll(){return [];},querySelector(){return {value:''};}};
const elements={'tp-dux02':root,'tp-dux02-app':app,'tp-dux02-phone':{style:{setProperty(){}},classList:{toggle(){}}},'tp-dux02-caption':{textContent:''}};
const context={document:{getElementById(id){assert(elements[id],id);return elements[id];}},FormData:class {constructor(form){this.form=form;}entries(){return Object.entries(this.form.values)[Symbol.iterator]();}},Intl,Date,console,TextEncoder,__TP_DESIGN_TEST__:true,openai:{widgetState:null,setWidgetState(snapshot){saved=snapshot;return Promise.resolve();}},addEventListener(){}};
vm.runInNewContext(source,context);
const api=context.__TP_DESIGN_TEST__;
let count=0;
const check=(condition,message)=>{assert(condition,message);count++;};
const act=action=>{api.change(action);api.render();};
const form=(id,data)=>{api.submit(id,data);api.render();};
const reset=phase=>{api.preview.network='normal';api.scenario(phase);api.render();};
const eventChange=(attribute,value,extra={})=>{handlers.change({target:{value,checked:extra.checked,dataset:extra.dataset||{},matches(selector){return selector===attribute;}}});};

reset('exploring');act('go:trips');
check(!app.innerHTML.includes('go:saved')&&!app.innerHTML.includes('go:profile'),'Trips has no duplicate body Saved/Profile shortcuts');
check(app.innerHTML.includes('nav:saved')&&app.innerHTML.includes('nav:profile'),'Global Saved/Profile remain in navigation');
act('go:overview');
for(const text of ['Dates not set','8 days','1 traveler','Starts in','Ends in','Current estimate','Original budget'])check(app.innerHTML.includes(text),'Overview shows '+text);
check(!app.innerHTML.includes('Offline & sync')&&(app.innerHTML.match(/class="sync/g)||[]).length===1,'Overview uses one quiet sync status, without a feature button');
act('go:ideas');
check((app.innerHTML.match(/class="idea-card"/g)||[]).length===4,'More than two ideas are retained and visible');
eventChange('[data-pair]','',{checked:false,dataset:{pair:'scenic'}});
eventChange('[data-pair]','',{checked:true,dataset:{pair:'return'}});
check(api.state.pair.join(',')==='direct,return','Any pair can be selected among four ideas');
act('go:compare');check(app.innerHTML.includes('Back to Tokyo')&&app.innerHTML.includes('Two cities, fewer moves'),'Comparison renders the actual selected pair');
eventChange('[data-compare-slot]','longer',{dataset:{compareSlot:'1'}});
check(api.state.pair[1]==='longer'&&app.innerHTML.includes('416,000'),'Comparison slot replacement updates the selected data');
for(const label of ['Group total','Per person / day','Inter-city travel','Visa / documents'])check(app.innerHTML.includes(label),'Fair comparison includes '+label);
check(api.state.plan===null&&api.state.baseline===null,'Browsing and comparing does not choose a plan or baseline');
act('idea:longer');act('use:longer');check(app.innerHTML.includes('8 → 10 days')&&app.innerHTML.includes('1 → 2 travelers'),'Inline confirmation shows duration and traveler deltas');
check(!app.innerHTML.includes('Review this route'),'Redundant route-review action removed');
act('cancel-confirm');check(api.state.plan===null,'Cancelling inline confirmation is pure');
act('use:longer');act('finalize');
check(api.state.plan.id==='longer'&&api.state.days===10&&api.state.people===2,'Initial confirmation adopts selected assumptions');
check(api.state.activities.length===0&&!api.state.hotel&&!api.state.date,'Finalization creates no activity, hotel or calendar date');
check(api.state.baseline===416000,'First complete estimate establishes original budget');
act('go:days');check((app.innerHTML.match(/data-action="day:/g)||[]).length===10,'All ten days reachable in grouped selector');
act('day:10');check(api.state.day===10&&app.innerHTML.includes('Day 10 of 10'),'Last day selectable without four-day pagination');

reset('planning');const before=JSON.stringify(api.state.plan);act('idea:direct');act('go:compare');
check(JSON.stringify(api.state.plan)===before&&api.state.phase==='planning','Ideas remain independent of current chosen plan');
act('return-exploring');check(!api.state.needsReview&&JSON.stringify(api.state.plan)===before,'Returning to Exploring preserves plan without marking bookings for review');
act('go:plan');check(!app.innerHTML.includes('data-action="go:add"'),'Reference plan is read-only');
act('idea:scenic');act('use:scenic');act('resume');check(api.state.phase==='planning'&&!api.state.needsReview&&api.state.hotel,'Same projection resumes without parking or duplicating bookings');
act('return-exploring');act('idea:direct');act('use:direct');act('route-impact');act('apply-impact');
check(api.state.plan.id==='scenic','Hard booking impact requires an explicit decision');
api.state.decision=true;act('apply-impact');check(api.state.plan.id==='direct'&&api.state.hotel&&api.state.needsReview,'Changed route retains original booking in review');
check(api.state.baseline===186000,'Re-finalization keeps original budget immutable');

reset('planning');act('go:add');act('pick-place');
check(app.innerHTML.includes('Choose a place.')&&app.innerHTML.includes('Sensō-ji'),'Add-to-day opens a real place picker');
act('place:sensoji');act('begin-schedule');check(api.state.screen==='schedule','Place selection precedes time form');
form('schedule',{day:'1',time:'10:00',duration:'90'});
check(api.state.draft.placeId==='sensoji'&&api.state.draft.legId==='tokyo-a','Schedule draft retains place and visit identity');
act('apply-activity');check(api.state.activities[0].placeId==='sensoji'&&app.innerHTML.includes('Linked place'),'Applied activity is a linked place, not just a name/time');
form('rest',{name:'Free time / rest',time:'10:30',duration:'30'});
check(api.conflicts(api.state.draft).length===1&&app.innerHTML.includes('disabled'),'Overlap blocks adding another activity');
act('apply-activity');check(api.state.activities.length===1,'Blocked preview cannot apply');
act('cancel-activity');form('rest',{name:'Rest',time:'12:00',duration:'60'});act('apply-activity');
check(api.state.activities[1].kind==='rest'&&!api.state.activities[1].placeId,'Free/rest creates no fake place');
form('tour',{name:'Booked city tour',pickup:'Station exit',stops:'Stop A, Stop B',meal:'on',time:'14:00',duration:'120'});act('apply-activity');
const fixed=api.state.activities[2];act('remove:'+fixed.id);check(api.state.activities.length===3&&fixed.fixed&&fixed.pickup==='Station exit','Fixed tour pickup stays protected');
const first=api.state.activities[0];act('remove:'+first.id);check(api.state.wishlist.sensoji==='backup'&&!api.state.activities.some(a=>a.id===first.id),'Removed place activity returns to Backup');
act('go:places');check(!app.innerHTML.includes('route ideas')&&!app.innerHTML.includes('go:ideas'),'Places has no route-ideas shortcut');
check(app.innerHTML.includes('Discover')&&app.innerHTML.includes('Saved for this trip'),'Discover and trip wishlist have distinct roles');
form('manual',{name:'Senso-ji',city:'Tokyo',address:'Asakusa',source:''});check(api.state.screen==='duplicate','Similar nearby manual entry shows possible duplicate');
act('use-existing');check(api.state.placeId==='sensoji','Duplicate can reuse existing place identity');
form('manual',{name:'My quiet café',city:'Tokyo',address:'Private address',source:''});
check(api.state.placeId.startsWith('private-')&&api.state.wishlist[api.state.placeId]==='backup','New private place usable immediately');

reset('planning');act('place:nikko');act('save:must');
check(api.state.dayTrips.length===0,'Saving an out-of-city place does not create a day trip');
act('begin-schedule');check(api.state.screen==='daytrip','Out-of-city scheduling requires explicit day-trip context');
form('daytrip',{legId:'tokyo-a',day:'4',depart:'07:30',return:'19:00',travel:'240',feasible:'on'});
check(api.state.screen==='daytrip','Day trip cannot consume the outgoing transfer day');
form('daytrip',{legId:'tokyo-a',day:'2',depart:'07:30',return:'19:00',travel:'240',feasible:'on'});
form('schedule',{day:'2',time:'10:00',duration:'180'});act('apply-activity');
check(api.state.activities[0].dayTripId&&api.state.dayTrips[0].legId==='tokyo-a','Out-of-city place attaches to a return day trip under mother stay');
const tripId=api.state.dayTrips[0].id;
act('place:nikko-walk');act('begin-schedule');check(app.innerHTML.includes('Use existing Nikko day trip'),'Second place can reuse an existing return destination');act('use-daytrip:'+tripId);
form('schedule',{day:'2',time:'14:00',duration:'45'});act('apply-activity');
check(api.state.dayTrips.length===1&&api.state.activities[1].dayTripId===tripId,'Multiple stops share one return day trip without duplicating it');
form('schedule',{day:'2',time:'18:00',duration:'180'});check(api.conflicts(api.state.draft).length>0,'Return travel allowance cannot be silently encroached');

reset('exploring');act('idea:return');act('use:return');act('finalize');act('day:6');
check(api.dayContext().leg.id==='tokyo-b'&&api.visitLabel(api.dayContext().leg).includes('Stay 2'),'Repeated city has an independent visit context');
api.state.activities=[{id:'earlier',kind:'place',placeId:'sensoji',legId:'tokyo-a',name:'Sensō-ji',city:'Tokyo',day:1,time:'10:00',duration:90}];
act('go:places');check(!app.innerHTML.includes('Scheduled in this visit'),'Shared city wishlist does not imply scheduled in every visit');
act('go:days');check(app.innerHTML.includes('Stay 1')&&app.innerHTML.includes('Stay 2'),'Day selector disambiguates repeated-city stays');

reset('exploring');act('known:scenic');act('finalize');check(api.state.baseline===null&&!api.state.plan.complete,'Known-route shortcut keeps baseline unset and forecast incomplete');
act('go:money');check(app.innerHTML.includes('Not set')&&!app.innerHTML.includes('%'),'Unset baseline has no fabricated variance');
form('dates',{date:'2027-04-09'});check(!api.state.date,'Date preview does not mutate before applying');act('apply-dates');check(api.state.date==='2027-04-09','Explicit date application materializes relative days');
api.preview.network='offline';act('save:must');act('go:overview');check(app.innerHTML.includes('Waiting to sync'),'Offline saved and server sync are distinguished');
api.preview.network='locked';api.render();for(const secret of ['A week in Japan','Tokyo','186,000','nav:'])check(!app.innerHTML.includes(secret),'Locked screen hides '+secret);

reset('planning');api.state.editNights=2;api.state.conflict=true;act('go:conflict');check(app.innerHTML.includes('Your draft: 2'),'Conflict preserves user intent');act('go:discard');check(app.innerHTML.includes('synced trip and original bookings are kept'),'Discard confirmation names local-only scope');act('discard-draft');check(api.state.hotel&&api.state.baseline===186000,'Discard keeps original records');

reset('planning');form('rest',{name:'Original rest',time:'09:00',duration:'60'});act('apply-activity');form('edit',{nights:'2'});api.state.decision=true;act('apply-impact');
check(api.state.parked.activities[0].name==='Original rest','Changed structure retains original activity record in review');
form('edit',{nights:'3'});api.state.decision=true;act('apply-impact');act('go:reservation');
check(api.state.parked.activities[0].name==='Original rest'&&app.innerHTML.includes('Original rest'),'A second structural change keeps earlier parked records visible');

reset('exploring');form('new',{name:'New journey',days:'9',people:'2',currency:'JPY'});check(api.state.days===9&&api.state.people===2,'Creation requires duration and traveler assumptions');
act('use:scenic');act('finalize');check(!api.state.plan,'Missing endpoints block route finalization');form('essentials',{origin:'Tokyo',end:'Kyoto'});act('use:scenic');act('finalize');check(Boolean(api.state.plan),'Essentials can be supplied before confirming');

reset('planning');api.state.plan.legs=[{id:'tokyo-a',city:'Tokyo',nights:89}];api.state.plan.days=90;api.state.days=90;act('go:days');
check((app.innerHTML.match(/data-action="day:/g)||[]).length===90,'Grouped selector does not truncate a 90-day trip');

// Continue a single trip through compare, wishlist, placement, edit and cancellation.
reset('exploring');act('go:compare');act('idea:return');act('go:costs');act('go:route');
check(app.innerHTML.includes('go:compare'),'Detail and cost return retain the comparison destination');
act('use:return');check(app.innerHTML.includes('Kyoto → Tokyo')&&app.innerHTML.includes('Start in'),'Route confirmation discloses its changed end place');act('finalize');
check(api.state.end==='Tokyo','Confirmed route and Overview endpoint agree');
act('go:places');check(!api.visiblePlaces().some(p=>p.parent),'Discovery starts within selected city');
eventChange('[data-daytrip-discovery]','',{checked:true});check(api.visiblePlaces().some(p=>p.id==='nikko'),'Out-of-city results require explicit day-trip expansion');
act('place:sensoji');act('save:must');form('manual',{name:'Senso-ji',city:'Tokyo',address:'Asakusa'});act('use-existing');
check(api.state.wishlist.sensoji==='must','Reusing a duplicate does not demote a Must-go choice');
act('day:6');act('go:places');act('place:sensoji');act('begin-schedule');
check(api.state.schedule.day===6,'Scheduling from selected Stay 2 preserves visit intent');
form('schedule',{day:'6',time:'13:45',duration:'75'});act('apply-activity');const existingId=api.state.activities[0].id;
act('edit-activity:'+existingId);form('schedule',{day:'7',time:'15:00',duration:'60'});act('apply-activity');
check(api.state.activities.length===1&&api.state.activities[0].id===existingId&&api.state.activities[0].day===7,'Editing moves the same linked activity without duplication');
act('edit-activity:'+existingId);form('schedule',{day:'8',time:'11:00',duration:'90'});act('cancel-activity');
check(api.state.screen==='plan'&&api.state.activities[0].day===7,'Cancelling an edit leaves the original day and returns to the plan');
act('start:rest');form('rest',{name:'Break',time:'09:00',duration:'30'});act('cancel-activity');check(api.state.screen==='plan','Cancelling a break does not redirect to a previously viewed place');

reset('planning');act('place:sensoji');act('begin-schedule');
const draftForm={dataset:{form:'schedule'},values:{day:'2',time:'13:45',duration:'75'},elements:[{name:'day',value:'1'},{name:'time',value:'10:00'},{name:'duration',value:'90'}]};
const field={closest(){return draftForm;},matches(){return false;}};
const previousWrites=writes;handlers.input({target:field});handlers.change({target:field});
check(writes===previousWrites,'Typing and blur do not rebuild the form or steal focus');
check(api.state.forms.schedule.time==='13:45'&&api.state.forms.schedule.duration==='75','Draft captures all fields, not only the one that changed');
renderedForms=[draftForm];eventChange('[data-preview-mode]','wireframes');
check(draftForm.elements[1].value==='13:45'&&draftForm.elements[2].value==='75','An intentional rerender restores the typed time and duration');
act('go:places');act('go:schedule');check(api.state.forms.schedule.time==='13:45','Back/navigation retains the unsaved form draft');renderedForms=[];

reset('planning');act('day:4');form('transport',{mode:'Train',depart:'11:00',arrive:'14:00',cost:'12000'});
check(app.innerHTML.includes('11:00–14:00'),'Saved connection details are visible on the transfer day');
act('place:sensoji');act('begin-schedule');form('schedule',{day:'4',time:'12:00',duration:'30'});
check(api.conflicts(api.state.draft).length>0,'Activities cannot overlap a known transfer block');
form('schedule',{day:'4',time:'15:00',duration:'30'});check(api.conflicts(api.state.draft).length>0,'Origin-city activities cannot be scheduled after departure');
form('transport',{mode:'Train',depart:'18:00',arrive:'14:00',cost:'12000'});check(api.state.transport.depart==='11:00','Invalid same-day connection does not overwrite valid transport');

reset('planning');act('place:nikko');act('begin-schedule');form('daytrip',{legId:'tokyo-a',day:'2',depart:'07:30',return:'19:00',travel:'240',feasible:'on'});form('schedule',{day:'2',time:'10:00',duration:'180'});act('apply-activity');
check(app.innerHTML.includes('07:30–19:00'),'Day plan shows the entire reserved return-trip window');
act('place:ueno');act('begin-schedule');form('schedule',{day:'2',time:'08:00',duration:'60'});check(api.conflicts(api.state.draft).length>0,'A mother-city activity cannot consume outward travel time');

reset('planning');form('edit',{nights:'3'});check(api.state.screen!=='impact'&&api.state.plan.complete,'Saving an unchanged stay is a no-op');
reset('exploring');form('new',{name:'Fresh sample',days:'8',people:'1',currency:'JPY'});check(Object.keys(api.state.wishlist).length===0,'New trip has no unexplained pre-saved wishlist');act('go:ideas');check(app.innerHTML.includes('Set departure and end places'),'Blocked comparison provides a concrete recovery action');

reset('planning');act('go:places');form('search',{query:'senso ji'});check(api.visiblePlaces().some(p=>p.id==='sensoji'),'Place search tolerates accents, case and common separators');
act('day:4');form('tour',{name:'Protected afternoon tour',pickup:'Station exit B',stops:'Museum',meal:'on',time:'15:00',duration:'60'});act('apply-activity');act('go:reservation');
check(app.innerHTML.includes('Protected afternoon tour')&&app.innerHTML.includes('Station exit B'),'Booking details show the actual protected tour and pickup');
const protectedBefore=JSON.stringify(api.state.activities);form('transport',{mode:'Train',depart:'14:00',arrive:'16:00',cost:'12000'});
check(api.state.transport===null&&JSON.stringify(api.state.activities)===protectedBefore,'Connection changes cannot overwrite a protected tour');
form('dates',{date:'2027-04-10'});act('apply-dates');check(api.state.date==='2027-04-09','Date changes with a recorded hotel require a decision');
eventChange('[data-decision]','',{checked:true});act('apply-dates');check(api.state.date==='2027-04-10'&&api.state.needsReview,'Accepted date change retains booking and marks review');
act('return-exploring');form('dates',{date:'2027-04-11'});api.state.decision=true;act('apply-dates');
check(api.state.date==='2027-04-10','Exploring cannot mutate the prior read-only plan through date controls');

reset('planning');api.state.draft={kind:'rest',day:1,time:'09:00',duration:30,name:'Rest'};api.state.manual={name:'Test',city:'Tokyo',address:'Test'};
const rendered=[];for(const name of Object.keys(api.renderers)){api.state.screen=name;api.render();check(app.innerHTML.length>100,'Renderer executes: '+name);rendered.push(name);}
console.log(`PASS: ${count} design state/content assertions; ${rendered.length} screen renderers. No browser/native/usability claim.`);
