// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, {
  createContext,
  PropsWithChildren,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { ControlPlaneServiceClient } from "@coa/control-plane-client";
import { RuntimeConfigContext, localProfileEnabled } from "../RuntimeContext";
import { OIDCProvider } from "@auth";

const ControlPlaneClientContext = createContext<
  ControlPlaneServiceClient | undefined
>(undefined);

export const useControlPlaneClient = (): ControlPlaneServiceClient => {
  const ctx = useContext(ControlPlaneClientContext);
  if (!ctx)
    throw new Error(
      "useControlPlaneClient must be used within ControlPlaneClientProvider",
    );
  return ctx;
};

/**
 * A refusal's sentence, wherever the service wrote it. The sources service answers `{error, ...}`  while the generated client reads only `message`, falling back to "UnknownError"; the client keeps every body
 * field on the exception, so the sentence is there to read. A modeled `message` is kept as it is.
 */
function withServiceSentence(err: unknown): unknown {
  if (err instanceof Error) {
    const sentence = "error" in err ? err.error : undefined;
    const fallback = !err.message || err.message === "UnknownError";
    if (fallback && typeof sentence === "string" && sentence) {
      err.message = sentence;
    }
  }
  return err;
}

/**
 * Local console token provider (VS-CONSOLE-01).
 *
 * The local API adapter only accepts access tokens, so this provider returns
 * `getAccessToken()` with the access token's own `expires_at` as the SDK
 * expiration — never the ID token or `profile.exp`, which gate the cloud
 * branch. A lifetime the session cannot determine is a refusal, not a guess:
 * the SDK must not cache a token without an expiration. Concurrent callers
 * share one in-flight renewal so a Profile refresh that fans out to three
 * lists renews the token once.
 */
function buildLocalTokenProvider(oidcConfig: NonNullable<RuntimeConfigish>) {
  let inFlight: Promise<{ token: string; expiration: Date }> | undefined;
  return async (): Promise<{ token: string; expiration: Date }> => {
    if (inFlight) return inFlight;
    inFlight = (async () => {
      const provider = OIDCProvider.build(oidcConfig);
      const token = await provider.getAccessToken();
      const user = await provider.getUser();
      if (!user?.expires_at) {
        throw new Error(
          "Access token lifetime is unknown; refusing to reuse the credential.",
        );
      }
      return { token, expiration: new Date(user.expires_at * 1000) };
    })();
    inFlight.finally(() => {
      inFlight = undefined;
    });
    return inFlight;
  };
}

type RuntimeConfigish = {
  authority: string;
  clientId: string;
  scope?: string;
};

export const ControlPlaneClientProvider: React.FC<PropsWithChildren> = ({
  children,
}) => {
  const runtimeContext = useContext(RuntimeConfigContext);
  const apiEndpoint = runtimeContext?.apiEndpoint;
  const oidcConfig = runtimeContext?.oidcConfig;
  const isLocalProfile = localProfileEnabled(runtimeContext);
  // Local console mode: every account change rebuilds the generated client.
  // The SDK memoizes the token identity until its expiration, so without a
  // rebuild the first minutes after a sign-out / sign-in could still send the
  // previous account's access token.
  const [sessionEpoch, setSessionEpoch] = useState(0);
  useEffect(() => {
    if (!isLocalProfile || !oidcConfig) return;
    const provider = OIDCProvider.build(oidcConfig);
    const bumpSessionEpoch = () => setSessionEpoch((epoch) => epoch + 1);
    provider.userManager.events.addUserLoaded(bumpSessionEpoch);
    provider.userManager.events.addUserUnloaded(bumpSessionEpoch);
    return () => {
      provider.userManager.events.removeUserLoaded(bumpSessionEpoch);
      provider.userManager.events.removeUserUnloaded(bumpSessionEpoch);
    };
  }, [isLocalProfile, oidcConfig]);

  const client = useMemo(() => {
    if (!apiEndpoint || !oidcConfig) return undefined;
    const provider = OIDCProvider.build(oidcConfig);

    const tokenProvider = isLocalProfile
      ? buildLocalTokenProvider(oidcConfig)
      : async () => {
          const token = await provider.getIdToken();
          if (!token)
            throw new Error("Failed to retrieve authentication token");
          // smithy's memoizeIdentityProvider caches an identity without an
          // `expiration` forever, so return the ID token's own `exp` (it is the
          // bearer) to make the SDK re-invoke this provider.
          const user = await provider.getUser();
          const expiration =
            user?.profile?.exp !== undefined
              ? new Date(user.profile.exp * 1000)
              : undefined;
          return { token, expiration };
        };

    // The smithy client needs an absolute endpoint; a same-origin prefix from
    // the local runtime config is resolved against this window's origin.
    const resolvedEndpoint = /^https?:\/\//.test(apiEndpoint)
      ? apiEndpoint
      : `${window.location.origin}${apiEndpoint}`;
    const created = new ControlPlaneServiceClient({
      endpoint: resolvedEndpoint.replace(/\/$/, ""),
      token: tokenProvider,
      // Local reads never retry implicitly: a revoked grant or a failing page
      // must reach the UI on the first response so the user decides to reload.
      ...(isLocalProfile ? { maxAttempts: 1 } : {}),
    });
    created.middlewareStack.add(
      (next) => async (args) => {
        try {
          return await next(args);
        } catch (err) {
          throw withServiceSentence(err);
        }
      },
      { step: "initialize", name: "coaServiceSentence" },
    );
    return created;
    // sessionEpoch is a rebuild trigger, not a client input.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiEndpoint, oidcConfig, isLocalProfile, sessionEpoch]);

  return (
    <ControlPlaneClientContext.Provider value={client}>
      {children}
    </ControlPlaneClientContext.Provider>
  );
};
