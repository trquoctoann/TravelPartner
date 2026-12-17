import { useEffect, useLayoutEffect } from "react";
import { useGlobalSearchParams, usePathname, useRootNavigationState, useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import { setDraftEditorContext, takeRestoredDraftEditor } from "./draftCheckpoint";

/** Semantic editor identity only. Draft values never enter navigation parameters. */
export function DraftNavigation():null {
  const pathname=usePathname(),params=useGlobalSearchParams(),router=useRouter(),navigation=useRootNavigationState();
  const {sessionPhase}=useAppRuntime();
  const trip=/^\/trips\/([-a-zA-Z0-9_]{1,128})\/checklist\/edit$/.exec(pathname)?.[1];
  const record=typeof params.recordId==="string"?params.recordId:undefined;
  const operation=typeof params.operationId==="string"?params.operationId:undefined;
  useLayoutEffect(()=>{
    setDraftEditorContext(trip&&sessionPhase==="AUTHENTICATED"?{
      entry:`b53:${trip}:record:checklist:${operation??record??"new"}`,pathname,
      params:{...(record?{recordId:record}:{}),...(operation?{operationId:operation}:{})}
    }:null);
  },[pathname,trip,record,operation,sessionPhase]);
  useEffect(()=>{
    if(sessionPhase!=="AUTHENTICATED"||!navigation?.key)return;
    const editor=takeRestoredDraftEditor();
    if(editor)router.replace({pathname:editor.pathname,params:editor.params});
  },[sessionPhase,navigation?.key,router]);
  return null;
}
