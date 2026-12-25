// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.1: the local ontology entry on a Namespace detail page.
 *
 * A single workbench groups the local upload, catalog and version flows behind
 * one tab. It is rendered only when the local ontology feature flag is on; the
 * AWS branch never mounts it. All child calls go through ApiClient (access
 * token to the same-origin /local-api proxy) — no induction service and no
 * cloud ontology engine are reachable from here.
 */
import React, { useContext, useState } from "react";
import Tabs from "@cloudscape-design/components/tabs";
import { useAppI18n } from "../../i18n/LocaleProvider";
import {
  RuntimeConfigContext,
  localOntologyPrefixEnabled,
} from "../RuntimeContext";
import { LocalOntologyImport } from "./LocalOntologyImport";
import { LocalOntologyCatalog } from "./LocalOntologyCatalog";
import { LocalOntologyVersions } from "./LocalOntologyVersions";
import { NamespacePrefixCard } from "./NamespacePrefixCard";

export interface LocalOntologyWorkbenchProps {
  namespaceId: string;
  accountId?: string;
}

export const LocalOntologyWorkbench: React.FC<LocalOntologyWorkbenchProps> = ({
  namespaceId,
  accountId = "",
}) => {
  const { t } = useAppI18n();
  const [focusOntologyId, setFocusOntologyId] = useState<string | undefined>();
  // The induce-prefix settings card (vs-console-induce-prefix-reuse) joins
  // only when its runtime flag is on; the default tabs stay untouched.
  const prefixTab = localOntologyPrefixEnabled(useContext(RuntimeConfigContext))
    ? [
        {
          id: "prefix",
          label: t("Ontology prefix"),
          content: <NamespacePrefixCard namespaceId={namespaceId} />,
        },
      ]
    : [];

  return (
    <Tabs
      tabs={[
        {
          id: "catalog",
          label: t("Catalog"),
          content: (
            <LocalOntologyCatalog
              namespaceId={namespaceId}
              accountId={accountId}
              focusOntologyId={focusOntologyId}
            />
          ),
        },
        {
          id: "import",
          label: t("Upload ontology"),
          content: (
            <LocalOntologyImport
              namespaceId={namespaceId}
              accountId={accountId}
              onImported={(job) => {
                if (job.status === "completed")
                  setFocusOntologyId(job.ontologyId);
              }}
            />
          ),
        },
        {
          id: "versions",
          label: t("Versions"),
          content: (
            <LocalOntologyVersions
              namespaceId={namespaceId}
              accountId={accountId}
            />
          ),
        },
        ...prefixTab,
      ]}
    />
  );
};
