"""Isolated JVM reproduction; never edits the installed SDK or package sources."""
import hashlib,json,os,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parents[2]
if len(sys.argv)!=2:raise SystemExit('Pass a fresh output directory below repository .local/')
out=(root/sys.argv[1]).resolve()
if not out.is_relative_to((root/'.local').resolve()):raise SystemExit('Output must stay below ignored .local/')
out.mkdir(parents=True,exist_ok=False)
core=root/'apps/mobile/node_modules/expo-modules-core/android/src/main/java'
source=core/'expo/modules/kotlin/jni/JNIDeallocator.kt';installed=source.read_text(encoding='utf8')
pins=json.loads((root/'apps/mobile/patches/locked-sdk-guards.json').read_text(encoding='utf8'))
pin=next(p for p in pins['packages'] if p['name']=='expo-modules-core')['files'][0]
actual=hashlib.sha256(source.read_bytes()).hexdigest()
assert actual in [pin['original_sha256'],pin['patched_sha256']],'Unexpected JNI source bytes'
original=installed.replace('synchronized(this@JNIDeallocator) {\n              destructorMap.remove(current)','synchronized(this) {\n              destructorMap.remove(current)')
assert hashlib.sha256(original.encode()).hexdigest()==pin['original_sha256']
assert original.count('synchronized(this) {')==4
fixed=original.replace('synchronized(this) {\n              destructorMap.remove(current)','synchronized(this@JNIDeallocator) {\n              destructorMap.remove(current)')
assert fixed!=original
cache=Path.home()/'.gradle/caches/modules-2/files-2.1'
def jar(group,name,version):return next((cache/group/name/version).rglob('*.jar'))
stdlib=jar('org.jetbrains.kotlin','kotlin-stdlib','1.9.25')
jars=[jar('org.jetbrains.kotlin','kotlin-compiler-embeddable','1.9.25'),stdlib,jar('org.jetbrains.kotlin','kotlin-script-runtime','1.9.25'),jar('org.jetbrains.kotlin','kotlin-reflect','1.6.10'),jar('org.jetbrains.intellij.deps','trove4j','1.0.20200330'),jar('org.jetbrains','annotations','13.0')]
harness='''package expo.modules.kotlin.jni
import java.lang.ref.PhantomReference
import java.lang.ref.WeakReference
import java.util.concurrent.atomic.AtomicBoolean
class ProbeDestructible(val run:()->Unit):Destructible {override fun deallocate(){run()}}
fun main(){
 val holder=JNIDeallocator();val observed=AtomicBoolean(false);val blocked=AtomicBoolean(false)
 val mapField=holder.javaClass.getDeclaredField("destructorMap").apply{isAccessible=true}
 val threadField=holder.javaClass.getDeclaredField("destructorThread").apply{isAccessible=true}
 @Suppress("UNCHECKED_CAST") val map=mapField.get(holder) as MutableMap<PhantomReference<Destructible>,WeakReference<Destructible>>
 val worker=threadField.get(holder) as Thread
 val retained=ArrayList<Destructible>();var queued:PhantomReference<Destructible>?=null
 retained.add(ProbeDestructible {
   val size=map.size;check(queued!!.enqueue());val deadline=System.nanoTime()+1_000_000_000L
   while(System.nanoTime()<deadline){
     if(map.size<size){observed.set(true);break}
     if(worker.state==Thread.State.BLOCKED){blocked.set(true);break}
     Thread.yield()
   }
 })
 repeat(3){retained.add(ProbeDestructible{})};retained.forEach{holder.addReference(it)}
 queued=map.keys.last();var failure="none"
 try{holder.close()}catch(e:Exception){failure=e.javaClass.simpleName;worker.interrupt()}
 worker.join(2000);check(!worker.isAlive)
 println("failure="+failure+";collector_mutated_during_close="+observed.get()+";collector_blocked_on_owner="+blocked.get()+";strong_references="+retained.size)
}
'''
rows=[]
for label,text in [('original',original),('proposed-owner-monitor',fixed)]:
 target=out/('jni-monitor-'+label+'-01');target.mkdir();classes=target/'classes';classes.mkdir()
 (target/'JNIDeallocator.kt').write_text(text,encoding='utf8',newline='\n');(target/'Probe.kt').write_text(harness,encoding='utf8',newline='\n')
 with (target/'compile.log').open('xb') as f:
  subprocess.run(['javac','-d',str(classes),str(core/'expo/modules/core/interfaces/DoNotStrip.java')],stdout=f,stderr=subprocess.STDOUT,check=True)
  subprocess.run(['java','-cp',os.pathsep.join(map(str,jars)),'org.jetbrains.kotlin.cli.jvm.K2JVMCompiler','-no-stdlib','-no-reflect','-jvm-target','17','-classpath',os.pathsep.join([str(stdlib),str(jars[-1]),str(classes)]),'-d',str(classes),str(target/'JNIDeallocator.kt'),str(target/'Probe.kt')],stdout=f,stderr=subprocess.STDOUT,check=True)
 r=subprocess.run(['java','-cp',os.pathsep.join([str(classes),str(stdlib)]),'expo.modules.kotlin.jni.ProbeKt'],capture_output=True,text=True,timeout=15,check=True)
 with (target/'run.log').open('x') as f:f.write(r.stdout+r.stderr)
 rows.append({'variant':label,'result':r.stdout.strip(),'source_sha256':hashlib.sha256(text.encode()).hexdigest()})
with (out/'jni-monitor-proposal-01.json').open('x') as f:json.dump({'locked_package':'expo-modules-core2.2.3','installed_source_sha256':actual,'original_source_sha256':pin['original_sha256'],'patched_source_sha256':pin['patched_sha256'],'scope':'Host JVM; exact locked original and approved owner-monitor source variants compiled in ignored copies; this probe does not edit installed dependencies; deterministic enqueue during close, not physical proof','results':rows},f,indent=2)
print(json.dumps(rows))
