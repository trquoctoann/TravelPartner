/** Host checks of the isolated native task harness, not physical accessibility/usability. */
import React from 'react';
import {AccessibilityInfo} from 'react-native';
import {act, cleanup, fireEvent, render} from '@testing-library/react-native';
let mockInitialURL:string|null=null;
jest.mock('expo-linking',()=>({getInitialURL:()=>Promise.resolve(mockInitialURL),parse:(value:string)=>({queryParams:Object.fromEntries(new URL(value).searchParams)})}));
jest.mock('expo-file-system',()=>({documentDirectory:'file:///proof/',writeAsStringAsync:()=>Promise.resolve()}));
jest.mock('./japan-concept-photo.jpg',()=>1,{virtual:true});
jest.mock('react-native-safe-area-context',()=>require('react-native-safe-area-context/jest/mock').default);
import App from './Dux04AndroidProof';
beforeEach(()=>{mockInitialURL=null;jest.useFakeTimers();jest.spyOn(AccessibilityInfo,'announceForAccessibility').mockImplementation(()=>{});jest.spyOn(AccessibilityInfo,'isScreenReaderEnabled').mockResolvedValue(false);});
afterEach(()=>{cleanup();jest.clearAllTimers();jest.useRealTimers();jest.restoreAllMocks();});
test('native place save is separate; valid time saves once directly to the selected day',async()=>{
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('nav-places'));fireEvent.press(s.getByTestId('sensoji-row'));fireEvent.press(s.getByTestId('save-must'));
 expect(s.getByText('Saved as Must-go. Not added to your day yet.')).toBeTruthy();
 fireEvent.press(s.getByTestId('begin-schedule'));fireEvent.press(s.getByTestId('day-2'));
 const input=s.getByTestId('start-time');fireEvent.changeText(input,'10:30');
 expect(s.getByTestId('start-time')).toBe(input); // An update must not remount the focused input.
 expect(s.getByText('Sensō-ji · Day 2 · 10:30 · 90 min')).toBeTruthy();
 fireEvent.press(s.getByTestId('save-visit'));fireEvent.press(s.getByTestId('save-visit'));
 await act(async()=>{jest.advanceTimersByTime(750);});
 expect(s.getByText('Day 2 of 8 · Tokyo · Stay 1')).toBeTruthy();expect(s.getByText('10:30 · Sensō-ji')).toBeTruthy();
 const metrics=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));
 expect(metrics.writes).toBe(1);expect(metrics.pending).toBe(true);
});
test('native Red requires a resolution and preserves the fixed museum time',async()=>{
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('nav-more'));fireEvent.press(s.getByTestId('today-more'));fireEvent.press(s.getByTestId('shift'));
 fireEvent.changeText(s.getByTestId('shift-minutes'),'60');
 expect(s.getByTestId('apply-shift').props.accessibilityState.disabled).toBe(true);
 fireEvent.press(s.getByTestId('shorten'));fireEvent.press(s.getByTestId('apply-shift'));await act(async()=>{jest.advanceTimersByTime(750);});
 expect(s.getByText('12:30–13:30 · 60 min · Flexible')).toBeTruthy();expect(s.getByText('13:30–15:30 · Museum admission')).toBeTruthy();
});
test('delay choices undo locally, reset stays open, and cancel never writes',async()=>{
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('nav-more'));fireEvent.press(s.getByTestId('today-more'));fireEvent.press(s.getByTestId('shift'));
 fireEvent.changeText(s.getByTestId('shift-minutes'),'60');
 fireEvent.press(s.getByTestId('shorten'));fireEvent.press(s.getByTestId('shorten'));
 expect(s.getByTestId('apply-shift').props.accessibilityState.disabled).toBe(true);
 fireEvent.press(s.getByTestId('skip-walk'));
 expect(s.getByTestId('apply-shift').props.accessibilityState.disabled).toBe(false);
 fireEvent.press(s.getByTestId('reset-shift'));
 expect(s.getByTestId('shift-minutes').props.value).toBe('0');
 expect(s.getByTestId('apply-shift').props.accessibilityState.disabled).toBe(true);
 expect(s.getByTestId('cancel-shift')).toBeTruthy();
 fireEvent.press(s.getByTestId('cancel-shift'));
 expect(s.getByText('11:30–13:00 · 90 min · Flexible')).toBeTruthy();
 const m=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));
 expect(m.writes).toBe(0);expect(m.pending).toBe(false);
 fireEvent.press(s.getByTestId('shift'));
 expect(s.getByTestId('shift-minutes').props.value).toBe('0');
 expect(s.queryByText('Undo shortening')).toBeNull();
 fireEvent.changeText(s.getByTestId('shift-minutes'),'60');fireEvent.press(s.getByTestId('shorten'));
 fireEvent.press(s.getByTestId('back'));
 expect(s.getByText('11:30–13:00 · 90 min · Flexible')).toBeTruthy();
 expect(JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ','')).writes).toBe(0);
});
test('saving a skipped activity is explicit and reset after a saved shift preserves that saved schedule',async()=>{
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('nav-more'));fireEvent.press(s.getByTestId('today-more'));fireEvent.press(s.getByTestId('shift'));
 fireEvent.changeText(s.getByTestId('shift-minutes'),'60');fireEvent.press(s.getByTestId('shorten'));fireEvent.press(s.getByTestId('apply-shift'));
 fireEvent.press(s.getByTestId('cancel-shift')); // unavailable during save
 await act(async()=>{jest.advanceTimersByTime(750);});
 expect(s.getByText('12:30–13:30 · 60 min · Flexible')).toBeTruthy();
 fireEvent.press(s.getByTestId('shift'));fireEvent.changeText(s.getByTestId('shift-minutes'),'10');fireEvent.press(s.getByTestId('reset-shift'));fireEvent.press(s.getByTestId('cancel-shift'));
 expect(s.getByText('12:30–13:30 · 60 min · Flexible')).toBeTruthy();
 fireEvent.press(s.getByTestId('shift'));fireEvent.press(s.getByTestId('skip-walk'));
 expect(s.getByText('Save changes')).toBeTruthy();
 fireEvent.press(s.getByTestId('apply-shift'));fireEvent.press(s.getByTestId('apply-shift'));
 await act(async()=>{jest.advanceTimersByTime(750);});
 expect(s.getByText('Riverside walk · Skipped')).toBeTruthy();
 expect(s.getByText('13:30–15:30 · Museum admission')).toBeTruthy();
 const m=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));
 expect(m.writes).toBe(2);expect(m.pending).toBe(true);
});
test('native keep-draft returns safely without clearing the supplied stale conflict',async()=>{
 mockInitialURL='travelpartner-dux04-proof://review?screen=conflict&state=conflict';
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('keep-draft'));
 const metrics=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));
 expect(metrics.screen).toBe('plan');expect(metrics.conflict).toBe(true);expect(metrics.pending).toBe(true);
});
test('native validation preserves a bad typed value and provides a correction reason',async()=>{
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('nav-places'));fireEvent.press(s.getByTestId('sensoji-row'));fireEvent.press(s.getByTestId('begin-schedule'));
 fireEvent.changeText(s.getByTestId('start-time'),'25:00');fireEvent.press(s.getByTestId('save-visit'));
 expect(s.getByTestId('start-time').props.value).toBe('25:00');expect(s.getByTestId('form-error').props.accessibilityRole).toBe('alert');
});
test('direct conflict fixture starts pending and cannot claim synced',async()=>{
 mockInitialURL='travelpartner-dux04-proof://review?screen=conflict';
 const s=render(<App/>);await act(async()=>{});
 const metrics=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));
 expect(metrics.screen).toBe('conflict');expect(metrics.conflict).toBe(true);expect(metrics.pending).toBe(true);
 expect(s.getByTestId('sync-line').props.accessibilityLabel).toBe('Draft saved, review needed');
});
test('omitted native proof destinations are unavailable rather than opening the wrong screen',async()=>{
 const s=render(<App/>);await act(async()=>{});
 expect(s.getByTestId('nav-money').props.accessibilityState.disabled).toBe(true);
 fireEvent.press(s.getByTestId('nav-money'));expect(s.getByText('Your current route')).toBeTruthy();
});
test('Plan entry selects a place directly into its existing day without a duplicate day choice',async()=>{
 mockInitialURL='travelpartner-dux04-proof://review?screen=plan&day=2';
 const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('add-place'));expect(s.getByTestId('filter-must')).toBeTruthy();expect(s.getByTestId('category-culture')).toBeTruthy();
 fireEvent.press(s.getByTestId('sensoji-row'));
 expect(s.getByText('For Day 2 · Tokyo · Stay 1')).toBeTruthy();expect(s.queryByTestId('day-1')).toBeNull();expect(s.queryByTestId('begin-schedule')).toBeNull();
 fireEvent.press(s.getByTestId('save-visit'));await act(async()=>{jest.advanceTimersByTime(750);});
 expect(s.getByText('Day 2 of 8 · Tokyo · Stay 1')).toBeTruthy();
});
test('comparison membership uses a checkbox and never adopts a different route',async()=>{
 const s=render(<App/>);await act(async()=>{});fireEvent.press(s.getByTestId('ideas-row'));
 expect(s.getByTestId('pair-scenic').props.accessibilityRole).toBe('checkbox');expect(s.getByText('Current route')).toBeTruthy();
 expect(s.getByTestId('pair-longer').props.accessibilityState.disabled).toBe(true);
 fireEvent.press(s.getByTestId('pair-direct'));fireEvent.press(s.getByTestId('pair-longer'));fireEvent.press(s.getByTestId('compare'));
 expect(s.getByText('8 days')).toBeTruthy();expect(s.getByText('10 days')).toBeTruthy();
 const m=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));expect(m.pair).toEqual(['scenic','longer']);expect(m.writes).toBe(0);
});
test('multiple pending changes distinguish blocked dependencies and independent work without a test-loader action',async()=>{
 mockInitialURL='travelpartner-dux04-proof://review?screen=conflict&state=conflict';const s=render(<App/>);await act(async()=>{});
 fireEvent.press(s.getByTestId('keep-draft'));fireEvent.press(s.getByTestId('sync-line'));
 expect(s.getByText('3 changes · Each keeps its own state')).toBeTruthy();expect(s.queryByTestId('simulate-conflict')).toBeNull();
 fireEvent.press(s.getByTestId('pending-dependent'));expect(s.getByText('Waiting for the earlier day-plan change')).toBeTruthy();expect(s.queryByTestId('apply-shift')).toBeNull();
 fireEvent.press(s.getByTestId('back-changes'));fireEvent.press(s.getByTestId('pending-checklist'));
 expect(s.getByText('Checklist · Waiting to sync')).toBeTruthy();
 const m=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));expect(m.pending).toBe(true);expect(m.conflict).toBe(true);expect(m.writes).toBe(0);
});
test('removing the ordinary preview page does not permit a conflicting booking interval',async()=>{
 const s=render(<App/>);await act(async()=>{});fireEvent.press(s.getByTestId('nav-places'));fireEvent.press(s.getByTestId('sensoji-row'));fireEvent.press(s.getByTestId('begin-schedule'));
 fireEvent.changeText(s.getByTestId('start-time'),'13:30');fireEvent.press(s.getByTestId('save-visit'));
 expect(s.getByTestId('form-error')).toBeTruthy();expect(s.getByTestId('start-time').props.value).toBe('13:30');
 const m=JSON.parse(s.getByTestId('proof-metrics').props.accessibilityLabel.replace('DUX04_METRICS ',''));expect(m.scheduled).toBe(false);expect(m.writes).toBe(0);
});
