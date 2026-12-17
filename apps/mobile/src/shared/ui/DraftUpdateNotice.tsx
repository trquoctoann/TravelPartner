import React, {useSyncExternalStore} from "react";
import {View} from "react-native";
import {Portal} from "react-native-paper";
import {StateBanner} from "./StateBanner";
import {canRetryDraftTextUpdate,draftTextUpdateStatus,retryDraftTextUpdate,subscribeDraftUpdate} from "./draftCheckpoint";
/** Same secure native window; no private draft values or technical payload in this notice. */
export function DraftUpdateNotice() {
  const status=useSyncExternalStore(subscribeDraftUpdate,draftTextUpdateStatus);
  if(status==="IDLE")return null;
  return <Portal><View style={{position:"absolute",top:48,left:16,right:16}}>
    <StateBanner testID="draft-text-update-notice" tone="info" title="Text size update"
      message={!canRetryDraftTextUpdate()?"Text size updates are unavailable on this build. Your current edit is kept.":status==="DEFERRED"?"Your current edit is kept. Finish editing, then retry the text size update.":"Finishing your current edit before updating text size…"}
      {...(status==="DEFERRED"&&canRetryDraftTextUpdate()?{actionLabel:"Retry text size update",onAction:retryDraftTextUpdate}:{})}/>
  </View></Portal>;
}
