// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useContext } from "react";
import { useQuery } from "@tanstack/react-query";
import { ListPlatformRolesCommand } from "@coa/control-plane-client";
import type { ListPlatformRolesOutput } from "@coa/control-plane-client";
import { useControlPlaneClient } from "../components/ControlPlaneClientProvider";
import {
  RuntimeConfigContext,
  localProfileEnabled,
} from "@components/RuntimeContext";

/**
 * Platform role catalog for the Profile's platform-role dialog.
 *
 * In local console mode the cache is scoped to the current session so an
 * account switch can never render another user's catalog, and implicit
 * background retries (query-level refetch on focus/reconnect, query retry)
 * are disabled — the user's explicit refresh starts the next round.
 */
export function useListPlatformRoles(sessionId?: string) {
  const client = useControlPlaneClient();
  const isLocal = localProfileEnabled(useContext(RuntimeConfigContext));

  return useQuery<ListPlatformRolesOutput, Error>({
    queryKey: ["roles", sessionId ?? null],
    queryFn: async () => {
      return client.send(new ListPlatformRolesCommand({}));
    },
    ...(isLocal
      ? { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false }
      : {}),
  });
}
