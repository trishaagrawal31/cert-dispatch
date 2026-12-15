import assert from "node:assert/strict";
import test from "node:test";
import { createHandler } from "./verify.js";

const hash = "a".repeat(64);

function mockResponse() {
  return {
    headers: {},
    setHeader(name, value) {
      this.headers[name] = value;
    },
    status(code) {
      this.statusCode = code;
      return this;
    },
    json(body) {
      this.body = body;
      return this;
    },
  };
}

test("queries Neon by hash and returns the matching status", async () => {
  const previousUrl = process.env.DATABASE_URL;
  process.env.DATABASE_URL = "postgres://restricted";
  let queryValues;
  try {
    const handler = createHandler((databaseUrl) => {
      assert.equal(databaseUrl, "postgres://restricted");
      return async (parts, ...values) => {
        assert.match(parts.join("?"), /cert_dispatch_public_credentials/);
        queryValues = values;
        return [{ status: "valid" }];
      };
    });
    const response = mockResponse();

    await handler({ method: "GET", query: { hash: hash.toUpperCase() } }, response);

    assert.equal(response.statusCode, 200);
    assert.equal(response.headers["Cache-Control"], "no-store");
    assert.deepEqual(response.body, { status: "valid" });
    assert.deepEqual(queryValues, [hash]);
  } finally {
    if (previousUrl === undefined) delete process.env.DATABASE_URL;
    else process.env.DATABASE_URL = previousUrl;
  }
});

test("rejects malformed hashes without querying Neon", async () => {
  const handler = createHandler(() => {
    assert.fail("Neon must not be queried for an invalid hash");
  });
  const response = mockResponse();

  await handler({ method: "GET", query: { hash: "not-a-hash" } }, response);

  assert.equal(response.statusCode, 400);
  assert.deepEqual(response.body, { error: "invalid_hash" });
});

test("rejects methods other than GET", async () => {
  const handler = createHandler(() => {
    assert.fail("Neon must not be queried for a non-GET request");
  });
  const response = mockResponse();

  await handler({ method: "POST", query: { hash } }, response);

  assert.equal(response.statusCode, 405);
  assert.equal(response.headers.Allow, "GET");
  assert.deepEqual(response.body, { error: "method_not_allowed" });
});

test("returns not_found when Neon has no matching credential", async () => {
  const previousUrl = process.env.DATABASE_URL;
  process.env.DATABASE_URL = "postgres://restricted";
  try {
    const handler = createHandler(() => async () => []);
    const response = mockResponse();

    await handler({ method: "GET", query: { hash } }, response);

    assert.equal(response.statusCode, 200);
    assert.deepEqual(response.body, { status: "not_found" });
  } finally {
    if (previousUrl === undefined) delete process.env.DATABASE_URL;
    else process.env.DATABASE_URL = previousUrl;
  }
});
