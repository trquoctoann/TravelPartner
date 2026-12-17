import React from "react";
import { createFxSnapshotTs, createMoneyTs, formatMoneyDecimalTs, parseMoneyDecimalTs } from "@/domain/money";
import { parseStrictUtcIsoTs } from "@/domain/time";
import { ActionButton, FormField, ScalableText } from "@/shared/ui/ScalablePrimitives";
import type { FxRateSnapshotWireDto } from "@/domain/schedule";
import { parseMoneyWire } from "@/platform/contracts/money";
export interface MoneyDraft { amount: string; currency: string; rate: string; source: string; observed: string; sourceType: "PROVIDER_REFERENCE" | "MANUAL_OVERRIDE" | "CARD_STATEMENT" | "CASH_EXCHANGE"; rounding: "ROUND_HALF_EVEN" | "ROUND_HALF_UP" | "ROUND_DOWN"; }
export function moneyDraft(minor: unknown, currency: string, snapshot?: unknown): MoneyDraft {
    let amount = ""; try { if (typeof minor === "string") amount = formatMoneyDecimalTs(createMoneyTs(parseMoneyWire(minor, currency).amountMinor, currency)); } catch { /* unknown retained as unknown */ }
    const fx = snapshot && typeof snapshot === "object" ? snapshot as FxRateSnapshotWireDto : null;
    return { amount, currency, rate: fx?.rate ?? "", source: fx?.source_ref ?? "", observed: fx?.observed_at_utc ?? "", sourceType: fx?.source_type ?? "MANUAL_OVERRIDE", rounding: fx?.rounding_mode ?? "ROUND_HALF_EVEN" };
}
export function moneyMinor(d: MoneyDraft): string | null { if (!d.amount) return null; const value = parseMoneyDecimalTs(d.amount, d.currency); if (value.amountMinor < 0n) throw new Error("Cost must be zero or positive."); return parseMoneyWire(value.amountMinor.toString(), d.currency).amountMinor.toString(); }
export function moneyLabel(minor: string | null, currency: string): string { if (minor === null) return "Unknown"; try { return `${formatMoneyDecimalTs(createMoneyTs(parseMoneyWire(minor, currency).amountMinor, currency))} ${currency}`; } catch { return "Unknown currency/value"; } }
export function suppliedFx(d: MoneyDraft, tripCurrency: string): FxRateSnapshotWireDto | null {
    if (!d.amount || d.currency === tripCurrency) return null;
    if (!d.rate || !d.source.trim() || !d.observed.trim()) throw new Error("Foreign currency needs a supplied FX rate, source and observation UTC.");
    parseStrictUtcIsoTs(d.observed);
    createFxSnapshotTs({ snapshotId: "manual-editor-validation", baseCurrency: d.currency, quoteCurrency: tripCurrency, rate: d.rate, roundingMode: d.rounding });
    return { snapshot_id: `manual:${d.currency}:${tripCurrency}:${d.observed}`, base_currency: d.currency, quote_currency: tripCurrency, rate: d.rate, source_type: d.sourceType, source_ref: d.source, observed_at_utc: d.observed, rounding_mode: d.rounding };
}
export function MoneyFields({ value, set, title, busy, tripCurrency, testID, currencyLocked = false }: { value: MoneyDraft; set: (value: MoneyDraft) => void; title: string; busy: boolean; tripCurrency: string; testID: string; currencyLocked?: boolean }) {
    return <><FormField testID={`${testID}-amount`} label={`${title} amount (blank is unknown)`} value={value.amount} editable={!busy} onChangeText={amount => set({ ...value, amount })}/>
        <FormField testID={`${testID}-currency`} label={`${title} currency`} value={value.currency} editable={!busy && !currencyLocked} onChangeText={currency => set({ ...value, currency })}/>
        {value.amount && value.currency !== tripCurrency ? <><ScalableText>Use an explicit rate from this currency to the trip currency. Amounts keep their exact currency precision.</ScalableText><FormField testID={`${testID}-fx-rate`} label="FX rate" value={value.rate} editable={!busy} onChangeText={rate => set({ ...value, rate })}/><FormField testID={`${testID}-fx-source`} label="FX source/reference" value={value.source} editable={!busy} onChangeText={source => set({ ...value, source })}/><FormField testID={`${testID}-fx-observed`} label="FX observed UTC (with seconds)" value={value.observed} editable={!busy} onChangeText={observed => set({ ...value, observed })}/>
            {(["PROVIDER_REFERENCE", "MANUAL_OVERRIDE", "CARD_STATEMENT", "CASH_EXCHANGE"] as const).map(sourceType => <ActionButton key={sourceType} label={`${value.sourceType === sourceType ? "Chosen: " : ""}${sourceType.toLowerCase().replace(/_/g, " ")}`} disabled={busy} variant="secondary" onPress={() => set({ ...value, sourceType })}/>)}
            {(["ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"] as const).map(rounding => <ActionButton key={rounding} label={`${value.rounding === rounding ? "Chosen: " : ""}${rounding === "ROUND_HALF_EVEN" ? "Nearest, ties to even" : rounding === "ROUND_HALF_UP" ? "Nearest, ties up" : "Round toward zero"}`} disabled={busy} variant="secondary" onPress={() => set({ ...value, rounding })}/>)}
        </> : null}
    </>;
}
