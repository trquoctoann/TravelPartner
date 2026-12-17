import type {NativeDraftPort,NativeDraftState,NativeDraftField} from "@/platform/drafts/nativeDraftCheckpoint";

/** Independent process-owned model retained outside destroyed React/JS stores. */
export class ProcessHolder implements NativeDraftPort {
  constructor(private readonly notify:(name:string,value:string)=>void){}
  state:NativeDraftState={process:"same-android-process",runtime:"",capture:0,security:0,status:"IDLE"};
  counter=0;account="";epoch=-1;transfer:string|null=null;origin="";acknowledgements:string[]=[];fields:NativeDraftField[]=[];
  attach(){if(this.transfer&&!this.account){this.transfer=null;this.state={...this.state,status:"IDLE"};}this.state={...this.state,runtime:`runtime-${++this.counter}`};return JSON.stringify(this.state);}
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
    const wasCapturing=this.state.status==="CAPTURING"||this.state.status==="DEFERRED";
    this.state={...this.state,security:this.state.security+1,capture:this.state.capture+1,status:wasCapturing?"DEFERRED":this.state.status};
    if(this.transfer&&(!account||this.account===account)){
      if(!trip&&!key)this.transfer=null;
      else{const body=JSON.parse(this.transfer);body.entries=body.entries.filter((e:{trip:string|null;key:string})=>(!trip||e.trip!==trip)&&(!key||e.key!==key));this.transfer=JSON.stringify(body);}
    }
    if(!account&&!trip&&!key){this.account="";this.epoch=-1;}
    if(!this.transfer)this.state={...this.state,status:wasCapturing?"DEFERRED":"IDLE"};
    this.notify("TravelPartnerDraftStatus",JSON.stringify(this.state));
  }
  controlledDetach(runtime:string){return this.state.status==="SEALED"&&this.origin===runtime;}
  retry(runtime:string){this.require(runtime);this.request();}
  request(fields=this.fields){
    if(this.state.status==="SEALED"){this.state={...this.state,pendingFont:true};this.notify("TravelPartnerDraftStatus",JSON.stringify(this.state));return;}
    this.fields=fields;this.state={...this.state,status:"CAPTURING",pendingFont:false,capture:this.state.capture+1};
    this.notify("TravelPartnerDraftCapture",JSON.stringify({...this.state,fields}));
  }
}
