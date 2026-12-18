import { createTravelPartnerApiClient } from "@/platform/api/client";
import { SupabaseAuthClient } from "@/platform/auth/authClient";
import { InMemoryTokenStore } from "@/platform/security/tokenStore";

describe("B6 authenticated transport privacy", () => {
  it("forbids native/browser HTTP cache storage even when the server sends no cache policy", async () => {
    const observed: Headers[] = [];
    const fetchImpl = jest.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      observed.push(new Headers(init?.headers));
      return new Response(JSON.stringify({ status: "alive" }), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    }) as unknown as typeof fetch;
    const api = createTravelPartnerApiClient({
      baseUrl: "https://api.travelpartner.example", tokenStore: new InMemoryTokenStore(), fetchImpl,
    });
    await api.checkLiveness();
    expect(observed).toHaveLength(1);
    expect(observed[0]!.get("Cache-Control")).toBe("no-store");
  });

  it("does not persist provider responses containing session material through HTTP caching", async () => {
    let headers!: Headers;
    const fetchImpl = jest.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      headers = new Headers(init?.headers);
      return new Response(null, { status: 204 });
    }) as unknown as typeof fetch;
    const auth = new SupabaseAuthClient({
      authBaseUrl: "https://auth.travelpartner.example/auth/v1", publishableKey: "sb_publishable_b6_privacy_test_key_123",
      redirectUrl: "travelpartner://auth/callback", environment: "production", fetchImpl,
    });
    await auth.signOut({ accessToken: "test-session-material", scope: "local" });
    expect(headers.get("Cache-Control")).toBe("no-store");
  });
});
