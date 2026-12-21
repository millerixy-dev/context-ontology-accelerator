// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useBreadcrumbTrail } from "@api-hooks/use-breadcrumb-trail";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Textarea from "@cloudscape-design/components/textarea";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Modal from "@cloudscape-design/components/modal";
import RadioGroup from "@cloudscape-design/components/radio-group";
import { useCreateNamespace } from "@api-hooks";
import { useUser } from "@auth";
import {
  RuntimeConfigContext,
  localNamespaceManagementEnabled,
} from "../components/RuntimeContext";
import { useContext } from "react";
import {
  extractErrorMessage,
  isNamespaceLanguage,
  localizeNamespaceLanguage,
  NAMESPACE_LANGUAGE_OPTIONS,
} from "@utils";
import type { NamespaceLanguage } from "@utils";
import { AccessDeniedError } from "@coa/control-plane-client";
import { useAppI18n } from "../i18n/LocaleProvider";

/** Convert a display name to a machine-friendly identifier. */
const toMachineName = (value: string): string =>
  value
    .trim()
    .toLowerCase()
    .replace(/\s+/g, "-")
    .replace(/[^a-z0-9-]/g, "")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");

/** One idempotency token per logical creation: printable ASCII, contract-valid. */
const newClientToken = (): string => crypto.randomUUID();

/** The confirmed field snapshot a client token is bound to. */
interface ConfirmedFields {
  name: string;
  displayName: string;
  description: string;
  owner: string;
  language: NamespaceLanguage;
}

export const CreateNamespace: React.FC = () => {
  const navigate = useNavigate();
  const { user } = useUser();
  const { t } = useAppI18n();
  // Management extension: the local console may enter a machine name and the
  // owner email separately; the native AWS form keeps its original behavior.
  const localManagement = localNamespaceManagementEnabled(
    useContext(RuntimeConfigContext),
  );
  useBreadcrumbTrail([
    { text: t("Administration") },
    { text: t("Namespaces"), href: "/namespaces" },
    { text: t("Create") },
  ]);
  const [displayName, setDisplayName] = useState("");
  const [machineName, setMachineName] = useState("");
  const [machineNameEdited, setMachineNameEdited] = useState(false);
  const [ownerEmail, setOwnerEmail] = useState("");
  const [description, setDescription] = useState("");
  const [language, setLanguage] = useState<NamespaceLanguage>("en");
  const [nameError, setNameError] = useState("");
  const [ownerError, setOwnerError] = useState("");
  const [showConfirm, setShowConfirm] = useState(false);
  // One client token per logical creation. A retry of the same confirmed
  // fields reuses the token; editing any field and re-confirming generates a
  // new one, so the server can distinguish a retry from a new request. The
  // token never reaches the user and dies with the page (an account switch
  // unmounts the form and the auth layer clears the session caches).
  const clientTokenRef = useRef<string | null>(null);
  const confirmedRef = useRef<ConfirmedFields | null>(null);

  const { mutate, isPending, error } = useCreateNamespace({
    onSuccess: () => navigate("/namespaces"),
    // Close the confirmation so the form-level error alert is visible. The
    // confirmed snapshot and token stay: an identical resubmit is a retry.
    onError: () => setShowConfirm(false),
  });

  const effectiveOwner = localManagement
    ? ownerEmail.trim().toLowerCase()
    : (user?.email ?? "");

  const validate = (): boolean => {
    if (!displayName.trim()) {
      setNameError(t("Namespace name is required."));
      return false;
    }
    if (!machineName || !/^[a-z][a-z0-9-]*$/.test(machineName)) {
      setNameError(
        t(
          "Name must start with a lowercase letter and contain only lowercase letters, numbers, and hyphens.",
        ),
      );
      return false;
    }
    setNameError("");
    if (localManagement) {
      if (
        !effectiveOwner ||
        !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(effectiveOwner)
      ) {
        setOwnerError(t("Owner email is required."));
        return false;
      }
      setOwnerError("");
    }
    return true;
  };

  // The language is immutable once the namespace exists, so creation always
  // goes through a confirmation step that restates the choice.
  const handleSubmit = () => {
    if (!validate()) return;
    setShowConfirm(true);
  };

  const handleConfirm = () => {
    const confirmed: ConfirmedFields = {
      name: machineName,
      displayName: displayName.trim(),
      description: description,
      owner: effectiveOwner,
      language,
    };
    const previous = confirmedRef.current;
    const fieldsUnchanged =
      previous !== null &&
      previous.name === confirmed.name &&
      previous.displayName === confirmed.displayName &&
      previous.description === confirmed.description &&
      previous.owner === confirmed.owner &&
      previous.language === confirmed.language;
    if (!fieldsUnchanged || clientTokenRef.current === null) {
      clientTokenRef.current = newClientToken();
      confirmedRef.current = confirmed;
    }
    // The native AWS branch keeps its original payload; the local management
    // form carries the per-creation idempotency token for safe retries.
    mutate({
      name: confirmed.name,
      displayName: confirmed.displayName || undefined,
      owner: confirmed.owner,
      description: confirmed.description || undefined,
      language: confirmed.language,
      ...(localManagement ? { clientToken: clientTokenRef.current } : {}),
    });
  };

  return (
    <Form
      actions={
        <SpaceBetween direction="horizontal" size="xs">
          <Button variant="link" onClick={() => navigate("/namespaces")}>
            {t("Cancel")}
          </Button>
          <Button variant="primary" loading={isPending} onClick={handleSubmit}>
            {t("Create namespace")}
          </Button>
        </SpaceBetween>
      }
      header={
        <Header
          variant="h1"
          description={t(
            "Create a new namespace to partition your semantic graph into an isolated scope.",
          )}
        >
          {t("Create namespace")}
        </Header>
      }
      errorText={
        error
          ? extractErrorMessage(error, t("An unexpected error occurred."))
          : undefined
      }
    >
      {error && (
        <Alert
          type="error"
          header={
            error instanceof AccessDeniedError
              ? t("Unauthorized")
              : t("Error creating namespace")
          }
        >
          {extractErrorMessage(error, t("An unexpected error occurred."))}
        </Alert>
      )}
      <Container
        header={<Header variant="h2">{t("Namespace details")}</Header>}
      >
        <SpaceBetween size="l">
          <FormField
            label={t("Namespace name")}
            description={
              localManagement
                ? undefined
                : t("Machine-friendly identifier: {name}", {
                    name: machineName || "—",
                  })
            }
            errorText={nameError}
          >
            <Input
              value={displayName}
              onChange={({ detail }) => {
                setDisplayName(detail.value);
                if (!machineNameEdited) {
                  setMachineName(toMachineName(detail.value));
                }
                if (nameError) setNameError("");
              }}
              placeholder={t("e.g., Insurance Prod")}
            />
          </FormField>
          {localManagement && (
            <FormField
              label={t("Machine name")}
              description={t("Machine-friendly identifier: {name}", {
                name: machineName || "—",
              })}
              constraintText={t(
                "Lowercase letters, numbers, and hyphens; 3-64 characters; starts and ends with a letter or number.",
              )}
              errorText={nameError}
            >
              <Input
                value={machineName}
                onChange={({ detail }) => {
                  setMachineNameEdited(true);
                  setMachineName(toMachineName(detail.value));
                  if (nameError) setNameError("");
                }}
                placeholder={
                  toMachineName(displayName) || "e.g., insurance-prod"
                }
              />
            </FormField>
          )}
          {localManagement && (
            <FormField
              label={t("Owner email")}
              description={t(
                "The owner receives the namespace-owner role for this namespace.",
              )}
              constraintText={t(
                "Must match exactly one verified local account; creation does not register new accounts.",
              )}
              errorText={ownerError}
            >
              <Input
                value={ownerEmail}
                onChange={({ detail }) => {
                  setOwnerEmail(detail.value);
                  if (ownerError) setOwnerError("");
                }}
                placeholder={user?.email ?? "owner@example.com"}
              />
            </FormField>
          )}
          <FormField
            label={<>{t("Description - optional")}</>}
            description={t("A brief description of the namespace purpose.")}
          >
            <Textarea
              value={description}
              onChange={({ detail }) => setDescription(detail.value)}
              placeholder={t(
                "e.g., Production namespace for insurance domain data",
              )}
            />
          </FormField>
          <FormField
            label={t("Language")}
            description={t(
              "Text COA generates (descriptions, synonyms, and labels for document sources) uses this language. Source text and table and column names are kept as-is.",
            )}
            constraintText={t(
              "The language cannot be changed after the namespace is created, and it must match the language of the sources you connect. To use a different language, create a new namespace.",
            )}
          >
            <RadioGroup
              value={language}
              onChange={({ detail }) => {
                if (isNamespaceLanguage(detail.value)) {
                  setLanguage(detail.value);
                }
              }}
              items={NAMESPACE_LANGUAGE_OPTIONS.map((option) => ({
                value: option.value,
                label: t(option.label),
              }))}
            />
          </FormField>
        </SpaceBetween>
      </Container>
      {showConfirm && (
        <Modal
          visible={showConfirm}
          onDismiss={() => {
            // Keep the confirmation open while the create request is in flight.
            if (!isPending) setShowConfirm(false);
          }}
          header={t("Confirm namespace language")}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button
                  variant="link"
                  disabled={isPending}
                  onClick={() => setShowConfirm(false)}
                >
                  {t("Back")}
                </Button>
                <Button
                  variant="primary"
                  loading={isPending}
                  onClick={handleConfirm}
                >
                  {t("Confirm and create")}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          <SpaceBetween size="m">
            <KeyValuePairs
              columns={2}
              items={[
                { label: t("Namespace name"), value: machineName },
                ...(localManagement
                  ? [{ label: t("Owner"), value: effectiveOwner }]
                  : []),
                {
                  label: t("Language"),
                  value: localizeNamespaceLanguage(language, t),
                },
              ]}
            />
            <Alert type="warning" header={t("The language cannot be changed")}>
              <b>{localizeNamespaceLanguage(language, t)}</b>:{" "}
              {t(
                "This namespace will be created in this language. The language cannot be changed later, and it must match the language of the sources you connect. To use a different language, you must create a new namespace.",
              )}
            </Alert>
          </SpaceBetween>
        </Modal>
      )}
    </Form>
  );
};
