// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useContext } from "react";
import { useQuery } from "@tanstack/react-query";
import { ListPrincipalGrantsCommand } from "@coa/control-plane-client";
import type { ListPrincipalGrantsOutput } from "@coa/control-plane-client";
import { useControlPlaneClient } from "../components/ControlPlaneClientProvider";
import {
  RuntimeConfigContext,
  localProfileEnabled,
} from "@components/RuntimeContext";
import { collectAllPages } from "../utils/pagination";

const SELF_PRINCIPAL = "me";

/**
 * The caller's own grants, every page merged into one output.
 *
 * In local console mode the cache is scoped to the current session (an account
 * switch can never render another user's grants) and implicit retries are
 * disabled: a failed page fails the whole listing, the UI shows the error and
 * the user's explicit refresh restarts from the first page.
 */
export function useListPrincipalGrants(sessionId?: string) {
  const client = useControlPlaneClient();
  const isLocal = localProfileEnabled(useContext(RuntimeConfigContext));

  return useQuery<ListPrincipalGrantsOutput, Error>({
    queryKey: ["principals", SELF_PRINCIPAL, sessionId ?? null, "grants"],
    // Every page, merged into one output: the profile lists all of the
    // caller's grants. A page can be short or empty while nextToken is set.
    queryFn: async () => {
      const grants = await collectAllPages(
        "ListPrincipalGrants",
        async (nextToken) => {
          const out = await client.send(
            new ListPrincipalGrantsCommand({
              principalId: SELF_PRINCIPAL,
              nextToken,
            }),
          );
          return { items: out.grants ?? [], nextToken: out.nextToken };
        },
      );
      return { grants };
    },
    ...(isLocal
      ? { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false }
      : {}),
  });
}
