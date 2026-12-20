// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, {
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Badge from "@cloudscape-design/components/badge";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Link from "@cloudscape-design/components/link";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import Table from "@cloudscape-design/components/table";
import Tabs from "@cloudscape-design/components/tabs";
import type { TableProps } from "@cloudscape-design/components/table";
import {
  GetNamespaceRoleCommand,
  type GrantSummary,
  type RoleDetail,
  type NamespaceSummary,
} from "@coa/control-plane-client";
import { useQueryClient } from "@tanstack/react-query";
import { useUser } from "@auth/index";
import { useListPrincipalGrants, useListPlatformRoles } from "@api-hooks/index";
import { useBreadcrumbTrail } from "@api-hooks/use-breadcrumb-trail";
import { useCurrentNamespace } from "@components/NamespaceProvider";
import { useControlPlaneClient } from "@components/ControlPlaneClientProvider";
import {
  RuntimeConfigContext,
  localProfileEnabled,
} from "@components/RuntimeContext";
import { formatTimestamp } from "@utils/helpers";
import { localizePrincipalType } from "@utils/principal-type";
import { useAppI18n, type AppTranslate } from "../i18n/LocaleProvider";

function namespaceColumns(
  t: AppTranslate,
): TableProps.ColumnDefinition<NamespaceSummary>[] {
  return [
    {
      id: "name",
      header: t("Namespace"),
      cell: (n) => n.displayName ?? n.name ?? "",
      isRowHeader: true,
    },
    { id: "status", header: t("Status"), cell: (n) => n.status ?? "—" },
    {
      id: "sources",
      header: t("Sources"),
      cell: (n) => n.sourceCount ?? 0,
    },
  ];
}

/** The identity of one role-detail read, used to discard stale responses. */
interface DetailRequest {
  round: number;
  namespaceId: string | null;
  roleId: string;
}

export const ProfilePage: React.FC = () => {
  const { t } = useAppI18n();
  const { user } = useUser();
  const isLocal = localProfileEnabled(useContext(RuntimeConfigContext));
  const queryClient = useQueryClient();
  useBreadcrumbTrail([{ text: t("Profile") }]);
  const client = useControlPlaneClient();
  const {
    namespaces,
    isLoading: namespacesLoading,
    listError: namespacesError,
  } = useCurrentNamespace();
  const sessionId = user?.userid;
  // The refresh round: entering the page starts round 0; the Refresh button
  // and any manual reload start the next one. Detail responses from an older
  // round (or another account) are discarded, never rendered.
  const [round, setRound] = useState(0);
  const {
    data: grantsData,
    isLoading: grantsLoading,
    error: grantsError,
    isFetching: isFetchingGrants,
  } = useListPrincipalGrants(sessionId);
  const {
    data: platformRolesData,
    error: rolesError,
    isFetching: isFetchingRoles,
  } = useListPlatformRoles(sessionId);
  const [roleDetail, setRoleDetail] = useState<RoleDetail | null>(null);
  const [detailRequest, setDetailRequest] = useState<DetailRequest | null>(
    null,
  );
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const pendingRequest = useRef<DetailRequest | null>(null);

  // A failed listing must not read as an empty account: hide whatever an
  // earlier round had rendered and show the error instead.
  const grants: GrantSummary[] = grantsError
    ? []
    : ((grantsData?.grants as GrantSummary[]) ?? []);
  const platformRoles = rolesError ? [] : (platformRolesData?.roles ?? []);
  // The page only renders complete rounds: every listing succeeded, or none
  // of the stale content survives a failure.
  const refreshInFlight =
    isFetchingGrants || isFetchingRoles || namespacesLoading;

  const startRefreshRound = useCallback(async () => {
    const nextRound = round + 1;
    setRound(nextRound);
    // A new round invalidates every old detail immediately: the modal closes
    // and no stale description survives the refresh.
    setRoleDetail(null);
    setDetailRequest(null);
    setDetailError(null);
    await Promise.all([
      queryClient.invalidateQueries({
        queryKey: ["principals", "me", sessionId ?? null, "grants"],
      }),
      queryClient.invalidateQueries({ queryKey: ["roles", sessionId ?? null] }),
      queryClient.invalidateQueries({
        queryKey: ["namespaces", sessionId ?? null],
      }),
    ]);
  }, [queryClient, round, sessionId]);

  // Entering the page (or returning to it after an account switch: the
  // session-scoped keys make any other account's cache invisible) starts a
  // fresh round so the page never renders a previous session's data.
  useEffect(() => {
    void startRefreshRound();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  if (!user) return null;

  async function handleRoleClick(grant: GrantSummary) {
    if (refreshInFlight) return;
    const namespaceId =
      grant.namespaceId && grant.namespaceId !== "GLOBAL"
        ? grant.namespaceId
        : null;
    const request: DetailRequest = {
      round,
      namespaceId,
      roleId: grant.role ?? "",
    };
    pendingRequest.current = request;
    setDetailRequest(request);
    setRoleDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    try {
      if (namespaceId) {
        const res = await client.send(
          new GetNamespaceRoleCommand({
            namespaceId,
            roleId: grant.role,
          }),
        );
        // Late or cross-round responses are dropped: only the newest request
        // may paint the modal, and only with the role it asked for.
        if (pendingRequest.current !== request) return;
        if (res.role?.roleId && res.role.roleId !== grant.role) {
          setDetailError(t("The returned role does not match the request."));
          return;
        }
        setRoleDetail(res.role ?? null);
      } else {
        const match = platformRoles.find(
          (r) => r.roleId === grant.role || r.name === grant.role,
        );
        if (pendingRequest.current !== request) return;
        setRoleDetail(
          match
            ? ({ ...match, cedarPolicy: undefined } as unknown as RoleDetail)
            : ({
                name: grant.role,
                scope: "PLATFORM",
              } as unknown as RoleDetail),
        );
      }
    } catch (err) {
      if (pendingRequest.current !== request) return;
      const sentence =
        err instanceof Error && err.message && err.message !== "UnknownError"
          ? err.message
          : t("Failed to load role details.");
      setDetailError(sentence);
    } finally {
      if (pendingRequest.current === request) setDetailLoading(false);
    }
  }

  const grantColumns: TableProps.ColumnDefinition<GrantSummary>[] = [
    {
      id: "role",
      header: t("Role"),
      isRowHeader: true,
      cell: (g) => (
        <Link onFollow={() => void handleRoleClick(g)}>{g.role}</Link>
      ),
    },
    {
      id: "principalType",
      header: t("Principal type"),
      cell: (g) => localizePrincipalType(g.principalType, t),
    },
    {
      id: "namespace",
      header: t("Namespace"),
      cell: (g) => g.namespaceId ?? "—",
    },
    {
      id: "grantedAt",
      header: t("Granted at"),
      cell: (g) => formatTimestamp(g.grantedAt),
    },
    {
      id: "grantedBy",
      header: t("Granted by"),
      cell: (g) => g.grantedBy ?? "—",
    },
  ];

  const grantsFailed = Boolean(grantsError);
  const rolesFailed = Boolean(rolesError);
  const namespacesFailed = Boolean(namespacesError);

  return (
    <SpaceBetween size="l">
      <Header
        variant="h1"
        actions={
          <Button
            iconName="refresh"
            loading={refreshInFlight}
            onClick={() => void startRefreshRound()}
          >
            {t("Refresh")}
          </Button>
        }
      >
        {t("Profile")}
      </Header>

      <Container header={<Header variant="h2">{t("Identity")}</Header>}>
        <KeyValuePairs
          columns={3}
          items={[
            { label: t("Name"), value: user.name || "—" },
            { label: t("Email"), value: user.email || "—" },
            {
              label: t("Group / Team"),
              value:
                user.groups.length > 0 ? (
                  <SpaceBetween direction="horizontal" size="xs">
                    {user.groups.map((g) => (
                      <Badge key={g}>{g}</Badge>
                    ))}
                  </SpaceBetween>
                ) : (
                  "—"
                ),
            },
          ]}
        />
      </Container>

      <Tabs
        tabs={[
          {
            id: "roles",
            label: t("Roles ({count})", { count: grants.length }),
            content: (
              <SpaceBetween size="s">
                {/* A failed or incomplete round never reads as "you have no
                    roles": the stale table is hidden and the error is shown. */}
                {grantsFailed && (
                  <Alert type="error" header={t("Failed to load your roles")}>
                    {grantsError?.message}
                  </Alert>
                )}
                <Table<GrantSummary>
                  variant="container"
                  items={grantsFailed ? [] : grants}
                  columnDefinitions={grantColumns}
                  trackBy="grantId"
                  loading={grantsLoading}
                  loadingText={t("Loading roles...")}
                  header={
                    <Header variant="h2" counter={`(${grants.length})`}>
                      {t("Your roles")}
                    </Header>
                  }
                  empty={
                    <Box textAlign="center" color="text-body-secondary">
                      {grantsFailed || rolesFailed
                        ? t("Roles could not be loaded.")
                        : t("No roles assigned.")}
                    </Box>
                  }
                />
              </SpaceBetween>
            ),
          },
          {
            id: "namespaces",
            label: t("Namespaces ({count})", { count: namespaces.length }),
            content: (
              <SpaceBetween size="s">
                {isLocal && namespacesFailed && (
                  <Alert
                    type="error"
                    header={t("Failed to load your namespaces")}
                  >
                    {namespacesError?.message}
                  </Alert>
                )}
                <Table<NamespaceSummary>
                  variant="container"
                  items={isLocal && namespacesFailed ? [] : namespaces}
                  columnDefinitions={namespaceColumns(t)}
                  trackBy="namespaceId"
                  header={
                    <Header variant="h2" counter={`(${namespaces.length})`}>
                      {t("Namespace memberships")}
                    </Header>
                  }
                  empty={
                    <Box textAlign="center" color="text-body-secondary">
                      {isLocal && namespacesFailed
                        ? t("Namespaces could not be loaded.")
                        : t("No namespace memberships.")}
                    </Box>
                  }
                />
              </SpaceBetween>
            ),
          },
        ]}
      />

      <Modal
        visible={roleDetail !== null || detailLoading || detailError !== null}
        onDismiss={() => {
          pendingRequest.current = null;
          setRoleDetail(null);
          setDetailRequest(null);
          setDetailError(null);
        }}
        header={roleDetail?.name ?? t("Role details")}
        size="large"
      >
        {detailLoading ? (
          <Spinner />
        ) : detailError ? (
          <SpaceBetween size="m">
            <Alert type="error" header={t("Failed to load role details")}>
              {detailError}
            </Alert>
            {detailRequest && (
              <Button
                onClick={() => {
                  const request = detailRequest;
                  setDetailError(null);
                  setDetailLoading(true);
                  void (async () => {
                    try {
                      if (request.namespaceId) {
                        const res = await client.send(
                          new GetNamespaceRoleCommand({
                            namespaceId: request.namespaceId,
                            roleId: request.roleId,
                          }),
                        );
                        if (pendingRequest.current !== request) return;
                        setRoleDetail(res.role ?? null);
                      } else {
                        const match = platformRoles.find(
                          (r) =>
                            r.roleId === request.roleId ||
                            r.name === request.roleId,
                        );
                        if (pendingRequest.current !== request) return;
                        setRoleDetail(
                          match
                            ? ({
                                ...match,
                                cedarPolicy: undefined,
                              } as unknown as RoleDetail)
                            : ({
                                name: request.roleId,
                                scope: "PLATFORM",
                              } as unknown as RoleDetail),
                        );
                      }
                    } catch (retryError) {
                      if (pendingRequest.current !== request) return;
                      setDetailError(
                        retryError instanceof Error && retryError.message
                          ? retryError.message
                          : t("Failed to load role details."),
                      );
                    } finally {
                      if (pendingRequest.current === request)
                        setDetailLoading(false);
                    }
                  })();
                }}
              >
                {t("Retry")}
              </Button>
            )}
          </SpaceBetween>
        ) : roleDetail ? (
          <SpaceBetween size="m">
            <KeyValuePairs
              columns={2}
              items={[
                { label: t("Role"), value: roleDetail.name ?? "—" },
                { label: t("Scope"), value: roleDetail.scope ?? "—" },
                {
                  label: t("Description"),
                  value: roleDetail.description ?? "—",
                },
                {
                  label: t("Built-in"),
                  value: roleDetail.isBuiltIn ? t("Yes") : t("No"),
                },
              ]}
            />
            {roleDetail.cedarPolicy && (
              <Container
                header={<Header variant="h3">{t("Cedar policy")}</Header>}
              >
                <Box variant="code">
                  <pre style={{ whiteSpace: "pre-wrap", margin: 0 }}>
                    {roleDetail.cedarPolicy}
                  </pre>
                </Box>
              </Container>
            )}
          </SpaceBetween>
        ) : null}
      </Modal>
    </SpaceBetween>
  );
};
