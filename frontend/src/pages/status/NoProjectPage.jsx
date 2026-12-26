import React from "react";

import { NothingHere } from "./NothingHere";

/** A project's address that names no project the person can see. */
export function NoProjectPage({ projectId }) {
  return (
    <NothingHere title={`There is no project ${projectId}`}>It may have been removed, or the address is wrong.</NothingHere>
  );
}
