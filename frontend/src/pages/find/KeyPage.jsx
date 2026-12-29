import React, { useEffect } from "react";

import { Page } from "../../ui/Page";
import { Group } from "../../ui/Group";
import { Section } from "../../ui/Section";
import { PageHead } from "../../ui/PageHead";
import { createFinder } from "../../api/find";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { FoundList, placeOfFound } from "../../app/found";
import { useNavigate } from "../../app/router";
import { CouldNotShow } from "../status/CouldNotShow";
import { NotFoundPage } from "../status/NotFoundPage";

/**
 * /dashboard/{key}: a key alone leads to its thing's page, whose own address
 * takes this one's place (navigation question 24). A key that no project the
 * person sees has is an address with nothing at it, whether or not another
 * project has it. A key that several of their projects have lists each.
 * `placeOf` says where on its page a found thing opens, when not at its start.
 */
export function KeyPage({ params, placeOf = placeOfFound }) {
  const navigate = useNavigate();
  const workspace = useResource(["workspace"], getWorkspace);
  const projects = workspace.data?.projects ?? null;
  const found = useResource(
    ["found-by-key", params.key, projects?.map((project) => project.id)],
    (client, options) => createFinder(client, projects).byKey(params.key, options),
    { enabled: Boolean(projects) },
  );
  const items = found.data;
  const place = items?.length === 1 ? placeOf(items[0]) : null;
  useEffect(() => {
    if (place) navigate(place, { replace: true });
  }, [place, navigate]);

  const error = found.error ?? (projects ? null : workspace.error);
  const slow = useDelayedFlag(!items && !error);
  if (error) {
    const retry = found.error ? found.reload : workspace.reload;
    return <CouldNotShow what={params.key.toUpperCase()} error={error} onRetry={retry} />;
  }
  if (!items || place) return slow ? <p className="notice">Looking for {params.key}…</p> : null;
  if (!items.length) return <NotFoundPage />;
  const names = Object.fromEntries(projects.map((project) => [project.id, project.name]));
  return (
    <Page>
      <PageHead title={`${params.key.toUpperCase()} is in several projects`} />
      <Section label={`What has the key ${params.key.toUpperCase()}`}>
        {items.map((item) => (
          <Group key={item.id} id={`found-in-${item.projectId}`} title={names[item.projectId]}>
            <FoundList items={[item]} placeOf={placeOf} labelledBy={`found-in-${item.projectId}`} />
          </Group>
        ))}
      </Section>
    </Page>
  );
}
