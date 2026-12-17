import type {
  ChatStreamRequest,
  DatasetInfo,
  HealthStatus,
  HitlApprovalOut,
  SessionDetailResponse,
  SessionInfo,
  SessionLogsResponse,
  SSEEnvelope,
  ToolMetadata,
} from "../types";

const API_BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, init);
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const data = await resp.json();
      if (data?.detail) {
        detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

/* ---------- REST ---------- */

export function getHealth(): Promise<HealthStatus> {
  return request<HealthStatus>("/health");
}

export function listTools(): Promise<ToolMetadata[]> {
  return request<ToolMetadata[]>("/tools");
}

export function listDatasets(): Promise<DatasetInfo[]> {
  return request<DatasetInfo[]>("/datasets");
}

export function uploadCsv(file: File): Promise<DatasetInfo> {
  const form = new FormData();
  form.append("file", file);
  return request<DatasetInfo>("/upload", { method: "POST", body: form });
}

export function loadSampleDataset(): Promise<DatasetInfo> {
  return request<DatasetInfo>("/datasets/load-sample", { method: "POST" });
}

export function listSessions(limit = 50): Promise<SessionInfo[]> {
  return request<SessionInfo[]>(`/sessions?limit=${limit}`);
}

export function getSessionDetail(sessionId: string): Promise<SessionDetailResponse> {
  return request<SessionDetailResponse>(`/sessions/${encodeURIComponent(sessionId)}`);
}

export function getLogs(sessionId: string): Promise<SessionLogsResponse> {
  return request<SessionLogsResponse>(`/logs/${encodeURIComponent(sessionId)}`);
}

export function getRun(runId: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(`/runs/${encodeURIComponent(runId)}`);
}

export function getHitlApproval(approvalId: string): Promise<HitlApprovalOut> {
  return request<HitlApprovalOut>(`/hitl/${encodeURIComponent(approvalId)}`);
}

export function respondHitl(
  approvalId: string,
  approved: boolean,
  comment?: string,
): Promise<{ status: string; approval_id: string; approved: boolean; decision: string }> {
  return request(`/hitl/${encodeURIComponent(approvalId)}/respond`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approved, comment: comment ?? null }),
  });
}

/* ---------- SSE 流式聊天 ---------- */

export interface StreamChatHandlers {
  onEvent: (envelope: SSEEnvelope) => void;
  onParseError?: (raw: string, err: unknown) => void;
  signal?: AbortSignal;
}

/**
 * 以 POST + fetch ReadableStream 方式消费 /api/chat/stream 的 SSE 响应。
 * 每一帧形如：
 *   event: tool_call
 *   data: {"event":"tool_call","run_id":"...","timestamp":"...","payload":{...}}
 *
 * 返回完整的 Assistant 最终文本（如果有）。
 */
export async function streamChat(
  body: ChatStreamRequest,
  handlers: StreamChatHandlers,
): Promise<void> {
  const resp = await fetch(`${API_BASE}/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal: handlers.signal,
  });

  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const data = await resp.json();
      if (data?.detail) {
        detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  if (!resp.body) {
    throw new Error("浏览器不支持流式响应（ReadableStream 不可用）");
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const flushFrame = (frame: string) => {
    const trimmed = frame.trim();
    if (!trimmed) return;
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of trimmed.split(/\r?\n/)) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    const raw = dataLines.join("\n");
    try {
      const parsed = JSON.parse(raw) as Partial<SSEEnvelope>;
      const envelope: SSEEnvelope = {
        event: parsed.event ?? eventName,
        run_id: parsed.run_id ?? "",
        timestamp: parsed.timestamp ?? new Date().toISOString(),
        payload: (parsed.payload ?? {}) as Record<string, unknown>,
      };
      handlers.onEvent(envelope);
    } catch (err) {
      handlers.onParseError?.(raw, err);
    }
  };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      // SSE 帧以空行分隔（\n\n 或 \r\n\r\n）
      let sepIndex = findFrameSeparator(buffer);
      while (sepIndex >= 0) {
        const frame = buffer.slice(0, sepIndex);
        buffer = buffer.slice(sepIndex + separatorLength(buffer, sepIndex));
        flushFrame(frame);
        sepIndex = findFrameSeparator(buffer);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) flushFrame(buffer);
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
}

function findFrameSeparator(buf: string): number {
  const i1 = buf.indexOf("\n\n");
  const i2 = buf.indexOf("\r\n\r\n");
  if (i1 < 0) return i2;
  if (i2 < 0) return i1;
  return Math.min(i1, i2);
}

function separatorLength(buf: string, index: number): number {
  return buf.startsWith("\r\n\r\n", index) ? 4 : 2;
}