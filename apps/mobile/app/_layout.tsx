import React from "react";
import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { AppProviders } from "@/bootstrap/providers";
import { en } from "@/i18n/en";
import { DraftNavigation } from "@/shared/ui/DraftNavigation";

export default function RootLayout(): React.JSX.Element {
  return (
    <SafeAreaProvider>
      <AppProviders>
        <StatusBar style="dark" />
        <DraftNavigation />
        <Stack>
          <Stack.Screen name="index" options={{ title: en.navigation.homeTitle }} />
          <Stack.Screen name="saved" options={{ title: en.navigation.savedTitle }} />
          <Stack.Screen name="profile" options={{ title: en.navigation.profileTitle }} />
          <Stack.Screen name="more/sync" options={{ title: en.navigation.syncDetailsTitle }} />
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
          <Stack.Screen
            name="trips/[tripId]/index"
            options={{ title: en.navigation.tripOverviewTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/details"
            options={{ title: en.navigation.tripDetailTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/today"
            options={{ title: en.navigation.tripTodayTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/money"
            options={{ title: en.navigation.tripMoneyTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/more/index"
            options={{ title: en.navigation.tripMoreTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/more/sync"
            options={{ title: en.navigation.syncDetailsTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/explore/index"
            options={{ title: en.navigation.exploreRoutesTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/explore/[routeId]"
            options={{ title: en.navigation.routeEditorTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/explore/compare"
            options={{ title: en.navigation.routeCompareTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/plan/index"
            options={{ title: en.navigation.tripPlanTitle }}
          />
          <Stack.Screen name="trips/[tripId]/plan/tools" options={{ title: "Planning tools" }} />
          <Stack.Screen name="trips/[tripId]/plan/choose-place" options={{ title: "Choose a place" }} />
          <Stack.Screen name="trips/[tripId]/plan/activity" options={{ title: "Activity" }} />
          <Stack.Screen name="trips/[tripId]/places/index" options={{ title: "Places" }} />
          <Stack.Screen name="trips/[tripId]/places/[placeId]" options={{ title: "Place details" }} />
          <Stack.Screen name="trips/[tripId]/execution/activity" options={{ title: "Activity details" }} />
          <Stack.Screen name="trips/[tripId]/execution/delay" options={{ title: "Adjust delay" }} />
          <Stack.Screen name="trips/[tripId]/execution/disruption" options={{ title: "Report a disruption" }} />
          <Stack.Screen name="trips/[tripId]/execution/transport" options={{ title: "Change travel" }} />
          <Stack.Screen name="trips/[tripId]/execution/tour" options={{ title: "Protected tour" }} />
          <Stack.Screen name="trips/[tripId]/records/bookings" options={{ title: "Bookings" }} />
          <Stack.Screen name="trips/[tripId]/records/booking" options={{ title: "Booking record" }} />
          <Stack.Screen name="trips/[tripId]/records/lodgings" options={{ title: "Lodging segments" }} />
          <Stack.Screen name="trips/[tripId]/records/lodging" options={{ title: "Lodging record" }} />
          <Stack.Screen name="trips/[tripId]/records/review" options={{ title: "Needs review" }} />
          <Stack.Screen name="trips/[tripId]/checklist/index" options={{ title: "Checklist" }} />
          <Stack.Screen name="trips/[tripId]/checklist/edit" options={{ title: "Task" }} />
          <Stack.Screen name="trips/[tripId]/settings" options={{ title: "Trip alert preferences" }} />
          <Stack.Screen name="trips/[tripId]/lifecycle" options={{ title: "Trip lifecycle" }} />
          <Stack.Screen name="trips/[tripId]/boundaries" options={{ title: "Trip boundaries" }} />
          <Stack.Screen name="trips/[tripId]/trash" options={{ title: "Trip Trash" }} />
          <Stack.Screen name="trips/trash" options={{ title: "Trip Trash" }} />
          <Stack.Screen name="trips/[tripId]/wishlist/manage" options={{ title: "Manage saved places" }} />
          <Stack.Screen
            name="trips/[tripId]/plan/structure-preview"
            options={{ title: en.navigation.structurePreviewTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/plan/transit/[transitId]"
            options={{ title: en.navigation.transitComparatorTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/wishlist/index"
            options={{ title: en.navigation.wishlistTitle }}
          />
          <Stack.Screen
            name="trips/[tripId]/places/add"
            options={{ title: en.navigation.addPlaceTitle }}
          />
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
