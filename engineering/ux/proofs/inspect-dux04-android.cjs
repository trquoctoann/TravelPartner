/** Flat-pair inspection of synthetic native screen captures, not a whole-image WCAG audit. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {createRequire}=require('node:module');
const repo=path.resolve(__dirname,'../../..'),req=createRequire(path.join(repo,'apps/mobile/package.json'));
const {PNG}=req('pngjs'),{JSDOM}=req('jsdom');
const folder=fs.realpathSync(path.resolve(process.argv[2]||'.'));
assert(folder.startsWith(fs.realpathSync(path.join(repo,'.local/dux04-android'))+path.sep));
const report=JSON.parse(fs.readFileSync(path.join(folder,'results.json'),'utf8'));
assert(report.status==='PASS'||process.argv.includes('--completed-cases'),'Interrupted receipt requires an explicit completed-case-only inspection');
const tokens=JSON.parse(fs.readFileSync(path.join(__dirname,'../dux-02-tokens.json'),'utf8')).colors;
const rgb=c=>[1,3,5].map(i=>parseInt(c.slice(i,i+2),16));
const channelError=(a,b)=>Math.max(...rgb(a).map((v,i)=>Math.abs(v-rgb(b)[i])));
const lum=c=>rgb(c).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((v,n,i)=>v+n*[.2126,.7152,.0722][i],0);
const ratio=(a,b)=>{const [x,y]=[lum(a),lum(b)].sort((x,y)=>x-y);return(y+.05)/(x+.05);};
const buttonKinds={'continue-plan':true,'save-visit':true,shift:true,'fresh-preview':true,'back-ideas':false,shorten:false,'keep-draft':false,'reset-shift':false,'skip-walk':false,'cancel-shift':false,'apply-shift':true};
const delayOnly=process.argv.includes('--delay-only'),results=[],sampled=new Set();
for(const entry of report.cases){
 for(const capture of delayOnly?['top','bottom']:['top']){
 const dom=new JSDOM(fs.readFileSync(path.join(folder,entry.case+'-'+capture+'.xml'),'utf8'),{contentType:'application/xml'});
 const png=PNG.sync.read(fs.readFileSync(path.join(folder,entry.case+'-'+capture+'.png')));
 for(const node of dom.window.document.querySelectorAll('node')){
  const id=(node.getAttribute('resource-id')||'').split('/').at(-1);if(!(id in buttonKinds)||node.getAttribute('enabled')!=='true')continue;
  const sampleKey=entry.case+':'+id;if(sampled.has(sampleKey))continue;
  const b=(node.getAttribute('bounds')||'').match(/\d+/g)?.map(Number);if(!b||b[2]-b[0]<100||b[3]-b[1]<35)continue;
  const [x1,y1,x2,y2]=b,colors=new Map();
  for(let y=y1+9;y<Math.min(y2-9,png.height);y++)for(let x=x1+40;x<Math.min(x2-40,png.width);x++){
   const i=(y*png.width+x)*4,c='#'+[png.data[i],png.data[i+1],png.data[i+2]].map(v=>v.toString(16).padStart(2,'0')).join('');colors.set(c,(colors.get(c)||0)+1);
  }
  const ranked=[...colors].sort((a,b)=>b[1]-a[1]);if(!ranked.length)continue;
  const appearance=entry.metrics.appearance,fill=tokens[buttonKinds[id]?'action':'soft'][appearance],fg=tokens[buttonKinds[id]?'on-action':'ink'][appearance];
  assert(channelError(ranked[0][0],fill)<=1,entry.case+' '+id+' fill mismatch');
  const opaque=[...colors].filter(([c,n])=>n>25&&channelError(c,fg)<=1).sort((a,b)=>b[1]-a[1]);
  assert(opaque.length,entry.case+' '+id+' opaque text missing');
  const contrast=ratio(ranked[0][0],opaque[0][0]);assert(contrast>=4.5,entry.case+' '+id+' contrast');
  sampled.add(sampleKey);results.push({case:entry.case,capture,id,actualFill:ranked[0][0],actualText:opaque[0][0],contrast});
 }
 dom.window.close();
 }
}
assert(results.length>=5,'Insufficient sampled enabled controls');
if(delayOnly)for(const id of ['reset-shift','shorten','skip-walk','cancel-shift'])assert(results.some(x=>x.id===id),'Missing revised delay control: '+id);
const output={sourceRunStatus:report.status,scope:'Only cases appended as completed before any interruption',evidence:'Sampled opaque flat pairs only; antialiasing, photos, disabled controls and full-screen accessibility excluded',samples:results,minimumContrast:Math.min(...results.map(x=>x.contrast))};
const focusPath=path.join(folder,'keyboard-focused.xml');
if(fs.existsSync(focusPath)){
 const dom=new JSDOM(fs.readFileSync(focusPath,'utf8'),{contentType:'application/xml'});
 const target=[...dom.window.document.querySelectorAll('node')].find(n=>n.getAttribute('focused')==='true'&&n.getAttribute('resource-id'));
 assert(target,'No native focused target in receipt');
 const id=target.getAttribute('resource-id').split('/').at(-1),[x1,y1,x2]=target.getAttribute('bounds').match(/\d+/g).map(Number);
 const before=PNG.sync.read(fs.readFileSync(path.join(folder,'keyboard-before.png'))),after=PNG.sync.read(fs.readFileSync(path.join(folder,'keyboard-focused.png')));
 const expected=tokens[id==='continue-plan'?'on-action':'ink'].light;
 const count=png=>{let n=0;for(let y=y1+1;y<y1+5;y++)for(let x=x1+8;x<x2-8;x++){const i=(y*png.width+x)*4,c='#'+[png.data[i],png.data[i+1],png.data[i+2]].map(v=>v.toString(16).padStart(2,'0')).join('');if(channelError(c,expected)<=1)n++;}return n;};
 const b=count(before),a=count(after);assert(a>b+(x2-x1)*.5,'Native focus did not draw a visible top border');
 output.hardwareFocus={id,beforeInkPixels:b,focusedInkPixels:a,evidence:'Actual native Tab focused node plus added visible border and verified Enter destination; this is not TalkBack focus'};
 dom.window.close();
}
fs.writeFileSync(path.join(folder,'raster-analysis.json'),JSON.stringify(output,null,2));
console.log(JSON.stringify({samples:results.length,minimumContrast:output.minimumContrast},null,2));
