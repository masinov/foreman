import React, { forwardRef } from "react";

/**
 * A page's blocks, one under the other: its TitleBlock, its Tabs, its Sections
 * or its WithDetails, and the notices between them. It adds no distance of its
 * own (each block has its own) and is as tall as the window, so that a line
 * that falls to the end of the page does. A tab's content is one too, inside
 * the page's. Any other property goes to the element.
 */
export const Page = forwardRef(function Page({ className = "", children, ...rest }, ref) {
  return (
    <div className={["page-stack", className].filter(Boolean).join(" ")} ref={ref} {...rest}>
      {children}
    </div>
  );
});
