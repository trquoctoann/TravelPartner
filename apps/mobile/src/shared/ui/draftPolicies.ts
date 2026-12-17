import { sha256HexPure } from "@/platform/security/primitives";
import { draftTripId } from "./accountDraftStore";
import type { CheckpointEntry } from "./draftCheckpoint";

type Fields = Record<string, unknown>;
const object = (value:unknown):Fields => {
  if(!value||typeof value!=="object"||Array.isArray(value))throw new Error("Invalid editing draft.");
  return value as Fields;
};
function strings(value:unknown,keys:readonly string[]):Fields {
  const source=object(value),result:Fields={};
  for(const key of keys)if(typeof source[key]==="string")result[key]=source[key];
  return result;
}
function flags(value:unknown,keys:readonly string[]):Fields {
  const source=object(value),result:Fields={};
  for(const key of keys)if(typeof source[key]==="boolean")result[key]=source[key];
  return result;
}
function stringMap(value:unknown):Fields {
  const result:Fields={};
  for(const [key,item] of Object.entries(object(value))) {
    if(key.length>256||typeof item!=="string")throw new Error("Invalid editing field map.");
    result[key]=item;
  }
  return result;
}
function stringArray(value:unknown):readonly string[] {
  if(!Array.isArray(value)||value.some(v=>typeof v!=="string"))throw new Error("Invalid editing choices.");
  return value;
}
function dayContext(value:unknown):Fields|null {
  if(value===null)return null;
  const source=object(value),result=strings(source,["planId","legKey","side","dayTripKey"]);
  if(!Number.isSafeInteger(source.day)||Number(source.day)<1||Number(source.day)>90||!Number.isSafeInteger(source.planRevision))throw new Error("Invalid editing day context.");
  return {...result,day:source.day,planRevision:source.planRevision};
}
const money=(value:unknown)=>strings(value,["amount","currency","rate","source","observed","sourceType","rounding"]);
const tripFields=["title","destination","baseCurrency","travelersText","startTimezone","notes"];
const checklistFields=["title","notes","due_date","phase","linked_place_id","linked_booking_id"];
const bookingFields=["title","scheduled_day","provider_name","confirmation_ref","check_in_buffer_minutes","free_cancellation_deadline_utc","notes","target_kind","target_id","time_basis","duration_minutes","ambiguous_policy","nonexistent_policy","start_utc","end_utc","local_date","local_time","iana_timezone","linked_estimate_key","place_id","explicit_end_local_date"];
const lodgingFields=["name","address","latitude","longitude","check_in_local_date","check_in_local_time","check_out_local_date","check_out_local_time","iana_timezone","occupants","notes","leg_key","booking_id"];
const preferenceFlags=["backtracking_enabled","continuous_density_enabled","long_travel_enabled","missing_meal_enabled","peak_overlap_enabled"];
const recoveryFields=["title","duration_minutes","local_date","local_time","start_utc","end_utc","iana_timezone","day_index","notes","leg_key","execution_status","pinned","return_to_backup","remove_linked_schedule_items","reason"];
const optionalMap=(value:unknown)=>value===undefined?{}:stringMap(value);
const exploreInputs=["newTitle","newDays","newTravelers","newCity","newCountry","newTimezone","newNights","newStopEstimate","newStartBoundaryCode","newStartBoundaryCountry","newStartBoundaryTz","newEndBoundaryCode","newEndBoundaryCountry","newEndBoundaryTz","knownCity","knownCountry","knownTimezone","knownNights"];
const candidateInputs=["insertCity","insertCountry","insertTimezone","insertNights","insertEstimate","insertOverlap","dayTripBaseStop","dayTripCity","dayTripCountry","dayTripEstimate","costCategory","costAmountMinor","costCurrency","costFxRate"];
const metaInputKeys:Record<string,string>={titleInput:"meta.title",totalDaysInput:"meta.totalDays",travelersInput:"meta.travelers",startBoundaryCode:"meta.startBoundaryCode",startBoundaryCountry:"meta.startBoundaryCountry",startBoundaryTz:"meta.startBoundaryTz",endBoundaryCode:"meta.endBoundaryCode",endBoundaryCountry:"meta.endBoundaryCountry",endBoundaryTz:"meta.endBoundaryTz"};
function primitives(value:unknown,keys:readonly string[]):Fields {
  const source=object(value),result:Fields={};
  for(const key of keys)if(source[key]===null||["string","boolean"].includes(typeof source[key])||typeof source[key]==="number"&&Number.isFinite(source[key]))result[key]=source[key];
  return result;
}
function structureCommand(value:unknown):Fields {
  const source=object(value);
  if(!["CandidateInsertStop","CandidateRemoveStop","CandidateReorderStops","CandidateRemoveDayTrip","CandidateMergeAdjacentStops","InsertTripLeg","RemoveTripLeg","MoveTripLeg","AddDayTrip","ScheduleDayTrip","RemoveDayTrip","PromoteDayTripToTripLeg","DemoteTripLegToDayTrip"].includes(String(source.type)))throw new Error("Unsupported editing structure intent.");
  const result=primitives(source,["type","insert_index","stop_key","stop_id","day_trip_key","day_trip_id","first_stop_key","first_stop_id","second_stop_key","second_stop_id","duration_strategy","added_days","leg_key","leg_id","scheduled_day","return_minute_of_day","new_leg_key","new_leg_id","new_leg_timezone","nights","split_base_leg","return_leg_key","return_leg_id","target_base_leg_key","target_base_leg_id"]);
  for(const field of ["ordered_stop_keys","ordered_stop_ids","new_leg_order"])if(source[field]!==undefined)result[field]=stringArray(source[field]);
  for(const field of ["stop","new_leg","day_trip"])if(source[field]!==undefined){
    const nested=object(source[field]);result[field]={...primitives(nested,["stop_key","stop_id","leg_key","leg_id","day_trip_key","day_trip_id","base_leg_key","base_leg_id","city_code","country_code","timezone","nights","start_day","end_day","scheduled_day","return_minute_of_day","estimated_minor","overlap_lodging_minor","notes","purpose_note"]),...(nested.place_ids!==undefined?{place_ids:stringArray(nested.place_ids)}:{})};
  }
  if(source.redistributed_leg_nights!==undefined) {
    if(!Array.isArray(source.redistributed_leg_nights)||source.redistributed_leg_nights.some(pair=>!Array.isArray(pair)||pair.length!==2||typeof pair[0]!=="string"||!Number.isSafeInteger(pair[1])))throw new Error("Invalid editing night redistribution.");
    result.redistributed_leg_nights=source.redistributed_leg_nights;
  }
  return result;
}
function candidate(source:Fields):Fields {
  const dirty=source.dirtyKeys===undefined?[]:stringArray(source.dirtyKeys),result:Fields={...strings(source,candidateInputs),dirtyKeys:dirty};
  for(const [field,key] of Object.entries(metaInputKeys))if(dirty.includes(key)&&typeof source[field]==="string")result[field]=source[field];
  for(const [map,prefix,fields] of [["stopDrafts","stop:",["nights","estimatedMinor","overlapLodgingMinor"]],["transitDrafts","transit:",["estimatedMinor","durationMinutes","includedInMainTicket"]]] as const) {
    const clean:Fields={};
    for(const [id,value] of Object.entries(source[map]===undefined?{}:object(source[map]))) {
      const selected:Fields={},row=object(value);
      for(const field of fields)if(dirty.includes(`${prefix}${id}:${field}`)&&["string","boolean"].includes(typeof row[field]))selected[field]=row[field];
      if(Object.keys(selected).length)clean[id]=selected;
    }
    result[map]=clean;
  }
  result.dayContextsDraft=Object.fromEntries(Object.entries(optionalMap(source.dayContextsDraft)).filter(([day])=>dirty.includes(`dayContext:${day}`)));
  return result;
}

/** Explicit editing schemas only. Never serialize a saved row, preview or renewed consent. */
export function sanitizeDraftEntry(entry:CheckpointEntry):CheckpointEntry|null {
  if(draftTripId(entry.key)!==entry.trip||!Number.isSafeInteger(entry.revision)||entry.revision<0)throw new Error("Draft identity is not transferable.");
  const key=entry.key;
  let value:unknown;
  if(/^b53:[^:]+:record:(checklist|booking|lodging):/.test(key)) {
    const source=object(entry.value),family=key.split(":")[3];
    if(typeof source.id!=="string")throw new Error("Invalid editing record identity.");
    value={id:source.id,fields:strings(source.fields,family==="checklist"?checklistFields:family==="booking"?bookingFields:lodgingFields),
      ...(typeof source.basis==="string"?{basisFingerprint:sha256HexPure(source.basis)}:typeof source.basisFingerprint==="string"?{basisFingerprint:source.basisFingerprint}:{}),
      ...(family!=="checklist"?{money:money(source.money),...flags(source,["hard"])}:{})};
  } else if(/^b53:[^:]+:settings:/.test(key)) {
    const source=object(entry.value);value={...strings(source,["long","density"]),toggles:flags(source.toggles,preferenceFlags),...flags(source,["reset"])};
  } else if(/^b53:[^:]+:delay:/.test(key)) {
    const source=object(entry.value);value={...strings(source,["minutes"]),durations:stringMap(source.durations),decisions:{},dst:{}};
  } else if(/^b53:[^:]+:disruption:/.test(key)) {
    const source=object(entry.value);value={...strings(source,["trigger","minutes","resume","latitude","longitude"]),durations:stringMap(source.durations),days:stringMap(source.days),decisions:{},dst:{}};
  } else if(/^b53:[^:]+:transport:/.test(key)) {
    const source=object(entry.value);value={...strings(source,["from","to","plannedMode","newMode","plannedDuration","duration","service","buffer"]),planned:money(source.planned),quote:money(source.quote),cost:money(source.cost),...flags(source,["combined"]),detach:false,keep:false,dst:{}};
  } else if(/^b53:[^:]+:tour:/.test(key)) {
    const source=object(entry.value);value={...strings(source,["id","title","time","duration","notes","timezone"]),...flags(source,["pinned"]),context:dayContext(source.context),children:stringArray(source.children),meals:stringArray(source.meals)};
  } else if(/^b53:[^:]+:needs-review:/.test(key)) {
    value=strings(entry.value,["entry","action","kind","target","day","title","notes","start","end","zone"]);
  } else if(/^b53:[^:]+:(lifecycle|boundaries):/.test(key)) {
    value={...strings(entry.value,["start","end","startZone","endZone","action"]),confirmed:false,acknowledge:false,park:false};
  } else if(/^b53:[^:]+:recovery:/.test(key)) {
    const source=object(entry.value),payload=object(source.payload),clean:Fields={};
    for(const field of recoveryFields)if(["string","number","boolean"].includes(typeof payload[field]))clean[field]=payload[field];
    value={payload:clean,confirmed:false};
  } else if(key.startsWith("activity:")) {
    const source=object(entry.value);value={...strings(source,["id","title","time","duration","notes","basis","date","timezone","startUtc","endUtc"]),context:dayContext(source.context),fold:"REJECT",gap:"REJECT"};
  } else if(key.startsWith("private-place:")) {
    value=strings(entry.value,["queryText","manualName","manualCity","manualCountry","manualCategory","manualNotes","manualLat","manualLon"]);
  } else if(key==="create-trip-form") {
    value=strings(entry.value,tripFields);
  } else if(key.startsWith("trip-detail:")) {
    const source=object(entry.value);value={form:strings(source.form,tripFields),dirtyFields:flags(source.dirtyFields,tripFields)};
  } else if(/^(day-scroll:|ideas-scroll:|compare-scroll:)/.test(key)) {
    if(typeof entry.value!=="number"||!Number.isFinite(entry.value)||entry.value<0)throw new Error("Invalid editing scroll context.");
    value=entry.value;
  } else if(key.startsWith("plan-day:")) {
    value=dayContext(entry.value);
  } else if(key.startsWith("compare-pair:")) {
    value=stringArray(entry.value);
  } else if(/^form:[^:]+:explore$/.test(key)) {
    value={...strings(entry.value,exploreInputs),...flags(entry.value,["showCreateForm","showKnownForm"])};
  } else if(/^form:[^:]+:explore\//.test(key)) {
    value=candidate(object(entry.value));
  } else if(/^form:[^:]+:planning$/.test(key)) {
    const source=object(entry.value);value={...strings(source,["insertCity","insertCountry","insertTimezone","insertNights","newDtBaseLegKey","newDtCity","newDtCountry","newDtScheduleDay","newDtEstimateMinor","baselineInput","estimateLabel","estimateMinorInput","startDateInput"]),scheduleDayDraftByDt:optionalMap(source.scheduleDayDraftByDt)};
  } else if(/^form:[^:]+:wishlist$/.test(key)) {
    const source=object(entry.value);value={...strings(source,["selectedLegKey"]),...flags(source,["expandDayTrip"]),hoursDraftById:optionalMap(source.hoursDraftById)};
  } else if(/^form:[^:]+:structure$/.test(key)) {
    const source=object(entry.value);
    if(source.tripId!==entry.trip||typeof source.entityId!=="string"||!["candidate_route","trip_plan"].includes(String(source.targetKind)))throw new Error("Invalid editing structure identity.");
    value={...strings(source,["targetKind","tripId","entityId","summaryLabel"]),command:structureCommand(source.command)};
  } else if(/^form:[^:]+:places:/.test(key)) {
    value={...strings(entry.value,["tab","query","category","browseVisit"]),...flags(entry.value,["mustGo","includeDayTrips","chooseDay"])};
  } else return null;
  return {...entry,value};
}

/** A source digest detects change; it never grants authority to save the restored record. */
export function mergeRestoredExecutionDraft<T>(initial:T,restored:T):T {
  if(!restored||typeof restored!=="object")return restored;
  const {basisFingerprint,...fields}=restored as Fields;
  const original=initial as Fields,basis=original.basis;
  for(const nested of ["payload","fields"])if(fields[nested]&&typeof fields[nested]==="object"&&original[nested]&&typeof original[nested]==="object")fields[nested]={...object(original[nested]),...object(fields[nested])};
  return {...initial,...fields,...(typeof basisFingerprint==="string"&&typeof basis==="string"?{basis:sha256HexPure(basis)===basisFingerprint?basis:"SOURCE_REVIEW_REQUIRED"}:{})};
}
