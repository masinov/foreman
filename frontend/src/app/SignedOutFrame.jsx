import React, { useEffect } from "react";

import { CentredCard } from "../ui/CentredCard";
import { Logo } from "../ui/Logo";

/**
 * The frame of a page for someone who is not signed in: the wordmark above
 * one card, in the middle of the page, and a line under it (`foot`). There
 * is no bar, because nothing in it would lead anywhere. It loads nothing, so
 * it can be drawn before the server knows who is asking.
 */
export function SignedOutFrame({ title, hideTitle = false, foot = null, children }) {
  useEffect(() => {
    document.title = `${title} · Foreman`;
  }, [title]);

  return (
    <main className="signed-out" id="main">
      <CentredCard
        form
        title={title}
        hideTitle={hideTitle}
        foot={foot}
        above={
          <div className="signed-out__brand">
            <Logo />
          </div>
        }
      >
        {children}
      </CentredCard>
    </main>
  );
}
