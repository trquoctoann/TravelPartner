/**
 * Isolated React Native entry point for the physical Android closure APK.
 *
 * Registered strictly by `withAndroidClosureSecurity.cjs` (`embedClosureApp: true`) inside
 * temporary Gradle builds; never imported by production `apps/mobile/app/` or `apps/mobile/src/`.
 */

import { AppRegistry } from "react-native";

import { ClosureHarnessApp } from "./ClosureHarnessApp";

AppRegistry.registerComponent("main", () => ClosureHarnessApp);
