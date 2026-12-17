import type { CheckpointEntry, DraftEditorContext } from "./draftCheckpoint";

const opaque=/^[-a-zA-Z0-9_:.]{1,128}$/;
const identities=new Set(["recordId","operationId","itemId","placeId","planId","legKey","dayTripKey"]);
function parameters(source:Readonly<Record<string,string>>):Record<string,string>|null {
  const result:Record<string,string>={};
  for(const [key,value] of Object.entries(source)) {
    if(["tripId","routeId","transitId"].includes(key))continue;
    const valid=identities.has(key)?opaque.test(value):key==="day"?/^\d{1,2}$/.test(value)&&Number(value)>=1&&Number(value)<=90:key==="planRevision"?/^\d{1,12}$/.test(value):key==="side"?["STAY","ORIGIN","DESTINATION"].includes(value):key==="returnTo"?value==="plan":false;
    if(!valid)return null;
    result[key]=value;
  }
  return result;
}
function belongs(pathname:string,params:Record<string,string>,entry:CheckpointEntry):boolean {
  if(pathname==="/trips/create")return entry.key==="create-trip-form";
  const recovery=/^\/trips\/conflict\/([-a-zA-Z0-9_]{1,128})$/.exec(pathname);
  if(recovery)return entry.key.startsWith("b53:")&&entry.key.endsWith(":"+recovery[1]);
  const route=/^\/trips\/([-a-zA-Z0-9_]{1,128})\/(.+)$/.exec(pathname);
  if(!route||entry.trip!==route[1])return false;
  const trip=route[1]!,screen=route[2]!,operation=params.operationId;
  if(screen==="checklist/edit"||screen==="records/booking"||screen==="records/lodging") {
    const family=screen==="checklist/edit"?"checklist":screen.slice("records/".length);
    return entry.key===`b53:${trip}:record:${family}:${operation??params.recordId??"new"}`;
  }
  if(["execution/delay","execution/disruption","execution/transport"].includes(screen))return entry.key===`b53:${trip}:${screen.slice("execution/".length)}:${operation??params.itemId}`;
  if(screen==="execution/tour")return entry.key===`b53:${trip}:tour:new`;
  if(screen==="settings"||screen==="lifecycle"||screen==="boundaries")return entry.key===`b53:${trip}:${screen}:${operation??"ordinary"}`;
  if(screen==="records/review")return entry.key===`b53:${trip}:needs-review:${operation??"ordinary"}`;
  if(screen==="plan/activity")return entry.key.startsWith(`activity:${trip}:${params.itemId??params.placeId??"rest"}:`);
  if(screen==="places/add")return entry.key.startsWith(`private-place:${trip}:`);
  if(screen==="places"||screen==="plan/choose-place"||/^places\/[-a-zA-Z0-9_]{1,128}$/.test(screen))return entry.key.startsWith(`form:${trip}:places:`);
  if(screen==="details")return entry.key===`trip-detail:${trip}`;
  if(screen==="explore")return entry.key===`form:${trip}:explore`;
  if(/^explore\/[-a-zA-Z0-9_]{1,128}$/.test(screen))return entry.key===`form:${trip}:${screen}`;
  if(screen==="plan/tools")return entry.key===`form:${trip}:planning`;
  if(screen==="wishlist/manage")return entry.key===`form:${trip}:wishlist`;
  if(screen==="plan/structure-preview")return entry.key===`form:${trip}:structure`;
  return false;
}

/** Reuse only opaque existing route identities; no form values or permission authority. */
export function lawfulDraftEditor(editor:DraftEditorContext|undefined,entries:readonly CheckpointEntry[],visibleKeys:readonly string[]=[]):DraftEditorContext|undefined {
  if(!editor)return;
  const params=parameters(editor.params??{});if(!params)return;
  const candidates=entries.filter(entry=>(!editor.entry||editor.entry===entry.key)&&belongs(editor.pathname,params,entry));
  const chosen=candidates.find(entry=>visibleKeys.includes(entry.key))??candidates[0];
  if(!chosen)return;
  return {entry:chosen.key,pathname:editor.pathname,params};
}

/** Context is independently scope checked and re-reads source without restoring submitted intent. */
export function lawfulDraftView(editor:DraftEditorContext|undefined,trips:readonly string[]):DraftEditorContext|undefined {
  if(!editor||editor.entry&&!editor.entry.endsWith(":navigation")&&editor.entry!=="account-navigation"&&editor.entry!=="create-trip-form")return;
  const params=parameters(editor.params??{});if(!params)return;
  if(["/","/trips","/trips/create","/trips/trash","/saved","/profile","/more/sync","/account/sessions","/diagnostics","/shell"].includes(editor.pathname))
    return {entry:editor.pathname==="/trips/create"?"create-trip-form":"account-navigation",pathname:editor.pathname,params};
  if(/^\/trips\/conflict\/[-a-zA-Z0-9_]{1,128}$/.test(editor.pathname))return {entry:"account-navigation",pathname:editor.pathname,params};
  const route=/^\/trips\/([-a-zA-Z0-9_]{1,128})(?:\/(.*))?$/.exec(editor.pathname);
  if(!route||!trips.includes(route[1]!))return;
  const screen=route[2]??"";
  if(!["","today","money","more","more/sync","plan","places","records/bookings","records/lodgings","checklist","trash","wishlist","explore","explore/compare","settings","lifecycle","boundaries","checklist/edit","records/booking","records/lodging","records/review","execution/delay","execution/disruption","execution/transport","execution/tour","plan/activity","plan/choose-place","places/add","details","plan/tools","plan/structure-preview","wishlist/manage"].includes(screen)&&!/^explore\/[-a-zA-Z0-9_]{1,128}$/.test(screen)&&!/^places\/[-a-zA-Z0-9_]{1,128}$/.test(screen)&&!/^plan\/transit\/[-a-zA-Z0-9_]{1,128}$/.test(screen))return;
  return {entry:`form:${route[1]}:navigation`,pathname:editor.pathname,params};
}
