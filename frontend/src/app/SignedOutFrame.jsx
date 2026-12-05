import React, { useEffect } from "react";

import { Logo } from "../ui/Logo";

/**
 * The frame of a page for someone who is not signed in: the wordmark above
 * one panel, in the middle of the page, and a line under it (`foot`). There
 * is no bar, because nothing in it would lead anywhere. It loads nothing, so
 * it can be drawn before the server knows who is asking.
 */
export function SignedOutFrame({ title, foot = null, children }) {
  useEffect(() => {
    document.title = `${title} · Foreman`;
  }, [title]);

  return (
    <div className="signed-out">
      <main className="signed-out__main" id="main">
        <div className="signed-out__brand">
          <Logo />
        </div>
        <div className="sign-in">
          <h1 className="page-title">{title}</h1>
          {children}
        </div>
        {foot ? <p className="signed-out__foot">{foot}</p> : null}
      </main>
    </div>
  );
}
