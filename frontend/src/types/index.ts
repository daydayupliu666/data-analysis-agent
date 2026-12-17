// 与后端 app/schemas/*.py 对齐的 TypeScript 契约定义

export type ForceMode = "auto" | "react" | "plan_and_execute";
export type RouteMode = "react" | "plan_and_execute";
export type RiskLevel = "low" | "medium" | "high";

/* ---------- 路由与计划 ---------- */

export interface RouteDecision {
  mode: RouteMode;
  complexity_score: number;
  matched_rules: string[];
  reason: string;
  max_steps: number;
}

export interface PlanStep {
  step_id: string;
  title: string;
  goal: string;
  suggested_tool: string | null;
  status: "pending" | "running" | "completed" | "failed" | "skipped";
  result_summary: string | null;
}

export interface ExecutionPlan {
  plan_version: number;
  objective: string;
  steps: PlanStep[];
  replan_reason: string | null;
}

/* ---------- 工具 ---------- */

export interface ToolMetadata {
  name: string;
  version: string;
  description: string;
  when_to_use: string;
  when_not_to_use: string;
  risk_level: RiskLevel;
  is_blocking: boolean;
  timeout_sec: number;
  json_schema: Record<string, unknown>;
}

export interface ToolOutcomePayload {
  ok: boolean;
  tool_name: string;
  evidence_id: string | null;
  data: unknown;
  summary: string;
  error_type: string | null;
  error_message: string | null;
  repair_hint: string | null;
  duration_ms: number;
  artifact_paths: string[];
}

/* ---------- 报告 ---------- */

export interface TableEvidence {
  evidence_id: string;
  title: string;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  source_tool: string;
}

export interface ChartEvidence {
  evidence_id: string;
  title: string;
  chart_type: string;
  image_url: string;
  description: string;
}

export interface FindingItem {
  claim: string;
  evidence_ids: string[];
}

export interface AnalysisReport {
  run_id: string;
  summary: string;
  findings: FindingItem[];
  tables: TableEvidence[];
  charts: ChartEvidence[];
  limitations: string[];
}

/* ---------- 数据集 ---------- */

export interface ColumnProfile {
  name: string;
  dtype: string;
  non_null_count: number;
  null_count: number;
  null_ratio: number;
  unique_count: number;
  min: number | null;
  max: number | null;
  mean: number | null;
  sample_values: unknown[];
}

export interface DatasetProfile {
  row_count: number;
  col_count: number;
  columns: ColumnProfile[];
  missing_cells: number;
  missing_ratio: number;
  preview: Record<string, unknown>[];
  encoding: string | null;
}

export interface DatasetInfo {
  dataset_id: string;
  filename: string;
  table_name: string;
  row_count: number;
  col_count: number;
  encoding: string | null;
  created_at: string;
  profile: DatasetProfile;
}

/* ---------- 健康检查 / HITL / 运行记录 / 会话 ---------- */

export interface HealthStatus {
  status: string;
  sqlite_ok: boolean;
  chroma_ok: boolean;
  chroma_degraded: boolean;
  llm_mode: string;
  version: string;
}

export interface HitlApprovalOut {
  approval_id: string;
  run_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  reason: string;
  status: "pending" | "approved" | "rejected" | "timeout";
  comment: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface RunStepOut {
  id: number;
  run_id: string;
  step_index: number;
  step_type: string;
  tool_name: string | null;
  input: Record<string, unknown> | null;
  output: Record<string, unknown> | null;
  ok: boolean | null;
  duration_ms: number | null;
  created_at: string;
}

export interface RunDetail {
  run_id: string;
  session_id: string;
  dataset_id: string;
  user_query: string;
  route_mode: RouteMode | null;
  route_reason: string | null;
  status: string;
  step_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost_cny: number;
  duration_ms: number;
  chroma_degraded: boolean;
  report: AnalysisReport | null;
  steps: RunStepOut[];
  hitl_approvals: HitlApprovalOut[];
  created_at: string;
}

export interface SessionInfo {
  session_id: string;
  dataset_id: string;
  title: string;
  summary_text: string | null;
  created_at: string;
  updated_at: string;
}

export interface MessageOut {
  id: number;
  session_id: string;
  run_id: string | null;
  role: string;
  content: string;
  token_estimate: number;
  is_compressed: boolean;
  created_at: string;
}

export interface SessionLogsResponse {
  session_id: string;
  total_tokens: number;
  total_cost_cny: number;
  runs: RunDetail[];
}

export interface SessionDetailResponse {
  session: SessionInfo;
  messages: MessageOut[];
  logs: SessionLogsResponse;
}

/* ---------- SSE 载荷 ---------- */

export interface RunStartedPayload {
  run_id: string;
  session_id: string;
  dataset_id: string;
  query: string;
}

export interface RouteDecisionPayload extends RouteDecision {
  run_id: string;
}

export interface PlanPayload {
  run_id: string;
  plan: ExecutionPlan;
}

export interface ThoughtPayload {
  run_id: string;
  step: number;
  thought: string | null;
  action: string | null;
  action_input: Record<string, unknown> | null;
  final_answer: string | null;
  plan_step_id?: string | null;
}

export interface ToolCallPayload {
  run_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  plan_step_id: string | null;
  step: number;
}

export interface ToolOutcomeEventPayload {
  run_id: string;
  tool: string;
  ok: boolean;
  error_type: string | null;
  error_message: string | null;
  repair_hint: string | null;
  summary: string;
  evidence_id: string | null;
  duration_ms: number;
  plan_step_id: string | null;
}

export interface HitlRequiredPayload {
  approval_id: string;
  run_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  reason: string;
  risk_level: RiskLevel;
  timeout_sec: number;
  created_at: string;
}

export interface HitlResolvedPayload {
  approval_id: string;
  approved: boolean;
  status: string;
  comment: string | null;
}

export interface TokenUsagePayload {
  run_id: string;
  task?: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cumulative_prompt_tokens?: number;
  cumulative_completion_tokens?: number;
  cumulative_total_tokens?: number;
  estimated_cost_cny: number;
  model?: string;
  final?: boolean;
}

export interface ContextCompressedPayload {
  run_id: string;
  summary: string;
  compressed_message_ids: number[];
  tokens_before: number;
  tokens_after: number;
  tokens_saved: number;
}

export interface ErrorPayload {
  run_id: string;
  error_type: string;
  message: string;
}

export interface DonePayload {
  run_id: string;
  status: string;
  step_count?: number;
  duration_ms?: number;
}

export interface SSEEnvelope<P = Record<string, unknown>> {
  event: string;
  run_id: string;
  timestamp: string;
  payload: P;
}

/* ---------- 前端视图模型 ---------- */

export interface TimelineItem {
  type: string;
  payload: Record<string, unknown>;
  timestamp: string;
}

export interface ChatTurn {
  id: string;
  runId: string | null;
  query: string;
  forceMode: ForceMode;
  status: "streaming" | "completed" | "failed";
  events: TimelineItem[];
  route: RouteDecision | null;
  plan: ExecutionPlan | null;
  report: AnalysisReport | null;
  error: { error_type: string; message: string } | null;
  tokens: TokenUsagePayload | null;
  stepCount: number | null;
  durationMs: number | null;
  hitl: HitlRequiredPayload | null;
}

export interface ChatStreamRequest {
  session_id?: string | null;
  dataset_id: string;
  message: string;
  force_mode: ForceMode;
}