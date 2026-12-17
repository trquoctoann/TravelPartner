import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { beginAccountDraftEdit, draftLease, readAccountDraft, writeAccountDraft } from "./accountDraftStore";
import type { DraftFormScope } from "./DraftForm";

/** Entry renewal requires a new user edit; account/trip/global purge cannot be renewed here. */
export function useAccountDraftScope(accountId:string|null|undefined,entry:string,active=true) {
  const key=`${accountId}:${entry}`;
  const lease=useRef({key,value:draftLease(accountId??"",entry)});
  if(lease.current.key!==key)lease.current={key,value:draftLease(accountId??"",entry)};
  const live=useRef(active);live.current=active;
  useEffect(()=>{live.current=active;return()=>{live.current=false;};},[]);
  const scope:DraftFormScope={accountId:accountId??null,entry,editingStarted:()=>{
    if(!accountId||!live.current)return;
    const next=beginAccountDraftEdit(accountId,entry,lease.current.value);
    if(next)lease.current={key,value:next};
  }};
  return {key,scope,renderLease:lease.current.value,lease:()=>lease.current.value,
    readField:(field:string)=>readAccountDraft<Record<string,unknown>>(accountId,entry)?.[field],
    writeField:(field:string,value:unknown)=>{
      if(!accountId||!live.current)return;
      writeAccountDraft(accountId,entry,{...readAccountDraft<Record<string,unknown>>(accountId,entry),[field]:value},lease.current.value);
    }};
}

/** Explicit fields retain their existing local React handlers, with synchronous fenced RAM writes. */
export function useDraftField<T>(ownership:ReturnType<typeof useAccountDraftScope>,field:string,initial:T|(()=>T)):[T,Dispatch<SetStateAction<T>>] {
  const read=()=>{const saved=ownership.readField(field);return saved===undefined?(typeof initial==="function"?(initial as ()=>T)():initial):saved as T;};
  const [state,setState]=useState(()=>({key:ownership.key,value:read()}));
  const value=state.key===ownership.key?state.value:read();
  const current=useRef(value);current.current=value;
  useEffect(()=>{if(state.key!==ownership.key)setState({key:ownership.key,value:read()});},[ownership.key]);
  const set:Dispatch<SetStateAction<T>>=update=>{
    const next=typeof update==="function"?(update as (previous:T)=>T)(current.current):update;
    current.current=next;ownership.writeField(field,next);setState({key:ownership.key,value:next});
  };
  return [value,set];
}
