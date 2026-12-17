import { useEffect, useLayoutEffect } from "react";
import { useGlobalSearchParams, usePathname, useRootNavigationState, useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import { setDraftEditorContext, takeRestoredDraftEditor } from "./draftCheckpoint";

/** Semantic editor identity only. Draft values never enter navigation parameters. */
export function DraftNavigation():null {
  const pathname=usePathname(),params=useGlobalSearchParams(),router=useRouter(),navigation=useRootNavigationState();
  const {sessionPhase}=useAppRuntime();
  const encodedParams=JSON.stringify(Object.fromEntries(Object.entries(params).filter((entry):entry is [string,string]=>typeof entry[1]==="string")));
  useLayoutEffect(()=>{
    setDraftEditorContext(sessionPhase==="AUTHENTICATED"?{entry:"",pathname,params:JSON.parse(encodedParams) as Record<string,string>}:null);
  },[pathname,encodedParams,sessionPhase]);
  useEffect(()=>{
    if(sessionPhase!=="AUTHENTICATED"||!navigation?.key)return;
    const editor=takeRestoredDraftEditor();
    if(editor)router.replace({pathname:editor.pathname,params:editor.params});
  },[sessionPhase,navigation?.key,router]);
  return null;
}
