// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.2: the local ontology upload + job-tracking card.
 *
 * The flow is deliberately staged so a browser can never report an import as
 * complete merely because the submission was accepted:
 *   1. issue the upload URL (server-bound intent, returns s3Key + ontologyId),
 *   2. conditional PUT straight to the object store (no COA credential),
 *   3. only after a successful PUT, submit the ingest — a 202 returns a jobId,
 *   4. poll the status by jobId until a persisted terminal state.
 *
 * A lost response is recoverable: the jobId is mirrored to sessionStorage so a
 * refresh re-attaches to the same job. Switching namespace or account bumps a
 * generation counter; in-flight polls from the old context are discarded, so
 * no late content is ever rendered into the new context and no duplicate timer
 * survives.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import FileUpload from "@cloudscape-design/components/file-upload";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useApiClient } from "@components/ApiClientProvider";
import { useAppI18n } from "../../i18n/LocaleProvider";
import {
  getLocalIngestStatus,
  isTerminal,
  issueLocalUpload,
  newClientToken,
  putLocalObject,
  submitLocalIngest,
  type LocalIngestJob,
} from "../../services/local-ontology";

export interface LocalOntologyImportProps {
  namespaceId: string;
  /** Changes when the signed-in account changes; resets the visible job. */
  accountId?: string;
  /** Polling interval in ms; injectable so tests do not wait in real time. */
  pollIntervalMs?: number;
  onImported?: (job: LocalIngestJob) => void;
}

const POLL_MS = 1_200;

function jobStorageKey(namespace: string, account: string): string {
  return `vs-onto01:job:${account}:${namespace}`;
}

function readStoredJob(
  namespace: string,
  account: string,
): LocalIngestJob | null {
  try {
    const raw = sessionStorage.getItem(jobStorageKey(namespace, account));
    return raw ? (JSON.parse(raw) as LocalIngestJob) : null;
  } catch {
    return null;
  }
}

function storeJob(
  namespace: string,
  account: string,
  job: LocalIngestJob | null,
): void {
  try {
    const key = jobStorageKey(namespace, account);
    if (job) sessionStorage.setItem(key, JSON.stringify(job));
    else sessionStorage.removeItem(key);
  } catch {
    // storage is best-effort; polling still works within the session
  }
}

export const LocalOntologyImport: React.FC<LocalOntologyImportProps> = ({
  namespaceId,
  accountId = "",
  pollIntervalMs = POLL_MS,
  onImported,
}) => {
  const { t } = useAppI18n();
  const api = useApiClient();
  const [ontologyId, setOntologyId] = useState("");
  const [title, setTitle] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [job, setJob] = useState<LocalIngestJob | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A generation token invalidates in-flight polls after a context switch.
  const generation = useRef(0);

  // Re-attach to a job recorded in this session after a refresh.
  useEffect(() => {
    generation.current += 1;
    const restored = readStoredJob(namespaceId, accountId);
    setJob(restored);
    setError(null);
    return () => {
      generation.current += 1;
    };
  }, [namespaceId, accountId]);

  const applyJob = useCallback(
    (next: LocalIngestJob) => {
      setJob(next);
      storeJob(namespaceId, accountId, next);
      if (isTerminal(next)) onImported?.(next);
    },
    [namespaceId, accountId, onImported],
  );

  // Poll only while a job exists and is not terminal. The effect's cleanup
  // clears the timer on every change, unmount or context switch, and the
  // generation guard drops a response that arrives after such a switch.
  useEffect(() => {
    if (!job || isTerminal(job)) return;
    const mine = generation.current;
    const timer = window.setTimeout(async () => {
      try {
        const next = await getLocalIngestStatus(
          api,
          namespaceId,
          job.ontologyId,
          job.jobId,
        );
        if (mine !== generation.current) return;
        applyJob(next);
      } catch (e) {
        if (mine !== generation.current) return;
        // 404 (unknown/foreign job) or 503 (store unreadable) is a diagnostic,
        // not a failed import. Keep the job and let the user retry/refresh.
        setError(
          e instanceof Error
            ? e.message
            : t("Status update failed: {message}", { message: "" }),
        );
      }
    }, pollIntervalMs);
    return () => window.clearTimeout(timer);
  }, [api, job, namespaceId, accountId, pollIntervalMs, applyJob, t]);

  const submit = useCallback(async () => {
    const file = files[0];
    if (!file || !ontologyId.trim()) return;
    setSubmitting(true);
    setError(null);
    const mine = generation.current;
    try {
      const contentType = file.type || "text/turtle";
      const issued = await issueLocalUpload(api, namespaceId, {
        filename: file.name,
        contentType,
        ontologyId: ontologyId.trim(),
        title: title.trim(),
      });
      // PUT failure aborts before submit — no task is created for a bad upload.
      await putLocalObject(issued.uploadUrl, file, contentType);
      if (mine !== generation.current) return;
      const accepted = await submitLocalIngest(
        api,
        namespaceId,
        issued.ontologyId,
        {
          s3Key: issued.s3Key,
          format: issued.format,
          title: title.trim(),
          clientToken: newClientToken(),
        },
      );
      if (mine !== generation.current) return;
      // A 202 is pending; never render it as a completed registration.
      applyJob(accepted);
    } catch (e) {
      if (mine !== generation.current) return;
      setError(
        e instanceof Error ? e.message : t("Upload failed. Please try again."),
      );
    } finally {
      if (mine === generation.current) setSubmitting(false);
    }
  }, [api, files, namespaceId, ontologyId, title, applyJob, t]);

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={t(
            "Upload a Turtle file to register a reference ontology.",
          )}
        >
          {t("Upload ontology")}
        </Header>
      }
    >
      <SpaceBetween size="m">
        <FormField label={t("Ontology ID")}>
          <Input
            value={ontologyId}
            onChange={(e) => setOntologyId(e.detail.value)}
            placeholder="urn:company:order"
          />
        </FormField>
        <FormField label={t("Title")}>
          <Input value={title} onChange={(e) => setTitle(e.detail.value)} />
        </FormField>
        <FormField label={t("Turtle file")}>
          <FileUpload
            onChange={({ detail }) => setFiles(detail.value)}
            value={files}
            i18nStrings={{
              uploadButtonText: () => t("Choose file"),
              dropzoneText: () => t("Drop files here"),
              removeFileAriaLabel: () => t("Remove file"),
              errorIconAriaLabel: t("Error"),
            }}
            accept="text/turtle,.ttl"
          />
        </FormField>
        <Box>
          <Button
            variant="primary"
            loading={submitting}
            disabled={!files.length || !ontologyId.trim()}
            onClick={submit}
          >
            {t("Upload and import")}
          </Button>
        </Box>
        {error && (
          <StatusIndicator type="error" data-testid="import-error">
            {error}
          </StatusIndicator>
        )}
        {job && (
          <Box data-testid="import-job">
            <SpaceBetween size="xs">
              <StatusIndicator
                type={
                  job.status === "failed"
                    ? "error"
                    : job.status === "completed"
                      ? "success"
                      : "in-progress"
                }
              >
                {t("Job {jobId}: {status}", {
                  jobId: job.jobId,
                  status: job.status,
                })}
              </StatusIndicator>
              {job.error && <Box color="text-body-secondary">{job.error}</Box>}
            </SpaceBetween>
          </Box>
        )}
      </SpaceBetween>
    </Container>
  );
};
