/** Synthetic isolated Android proof screen; never registered in the production app. */
import React, { useEffect, useRef, useState } from "react";
import {
  DeviceEventEmitter, findNodeHandle, PixelRatio, Platform, Pressable, ScrollView, StyleSheet, TextInput, View,
  useWindowDimensions, type LayoutChangeEvent, type TextLayoutEventData,
  type NativeSyntheticEvent,
} from "react-native";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";
import { ScalableText } from "../../../apps/mobile/src/shared/ui/ScalablePrimitives";
import tokens from "../dux-02-tokens.json";

type Mode = "ready" | "busy" | "unavailable" | "invalid" | "offline" | "conflict" | "locked";
type Palette = Record<string, string>;
type Recorder = (id: string, kind: string, value: unknown) => void;
const modes: Mode[] = ["ready", "busy", "unavailable", "invalid", "offline", "conflict", "locked"];
const round = (n: number) => Math.round(n * 100) / 100;
const base = StyleSheet.create({
  root: { flex: 1 }, outer: { paddingBottom: 32, gap: 12 },
  harness: { paddingHorizontal: 16, paddingTop: 8, gap: 8 },
  controls: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  control: { padding: 10, minHeight: 44, justifyContent: "center", borderWidth: 1, borderRadius: 10 },
  frame: { alignSelf: "center", padding: 22, borderRadius: 22, borderWidth: 1, gap: 0 },
  section: { paddingVertical: 18, borderBottomWidth: 1, gap: 12 },
  title: { fontSize: 22, fontWeight: "500" }, label: { fontSize: 12.48, fontWeight: "500" },
  body: { fontSize: 16, fontWeight: "400" },
  action: { minHeight: 52, borderRadius: 999, paddingHorizontal: 18, paddingVertical: 12,
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8 },
  actionText: { fontSize: 14, fontWeight: "500", textAlign: "center", flexShrink: 1 },
  field: { minHeight: 50, padding: 12, borderWidth: 1, borderRadius: 14,
    fontFamily: "sans-serif", fontSize: 16, color: "#202120" },
  row: { minHeight: 52, flexDirection: "row", alignItems: "center", gap: 12 },
  days: { flexDirection: "row", gap: 8 },
  day: { flex: 1, minHeight: 62, padding: 10, borderWidth: 1, borderRadius: 16, justifyContent: "center" },
  status: { flexDirection: "row", alignItems: "flex-start", gap: 8 },
  nav: { flexDirection: "row", borderRadius: 27, padding: 7, gap: 2 },
  navItem: { flex: 1, minHeight: 58, borderRadius: 21, padding: 7, alignItems: "center", justifyContent: "center" },
});

function ProofButton({ id, label, palette: p, secondary = false, busy = false,
  disabled = false, onPress, record }: {
  id: string; label: string; palette: Palette; secondary?: boolean; busy?: boolean;
  disabled?: boolean; onPress: () => void; record: Recorder;
}) {
  const [focused, setFocused] = useState(false);
  const nativeView = useRef<View>(null);
  useEffect(() => {
    if (Platform.OS !== "android") return;
    // Pinned RN 0.76 ReactRootView/ReactSurfaceView emits hardware focus by native tag.
    // Pressable's generic onFocus alone did not draw a ring on this handset.
    // This proof-only adapter never dispatches actions or reads accessibility focus.
    const subscription = DeviceEventEmitter.addListener("onHWKeyEvent", event => {
      if (event.eventType === "focus") setFocused(event.tag === findNodeHandle(nativeView.current));
      else if (event.eventType === "blur" && event.tag === findNodeHandle(nativeView.current)) setFocused(false);
    });
    return () => subscription.remove();
  }, []);
  const blocked = busy || disabled;
  return <Pressable ref={nativeView} testID={id} accessibilityRole="button" accessibilityLabel={label}
    accessibilityState={{ disabled: blocked, busy }} disabled={blocked} focusable
    onPress={onPress} onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
    onLayout={event => record(id, "box", event.nativeEvent.layout)}
    onPressIn={() => record(id, "pressed", true)} onPressOut={() => record(id, "pressed", false)}
    style={({ pressed }) => [base.action, {
      backgroundColor: secondary ? p[pressed ? "line" : "soft"] : p[pressed ? "ink" : "action"],
      opacity: disabled && !busy ? .42 : 1,
      borderWidth: 2, borderColor: focused ? (secondary ? p.ink : p["on-action"]) : "transparent",
    }]}>
    {busy && <ScalableText style={{ color: p["on-action"], fontSize: 16 }}>◌</ScalableText>}
    <ScalableText onLayout={event => record(id + "-text", "box", event.nativeEvent.layout)}
      onTextLayout={event => record(id + "-text", "lines", event.nativeEvent.lines.map(l => ({
        text: l.text, width: round(l.width), height: round(l.height), y: round(l.y),
      })))}
      style={[base.actionText, { color: secondary ? p.ink : p["on-action"] }]}>{label}</ScalableText>
  </Pressable>;
}

function Screen() {
  const dim = useWindowDimensions();
  const [mode, setMode] = useState<Mode>("ready");
  const [appearance, setAppearance] = useState<"light" | "dark">("light");
  const [viewport, setViewport] = useState<"full" | "360">("full");
  const [name, setName] = useState("Japan journey");
  const [day, setDay] = useState(1);
  const [nav, setNav] = useState("Trips");
  const [writes, setWrites] = useState(0);
  const [note, setNote] = useState("Synthetic component proof — no account, network or storage");
  const observed = useRef<Record<string, unknown>>({});
  const flush = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [measurements, setMeasurements] = useState<Record<string, unknown>>({});
  const p = Object.fromEntries(Object.entries(tokens.colors).map(([key, value]) => [key, value[appearance]]));
  const frameWidth = Math.min(dim.width, viewport === "360" ? 360 : dim.width);
  useEffect(() => () => { if (flush.current) clearTimeout(flush.current); }, []);
  const record: Recorder = (id, kind, value) => {
    const key = `${id}:${kind}`;
    if (JSON.stringify(observed.current[key]) === JSON.stringify(value)) return;
    observed.current[key] = value;
    if (flush.current) clearTimeout(flush.current);
    flush.current = setTimeout(() => setMeasurements({ ...observed.current }), 150);
  };
  const changeMode = (next: Mode) => {
    observed.current = {}; setMeasurements({}); setMode(next);
    if (next === "unavailable") setDay(0);
    else if (!day) setDay(1);
    if (next === "invalid") setName("");
  };
  const busy = mode === "busy";
  const label = busy ? "Saving…" : mode === "offline" ? "Save on device" : mode === "conflict" ? "Review conflict" : "Save changes";
  const save = () => {
    if (busy || mode === "unavailable") return;
    if (!name.trim()) { setMode("invalid"); return; }
    if (mode === "conflict") { setNote("Conflict stays unresolved; review destination selected"); return; }
    setWrites(n => n + 1); setMode("busy"); setNote("One synthetic save started");
  };
  const metrics = {
    app: "DUX02_NATIVE", mode, appearance, viewport,
    widthDp: round(dim.width), frameWidthDp: round(frameWidth),
    fontScale: dim.fontScale, pixelRatio: PixelRatio.get(), writes,
    fontFamily: "sans-serif", observations: measurements,
  };
  return <SafeAreaView style={[base.root, { backgroundColor: p.paper }]}>
    <ScrollView contentContainerStyle={base.outer} keyboardShouldPersistTaps="handled">
      <View style={base.harness}>
        <ScalableText style={[base.title, { color: p.ink }]}>DUX-02 native proof</ScalableText>
        <View style={base.controls}>{modes.map(value => <Pressable key={value}
          testID={`proof-${value}`} accessibilityRole="button" accessibilityLabel={`Proof state ${value}`}
          onPress={() => changeMode(value)} style={[base.control, { borderColor: p.quiet, backgroundColor: mode === value ? p.action : p.paper }]}>
          <ScalableText style={{ fontSize: 14, color: mode === value ? p["on-action"] : p.ink }}>{value}</ScalableText>
        </Pressable>)}</View>
        <View style={base.controls}>
          <Pressable accessibilityRole="button" accessibilityLabel="Toggle proof width" onPress={() => setViewport(v => v === "full" ? "360" : "full")} style={[base.control,{borderColor:p.quiet}]}><ScalableText style={{fontSize:14,color:p.ink}}>Width: {viewport}</ScalableText></Pressable>
          <Pressable accessibilityRole="button" accessibilityLabel="Toggle proof appearance" onPress={() => setAppearance(v => v === "light" ? "dark" : "light")} style={[base.control,{borderColor:p.quiet}]}><ScalableText style={{fontSize:14,color:p.ink}}>Appearance: {appearance}</ScalableText></Pressable>
        </View>
        <ScalableText testID="proof-metrics" accessibilityLabel={`DUX02_METRICS ${JSON.stringify(metrics)}`}
          style={{ color:p.quiet, fontSize:12 }}>Native width {round(dim.width)}dp · frame {round(frameWidth)}dp · font scale {dim.fontScale} · saves {writes}</ScalableText>
      </View>
      <View testID="component-frame" style={[base.frame,{ width:frameWidth, backgroundColor:p.paper, borderColor:p.line }]}
        onLayout={event => record("frame", "box", event.nativeEvent.layout)}>
        {mode === "locked" ? <View style={{gap:14}}>
          <ScalableText style={[base.title,{color:p.ink}]}>Unlock TravelPartner</ScalableText>
          <ScalableText style={[base.body,{color:p.ink}]}>Sign in again to view your trips.</ScalableText>
          <ProofButton id="unlock" label="Sign in again" palette={p} onPress={() => { changeMode("ready"); setNote("Synthetic unlock only"); }} record={record}/>
        </View> : <>
          <ScalableText onLayout={e => record("title","box",e.nativeEvent.layout)}
            onTextLayout={e => record("title","lines",e.nativeEvent.lines.map(l=>({text:l.text,width:round(l.width),height:round(l.height),y:round(l.y)})))} style={[base.title,{color:p.ink}]}>Japan journey</ScalableText>
          <View style={[base.section,{borderColor:p.line}]}>
            <ScalableText style={[base.label,{color:p.quiet}]}>Actions</ScalableText>
            <ProofButton id="save" label={label} palette={p} busy={busy} disabled={mode==="unavailable"} onPress={save} record={record}/>
            {mode==="unavailable" && <ScalableText style={[base.label,{color:p.quiet}]}>Choose a planning day before saving.</ScalableText>}
            <ProofButton id="review" label={mode==="conflict"?"Keep draft":"Review changes"} secondary palette={p} disabled={busy}
              onPress={()=>setNote(mode==="conflict"?"Draft kept; conflict stays unresolved":"Review destination selected")} record={record}/>
          </View>
          <View style={[base.section,{borderColor:p.line}]}>
            <ScalableText style={[base.label,{color:p.quiet}]}>Input and navigation row</ScalableText>
            <ScalableText style={{fontSize:14,fontWeight:"500",color:p.ink}}>Trip name</ScalableText>
            <TextInput testID="trip-name" accessibilityLabel="Trip name" value={name} editable={!busy}
              allowFontScaling maxFontSizeMultiplier={2} onChangeText={v=>{setName(v);if(mode==="invalid"&&v.trim())setMode("ready");}}
              style={[base.field,{backgroundColor:p.soft,color:p.ink,borderColor:mode==="invalid"?p.error:p.quiet}]}/>
            {mode==="invalid" && <ScalableText accessibilityRole="alert" style={{fontSize:14,color:p.error}}>Enter a trip name. Your other changes are kept.</ScalableText>}
            <Pressable accessibilityRole="button" accessibilityLabel="Travelers, 2 people" style={base.row} onPress={()=>setNote("Travelers destination selected")}>
              <ScalableText style={{fontSize:14,color:p.ink,flex:1}}>Travelers · 2 people</ScalableText><ScalableText style={{color:p.ink}}>›</ScalableText>
            </Pressable>
          </View>
          <View style={[base.section,{borderColor:p.line}]}>
            <ScalableText style={[base.label,{color:p.quiet}]}>Day selection</ScalableText>
            <View style={base.days}>{[1,2].map(d=><Pressable key={d} disabled={busy} accessibilityRole="button"
              accessibilityLabel={`Planning day ${d}, Tokyo`} accessibilityState={{selected:day===d,disabled:busy}}
              onPress={()=>{setDay(d);if(mode==="unavailable")setMode("ready");}}
              onLayout={e=>record(`day-${d}`,"box",e.nativeEvent.layout)}
              style={[base.day,{borderColor:day===d?"transparent":p.quiet,backgroundColor:day===d?p.action:p.paper}]}>
              <ScalableText style={{fontSize:13,color:day===d?p["on-action"]:p.ink,textAlign:"center"}}>Day {d}{"\n"}Tokyo</ScalableText>
            </Pressable>)}</View>
          </View>
          <View style={[base.section,{borderColor:p.line}]}>
            <ScalableText style={[base.label,{color:p.quiet}]}>Inline status</ScalableText>
            <View style={[base.status,mode==="conflict"?{padding:12,borderRadius:13,backgroundColor:p["orange-soft"]}:{}]}>
              {mode==="conflict"&&<ScalableText style={{color:p.orange,fontSize:16}}>△</ScalableText>}
              <ScalableText testID="status-text" accessibilityLiveRegion="polite"
                onLayout={e=>record("status","box",e.nativeEvent.layout)}
                onTextLayout={e=>record("status","lines",e.nativeEvent.lines.map(l=>({text:l.text,width:round(l.width),height:round(l.height),y:round(l.y)})))}
                style={{fontSize:13,flex:1,color:mode==="conflict"?p.ink:mode==="offline"?p.blue:p.quiet}}>
                {{ready:"All changes synced",busy:"Saving your changes…",unavailable:"Draft kept · choose a planning day",invalid:"Draft kept · trip name needs attention",offline:"Offline · changes stay on this device until you reconnect",conflict:"Changes need review before they can sync"}[mode]}
              </ScalableText>
            </View>
          </View>
          <View style={[base.section,{borderBottomWidth:0}]}>
            <ScalableText style={[base.label,{color:p.quiet}]}>Global navigation</ScalableText>
            <View style={[base.nav,{backgroundColor:p.nav}]}>{["Trips","Saved","Profile"].map(value=><Pressable key={value} accessibilityRole="button" accessibilityLabel={`Navigation ${value}`} accessibilityState={{selected:nav===value}} onPress={()=>setNav(value)} style={[base.navItem,{backgroundColor:nav===value?p["nav-chip"]:"transparent"}]}><ScalableText style={{fontSize:12,textAlign:"center",color:nav===value?p["nav-selected"]:p["nav-text"]}}>{value}</ScalableText></Pressable>)}</View>
          </View>
        </>}
      </View>
      <ScalableText accessibilityLiveRegion="polite" style={{paddingHorizontal:16,fontSize:13,color:p.quiet}}>{note}</ScalableText>
      <ScalableText style={{paddingHorizontal:16,fontSize:16,color:p.ink}}>Font sample: Cà phê · Hà Nội · 東京 · Kyoto · 1,250,000 VND</ScalableText>
    </ScrollView>
  </SafeAreaView>;
}

export default function Dux02AndroidProof() {
  return <SafeAreaProvider><Screen/></SafeAreaProvider>;
}
