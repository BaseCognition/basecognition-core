// Types mirror the Python receipt/task schemas (schema_version 1). A Python test keeps the
// field lists in sync with the Pydantic models (tests/integration/test_typescript_sdk.py).

export type Scope = "action" | "intent" | "policy";
export type AssertionVerdict = "PASS" | "FAIL" | "PENDING" | "UNKNOWN" | "NOT_ASSESSED";
export type OutcomeStatus =
  | "VERIFIED" | "FAILED" | "PENDING" | "INCONCLUSIVE" | "UNSUPPORTED" | "NOT_ASSESSED";

export interface AssertionResult {
  check_id: string;
  outcome_id: string;
  scope: Scope;
  required: boolean;
  verdict: AssertionVerdict;
  reason_code: string;
  expected: unknown;
  observed: unknown;
  evidence_ids: string[];
  message: string;
}

export interface ScopeResult {
  scope: Scope;
  status: OutcomeStatus;
  in_scope: boolean;
  summary: string;
}

export interface ContractRef {
  id: string;
  version: string;
  digest: string;
  status_at_run: string;
  claim_type: string | null;
}

export interface IntentOrigin {
  kind: string;
  method: string;
  supplied_by: string;
  model_id: string | null;
  prompt_version: string | null;
}

export interface OutcomeResult {
  outcome_id: string;
  instance_id: string | null;
  required: boolean;
  status: OutcomeStatus;
  contract: ContractRef | null;
  intent_origin: IntentOrigin | null;
  scopes: ScopeResult[];
  reason_codes: string[];
  summary: string;
  evaluation_final: boolean | null;
  deadline_passed: boolean | null;
}

export interface EvidenceSummary {
  id: string;
  spec_id: string;
  provider: string;
  connection: string;
  source_identity: string | null;
  operation: string;
  resource_ids: string[];
  collection_method: string;
  completeness: "complete" | "partial" | "unknown";
  correlation: string;
  correlation_method: string;
  resource_time: string | null;
  collected_at: string;
  error: string | null;
  fixture: boolean;
  digest: string;
  available_for_replay: boolean;
  rejected: { id: string; reason: string }[];
}

export interface Coverage {
  required_outcomes_identified: number;
  required_outcomes_verified: number;
  unresolved_outcomes: number;
  intent_completeness: string;
  display_label: string;
}

export interface VerificationReceipt {
  schema_version: number;
  receipt_id: string;
  run_id: string;
  task_id: string;
  namespace: string;
  status: Exclude<OutcomeStatus, "NOT_ASSESSED">;
  method: string;
  requested_scopes: Scope[];
  outcomes: OutcomeResult[];
  checks: AssertionResult[];
  evidence: EvidenceSummary[];
  coverage: Coverage;
  limitations: string[];
  runtime_version: string;
  expression_dialect: string;
  contract_digests: Record<string, string>;
  evidence_digest: string;
  inputs_digest: string;
  evaluated_at: string;
  issued_at: string;
  attempt: number;
  final: boolean;
  evaluation_final: boolean;
  deadline_passed: boolean;
  previous_receipt_id: string | null;
  replay_of: string | null;
  semantic_digest: string;
}

export interface RegisterTaskRequest {
  task_id: string;
  contract?: string;
  operation?: string;
  intent?: Record<string, unknown>;
  scopes?: Scope[];
  namespace?: string;
  policy_refs?: string[];
  execution_id?: string;
  trace_id?: string;
  idempotency_key?: string;
}

export interface ToolEventInput {
  event_id: string;
  operation: string;
  arguments?: Record<string, unknown>;
  result_hint?: Record<string, unknown>;
  claimed_status?: string;
  event_time?: string;
  provider_id?: string;
}

export interface RunInfo {
  run_id: string;
  task_id: string;
  namespace: string;
  state: "queued" | "running" | "pending" | "error" | "completed";
  attempt: number;
  next_attempt_at: string | null;
  deadline: string;
  latest_receipt_id: string | null;
}

export interface ContractSummary {
  id: string;
  version: string;
  status: string;
  digest: string;
  kind: "contract" | "composite";
}

export interface ApiErrorBody {
  error: { code: string; message: string; details: unknown };
}
