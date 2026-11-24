// Runs against a live local API when BASECOGNITION_URL is set (the Python integration test
// starts one); otherwise uses an in-memory fetch stub to check request shaping and errors.
import assert from "node:assert/strict";
import test from "node:test";
import { BaseCognitionClient, BaseCognitionError } from "../dist/src/index.js";

const live = process.env.BASECOGNITION_URL;

test("request shaping and error envelope", async () => {
  const calls = [];
  const fake = async (url, init) => {
    calls.push({ url, init });
    if (url.endsWith("/v1/receipts/nope")) {
      return new Response(JSON.stringify({ error: { code: "not_found", message: "unknown receipt", details: null } }), { status: 404 });
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };
  const c = new BaseCognitionClient({ baseUrl: "http://x/", token: "t0k3n", fetch: fake });
  await c.registerTask({ task_id: "a", contract: "c@1.0.0" });
  assert.equal(calls[0].url, "http://x/v1/tasks");
  assert.equal(calls[0].init.headers.authorization, "Bearer t0k3n");
  await assert.rejects(c.getReceipt("nope"), (e) => e instanceof BaseCognitionError && e.status === 404 && e.code === "not_found");
});

test("live end-to-end against the Python runtime", { skip: !live }, async () => {
  const c = new BaseCognitionClient({ baseUrl: live, token: process.env.BASECOGNITION_TOKEN });
  const contracts = await c.listContracts();
  assert.ok(contracts.some((x) => x.id === "stripe.refund_completed"));
  await c.registerTask({
    task_id: "ts_task_1", contract: "stripe.refund_completed@1.0.0",
    intent: { payment_id: "pi_t", request_id: "req_t", requested_amount_minor: 10000, currency: "usd", requested_at: "2026-11-24T12:00:00Z" },
  });
  await c.ingestEvent("ts_task_1", { event_id: "e1", operation: "stripe.refund", arguments: { payment_id: "pi_t", amount_minor: 5000 } });
  const receipt = await c.verify("ts_task_1");
  assert.equal(receipt.status, "FAILED");
  const scopes = Object.fromEntries(receipt.outcomes[0].scopes.map((s) => [s.scope, s.status]));
  assert.deepEqual(scopes, { action: "VERIFIED", intent: "FAILED", policy: "NOT_ASSESSED" });
  const replay = await c.replay(receipt.receipt_id);
  assert.equal(replay.matches, true);
});
