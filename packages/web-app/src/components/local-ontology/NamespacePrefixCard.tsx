// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The namespace's induce-prefix card (vs-console-induce-prefix-reuse) — the
 * settings entry the Induce dialog's readonly display answers to. Read-only
 * once a value is confirmed: the binding is fixed for the namespace's
 * lifetime. Before that a platform administrator confirms one here; the
 * server rejects a second, different confirmation with 409 and keeps the
 * saved value out of every denial, so the card never discloses one.
 *
 * Rendered only by the local ontology workbench when the runtime's
 * localOntologyPrefix flag is on; the AWS branch never mounts it.
 */
import React, { useCallback, useContext, useEffect, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useApiClient } from "@components/ApiClientProvider";
import { NoSchemaAccess } from "@components/SchemaAccessGate";
import { isForbiddenError } from "@utils";
import {
  ontologyIngestState,
  ONTOLOGY_INGEST_STATUS,
} from "@utils/ontology-display";
import {
  confirmNamespacePrefix,
  getNamespacePrefixBinding,
  listOntologies,
  type ListedOntology,
  type PrefixBindingView,
} from "../../services/ontology-engine";
import {
  RuntimeConfigContext,
  localOntologyPrefixEnabled,
} from "../RuntimeContext";
import { useAppI18n } from "../../i18n/LocaleProvider";

/** The client-side mirror of the server's stored form: a bare prefix gains a
 *  trailing ``#``, an explicit trailing ``/`` is kept. Charset validation
 *  stays server-side — an invalid input surfaces the server's 400 message. */
function previewConfirmedPrefix(value: string): string {
  if (!value) return "";
  return value.endsWith("#") || value.endsWith("/") ? value : `${value}#`;
}

export const NamespacePrefixCard: React.FC<{ namespaceId: string }> = ({
  namespaceId,
}) => {
  const { locale, t } = useAppI18n();
  const apiClient = useApiClient();
  const localOntologyPrefix = localOntologyPrefixEnabled(
    useContext(RuntimeConfigContext),
  );
  const [binding, setBinding] = useState<PrefixBindingView | null>(null);
  const [loading, setLoading] = useState(true);
  const [readError, setReadError] = useState<string | null>(null);
  const [forbidden, setForbidden] = useState(false);
  // The namespace's induced registrations, read only while unconfirmed so the
  // administrator can verify the value against the existing ontology.
  const [candidates, setCandidates] = useState<ListedOntology[] | null>(null);
  const [draft, setDraft] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);

  const fetchBinding = useCallback(() => {
    if (!namespaceId) return;
    setLoading(true);
    setReadError(null);
    setForbidden(false);
    getNamespacePrefixBinding(apiClient, namespaceId)
      .then((view) => setBinding(view))
      .catch((e: unknown) => {
        if (isForbiddenError(e)) {
          setForbidden(true);
          return;
        }
        setReadError(
          e instanceof Error
            ? e.message
            : t("Failed to load the confirmed prefix"),
        );
      })
      .finally(() => setLoading(false));
  }, [apiClient, namespaceId, t]);

  useEffect(() => {
    if (!localOntologyPrefix) return;
    fetchBinding();
  }, [fetchBinding, localOntologyPrefix]);

  useEffect(() => {
    if (!localOntologyPrefix) return;
    if (binding === null || binding.status !== "unconfigured") {
      setCandidates(null);
      return;
    }
    let cancelled = false;
    listOntologies(apiClient, namespaceId, { ontology_type: "induced" })
      .then((rows) => {
        if (!cancelled) setCandidates(rows);
      })
      .catch(() => {
        // Verification display is best-effort: the server's own checks are
        // authoritative and surface on the confirm attempt.
        if (!cancelled) setCandidates(null);
      });
    return () => {
      cancelled = true;
    };
  }, [localOntologyPrefix, binding, apiClient, namespaceId]);

  const onConfirm = () => {
    if (!namespaceId || confirming) return;
    setConfirming(true);
    setConfirmError(null);
    confirmNamespacePrefix(apiClient, namespaceId, draft.trim())
      .then((view) => {
        setBinding(view);
        setDraft("");
      })
      .catch((e: unknown) => {
        setConfirmError(
          e instanceof Error ? e.message : t("Failed to confirm the prefix"),
        );
      })
      .finally(() => setConfirming(false));
  };

  if (!localOntologyPrefix) return null;

  const preview = previewConfirmedPrefix(draft.trim());
  const single =
    candidates !== null && candidates.length === 1 ? candidates[0] : null;
  const singleIngestState = single ? ontologyIngestState(single) : null;
  const singleIngest = singleIngestState
    ? ONTOLOGY_INGEST_STATUS[singleIngestState]
    : null;

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={t(
            "The ontology URI prefix every induction of this namespace reuses.",
          )}
          actions={
            <Button
              iconName="refresh"
              loading={loading}
              onClick={() => fetchBinding()}
            >
              {t("Refresh")}
            </Button>
          }
        >
          {t("Ontology URI prefix")}
        </Header>
      }
    >
      {loading ? (
        <Box textAlign="center" padding="m">
          <Spinner />
        </Box>
      ) : forbidden ? (
        <NoSchemaAccess kind="ontology" />
      ) : readError !== null ? (
        <Alert
          type="error"
          header={t("Failed to load the confirmed prefix")}
          action={<Button onClick={() => fetchBinding()}>{t("Retry")}</Button>}
        >
          {readError}
        </Alert>
      ) : binding === null ? null : binding.status === "confirmed" ? (
        <KeyValuePairs
          columns={1}
          items={[
            {
              label: t("Prefix"),
              value: (
                <Input
                  value={binding.ontologyUriPrefix ?? ""}
                  readOnly
                  data-testid="confirmed-prefix-value"
                />
              ),
            },
            {
              label: t("Confirmed by"),
              value: binding.confirmedBy || "—",
            },
            {
              label: t("Confirmed at"),
              value: binding.confirmedAt
                ? new Date(binding.confirmedAt).toLocaleString(locale)
                : "—",
            },
            {
              label: t("Status"),
              value: (
                <StatusIndicator type="success">
                  {t("Confirmed")}
                </StatusIndicator>
              ),
            },
          ]}
        />
      ) : (
        <SpaceBetween size="m">
          <StatusIndicator type="warning">
            {t("Not confirmed yet")}
          </StatusIndicator>
          <FormField
            label={t("Ontology URI prefix")}
            description={t(
              "A bare prefix gains a trailing #; an explicit trailing / is kept. The value is fixed for this namespace once confirmed.",
            )}
            constraintText={
              preview
                ? t("Will be saved as {prefix}", { prefix: preview })
                : undefined
            }
          >
            <Input
              value={draft}
              onChange={({ detail }) => {
                setDraft(detail.value);
                setConfirmError(null);
              }}
              placeholder="http://coa.local/pc#"
            />
          </FormField>
          {single && singleIngest && (
            <Alert
              type="info"
              header={t("Existing induced ontology to verify against")}
            >
              <SpaceBetween size="xxs">
                <Box variant="code">{single.ontologyId}</Box>
                <StatusIndicator type={singleIngest.type}>
                  {t(singleIngest.label)}
                </StatusIndicator>
              </SpaceBetween>
            </Alert>
          )}
          {candidates !== null && candidates.length > 1 && (
            <Alert type="warning">
              {t(
                "This namespace has {count} induced ontologies; resolve them to one before confirming a prefix.",
                { count: candidates.length },
              )}
            </Alert>
          )}
          {confirmError !== null && (
            <Alert type="error" header={t("The prefix was not confirmed")}>
              {confirmError}
            </Alert>
          )}
          <SpaceBetween direction="horizontal" size="xs">
            <Button
              variant="primary"
              loading={confirming}
              disabled={!draft.trim()}
              onClick={onConfirm}
            >
              {t("Confirm prefix")}
            </Button>
            <Box color="text-body-secondary" variant="small">
              {t("Confirmation requires a platform administrator.")}
            </Box>
          </SpaceBetween>
        </SpaceBetween>
      )}
    </Container>
  );
};
