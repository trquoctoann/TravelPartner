"""JDK execution of exact locked original/patched methods; no Android/GC timing claim."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
output = (root / sys.argv[1]).resolve()
assert output.is_relative_to((root / ".local").resolve())
output.mkdir(parents=True, exist_ok=False)
manifest = json.loads((root / "apps/mobile/patches/locked-sdk-guards.json").read_text(encoding="utf8"))
pkg = next(p for p in manifest["packages"] if p["name"] == "react-native")
sources = {}
for pin in pkg["files"]:
    text = (root / "apps/mobile/node_modules/react-native" / pin["path"]).read_text(encoding="utf8")
    assert hashlib.sha256(text.encode()).hexdigest() == pin["patched_sha256"]
    sources[Path(pin["path"]).name] = text


def method(text, signature):
    start = text.index(signature)
    brace = text.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


layout = sources["TextLayoutManager.java"]
edit = sources["ReactEditText.java"]
setter = method(layout, "public static void setCachedSpannableForTag(")
legacy_delete = method(layout, "public static void deleteCachedSpannableForTag(int reactTag)")
owned_delete = method(layout, "public static void deleteCachedSpannableForTag(int reactTag, @Nullable Spannable expected)")
finalizer = method(edit, "protected void finalize()")
original_layout = layout.replace("  /** Removes only the exact view generation that last published this cache entry. */\n  " + owned_delete + "\n\n", "")
original_edit = edit.replace("  @Nullable private SpannableStringBuilder mLastCachedSpannable;\n\n", "")
original_edit = original_edit.replace("getId(), mLastCachedSpannable", "getId()")
original_edit = original_edit.replace("    mLastCachedSpannable = sb;\n", "")
for pin in pkg["files"]:
    original = original_layout if pin["path"].endswith("TextLayoutManager.java") else original_edit
    assert hashlib.sha256(original.encode()).hexdigest() == pin["original_sha256"]
cache_lines = "    mLastCachedSpannable = sb;\n    TextLayoutManager.setCachedSpannableForTag(getId(), sb);"
assert cache_lines in edit
stubs = '''import java.util.concurrent.*;
@interface NonNull {} @interface Nullable {}
interface Spannable extends CharSequence {}
class SpannableStringBuilder implements Spannable {
 String text; SpannableStringBuilder(String text){this.text=text;}
 public int length(){return text.length();} public char charAt(int p){return text.charAt(p);}
 public CharSequence subSequence(int a,int b){return text.subSequence(a,b);}
 public boolean equals(Object b){return b instanceof SpannableStringBuilder&&text.equals(((SpannableStringBuilder)b).text);}
 public int hashCode(){return text.hashCode();}
}
class FLog{static void e(String tag,String value){}}
'''
harness = '''class Probe {
 public static void main(String[] args)throws Exception {
  boolean patched=args[0].equals("patched");
  ReactEditText old=new ReactEditText(42),current=new ReactEditText(42),uncached=new ReactEditText(42);
  SpannableStringBuilder a=new SpannableStringBuilder("equal"),b=new SpannableStringBuilder("equal");
  if(a==b||!a.equals(b))throw new AssertionError("Invalid identity test fixture");
  old.cache(a);current.cache(b);uncached.finalize();boolean nullSafe=TextLayoutManager.peek(42)==b;
  current.cache(b);old.finalize();boolean oldSafe=TextLayoutManager.peek(42)==b;
  TextLayoutManager.setCachedSpannableForTag(99,a);current.finalize();
  boolean ownRemoved=TextLayoutManager.peek(42)==null,unrelatedSafe=TextLayoutManager.peek(99)==a;
  ExecutorService pool=Executors.newFixedThreadPool(2);int lost=0;
  try {for(int i=0;i<1000;i++){
   ReactEditText retiring=new ReactEditText(42),replacement=new ReactEditText(42);retiring.cache(a);
   CountDownLatch start=new CountDownLatch(1);
   Future<?> retire=pool.submit(()->{try{start.await();}catch(InterruptedException e){throw new RuntimeException(e);}retiring.finalize();});
   Future<?> replace=pool.submit(()->{try{start.await();}catch(InterruptedException e){throw new RuntimeException(e);}replacement.cache(b);});
   start.countDown();retire.get();replace.get();if(TextLayoutManager.peek(42)!=b)lost++;
  }}finally{pool.shutdown();}
  if(!ownRemoved||!unrelatedSafe)throw new AssertionError("Cleanup semantics changed");
  if(patched&&(!nullSafe||!oldSafe||lost!=0))throw new AssertionError("Replacement generation lost");
  if(!patched&&(nullSafe||oldSafe))throw new AssertionError("Original lifetime hazard not reproduced");
  System.out.println("uncached_owner_safe="+nullSafe+";equal_text_distinct_owner_safe="+oldSafe+";own_removed="+ownRemoved+";unrelated_retained="+unrelatedSafe+";concurrent_attempts=1000;concurrent_lost="+lost);
 }
}'''
results = []
for label in ["original", "patched"]:
    folder = output / label
    folder.mkdir()
    deletion = owned_delete if label == "patched" else ""
    finalize = finalizer if label == "patched" else finalizer.replace("getId(), mLastCachedSpannable", "getId()")
    cache = cache_lines if label == "patched" else cache_lines.replace("    mLastCachedSpannable = sb;\n", "")
    code = stubs + "class TextLayoutManager {static boolean ENABLE_MEASURE_LOGGING=false;static String TAG=\"probe\";static ConcurrentHashMap<Integer,Spannable>sTagToSpannableCache=new ConcurrentHashMap<>();" + setter + legacy_delete + deletion + "static Spannable peek(int tag){return sTagToSpannableCache.get(tag);}}"
    code += "class ReactEditText{static boolean DEBUG_MODE=false;static String TAG=\"probe\";int id;SpannableStringBuilder mLastCachedSpannable;ReactEditText(int id){this.id=id;}int getId(){return id;}void cache(SpannableStringBuilder sb){" + cache + "}" + finalize + "}" + harness
    (folder / "Probe.java").write_text(code, encoding="utf8")
    compile = subprocess.run(["javac", "-d", str(folder), str(folder / "Probe.java")], capture_output=True, text=True, check=True)
    (folder / "compile.log").write_text(compile.stdout + compile.stderr, encoding="utf8")
    run = subprocess.run(["java", "-cp", str(folder), "Probe", label], capture_output=True, text=True, timeout=30, check=True)
    (folder / "run.log").write_text(run.stdout + run.stderr, encoding="utf8")
    results.append({"variant": label, "result": run.stdout.strip()})
receipt = {"scope": "Exact method bodies/actual cache-publication lines; minimal JVM Android-type stubs; deliberate finalizers and1000 two-thread replacement interleavings; not native GC scheduling or renderer proof", "results": results}
(output / "result.json").write_text(json.dumps(receipt, indent=2), encoding="utf8")
print(json.dumps(receipt))
