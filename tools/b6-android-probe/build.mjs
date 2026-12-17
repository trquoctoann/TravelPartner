import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
const here=path.dirname(fileURLToPath(import.meta.url));
const repo=path.resolve(here,'../..');
const sdk=process.env.ANDROID_HOME || 'D:/Android/Sdk';
const output=path.resolve(repo,process.argv[2] || '.local/b6-20261217/probe');
const local=path.resolve(repo,'.local')+path.sep;
if(!output.toLowerCase().startsWith(local.toLowerCase())) throw new Error('Output must be below ignored .local/');
if(fs.existsSync(output)) throw new Error('Use fresh output; receipts are never overwritten');
fs.mkdirSync(path.join(output,'classes'),{recursive:true});
fs.mkdirSync(path.join(output,'dex'));
const jar=path.join(sdk,'platforms/android-35/android.jar');
const bt=path.join(sdk,'build-tools/35.0.0');
function run(command,args){
  const result=spawnSync(command,args,{stdio:'inherit',shell:command.endsWith('.bat')});
  if(result.error || result.status!==0) throw new Error(`${path.basename(command)} failed: ${result.error || result.status}`);
}
run('javac',['-classpath',jar,'-d',path.join(output,'classes'),path.join(here,'Probe.java')]);
run('jar',['cf',path.join(output,'classes.jar'),'-C',path.join(output,'classes'),'.']);
run(path.join(bt,'d8.bat'),['--lib',jar,'--output',path.join(output,'dex'),path.join(output,'classes.jar')]);
run(path.join(bt,'aapt2.exe'),['link','-I',jar,'--manifest',path.join(here,'AndroidManifest.xml'),'-o',path.join(output,'unsigned.apk')]);
run('jar',['uf',path.join(output,'unsigned.apk'),'-C',path.join(output,'dex'),'classes.dex']);
run(path.join(bt,'zipalign.exe'),['-f','4',path.join(output,'unsigned.apk'),path.join(output,'aligned.apk')]);
run('keytool',['-genkeypair','-keystore',path.join(output,'probe.keystore'),'-alias','b6probe','-keyalg','RSA','-keysize','2048','-validity','2','-storepass','android','-keypass','android','-dname','CN=B6 Disposable Probe']);
run(path.join(bt,'apksigner.bat'),['sign','--ks',path.join(output,'probe.keystore'),'--ks-key-alias','b6probe','--ks-pass','pass:android','--out',path.join(output,'probe.apk'),path.join(output,'aligned.apk')]);
run(path.join(bt,'apksigner.bat'),['verify',path.join(output,'probe.apk')]);
console.log(`Built test-only ${path.join(output,'probe.apk')}`);
