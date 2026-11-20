import React from "react";
import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";

import { AppProviders } from "@/bootstrap/providers";
import { en } from "@/i18n/en";

export default function RootLayout(): React.JSX.Element {
  return (
    <AppProviders>
      <StatusBar style="dark" />
      <Stack>
        <Stack.Screen name="index" options={{ title: en.navigation.homeTitle }} />
        <Stack.Screen name="diagnostics" options={{ title: en.navigation.diagnosticsTitle }} />
      </Stack>
    </AppProviders>
  );
}
