import React from "react";
import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { AppProviders } from "@/bootstrap/providers";
import { en } from "@/i18n/en";

export default function RootLayout(): React.JSX.Element {
  return (
    <SafeAreaProvider>
      <AppProviders>
        <StatusBar style="dark" />
        <Stack>
          <Stack.Screen name="index" options={{ title: en.navigation.homeTitle }} />
          <Stack.Screen name="sign-in" options={{ title: en.navigation.signInTitle }} />
          <Stack.Screen name="sign-up" options={{ title: en.navigation.signUpTitle }} />
          <Stack.Screen
            name="recover-password"
            options={{ title: en.navigation.recoverPasswordTitle }}
          />
          <Stack.Screen
            name="reset-password"
            options={{ title: en.navigation.resetPasswordTitle }}
          />
          <Stack.Screen
            name="auth/callback"
            options={{ title: en.navigation.resetPasswordTitle }}
          />
          <Stack.Screen
            name="locked-reauth"
            options={{ title: en.navigation.lockedReauthTitle }}
          />
          <Stack.Screen name="trips/index" options={{ title: en.navigation.tripsTitle }} />
          <Stack.Screen name="trips/create" options={{ title: en.navigation.createTripTitle }} />
          <Stack.Screen name="trips/[tripId]" options={{ title: en.navigation.tripDetailTitle }} />
          <Stack.Screen
            name="trips/conflict/[operationId]"
            options={{ title: en.navigation.syncConflictTitle }}
          />
          <Stack.Screen
            name="account/sessions"
            options={{ title: en.navigation.accountSessionsTitle }}
          />
          <Stack.Screen name="diagnostics" options={{ title: en.navigation.diagnosticsTitle }} />
          <Stack.Screen name="shell" options={{ title: en.navigation.homeTitle }} />
        </Stack>
      </AppProviders>
    </SafeAreaProvider>
  );
}
