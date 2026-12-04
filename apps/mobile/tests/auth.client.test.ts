import {
  AuthProviderError,
  parseAuthCallbackUrl,
  SupabaseAuthClient,
} from "@/platform/auth/authClient";

function jsonResp(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("SupabaseAuthClient (ordinary first-party GoTrue REST)", () => {
  const baseOpts = {
    authBaseUrl: "https://proj.supabase.co/auth/v1",
    publishableKey: "sb_publishable_test_key_123",
    redirectUrl: "travelpartner://auth/callback",
    environment: "production" as const,
    nowEpochSec: () => 1_765_000_000,
  };

  it("rejects insecure HTTP authBaseUrl outside local and service_role keys", () => {
    expect(
      () =>
        new SupabaseAuthClient({
          ...baseOpts,
          authBaseUrl: "http://proj.supabase.co/auth/v1",
          environment: "production",
        })
    ).toThrow("HTTPS");

    expect(
      () =>
        new SupabaseAuthClient({
          ...baseOpts,
          publishableKey: "eyJ_service_role_secret",
        })
    ).toThrow("service_role");
  });

  it("handles signUp immediate session, email-confirmation-pending, and provider errors", async () => {
    const calls: { url: string; headers: Headers; body: string }[] = [];
    const fetchSession = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({
        url: String(input),
        headers: new Headers(init?.headers),
        body: String(init?.body ?? ""),
      });
      return jsonResp(200, {
        access_token: "eyJ.acc.1",
        refresh_token: "rt-1",
        token_type: "bearer",
        expires_in: 3600,
        expires_at: 1_765_003_600,
        user: { id: "user-1", email: "traveler@example.com" },
      });
    }) as unknown as typeof fetch;

    const client = new SupabaseAuthClient({ ...baseOpts, fetchImpl: fetchSession });
    const res = await client.signUp({
      email: "traveler@example.com",
      password: "StrongPassword!123",
    });

    expect(res).toEqual({
      status: "AUTHENTICATED",
      session: {
        accessToken: "eyJ.acc.1",
        refreshToken: "rt-1",
        tokenType: "bearer",
        expiresIn: 3600,
        expiresAtEpochSec: 1_765_003_600,
        user: { id: "user-1", email: "traveler@example.com" },
      },
    });
    expect(calls[0]?.url).toBe(
      "https://proj.supabase.co/auth/v1/signup?redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback"
    );
    expect(calls[0]?.headers.get("apikey")).toBe("sb_publishable_test_key_123");

    // Email confirmation enabled: GoTrue returns user without tokens.
    const fetchConfirm = jest.fn(async () =>
      jsonResp(200, {
        id: "user-confirm-1",
        email: "confirm@example.com",
        confirmation_sent_at: "2026-12-04T10:00:00Z",
      })
    ) as unknown as typeof fetch;
    const confirmClient = new SupabaseAuthClient({ ...baseOpts, fetchImpl: fetchConfirm });
    await expect(
      confirmClient.signUp({ email: "confirm@example.com", password: "StrongPassword!123" })
    ).resolves.toEqual({
      status: "EMAIL_CONFIRMATION_REQUIRED",
      userId: "user-confirm-1",
      email: "confirm@example.com",
    });

    // Duplicate email & weak password errors.
    const dupClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () =>
        jsonResp(422, { error_code: "user_already_exists", msg: "User already registered" })
      ) as unknown as typeof fetch,
    });
    await expect(
      dupClient.signUp({ email: "dup@example.com", password: "StrongPassword!123" })
    ).rejects.toMatchObject({
      name: "AuthProviderError",
      kind: "USER_ALREADY_EXISTS",
      status: 422,
      isTerminalRefreshRejection: false,
    });

    const weakClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () =>
        jsonResp(422, { error_code: "weak_password", msg: "Password should be at least 8 chars" })
      ) as unknown as typeof fetch,
    });
    await expect(
      weakClient.signUp({ email: "w@example.com", password: "123" })
    ).rejects.toMatchObject({
      kind: "WEAK_PASSWORD",
    });
  });

  it("handles signInWithPassword success, invalid_credentials, and email_not_confirmed", async () => {
    const okClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async (input: RequestInfo | URL) => {
        expect(String(input)).toBe(
          "https://proj.supabase.co/auth/v1/token?grant_type=password"
        );
        return jsonResp(200, {
          access_token: "eyJ.login.jwt",
          refresh_token: "rt-login",
          expires_in: 1800,
          user: { id: "u-99", email: "ok@example.com" },
        });
      }) as unknown as typeof fetch,
    });

    const tokens = await okClient.signInWithPassword({
      email: "ok@example.com",
      password: "MySecretPassword!99",
    });
    expect(tokens.accessToken).toBe("eyJ.login.jwt");
    expect(tokens.refreshToken).toBe("rt-login");
    expect(tokens.expiresAtEpochSec).toBe(1_765_001_800);

    const badClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () =>
        jsonResp(400, { error: "invalid_grant", error_description: "Invalid login credentials" })
      ) as unknown as typeof fetch,
    });
    const secretPw = "SuperSecretPasswordDoNotLeak!42";
    try {
      await badClient.signInWithPassword({ email: "bad@example.com", password: secretPw });
      throw new Error("Expected signInWithPassword to fail");
    } catch (err) {
      expect(err).toBeInstanceOf(AuthProviderError);
      const authErr = err as AuthProviderError;
      expect(authErr.kind).toBe("INVALID_CREDENTIALS");
      expect(authErr.isTerminalRefreshRejection).toBe(false);
      expect(authErr.message).not.toContain(secretPw);
      expect(authErr.message).not.toContain("sb_publishable_test_key_123");
    }

    const unconfirmedClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () =>
        jsonResp(400, { error_code: "email_not_confirmed", msg: "Email not confirmed" })
      ) as unknown as typeof fetch,
    });
    await expect(
      unconfirmedClient.signInWithPassword({ email: "u@example.com", password: "ValidPassword!1" })
    ).rejects.toMatchObject({ kind: "EMAIL_NOT_CONFIRMED" });
  });

  it("classifies terminal refresh rejections vs transient outages strictly", async () => {
    const rotateClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        expect(String(input)).toBe(
          "https://proj.supabase.co/auth/v1/token?grant_type=refresh_token"
        );
        expect(JSON.parse(String(init?.body))).toEqual({ refresh_token: "rt-old" });
        return jsonResp(200, {
          access_token: "eyJ.rotated.jwt",
          refresh_token: "rt-rotated",
          expires_in: 3600,
          expires_at: 1_765_003_600,
        });
      }) as unknown as typeof fetch,
    });
    const rotated = await rotateClient.refreshSession("rt-old");
    expect(rotated.accessToken).toBe("eyJ.rotated.jwt");
    expect(rotated.refreshToken).toBe("rt-rotated");

    // All terminal GoTrue refresh errors MUST set isTerminalRefreshRejection = true.
    const terminalPayloads: { status: number; body: Record<string, unknown> }[] = [
      { status: 400, body: { error: "invalid_grant", error_description: "Invalid Refresh Token" } },
      { status: 400, body: { error_code: "refresh_token_not_found", msg: "Not found" } },
      { status: 400, body: { error_code: "refresh_token_already_used", msg: "Already used" } },
      { status: 401, body: { error_code: "session_not_found", msg: "Session not found" } },
      { status: 403, body: { error_code: "session_expired", msg: "Session expired" } },
    ];
    for (const sample of terminalPayloads) {
      const client = new SupabaseAuthClient({
        ...baseOpts,
        fetchImpl: jest.fn(async () => jsonResp(sample.status, sample.body)) as unknown as typeof fetch,
      });
      await expect(client.refreshSession("rt-revoked")).rejects.toMatchObject({
        name: "AuthProviderError",
        kind: "TERMINAL_REFRESH_REJECTED",
        status: sample.status,
        isTerminalRefreshRejection: true,
        isTransient: false,
      });
    }

    // Transient 5xx, 429, network offline, and timeout MUST NOT trigger terminal refresh wipe.
    const unavailableClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () => jsonResp(503, { msg: "Service unavailable" })) as unknown as typeof fetch,
    });
    await expect(unavailableClient.refreshSession("rt-1")).rejects.toMatchObject({
      kind: "PROVIDER_UNAVAILABLE",
      isTerminalRefreshRejection: false,
      isTransient: true,
    });

    const rateLimitClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () =>
        jsonResp(429, { error_code: "over_request_rate_limit" })
      ) as unknown as typeof fetch,
    });
    await expect(rateLimitClient.refreshSession("rt-1")).rejects.toMatchObject({
      kind: "RATE_LIMITED",
      isTerminalRefreshRejection: false,
      isTransient: false,
    });

    const offlineClient = new SupabaseAuthClient({
      ...baseOpts,
      fetchImpl: jest.fn(async () => {
        throw new TypeError("Network request failed");
      }) as unknown as typeof fetch,
    });
    await expect(offlineClient.refreshSession("rt-1")).rejects.toMatchObject({
      kind: "NETWORK_OFFLINE",
      isTerminalRefreshRejection: false,
      isTransient: true,
    });

    const timeoutClient = new SupabaseAuthClient({
      ...baseOpts,
      timeoutMs: 20,
      fetchImpl: jest.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        return await new Promise<Response>((_res, rej) => {
          init?.signal?.addEventListener("abort", () => {
            const err = new Error("Aborted");
            err.name = "AbortError";
            rej(err);
          });
        });
      }) as unknown as typeof fetch,
    });
    await expect(timeoutClient.refreshSession("rt-1")).rejects.toMatchObject({
      kind: "REQUEST_TIMEOUT",
      isTerminalRefreshRejection: false,
      isTransient: true,
    });
  });

  it("supports recoverPassword, updatePassword (PUT /user), and scoped signOut (local/global)", async () => {
    const requests: { url: string; method: string; auth: string | null; apikey: string | null }[] = [];
    const fetchMock = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      const url = String(input);
      requests.push({
        url,
        method: init?.method ?? "GET",
        auth: headers.get("authorization"),
        apikey: headers.get("apikey"),
      });
      if (url.includes("/recover")) {
        return new Response("", { status: 200 });
      }
      if (url.endsWith("/user")) {
        return jsonResp(200, { id: "user-42", email: "user42@example.com" });
      }
      if (url.includes("/logout?scope=local")) {
        return new Response(null, { status: 204 });
      }
      if (url.includes("/logout?scope=global")) {
        return jsonResp(200, {});
      }
      throw new Error(`Unexpected URL: ${url}`);
    }) as unknown as typeof fetch;

    const client = new SupabaseAuthClient({ ...baseOpts, fetchImpl: fetchMock });
    await client.recoverPassword({ email: "user42@example.com" });
    const updated = await client.updatePassword({
      accessToken: "eyJ.recovery.tok",
      newPassword: "NewStrongPassword!42",
    });
    expect(updated).toEqual({ id: "user-42", email: "user42@example.com" });

    await client.signOut({ accessToken: "eyJ.sess.tok", scope: "local" });
    await client.signOut({ accessToken: "eyJ.sess.tok", scope: "global" });

    expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
      "POST https://proj.supabase.co/auth/v1/recover?redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback",
      "PUT https://proj.supabase.co/auth/v1/user",
      "POST https://proj.supabase.co/auth/v1/logout?scope=local",
      "POST https://proj.supabase.co/auth/v1/logout?scope=global",
    ]);
    expect(requests[1]?.auth).toBe("Bearer eyJ.recovery.tok");
    expect(requests[2]?.auth).toBe("Bearer eyJ.sess.tok");
    expect(requests[3]?.auth).toBe("Bearer eyJ.sess.tok");
    expect(requests.every((r) => r.apikey === "sb_publishable_test_key_123")).toBe(true);
  });
});

describe("parseAuthCallbackUrl", () => {
  const expected = "travelpartner://auth/callback";

  it("parses recovery session fragments, error fragments, and ignores unrelated deep links", () => {
    const parsed = parseAuthCallbackUrl(
      "travelpartner://auth/callback#access_token=eyJ.rec.1&refresh_token=rt-rec&expires_in=3600&type=recovery",
      expected
    );
    expect(parsed).toEqual({
      kind: "SESSION",
      type: "recovery",
      accessToken: "eyJ.rec.1",
      refreshToken: "rt-rec",
      expiresIn: 3600,
      expiresAtEpochSec: null,
    });

    const errParsed = parseAuthCallbackUrl(
      "travelpartner://auth/callback#error=access_denied&error_code=otp_expired&error_description=Link+expired",
      expected
    );
    expect(errParsed).toEqual({
      kind: "ERROR",
      errorCode: "otp_expired",
      description: "Link expired",
    });

    expect(parseAuthCallbackUrl("https://evil.example/auth/callback#access_token=x", expected)).toEqual({
      kind: "IGNORED",
    });
    expect(parseAuthCallbackUrl("travelpartner://trips/123", expected)).toEqual({
      kind: "IGNORED",
    });
  });
});
