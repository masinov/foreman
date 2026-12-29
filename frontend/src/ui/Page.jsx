import React, { forwardRef } from "react";

/**
 * A page's blocks, one under the other: its PageHead, its Tabs, its Sections
 * or its WithDetails, and the notices between them, as far from each other as from
 * the frame. A tab's content is one too, inside the page's. Any other property goes to the element.
 */
export const Page = forwardRef(function Page({ className = "", children, ...rest }, ref) {
  return (
    <div className={["page-stack", className].filter(Boolean).join(" ")} ref={ref} {...rest}>
      {children}
    </div>
  );
});
