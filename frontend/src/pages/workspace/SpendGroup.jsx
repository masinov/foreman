import React from "react";

import { getSpendSince } from "../../api/machines";
import { useResource } from "../../api/useResource";
import { Spend } from "../../ui/Spend";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";

/** When today and this week began where the reader is; a week begins on Monday. */
export function spendMoments(now = new Date()) {
  const midnight = (daysBefore) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - daysBefore).toISOString();
  return [midnight(0), midnight((now.getDay() + 6) % 7)];
}

/** What the steps of every project cost today and this week. */
export function SpendGroup() {
  const moments = spendMoments();
  const { data } = useResource(["spend", ...moments], (client, options) => getSpendSince(client, moments, options));
  if (!data) return null;
  const [today, week] = data;
  return (
    <DetailsGroup title="Spend">
      <DetailsList
        rows={[
          { key: "today", term: "Today", value: <Spend amount={today} /> },
          { key: "week", term: "This week", value: <Spend amount={week} /> },
        ]}
      />
    </DetailsGroup>
  );
}
