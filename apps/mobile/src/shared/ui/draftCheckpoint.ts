import { DeviceEventEmitter, Platform } from "react-native";
import { utf8ByteLength } from "@/platform/security/primitives";
import { getNativeDraftCheckpoint, parseNativeDraftState, type NativeDraftField, type NativeDraftPort, type NativeDraftState } from "@/platform/drafts/nativeDraftCheckpoint";
import { clearAllAccountDrafts, discardJsDraftTierForControlledReload, draftTripId, listAccountDraftEntries, setDraftInvalidator, writeAccountDraft } from "./accountDraftStore";
import { sanitizeDraftEntry } from "./draftPolicies";
import { lawfulDraftEditor, lawfulDraftView } from "./draftEditorPolicy";

export interface CheckpointInput {
  readonly entry: string; readonly input: string; readonly tag: number;
  read(): string; edit(value: string): void;
}
export interface CheckpointEntry { readonly key: string; readonly trip: string | null; readonly revision:number; readonly value: unknown; }
export interface DraftEditorContext { readonly entry:string; readonly pathname:string; readonly params:Readonly<Record<string,string>>; }
export interface DraftEnvelope {
  readonly schema: 1; readonly process:string; readonly runtime: string; readonly security: number; readonly capture: number;
  readonly account: string; readonly epoch: number; readonly entries: readonly CheckpointEntry[];
  readonly fields: readonly Omit<NativeDraftField,"text" | "tag">[];
  readonly editor?:DraftEditorContext;
}
const inputs = new Map<object, CheckpointInput>();
let native: NativeDraftPort | null = null;
let state: NativeDraftState | null = null;
let identity: {account:string;epoch:number;trips:readonly string[]} | null = null;
let actions = 0;
let capturing = false;
let pendingHydratedFields: DraftEnvelope["fields"] = [];
const listeners = new Set<() => void>();
let captureSerial = 0;
let deferred = false;
let locallySealed=false;
let editorContext:DraftEditorContext|null=null;
let restoredEditor:DraftEditorContext|null=null;
let hydration:{key:string;promise:Promise<void>}|null=null;
let pendingRetry:ReturnType<typeof setTimeout>|null=null;
export function setDraftEditorContext(editor:DraftEditorContext|null):void {editorContext=editor;}
export function takeRestoredDraftEditor():DraftEditorContext|null {const value=restoredEditor;restoredEditor=null;return value;}
const lawfulEditor=lawfulDraftEditor;
const publish = () => { for (const listener of listeners) listener(); };
export const draftUpdateDeferred = () => deferred;
export const draftTextUpdateStatus = () => deferred ? "DEFERRED" : isDraftCaptureActive() ? "CAPTURING" : "IDLE";
export function subscribeDraftUpdate(listener: () => void) { listeners.add(listener);return () => {listeners.delete(listener);}; }
export function isDraftCaptureActive(): boolean { return capturing||locallySealed; }
export function beginDraftAction(): (() => void) | null {
  if (isDraftCaptureActive()) return null;
  actions++; let ended=false;
  return () => { if (!ended) {ended=true;actions--;if(actions===0&&deferred)setTimeout(retryDraftTextUpdate,0);} };
}
export function registerCheckpointInput(owner: object, input: CheckpointInput): () => void {
  inputs.set(owner,input);syncInputBindings();
  return () => {inputs.delete(owner);syncInputBindings();};
}
function syncInputBindings() {
  if (!native || !state) return;
  native.registerFields(state.runtime,JSON.stringify([...inputs.values()].map(({tag,entry,input})=>({tag,entry,input}))));
  // React layout effects register the complete new editor before this next-turn bridge call.
  // Native registration calls and retry retain bridge order; incomplete capture still defers.
  if(state.pendingFont&&state.status==="IDLE"&&inputs.size>0&&!pendingRetry)pendingRetry=setTimeout(()=>{
    pendingRetry=null;
    if(native&&state?.pendingFont&&state.status==="IDLE")native.retry(state.runtime);
  },0);
}
const transferable=sanitizeDraftEntry;
/** Covers the whole local action, including its original UI commit/rollback bookkeeping. */
export function withDraftAction<A extends unknown[],R>(action:(...args:A)=>Promise<R>):(...args:A)=>Promise<R|undefined> {
  return async(...args)=>{const finish=beginDraftAction();if(!finish)return;try{return await action(...args);}finally{finish();}};
}
function buildEnvelope(request: NativeDraftState, fields: readonly NativeDraftField[]): DraftEnvelope {
  const source=identity?listAccountDraftEntries(identity.account):[];
  const entries:CheckpointEntry[]=[];
  for(const entry of source){const clean=transferable(entry);if(!clean)throw new Error("An editing form is not ready for a text update.");entries.push(clean);}
  if(entries.length>128 || entries.some(e=>utf8ByteLength(JSON.stringify(e))>1024*1024)) throw new Error("Draft size exceeds the safe text update limit.");
  const keys=new Set(entries.map(e=>e.key));
  const ui=fields.filter(f=>keys.has(f.entry)).map(({tag:_tag,text:_text,...field})=>field);
  const editor=identity?(lawfulEditor(editorContext??undefined,entries,fields.map(f=>f.entry))??lawfulDraftView(editorContext??undefined,identity.trips)):undefined;
  const envelope:DraftEnvelope={schema:1,process:request.process,runtime:request.runtime,capture:request.capture,security:request.security,account:identity?.account??"",epoch:identity?.epoch??-1,entries,fields:ui,editor};
  if(utf8ByteLength(JSON.stringify(envelope))>8*1024*1024)throw new Error("Draft size exceeds the safe text update limit.");
  return envelope;
}
const nextTurn = () => new Promise<void>(resolve => setTimeout(resolve,0));
async function capture(raw: string) {
  const request=JSON.parse(raw) as NativeDraftState & {fields:NativeDraftField[]};
  if(!state || !native || request.runtime!==state.runtime || !Array.isArray(request.fields))return;
  if(request.capture<state.capture||request.security<state.security)return;
  state=request;
  const serial=++captureSerial;capturing=true;deferred=false;publish();
  const started=performance.now();
  const stillCurrent=()=>{
    if(serial!==captureSerial||performance.now()-started>=5000)throw new Error("Text size update is deferred.");
  };
  try {
    // Native's independent monotonic deadline is authoritative. No timeout forces teardown.
    while(actions>0) {await nextTurn();stillCurrent();}
    for(const field of request.fields) {
      const input=[...inputs.values()].find(i=>i.tag===field.tag && i.entry===field.entry && i.input===field.input);
      if(!input)throw new Error("Current editor is not ready for a text update.");
      if(input.read()!==field.text)input.edit(field.text);
      // Reconcile each native-delivered edit before the next setter can close over old form data.
      while(inputs.get([...inputs].find(([,i])=>i.tag===field.tag)?.[0]??{})?.read()!==field.text) {
        await nextTurn();stillCurrent();
      }
    }
    await nextTurn();
    if(serial!==captureSerial || !native)return;
    const latest=parseNativeDraftState(native.inspect(request.runtime));
    if(latest.capture!==request.capture || latest.security!==request.security || latest.status!=="CAPTURING")return;
    const accepted=await native.acknowledge(request.runtime,request.capture,request.security,JSON.stringify(buildEnvelope(request,request.fields)));
    if(accepted){state={...request,status:"SEALED"};locallySealed=true;}
  } catch {if(serial===captureSerial){deferred=true;publish();}}
  finally {if(serial===captureSerial){capturing=false;publish();}}
}
export function installDraftCheckpoint(port: NativeDraftPort | null = getNativeDraftCheckpoint()): () => void {
  if(pendingRetry){clearTimeout(pendingRetry);pendingRetry=null;}
  native=port;
  locallySealed=false;
  state=port?parseNativeDraftState(port.attach()):null;
  deferred=(!port&&Platform.OS==="android")||state?.status==="DEFERRED"||Boolean(state?.pendingFont);
  publish();
  setDraftInvalidator(target=>{
    if(pendingRetry){clearTimeout(pendingRetry);pendingRetry=null;}
    captureSerial++;capturing=false;
    if(native&&state){
      try {
        const lease=state.runtime;
        native.invalidate(lease,target.account,target.trip,target.key);
        const current=parseNativeDraftState(native.inspect(lease));
        if(current.runtime===lease){state=current;if(current.status!=="SEALED")locallySealed=false;deferred=current.status==="DEFERRED";publish();}
      } catch { /* Stale cleanup cannot acquire a newer runtime's native lease. */ }
    }
    if(target.account===null){identity=null;pendingHydratedFields=[];}
    if(target.account===null||target.account===identity?.account){
      const cleared=(key:string)=>(target.trip===null&&target.key===null)||target.key===key||Boolean(target.trip&&draftTripId(key)===target.trip);
      pendingHydratedFields=pendingHydratedFields.filter(f=>!cleared(f.entry));
      if(restoredEditor&&cleared(restoredEditor.entry))restoredEditor=null;
    }
  });
  const captureSub=DeviceEventEmitter.addListener("TravelPartnerDraftCapture",(raw:string)=>{void capture(raw);});
  const statusSub=DeviceEventEmitter.addListener("TravelPartnerDraftStatus",(raw:string)=>{
    const current=parseNativeDraftState(raw);if(current.runtime!==state?.runtime)return;
    if(current.capture<state.capture||current.security<state.security)return;
    state=current;
    if(current.status!=="CAPTURING"){captureSerial++;capturing=false;}
    if(current.status!=="SEALED")locallySealed=false;
    deferred=current.status==="DEFERRED";publish();
  });
  syncInputBindings();
  return ()=>{captureSub.remove();statusSub.remove();};
}
/** Called only after the existing lawful storage/session/scope bootstrap, before protected fields. */
export async function hydrateDraftCheckpoint(account: string, epoch: number, trips: readonly string[]): Promise<void> {
  const key=JSON.stringify([state?.runtime,account,epoch,[...trips].sort()]);
  if(hydration?.key===key)return hydration.promise;
  const promise=hydrateCurrentDraftCheckpoint(account,epoch,trips);
  hydration={key,promise};
  try {await promise;} finally {if(hydration?.promise===promise)hydration=null;}
}
async function hydrateCurrentDraftCheckpoint(account:string,epoch:number,trips:readonly string[]):Promise<void> {
  identity={account,epoch,trips};
  if(!native||!state)return;
  const serial=++captureSerial;
  state=parseNativeDraftState(native.authorize(state.runtime,account,epoch));
  const port=native,lease=state.runtime;
  const raw=await port.consume(lease,account,epoch,JSON.stringify(trips));
  if(native!==port||state?.runtime!==lease||serial!==captureSerial||identity?.account!==account||identity.epoch!==epoch)return;
  if(!raw)return;
  const value=JSON.parse(raw) as DraftEnvelope;
  if(value.schema!==1 || value.process!==state.process || value.account!==account || value.epoch!==epoch || !Array.isArray(value.entries)||value.entries.length>128)throw new Error("Draft handoff cannot be restored.");
  const current=parseNativeDraftState(port.inspect(lease));
  if(current.capture!==value.capture||current.security!==value.security||current.status!=="SEALED")return;
  const allowed=new Set(trips);const restored=new Set<string>();const cleanEntries:CheckpointEntry[]=[];
  for(const entry of value.entries){
    if(entry.trip&&!allowed.has(entry.trip))continue;
    const clean=transferable(entry);if(!clean)continue;
    cleanEntries.push(clean);restored.add(clean.key);
  }
  for(const clean of cleanEntries)writeAccountDraft(account,clean.key,clean.value);
  if(!native.finishHydration(state.runtime,value.capture,value.security)){
    clearAllAccountDrafts();throw new Error("Draft permission changed before hydration completed.");
  }
  state=parseNativeDraftState(native.inspect(state.runtime));deferred=state.pendingFont??false;
  pendingHydratedFields=Array.isArray(value.fields)?value.fields.filter(f=>restored.has(f.entry)):[];
  restoredEditor=lawfulEditor(value.editor,cleanEntries)??lawfulDraftView(value.editor,trips)??null;
  publish();
}
export function takeRestoredInput(entry:string,input:string) {
  const field=pendingHydratedFields.find(f=>f.entry===entry&&f.input===input);
  pendingHydratedFields=pendingHydratedFields.filter(f=>f!==field);return field;
}
export function restoreCheckpointInput(tag:number,field:DraftEnvelope["fields"][number]):void {
  if(native&&state)native.restoreInput?.(state.runtime,tag,field.start,field.end,field.compositionStart,field.compositionEnd,field.focused,field.scrollX??0,field.scrollY??0);
}
export function detachDraftRuntime(): void {
  if(pendingRetry){clearTimeout(pendingRetry);pendingRetry=null;}
  if(native&&state&&native.controlledDetach(state.runtime))discardJsDraftTierForControlledReload();
  else clearAllAccountDrafts();
}
export function retryDraftTextUpdate(): void {if(native&&state)native.retry(state.runtime);}
export function canRetryDraftTextUpdate():boolean{return Boolean(native&&state);}
/** Bounded counts only; no draft values, account identifiers or transfer payload. */
export function inspectDraftCheckpoint(): {status:string;runtimes:number;handoffs:number;hydrations:number;rendererRecoveries:number}|null {
  if(!native||!state)return null;
  try {const value=parseNativeDraftState(native.inspect(state.runtime));return {status:value.status,runtimes:value.runtimes??0,handoffs:value.handoffs??0,hydrations:value.hydrations??0,rendererRecoveries:value.rendererRecoveries??0};}
  catch{return null;}
}
