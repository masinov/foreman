import React, { useEffect } from "react";

import { Logo } from "../ui/Logo";

/**
 * The frame of a page for someone who is not signed in: the bar with the
 * wordmark and one short column. It loads nothing, so it can be drawn before
 * the server knows who is asking.
 */
export function SignedOutFrame({ title, children }) {
  useEffect(() => {
    document.title = `${title} · Foreman`;
  }, [title]);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="topbar__inner">
          <span className="topbar__home">
            <Logo />
          </span>
        </div>
      </header>
      <main className="page" id="main">
        <div className="sign-in">
          <h1 className="page-title">{title}</h1>
          {children}
        </div>
      </main>
    </div>
  );
}
