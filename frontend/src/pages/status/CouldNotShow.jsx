import React from "react";

import { Button } from "../../ui/Button";
import { NothingHere } from "./NothingHere";

/** A page whose thing could not be read: what went wrong, to try again, and the way out. */
export function CouldNotShow({ what, error, onRetry }) {
  return (
    <NothingHere
      title={`${what} could not be shown`}
      first={
        <Button variant="primary" onClick={onRetry}>
          Try again
        </Button>
      }
    >
      {error}
    </NothingHere>
  );
}
