import React from "react";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TrashScreen } from "@/features/execution/screens/TrashScreen";
export default function TrashRoute() { return <ProtectedRouteGate><TrashScreen/></ProtectedRouteGate>; }
