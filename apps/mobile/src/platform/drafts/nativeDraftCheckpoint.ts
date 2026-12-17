import { NativeModules, Platform } from "react-native";

export interface NativeDraftState {
  readonly process: string; readonly runtime: string; readonly capture: number; readonly security: number;
  readonly status: "IDLE" | "CAPTURING" | "SEALED" | "DEFERRED";
  readonly runtimes?:number; readonly handoffs?:number; readonly hydrations?:number; readonly rendererRecoveries?:number;
  readonly pendingFont?:boolean;
}
export interface NativeDraftField {
  readonly tag: number; readonly entry: string; readonly input: string; readonly text: string;
  readonly start: number; readonly end: number; readonly compositionStart: number; readonly compositionEnd: number; readonly focused: boolean;
  readonly scrollX?:number; readonly scrollY?:number;
}
export interface NativeDraftPort {
  attach(): string;
  authorize(runtime: string, account: string, epoch: number): string;
  invalidate(runtime: string, account: string | null, trip: string | null, key: string | null): void;
  controlledDetach(runtime: string): boolean;
  inspect(runtime: string): string;
  registerFields(runtime: string, serialized: string): void;
  acknowledge(runtime: string, capture: number, security: number, serialized: string): Promise<boolean>;
  consume(runtime: string, account: string, epoch: number, allowedTrips: string): Promise<string | null>;
  finishHydration(runtime:string,capture:number,security:number):boolean;
  retry(runtime: string): void;
  restoreInput?(runtime:string,tag:number,start:number,end:number,compositionStart:number,compositionEnd:number,focused:boolean,scrollX:number,scrollY:number):void;
}
/** A missing Android module cannot silently substitute a JS-only holder or force a reload. */
export function getNativeDraftCheckpoint(): NativeDraftPort | null {
  return Platform.OS === "android" ? NativeModules.TravelPartnerDraftCheckpoint as NativeDraftPort ?? null : null;
}
export function parseNativeDraftState(raw: string): NativeDraftState {
  const value = JSON.parse(raw) as NativeDraftState;
  if (!value || typeof value.process !== "string" || typeof value.runtime !== "string" || !value.runtime ||
    !Number.isSafeInteger(value.capture) || !Number.isSafeInteger(value.security) ||
    !["IDLE","CAPTURING","SEALED","DEFERRED"].includes(value.status)) throw new Error("Invalid process-local draft state.");
  return value;
}
