// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * VS-ONTOLOGY-01 task 5.3: local ontology catalog, overview and class detail.
 *
 * Browsing needs no deployment — the snapshot is read from the registered
 * reference, never the online graph. Selecting a registration is what
 * disambiguates a class IRI declared by two ontologies in the same namespace;
 * switching namespace or account clears the previous selection so a page
 * token or registration id from another context is never reused.
 */
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table, { type TableProps } from "@cloudscape-design/components/table";
import { useApiClient } from "@components/ApiClientProvider";
import { useAppI18n } from "../../i18n/LocaleProvider";
import {
  getLocalClass,
  getLocalOverview,
  listLocalOntologies,
  type LocalClassVertex,
  type LocalOntologyRecord,
  type LocalOverview,
} from "../../services/local-ontology";

export interface LocalOntologyCatalogProps {
  namespaceId: string;
  accountId?: string;
  /** Pre-select a registration after an import completes. */
  focusOntologyId?: string;
}

export const LocalOntologyCatalog: React.FC<LocalOntologyCatalogProps> = ({
  namespaceId,
  accountId = "",
  focusOntologyId,
}) => {
  const { t } = useAppI18n();
  const api = useApiClient();
  const [items, setItems] = useState<LocalOntologyRecord[]>([]);
  const [selected, setSelected] = useState<LocalOntologyRecord | null>(null);
  const [overview, setOverview] = useState<LocalOverview | null>(null);
  const [classVertex, setClassVertex] = useState<LocalClassVertex | null>(null);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);

  const reload = useCallback(async () => {
    const mine = generation.current;
    setError(null);
    try {
      const page = await listLocalOntologies(api, namespaceId);
      if (mine !== generation.current) return;
      setItems(page.ontologies);
      // A focus from a just-finished import wins; otherwise keep a valid
      // selection from the current context only.
      const wanted = focusOntologyId
        ? page.ontologies.find((o) => o.ontologyId === focusOntologyId)
        : selected &&
            page.ontologies.some((o) => o.ontologyId === selected.ontologyId)
          ? selected
          : (page.ontologies[0] ?? null);
      setSelected(wanted ?? null);
      setOverview(null);
      setClassVertex(null);
    } catch (e) {
      if (mine !== generation.current) return;
      setItems([]);
      setError(e instanceof Error ? e.message : t("Failed to load ontologies"));
    }
  }, [api, namespaceId, focusOntologyId, selected, t]);

  // Context switch: invalidate every in-flight read and clear old content.
  useEffect(() => {
    generation.current += 1;
    setItems([]);
    setSelected(null);
    setOverview(null);
    setClassVertex(null);
    setError(null);
    return () => {
      generation.current += 1;
    };
  }, [namespaceId, accountId]);

  useEffect(() => {
    void reload();
    // Only rerun when the context or an explicit request changes; `reload`
    // captures `selected` but must not create a refetch loop on selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, namespaceId, accountId, focusOntologyId]);

  const openOverview = useCallback(
    async (record: LocalOntologyRecord) => {
      const mine = generation.current;
      setSelected(record);
      setClassVertex(null);
      setError(null);
      try {
        const result = await getLocalOverview(
          api,
          namespaceId,
          record.ontologyId,
        );
        if (mine !== generation.current) return;
        setOverview(result);
      } catch (e) {
        if (mine !== generation.current) return;
        setError(
          e instanceof Error ? e.message : t("Failed to load ontologies"),
        );
      }
    },
    [api, namespaceId, t],
  );

  const openClass = useCallback(
    async (uri: string) => {
      if (!selected) return;
      const mine = generation.current;
      setError(null);
      try {
        // The selected registration disambiguates a shared IRI.
        const result = await getLocalClass(
          api,
          namespaceId,
          uri,
          selected.registrationId,
        );
        if (mine !== generation.current) return;
        setClassVertex(result);
      } catch (e) {
        if (mine !== generation.current) return;
        setError(
          e instanceof Error ? e.message : t("Failed to load ontologies"),
        );
      }
    },
    [api, namespaceId, selected, t],
  );

  const columns: TableProps.ColumnDefinition<LocalOntologyRecord>[] = useMemo(
    () => [
      {
        id: "title",
        header: t("Ontology"),
        isRowHeader: true,
        cell: (o) => (
          <Link
            href="#"
            onFollow={(e) => {
              e.preventDefault();
              void openOverview(o);
            }}
          >
            {o.title || o.ontologyId}
          </Link>
        ),
      },
      { id: "classes", header: t("Classes"), cell: (o) => o.classCount ?? 0 },
      {
        id: "properties",
        header: t("Properties"),
        cell: (o) => o.propertyCount ?? 0,
      },
    ],
    [t, openOverview],
  );

  return (
    <SpaceBetween size="l">
      <Container
        header={
          <Header
            variant="h2"
            counter={`(${items.length})`}
            actions={
              <Button iconName="refresh" onClick={() => void reload()}>
                {t("Refresh")}
              </Button>
            }
          >
            {t("Ontologies")}
          </Header>
        }
      >
        {error ? (
          <StatusIndicator type="error" data-testid="catalog-error">
            {error}
          </StatusIndicator>
        ) : (
          <Table
            variant="container"
            items={items}
            trackBy="ontologyId"
            columnDefinitions={columns}
            selectionType="single"
            selectedItems={selected ? [selected] : []}
            onSelectionChange={({ detail }) => {
              const record = detail.selectedItems[0] ?? null;
              if (record) void openOverview(record);
            }}
            empty={
              <Box textAlign="center" color="text-body-secondary">
                {t("No ontologies in this namespace yet.")}
              </Box>
            }
          />
        )}
      </Container>

      {overview && (
        <Container header={<Header variant="h2">{t("Overview")}</Header>}>
          <SpaceBetween size="m">
            <Box data-testid="overview-total">
              {t("Classes: {count}", { count: overview.totalClasses })} ·{" "}
              {t("Object properties: {count}", {
                count: overview.totalObjectProperties,
              })}{" "}
              ·{" "}
              {t("Data properties: {count}", {
                count: overview.totalDatatypeProperties,
              })}
            </Box>
            <Box>
              {overview.classes.map((c) => (
                <Box key={c.uri} padding="xxs">
                  <Link
                    href="#"
                    onFollow={(e) => {
                      e.preventDefault();
                      void openClass(c.uri);
                    }}
                  >
                    {c.label || c.uri}
                  </Link>
                </Box>
              ))}
            </Box>
            {(overview.datatypeProperties.length > 0 ||
              overview.objectProperties.length > 0) && (
              <Box data-testid="overview-properties">
                <Box variant="awsui-key-label">{t("Properties")}</Box>
                {overview.datatypeProperties.map((p) => (
                  <Box
                    key={p.uri}
                    padding="xxs"
                    data-testid="datatype-property"
                  >
                    {p.label || p.uri} : {p.range}
                  </Box>
                ))}
                {overview.objectProperties.map((p) => (
                  <Box key={p.uri} padding="xxs" data-testid="object-property">
                    {p.label || p.uri} → {p.range}
                  </Box>
                ))}
              </Box>
            )}
          </SpaceBetween>
        </Container>
      )}

      {classVertex && (
        <Container header={<Header variant="h2">{t("Class details")}</Header>}>
          <Box data-testid="class-detail">
            <SpaceBetween size="xs">
              <Box variant="awsui-key-label">{t("Class")}</Box>
              <Box>{classVertex.labels[0] || classVertex.uri}</Box>
              {classVertex.edges.map((edge) => (
                <Box
                  key={`${edge.predicate}-${edge.target}`}
                  data-testid="class-edge"
                >
                  {edge.predicate} → {edge.target}
                </Box>
              ))}
              {classVertex.isMapped && (
                <StatusIndicator type="warning">
                  {t("This class is mapped.")}
                </StatusIndicator>
              )}
            </SpaceBetween>
          </Box>
        </Container>
      )}
    </SpaceBetween>
  );
};
