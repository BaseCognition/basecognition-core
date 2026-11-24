// BaseCognition Core TypeScript client: a thin, typed wrapper over the local REST API.
// It never re-implements verification; every verdict comes from the server's runtime.

import type {
  ApiErrorBody, ContractSummary, RegisterTaskRequest, RunInfo, ToolEventInput,
  VerificationReceipt,
} from "./types.js";

export * from "./types.js";

export class BaseCognitionError extends Error {
  constructor(public readonly status: number, public readonly code: string, message: string,
              public readonly details: unknown = null) {
    super(message);
    this.name = "BaseCognitionError";
  }
}

export interface ClientOptions {
  baseUrl?: string;
  token?: string;
  fetch?: typeof fetch;
  timeoutMs?: number;
}

export class BaseCognitionClient {
  private readonly baseUrl: string;
  private readonly token: string | undefined;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: ClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? "http://127.0.0.1:8787").replace(/\/+$/, "");
    this.token = options.token;
    this.fetchImpl = options.fetch ?? fetch;
    this.timeoutMs = options.timeoutMs ?? 30_000;
  }

  registerTask(body: RegisterTaskRequest): Promise<Record<string, unknown>> {
    return this.request("POST", "/v1/tasks", body);
  }

  ingestEvent(taskId: string, event: ToolEventInput): Promise<{ event_id: string; inserted: boolean }> {
    return this.request("POST", `/v1/tasks/${encodeURIComponent(taskId)}/events`, event);
  }

  /** Run one verification attempt and return the receipt (HTTP 200 regardless of verdict). */
  verify(taskId: string, options: { final?: boolean } = {}): Promise<VerificationReceipt> {
    return this.request("POST", `/v1/tasks/${encodeURIComponent(taskId)}/verify`,
                        { wait: true, final: options.final ?? false });
  }

  /** Start an attempt asynchronously (HTTP 202); poll with getRun/getReceipt. */
  verifyAsync(taskId: string): Promise<{ run_id: string; status: "accepted" }> {
    return this.request("POST", `/v1/tasks/${encodeURIComponent(taskId)}/verify`, { wait: false });
  }

  /** Poll a run until it has a final receipt or the attempt budget is used. */
  async waitForFinal(runId: string, { intervalMs = 1000, maxPolls = 60 } = {}):
      Promise<VerificationReceipt | null> {
    for (let i = 0; i < maxPolls; i += 1) {
      const run = await this.getRun(runId);
      if (run.latest_receipt_id) {
        const receipt = await this.getReceipt(run.latest_receipt_id);
        if (receipt.final) return receipt;
      }
      await new Promise((r) => setTimeout(r, intervalMs));
    }
    return null;
  }

  getRun(runId: string): Promise<RunInfo> {
    return this.request("GET", `/v1/runs/${encodeURIComponent(runId)}`);
  }

  getReceipt(receiptId: string): Promise<VerificationReceipt> {
    return this.request("GET", `/v1/receipts/${encodeURIComponent(receiptId)}`);
  }

  replay(receiptId: string): Promise<{ matches: boolean; original: string; replayed: VerificationReceipt }> {
    return this.request("POST", `/v1/receipts/${encodeURIComponent(receiptId)}/replay`);
  }

  listContracts(): Promise<ContractSummary[]> {
    return this.request("GET", "/v1/contracts");
  }

  getContract(id: string, version: string): Promise<Record<string, unknown>> {
    return this.request("GET", `/v1/contracts/${encodeURIComponent(id)}/${encodeURIComponent(version)}`);
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = { accept: "application/json" };
    if (body !== undefined) headers["content-type"] = "application/json";
    if (this.token) headers.authorization = `Bearer ${this.token}`;
    const init: RequestInit = { method, headers, signal: AbortSignal.timeout(this.timeoutMs) };
    if (body !== undefined) init.body = JSON.stringify(body);
    const response = await this.fetchImpl(`${this.baseUrl}${path}`, init);
    const text = await response.text();
    const parsed: unknown = text ? JSON.parse(text) : null;
    if (!response.ok) {
      const err = (parsed as ApiErrorBody | null)?.error;
      throw new BaseCognitionError(response.status, err?.code ?? "http_error",
                                   err?.message ?? `HTTP ${response.status}`, err?.details ?? null);
    }
    return parsed as T;
  }
}
