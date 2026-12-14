// DUX-03 core planning continuity, derived from the frozen DUX-01 selection.
(() => {
    const root = document.getElementById('tp-dux03');
    const phone = document.getElementById('tp-dux03-phone');
    const app = document.getElementById('tp-dux03-app');
    const caption = document.getElementById('tp-dux03-caption');
    const icon = name => `<i data-lucide="${name}" aria-hidden="true"></i>`;
    const esc = value => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const yen = n => `¥${Math.round(n).toLocaleString('en-US')}`;
    const btn = (label, action, kind = 'primary', attrs = '') => `<button type="button" class="${kind} cursor-interaction" data-action="${action}" ${attrs}>${label}</button>`;
    const pill = text => `<span class="pill">${text}</span>`;
    const heading = (title, sub = '') => `<div class="tight"><h1>${title}</h1>${sub ? `<p class="quiet small">${sub}</p>` : ''}</div>`;
    const bar = (label = 'Trip overview', target = 'overview', extra = '') => `<header class="bar">${btn(icon('chevron-left') + label, 'go:' + target, 'plain')}${extra}</header>`;
    const row = (glyph, title, sub, action) => btn(`<span class="square-icon">${icon(glyph)}</span><span class="grow tight"><strong>${title}</strong><span class="quiet small">${sub}</span></span>${icon('chevron-right')}`, action, 'action-row');
    const leg = (id, city, nights) => ({ id, city, nights });
    const routes = [
        { id: 'scenic', name: 'Cities & a mountain stay', days: 8, people: 1, total: 186000, transit: 24000, visa: 8000, complete: true, legs: [leg('tokyo-a', 'Tokyo', 3), leg('hakone-a', 'Hakone', 1), leg('kyoto-a', 'Kyoto', 3)] },
        { id: 'direct', name: 'Two cities, fewer moves', days: 7, people: 1, total: 174000, transit: 18000, visa: 8000, complete: true, legs: [leg('tokyo-a', 'Tokyo', 3), leg('kyoto-a', 'Kyoto', 3)] },
        { id: 'return', name: 'Back to Tokyo', days: 8, people: 1, total: 194000, transit: 32000, visa: 8000, complete: true, legs: [leg('tokyo-a', 'Tokyo', 3), leg('kyoto-a', 'Kyoto', 2), leg('tokyo-b', 'Tokyo', 2)] },
        { id: 'longer', name: 'A slower trip for two', days: 10, people: 2, total: 416000, transit: 48000, visa: 16000, complete: true, legs: [leg('tokyo-a', 'Tokyo', 4), leg('hakone-a', 'Hakone', 2), leg('kyoto-a', 'Kyoto', 3)] }
    ];
    const places = [
        { id: 'sensoji', name: 'Sensō-ji', city: 'Tokyo', category: 'Culture', duration: 90, address: 'Asakusa, Tokyo', note: 'Temple grounds and nearby streets. Check official hours before visiting.' },
        { id: 'ueno', name: 'Ueno Park', city: 'Tokyo', category: 'Nature', duration: 120, address: 'Taito, Tokyo', note: 'Outdoor walking and a flexible break; individual venues have separate hours.' },
        { id: 'nikko', name: 'Nikko heritage area', city: 'Nikko', parent: 'Tokyo', category: 'Culture', duration: 180, address: 'Nikko, Tochigi', note: 'Outside Tokyo. Needs an explicit return day trip and travel allowance.' },
        { id: 'nikko-walk', name: 'Nikko riverside walking spot', city: 'Nikko', parent: 'Tokyo', category: 'Nature', duration: 45, address: 'Nikko, Tochigi · Illustrative spot', note: 'A second illustrative stop for the same return day trip. Exact location and access are unverified.' },
        { id: 'hakone', name: 'Lake Ashi walk', city: 'Hakone', category: 'Nature', duration: 90, address: 'Hakone, Kanagawa', note: 'A walking idea. Weather and access need checking.' },
        { id: 'fushimi', name: 'Fushimi Inari', city: 'Kyoto', category: 'Culture', duration: 120, address: 'Fushimi, Kyoto', note: 'Allow walking time and check access information.' }
    ];
    const initialRoutes = JSON.parse(JSON.stringify(routes));
    const initialPlaces = JSON.parse(JSON.stringify(places));
    const resetFixtures = () => { routes.splice(0, routes.length, ...clone(initialRoutes)); places.splice(0, places.length, ...clone(initialPlaces)); };
    const makeState = () => ({ screen: 'overview', phase: 'exploring', name: 'A week in Japan', days: 8, people: 1, currency: 'JPY', origin: 'Tokyo', end: 'Kyoto', plan: null, baseline: null, date: '', day: 1, candidate: 'scenic', pair: ['scenic', 'direct'], confirm: null, known: false, activities: [], wishlist: { sensoji: 'must', ueno: 'backup', nikko: 'backup' }, customPlaces: [], placeId: 'sensoji', city: 'Tokyo', visit: 'tokyo-a', placeTab: 'discover', category: 'All', search: '', picker: false, savedFrom: 'places', schedule: { day: 1, time: '10:00', duration: 90 }, draft: null, manual: null, dayTrips: [], hotel: false, needsReview: false, decision: false, pending: false, conflict: false, toast: '', fresh: false, returnTo: 'ideas', dateDraft: '2027-04-09', impactKind: 'route', editNights: 3, transport: null, stay: null, forms: {}, includeDayTrips: false, mustOnly: false, editingId: null, sequence: 0 });
    let s = makeState();
    const preview = { network: 'normal', wireframe: false, reading: 16, rounding: 22 };
    const getRoute = id => routes.find(r => r.id === id) || routes[0];
    const candidate = () => getRoute(s.candidate);
    const current = () => s.plan || candidate();
    const routeText = r => r.legs.map(l => l.city).join(' → ');
    const place = () => places.find(p => p.id === s.placeId) || places[0];
    const clone = value => JSON.parse(JSON.stringify(value));
    const normalize = text => String(text).normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/ō/g, 'o').replace(/[\s-]+/g, '').toLowerCase();
    function rememberForm(form, values) { s.forms ||= {}; s.forms[form] = { ...values }; }
    function markSaved(message = '') { s.pending = true; if (message)
        s.toast = message; }
    const assignmentLeg = (day, p = place()) => { const c = dayContext(day); return c.leg.city === p.city || p.parent === c.leg.city ? c.leg : c.previous; };
    const routeBoundary = r => ({ origin: r.legs[0].city, end: r.legs[r.legs.length - 1].city });
    function dayContext(day = s.day, r = current()) {
        let boundary = 1;
        for (let i = 0; i < r.legs.length; i++) {
            const item = r.legs[i];
            const last = i === r.legs.length - 1;
            if (day < boundary + item.nights || last)
                return { leg: item, previous: null, transfer: false };
            if (day === boundary + item.nights)
                return { leg: r.legs[i + 1], previous: item, transfer: true };
            boundary += item.nights;
        }
        return { leg: r.legs[0], previous: null, transfer: false };
    }
    function visitLabel(item, r = current()) {
        const matches = r.legs.filter(l => l.city === item.city);
        return matches.length > 1 ? `${item.city} · Stay ${matches.findIndex(l => l.id === item.id) + 1}` : item.city;
    }
    function dateFor(day) {
        if (!s.date)
            return 'Dates not set';
        const d = new Date(s.date + 'T12:00:00Z');
        d.setUTCDate(d.getUTCDate() + day - 1);
        return new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' }).format(d);
    }
    const writable = () => Boolean(s.plan) && s.phase === 'planning' && !s.conflict;
    const samePlan = r => Boolean(s.plan) && r.days === s.plan.days && r.people === s.plan.people && JSON.stringify(r.legs) === JSON.stringify(s.plan.legs);
    const statusText = () => s.conflict ? 'Draft saved · Review needed' : s.pending ? 'Saved on this device · Waiting to sync' : ['offline', 'unanchored'].includes(preview.network) ? 'Offline · Saved data available' : 'All changes synced';
    const syncLine = () => btn(icon(s.conflict ? 'triangle-alert' : preview.network === 'offline' ? 'cloud-off' : 'cloud-check') + `<span>${statusText()}</span>`, 'go:sync', 'sync');
    function nav(global = false) {
        const items = global ? [['trips', 'house', 'Trips'], ['saved', 'bookmark', 'Saved'], ['profile', 'circle-user-round', 'Profile']] : [['overview', 'house', 'Overview'], ['plan', 'calendar-days', 'Plan'], ['places', 'map-pin', 'Places'], ['money', 'wallet', 'Money'], ['more', 'ellipsis', 'More']];
        const currentNav = details.navFor(s.screen) || (['ideas', 'route', 'compare', 'costs', 'days', 'add', 'picker', 'schedule', 'rest', 'tour', 'activity-preview', 'daytrip', 'edit', 'impact', 'explore', 'transport', 'stay'].includes(s.screen) ? 'plan' : ['place', 'manual', 'duplicate'].includes(s.screen) ? 'places' : s.screen);
        return `<div class="nav-wrap"><nav class="nav ${global ? 'global' : ''}" aria-label="${global ? 'Main' : 'Trip'} navigation">${items.map(([id, glyph, label]) => `<button type="button" class="cursor-interaction" data-action="nav:${id}" ${currentNav === id ? 'aria-current="page"' : ''}>${icon(glyph)}<span>${label}</span></button>`).join('')}</nav></div>`;
    }
    function page(title, sub, body, back = 'overview', label = 'Trip overview', global = false) {
        return `${bar(label, back)}<main>${heading(title, sub)}${body}${syncLine()}</main>${nav(global)}`;
    }
    const brand = () => `<span class="brand-lockup"><img class="brand-symbol" src="__TP_LOGO_DATA__" alt=""><span class="wordmark">TravelPartner</span></span>`;
    function routeDiagram(r) {
        return r.legs.map((l, i) => `<div class="route-item"><div class="rail"><span class="stop-dot">${i + 1}</span>${i < r.legs.length - 1 ? '<span class="rail-line"></span>' : ''}</div><div class="route-body"><h3>${visitLabel(l, r)}</h3><p class="quiet small">${l.nights} nights</p>${i < r.legs.length - 1 ? `<div class="connection">${icon('train-front')}<span>Connection to ${r.legs[i + 1].city} · Estimate included</span></div>` : ''}</div></div>`).join('');
    }
    function trips() {
        return `<header class="bar">${brand()}</header><main>${heading('Your next chapter.', 'A clearer way to plan the journey.')}<div class="row"><h2>Your trips</h2>${btn(icon('plus') + 'New trip', 'go:new', 'plain')}</div><button type="button" class="trip-card cursor-interaction" data-action="go:overview"><span class="trip-image photo" role="img" aria-label="Illustrative Japan scene"><span class="image-label">${s.phase === 'planning' ? 'Planning' : 'Exploring'}</span></span><span class="trip-card-body"><span class="trip-card-title">${esc(s.name)}</span><span class="mini-route">${s.plan ? routeText(s.plan) : `${routes.length} route ideas · No route chosen`}</span><span class="card-tail"><span>${s.date ? dateFor(1) : 'Dates not set'}</span><span>${s.days} days · ${s.people} traveler${s.people > 1 ? 's' : ''}</span></span></span></button>${syncLine()}</main>${nav(true)}`;
    }
    function newTrip() {
        return page('Where will you go?', 'Start with the essentials. Dates can wait.', `<form data-form="new" class="stack"><label class="field">Trip name<input name="name" maxlength="60" required placeholder="e.g. Spring in Japan"></label><div class="form-pair"><label class="field">Number of days<input name="days" type="number" min="1" max="90" value="8" required></label><label class="field">Travelers<input name="people" type="number" min="1" max="50" value="1" required></label></div><label class="field">Trip currency<input name="currency" value="JPY" readonly></label><p class="quiet small">Sample Japan trip. Choose your departure and end places before comparing or confirming a route.</p><button class="primary cursor-interaction" type="submit">Create trip</button></form>`, 'trips', 'Trips', true);
    }
    function overview() {
        const r = s.plan;
        const budget = r ? (r.complete ? yen(r.total) : 'Needs updating') : 'No chosen route';
        return page(esc(s.name), `${s.phase === 'planning' ? 'Planning' : 'Exploring'} · ${s.date ? `${dateFor(1)} — ${dateFor(s.days)}` : 'Dates not set'}`, `<div class="overview-photo photo" role="img" aria-label="Illustrative destination image"></div><section class="facts" aria-label="Trip facts"><div class="tight"><span class="quiet tiny">Duration</span><strong>${s.days} days · ${s.days - 1} nights</strong></div><div class="tight"><span class="quiet tiny">Travelers & currency</span><strong>${s.people} traveler${s.people > 1 ? 's' : ''} · ${s.currency}</strong></div><div class="tight"><span class="quiet tiny">Starts in</span><strong>${esc(s.origin) || 'Choose departure place'}</strong></div><div class="tight"><span class="quiet tiny">Ends in</span><strong>${esc(s.end) || 'Choose end place'}</strong></div></section>${!r ? btn('Set trip essentials', 'go:essentials', 'plain') : ''}<section class="tight"><h2>${r ? 'Your current route' : 'Find the route that fits'}</h2>${r ? `<h3>${esc(r.name)}</h3>` : ''}<p>${r ? routeText(r) : `${routes.length} saved ideas · No route chosen yet`}</p><p class="small quiet">${r ? `${r.legs.length} stays · ${s.activities.length} scheduled items` : 'Compare duration, pace and total cost before choosing.'}</p></section><div class="overview-budget"><div class="tight"><span class="quiet tiny">Current estimate</span><strong>${budget}</strong></div><div class="tight"><span class="quiet tiny">Original budget</span><strong>${s.baseline === null ? 'Not set' : yen(s.baseline)}</strong></div>${btn(icon('chevron-right'), 'go:money', 'plain', 'aria-label="View budget"')}</div>${s.needsReview ? `<div class="note">Some records need review.${btn('Review records', 'go:reservation', 'plain')}</div>` : ''}${s.conflict ? `<div class="note">Your draft is kept. Review the newer plan before applying.${btn('Review conflict', 'go:conflict', 'plain')}</div>` : ''}${btn(r && s.phase === 'planning' ? 'Continue planning your days' : 'Explore route ideas', r && s.phase === 'planning' ? 'go:plan' : 'go:ideas')}${!s.date && (!s.plan || writable()) ? btn('Add dates when ready', 'go:dates', 'secondary') : ''}${row('git-compare-arrows', 'Route ideas', `${routes.length} ideas · Browsing keeps your chosen plan intact`, 'go:ideas')}`, 'trips', 'Trips');
    }
    function essentials() { return page('The trip essentials.', 'Departure and end places anchor fair route comparisons.', `<form data-form="essentials" class="stack"><label class="field">Departure place<input name="origin" required value="${esc(s.origin || 'Tokyo')}"></label><label class="field">End place<input name="end" required value="${esc(s.end || 'Kyoto')}"></label><p class="quiet small">This review sample contains Japan routes from Tokyo to Kyoto. Exact boundary dates, times and timezones are a separate planning step.</p><button class="primary cursor-interaction" type="submit">Save essentials</button></form>`); }
    function ideaMetrics(r) { return `<span class="small">${r.days} days · ${r.people} traveler${r.people > 1 ? 's' : ''}</span><strong>${r.complete ? yen(r.total) : 'Incomplete estimate'}</strong><span class="quiet small">${yen(r.total / r.people)} / person · ${yen(r.total / r.people / r.days)} / person / day</span>`; }
    function ideas() {
        return page('One trip. More possibilities.', 'Keep your ideas together. Select any two for a detailed comparison.', `<p class="small quiet">Departure: ${esc(s.origin) || 'Not set'} · End: ${esc(s.end) || 'Not set'} · JPY</p><section class="stack">${routes.map(r => `<article class="idea-card"><div class="row"><h2>${r.name}</h2>${s.plan?.id === r.id ? pill('Current route') : r.id === 'scenic' ? pill('Anchor') : ''}</div><p class="small quiet">${routeText(r)}</p><div class="tight">${ideaMetrics(r)}</div><div class="row"><label class="compare-choice"><input type="checkbox" data-pair="${r.id}" ${s.pair.includes(r.id) ? 'checked' : ''} ${s.pair.length === 2 && !s.pair.includes(r.id) ? 'disabled' : ''}>Compare this idea</label>${btn('Open idea ' + icon('arrow-up-right'), 'idea:' + r.id, 'plain')}</div></article>`).join('')}</section><div class="tight"><p aria-live="polite">${s.pair.length} of 2 in comparison</p>${btn('Compare these 2 ideas', 'go:compare', 'primary', s.pair.length === 2 && s.origin && s.end ? '' : 'disabled')}${!s.origin || !s.end ? btn('Set departure and end places', 'go:essentials', 'secondary') : ''}${s.pair.length === 2 ? btn('Clear comparison', 'clear-pair', 'plain') : ''}<p class="quiet small">To compare a different idea, deselect one or clear the pair. The anchor is a comparison reference, separate from your original budget.</p></div>`, 'overview');
    }
    function confirmation(r) {
        if (s.confirm !== r.id)
            return '';
        return `<section class="confirm-inline stack" aria-label="Confirm route changes"><h2>${samePlan(r) ? 'Resume this plan?' : s.plan ? 'Replace the chosen route?' : 'Use this route?'}</h2><div class="line-item"><span>Start in</span><strong>${esc(s.origin)} → ${routeBoundary(r).origin}</strong></div><div class="line-item"><span>Finish in</span><strong>${esc(s.end)} → ${routeBoundary(r).end}</strong></div><div class="line-item"><span>Trip length</span><strong>${s.days} → ${r.days} days</strong></div><div class="line-item"><span>Estimate for</span><strong>${s.people} → ${r.people} traveler${r.people > 1 ? 's' : ''}</strong></div><div class="line-item"><span>Current estimate</span><strong>${s.known ? 'Incomplete' : yen(r.total)}</strong></div><div class="line-item"><span>Original budget</span><strong>${s.baseline === null ? (s.known ? 'Stays unset' : yen(r.total)) : `${yen(s.baseline)} · Kept`}</strong></div><p class="small quiet">${samePlan(r) ? 'Same route structure: resume your existing days and bookings without duplication.' : s.plan ? 'Existing records are retained; affected items need an explicit decision.' : 'Creates route structure and empty days. Dates, places, hotels and bookings are not added. Traveler count is an estimate assumption; no people are invited.'}</p>${btn(samePlan(r) ? 'Resume my plan' : s.plan ? 'Preview impact on my plan' : 'Confirm & plan my days', samePlan(r) ? 'resume' : s.plan ? 'route-impact' : 'finalize', 'primary', s.origin && s.end ? '' : 'disabled')}${btn('Keep exploring', 'cancel-confirm', 'secondary')}</section>`;
    }
    function route() {
        const r = candidate();
        return page(r.name, `${r.days} days · ${r.people} traveler${r.people > 1 ? 's' : ''}`, `<section>${routeDiagram(r)}</section><div class="row"><div class="tight"><span class="quiet small">Group estimate</span><strong>${yen(r.total)}</strong></div>${btn('Cost breakdown', 'go:costs', 'plain')}</div><p class="small quiet">${yen(r.total / r.people)} / person · ${yen(r.total / r.people / r.days)} / person / day</p>${s.plan && s.phase === 'planning' ? `${btn('Return to Exploring to choose', 'go:explore')}<p class="quiet small">You can view any idea here. Your current itinerary is unchanged.</p>` : `${s.confirm === r.id ? '' : btn('Use this route', 'use:' + r.id)}${confirmation(r)}<details><summary>Already know your route?</summary><p class="quiet small">Plan without a complete estimate. Original budget remains unset until you later confirm a complete estimate.</p>${btn('Use without a budget', 'known:' + r.id, 'secondary')}</details>`}${btn('Compare ideas', 'go:ideas', 'secondary')}`, s.returnTo === 'compare' ? 'compare' : 'ideas', s.returnTo === 'compare' ? 'Comparison' : 'Route ideas');
    }
    function compare() {
        if (s.pair.length !== 2)
            return ideas();
        const pair = s.pair.map(getRoute);
        const rows = [['Starts / ends', r => `${r.legs[0].city} / ${r.legs[r.legs.length - 1].city}`], ['Duration', r => `${r.days} days / ${r.days - 1} nights`], ['Travelers', r => `${r.people} · Estimate only`], ['Group total', r => yen(r.total)], ['Per person', r => yen(r.total / r.people)], ['Per person / day', r => yen(r.total / r.people / r.days)], ['Inter-city travel', r => yen(r.transit)], ['Visa / documents', r => `${yen(r.visa)} allowance`], ['Estimate coverage', r => r.complete ? 'All cost categories' : 'Incomplete'], ['Route', routeText]];
        return page('Which journey fits?', 'Change either idea without losing the others.', `<div class="form-pair">${pair.map((r, i) => `<label class="field">${i === 0 ? 'Left' : 'Right'} idea<select data-compare-slot="${i}">${routes.map(option => `<option value="${option.id}" ${option.id === r.id ? 'selected' : ''} ${option.id === pair[1 - i].id ? 'disabled' : ''}>${option.name}</option>`).join('')}</select></label>`).join('')}</div><p class="quiet small">${pair[0].days === pair[1].days ? 'Both ideas have the same number of days.' : `Shorter duration: ${esc(pair[0].days < pair[1].days ? pair[0].name : pair[1].name)} · ${Math.min(pair[0].days, pair[1].days)} days.`}</p><table class="compare"><thead><tr><th scope="col">Compare</th>${pair.map(r => `<th scope="col">${r.name}</th>`).join('')}</tr></thead><tbody>${rows.map(([label, value]) => `<tr><th scope="row">${label}</th>${pair.map(r => `<td>${label === 'Duration' ? `<strong>${value(r)}</strong>` : value(r)}</td>`).join('')}</tr>`).join('')}</tbody></table><p class="quiet small">Illustrative manual estimates · 11 Dec 2026 · JPY, no FX conversion. Different traveler counts are shown explicitly. Visa eligibility is not assessed without nationality/residence.</p>${pair.map(r => btn('View ' + r.name, 'idea:' + r.id, 'secondary')).join('')}`, 'ideas', 'All route ideas');
    }
    function costs() {
        const r = candidate();
        const fixed = r.transit + r.visa;
        const rest = r.total - fixed;
        const parts = [['Main travel ticket', .20, 'per person'], ['Stays', .30, 'room / night'], ['Food', .20, 'person / day'], ['Local transport', .08, 'group allowance'], ['Attractions', .08, 'per person'], ['Insurance', .04, 'per person'], ['Contingency', .10, 'group allowance']];
        return page('What the estimate includes.', `Group totals for ${r.people} traveler${r.people > 1 ? 's' : ''}. Labels show calculation basis; all amounts are illustrative.`, `${parts.map(([name, share, unit]) => `<div class="line-item"><span>${name}<small class="quiet">${unit}</small></span><strong>${yen(rest * share)}</strong></div>`).join('')}<div class="line-item"><span>Inter-city travel<small class="quiet">group allowance</small></span><strong>${yen(r.transit)}</strong></div><div class="line-item"><span>Visa / documents<small class="quiet">per person · manual allowance</small></span><strong>${yen(r.visa)}</strong></div><p class="quiet small">11 Dec 2026 · JPY. Visa requirements need nationality/residence and official sources; an allowance does not establish eligibility. Seasonal price and weather details need travel dates.</p>`, 'route', 'Route idea');
    }
    function plan() {
        if (!s.plan)
            return page('Choose a route first.', 'Your day plan starts after you choose a route.', btn('Explore route ideas', 'go:ideas'));
        const c = dayContext();
        const events = s.activities.filter(a => a.day === s.day);
        const ro = !writable();
        return page(s.phase === 'exploring' ? 'Your reference plan.' : 'Make room for the good parts.', routeText(s.plan), `${ro ? `<p class="note">${s.conflict ? 'Your draft needs review before applying changes.' : 'Read-only while you explore. Confirm a route to resume planning.'}</p>` : ''}<div class="day-navigation">${btn(icon('chevron-left'), 'day-prev', 'icon-btn', `${s.day === 1 ? 'disabled' : ''} aria-label="Previous day"`)}${btn(`<span class="tight"><strong>Day ${s.day} of ${s.days}</strong><span class="quiet small">${dateFor(s.day)}</span></span>${icon('chevron-down')}`, 'go:days', 'day-picker')}${btn(icon('chevron-right'), 'day-next', 'icon-btn', `${s.day === s.days ? 'disabled' : ''} aria-label="Next day"`)}</div><section class="tight"><h2>${c.transfer ? `${c.previous.city} → ${c.leg.city}` : visitLabel(c.leg)}</h2><p class="quiet small">${c.transfer ? 'Transfer day · Activities stay with the correct visit' : 'A day in this stay'} · Local time: Asia/Tokyo</p></section>${c.transfer ? `<div class="system-block"><span>${icon('train-front')}Travel to ${c.leg.city}</span><span class="quiet small">${s.transport?.day === s.day ? `${s.transport.depart}–${s.transport.arrive} · ${esc(s.transport.mode)}` : 'Time not set'} · ${!ro ? btn(s.transport?.day === s.day ? 'Edit transport' : 'Set transport', 'go:transport', 'plain') : ''}</span></div>` : ''}${s.stay && s.stay.legId === c.leg.id ? `<div class="system-block">${icon('bed-double')}<span>${esc(s.stay.name)} · ${esc(s.stay.checkin)} check-in</span></div>` : ''}${s.dayTrips.filter(t => t.day === s.day).map(t => `<div class="system-block"><strong>${t.city} return day trip</strong><span>${t.depart}–${t.return} · Travel included</span></div>`).join('')}${events.length ? `<section aria-label="Day schedule">${events.sort((a, b) => a.time.localeCompare(b.time)).map(a => `<article class="timeline-row"><span class="time">${esc(a.time)}</span><div class="event tight"><h3>${esc(a.name)}</h3><p class="quiet small">${a.kind === 'place' ? `${esc(a.city)} · Linked place` : a.kind === 'tour' ? 'Booked tour · Fixed pickup' : 'Free time / rest'} · ${a.duration} min${a.needsReview ? ' · Needs review' : ''}</p>${a.dayTripId ? pill('Return day trip') : ''}${a.fixed ? pill('Fixed time') : ''}${!ro ? `<div class="cluster">${a.fixed ? btn('Booking details', 'go:reservation', 'plain small') : btn('Edit day or time', 'edit-activity:' + a.id, 'plain small')}${!a.fixed ? btn('Remove', 'remove:' + a.id, 'plain small') : ''}</div>` : ''}</div></article>`).join('')}</section>` : `<div class="empty">${icon('calendar-plus')}<h2>This day is yours.</h2><p class="quiet small">Choose a place or leave breathing room. We will not fill your days automatically.</p></div>`}${!ro ? btn(icon('plus') + 'Add to this day', 'go:add') : btn('View route ideas', 'go:ideas')}<details><summary>Trip structure & stays</summary><section class="stack">${routeDiagram(s.plan)}${!ro ? btn('Edit route or stay length', 'go:edit', 'secondary') : ''}${!ro ? btn('Add accommodation', 'go:stay', 'secondary') : ''}${btn('Saved route ideas', 'go:ideas', 'plain')}</section></details>`, 'overview');
    }
    function days() {
        const groups = s.plan.legs.map(l => ({ leg: l, days: [] }));
        for (let d = 1; d <= s.days; d++)
            groups.find(g => g.leg.id === dayContext(d).leg.id).days.push(d);
        return page('Choose a day.', 'Every day, grouped by your stays.', `${!s.date && writable() ? `<p class="quiet small">Relative days until you add dates. ${btn('Add dates', 'go:dates', 'plain')}</p>` : ''}${groups.map(g => `<section class="stack"><h2>${visitLabel(g.leg)}</h2><div class="days-grid">${g.days.map(d => btn(`<strong>Day ${d}</strong><span class="quiet tiny">${s.date ? dateFor(d) : 'No date'}</span>${dayContext(d).transfer ? '<span class="tiny">Transfer day</span>' : ''}`, 'day:' + d, 'day', `aria-pressed="${d === s.day}"`)).join('')}</div></section>`).join('')}`, 'plan', 'Day plan');
    }
    function add() {
        const c = dayContext();
        return page('What would you like to add?', `Day ${s.day} · ${c.transfer ? `${c.previous.city} → ` : ''}${c.leg.city}`, `${row('map-pin', 'A place', 'Choose from saved places, search or create a private place', 'pick-place')}${row('coffee', 'Free time or rest', 'A useful gap without a place', 'start:rest')}${row('ticket', 'A booked tour', 'Fixed pickup, duration and included stops', 'start:tour')}<p class="quiet small">Accommodation and inter-city transport are separate blocks in your plan.</p>`, 'plan', 'Day plan');
    }
    function cityField() {
        const r = current();
        return `<label class="field">City / visit<select data-visit>${r.legs.map(l => `<option value="${l.id}" ${l.id === s.visit ? 'selected' : ''}>${visitLabel(l, r)}</option>`).join('')}</select></label>`;
    }
    function visiblePlaces() {
        return places.filter(p => (p.city === s.city || (s.includeDayTrips && p.parent === s.city)) && (s.placeTab !== 'saved' || s.wishlist[p.id]) && (!s.mustOnly || s.wishlist[p.id] === 'must') && (s.category === 'All' || p.category === s.category) && (!s.search || normalize(`${p.name} ${p.address}`).includes(normalize(s.search))));
    }
    function placeCards() {
        const list = visiblePlaces();
        return list.length ? list.map(p => {
            const scheduled = s.activities.some(a => a.placeId === p.id && a.legId === s.visit);
            return `<article class="place-result"><span class="place-glyph">${icon(p.category === 'Nature' ? 'trees' : 'landmark')}</span><div class="grow tight"><h3>${esc(p.name)}</h3><p class="quiet small">${p.city} · ${p.duration} min${p.parent ? ' · Return day trip' : ''}</p><div class="cluster">${s.wishlist[p.id] ? pill(s.wishlist[p.id] === 'must' ? 'Must-go' : 'Backup') : ''}${scheduled ? pill('Scheduled in this visit') : ''}</div>${btn(s.picker ? 'Choose place' : 'View place', 'place:' + p.id, 'plain small')}</div></article>`;
        }).join('') : `<div class="empty"><h2>${s.placeTab === 'saved' ? 'Nothing saved for this city yet.' : 'No matching places.'}</h2><p class="quiet small">${s.placeTab === 'saved' ? 'Discover a place, then save it as Must-go or Backup.' : 'Try another category, search or create a private place.'}</p>${s.placeTab === 'saved' ? btn('Discover places', 'tab:discover', 'secondary') : ''}</div>`;
    }
    function placesPage(picker = false) {
        return page(picker ? 'Choose a place.' : 'Places worth making time for.', picker ? `For Day ${s.day} · Choose a place before setting its time.` : 'Discover → save for this trip → add to a day.', `${cityField()}<label class="compare-choice"><input type="checkbox" data-daytrip-discovery ${s.includeDayTrips ? 'checked' : ''}>Include nearby day-trip places</label><div class="filter-row" role="group" aria-label="Place collection">${btn('Discover', 'tab:discover', 'filter', `aria-pressed="${s.placeTab === 'discover'}"`)}${btn('Saved for this trip', 'tab:saved', 'filter', `aria-pressed="${s.placeTab === 'saved'}"`)}</div><form data-form="search" class="search-form"><label class="field grow">Search in ${s.city}<input name="query" value="${esc(s.search)}" placeholder="Place name or address"></label><button class="icon-btn cursor-interaction" type="submit" aria-label="Search places">${icon('search')}</button></form><div class="filter-row" role="group" aria-label="Place category">${['All', 'Culture', 'Nature'].map(category => btn(category, 'category:' + category, 'filter', `aria-pressed="${s.category === category}"`)).join('')}${btn('Must-go', 'filter:must', 'filter', `aria-pressed="${Boolean(s.mustOnly)}"`)}</div><p class="quiet small">${preview.network === 'offline' ? 'Offline: saved sample details only. Live discovery is unavailable.' : 'Illustrative local results · No live provider search.'}</p><section>${placeCards()}</section>${btn(icon('plus') + 'Create a private place', 'go:manual', 'secondary')}<p class="quiet small">Must-go and Backup belong to this trip. Saving a place does not schedule it. Your personal collection is separate in global Saved.</p>`, picker ? 'add' : 'overview', picker ? 'Add to day' : 'Trip overview');
    }
    function placeDetail() {
        const p = place();
        const saved = s.wishlist[p.id];
        const done = s.activities.filter(a => a.placeId === p.id);
        return page(esc(p.name), `${p.city} · ${p.category}`, `<div class="place-detail-art">${icon(p.category === 'Nature' ? 'trees' : 'landmark')}<span>Place image unavailable</span></div><p>${p.note}</p><div class="facts"><div class="tight"><span class="quiet tiny">Address</span><strong>${esc(p.address)}</strong></div><div class="tight"><span class="quiet tiny">Suggested visit</span><strong>${p.duration} minutes</strong></div></div><div class="panel tight"><h3>Check before you go</h3><p class="small quiet">Hours, peak times, advance booking and admission prices are not verified in this sample. Check an official source before relying on these details.</p></div><div class="filter-row" role="group" aria-label="Save for this trip">${btn(saved === 'must' ? 'Saved as Must-go' : 'Save as Must-go', 'save:must', 'primary', `aria-pressed="${saved === 'must'}"`)}${btn(saved === 'backup' ? 'Saved as Backup' : 'Save as Backup', 'save:backup', 'secondary', `aria-pressed="${saved === 'backup'}"`)}${saved ? btn('Unsave', 'save:none', 'filter') : ''}</div>${!done.length ? '<p class="quiet small">Not in your day plan. Saving a place does not schedule it.</p>' : ''}${done.length ? `<p class="small quiet">Scheduled: ${done.map(a => `Day ${a.day} · ${visitLabel(current().legs.find(l => l.id === a.legId) || current().legs[0])}`).join('; ')}. You can visit again on another stay.</p>` : ''}${writable() ? btn('Schedule a visit', 'begin-schedule', 'secondary') : btn('Choose a route to start scheduling', 'go:ideas')}<p class="quiet small">${p.parent ? 'Outside the selected city: create or select a return day trip before adding.' : 'Choose the day and time next. This keeps the place linked to your plan.'}</p>`, s.picker ? 'picker' : 'places', s.picker ? 'Choose a place' : 'Places');
    }
    function manualPlace() {
        return page('A place of your own.', 'Private and unverified. You can use it immediately.', `<form data-form="manual" class="stack"><label class="field">Place name<input name="name" required maxlength="80" placeholder="Place name"></label><label class="field">City<input name="city" value="${esc(s.city)}" required></label><label class="field">Address or map coordinates<input name="address" required placeholder="Address or coordinates"></label><label class="field">Source link (optional)<input name="source" type="url" placeholder="https://…"></label><p class="quiet small">For this sample, entering Senso-ji in Tokyo illustrates a nearby matching place. No map location is inferred from text.</p><button type="submit" class="primary cursor-interaction">Save private place</button></form>`, s.picker ? 'picker' : 'places', 'Places');
    }
    function duplicate() {
        return page('Is this the same place?', 'Possible match nearby. Keep one place when it is the same location.', `<div class="panel stack"><h2>Sensō-ji</h2><p class="quiet small">Similar name · Illustrative 80 m match · Asakusa, Tokyo</p></div>${btn('Use the existing place', 'use-existing')}${btn('Create my private place anyway', 'create-private', 'secondary')}<p class="quiet small">The matching radius is managed by the system. Private details are not published.</p>`, 'manual', 'Private place');
    }
    function eligibleDays(p = place()) {
        const list = [];
        for (let d = 1; d <= s.days; d++) {
            const c = dayContext(d);
            if (c.leg.city === p.city || c.previous?.city === p.city || p.parent === c.leg.city || p.parent === c.previous?.city)
                list.push(d);
        }
        return list;
    }
    function schedule() {
        const p = place();
        const days = eligibleDays(p);
        const c = dayContext(s.schedule.day);
        const cross = c.transfer && (p.city === c.previous?.city || p.parent === c.previous?.city);
        return page('Make time for this place.', esc(p.name), `<form data-form="schedule" class="stack">${s.picker ? `<details><summary>Place details and source checks</summary><p class="quiet small">${esc(p.address)} · ${esc(p.note)} Opening hours and admission details remain unverified.</p></details>` : ''}${s.picker && !s.editingId ? `<p class="quiet small">For Day ${s.schedule.day} · ${dateFor(s.schedule.day)} · ${visitLabel(assignmentLeg(s.schedule.day,p) || c.leg)}<input type="hidden" name="day" value="${s.schedule.day}" aria-label="Selected day"></p>` : `<label class="field">Day / visit<select name="day" data-schedule-day>${days.map(d => `<option value="${d}" ${d === s.schedule.day ? 'selected' : ''}>Day ${d} · ${dateFor(d)} · ${dayContext(d).transfer ? `${dayContext(d).previous.city} → ` : ''}${dayContext(d).leg.city}</option>`).join('')}</select></label>`}${c.transfer ? `<p class="note">${cross ? 'Before departure from ' + c.previous.city : 'After arrival in ' + c.leg.city}. Set connection times before validating travel feasibility.</p>` : ''}<div class="form-pair"><label class="field">Start time<input name="time" type="time" required value="${s.schedule.time}"></label><label class="field">Duration (minutes)<input name="duration" type="number" min="15" max="720" required value="${s.schedule.duration}"></label></div><p class="small quiet">Local time: Asia/Tokyo · Linked to ${esc(p.name)}${p.parent ? ' and its return day trip' : ''}. Opening hours and travel time are unverified. This visit stays Needs review until checked; saving never implies confirmed feasibility.</p><button class="primary cursor-interaction" type="submit">${s.editingId || p.parent ? 'Review changes' : 'Add to Day ' + s.schedule.day}</button></form>`, s.picker ? 'picker' : 'place', s.picker ? 'Choose another place' : 'Place details');
    }
    function daytrip() {
        const p = place();
        const mother = current().legs.find(l => l.id === s.visit && l.city === p.parent) || current().legs.find(l => l.city === p.parent);
        const existing = s.dayTrips.filter(t => t.city === p.city && t.legId === mother?.id && (!s.picker || t.day === s.day));
        const available = [];
        for (let d = 1; d <= s.days; d++) {
            const c = dayContext(d);
            if (c.leg.id === mother?.id && !c.transfer)
                available.push(d);
        }
        return page('A return trip from ' + p.parent, `${p.city} · Keep your overnight stay in ${p.parent}`, `<p class="quiet small">Saving this place did not create a day trip. Choose the mother stay and allow time to go out and return.</p>${existing.map(t => row('route', `Use existing ${t.city} day trip`, `Day ${t.day} · ${t.depart}–${t.return}`, 'use-daytrip:' + t.id)).join('')}<form data-form="daytrip" class="stack"><h2>Create a return day trip</h2><label class="field">Mother stay<select name="legId" data-daytrip-leg>${current().legs.filter(l => l.city === p.parent).map(l => `<option value="${l.id}" ${l.id === mother?.id ? 'selected' : ''}>${visitLabel(l)}</option>`).join('')}</select></label>${s.picker ? `<p class="quiet small">For Day ${s.day}<input type="hidden" name="day" value="${s.day}" aria-label="Selected day"></p>` : `<label class="field">Day<select name="day">${available.map(d => `<option value="${d}">Day ${d} · ${dateFor(d)}</option>`).join('')}</select></label>`}<div class="form-pair"><label class="field">Leave mother city<input name="depart" type="time" value="07:30" required></label><label class="field">Return to mother city<input name="return" type="time" value="19:00" required></label></div><label class="field">Round-trip travel allowance (minutes)<input name="travel" type="number" min="1" value="240" required></label><label class="choice"><input name="feasible" type="checkbox" required><span class="small">I checked travel feasibility and the available day. Long travel, border or timezone changes also need entry, checklist and cost review.</span></label><button class="primary cursor-interaction" type="submit" ${available.length ? '' : 'disabled'}>Create day-trip draft & choose time</button></form>`, 'place', 'Place details');
    }
    function simpleActivity(kind) {
        const tour = kind === 'tour';
        return page(tour ? 'Add a booked tour.' : 'Leave a little breathing room.', `Day ${s.day} · ${dateFor(s.day)}`, `<form data-form="${kind}" class="stack"><label class="field">${tour ? 'Tour name' : 'Label'}<input name="name" required value="${tour ? 'Morning city tour' : 'Free time / rest'}"></label>${tour ? '<label class="field">Pickup place<input name="pickup" required placeholder="Meeting address"></label><label class="field">Included stops<input name="stops" placeholder="Stops in the booked tour"></label><label class="choice"><input name="meal" type="checkbox"><span>Meal included</span></label>' : ''}<div class="form-pair"><label class="field">${tour ? 'Fixed pickup time' : 'Start time'}<input name="time" type="time" required value="09:00"></label><label class="field">Duration (minutes)<input name="duration" type="number" min="15" max="720" required value="${tour ? 180 : 60}"></label></div><p class="quiet small">${tour ? 'A fixed booking stays protected when the plan changes. Included stops belong to this tour.' : 'Free time does not need a place and does not create a fake place record.'}</p><button class="primary cursor-interaction" type="submit">Preview in my day</button></form>`, 'add', 'Add to day');
    }
    const minutes = time => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
    function conflicts(draft) {
        const start = minutes(draft.time), end = start + draft.duration;
        const overlaps = s.activities.filter(a => a.id !== s.editingId && a.day === draft.day && start < minutes(a.time) + a.duration && end > minutes(a.time));
        const errors = [];
        if (end > 1440)
            errors.push('This activity crosses the end of the day.');
        if (overlaps.length)
            errors.push(`Overlaps ${overlaps.map(a => a.name + (a.fixed ? ' (fixed booking)' : '')).join(', ')}. Choose another time.`);
        if (draft.dayTrip) {
            const trip = draft.dayTrip;
            if (start < minutes(trip.depart) + trip.travel / 2 || end > minutes(trip.return) - trip.travel / 2)
                errors.push('The visit leaves too little time for the outward and return journey.');
        }
        const ownTrip = draft.dayTrip?.existingId || draft.dayTripId;
        if (s.dayTrips.some(t => t.day === draft.day && t.id !== ownTrip && start < minutes(t.return) && end > minutes(t.depart)))
            errors.push('This time is reserved for another return day trip, including its travel.');
        if (s.transport?.day === draft.day) {
            const t = s.transport;
            if (start < minutes(t.arrive) && end > minutes(t.depart))
                errors.push('This overlaps the inter-city transport block.');
            const l = dayContext(draft.day);
            if (l.transfer && ((draft.legId === l.previous.id && end > minutes(t.depart)) || (draft.legId === l.leg.id && start < minutes(t.arrive))))
                errors.push('Choose a time in the correct city before departure or after arrival.');
        }
        return errors;
    }
    function activityPreview() {
        const d = s.draft;
        if (!d)
            return add();
        const errors = conflicts(d);
        return page('Does this fit your day?', `Day ${d.day} · ${dateFor(d.day)}`, `<div class="panel stack"><h2>${esc(d.name)}</h2><p>${esc(d.time)} · ${d.duration} minutes · ${d.kind === 'place' ? 'Linked place' : d.kind === 'tour' ? 'Fixed tour pickup' : 'Free time'}</p><p class="quiet small">${esc(d.city || dayContext(d.day).leg.city)} · Asia/Tokyo</p>${d.dayTrip ? `<p class="small">Return day trip: ${d.dayTrip.depart}–${d.dayTrip.return}, ${d.dayTrip.travel} minutes of travel reserved.</p>` : ''}</div>${errors.length ? `<div class="error-box" role="alert"><h2>Change the time before adding.</h2>${errors.map(e => `<p>${esc(e)}</p>`).join('')}</div>` : '<p class="small quiet">No overlap in the sample. Opening hours and door-to-door travel remain unverified; this is not a feasibility guarantee.</p>'}${btn(s.editingId ? 'Save activity changes' : 'Add to my day', 'apply-activity', 'primary', errors.length ? 'disabled' : '')}${btn('Change details', d.kind === 'place' ? 'go:schedule' : 'go:' + d.kind, 'secondary')}${btn('Cancel', 'cancel-activity', 'plain')}`, d.kind === 'place' ? 'schedule' : d.kind, 'Change details');
    }
    function dates() { return page('Give your days a date.', 'The route can stay undated until you are ready.', `<form data-form="dates" class="stack"><label class="field">Start date<input name="date" type="date" required value="${s.dateDraft}"></label><p class="quiet small">Departure: ${esc(s.origin)} · Arrival: ${esc(s.end)} · Place timezone Asia/Tokyo. Exact flight/arrival instants are set separately, never inferred from a date alone.</p><button class="primary cursor-interaction" type="submit">Preview dates</button></form>`, s.plan ? 'plan' : 'overview', s.plan ? 'Day plan' : 'Trip overview'); }
    function datePreview() { return page('Put dates on the plan.', 'Day numbers and fixed booking instants are kept.', `<div class="panel stack"><p>Start date: ${esc(s.dateDraft)}</p><p>${s.days} relative days receive calendar dates.</p></div>${s.hotel ? '<p class="note">A recorded hotel uses fixed dates. Keep its original dates and review any mismatch.</p>' : ''}<p class="quiet small">Ambiguous or missing local times in daylight-saving regions require an explicit choice. No UTC midnight is invented.</p>${s.hotel && s.dateDraft !== s.date ? `<label class="choice"><input type="checkbox" data-decision ${s.decision ? 'checked' : ''}><span>Keep the original hotel booking dates and review the mismatch separately.</span></label>` : ''}${btn('Apply dates', 'apply-dates', 'primary', s.hotel && s.dateDraft !== s.date && !s.decision ? 'disabled' : '')}${btn('Keep relative days', s.plan ? 'go:plan' : 'go:overview', 'secondary')}`, 'dates', 'Start date'); }
    function edit() { return page('Adjust your route.', 'Structural changes stay separate from daily activities.', `<section>${routeDiagram(current())}</section><form data-form="edit" class="stack"><label class="field">Nights in the first Tokyo stay<input name="nights" type="number" min="1" max="${90 - current().days + current().legs[0].nights}" value="${current().legs[0].nights}" required></label><p class="quiet small">Preview the effect on days, connections, bookings and budget before applying. Other structural operations use the same impact contract.</p><button class="primary cursor-interaction" type="submit">Preview stay change</button></form>`, 'plan', 'Day plan'); }
    function proposed() { const next = clone(s.impactKind === 'route' ? candidate() : s.plan); if (s.impactKind === 'nights') {
        const delta = s.editNights - next.legs[0].nights;
        next.days += delta;
        next.legs[0].nights = s.editNights;
        next.complete = false;
    } return next; }
    function impacted() { return s.hotel || s.activities.length > 0 || s.stay || s.transport; }
    function impact() {
        const next = proposed();
        return page('Review what changes.', 'Your current plan stays intact until you apply.', `<div class="panel stack"><h2>${s.impactKind === 'route' ? routeText(next) : 'Time in Tokyo'}</h2><p>${s.days} → ${next.days} days · ${s.people} → ${next.people} travelers</p><p class="small quiet">Original budget stays ${s.baseline === null ? 'unset' : yen(s.baseline)}. ${next.complete ? 'Current forecast uses the selected estimate.' : 'Current forecast needs recalculation.'}</p></div>${impacted() ? `<section class="stack"><h2>Existing records need a decision</h2><p class="small quiet">This sample conservatively parks affected activities, accommodation and transport for review. Fixed booking dates and all source details stay intact. No external reservation is changed.</p><label class="choice"><input type="checkbox" data-decision ${s.decision ? 'checked' : ''}><span>Keep affected records in Needs review, with their original details.</span></label></section>` : '<p class="small quiet">No existing activities or booking records are affected in this empty plan.</p>'}<details><summary>Impact coverage</summary><p class="small quiet">Trip boundaries, days/nights, stays, transport, activities, day trips, wishlist, checklist, expenses, documents, reminders, participation assumptions, visa/re-entry and budget require review when affected. Production previews must report actual affected records and version their basis.</p></details>${btn('Apply route change', 'apply-impact', 'primary', impacted() && !s.decision ? 'disabled' : '')}${btn('Keep current plan', 'go:plan', 'secondary')}`, s.impactKind === 'route' ? 'route' : 'edit', 'Back to edit');
    }
    function explore() { return page('Keep your plan. Explore again.', 'Your chosen itinerary remains available as a read-only reference.', `<p>Returning to Exploring does not change bookings or mark them for review. A later route choice gets its own impact preview.</p>${btn('Return to Exploring', 'return-exploring')}${btn('Keep planning', 'go:plan', 'secondary')}`, 'ideas', 'Route ideas'); }
    function transport() { return page('Between the stays.', 'A transport block belongs to the route, separate from a visit.', `<form data-form="transport" class="stack"><label class="field">Mode<select name="mode"><option>Train</option><option>Bus</option><option>Flight</option><option>Private car</option></select></label><div class="form-pair"><label class="field">Departure<input name="depart" type="time" value="11:00" required></label><label class="field">Arrival<input name="arrive" type="time" value="14:00" required></label></div><label class="field">Group cost (JPY)<input name="cost" type="number" min="0" value="12000" required></label><p class="quiet small">Manual sample · Include station/airport access, waiting, changes and baggage when comparing door-to-door options. No live availability.</p><button class="primary cursor-interaction" type="submit">Save transport draft</button></form>`, 'plan', 'Day plan'); }
    function stay() { return page('Where you will stay.', 'Accommodation is a separate plan block.', `<form data-form="stay" class="stack"><label class="field">Accommodation name<input name="name" required placeholder="Your hotel or stay"></label><label class="field">Check-in time<input name="checkin" type="time" value="15:00" required></label><label class="field">Check-out time<input name="checkout" type="time" value="11:00" required></label><p class="quiet small">For ${visitLabel(dayContext().leg)}. This manual stay record is not a booking. Multiple stays, luggage gaps and fixed booking links need their own details.</p><button class="primary cursor-interaction" type="submit">Save stay draft</button></form>`, 'plan', 'Day plan'); }
    function money() { return page('Know where you stand.', 'Estimates, commitments and actual spending have different meanings.', `<div class="panel stack"><span class="quiet small">Original budget</span><strong class="amount">${s.baseline === null ? 'Not set' : yen(s.baseline)}</strong><p class="quiet small">${s.baseline === null ? 'Established only when you confirm a complete estimate.' : 'Kept from the first complete route confirmation.'}</p></div><div class="line-item"><span>Current estimate</span><strong>${s.plan ? (s.plan.complete ? yen(s.plan.total) : 'Incomplete — update costs') : 'No route chosen'}</strong></div><div class="line-item"><span>Actual spending</span><strong>Not entered</strong></div><p class="quiet small">No zero variance against an unset baseline. Booking commitments replace matching forecast costs; they are not added twice. Actual expense entry belongs to R1.3.</p>`); }
    function more() { return page('Everything else, within reach.', 'The trip stays the center of the experience.', `${row('sun', 'Today', 'R1.2 · Next activity, checklist and manual disruption recovery', 'module:today')}${row('ticket', 'Bookings & Needs review', 'Fixed times and records that need a decision', 'go:reservation')}${row('list-checks', 'Checklist', 'R1.2 · Preparation and execution tasks', 'module:checklist')}${row('folder-lock', 'Documents', 'R1.3 · Private files and explicit offline downloads', 'module:vault')}${row('bell', 'Reminders', 'R1.3 · Delivery settings and scheduled reminders', 'module:reminders')}${row('cloud-off', 'Offline & sync', 'Saved data, pending changes and recovery', 'go:sync')}${row('sparkles', 'App identity', 'Wayfold · New logo direction', 'go:logo')}`); }
    function modulePage() {
        const content = { today: ['Today, at a glance.', 'R1.2 execution design', 'Next activity → travel buffer → fixed booking → checklist. Delays preview flexible shifts; pinned items and hard bookings stay protected. A disruption offers nearby Backup places and door-to-door transport/cost deltas. An unanchored offline clock needs recovery before state-sensitive actions.'], checklist: ['Ready before you go.', 'R1.2 execution design', 'Tasks carry due context, source country and done state. A route or visa/re-entry change proposes affected tasks for review. Completion does not create bookings. Reminder delivery is R1.3.'], vault: ['Your documents, privately.', 'R1.3 design boundary', 'Personal identity documents default to Private. Download status is per file; itinerary availability does not imply files are available offline. Locked/revoked sessions hide protected content. OCR is a later capability.'], reminders: ['Remember the right things.', 'R1.3 design boundary', 'Separate overdue tasks, booking deadlines and delivery permissions. R1.2 persists generation-aware hooks; notification delivery and this screen are not part of B0.'] }[s.module || 'today'];
        return page(content[0], content[1], `<p>${content[2]}</p><p class="quiet small">Content contract only; this module is not an implemented interaction in this DUX-01 sample.</p>`, 'more', 'More');
    }
    function reservation() { return page('Bookings & Needs review.', 'Original reservation details remain unchanged.', `${s.hotel ? `<div class="panel stack"><h2>Recorded Hakone hotel</h2><p>12–13 Apr 2027 · Fixed booking</p><p class="quiet small">${s.needsReview ? 'Needs review after a structural change. Resolve against the latest plan; external changes must be handled separately.' : 'Protected by its original dates. Not moved automatically.'}</p></div>` : ''}${s.activities.filter(a => a.fixed).map(a => `<section class="panel stack"><h2>${esc(a.name)}</h2><p>Day ${a.day} · ${a.time} · Fixed pickup</p><p class="small">Pickup: ${esc(a.pickup || 'Not recorded')}</p><p class="small quiet">Included stops: ${esc(a.stops || 'Not recorded')} · ${a.meal ? 'Meal included' : 'Meal not marked included'}</p><p class="small quiet">Fixed booking details are retained. Changes need a separate booking decision.</p></section>`).join('')}${s.parked ? `<section class="stack"><h2>Retained for review</h2>${s.parked.activities.map(a => `<div class="line-item"><span>${esc(a.name)}<small>Original Day ${a.day} · ${esc(a.time)}${a.fixed ? ' · Fixed booking' : ''}</small></span><span>${a.duration} min</span></div>`).join('')}${(s.parked.stays || []).map(stay => `<p>Stay: ${esc(stay.name)} · Original check-in ${stay.checkin}</p>`).join('')}${(s.parked.transports || []).map(transport => `<p>Transport: ${esc(transport.mode)} · Original departure ${transport.depart}</p>`).join('')}<p class="quiet small">Resolve these records against the latest plan in the R1.2 booking/review flow. No record was deleted.</p></section>` : ''}${!s.hotel && !s.parked && !s.activities.some(a => a.fixed) ? '<div class="empty"><h2>No booking records yet.</h2><p class="quiet small">Choosing a route or adding a stay does not book anything.</p></div>' : ''}`, 'more', 'More'); }
    function sync() { return page('Saved, pending, or needs review?', 'One consistent status across the trip.', `<div class="panel stack"><h2>${statusText()}</h2><p class="small quiet">Saved itinerary and explicitly cached place details can be read offline. Live discovery, fresh sources and undownloaded files need a connection.</p></div><p class="small quiet">Device saved ≠ server synced. Pending actions retain their original intent until acknowledged. This sample does not perform real synchronization.</p>${s.conflict ? btn('Review preserved draft', 'go:conflict') : ''}`, 'more', 'More'); }
    function conflict() { return page('Your draft is still here.', 'A newer plan exists. Review again against the latest version.', `<div class="panel stack"><p>Your draft: ${s.editNights} Tokyo nights</p><p>Latest sample: 3 Tokyo nights · Newer version</p></div>${btn('Review on latest plan', 'repreview')}${btn('Discard local draft', 'go:discard', 'secondary')}<p class="small quiet">No stale preview is applied. A connection and current permissions are needed for production recovery.</p>`, 'sync', 'Sync details'); }
    function discard() { return page('Discard this local draft?', 'The synced trip and original bookings are kept.', `${btn('Discard only my draft', 'discard-draft')}${btn('Keep draft', 'go:conflict', 'secondary')}`, 'conflict', 'Conflict'); }
    function logo() { return page('Wayfold.', 'Two paths meet, then move forward together.', `<div class="logo-showcase"><img src="__TP_LOGO_DATA__" alt="TravelPartner Wayfold mark: a folded forward route with a warm orange facet"><span class="wordmark">TravelPartner</span></div><p class="quiet small">An abstract folded T and shared journey. Charcoal, white, one apricot facet. Designed to retain its silhouette at small sizes.</p>`, 'more', 'More'); }
    function saved() { return page('Your personal collection.', 'Reusable places across trips.', `<p>Save a personal place here, then choose a trip and add it to that trip’s Must-go or Backup list.</p><p class="quiet small">The global collection read contract is not available yet. This screen does not fabricate a populated global list. Trip places remain available from the trip’s Places tab.</p>${btn('Back to your trip', 'go:overview', 'secondary')}`, 'trips', 'Trips', true); }
    function profile() { return page('Your preferences.', 'Language, home timezone and preferred currency.', `<p class="quiet small">Optional nationality/residence is used only for visa guidance. Passport numbers are not requested here. Private documents belong in the protected vault.</p>${btn('Back to your trip', 'go:overview', 'secondary')}`, 'trips', 'Trips', true); }
    const renderers = { trips, new: newTrip, overview, essentials, ideas, route, compare, costs, plan, days, add, picker: () => placesPage(true), places: () => placesPage(false), place: placeDetail, manual: manualPlace, duplicate, schedule, daytrip, rest: () => simpleActivity('rest'), tour: () => simpleActivity('tour'), 'activity-preview': activityPreview, dates, 'date-preview': datePreview, edit, impact, explore, transport, stay, money, more, module: modulePage, reservation, sync, conflict, discard, logo, saved, profile };
    const baselineRenderers = { ...renderers };
    const details = createDux03Details({
      state: () => s, root, preview, btn, esc, page, markSaved,
      refresh: () => render(), persist: () => persist(), scenario: phase => scenario(phase),
      current, candidate, routes, places, resetFixtures, dayContext, visitLabel, dateFor, icon, row,
      baseline: baselineRenderers, brand, heading, nav, syncLine,
      routeText: () => routeText(current()), proposed, impacted,
      applyCoreImpact: () => coreChange('apply-impact')
    });
    Object.assign(renderers, details.renderers);
    function change(action) {
      s.toast = ''; details.ensure();
      if (details.change(action)) return;
      if (['locked', 'revoked'].includes(preview.network)) return;
      if (['completed', 'cancelled', 'archived', 'active'].includes(s.phase) && !(s.phase === 'active' && action.startsWith('save:')) && !/^(go:|nav:|day:|place:|idea:|tab:|filter:|category:)/.test(action)) {
        s.toast = 'Open a planning trip to change this part of the plan.'; return;
      }
      const before = details.fingerprint(); coreChange(action); details.afterCore(before);
    }
    function submit(id, values) {
      details.ensure();
      if (['locked', 'revoked'].includes(preview.network)) return;
      if (details.submit(id, values)) return;
      if (['completed', 'cancelled', 'archived', 'active'].includes(s.phase) && !['search', 'manual'].includes(id)) { s.toast = 'This part of the trip is read-only.'; return; }
      s.detail.error = '';
      const before = details.fingerprint(); coreSubmit(id, values); details.ensure(); details.afterCore(before);
    }
    function render() {
        const focused = app.contains(document.activeElement) ? document.activeElement : null;
        const focusKey = focused?.dataset.focusKey;
        const selection = focused && ['text', 'search'].includes(focused.type) ? [focused.selectionStart, focused.selectionEnd] : null;
        details.ensure(); details.syncControls();
        phone.style.setProperty('--reading', preview.reading + 'px');
        phone.style.setProperty('--rounding', preview.rounding + 'px');
        phone.classList.toggle('wireframe', preview.wireframe);
        caption.textContent = 'DUX-03 · Detailed journeys · Synthetic data';
        if (s.detail.release !== 'R1.3' && ['expense', 'expense-review', 'documents', 'document', 'document-view', 'document-form', 'reminders', 'reminder-form'].includes(s.screen)) s.screen = 'more';
        app.innerHTML = ['locked', 'revoked'].includes(preview.network) ? details.gate() : (renderers[s.screen] || overview)();
        if (s.detail.error && !app.querySelector?.('#tp-dux03-form-error')) {
            const form = app.querySelector?.('form');
            if (form) form.insertAdjacentHTML('beforebegin', `<p class="note error" id="tp-dux03-form-error" role="alert">${esc(s.detail.error)}</p>`);
        }
        if (s.toast && !['locked', 'revoked'].includes(preview.network))
            app.insertAdjacentHTML('afterbegin', `<div class="feedback" role="status">${esc(s.toast)}</div>`);
        root.querySelectorAll('[data-scenario]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.scenario === s.phase)));
        const mode = root.querySelector('[data-preview-mode]');
        if (mode)
            mode.value = preview.wireframe ? 'wireframes' : 'concept';
        for (const form of app.querySelectorAll?.('form[data-form]') || []) {
            if (s.detail.error) form.setAttribute('aria-describedby', 'tp-dux03-form-error');
            const values = s.forms?.[form.dataset.form];
            if (!values)
                continue;
            for (const field of form.elements) {
                if (!field.name)
                    continue;
                if (field.type === 'checkbox')
                    field.checked = Boolean(values[field.name]);
                else if (values[field.name] !== undefined)
                    field.value = values[field.name];
            }
        }
        const controls = [...(app.querySelectorAll?.('button,input,select') || [])];
        for (const [index, control] of controls.entries()) {
            control.dataset.focusKey = control.dataset.action || (control.name ? `${control.closest('form')?.dataset.form || 'choice'}:${control.name}` : control.dataset.recordChoice || `control:${index}`);
        }
        if (focused) {
            const target = controls.find(control => control.dataset.focusKey === focusKey && !control.disabled) || controls.find(control => !control.disabled);
            target?.focus({ preventScroll: true });
            if (selection && target?.setSelectionRange && ['text', 'search'].includes(target.type)) target.setSelectionRange(...selection);
        }
        const announcement = root.querySelector('[data-dux3-announcement]');
        if (announcement) announcement.textContent = ['locked', 'revoked'].includes(preview.network) ? 'Sign in again to continue.' : [app.querySelector?.('h1')?.textContent, s.detail.error, s.toast].filter(Boolean).join('. ');
        if (globalThis.lucide)
            globalThis.lucide.createIcons({ attrs: { width: 18, height: 18 } });
    }
    function persist() {
        const snapshot = { modelContent: { design: 'Monochrome Journeys · DUX-03', screen: s.screen, phase: s.phase, comparison: s.pair, chosen: s.plan?.id || null }, privateContent: { schema: 'tp-dux03-v1', state: clone(s), preview: clone(preview), routes: clone(routes) } };
        if (new TextEncoder().encode(JSON.stringify(snapshot)).byteLength > 15000)
            snapshot.privateContent = null;
        if (globalThis.openai?.setWidgetState)
            globalThis.openai.setWidgetState(snapshot).catch(() => { });
    }
    function restore(snapshot) {
        const data = snapshot?.privateContent;
        if (data?.schema !== 'tp-dux03-v1' || !renderers[data.state?.screen])
            return;
        if (!['exploring', 'planning', 'active', 'completed', 'cancelled', 'archived'].includes(data.state.phase))
            return;
        if (!Array.isArray(data.state.activities) || data.state.activities.length > 50)
            return;
        if (Array.isArray(data.routes) && data.routes.length === initialRoutes.length) {
          if (!data.routes.every(r => initialRoutes.some(x => x.id === r.id) && Array.isArray(r.legs) && r.legs.length > 0 && r.legs.length <= 30 && Number.isFinite(r.total))) return;
          routes.splice(0, routes.length, ...clone(data.routes));
        }
        s = { ...makeState(), ...data.state };
        details.ensure(); s.detail.busy = false; s.detail.busyToken += 1;
        for (const custom of s.customPlaces || [])
            if (!places.some(p => p.id === custom.id))
                places.push(custom);
        if (data.preview)
            Object.assign(preview, data.preview);
        return true;
    }
    function coreChange(action) {
        s.toast = '';
        if (action.startsWith('go:') || action.startsWith('nav:')) {
            const target = action.split(':')[1];
            const from = s.screen;
            if (target === 'places') {
                s.picker = false;
                if (['plan', 'overview', 'days'].includes(from)) {
                    const c = dayContext();
                    s.city = c.leg.city;
                    s.visit = c.leg.id;
                }
            }
            if (renderers[target])
                s.screen = target;
            return;
        }
        const [key, value] = action.split(':');
        if (key === 'idea') {
            s.returnTo = s.screen === 'compare' ? 'compare' : 'ideas';
            s.candidate = value;
            s.confirm = null;
            s.screen = 'route';
        }
        if (key === 'clear-pair')
            s.pair = [];
        if (key === 'use' || key === 'known') {
            if (s.plan && s.phase === 'planning') {
                s.screen = 'explore';
                return;
            }
            s.confirm = value;
            s.known = key === 'known';
        }
        if (key === 'cancel-confirm')
            s.confirm = null;
        if (key === 'finalize') {
            if (s.plan || s.phase === 'planning' || !s.origin || !s.end)
                return;
            const r = clone(candidate());
            s.plan = r;
            s.days = r.days;
            s.people = r.people;
            Object.assign(s, routeBoundary(r));
            s.phase = 'planning';
            if (s.baseline === null && !s.known)
                s.baseline = r.total;
            if (s.known)
                s.plan.complete = false;
            s.confirm = null;
            s.day = 1;
            s.screen = 'plan';
            s.toast = 'Route chosen. Your days are empty and ready to plan.';
            markSaved();
        }
        if (key === 'resume' && samePlan(candidate())) {
            s.phase = 'planning';
            if (s.baseline === null && !s.known) {
                s.baseline = candidate().total;
                s.plan.complete = true;
            }
            s.screen = 'plan';
            s.confirm = null;
            markSaved();
        }
        if (key === 'route-impact') {
            s.impactKind = 'route';
            s.decision = false;
            s.screen = 'impact';
        }
        if (key === 'return-exploring') {
            s.phase = 'exploring';
            s.screen = 'ideas';
            markSaved();
        }
        if (key === 'day-prev' && s.day > 1)
            s.day--;
        if (key === 'day-next' && s.day < s.days)
            s.day++;
        if (key === 'day') {
            s.day = Math.max(1, Math.min(s.days, Number(value)));
            s.screen = 'plan';
        }
        if (key === 'pick-place') {
            s.picker = true;
            s.screen = 'picker';
            s.placeTab = 'discover';
            s.mustOnly = false;
            const c = dayContext();
            s.city = c.leg.city;
            s.visit = c.leg.id;
            s.search = '';
            s.category = 'All';
        }
        if (key === 'toggle-daytrips')
            s.includeDayTrips = !s.includeDayTrips;
        if (key === 'tab')
            s.placeTab = value;
        if (key === 'filter' && value === 'must') s.mustOnly = !s.mustOnly;
        if (key === 'category')
            s.category = value;
        if (key === 'place') {
            s.placeId = value;
            s.screen = 'place';
            if (s.picker && writable()) coreChange('begin-schedule');
        }
        if (key === 'save') {
            if (value === 'none')
                delete s.wishlist[s.placeId];
            else
                s.wishlist[s.placeId] = value;
            markSaved(value === 'none' ? 'Removed from trip wishlist. Scheduled visits are kept.' : `Saved as ${value === 'must' ? 'Must-go' : 'Backup'} for this trip.`);
        }
        if (key === 'begin-schedule') {
            if (!writable())
                return;
            const p = place();
            const days = eligibleDays(p);
            const preferred = days.filter(d => assignmentLeg(d, p)?.id === s.visit);
            const day = preferred.includes(s.day) ? s.day : preferred[0] || days[0];
            if (s.picker && !preferred.includes(s.day)) { s.toast = 'This place does not fit the selected day and city visit. Choose another place or explicitly change the day first.'; s.screen = 'place'; return; }
            s.schedule = { day, time: '10:00', duration: p.duration };
            s.forms.schedule = { ...s.schedule };
            s.forms.daytrip = {};
            s.editingId = null;
            s.draft = null;
            s.tripDraft = null;
            s.screen = p.parent ? 'daytrip' : 'schedule';
        }
        if (key === 'start') {
            s.editingId = null;
            s.draft = null;
            delete s.forms[value];
            s.screen = value;
        }
        if (key === 'edit-activity' && writable()) {
            const original = s.activities.find(a => a.id === value);
            if (!original)
                return;
            if (original.fixed) {
                s.screen = 'reservation';
                return;
            }
            s.editingId = original.id;
            s.draft = clone(original);
            s.day = original.day;
            if (original.kind === 'place') {
                s.placeId = original.placeId;
                s.visit = original.legId;
                s.city = current().legs.find(l => l.id === original.legId)?.city || dayContext(original.day).leg.city;
                s.schedule = { day: original.day, time: original.time, duration: original.duration };
                s.forms.schedule = { ...s.schedule };
                const trip = s.dayTrips.find(t => t.id === original.dayTripId);
                s.tripDraft = trip ? { ...clone(trip), existingId: trip.id } : null;
                s.screen = 'schedule';
            }
            else {
                s.forms[original.kind] = { ...original };
                s.screen = original.kind;
            }
        }
        if (key === 'use-daytrip') {
            const trip = s.dayTrips.find(t => t.id === value);
            if (trip) {
                if (s.picker && trip.day !== s.day) { s.toast = 'This return day trip belongs to another day. Change the Plan day explicitly first.'; return; }
                s.tripDraft = { ...clone(trip), existingId: trip.id };
                s.schedule = { day: trip.day, time: '10:00', duration: place().duration };
                s.screen = 'schedule';
            }
        }
        if (key === 'use-existing') {
            s.placeId = 'sensoji';
            s.screen = 'place';
            if (!s.wishlist.sensoji)
                s.wishlist.sensoji = 'backup';
            markSaved('Existing place reused.');
            if (s.picker && writable()) coreChange('begin-schedule');
        }
        if (key === 'create-private' && s.manual) {
            const id = 'private-' + places.length;
            const custom = { id, ...s.manual, category: 'Private', duration: 60, note: 'Private, unverified place. Add hours and source details yourself.' };
            places.push(custom);
            s.customPlaces.push(custom);
            s.wishlist[id] = 'backup';
            s.placeId = id;
            s.screen = 'place';
            markSaved('Private place saved for this trip.');
            if (s.picker && writable()) coreChange('begin-schedule');
        }
        if (key === 'apply-activity' && s.draft && writable() && !conflicts(s.draft).length) {
            const d = clone(s.draft);
            s.sequence = (s.sequence || 0) + 1;
            d.id = s.editingId || 'activity-' + s.sequence;
            if (d.dayTrip) {
                d.dayTripId = d.dayTrip.existingId || 'daytrip-' + (s.dayTrips.length + 1);
                if (!d.dayTrip.existingId)
                    s.dayTrips.push({ ...d.dayTrip, id: d.dayTripId });
                delete d.dayTrip;
            }
            const index = s.activities.findIndex(a => a.id === s.editingId);
            if (index >= 0)
                s.activities[index] = d;
            else
                s.activities.push(d);
            if (d.placeId && !s.wishlist[d.placeId])
                s.wishlist[d.placeId] = 'backup';
            s.day = d.day;
            s.draft = null;
            s.editingId = null;
            s.screen = 'plan';
            markSaved('Saved in your day.');
        }
        if (key === 'cancel-activity') {
            const back = s.editingId || s.draft?.kind !== 'place' || s.picker ? 'plan' : 'place';
            s.draft = null;
            s.editingId = null;
            s.screen = back;
        }
        if (key === 'remove' && writable()) {
            const a = s.activities.find(item => item.id === value);
            if (a?.fixed) {
                s.toast = 'Fixed booking: review its booking record before removing.';
                return;
            }
            if (a?.placeId)
                s.wishlist[a.placeId] = 'backup';
            s.activities = s.activities.filter(item => item.id !== value);
            markSaved('Activity removed. Its place is kept in Backup.');
        }
        if (key === 'apply-dates') {
            if (s.plan && !writable()) {
                s.toast = 'Resume Planning before changing plan dates.';
                return;
            }
            if (s.hotel && s.dateDraft !== s.date && !s.decision)
                return;
            if (s.hotel && s.dateDraft !== s.date)
                s.needsReview = true;
            s.date = s.dateDraft;
            s.screen = s.plan ? 'plan' : 'overview';
            markSaved();
        }
        if (key === 'apply-impact' && (!impacted() || s.decision) && !s.conflict) {
            const next = proposed();
            s.plan = next;
            s.days = next.days;
            s.people = next.people;
            Object.assign(s, routeBoundary(next));
            s.phase = 'planning';
            if (s.baseline === null && next.complete)
                s.baseline = next.total;
            if (impacted()) {
                s.needsReview = true;
                const old = s.parked || { activities: [], dayTrips: [], stays: [], transports: [] };
                s.parked = { activities: [...old.activities, ...clone(s.activities)], dayTrips: [...old.dayTrips, ...clone(s.dayTrips)], stays: [...(old.stays || []), ...(s.stay ? [s.stay] : [])], transports: [...(old.transports || []), ...(s.transport ? [s.transport] : [])] };
                s.activities = [];
                s.dayTrips = [];
                s.stay = null;
                s.transport = null;
            }
            s.day = Math.min(s.day, s.days);
            s.confirm = null;
            s.screen = 'plan';
            markSaved();
        }
        if (key === 'module') {
            s.module = value;
            s.screen = 'module';
        }
        if (key === 'repreview') {
            if (preview.network === 'offline') {
                s.toast = 'Connect to review the latest plan.';
                return;
            }
            s.conflict = false;
            s.impactKind = 'nights';
            s.decision = false;
            s.screen = 'impact';
        }
        if (key === 'discard-draft') {
            s.conflict = false;
            s.editNights = 3;
            s.screen = 'plan';
            s.toast = 'Only the local draft was discarded.';
        }
    }
    function coreSubmit(form, values) {
        rememberForm(form, values);
        const n = value => Number(value);
        if (form === 'new') {
            s = makeState();
            s.name = String(values.name).trim();
            s.days = n(values.days);
            s.people = n(values.people);
            s.currency = values.currency;
            s.origin = '';
            s.end = '';
            s.wishlist = {};
            s.customPlaces = [];
            s.fresh = true;
            s.screen = 'overview';
            markSaved();
            s.toast = 'Sample route ideas use Tokyo → Kyoto. Set trip endpoints before comparison.';
        }
        if (form === 'search')
            s.search = String(values.query).trim();
        if (form === 'essentials') {
            s.origin = String(values.origin).trim();
            s.end = String(values.end).trim();
            s.screen = 'overview';
            markSaved();
        }
        if (form === 'manual') {
            s.manual = { name: String(values.name).trim(), city: String(values.city).trim(), address: String(values.address).trim(), source: String(values.source || '') };
            if (!current().legs.some(l => l.city === s.manual.city))
                s.manual.parent = s.city;
            if (s.manual.city === 'Tokyo' && /senso/i.test(s.manual.name))
                s.screen = 'duplicate';
            else
                change('create-private');
        }
        if (form === 'daytrip') {
            const p = place();
            const d = n(values.day);
            const c = dayContext(d);
            if ((s.picker && d !== s.day) || c.leg.id !== values.legId || c.transfer || !values.feasible || minutes(values.return) <= minutes(values.depart)) {
                s.toast = 'Choose a full day in the mother stay and confirm a valid return window.';
                return;
            }
            s.schedule = { day: d, time: '10:00', duration: p.duration };
            s.tripDraft = { legId: values.legId, city: p.city, day: d, depart: values.depart, return: values.return, travel: n(values.travel) };
            s.screen = 'schedule';
        }
        if (form === 'schedule') {
            if (s.screen !== 'schedule') return;
            const p = place();
            const d = n(values.day);
            if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(values.time || '') || !Number.isInteger(n(values.duration)) || n(values.duration) < 15 || n(values.duration) > 720) { s.detail.error = 'Enter a valid local time and a duration from 15 to 720 whole minutes. Your draft is kept.'; return; }
            if (s.picker && !s.editingId && d !== s.schedule.day) { s.toast = 'The selected Plan day is retained. Change the day in Plan explicitly before adding elsewhere.'; return; }
            if (!eligibleDays(p).includes(d)) {
                s.toast = 'Choose a day in this city or its mother stay.';
                return;
            }
            if (p.parent && (!s.tripDraft || s.tripDraft.day !== d)) {
                s.toast = 'Return day trip must match the selected day. Set it again.';
                s.screen = 'daytrip';
                return;
            }
            const c = dayContext(d);
            const context = (c.leg.city === p.city || p.parent === c.leg.city) ? c.leg : c.previous;
            s.schedule = { day: d, time: values.time, duration: n(values.duration) };
            s.draft = { kind: 'place', placeId: p.id, name: p.name, city: p.city, legId: context.id, day: d, time: values.time, duration: n(values.duration), fixed: false, ...(p.parent ? { dayTrip: clone(s.tripDraft) } : {}) };
            if (!p.parent && !s.editingId) {
                const issues = conflicts(s.draft);
                if (issues.length) { s.detail.error = issues.join(' '); s.screen = 'schedule'; return; }
                s.draft.needsReview = true;
                coreChange('apply-activity');
            } else s.screen = 'activity-preview';
        }
        if (form === 'rest' || form === 'tour') {
            s.draft = { kind: form, name: String(values.name).trim(), city: dayContext().leg.city, legId: dayContext().leg.id, day: s.day, time: values.time, duration: n(values.duration), fixed: form === 'tour', ...(form === 'tour' ? { pickup: values.pickup, stops: values.stops, meal: Boolean(values.meal) } : {}) };
            s.screen = 'activity-preview';
        }
        if (form === 'dates') {
            s.dateDraft = values.date;
            s.decision = false;
            s.screen = 'date-preview';
        }
        if (form === 'edit') {
            s.editNights = n(values.nights);
            if (s.editNights === s.plan.legs[0].nights) {
                s.toast = 'No stay length changed.';
                return;
            }
            if (s.days + s.editNights - s.plan.legs[0].nights > 90) {
                s.toast = 'This change exceeds the 90-day limit.';
                return;
            }
            s.impactKind = 'nights';
            s.decision = false;
            s.screen = 'impact';
        }
        if (form === 'transport') {
            if (minutes(values.arrive) <= minutes(values.depart)) {
                s.toast = 'Arrival must follow departure in this same-day sample.';
                return;
            }
            const c = dayContext();
            const bad = s.activities.some(a => a.day === s.day && ((minutes(a.time) < minutes(values.arrive) && minutes(a.time) + a.duration > minutes(values.depart)) || (c.transfer && ((a.legId === c.previous.id && minutes(a.time) + a.duration > minutes(values.depart)) || (a.legId === c.leg.id && minutes(a.time) < minutes(values.arrive))))));
            if (bad || s.dayTrips.some(t => t.day === s.day && minutes(t.depart) < minutes(values.arrive) && minutes(t.return) > minutes(values.depart))) {
                s.toast = 'This connection conflicts with a scheduled item or return day trip. Review those items first; fixed bookings stay unchanged.';
                return;
            }
            s.transport = { ...values, day: s.day };
            s.screen = 'plan';
            markSaved('Manual transport draft saved. No booking created.');
        }
        if (form === 'stay') {
            s.stay = { ...values, legId: dayContext().leg.id };
            s.screen = 'plan';
            markSaved('Manual accommodation draft saved. No booking created.');
        }
    }
    function scenario(phase) {
        s = makeState();
        s.phase = phase;
        if (phase === 'planning') {
            s.plan = clone(routes[0]);
            s.baseline = 186000;
            s.date = '2027-04-09';
            s.hotel = true;
        }
        s.screen = 'overview';
    }
    root.addEventListener('click', event => {
        const scenarioButton = event.target.closest('[data-scenario]');
        if (scenarioButton) {
            scenario(scenarioButton.dataset.scenario);
            persist();
            render();
            return;
        }
        const button = event.target.closest('[data-action]');
        if (!button || button.disabled)
            return;
        change(button.dataset.action);
        persist();
        render();
    });
    root.addEventListener('change', event => {
        const el = event.target;
        const form = el.closest?.('[data-form]');
        if (form)
            rememberForm(form.dataset.form, Object.fromEntries(new FormData(form).entries()));
        if (details.changeControl(el)) { persist(); render(); return; }
        const controls = ['[data-preview-mode]', '[data-preview-state]', '[data-pair]', '[data-compare-slot]', '[data-visit]', '[data-schedule-day]', '[data-daytrip-leg]', '[data-decision]', '[data-daytrip-discovery]'];
        if (!controls.some(selector => el.matches(selector))) {
            persist();
            return;
        }
        if (el.matches('[data-preview-mode]'))
            preview.wireframe = el.value === 'wireframes';
        if (el.matches('[data-preview-state]')) {
            preview.network = el.value;
            s.conflict = el.value === 'conflict';
            if (s.conflict) {
                if (!s.plan)
                    scenario('planning');
                s.conflict = true;
                s.editNights = 2;
            }
        }
        if (el.matches('[data-pair]')) {
            const id = el.dataset.pair;
            if (el.checked && s.pair.length < 2)
                s.pair.push(id);
            if (!el.checked)
                s.pair = s.pair.filter(item => item !== id);
        }
        if (el.matches('[data-compare-slot]')) {
            const index = Number(el.dataset.compareSlot);
            if (el.value !== s.pair[1 - index])
                s.pair[index] = el.value;
        }
        if (el.matches('[data-daytrip-discovery]'))
            s.includeDayTrips = el.checked;
        if (el.matches('[data-visit]')) {
            const l = current().legs.find(item => item.id === el.value);
            if (l) {
                s.visit = l.id;
                s.city = l.city;
                s.search = '';
            }
        }
        if (el.matches('[data-schedule-day]'))
            s.schedule.day = Number(el.value);
        if (el.matches('[data-daytrip-leg]')) {
            s.visit = el.value;
            if (s.forms.daytrip)
                delete s.forms.daytrip.day;
        }
        if (el.matches('[data-decision]'))
            s.decision = el.checked;
        persist();
        render();
    });
    root.addEventListener('input', event => { const form = event.target.closest?.('[data-form]'); if (form) rememberForm(form.dataset.form, Object.fromEntries(new FormData(form).entries())); if (event.target.matches('[data-live-ripple],[data-live-resolution]') && details.changeControl(event.target)) { persist(); render(); } });
    root.addEventListener('submit', event => { const form = event.target.closest('[data-form]'); if (!form)
        return; event.preventDefault(); if (!form.reportValidity())
        return; submit(form.dataset.form, Object.fromEntries(new FormData(form).entries())); persist(); render(); });
    if (!restore(globalThis.openai?.widgetState)) details.loadTask('basics');
    globalThis.addEventListener?.('openai:set_globals', event => { if (event.detail?.globals?.widgetState) {
        restore(event.detail.globals.widgetState);
        render();
    } });
    render();
    if (globalThis.__TP_DESIGN_TEST__)
        globalThis.__TP_DESIGN_TEST__ = { get state() { return s; }, preview, routes, places, renderers, render, change, submit, scenario, details, persist, restore, dayContext, eligibleDays, conflicts, visiblePlaces, visitLabel, confirmation, rememberForm };
})();
