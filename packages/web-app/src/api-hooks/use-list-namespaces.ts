// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useContext } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { ListNamespacesCommand } from "@coa/control-plane-client";
import type { ListNamespacesOutput } from "@coa/control-plane-client";
import { useControlPlaneClient } from "@components/ControlPlaneClientProvider";
import {
  RuntimeConfigContext,
  localProfileEnabled,
} from "@components/RuntimeContext";

/**
 * The namespaces the caller can see, one page at a time.
 *
 * In local console mode the cache is scoped to the current session and
 * implicit retries are disabled — the Profile and the namespace switcher share
 * this query and its cache, so both show exactly the round's result.
 */
export function useListNamespaces(sessionId?: string) {
  const client = useControlPlaneClient();
  const isLocal = localProfileEnabled(useContext(RuntimeConfigContext));

  return useInfiniteQuery<ListNamespacesOutput, Error>({
    queryKey: ["namespaces", sessionId ?? null],
    queryFn: async ({ pageParam }) => {
      return client.send(
        new ListNamespacesCommand({
          nextToken: pageParam as string | undefined,
        }),
      );
    },
    getNextPageParam: (lastPage) => lastPage.nextToken,
    initialPageParam: undefined as string | undefined,
    ...(isLocal
      ? { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false }
      : {}),
  });
}
