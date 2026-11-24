// Runnable example: register intent, record the agent's tool call, verify.
// Start the API first, e.g. `basecognition serve` (see docs/quickstart.md).
import { BaseCognitionClient } from "../src/index.js";

const client = new BaseCognitionClient({
  baseUrl: process.env.BASECOGNITION_URL ?? "http://127.0.0.1:8787",
  ...(process.env.BASECOGNITION_TOKEN ? { token: process.env.BASECOGNITION_TOKEN } : {}),
});

const taskId = process.env.TASK_ID ?? `task_ts_${Date.now()}`;
await client.registerTask({
  task_id: taskId,
  contract: "stripe.refund_completed@1.0.0",
  intent: {
    payment_id: "pi_demo_001", request_id: "req_demo_001", requested_amount_minor: 10000,
    currency: "usd", requested_at: new Date().toISOString(),
  },
});
await client.ingestEvent(taskId, {
  event_id: "evt_1", operation: "stripe.refund",
  arguments: { payment_id: "pi_demo_001", amount_minor: 5000 }, claimed_status: "success",
});
const receipt = await client.verify(taskId);
console.log(receipt.status, receipt.outcomes.map((o) => o.scopes));
