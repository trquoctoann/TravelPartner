package __PACKAGE__

import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import com.facebook.react.uimanager.ViewManager

class TravelPartnerDraftModule(private val context: ReactApplicationContext) : ReactContextBaseJavaModule(context) {
  private var lease = ""
  override fun getName() = "TravelPartnerDraftCheckpoint"
  @ReactMethod(isBlockingSynchronousMethod = true) fun attach(): String {
    val state = TravelPartnerDraftCheckpoint.attach(context)
    lease = org.json.JSONObject(state).getString("runtime")
    return state
  }
  @ReactMethod(isBlockingSynchronousMethod = true) fun authorize(runtime: String, account: String, epoch: Int): String =
    TravelPartnerDraftCheckpoint.authorize(runtime, account, epoch)
  @ReactMethod(isBlockingSynchronousMethod = true) fun invalidate(runtime: String, account: String?, trip: String?, key: String?) {
    TravelPartnerDraftCheckpoint.invalidate(runtime, account, trip, key)
  }
  @ReactMethod(isBlockingSynchronousMethod = true) fun controlledDetach(runtime: String): Boolean =
    TravelPartnerDraftCheckpoint.controlledDetach(runtime)
  @ReactMethod(isBlockingSynchronousMethod = true) fun inspect(runtime: String): String = TravelPartnerDraftCheckpoint.inspect(runtime)
  @ReactMethod fun registerFields(runtime: String, fields: String) { try { TravelPartnerDraftCheckpoint.registerFields(runtime, fields) } catch (_: Throwable) { /* Capture will fail closed. */ } }
  @ReactMethod fun acknowledge(runtime: String, capture: Double, security: Double, payload: String, promise: Promise) {
    TravelPartnerDraftCheckpoint.acknowledge(runtime, capture.toLong(), security.toLong(), payload) { promise.resolve(it) }
  }
  @ReactMethod fun consume(runtime: String, account: String, epoch: Int, trips: String, promise: Promise) {
    try { promise.resolve(TravelPartnerDraftCheckpoint.consume(runtime, account, epoch, trips)) }
    catch (_: Throwable) { promise.reject("DRAFT_HANDOFF_UNAVAILABLE", "Your text size update could not be restored.") }
  }
  @ReactMethod(isBlockingSynchronousMethod = true) fun finishHydration(runtime:String,capture:Double,security:Double):Boolean =
    TravelPartnerDraftCheckpoint.finishHydration(runtime,capture.toLong(),security.toLong())
  @ReactMethod fun retry(runtime: String) { TravelPartnerDraftCheckpoint.retry(runtime) }
  @ReactMethod fun restoreInput(runtime:String,tag:Int,start:Int,end:Int,compositionStart:Int,compositionEnd:Int,focused:Boolean,scrollX:Int,scrollY:Int) {
    TravelPartnerDraftCheckpoint.restoreInput(runtime,tag,start,end,compositionStart,compositionEnd,focused,scrollX,scrollY)
  }
  override fun invalidate() { TravelPartnerDraftCheckpoint.detach(lease); super.invalidate() }
}

class TravelPartnerDraftPackage : ReactPackage {
  override fun createNativeModules(context: ReactApplicationContext): List<NativeModule> = listOf(TravelPartnerDraftModule(context))
  override fun createViewManagers(context: ReactApplicationContext): List<ViewManager<*, *>> = emptyList()
}
