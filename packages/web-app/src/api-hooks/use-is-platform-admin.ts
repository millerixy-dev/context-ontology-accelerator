// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useListPrincipalGrants } from "./use-list-principal-grants";

/**
 * Whether the current session carries a platform-admin grant.
 *
 * Derived from the caller's own grants (the same cache the Profile renders),
 * so the console can shape affordances — e.g. the create entry — without a
 * second operation. Display-only: the server re-decides every action.
 */
export function useIsPlatformAdmin(): boolean {
  const { data } = useListPrincipalGrants();
  return Boolean(
    data?.grants?.some(
      (grant) =>
        grant.role === "platform-admin" && grant.namespaceId === "GLOBAL",
    ),
  );
}
