/** Inspect native raster colors/metrics; requires a completed synthetic proof report. */
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { createRequire } = require("node:module");
const repo = path.resolve(__dirname, "../../..");
const req = createRequire(path.join(repo, "apps/mobile/package.json"));
const { PNG } = req("pngjs");
const { JSDOM } = req("jsdom");
const root = fs.realpathSync(path.resolve(process.argv[2] || "."));
const allowed = fs.realpathSync(path.join(repo, ".local/dux02-android"));
assert.ok(root.startsWith(allowed + path.sep), "Only ignored proof reports may be inspected");
const report = JSON.parse(fs.readFileSync(path.join(root,"results.json"),"utf8"));
assert.equal(report.status, "PASS");
const output = [];
let focusVisible = true;
const rgb = hex=>[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16));
const error = (a,b)=>Math.max(...rgb(a).map((v,i)=>Math.abs(v-rgb(b)[i])));
const luminance = hex=>rgb(hex).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
const contrast = (a,b)=>{const l=[luminance(a),luminance(b)].sort((a,b)=>a-b);return (l[1]+.05)/(l[0]+.05);};
for (const entry of report.cases) {
  const stem = `${entry.context}-${entry.mode}-top`;
  const xml = new JSDOM(fs.readFileSync(path.join(root,stem+".xml"),"utf8"), {contentType:"application/xml"}).window.document;
  const png = PNG.sync.read(fs.readFileSync(path.join(root,stem+".png")));
  const save = [...xml.querySelectorAll("node")].find(n=>(n.getAttribute("resource-id")||"").split("/").at(-1)==="save");
  if (!save || entry.mode === "locked") continue;
  const [x1,y1,x2,y2] = save.getAttribute("bounds").match(/\d+/g).map(Number);
  const colors = new Map();
  // Avoid curved corners and focus borders; keep the label and center fill.
  for (let y=y1+8; y<y2-8; y++) for(let x=x1+40; x<x2-40; x++) {
    const i=(y*png.width+x)*4;
    const color="#"+[png.data[i],png.data[i+1],png.data[i+2]].map(v=>v.toString(16).padStart(2,"0")).join("");
    colors.set(color,(colors.get(color)||0)+1);
  }
  const ranked = [...colors].sort((a,b)=>b[1]-a[1]);
  const dark = entry.runtime.appearance === "dark";
  const expectedFill = dark ? "#f0f0eb" : "#282a28";
  const expectedText = dark ? "#202220" : "#ffffff";
  if (entry.mode !== "unavailable") {
    // Report real raster values. This phone rounds each primary fill channel by
    // one level; allow at most 1/255, then independently check actual contrast.
    assert.ok(error(ranked[0][0],expectedFill)<=1, `${stem}: primary fill outside one-channel raster tolerance`);
    assert.ok((colors.get(expectedText)||0)>25, `${stem}: opaque text pixels missing`);
    assert.ok(contrast(ranked[0][0],expectedText)>=4.5, `${stem}: actual opaque text contrast`);
  }
  output.push({context:entry.context, mode:entry.mode, actualScale:entry.runtime.fontScale,
    primaryHeightDp:entry.primary_height_dp, dominant:ranked[0],
    specifiedFill:expectedFill, maxChannelError:error(ranked[0][0],expectedFill),
    actualFlatContrast:entry.mode==="unavailable"?null:contrast(ranked[0][0],expectedText),
    labelColorPixels:colors.get(expectedText)||0,
    titleLines:entry.runtime.observations["title:lines"],
    actionLines:entry.runtime.observations["save-text:lines"]});
  // Export component-only crops; never publish the phone's header/notifications.
  const frame=[...xml.querySelectorAll("node")].find(n=>(n.getAttribute("resource-id")||"").split("/").at(-1)==="component-frame");
  if(frame && entry.mode === "ready") {
    const [a,b,c,d]=frame.getAttribute("bounds").match(/\d+/g).map(Number);
    const crop=new PNG({width:c-a,height:d-b});
    PNG.bitblt(png,crop,a,b,c-a,d-b,0,0);
    fs.writeFileSync(path.join(root,stem+"-component.png"),PNG.sync.write(crop));
  }
}
assert.equal(output.length, report.cases.filter(c=>c.mode!=="locked").length,"Missing native primary raster observations");
for(const interaction of (report.interactions?.length ? report.interactions : report.interaction ? [report.interaction] : [])) {
  const pressed=PNG.sync.read(fs.readFileSync(path.join(root,interaction.pressed_capture)));
  const [x1,y1,x2,y2]=interaction.primary_bounds_px;
  const expected=interaction.appearance === "dark" ? "#f2f1ee" : "#202120";
  let exact=0;
  for(let y=y1+12;y<y2-12;y++) for(let x=x1+60;x<x2-60;x++) {
    const i=(y*pressed.width+x)*4;
    const color="#"+[pressed.data[i],pressed.data[i+1],pressed.data[i+2]].map(v=>v.toString(16).padStart(2,"0")).join("");
    if(error(color,expected)<=1)exact++;
  }
  assert.ok(exact>1000,"Held native press did not show selected neutral feedback");
  output.push({interaction:"pressed",expectedFill:expected,pixelsWithinOneChannel:exact});
  const focusStem=interaction.pressed_capture.replace("-pressed.png","-focus.png");
  const focus=PNG.sync.read(fs.readFileSync(path.join(root,focusStem)));
  const index=((y1+2)*focus.width+Math.floor((x1+x2)/2))*4;
  const ring="#"+[...focus.data.subarray(index,index+3)].map(v=>v.toString(16).padStart(2,"0")).join("");
  const ringExpected=interaction.appearance==="dark"?"#202220":"#ffffff";
  const visible = error(ring,ringExpected)<=1;
  focusVisible = focusVisible && visible;
  output.push({interaction:"focus",appearance:interaction.appearance,ring,expected:ringExpected,visible});
}
fs.writeFileSync(path.join(root,"pixel-analysis.json"),JSON.stringify(output,null,2));
console.log(JSON.stringify({status:focusVisible?"PASS":"FAILED",rasterCases:report.cases.filter(c=>c.mode!=="locked").length,output:path.join(root,"pixel-analysis.json")},null,2));
assert.ok(focusVisible,"Native focus ring missing at primary top center");
