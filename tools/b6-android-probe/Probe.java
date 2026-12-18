package com.travelpartner.b6probe;

import android.app.Activity;
import android.app.Instrumentation;
import android.app.UiAutomation;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.graphics.Rect;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.util.Base64;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityEvent;
import android.view.MotionEvent;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.FileInputStream;
import java.security.MessageDigest;

/** Test-only semantic observer. Never disables FLAG_SECURE or reads app storage. */
public final class Probe extends Instrumentation {
    private Bundle arguments;
    private UiAutomation automation;
    private long queryCount, queryNanos;
    private long queryRootNanos, queryFindNanos, firstProductEventNanos;
    private boolean redactContent;
    private String digest(String value) throws Exception {
        byte[] bytes=MessageDigest.getInstance("SHA-256").digest(value.getBytes("UTF-8"));
        StringBuilder result=new StringBuilder();for(byte b:bytes)result.append(String.format("%02x",b&255));return result.toString();
    }

    @Override public void onCreate(Bundle args) { super.onCreate(args); arguments = args; start(); }

    private String shell(String command) throws Exception {
        try (ParcelFileDescriptor fd = automation.executeShellCommand(command);
             FileInputStream input = new FileInputStream(fd.getFileDescriptor());
             ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] bytes = new byte[4096]; int count;
            while ((count = input.read(bytes)) != -1) output.write(bytes, 0, count);
            return output.toString("UTF-8");
        }
    }

    private void collect(AccessibilityNodeInfo node, JSONArray result) throws Exception {
        if (node == null) return;
        if (!node.refresh()) return;
        // Capture only the designated product; never personal windows.
        String pkg = String.valueOf(node.getPackageName());
        if (!pkg.equals("com.travelpartner.mobile")) return;
        Rect bounds = new Rect(); node.getBoundsInScreen(bounds);
        JSONObject row = new JSONObject();
        String actualText=String.valueOf(node.getText()),actualDescription=String.valueOf(node.getContentDescription());
        row.put("text", node.isPassword() ? "[password]" : redactContent ? "[redacted]" : actualText);
        row.put("description",redactContent?"[redacted]":actualDescription);
        if(redactContent&&!node.isPassword()){row.put("text_sha256",digest(actualText));row.put("text_length",actualText.length());row.put("description_sha256",digest(actualDescription));}
        row.put("id", String.valueOf(node.getViewIdResourceName()));
        row.put("class", String.valueOf(node.getClassName()));
        row.put("bounds", bounds.flattenToString());
        row.put("enabled", node.isEnabled()); row.put("clickable", node.isClickable());
        row.put("focused", node.isFocused()); row.put("editable", node.isEditable());
        row.put("visible", node.isVisibleToUser()); row.put("password", node.isPassword());
        result.put(row);
        for (int i=0; i<node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) { collect(child, result); child.recycle(); }
        }
    }

    private boolean matches(AccessibilityNodeInfo node, JSONObject action) {
        if (node == null || !String.valueOf(node.getPackageName()).equals("com.travelpartner.mobile")) return false;
        if (action.has("id")) return action.optString("id").equals(String.valueOf(node.getViewIdResourceName()));
        if (action.has("text")) return action.optString("text").equals(String.valueOf(node.getText()));
        if (action.has("description")) return action.optString("description").equals(String.valueOf(node.getContentDescription()));
        if (action.has("class")) return action.optString("class").equals(String.valueOf(node.getClassName()));
        return false;
    }

    private AccessibilityNodeInfo find(AccessibilityNodeInfo node, JSONObject action) {
        if (node == null) return null;
        if (!node.isVisibleToUser()) return null;
        Rect position=new Rect(); node.getBoundsInScreen(position);
        int width=getTargetContext().getResources().getDisplayMetrics().widthPixels;
        // A translating native-stack screen can report visible before it enters the viewport.
        // Refresh framework caches and require the target's full horizontal bounds on screen.
        if (matches(node, action) && node.refresh()) {
            node.getBoundsInScreen(position);
            if(node.isVisibleToUser() && position.left>=0 && position.right<=width &&
                position.right>position.left && position.bottom>position.top)
                return AccessibilityNodeInfo.obtain(node);
        }
        for (int i=0; i<node.getChildCount(); i++) {
            AccessibilityNodeInfo child=node.getChild(i);
            AccessibilityNodeInfo found=find(child,action);
            if (child != null) child.recycle();
            if (found != null) return found;
        }
        return null;
    }

    private AccessibilityNodeInfo awaitNode(JSONObject action, long deadline) {
        do {
            AccessibilityNodeInfo root=automation.getRootInActiveWindow();
            long queryStarted=SystemClock.elapsedRealtimeNanos();
            if(root!=null) root.refresh();
            AccessibilityNodeInfo node=find(root,action);
            queryNanos+=SystemClock.elapsedRealtimeNanos()-queryStarted; queryCount++;
            if (root != null) root.recycle();
            if (node != null && (!action.optBoolean("enabled",false) || node.isEnabled())) return node;
            if (node != null) node.recycle();
            SystemClock.sleep(20);
        } while (SystemClock.elapsedRealtime()<deadline);
        return null;
    }

    @Override public void onStart() {
        Bundle answer=new Bundle(); JSONArray outcomes=new JSONArray();
        try {
            redactContent="true".equals(arguments.getString("redactContent","false"));
            automation=getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES);
            AccessibilityServiceInfo info=automation.getServiceInfo();
            info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS | AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS;
            automation.setServiceInfo(info);
            JSONArray actions=new JSONArray(new String(Base64.decode(arguments.getString("plan"),Base64.DEFAULT),"UTF-8"));
            for (int i=0;i<actions.length();i++) {
                JSONObject action=actions.getJSONObject(i); String kind=action.getString("action");
                JSONObject outcome=new JSONObject(); outcome.put("action",kind);
                long started=SystemClock.elapsedRealtimeNanos();
                if(kind.equals("clockSample")) {
                    outcome.put("elapsed_realtime_ms",SystemClock.elapsedRealtime());
                    outcome.put("uptime_ms",SystemClock.uptimeMillis());
                    outcome.put("scope","Observer monotonic OS readings only; never product/server clock authority");
                } else if (kind.equals("clipboardCanarySet") || kind.equals("clipboardCanaryVerify") || kind.equals("clipboardCanaryClear")) {
                    // Operator-only, explicit current owner authorization; never inspect an old clip.
                    if(!action.optBoolean("ownerAuthorized",false))throw new IllegalArgumentException("Current clipboard impact authorization is required");
                    String value=action.getString("canary");
                    if(!value.matches("B6SDK_CANARY_[A-Za-z0-9_-]{8,96}"))throw new IllegalArgumentException("Only bounded disposable non-credential clipboard canaries are allowed");
                    ClipboardManager clipboard=(ClipboardManager)getContext().getSystemService(Context.CLIPBOARD_SERVICE);
                    automation.adoptShellPermissionIdentity("android.permission.READ_CLIPBOARD_IN_BACKGROUND");
                    try {
                        if(kind.equals("clipboardCanarySet"))clipboard.setPrimaryClip(ClipData.newPlainText("TravelPartner B6 SDK canary",value));
                        ClipData clip=clipboard.getPrimaryClip();
                        boolean owned=clip!=null&&clip.getItemCount()==1&&"TravelPartner B6 SDK canary".contentEquals(clip.getDescription().getLabel());
                        // getText does not resolve URIs or open any user document. No non-owned content is read.
                        if(owned)owned=value.contentEquals(clip.getItemAt(0).getText());
                        if(!owned)throw new IllegalStateException("Task canary unavailable or clipboard ownership changed; unrelated clip untouched");
                        outcome.put("owned_canary_matches",true);outcome.put("canary_sha256",digest(value));
                        if(kind.equals("clipboardCanaryClear")){clipboard.clearPrimaryClip();outcome.put("owned_canary_cleared",true);}
                    } finally {automation.dropShellPermissionIdentity();}
                } else if (kind.equals("dump")) {
                    if(action.optBoolean("settle",true))automation.waitForIdle(100,3000);
                    JSONArray nodes=new JSONArray(); AccessibilityNodeInfo root=automation.getRootInActiveWindow();
                    long rootDeadline=SystemClock.elapsedRealtime()+3000;
                    while(root==null && SystemClock.elapsedRealtime()<rootDeadline) { SystemClock.sleep(20); root=automation.getRootInActiveWindow(); }
                    outcome.put("root_package",root==null?"UNAVAILABLE":String.valueOf(root.getPackageName()));
                    collect(root,nodes); if(root!=null)root.recycle(); outcome.put("nodes",nodes);
                } else if (kind.equals("open")) {
                    String uri=action.getString("uri");
                    if (!uri.matches("travelpartner:///[-a-zA-Z0-9/?.=&%_]+")) throw new IllegalArgumentException("Only product routes/opaque IDs allowed");
                    if (action.optBoolean("cold",false)) shell("am force-stop com.travelpartner.mobile");
                    started=SystemClock.elapsedRealtimeNanos();
                    queryCount=0; queryNanos=0;
                    queryRootNanos=0; queryFindNanos=0; firstProductEventNanos=0;
                    if(action.optString("observer","").equals("events")) {
                        final String route=uri; final JSONObject target=action.getJSONObject("ready");
                        automation.executeAndWaitForEvent(() -> {
                            try { shell("am start -a android.intent.action.VIEW -d "+route+" com.travelpartner.mobile"); }
                            catch(Exception failure) { throw new RuntimeException(failure); }
                        }, event -> {
                            if(!"com.travelpartner.mobile".contentEquals(String.valueOf(event.getPackageName()))) return false;
                            long queryStarted=SystemClock.elapsedRealtimeNanos();
                            if(firstProductEventNanos==0)firstProductEventNanos=queryStarted;
                            AccessibilityNodeInfo root=automation.getRootInActiveWindow();
                            long rootFinished=SystemClock.elapsedRealtimeNanos();
                            AccessibilityNodeInfo node=find(root,target);
                            queryRootNanos+=rootFinished-queryStarted;
                            queryFindNanos+=SystemClock.elapsedRealtimeNanos()-rootFinished;
                            boolean available=node!=null && (!target.optBoolean("enabled",false) || node.isEnabled());
                            if(node!=null)node.recycle();if(root!=null)root.recycle();
                            queryCount++;queryNanos+=SystemClock.elapsedRealtimeNanos()-queryStarted;return available;
                        },15000);
                        outcome.put("observer","native accessibility events");
                        outcome.put("readiness_queries",queryCount);outcome.put("readiness_query_ms",queryNanos/1000000.0);
                        outcome.put("root_query_ms",queryRootNanos/1000000.0);
                        outcome.put("target_search_ms",queryFindNanos/1000000.0);
                        outcome.put("first_product_event_ms",firstProductEventNanos==0?JSONObject.NULL:(firstProductEventNanos-started)/1000000.0);
                        outcome.put("elapsed_ms",(SystemClock.elapsedRealtimeNanos()-started)/1000000.0);outcomes.put(outcome);continue;
                    }
                    // executeShellCommand is an argument command, not a POSIX shell quoting API.
                    // The URI whitelist excludes whitespace/quotes; pass the URI literally.
                    String launch=shell("am start -a android.intent.action.VIEW -d "+uri+" com.travelpartner.mobile");
                    outcome.put("launch",launch);
                    outcome.put("launch_command_ms",(SystemClock.elapsedRealtimeNanos()-started)/1000000.0);
                    if(launch.contains("Error:") || launch.contains("Exception")) throw new IllegalStateException("Native route intent rejected");
                    AccessibilityNodeInfo ready=awaitNode(action.getJSONObject("ready"),SystemClock.elapsedRealtime()+15000);
                    if (ready==null) throw new IllegalStateException("Route readiness missing");
                    ready.recycle();
                    outcome.put("readiness_queries",queryCount);
                    outcome.put("readiness_query_ms",queryNanos/1000000.0);
                } else {
                    AccessibilityNodeInfo node=awaitNode(action,SystemClock.elapsedRealtime()+15000);
                    if(node==null)throw new IllegalStateException("Target missing for action "+kind+" at index "+i);
                    boolean ok;
                    if (kind.equals("wait")) ok=true;
                    else if(kind.equals("verify")) {
                        if(node.isPassword())throw new IllegalArgumentException("Credential inspection is forbidden");
                        String hash=digest(String.valueOf(node.getText()));outcome.put("text_sha256",hash);
                        if(action.has("sha256")&&!action.getString("sha256").equals(hash))throw new IllegalStateException("Input digest mismatch");
                        outcome.put("selection_start",node.getTextSelectionStart());outcome.put("selection_end",node.getTextSelectionEnd());outcome.put("focused",node.isFocused());ok=true;
                    }
                    else if(kind.equals("rapidFont")||kind.equals("fontScale")) {
                        if(node.isPassword()||kind.equals("rapidFont")&&!node.isEditable())throw new IllegalArgumentException("Only non-credential product input/context is allowed");
                        outcome.put("original_focused",node.isFocused());
                        JSONArray scales=action.optJSONArray("scales");if(scales==null)scales=new JSONArray().put(action.getString("scale"));
                        if(scales.length()<1||scales.length()>6)throw new IllegalArgumentException("Unapproved font burst size");
                        for(int n=0;n<scales.length();n++){String scale=scales.getString(n);if(!scale.equals("1")&&!scale.equals("1.45")&&!scale.equals("2"))throw new IllegalArgumentException("Unapproved font scale");}
                        JSONArray values=kind.equals("rapidFont")?action.getJSONArray("values"):new JSONArray();if(values.length()>64)throw new IllegalArgumentException("Too many test edits");
                        for(int n=0;n<values.length();n++){
                            String value=values.getString(n);if(value.length()>4096)throw new IllegalArgumentException("Test edit too large");
                            Bundle edit=new Bundle();edit.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,value);
                            if(!node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT,edit))throw new IllegalStateException("Native edit rejected");
                        }
                        if(action.has("selection")) {
                            if(!kind.equals("rapidFont"))throw new IllegalArgumentException("Selection requires a non-credential editing action");
                            JSONArray range=action.getJSONArray("selection");node.refresh();
                            int start=range.getInt(0),end=range.getInt(1),length=String.valueOf(node.getText()).length();
                            if(range.length()!=2||start<0||end<start||end>length)throw new IllegalArgumentException("Invalid native selection range");
                            Bundle selection=new Bundle();selection.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT,start);selection.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT,end);
                            if(!node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION,selection))throw new IllegalStateException("Native selection rejected");
                            node.refresh();outcome.put("delivered_selection_start",node.getTextSelectionStart());outcome.put("delivered_selection_end",node.getTextSelectionEnd());
                        }
                        for(int n=0;n<scales.length();n++)shell("settings put system font_scale "+scales.getString(n));
                        outcome.put("edit_count",values.length());outcome.put("requested_font",scales.getString(scales.length()-1));outcome.put("requested_fonts",scales);
                        if(action.optBoolean("awaitEditorReplacement",false)) {
                            long replacementDeadline=SystemClock.elapsedRealtime()+15000;
                            while(node.refresh()&&SystemClock.elapsedRealtime()<replacementDeadline)SystemClock.sleep(20);
                            if(node.refresh())throw new IllegalStateException("Original native editor was not replaced");
                            JSONObject ready=new JSONObject();ready.put("id",action.getString("id"));ready.put("enabled",true);
                            AccessibilityNodeInfo replacement=awaitNode(ready,replacementDeadline);
                            if(replacement==null)throw new IllegalStateException("Replacement editor was not restored");
                            replacement.recycle();outcome.put("original_editor_detached",true);outcome.put("replacement_editor_ready",true);
                        }
                        ok=true;
                    }
                    else if (kind.equals("renderInfo")) {
                        node.refreshWithExtraData(AccessibilityNodeInfo.EXTRA_DATA_RENDERING_INFO_KEY,new Bundle());
                        AccessibilityNodeInfo.ExtraRenderingInfo rendering=node.getExtraRenderingInfo();
                        outcome.put("render_info_available",rendering!=null);
                        if(rendering!=null) { outcome.put("text_size_px",rendering.getTextSizeInPx());
                            outcome.put("text_size_unit",rendering.getTextSizeUnit());
                            outcome.put("layout_size",String.valueOf(rendering.getLayoutSize())); }
                        outcome.put("selection_start",node.getTextSelectionStart());
                        outcome.put("selection_end",node.getTextSelectionEnd());
                        Rect bounds=new Rect();node.getBoundsInScreen(bounds);outcome.put("bounds",bounds.flattenToString());ok=true;
                    }
                    else if (kind.equals("click")) ok=node.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                    else if (kind.equals("tap")) {
                        Rect bounds=new Rect(); node.getBoundsInScreen(bounds); long now=SystemClock.uptimeMillis();
                        MotionEvent down=MotionEvent.obtain(now,now,MotionEvent.ACTION_DOWN,bounds.centerX(),bounds.centerY(),0);
                        MotionEvent up=MotionEvent.obtain(now,now+20,MotionEvent.ACTION_UP,bounds.centerX(),bounds.centerY(),0);
                        try { ok=automation.injectInputEvent(down,true) && automation.injectInputEvent(up,true); }
                        finally { down.recycle(); up.recycle(); }
                    }
                    else if (kind.equals("focus")) ok=node.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
                    else if (kind.equals("scroll")) ok=node.performAction(action.optBoolean("backward",false)?AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD:AccessibilityNodeInfo.ACTION_SCROLL_FORWARD);
                    else if (kind.equals("setText")) {
                        Bundle text=new Bundle(); text.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,action.getString("value"));
                        ok=node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT,text);
                    } else throw new IllegalArgumentException("Unknown action");
                    node.recycle(); if(!ok)throw new IllegalStateException("Native action rejected");
                }
                outcome.put("elapsed_ms",(SystemClock.elapsedRealtimeNanos()-started)/1000000.0); outcomes.put(outcome);
            }
            answer.putString("result",outcomes.toString()); finish(Activity.RESULT_OK,answer);
        } catch(Exception error) {
            answer.putString("partial",outcomes.toString()); answer.putString("error",error.toString()); finish(Activity.RESULT_CANCELED,answer);
        }
    }
}
