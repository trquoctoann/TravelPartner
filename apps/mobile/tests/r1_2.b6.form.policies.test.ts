import {sanitizeDraftEntry,mergeRestoredExecutionDraft} from "@/shared/ui/draftPolicies";
import {lawfulDraftEditor,lawfulDraftView} from "@/shared/ui/draftEditorPolicy";
const trip="trip-policy",base=`b53:${trip}:`;
const entry=(key:string,value:unknown)=>({key,trip:key==="create-trip-form"?null:trip,revision:4,value});
const cash={amount:"12.345",currency:"KWD",rate:"7.12345",source:"Supplied manual observation",observed:"2026-12-17T01:02:17Z",sourceType:"MANUAL_OVERRIDE",rounding:"ROUND_HALF_EVEN"};
describe("ADR-009 explicit all-family editing transport",()=>{
 it("retains booking interval/private-reference/money input without copying a saved source or authentication/preview authority",()=>{
  const clean=sanitizeDraftEntry(entry(base+"record:booking:new",{id:"booking-new",basis:'{"saved_record":"original"}',fields:{title:"予約",start_utc:"2026-12-17T01:00:17Z",end_utc:"2026-12-17T01:30:17Z",duration_minutes:"30",confirmation_ref:"Unsaved non-PII reference",access_token:"MUST_NOT_TRANSFER",raw_document:"MUST_NOT_TRANSFER"},money:{...cash,key:"MUST_NOT_TRANSFER"},hard:true,preview:{token:"MUST_NOT_TRANSFER"}}))!;
  expect(clean.value).toMatchObject({id:"booking-new",fields:{duration_minutes:"30",confirmation_ref:"Unsaved non-PII reference"},money:cash,hard:true});
  expect(JSON.stringify(clean)).not.toContain("MUST_NOT_TRANSFER");expect(JSON.stringify(clean)).not.toContain("saved_record");
  const changed=mergeRestoredExecutionDraft({basis:'{"saved_record":"new"}',fields:{iana_timezone:"Asia/Tokyo"}},clean.value as {basis:string;fields:Record<string,string>});
  expect(changed.basis).toBe("SOURCE_REVIEW_REQUIRED");expect(changed.fields).toMatchObject({iana_timezone:"Asia/Tokyo",duration_minutes:"30"});
  expect(mergeRestoredExecutionDraft({basis:'{"saved_record":"original"}'},clean.value as {basis:string}).basis).toBe('{"saved_record":"original"}');
 });
 it("keeps invalid-but-editable settings text and only the five proposed Yellow switches, without a submission receipt",()=>{
  const clean=sanitizeDraftEntry(entry(base+"settings:ordinary",{long:"15x",density:"13",toggles:{backtracking_enabled:false,continuous_density_enabled:true,long_travel_enabled:false,missing_meal_enabled:true,peak_overlap_enabled:false,red_errors_enabled:false},reset:false,submitted:"old receipt",pending:{id:"not authority"}}))!;
  expect(clean.value).toEqual({long:"15x",density:"13",toggles:{backtracking_enabled:false,continuous_density_enabled:true,long_travel_enabled:false,missing_meal_enabled:true,peak_overlap_enabled:false},reset:false});
 });
 it("retains delay and disruption typed proposals while requiring every source-bound decision and DST choice again",()=>{
  expect(sanitizeDraftEntry(entry(base+"delay:item",{minutes:"30",durations:{item:"15"},decisions:{item:{action:"SKIP_TO_BACKUP"}},dst:{item:{ambiguous_policy:"LATER"}}}))!.value).toEqual({minutes:"30",durations:{item:"15"},decisions:{},dst:{}});
  expect(sanitizeDraftEntry(entry(base+"disruption:item",{trigger:"CLOSURE",minutes:"10",resume:"2026-12-17T03:00:17Z",latitude:"13.7",longitude:"100.5",durations:{item:"12"},days:{item:"3"},decisions:{item:{action:"DEFER"}},dst:{item:{}}}))!.value).toMatchObject({trigger:"CLOSURE",resume:"2026-12-17T03:00:17Z",durations:{item:"12"},days:{item:"3"},decisions:{},dst:{}});
 });
 it("keeps planned/quote/exact transport costs distinct and clears detach/keep consent",()=>{
  const clean=sanitizeDraftEntry(entry(base+"transport:item",{from:"from",to:"to",plannedMode:"CAR",newMode:"TRAIN",plannedDuration:"15",duration:"40",planned:{...cash,amount:"150000"},quote:{...cash,amount:"350000"},cost:{...cash,amount:"20000"},service:"booking",buffer:"7",combined:true,detach:true,keep:true,dst:{item:{}}}))!;
  expect(clean.value).toMatchObject({planned:{amount:"150000"},quote:{amount:"350000"},cost:{amount:"20000"},duration:"40",combined:true,detach:false,keep:false,dst:{}});
 });
 it("reconstructs recovery payload from the currently saved operation without restoring renewed consent or preimages",()=>{
  const clean=sanitizeDraftEntry(entry(base+"recovery:operation",{payload:{title:"Edited title",duration_minutes:30,preview_input_hash:"OLD",expected_versions:{trip:1},optimisticEffects:{private:"old"}},confirmed:true}))!;
  expect(clean.value).toEqual({payload:{title:"Edited title",duration_minutes:30},confirmed:false});
  const restored=mergeRestoredExecutionDraft({payload:{kind:"FREE_REST",time_basis:"RELATIVE_DAY",title:"Current title"},confirmed:false},clean.value as {payload:Record<string,unknown>;confirmed:boolean});
  expect(restored.payload).toEqual({kind:"FREE_REST",time_basis:"RELATIVE_DAY",title:"Edited title",duration_minutes:30});expect(restored.confirmed).toBe(false);
 });
 it("retains typed boundaries and selected lifecycle intent but renews its confirmations",()=>{
  expect(sanitizeDraftEntry(entry(base+"boundaries:ordinary",{start:"2026-12-17T01:00:17Z",end:"2026-12-19T03:00:17Z",startZone:"Asia/Bangkok",endZone:"Asia/Tokyo",action:"trip.cancel",confirmed:true,acknowledge:true,park:true}))!.value).toMatchObject({startZone:"Asia/Bangkok",endZone:"Asia/Tokyo",action:"trip.cancel",confirmed:false,acknowledge:false,park:false});
 });
 it("preserves create/detail dirty field intent and comparison identities without arbitrary state",()=>{
  expect(sanitizeDraftEntry(entry("create-trip-form",{title:"New trip",notes:"Draft",password:"excluded",queryCache:{}}))!.value).toEqual({title:"New trip",notes:"Draft"});
  expect(sanitizeDraftEntry(entry(`trip-detail:${trip}`,{form:{title:"Dirty title",notes:"Dirty notes",secret:"excluded"},dirtyFields:{title:true,notes:true},savedTrip:{}}))!.value).toEqual({form:{title:"Dirty title",notes:"Dirty notes"},dirtyFields:{title:true,notes:true}});
  expect(sanitizeDraftEntry(entry(`compare-pair:${trip}`,["third","second"]))!.value).toEqual(["third","second"]);
 });
 it("binds a booking editor to its exact record and authorized trip, refusing private query values",()=>{
  const booking=entry(base+"record:booking:record-b",{id:"record-b",fields:{},money:cash});
  expect(lawfulDraftEditor({entry:"",pathname:`/trips/${trip}/records/booking`,params:{tripId:trip,recordId:"record-b"}},[booking])).toEqual({entry:booking.key,pathname:`/trips/${trip}/records/booking`,params:{recordId:"record-b"}});
  expect(lawfulDraftEditor({entry:"",pathname:"/trips/other/records/booking",params:{recordId:"record-b"}},[booking])).toBeUndefined();
  expect(lawfulDraftEditor({entry:booking.key,pathname:`/trips/${trip}/records/booking`,params:{recordId:"record-b",notes:"private"}},[booking])).toBeUndefined();
 });
 it("restores fresh post-Save context only inside an authorized trip without submitting its previous intent",()=>{
  expect(lawfulDraftView({entry:"",pathname:`/trips/${trip}/settings`,params:{}},[trip])).toEqual({entry:`form:${trip}:navigation`,pathname:`/trips/${trip}/settings`,params:{}});
  expect(lawfulDraftView({entry:"",pathname:`/trips/${trip}/settings`,params:{}},[])).toBeUndefined();
  expect(lawfulDraftView({entry:"",pathname:`/trips/${trip}/settings`,params:{payload:"private"}},[trip])).toBeUndefined();
 });
});
