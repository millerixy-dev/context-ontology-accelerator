// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { RUNTIME_CONFIG_FILENAME } from "@coa/shared";
import { Spinner } from "@cloudscape-design/components";
import React, {
  createContext,
  PropsWithChildren,
  useEffect,
  useState,
} from "react";
import { OidcConfig } from "@auth";
import { useAppI18n } from "../../i18n/LocaleProvider";

export interface RuntimeContext {
  readonly region: string;
  readonly authority: string;
  readonly clientId: string;
  /** Configured IdP group claim name; when set, the UI reads the user's groups from this token claim. */
  readonly groupClaim?: string;
  readonly apiEndpoint?: string;
  /**
   * Local console mode (VS-CONSOLE-01): the generated client talks to the
   * same-origin `/local-api` adapter with the Web access token instead of the
   * cloud deployment's ID token. Only the local launcher's runtime config sets
   * this; the default cloud branch stays untouched.
   */
  readonly localProfile?: boolean;
  /**
   * Namespace management extension (VS-CONSOLE-02): with `"localProfile": true`
   * AND `"localNamespaceManagement": true` the console may reach the local
   * adapter's create and detail operations. Default off: the create entry is
   * unavailable and the server rejects writes regardless of this flag — it
   * only shapes the UI affordances, the decision stays server-side.
   */
  readonly localNamespaceManagement?: boolean;
  /**
   * Local ontology-management extension (VS-ONTOLOGY-01): with
   * `"localProfile": true` AND `"localOntology": true` the console shows the
   * local ontology entry on the Namespace detail page (upload, catalog,
   * revisions, releases and deployment). Default off; the AWS branch keeps its
   * existing ontology pages unconditionally.
   */
  readonly localOntology?: boolean;
  /**
   * Induce-prefix reuse extension (vs-console-induce-prefix-reuse): with
   * `"localProfile": true` AND `"localOntologyPrefix": true` the console
   * registers the namespace settings' prefix card and the Induce dialog reads
   * the namespace's confirmed prefix (readonly display, submit gating). The
   * default-off dialogs keep sending the hardcoded prefix unchanged — the
   * server's own route/entry flags remain the authority.
   */
  readonly localOntologyPrefix?: boolean;
  /** AgentCore Runtime ARN. Frontend builds the invocations URL from this + region. */
  readonly serveRuntimeArn?: string;
  /** MCP Server AgentCore Runtime ARN. Frontend builds the MCP endpoint URL from this + region. */
  readonly mcpRuntimeArn?: string;
  /** Monorepo version (from VERSION), rendered as a badge in the UI. */
  readonly version?: string;
  /** Show the Evaluate page; hidden unless runtime-config.json sets this to true. */
  readonly evaluatePanel?: boolean;
  readonly oidcConfig: OidcConfig;
}

/** Whether the local console mode is turned on (only by `"localProfile": true`). */
export const localProfileEnabled = (config: RuntimeContext | undefined) =>
  config?.localProfile === true;

/**
 * Whether the local Namespace management extension is on: local profile AND
 * the explicit management flag. The server's own configuration is the
 * authority; this only decides which affordances the UI offers.
 */
export const localNamespaceManagementEnabled = (
  config: RuntimeContext | undefined,
) => config?.localProfile === true && config?.localNamespaceManagement === true;

/**
 * Whether the local ontology-management UI is on: local profile AND the
 * explicit feature flag. The server owns the decision; this flag only shapes
 * which affordances the console offers.
 */
export const localOntologyEnabled = (config: RuntimeContext | undefined) =>
  config?.localProfile === true && config?.localOntology === true;

/**
 * Whether the induce-prefix reuse UI is on: local profile AND the explicit
 * prefix flag. The server's own entry/engine flags decide what actually
 * exists; this flag only shapes which affordances the console offers.
 */
export const localOntologyPrefixEnabled = (
  config: RuntimeContext | undefined,
) => config?.localProfile === true && config?.localOntologyPrefix === true;

/** Whether the Evaluate page is turned on (only by `"evaluatePanel": true`). */
export const evaluatePanelEnabled = (config: RuntimeContext | undefined) =>
  config?.evaluatePanel === true;

export const RuntimeConfigContext = createContext<RuntimeContext | undefined>(
  undefined,
);

/**
 * Loads `/runtime-config.json` at mount and provides it via {@link RuntimeConfigContext}.
 *
 * Required fields: `region`, `authority`, `clientId`.
 *
 * Renders an error message if the config is missing or invalid.
 * Should be the outermost provider wrapping {@link Auth} in `main.tsx`.
 */
export const RuntimeContextProvider: React.FC<PropsWithChildren> = ({
  children,
}) => {
  const { t } = useAppI18n();
  const [runtimeContext, setRuntimeContext] = useState<
    RuntimeContext | undefined
  >();
  const [error, setError] = useState<string | undefined>();

  useEffect(() => {
    fetch(`/${RUNTIME_CONFIG_FILENAME}`)
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then((config: Record<string, string>) => {
        if (!config.region || !config.authority || !config.clientId) {
          setError(
            t("runtime-config.json must have region, authority, and clientId."),
          );
          return;
        }
        const oidcConfig: OidcConfig = {
          authority: config.authority,
          clientId: config.clientId,
          scope: config.scope,
          resource: config.resource,
        };
        setRuntimeContext({
          ...config,
          oidcConfig,
        } as unknown as RuntimeContext);
      })
      .catch(() => setError(t("No runtime-config.json detected")));
  }, [t]);

  if (error) {
    return <div style={{ padding: "2rem", color: "#d13212" }}>{error}</div>;
  }

  return runtimeContext ? (
    <RuntimeConfigContext.Provider value={runtimeContext}>
      {children}
    </RuntimeConfigContext.Provider>
  ) : (
    <Spinner />
  );
};
