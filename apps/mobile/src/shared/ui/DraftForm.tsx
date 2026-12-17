import React, { createContext, useContext, useLayoutEffect, useRef, type RefObject } from "react";
import { findNodeHandle, type TextInput, type TextInputProps } from "react-native";
import { registerCheckpointInput, restoreCheckpointInput, takeRestoredInput } from "./draftCheckpoint";

export interface DraftFormScope {
  readonly accountId: string | null; readonly entry: string;
  editingStarted(): void;
}
export const DraftFormContext = createContext<DraftFormScope | null>(null);
export function DraftForm({ scope, children }: {scope:DraftFormScope;children:React.ReactNode}) {
  return <DraftFormContext.Provider value={scope}>{children}</DraftFormContext.Provider>;
}
/** Native values are reconciled through the existing field handler; no second form authority. */
export function useCheckpointInput(ref:RefObject<TextInput>,input:string|undefined,props:TextInputProps) {
  const scope=useContext(DraftFormContext);const current=useRef({scope,props});current.current={scope,props};
  const owner=useRef({});
  const mounted=useRef(true);useLayoutEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  useLayoutEffect(()=>{
    if(!scope?.accountId||!input||props.secureTextEntry)return;
    const tag=findNodeHandle(ref.current);if(!tag)return;
    const remove=registerCheckpointInput(owner.current,{tag,entry:scope.entry,input,
      read:()=>String(current.current.props.value??""),
      edit:value=>{current.current.scope?.editingStarted();current.current.props.onChangeText?.(value);}});
    const restored=takeRestoredInput(scope.entry,input);
    if(restored)restoreCheckpointInput(tag,restored);
    return remove;
  },[scope?.accountId,scope?.entry,input,props.secureTextEntry]);
  return (value:string)=>{if(scope&&!mounted.current)return;scope?.editingStarted();props.onChangeText?.(value);};
}
