import { ApiError, createApiClient, errorSentence } from "./client";
import { createFakeEventSource, createFakeFetch, reply } from "../testing/fakeApi";

describe("the /api/v1 client", () => {
  it("prefixes /api/v1, sends the session cookie and no credential of its own, and returns the JSON body", async () => {
    const seen = [];
    const fetchImpl = async (url, init) => {
      seen.push({ url, init });
      return new Response(JSON.stringify({ projects: [] }), { status: 200 });
    };
    const client = createApiClient({ fetchImpl });
    await expect(client.get("/projects")).resolves.toEqual({ projects: [] });
    expect(seen[0].url).toBe("/api/v1/projects");
    expect(seen[0].init.credentials).toBe("same-origin");
    expect(seen[0].init.headers).toEqual({ Accept: "application/json" });
  });

  it("marks every request that is not a GET as the dashboard's own, and no GET", async () => {
    const fetchImpl = createFakeFetch({
      "GET /api/v1/things": {},
      "POST /api/v1/things": {},
      "PATCH /api/v1/things": {},
      "PUT /api/v1/things": {},
      "DELETE /api/v1/things": {},
      "POST /api/v1/lines": () => new Response('{"a":1}\n', { status: 200 }),
    });
    const client = createApiClient({ fetchImpl });
    await client.get("/things");
    await client.post("/things", { a: 1 });
    await client.post("/things");
    await client.patch("/things", {});
    await client.put("/things", {});
    await client.delete("/things");
    const lines = [];
    for await (const line of client.postLines("/lines", {})) lines.push(line);
    expect(lines).toEqual([{ a: 1 }]);
    const [get, ...writes] = fetchImpl.headers;
    expect(get).not.toHaveProperty("X-Foreman-Csrf");
    expect(writes).toHaveLength(6);
    for (const headers of writes) expect(headers["X-Foreman-Csrf"]).toBe("1");
    for (const headers of fetchImpl.headers) expect(headers).not.toHaveProperty("Authorization");
  });

  it("announces a 401, except on a request whose refusal is the caller's own", async () => {
    const refusal = reply(401, { error: "Sign in to use the dashboard.", code: "unauthorized" });
    const fetchImpl = createFakeFetch({
      "GET /api/v1/projects": refusal,
      "GET /api/v1/forbidden": reply(403, { error: "No", code: "forbidden" }),
      "POST /api/v1/auth/sign-in": reply(401, { error: "The login or the password is wrong.", code: "unauthorized" }),
    });
    const client = createApiClient({ fetchImpl });
    const heard = vi.fn();
    const stop = client.onUnauthorized(heard);

    const own = await client.post("/auth/sign-in", {}, { ownRefusal: true }).catch((caught) => caught);
    expect(own.message).toBe("The login or the password is wrong.");
    await client.get("/forbidden").catch(() => {});
    expect(heard).not.toHaveBeenCalled();

    const lost = await client.get("/projects").catch((caught) => caught);
    expect(lost.status).toBe(401);
    expect(heard).toHaveBeenCalledTimes(1);

    stop();
    await client.get("/projects").catch(() => {});
    expect(heard).toHaveBeenCalledTimes(1);
  });

  it("sends a JSON body on POST", async () => {
    const fetchImpl = createFakeFetch({ "POST /api/v1/things": { ok: true } });
    const client = createApiClient({ fetchImpl });
    await client.post("/things", { a: 1 });
    expect(fetchImpl.calls[0]).toEqual({ method: "POST", url: "/api/v1/things", body: { a: 1 } });
  });

  it("turns the error envelope into an ApiError carrying its sentence and code", async () => {
    const fetchImpl = createFakeFetch({
      "GET /api/v1/projects": reply(403, { error: "Not permitted from this origin", code: "forbidden" }),
    });
    const client = createApiClient({ fetchImpl });
    const error = await client.get("/projects").catch((caught) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.message).toBe("Not permitted from this origin.");
    expect(error.code).toBe("forbidden");
    expect(error.status).toBe(403);
  });

  it("keeps the field an error is about, when the API names one", async () => {
    const fetchImpl = createFakeFetch({
      "PATCH /api/v1/p": reply(400, { error: "Too big", code: "invalid_request", field: "max_step_visits" }),
      "GET /api/v1/q": reply(400, { error: "Bad", code: "invalid_request" }),
    });
    const client = createApiClient({ fetchImpl });
    expect((await client.patch("/p", {}).catch((caught) => caught)).field).toBe("max_step_visits");
    expect((await client.get("/q").catch((caught) => caught)).field).toBeNull();
  });

  it("says so when an error has no envelope", async () => {
    const fetchImpl = async () => new Response("<html>bad gateway</html>", { status: 502 });
    const client = createApiClient({ fetchImpl });
    const error = await client.get("/projects").catch((caught) => caught);
    expect(error.message).toBe("Foreman answered 502 without saying why. Try again.");
  });

  it("says so when the server cannot be reached", async () => {
    const fetchImpl = async () => {
      throw new TypeError("Failed to fetch");
    };
    const client = createApiClient({ fetchImpl });
    const error = await client.get("/projects").catch((caught) => caught);
    expect(error.code).toBe("network_error");
    expect(errorSentence(error)).toMatch(/could not reach Foreman/);
  });

  it("makes any error a sentence", () => {
    expect(errorSentence(new Error("boom"))).toBe("boom.");
    expect(errorSentence(null)).toBe("Something went wrong.");
  });

  it("follows a stream at its own address, with nothing added to it, and closes it", () => {
    const EventSource = createFakeEventSource();
    const client = createApiClient({ fetchImpl: async () => null, eventSourceImpl: EventSource });
    const seen = [];
    const close = client.stream("/sprints/s1/stream", { onMessage: (data) => seen.push(data) });
    const [source] = EventSource.sources;
    expect(source.url).toBe("/api/v1/sprints/s1/stream");
    source.emit({ type: "event", event: { id: "e1" } });
    source.onmessage({ data: "not json" });
    expect(seen).toEqual([{ type: "event", event: { id: "e1" } }]);
    close();
    expect(source.closed).toBe(true);
  });

  it("opens nothing where there is no EventSource", () => {
    const client = createApiClient({ fetchImpl: async () => null, eventSourceImpl: undefined });
    expect(() => client.stream("/x", { onMessage: () => {} })()).not.toThrow();
  });
});
