// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.4: local revisions, releases and deployment.
 *
 * The reference registration and its local revisions are separate sources:
 * creating a revision never edits the uploaded reference. A new revision is
 * EXPLICIT — it carries the staged Turtle s3Key of a second upload plus the
 * base revision it extends. Publishing takes the exact set the user confirms
 * (no auto-inclusion), and does not move the active pointer. Only deployment
 * switches the active version, guarded by the expected sequence; a failed
 * deployment leaves the previously active version displayed.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Checkbox from "@cloudscape-design/components/checkbox";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useApiClient } from "@components/ApiClientProvider";
import { useAppI18n } from "../../i18n/LocaleProvider";
import {
  createLocalDeployment,
  createLocalRelease,
  createLocalRevision,
  getLocalDeployment,
  listLocalReleases,
  listLocalRevisions,
  newClientToken,
  type LocalRelease,
  type LocalRevision,
} from "../../services/local-ontology";

export interface LocalOntologyVersionsProps {
  namespaceId: string;
  accountId?: string;
}

/** The release API names a revision by its ontology and local revision id. */
function revisionLabel(revision: LocalRevision): string {
  return revision.revisionId.includes(":")
    ? revision.revisionId
    : `${revision.ontologyId}:${revision.revisionId}`;
}

export const LocalOntologyVersions: React.FC<LocalOntologyVersionsProps> = ({
  namespaceId,
  accountId = "",
}) => {
  const { t } = useAppI18n();
  const api = useApiClient();
  const [revisions, setRevisions] = useState<LocalRevision[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [activeReleaseId, setActiveReleaseId] = useState<string | null>(null);
  const [updateSeq, setUpdateSeq] = useState(0);
  const [lastRelease, setLastRelease] = useState<LocalRelease | null>(null);
  const [message, setMessage] = useState<{
    kind: "success" | "error" | "info";
    text: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);

  const refresh = useCallback(
    async (clearMessage = true) => {
      const mine = generation.current;
      if (clearMessage) setMessage(null);
      try {
        const [revisionPage, releasePage] = await Promise.all([
          listLocalRevisions(api, namespaceId),
          listLocalReleases(api, namespaceId),
        ]);
        if (mine !== generation.current) return;
        setRevisions(revisionPage.items);
        setActiveReleaseId(releasePage.activeReleaseId ?? null);
        setUpdateSeq(releasePage.updateSeq ?? 0);
      } catch (e) {
        if (mine !== generation.current) return;
        setMessage({
          kind: "error",
          text: e instanceof Error ? e.message : t("Failed to load ontologies"),
        });
      }
    },
    [api, namespaceId, t],
  );

  useEffect(() => {
    generation.current += 1;
    setRevisions([]);
    setSelected(new Set());
    setActiveReleaseId(null);
    setUpdateSeq(0);
    setLastRelease(null);
    setMessage(null);
    return () => {
      generation.current += 1;
    };
  }, [namespaceId, accountId]);

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, namespaceId, accountId]);

  const toggle = useCallback((revisionKey: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(revisionKey)) next.delete(revisionKey);
      else next.add(revisionKey);
      return next;
    });
  }, []);

  const importRevision = useCallback(async () => {
    const first = revisions[0];
    if (!first) return;
    setBusy(true);
    setMessage(null);
    const mine = generation.current;
    try {
      // Mode A: a revision from the authoritative registration. The explicit
      // new-revision path (baseRevisionId + s3Key) is offered by the import
      // card's second upload; here we never fabricate a staged object.
      const result = await createLocalRevision(api, namespaceId, {
        registrationId: first.source?.registrationId ?? first.ontologyId,
        clientToken: newClientToken(),
      });
      if (mine !== generation.current) return;
      setMessage({
        kind: "success",
        text: t("Created revision {revisionId}.", {
          revisionId: result.revisionId,
        }),
      });
      await refresh(false);
    } catch (e) {
      if (mine !== generation.current) return;
      setMessage({
        kind: "error",
        text:
          e instanceof Error
            ? e.message
            : t("Upload failed. Please try again."),
      });
    } finally {
      if (mine === generation.current) setBusy(false);
    }
  }, [api, revisions, namespaceId, refresh, t]);

  const publish = useCallback(async () => {
    const revisionIds = revisions
      .filter((r) => selected.has(revisionLabel(r)))
      .map(revisionLabel);
    if (!revisionIds.length) {
      setMessage({
        kind: "info",
        text: t("Select at least one revision to publish."),
      });
      return;
    }
    setBusy(true);
    setMessage(null);
    const mine = generation.current;
    try {
      const release = await createLocalRelease(api, namespaceId, {
        revisionIds,
        clientToken: newClientToken(),
      });
      if (mine !== generation.current) return;
      setLastRelease(release);
      // Publishing does NOT change the active version.
      setMessage({
        kind: "success",
        text: t("Published release {releaseId}. Active version unchanged.", {
          releaseId: release.releaseId,
        }),
      });
      await refresh(false);
    } catch (e) {
      if (mine !== generation.current) return;
      setMessage({
        kind: "error",
        text:
          e instanceof Error
            ? e.message
            : t("Upload failed. Please try again."),
      });
    } finally {
      if (mine === generation.current) setBusy(false);
    }
  }, [api, revisions, selected, namespaceId, refresh, t]);

  const deploy = useCallback(async () => {
    if (!lastRelease) {
      setMessage({
        kind: "info",
        text: t("Publish a release before deploying."),
      });
      return;
    }
    setBusy(true);
    setMessage(null);
    const mine = generation.current;
    try {
      const accepted = await createLocalDeployment(api, namespaceId, {
        releaseId: lastRelease.releaseId,
        expectedSeq: updateSeq,
        clientToken: newClientToken(),
      });
      const final = await getLocalDeployment(
        api,
        namespaceId,
        accepted.deploymentId,
      );
      if (mine !== generation.current) return;
      if (final.status === "failed") {
        // Keep the previously active release on screen.
        setMessage({
          kind: "error",
          text:
            final.error ??
            t("Deployment failed. The active version is unchanged."),
        });
      } else {
        setMessage({
          kind: "success",
          text: t("Deployed release {releaseId}.", {
            releaseId: final.releaseId,
          }),
        });
        await refresh(false);
      }
    } catch (e) {
      if (mine !== generation.current) return;
      setMessage({
        kind: "error",
        text:
          e instanceof Error
            ? e.message
            : t("Deployment failed. The active version is unchanged."),
      });
    } finally {
      if (mine === generation.current) setBusy(false);
    }
  }, [api, lastRelease, namespaceId, updateSeq, refresh, t]);

  return (
    <Container
      header={
        <Header
          variant="h2"
          actions={
            <Button
              iconName="refresh"
              disabled={busy}
              onClick={() => void refresh()}
            >
              {t("Refresh")}
            </Button>
          }
          description={t("Active release: {id} · sequence {seq}", {
            id: activeReleaseId ?? "—",
            seq: updateSeq,
          })}
        >
          {t("Versions")}
        </Header>
      }
    >
      <SpaceBetween size="m">
        <Button
          disabled={busy || revisions.length === 0}
          onClick={() => void importRevision()}
        >
          {t("Import new revision")}
        </Button>
        {revisions.length === 0 ? (
          <Box color="text-body-secondary" data-testid="no-revisions">
            {t(
              "No revisions yet. Import one from a registration or upload a new revision.",
            )}
          </Box>
        ) : (
          revisions.map((r) => (
            <Checkbox
              key={revisionLabel(r)}
              checked={selected.has(revisionLabel(r))}
              onChange={() => toggle(revisionLabel(r))}
            >
              {revisionLabel(r)}
            </Checkbox>
          ))
        )}
        <SpaceBetween direction="horizontal" size="xs">
          <Button
            variant="primary"
            disabled={busy}
            onClick={() => void publish()}
          >
            {t("Publish selected revisions")}
          </Button>
          <Button disabled={busy || !lastRelease} onClick={() => void deploy()}>
            {t("Deploy")}
          </Button>
        </SpaceBetween>
        {message && (
          <StatusIndicator type={message.kind} data-testid="versions-message">
            {message.text}
          </StatusIndicator>
        )}
      </SpaceBetween>
    </Container>
  );
};
