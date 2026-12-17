package __PACKAGE__

import android.app.Activity
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.Spanned
import android.text.InputFilter
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.BaseInputConnection
import android.view.inputmethod.InputMethodManager
import android.content.Context
import android.widget.EditText
import android.widget.ScrollView
import com.facebook.react.ReactHost
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.modules.core.DeviceEventManagerModule
import com.facebook.react.views.textinput.ReactEditText
import org.json.JSONArray
import org.json.JSONObject
import java.lang.ref.WeakReference
import java.util.UUID

/** ADR-009: process RAM only. No Android/React saved state, IO, credential or queue authority. */
object TravelPartnerDraftCheckpoint {
  const val MAX_BYTES = 8 * 1024 * 1024
  const val MAX_ENTRIES = 128
  const val MAX_ENTRY_BYTES = 1024 * 1024
  const val MAX_FIELDS = 1024
  const val MAX_INPUT_BYTES = 256 * 1024
  const val DEADLINE_MS = 5000L
  private val main = Handler(Looper.getMainLooper())
  private val process = UUID.randomUUID().toString()
  private var runtime = ""
  private var context = WeakReference<ReactApplicationContext>(null)
  private var account: String? = null
  private var epoch = -1
  private var security = 0L
  private var capture = 0L
  private var deadline = 0L
  private var status = "IDLE"
  private var fields = JSONArray()
  private var observed = JSONArray()
  private var activity = WeakReference<Activity>(null)
  private var host = WeakReference<ReactHost>(null)
  private var transfer: ByteArray? = null
  private var transferredFrom = ""
  private var runtimes = 0L
  private var handoffs = 0L
  private var hydrations = 0L
  private var rendererRecoveries = 0L
  private var pendingFont=false
  @Synchronized fun bindActivity(owner:Activity) {activity=WeakReference(owner)}
  private data class FrozenInput(val view:WeakReference<EditText>,val filters:Array<InputFilter>,val enabled:Boolean)
  private val frozen = ArrayList<FrozenInput>()
  private fun unfreezeInputs() {
    val previous=frozen.toList();frozen.clear()
    main.post { for(record in previous)record.view.get()?.let { it.filters=record.filters;it.isEnabled=record.enabled } }
  }
  private fun freezeInputs() {
    val root=activity.get()?.window?.decorView ?: error("Unavailable editor")
    for(i in 0 until fields.length()) {
      val view=find(root,fields.getJSONObject(i).getInt("tag")) as? EditText ?: continue
      if(!view.isShown||!visible(view)&&!view.hasFocus())continue
      frozen.add(FrozenInput(WeakReference(view),view.filters,view.isEnabled))
      // Reject edits before delivery while the acknowledged runtime is being replaced.
      // No accepted native edit is dropped between the UI-thread barrier and teardown.
      view.filters=view.filters+InputFilter { _,_,_,dest,start,end -> dest.subSequence(start,end) }
      view.isEnabled=false
    }
  }

  private fun eraseTransfer() { transfer?.fill(0); transfer = null; transferredFrom = "" }
  private fun requireLease(lease: String) { check(lease.isNotEmpty() && lease == runtime) }
  private fun emit(name: String, payload: String) {
    val ctx = context.get() ?: return
    if (ctx.hasActiveReactInstance()) ctx.getJSModule(DeviceEventManagerModule.RCTDeviceEventEmitter::class.java).emit(name, payload)
  }
  private fun state() = JSONObject().put("process", process).put("runtime", runtime)
    .put("capture", capture).put("security", security).put("status", status)
    .put("runtimes",runtimes).put("handoffs",handoffs).put("hydrations",hydrations).put("rendererRecoveries",rendererRecoveries).put("pendingFont",pendingFont).toString()

  @Synchronized fun attach(ctx: ReactApplicationContext): String {
    unfreezeInputs()
    runtime = UUID.randomUUID().toString(); runtimes++; context = WeakReference(ctx); fields = JSONArray()
    observed = JSONArray(); deadline = 0L
    if (status != "SEALED") { eraseTransfer(); status = "IDLE" }
    else if(account==null) {eraseTransfer();status="IDLE"}
    return state()
  }
  @Synchronized fun authorize(lease: String, id: String, sessionEpoch: Int): String {
    requireLease(lease)
    if (account != null && (account != id || epoch != sessionEpoch)) {
      security++; capture++; eraseTransfer(); status = "IDLE"
    }
    if (transfer != null) {
      val header = JSONObject(transfer!!.toString(Charsets.UTF_8))
      if (header.optString("account", "") != id || header.optInt("epoch", -1) != sessionEpoch) {
        eraseTransfer(); status = "IDLE"
      }
    }
    account = id; epoch = sessionEpoch
    return state()
  }
  @Synchronized fun registerFields(lease: String, serialized: String) {
    requireLease(lease); check(serialized.toByteArray(Charsets.UTF_8).size <= MAX_ENTRY_BYTES)
    val value = JSONArray(serialized); check(value.length() <= MAX_FIELDS)
    for (i in 0 until value.length()) {
      val field = value.getJSONObject(i)
      check(field.getInt("tag") > 0 && field.getString("entry").length <= 1024 && field.getString("input").length <= 256)
    }
    fields = value
  }
  private fun find(root: View, id: Int): View? {
    if (root.id == id) return root
    if (root is ViewGroup) for (i in 0 until root.childCount) find(root.getChildAt(i), id)?.let { return it }
    return null
  }
  private fun visible(view: View): Boolean {
    val rect = Rect()
    return view.isShown && view.getGlobalVisibleRect(rect) && rect.width() > 0 && rect.height() > 0
  }
  private fun scroller(view:View):ScrollView? {
    var parent=view.parent
    while(parent is View) {if(parent is ScrollView)return parent;parent=(parent as View).parent}
    return null
  }
  private fun inputs(): JSONArray {
    val root = activity.get()?.window?.decorView ?: error("Unavailable editor")
    val result = JSONArray(); val registered = HashSet<Int>()
    for (i in 0 until fields.length()) {
      val binding = fields.getJSONObject(i); registered.add(binding.getInt("tag"))
      val view = find(root, binding.getInt("tag")) as? EditText ?: continue
      if (!view.isShown || !visible(view) && !view.hasFocus()) continue
      val text = view.text.toString()
      check(text.length <= MAX_INPUT_BYTES && text.toByteArray(Charsets.UTF_8).size <= MAX_INPUT_BYTES)
      result.put(JSONObject().put("entry", binding.getString("entry")).put("input", binding.getString("input"))
        .put("tag", view.id).put("text", text).put("start", view.selectionStart).put("end", view.selectionEnd)
        .put("compositionStart", BaseInputConnection.getComposingSpanStart(view.text))
        .put("compositionEnd", BaseInputConnection.getComposingSpanEnd(view.text)).put("focused", view.hasFocus())
        .put("scrollX",scroller(view)?.scrollX?:0).put("scrollY",scroller(view)?.scrollY?:0))
    }
    fun requireCovered(view: View) {
      if (!visible(view)) return
      // Signed-out credentials are deliberately outside the checkpoint inventory.
      if (view is EditText && account != null) check(registered.contains(view.id))
      if (view is ViewGroup) for (i in 0 until view.childCount) requireCovered(view.getChildAt(i))
    }
    requireCovered(root)
    check(result.toString().toByteArray(Charsets.UTF_8).size <= MAX_BYTES / 2)
    return result
  }
  @Synchronized private fun defer() {
    observed = JSONArray(); status = "DEFERRED"; deadline = 0L
    emit("TravelPartnerDraftStatus", state())
  }
  @Synchronized private fun dispatchCapture() {
    if (status != "CAPTURING") return
    try {
      observed = inputs()
      emit("TravelPartnerDraftCapture", JSONObject(state()).put("fields", observed).toString())
    } catch (_: Throwable) { defer() }
  }
  fun requestFontReload(owner: Activity, reactHost: ReactHost) {
    main.post {
      synchronized(this) {
        activity = WeakReference(owner); host = WeakReference(reactHost)
        if (status == "SEALED") {pendingFont=true;emit("TravelPartnerDraftStatus",state());return@synchronized}
        pendingFont=false
        capture++; status = "CAPTURING"; deadline = SystemClock.elapsedRealtime() + DEADLINE_MS
        val request = capture
        dispatchCapture()
        main.postDelayed({ synchronized(this) { if (status == "CAPTURING" && capture == request) defer() } }, DEADLINE_MS)
      }
    }
  }
  @Synchronized fun retry(lease: String) {
    requireLease(lease)
    val owner = activity.get() ?: return
    val reactHost = host.get() ?: return
    requestFontReload(owner, reactHost)
  }
  fun acknowledge(lease: String, request: Long, generation: Long, serialized: String, done: (Boolean) -> Unit) {
    main.post {
      synchronized(this) {
        var candidate:ByteArray?=null
        try {
          requireLease(lease)
          check(status == "CAPTURING" && capture == request && security == generation && SystemClock.elapsedRealtime() < deadline)
          val latest = inputs()
          if (latest.toString() != observed.toString()) { dispatchCapture(); done(false); return@synchronized }
          freezeInputs()
          val bytes = serialized.toByteArray(Charsets.UTF_8)
          candidate=bytes
          check(bytes.size + observed.toString().toByteArray(Charsets.UTF_8).size <= MAX_BYTES)
          val envelope = JSONObject(serialized)
          check(envelope.getInt("schema") == 1 && envelope.getString("runtime") == runtime)
          check(envelope.getString("process") == process)
          check(envelope.getLong("security") == security && envelope.getLong("capture") == capture)
          check(envelope.optString("account", "") == (account ?: "") && envelope.getInt("epoch") == epoch)
          val entries = envelope.getJSONArray("entries"); check(entries.length() <= MAX_ENTRIES)
          for (i in 0 until entries.length()) check(entries.getJSONObject(i).toString().toByteArray(Charsets.UTF_8).size <= MAX_ENTRY_BYTES)
          check(account != null || entries.length() == 0)
          check(SystemClock.elapsedRealtime()<deadline)
          eraseTransfer(); transfer = bytes; transferredFrom = runtime
          handoffs++
          status = "SEALED"; observed = JSONArray(); fields = JSONArray(); deadline = 0L
          // The synchronous detach query is already SEALED before ReactHost starts teardown.
          val task=host.get()?.reload("System fontScale changed") ?: error("Unavailable renderer")
          done(true)
          fun observeReload() {
            main.postDelayed({synchronized(this) recovery@{
              if(runtime!=lease)return@recovery
              if(!task.isCompleted())observeReload()
              else {
                val renderer=host.get()?.currentReactContext
                if((task.isFaulted()||task.isCancelled())&&context.get()?.hasActiveReactInstance()==true){
                  if(transferredFrom==lease)eraseTransfer()
                  unfreezeInputs();defer()
                } else if(renderer==null||!renderer.hasActiveReactInstance()) {
                  // Expo 52 can fault while destroying its JNI registry during reload. RN's
                  // completed reload task then leaves no attached surface. Keep the ACKed
                  // process RAM transfer and recreate only the Activity through public Android
                  // lifecycle APIs. New Hermes must still pass the ordinary lawful bootstrap.
                  // No retry of a Save, SDK modification, saved Bundle or process restart.
                  val currentOwner=activity.get()
                  if(currentOwner!=null&&!currentOwner.isFinishing&&!currentOwner.isDestroyed){
                    rendererRecoveries++;currentOwner.recreate()
                  }
                }
              }
            }},50)
          }
          observeReload()
        } catch (_: Throwable) {
          if(candidate===transfer)eraseTransfer() else candidate?.fill(0)
          unfreezeInputs();defer();done(false)
        }
      }
    }
  }
  @Synchronized fun consume(lease: String, id: String, sessionEpoch: Int, allowedTrips: String): String? {
    requireLease(lease)
    if (status != "SEALED" || transferredFrom == lease || account != id || epoch != sessionEpoch) return null
    val body = transfer?.toString(Charsets.UTF_8) ?: return null
    val value = JSONObject(body); val allowed = JSONArray(allowedTrips)
    val tripIds = (0 until allowed.length()).map { allowed.getString(it) }.toSet()
    val entries = value.getJSONArray("entries"); val retained = JSONArray()
    for (i in 0 until entries.length()) {
      val entry = entries.getJSONObject(i)
      if (!entry.has("trip") || entry.isNull("trip") || tripIds.contains(entry.getString("trip"))) retained.put(entry)
    }
    value.put("entries", retained)
    value.put("capture",capture).put("security",security)
    return value.toString()
  }
  @Synchronized fun finishHydration(lease:String,request:Long,generation:Long):Boolean {
    if(lease!=runtime||status!="SEALED"||transferredFrom==lease||capture!=request||security!=generation)return false
    eraseTransfer();status="IDLE";hydrations++;return true
  }
  @Synchronized fun invalidate(lease: String, id: String?, trip: String?, entryKey: String?) {
    if (lease != runtime) return
    val wasCapturing = status == "CAPTURING" || status == "DEFERRED"
    security++; capture++; observed = JSONArray(); deadline = 0L
    val body = transfer
    if (body != null && (id == null || account == id)) {
      if (trip == null && entryKey == null) eraseTransfer()
      else {
        val value = JSONObject(body.toString(Charsets.UTF_8)); val old = value.getJSONArray("entries"); val keep = JSONArray()
        for (i in 0 until old.length()) {
          val entry = old.getJSONObject(i)
          if ((trip == null || entry.optString("trip") != trip) && (entryKey == null || entry.getString("key") != entryKey)) keep.put(entry)
        }
        value.put("entries", keep); val replacement = value.toString().toByteArray(Charsets.UTF_8)
        body.fill(0); transfer = replacement
      }
    }
    if (id == null && trip == null && entryKey == null) { account = null; epoch = -1 }
    if(transfer==null)unfreezeInputs()
    if (transfer == null) status = if (wasCapturing) "DEFERRED" else "IDLE"
    emit("TravelPartnerDraftStatus", state())
  }
  @Synchronized fun controlledDetach(lease: String): Boolean = status == "SEALED" && transferredFrom == lease
  @Synchronized fun detach(lease: String) {
    if (lease != runtime) return
    if (!controlledDetach(lease)) { security++; capture++; eraseTransfer(); status = "IDLE" }
    fields = JSONArray(); observed = JSONArray(); context.clear()
  }
  @Synchronized fun inspect(lease: String): String { requireLease(lease); return state() }
  fun restoreInput(lease: String, tag: Int, start: Int, end: Int, compositionStart: Int, compositionEnd: Int, focused: Boolean, scrollX:Int, scrollY:Int) {
    val until=SystemClock.elapsedRealtime()+DEADLINE_MS
    fun restoreWhenLaidOut() {
      synchronized(this) {
        if (lease != runtime || account == null || status == "SEALED") return@synchronized
        val root = activity.get()?.window?.decorView ?: return@synchronized
        val view = find(root,tag) as? EditText
        if(view==null||!view.isShown||view.width==0||view.height==0) {
          if(SystemClock.elapsedRealtime()<until)main.postDelayed({restoreWhenLaidOut()},16)
          return@synchronized
        }
        // Restore after the new surface's layout. Values remain transient, not Android saved state.
        scroller(view)?.scrollTo(scrollX.coerceAtLeast(0),scrollY.coerceAtLeast(0))
        if (focused) {
          if(view is ReactEditText)view.requestFocusFromJS() else view.requestFocus()
          (view.context.getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager)?.showSoftInput(view,InputMethodManager.SHOW_IMPLICIT)
        }
        val length = view.text.length
        view.setSelection(start.coerceIn(0,length),end.coerceIn(0,length))
        if (compositionStart >= 0 && compositionEnd >= compositionStart && compositionEnd <= length)
          BaseInputConnection(view,false).setComposingRegion(compositionStart,compositionEnd)
      }
    }
    main.post {restoreWhenLaidOut()}
  }
}
