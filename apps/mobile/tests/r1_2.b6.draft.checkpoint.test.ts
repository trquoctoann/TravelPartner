import type {NativeDraftPort,NativeDraftState,NativeDraftField} from "@/platform/drafts/nativeDraftCheckpoint";

const mockListeners=new Map<string,Set<(value:string)=>void>>();
const mockEmitter={
  addListener:(name:string,listener:(value:string)=>void)=>{
    const group=mockListeners.get(name)??new Set();group.add(listener);mockListeners.set(name,group);
    return {remove:()=>group.delete(listener)};
  },
  emit:(name:string,value:string)=>{for(const listener of [...(mockListeners.get(name)??[])])listener(value);}
};
jest.mock("react-native",()=>({DeviceEventEmitter:mockEmitter,NativeModules:{},Platform:{OS:"android"}}));

/** Independent process-owned seam: JS module replacement does not recreate this holder. */
class ProcessHolder implements NativeDraftPort {
  state:NativeDraftState={process:"same-android-process",runtime:"",capture:0,security:0,status:"IDLE"};
  counter=0;account="";epoch=-1;transfer:string|null=null;origin="";acknowledgements:string[]=[];fields:NativeDraftField[]=[];
  attach(){this.state={...this.state,runtime:`runtime-${++this.counter}`};return JSON.stringify(this.state);}
  authorize(runtime:string,account:string,epoch:number){
    this.require(runtime);
    if(this.account&&(this.account!==account||this.epoch!==epoch)){this.transfer=null;this.state={...this.state,security:this.state.security+1,status:"IDLE"};}
    if(this.transfer){const header=JSON.parse(this.transfer);if(header.account!==account||header.epoch!==epoch){this.transfer=null;this.state={...this.state,status:"IDLE"};}}
    this.account=account;this.epoch=epoch;return JSON.stringify(this.state);
  }
  require(runtime:string){if(runtime!==this.state.runtime)throw new Error("Stale runtime lease");}
  inspect(runtime:string){this.require(runtime);return JSON.stringify(this.state);}
  registerFields(){/* Native text values come independently from the delivered input seam below. */}
  async acknowledge(runtime:string,capture:number,security:number,payload:string){
    this.require(runtime);
    if(capture!==this.state.capture||security!==this.state.security||this.state.status!=="CAPTURING")return false;
    this.transfer=payload;this.origin=runtime;this.acknowledgements.push(payload);this.state={...this.state,status:"SEALED"};return true;
  }
  async consume(runtime:string,account:string,epoch:number,trips:string){
    this.require(runtime);if(!this.transfer||this.origin===runtime||this.account!==account||this.epoch!==epoch)return null;
    const body=JSON.parse(this.transfer);const allowed=new Set(JSON.parse(trips) as string[]);
    body.entries=body.entries.filter((e:{trip:string|null})=>!e.trip||allowed.has(e.trip));
    body.capture=this.state.capture;body.security=this.state.security;return JSON.stringify(body);
  }
  finishHydration(runtime:string,capture:number,security:number){
    if(runtime!==this.state.runtime||capture!==this.state.capture||security!==this.state.security||!this.transfer)return false;
    this.transfer=null;this.state={...this.state,status:"IDLE"};return true;
  }
  invalidate(runtime:string,account:string|null,trip:string|null,key:string|null){
    if(runtime!==this.state.runtime)return;
    const wasCapturing=this.state.status==="CAPTURING";
    this.state={...this.state,security:this.state.security+1,capture:this.state.capture+1,status:wasCapturing?"DEFERRED":this.state.status};
    if(this.transfer&&(!account||this.account===account)){
      if(!trip&&!key)this.transfer=null;
      else{const body=JSON.parse(this.transfer);body.entries=body.entries.filter((e:{trip:string|null;key:string})=>(!trip||e.trip!==trip)&&(!key||e.key!==key));this.transfer=JSON.stringify(body);}
    }
    if(!account&&!trip&&!key){this.account="";this.epoch=-1;}
    mockEmitter.emit("TravelPartnerDraftStatus",JSON.stringify(this.state));
  }
  controlledDetach(runtime:string){return this.state.status==="SEALED"&&this.origin===runtime;}
  retry(runtime:string){this.require(runtime);this.request();}
  request(fields=this.fields){
    this.fields=fields;this.state={...this.state,status:"CAPTURING",capture:this.state.capture+1};
    mockEmitter.emit("TravelPartnerDraftCapture",JSON.stringify({...this.state,fields}));
  }
}
type Lifetime={store:typeof import("@/shared/ui/accountDraftStore");handoff:typeof import("@/shared/ui/draftCheckpoint");stop:()=>void};
function newJsRuntime(holder:ProcessHolder):Lifetime {
  let store!:Lifetime["store"],handoff!:Lifetime["handoff"];
  jest.isolateModules(()=>{store=require("@/shared/ui/accountDraftStore");handoff=require("@/shared/ui/draftCheckpoint");});
  return {store,handoff,stop:handoff.installDraftCheckpoint(holder)};
}
const ACCOUNT="draft-account",TRIP="draft-trip",KEY=`b53:${TRIP}:record:checklist:new`;
const draft=(title:string)=>({id:"new-record-id",basis:"saved record must not be transported",fields:{title,due_date:"2026-12-25",phase:"DURING",notes:"Non-PII draft",password:"excluded auth secret"},hard:true,money:{amount:""}});
async function settle(){for(let i=0;i<5;i++)await jest.runOnlyPendingTimersAsync();}
describe("ADR-009 independent native-holder / destroyed JS lifetime",()=>{
  let holder:ProcessHolder;let lifetimes:Lifetime[]=[];
  beforeEach(()=>{jest.useFakeTimers();mockListeners.clear();holder=new ProcessHolder();});
  afterEach(()=>{for(const runtime of lifetimes)runtime.stop();lifetimes=[];jest.useRealTimers();});
  function runtime(){const value=newJsRuntime(holder);lifetimes.push(value);return value;}
  it("captures latest native-delivered rapid edit, replaces the JS module store and hydrates exactly once after lawful identity/scope checks",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);
    old.store.writeAccountDraft(ACCOUNT,KEY,draft("Older JS value"));let rendered="Older JS value";
    old.handoff.registerCheckpointInput({}, {tag:7,entry:KEY,input:"record-title",read:()=>rendered,edit:value=>{rendered=value;old.store.writeAccountDraft(ACCOUNT,KEY,draft(value));}});
    old.handoff.setDraftEditorContext({entry:KEY,pathname:`/trips/${TRIP}/checklist/edit`,params:{}});
    holder.request([{tag:7,entry:KEY,input:"record-title",text:"Latest rapid Cà phê 東京",start:8,end:12,compositionStart:8,compositionEnd:12,focused:true,scrollY:170}]);
    await settle();expect(holder.acknowledgements).toHaveLength(1);
    expect(holder.transfer).toContain("Latest rapid Cà phê 東京");expect(holder.transfer).not.toContain("excluded auth secret");expect(holder.transfer).not.toContain("saved record must not be transported");
    old.handoff.detachDraftRuntime();old.stop();expect(old.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(holder.transfer).not.toBeNull();
    const next=runtime();expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();
    await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);
    expect(next.store.readAccountDraft(ACCOUNT,KEY)).toMatchObject({fields:{title:"Latest rapid Cà phê 東京",due_date:"2026-12-25"}});
    expect(next.handoff.takeRestoredInput(KEY,"record-title")).toMatchObject({start:8,end:12,compositionStart:8,compositionEnd:12,focused:true,scrollY:170});
    expect(next.handoff.takeRestoredDraftEditor()).toEqual({entry:KEY,pathname:`/trips/${TRIP}/checklist/edit`,params:{}});
    expect(next.handoff.takeRestoredDraftEditor()).toBeNull();
    expect(next.handoff.takeRestoredInput(KEY,"record-title")).toBeUndefined();expect(holder.transfer).toBeNull();
    await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);expect(holder.transfer).toBeNull();
  });
  it("waits for busy Save and cannot restore the successfully committed generation as another actionable Save",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);const submitted=draft("Save in flight");old.store.writeAccountDraft(ACCOUNT,KEY,submitted);
    const finish=old.handoff.beginDraftAction()!;holder.request();expect(holder.acknowledgements).toEqual([]);
    old.store.clearCommittedAccountDraft(ACCOUNT,KEY,submitted);finish();await settle();
    expect(holder.acknowledgements).toHaveLength(1);expect(JSON.parse(holder.transfer!).entries).toEqual([]);
    old.handoff.detachDraftRuntime();old.stop();const next=runtime();await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();
  });
  it("a known rolled-back busy action retains editing intent without submitting anything during hydration",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Retain after failed local save"));
    const finish=old.handoff.beginDraftAction()!;holder.request();expect(holder.acknowledgements).toEqual([]);finish();await settle();
    old.handoff.detachDraftRuntime();old.stop();const next=runtime();await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);expect(next.store.readAccountDraft(ACCOUNT,KEY)).toMatchObject({fields:{title:"Retain after failed local save"}});
  });
  it("explicit Cancel and trip revoke clear the corresponding native and JS generations while retaining unrelated lawful work",async()=>{
    const old=runtime();const other=`b53:other-trip:record:checklist:new`;
    await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP,"other-trip"]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Cancel me"));old.store.writeAccountDraft(ACCOUNT,other,draft("Retain unrelated"));
    const stale=old.store.draftLease(ACCOUNT,KEY);holder.request();await settle();old.store.clearTripPlanningDrafts(ACCOUNT,TRIP);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Late result must not return"),stale);
    expect(old.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(JSON.parse(holder.transfer!).entries.map((e:{key:string})=>e.key)).toEqual([other]);
    old.handoff.detachDraftRuntime();old.stop();const next=runtime();await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,["other-trip"]);expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(next.store.readAccountDraft(ACCOUNT,other)).toMatchObject({fields:{title:"Retain unrelated"}});
    next.store.clearAccountDraft(ACCOUNT,other);expect(next.store.readAccountDraft(ACCOUNT,other)).toBeNull();
  });
  it.each(["account switch","advanced session epoch","explicit logout"])("%s cannot hydrate an old protected handoff",async kind=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Protected temporary-lock intent"));holder.request();await settle();
    if(kind==="explicit logout")old.store.clearAllAccountDrafts();
    old.stop();const next=runtime();await next.handoff.hydrateDraftCheckpoint(kind==="account switch"?"another-account":ACCOUNT,kind==="advanced session epoch"?3:2,[TRIP]);expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();
  });
  it("stale runtime callbacks cannot purge a newer native checkpoint",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("First generation"));holder.request();await settle();old.stop();
    const next=runtime();await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);next.store.writeAccountDraft(ACCOUNT,KEY,draft("Second generation"));holder.request();await settle();const body=holder.transfer;
    old.store.clearAllAccountDrafts();expect(holder.transfer).toBe(body);expect(holder.transfer).toContain("Second generation");
  });
  it("does not consume a transfer before successful schema validation and lawful hydration",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Retained privately"));holder.request();await settle();old.stop();
    const corrupt=JSON.parse(holder.transfer!);corrupt.entries[0].trip=null;holder.transfer=JSON.stringify(corrupt);
    const next=runtime();await expect(next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP])).rejects.toThrow("Draft identity");
    expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(holder.transfer).not.toBeNull();next.store.clearAllAccountDrafts();expect(holder.transfer).toBeNull();
  });
  it("an anonymous empty reload cannot poison a later lawful account bootstrap",async()=>{
    const old=runtime();holder.request();await settle();expect(holder.transfer).not.toBeNull();old.stop();
    const next=runtime();await expect(next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP])).resolves.toBeUndefined();expect(holder.transfer).toBeNull();expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();
  });
  it("overflow and an unregistered editing family defer rather than truncate or acknowledge a destructive reload",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);const title="X".repeat(1024*1024);old.store.writeAccountDraft(ACCOUNT,KEY,draft(title));holder.request();await settle();
    expect(holder.acknowledgements).toEqual([]);expect(old.handoff.draftUpdateDeferred()).toBe(true);expect(old.store.readAccountDraft(ACCOUNT,KEY)).toMatchObject({fields:{title}});
    old.store.clearAccountDraft(ACCOUNT,KEY);old.store.writeAccountDraft(ACCOUNT,"unregistered-state",{text:"Kept in current runtime"});holder.request();await settle();expect(holder.acknowledgements).toEqual([]);
  });
  it("a delayed native claim cannot recreate a draft or navigation after received account purge",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Late claim"));
    old.handoff.setDraftEditorContext({entry:KEY,pathname:`/trips/${TRIP}/checklist/edit`,params:{}});holder.request();await settle();old.stop();
    const consume=holder.consume.bind(holder);let release!:(value:string|null)=>void;
    holder.consume=async(...args)=>{const raw=await consume(...args);return new Promise(resolve=>{release=()=>resolve(raw);});};
    const next=runtime();const pending=next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);await Promise.resolve();
    next.store.clearAllAccountDrafts();release(null);await pending;
    expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(next.handoff.takeRestoredDraftEditor()).toBeNull();expect(holder.transfer).toBeNull();
  });
  it("deduplicates concurrent lawful hydration so the second bootstrap cannot erase the first restored generation",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("One-use claim"));holder.request();await settle();old.stop();
    const next=runtime();await Promise.all([next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]),next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP])]);
    expect(next.store.readAccountDraft(ACCOUNT,KEY)).toMatchObject({fields:{title:"One-use claim"}});expect(holder.transfer).toBeNull();
  });
  it("does not transport arbitrary route parameters or a purged trip editor as navigation authority",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Private"));
    old.handoff.setDraftEditorContext({entry:KEY,pathname:`/trips/${TRIP}/checklist/edit`,params:{notes:"Private URL leak"}});holder.request();await settle();
    expect(JSON.parse(holder.transfer!).editor).toBeUndefined();expect(holder.transfer).not.toContain("Private URL leak");
    old.stop();const next=runtime();await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[]);expect(next.handoff.takeRestoredDraftEditor()).toBeNull();
  });
  it("a newer authorized scope claim fences an older in-flight wider claim",async()=>{
    const old=runtime();await old.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);old.store.writeAccountDraft(ACCOUNT,KEY,draft("Revoked scope"));holder.request();await settle();old.stop();
    const consume=holder.consume.bind(holder);let release!:()=>void;
    holder.consume=async(...args)=>{const raw=await consume(...args);if(JSON.parse(args[3]).length)return new Promise(resolve=>{release=()=>resolve(raw);});return raw;};
    const next=runtime();const wider=next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[TRIP]);await Promise.resolve();
    await next.handoff.hydrateDraftCheckpoint(ACCOUNT,2,[]);release();await wider;
    expect(next.store.readAccountDraft(ACCOUNT,KEY)).toBeNull();expect(holder.transfer).toBeNull();
  });
});
