import React from "react";

import { getSession, signOut } from "../api/access";
import { useApiClient } from "../api/ApiProvider";
import { useResource } from "../api/useResource";
import { Icon } from "../ui/Icon";
import { Menu } from "../ui/Menu";
import { paths } from "./paths";
import { useRoute } from "./router";

/**
 * Who is signed in, at the right end of the top bar on every page. The name
 * is the person the server reports for this session; the menu goes to
 * workspace settings and signs out.
 *
 * Signing out ends the session on the server, then loads the page again,
 * which shows the sign-in page. If the session cannot be read the menu is
 * still there, under "You": both of its jobs work without the name.
 */
export function UserMenu() {
  const client = useApiClient();
  const { route } = useRoute();
  const { data: session, error } = useResource(["session"], getSession);

  if (!session && !error) return null;
  const name = session?.name || "You";

  async function leave() {
    try {
      await signOut(client);
    } catch {
      // Loading the page again shows what the server holds: the sign-in page
      // if the session is gone, the dashboard if it could not be ended.
    }
    window.location.reload();
  }

  return (
    <Menu
      label="You"
      className="user-menu"
      triggerClassName="user-menu__trigger"
      triggerLabel={session ? `You: ${session.name}. Workspace settings, sign out` : "You: Workspace settings, sign out"}
      trigger={
        <>
          <Icon name="user" />
          <span className="user-menu__name topbar__word">{name}</span>
        </>
      }
      items={[
        {
          key: "settings",
          label: "Workspace settings",
          href: paths.workspaceSettings(),
          current: route.name === "workspace-settings",
        },
        { key: "sign-out", label: "Sign out", onSelect: leave },
      ]}
    />
  );
}
