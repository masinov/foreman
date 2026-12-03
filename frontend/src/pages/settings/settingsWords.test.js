import { describe, expect, it } from "vitest";
import { machineRows } from "./settingsWords";

describe("machineRows", () => {
  it("shows the test server's address without its password", () => {
    const rows = machineRows(["test_postgres_url"], {
      test_postgres_url: "postgresql://postgres:throwaway@pg-test.internal:55432/postgres",
    });
    expect(rows[0].label).toBe("A throwaway Postgres for the tests agents run");
    expect(rows[0].value).toBe("postgresql://postgres:***@pg-test.internal:55432/postgres");
  });

  it("says none when no test server is named", () => {
    const rows = machineRows(["test_postgres_url"], { test_postgres_url: "" });
    expect(rows[0].value).toBeNull();
    expect(rows[0].empty).toBe("None");
  });
});
