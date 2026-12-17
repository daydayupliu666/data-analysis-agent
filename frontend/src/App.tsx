import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  AnalysisReport,
  ChatTurn,
  DatasetInfo,
  ExecutionPlan,
  ForceMode,
  HealthStatus,
  HitlRequiredPayload,
  RouteDecision,
  RunDetail,
  SessionInfo,
  SSEEnvelope,
  TimelineItem,
  ToolMetadata,
} from "./types";
import {
  getHealth,
  getLogs,
  getSessionDetail,
  listDatasets,
  listSessions,
  listTools,
  respondHitl,
  streamChat,
} from "./api/client";
import FileUpload from "./components/FileUpload";
import ChatPanel from "./components/ChatPanel";
import UsageDashboard from "./components/UsageDashboard";

const STORAGE_KEY = "data-agent:currentDatasetId";

function newId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch {
    // ignore
  }
  return `t_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function emptyTurn(turnId: string, query: string, forceMode: ForceMode): ChatTurn {
  return {
    id: turnId,
    runId: null,
    query,
    forceMode,
    status: "streaming",
    events: [],
    route: null,
    plan: null,
    report: null,
    error: null,
    tokens: null,
    stepCount: null,
    durationMs: null,
    hitl: null,
  };
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

/** 从持久化的 RunDetail 重建一条前端对话轮次（用于切换会话/刷新历史）。 */
function turnFromRun(run: RunDetail): ChatTurn {
  const events: TimelineItem[] = [];
  for (const step of run.steps ?? []) {
    const out = (step.output ?? {}) as Record<string, unknown>;
    const inp = (step.input ?? {}) as Record<string, unknown>;
    const ts = step.created_at;
    switch (step.step_type) {
      case "route_decision":
        events.push({ type: "route_decision", payload: { ...out, run_id: run.run_id }, timestamp: ts });
        break;
      case "plan":
        events.push({ type: "plan_created", payload: { run_id: run.run_id, plan: out }, timestamp: ts });
        break;
      case "replan":
      case "plan_replanned":
        events.push({ type: "plan_replanned", payload: { run_id: run.run_id, plan: out }, timestamp: ts });
        break;
      case "thought":
        events.push({
          type: "thought",
          payload: {
            run_id: run.run_id,
            step: step.step_index,
            thought: out.thought ?? null,
            action: step.tool_name ?? null,
            action_input: inp,
            final_answer: out.final_answer ?? null,
          },
          timestamp: ts,
        });
        break;
      case "tool_outcome":
        events.push({
          type: "tool_outcome",
          payload: { ...out, tool: step.tool_name ?? out.tool_name ?? "", run_id: run.run_id },
          timestamp: ts,
        });
        break;
      default:
        events.push({ type: step.step_type, payload: { ...out, run_id: run.run_id }, timestamp: ts });
    }
  }

  // 历史运行中已处理的 HITL 审批补充为 hitl_resolved 事件
  for (const approval of run.hitl_approvals ?? []) {
    const already = events.some(
      (e) =>
        (e.type === "hitl_required" && e.payload.approval_id === approval.approval_id) ||
        (e.type === "hitl_resolved" && e.payload.approval_id === approval.approval_id),
    );
    const hasResolved = events.some(
      (e) => e.type === "hitl_resolved" && e.payload.approval_id === approval.approval_id,
    );
    if (!hasResolved) {
      if (!already && approval.status !== "pending") {
        events.push({
          type: "hitl_required",
          payload: {
            approval_id: approval.approval_id,
            run_id: approval.run_id,
            tool_name: approval.tool_name,
            arguments: approval.arguments,
            reason: approval.reason,
            risk_level: "high",
            timeout_sec: 0,
            created_at: approval.created_at,
          },
          timestamp: approval.created_at,
        });
      }
      if (approval.status === "approved" || approval.status === "rejected") {
        events.push({
          type: "hitl_resolved",
          payload: {
            approval_id: approval.approval_id,
            approved: approval.status === "approved",
            status: approval.status,
            comment: approval.comment,
          },
          timestamp: approval.resolved_at ?? approval.created_at,
        });
      }
    }
  }

  const completed = run.status === "completed";
  return {
    id: `hist-${run.run_id}`,
    runId: run.run_id,
    query: run.user_query,
    forceMode: "auto",
    status: completed ? "completed" : "failed",
    events,
    route: run.route_mode
      ? {
          mode: run.route_mode,
          complexity_score: 0,
          matched_rules: [],
          reason: run.route_reason ?? "",
          max_steps: 0,
        }
      : null,
    plan: null,
    report: run.report ?? null,
    error: completed
      ? null
      : { error_type: "run_failed", message: "该次运行未成功完成，请查看执行日志。" },
    tokens: {
      run_id: run.run_id,
      prompt_tokens: run.prompt_tokens,
      completion_tokens: run.completion_tokens,
      total_tokens: run.total_tokens,
      estimated_cost_cny: run.estimated_cost_cny,
      final: true,
    },
    stepCount: run.step_count,
    durationMs: run.duration_ms,
    hitl: null,
  };
}

const RISK_STYLE: Record<string, string> = {
  low: "bg-emerald-100 text-emerald-700",
  medium: "bg-amber-100 text-amber-700",
  high: "bg-rose-100 text-rose-700",
};

export default function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [tools, setTools] = useState<ToolMetadata[]>([]);
  const [toolsOpen, setToolsOpen] = useState(false);

  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [currentDatasetId, setCurrentDatasetId] = useState<string | null>(null);

  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string | null>(null);
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  const [forceMode, setForceMode] = useState<ForceMode>("auto");
  const [streaming, setStreaming] = useState(false);
  const [hitlSubmittingId, setHitlSubmittingId] = useState<string | null>(null);

  const [logsModal, setLogsModal] = useState<{ title: string; data: unknown } | null>(null);
  const [logsLoading, setLogsLoading] = useState(false);

  const [notice, setNotice] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const streamingRef = useRef(false);
  streamingRef.current = streaming;

  /* ---------------- 通知 ---------------- */
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 4500);
    return () => window.clearTimeout(timer);
  }, [notice]);

  /* ---------------- 健康检查 ---------------- */
  const refreshHealth = useCallback(async () => {
    try {
      const h = await getHealth();
      setHealth(h);
      setHealthError(null);
    } catch (e) {
      setHealth(null);
      setHealthError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void refreshHealth();
    const timer = window.setInterval(() => void refreshHealth(), 20000);
    return () => window.clearInterval(timer);
  }, [refreshHealth]);

  /* ---------------- 数据源 ---------------- */
  const refreshDatasets = useCallback(async (preferId?: string | null) => {
    try {
      const list = await listDatasets();
      setDatasets(list);
      setCurrentDatasetId((prev) => {
        const want = preferId ?? prev;
        if (want && list.some((d) => d.dataset_id === want)) return want;
        const saved = (() => {
          try {
            return localStorage.getItem(STORAGE_KEY);
          } catch {
            return null;
          }
        })();
        if (saved && list.some((d) => d.dataset_id === saved)) return saved;
        const sample = list.find((d) => d.dataset_id.includes("sample"));
        if (sample) return sample.dataset_id;
        return list[0]?.dataset_id ?? null;
      });
    } catch (e) {
      setNotice(`加载数据集列表失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }, []);

  useEffect(() => {
    const id = currentDatasetId;
    try {
      if (id) localStorage.setItem(STORAGE_KEY, id);
    } catch {
      // ignore
    }
  }, [currentDatasetId]);

  /* ---------------- 会话 ---------------- */
  const refreshSessions = useCallback(async () => {
    try {
      const list = await listSessions(50);
      setSessions(list);
    } catch {
      // 会话列表刷新失败不打断主流程
    }
  }, []);

  useEffect(() => {
    void refreshDatasets();
    void refreshSessions();
    listTools()
      .then(setTools)
      .catch(() => setTools([]));
  }, [refreshDatasets, refreshSessions]);

  const resetConversation = useCallback(() => {
    setCurrentSessionId(null);
    setTurns([]);
  }, []);

  const handleSelectDataset = useCallback(
    (id: string) => {
      if (id === currentDatasetId) return;
      if (streamingRef.current) {
        setNotice("当前任务执行中，请稍候再切换数据集");
        return;
      }
      setCurrentDatasetId(id);
      resetConversation();
    },
    [currentDatasetId, resetConversation],
  );

  const handleDatasetReady = useCallback((ds: DatasetInfo) => {
    setDatasets((prev) => {
      const rest = prev.filter((d) => d.dataset_id !== ds.dataset_id);
      return [ds, ...rest];
    });
    setCurrentDatasetId(ds.dataset_id);
    setCurrentSessionId(null);
    setTurns([]);
    setNotice(`数据集「${ds.filename}」已就绪：${ds.row_count.toLocaleString()} 行 × ${ds.col_count} 列`);
  }, []);

  const handleSelectSession = useCallback(
    async (sessionId: string) => {
      if (streamingRef.current) {
        setNotice("当前任务执行中，请稍候再切换会话");
        return;
      }
      try {
        const detail = await getSessionDetail(sessionId);
        setCurrentSessionId(sessionId);
        setTurns((detail.logs?.runs ?? []).map(turnFromRun));
        if (detail.session.dataset_id) {
          const dsId = detail.session.dataset_id;
          if (datasets.length === 0 || datasets.some((d) => d.dataset_id === dsId)) {
            setCurrentDatasetId(dsId);
          }
        }
      } catch (e) {
        setNotice(`加载会话失败：${e instanceof Error ? e.message : String(e)}`);
      }
    },
    [datasets],
  );

  /* ---------------- SSE 事件 -> 轮次状态 ---------------- */
  const applyEvent = useCallback((turnId: string, env: SSEEnvelope) => {
    setTurns((prev) =>
      prev.map((t) => {
        if (t.id !== turnId) return t;
        const item: TimelineItem = { type: env.event, payload: env.payload, timestamp: env.timestamp };
        const next: ChatTurn = { ...t, events: [...t.events, item] };
        const p = env.payload;

        switch (env.event) {
          case "run_started": {
            if (typeof p.run_id === "string") next.runId = p.run_id;
            break;
          }
          case "route_decision": {
            next.route = {
              mode: p.mode === "plan_and_execute" ? "plan_and_execute" : "react",
              complexity_score: typeof p.complexity_score === "number" ? p.complexity_score : 0,
              matched_rules: Array.isArray(p.matched_rules) ? (p.matched_rules as string[]) : [],
              reason: typeof p.reason === "string" ? p.reason : "",
              max_steps: typeof p.max_steps === "number" ? p.max_steps : 0,
            } as RouteDecision;
            break;
          }
          case "plan_created":
          case "plan_replanned": {
            const plan = p.plan as ExecutionPlan | undefined;
            if (plan && Array.isArray(plan.steps)) next.plan = plan;
            break;
          }
          case "hitl_required": {
            next.hitl = p as unknown as HitlRequiredPayload;
            break;
          }
          case "hitl_resolved": {
            next.hitl = null;
            break;
          }
          case "report_final": {
            next.report = p as unknown as AnalysisReport;
            break;
          }
          case "token_usage": {
            if (p.final === true) {
              next.tokens = {
                run_id: String(p.run_id ?? env.run_id),
                prompt_tokens: Number(p.prompt_tokens ?? 0),
                completion_tokens: Number(p.completion_tokens ?? 0),
                total_tokens: Number(p.total_tokens ?? 0),
                estimated_cost_cny: Number(p.estimated_cost_cny ?? 0),
                model: typeof p.model === "string" ? p.model : undefined,
                final: true,
              };
            } else {
              next.tokens = {
                run_id: String(p.run_id ?? env.run_id),
                prompt_tokens: Number(p.cumulative_prompt_tokens ?? p.prompt_tokens ?? 0),
                completion_tokens: Number(p.cumulative_completion_tokens ?? p.completion_tokens ?? 0),
                total_tokens: Number(p.cumulative_total_tokens ?? p.total_tokens ?? 0),
                estimated_cost_cny: Number(p.estimated_cost_cny ?? 0),
                model: typeof p.model === "string" ? p.model : undefined,
              };
            }
            break;
          }
          case "error": {
            next.error = {
              error_type: String(p.error_type ?? "error"),
              message: String(p.message ?? "未知错误"),
            };
            next.status = "failed";
            break;
          }
          case "done": {
            const ok = p.status === "completed";
            next.status = ok ? "completed" : "failed";
            if (typeof p.step_count === "number") next.stepCount = p.step_count;
            if (typeof p.duration_ms === "number") next.durationMs = p.duration_ms;
            break;
          }
          default:
            break;
        }
        return next;
      }),
    );
  }, []);

  /* ---------------- 发送问题 ---------------- */
  const handleSend = useCallback(
    async (query: string) => {
      if (!currentDatasetId || streamingRef.current) return;
      const turnId = newId();
      const controller = new AbortController();
      abortRef.current = controller;
      setStreaming(true);
      setTurns((prev) => [...prev, emptyTurn(turnId, query, forceMode)]);

      const requestSessionId = currentSessionId;
      let abortedByUser = false;

      try {
        await streamChat(
          {
            session_id: requestSessionId,
            dataset_id: currentDatasetId,
            message: query,
            force_mode: forceMode,
          },
          {
            signal: controller.signal,
            onEvent: (env) => {
              if (env.event === "run_started") {
                const sid = env.payload.session_id;
                if (typeof sid === "string" && sid) {
                  setCurrentSessionId((prev) => prev ?? sid);
                }
              }
              applyEvent(turnId, env);
            },
            onParseError: (raw) => {
              console.warn("无法解析的 SSE 数据帧", raw);
            },
          },
        );
      } catch (e) {
        if (controller.signal.aborted) {
          abortedByUser = true;
        } else {
          const msg = e instanceof Error ? e.message : String(e);
          setTurns((prev) =>
            prev.map((t) =>
              t.id === turnId
                ? {
                    ...t,
                    status: "failed",
                    error: { error_type: "network_error", message: msg },
                  }
                : t,
            ),
          );
        }
      } finally {
        if (controller.signal.aborted) abortedByUser = true;
        setTurns((prev) =>
          prev.map((t) => {
            if (t.id !== turnId || t.status !== "streaming") return t;
            if (abortedByUser) {
              return {
                ...t,
                status: "failed",
                error: { error_type: "aborted", message: "已手动停止本次任务" },
              };
            }
            return { ...t, status: t.error ? "failed" : "completed" };
          }),
        );
        abortRef.current = null;
        setStreaming(false);
        void refreshSessions();
      }
    },
    [applyEvent, currentDatasetId, currentSessionId, forceMode, refreshSessions],
  );

  const handleStop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  /* ---------------- HITL 审批 ---------------- */
  const handleHitlRespond = useCallback(
    async (approvalId: string, approved: boolean, comment: string) => {
      setHitlSubmittingId(approvalId);
      try {
        await respondHitl(approvalId, approved, comment.trim() || undefined);
        setNotice(approved ? "已提交批准，Agent 将继续执行" : "已提交拒绝，Agent 将终止高风险操作");
      } catch (e) {
        setNotice(`提交审批失败：${e instanceof Error ? e.message : String(e)}`);
      } finally {
        setHitlSubmittingId(null);
      }
    },
    [],
  );

  /* ---------------- 执行日志 ---------------- */
  const handleViewLogs = useCallback(async () => {
    if (!currentSessionId) {
      setNotice("当前还没有会话记录，请先发起一次分析任务");
      return;
    }
    setLogsLoading(true);
    try {
      const data = await getLogs(currentSessionId);
      setLogsModal({ title: `会话执行日志 · ${currentSessionId}`, data });
    } catch (e) {
      setNotice(`获取执行日志失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setLogsLoading(false);
    }
  }, [currentSessionId]);

  const handleViewRunLogs = useCallback(async (runId: string) => {
    setLogsLoading(true);
    try {
      const data = await getLogs(currentSessionId ?? "");
      const runs = Array.isArray((data as { runs?: unknown[] }).runs)
        ? (data as { runs: RunDetail[] }).runs
        : [];
      const run = runs.find((r) => r.run_id === runId) ?? data;
      setLogsModal({ title: `单次运行日志 · ${runId}`, data: run });
    } catch (e) {
      setNotice(`获取运行日志失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setLogsLoading(false);
    }
  }, [currentSessionId]);

  /* ---------------- 派生数据 ---------------- */
  const latestTurn = turns.length > 0 ? turns[turns.length - 1] : null;

  const { sessionTokens, sessionCost } = useMemo(() => {
    let tokens = 0;
    let cost = 0;
    for (const t of turns) {
      if (t.tokens) {
        tokens += t.tokens.total_tokens;
        cost += t.tokens.estimated_cost_cny;
      }
    }
    return { sessionTokens: tokens, sessionCost: cost };
  }, [turns]);

  const healthLight = !health ? "bg-rose-500" : health.status === "ok" ? "bg-emerald-500" : "bg-amber-500";

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-100">
      {/* 顶部栏 */}
      <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 bg-white px-4 py-2.5 shadow-sm sm:px-6">
        <div className="flex min-w-0 items-center gap-2">
          <span className="text-xl">📊</span>
          <div className="min-w-0">
            <h1 className="truncate text-base font-bold text-slate-800">
              智能数据分析助手
              <span className="ml-2 hidden rounded bg-indigo-50 px-1.5 py-0.5 text-[11px] font-medium text-indigo-600 sm:inline">
                AI Agent 任务编排平台
              </span>
            </h1>
            <p className="hidden truncate text-[11px] text-slate-400 sm:block">
              CSV 画像 · 复杂度路由 · 多工具计算 · 反思重规划 · 可溯源报告
            </p>
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2 sm:gap-3">
          <div className="hidden items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] text-slate-600 md:flex">
            <span className={`inline-block h-2 w-2 rounded-full ${healthLight}`} />
            <span>
              {health
                ? `后端 ${health.status === "ok" ? "正常" : "异常"} · SQLite ${health.sqlite_ok ? "正常" : "异常"} · ChromaDB ${
                    health.chroma_ok ? "正常" : "已降级"
                  }`
                : "后端离线"}
            </span>
          </div>
          <button type="button" className="btn-ghost text-xs" onClick={() => setToolsOpen(true)}>
            🧰 工具
          </button>
          <button
            type="button"
            className="btn-ghost text-xs"
            disabled={logsLoading}
            onClick={() => void handleViewLogs()}
          >
            📜 日志
          </button>
        </div>
      </header>

      {/* 主体三栏 */}
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:flex-row lg:overflow-hidden">
        {/* 左侧：数据源与会话 */}
        <aside className="w-full shrink-0 space-y-5 border-b border-slate-200 bg-slate-50/80 p-4 lg:w-80 lg:overflow-y-auto lg:border-b-0 lg:border-r">
          <FileUpload
            datasets={datasets}
            currentDatasetId={currentDatasetId}
            onSelect={handleSelectDataset}
            onUploaded={handleDatasetReady}
            onRefresh={() => void refreshDatasets()}
            onOpenTools={() => setToolsOpen(true)}
          />

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                会话列表
              </h2>
              <button
                type="button"
                className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
                onClick={resetConversation}
              >
                ＋ 新建会话
              </button>
            </div>
            {sessions.length === 0 && (
              <p className="rounded-lg border border-dashed border-slate-200 px-3 py-3 text-xs text-slate-400">
                暂无历史会话。发送第一个问题后，会话会自动保存在此。
              </p>
            )}
            <ul className="space-y-1.5">
              {sessions.map((s) => {
                const active = s.session_id === currentSessionId;
                return (
                  <li key={s.session_id}>
                    <button
                      type="button"
                      onClick={() => void handleSelectSession(s.session_id)}
                      className={`w-full rounded-lg border px-3 py-2 text-left transition-colors ${
                        active
                          ? "border-indigo-300 bg-indigo-50"
                          : "border-slate-200 bg-white hover:border-indigo-200 hover:bg-indigo-50/40"
                      }`}
                    >
                      <div className="truncate text-xs font-medium text-slate-700">
                        {s.title || "未命名会话"}
                      </div>
                      <div className="mt-0.5 flex items-center justify-between text-[10px] text-slate-400">
                        <span className="truncate font-mono">{s.session_id}</span>
                        <span className="shrink-0">{formatTime(s.updated_at)}</span>
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
            {!currentSessionId && (
              <p className="text-[11px] text-slate-400">当前处于新会话状态，发送问题将自动创建会话。</p>
            )}
          </div>
        </aside>

        {/* 中间：对话与报告 */}
        <main className="flex min-h-[65vh] min-w-0 flex-1 flex-col bg-white lg:min-h-0">
          <ChatPanel
            turns={turns}
            streaming={streaming}
            datasetId={currentDatasetId}
            forceMode={forceMode}
            onForceModeChange={setForceMode}
            onSend={(q) => void handleSend(q)}
            onStop={handleStop}
            onHitlRespond={(id, approved, comment) => void handleHitlRespond(id, approved, comment)}
            hitlSubmittingId={hitlSubmittingId}
          />
        </main>

        {/* 右侧：运行观测 */}
        <aside className="w-full shrink-0 border-t border-slate-200 bg-slate-50/80 p-4 lg:w-72 lg:overflow-y-auto lg:border-l lg:border-t-0 xl:w-80">
          <UsageDashboard
            turn={latestTurn}
            health={health}
            healthError={healthError}
            sessionTokens={sessionTokens}
            sessionCost={sessionCost}
            onViewLogs={() => void handleViewLogs()}
            onRefreshHealth={() => void refreshHealth()}
          />
          {latestTurn?.runId && (
            <button
              type="button"
              className="btn-ghost mt-2 w-full text-xs"
              onClick={() => void handleViewRunLogs(latestTurn.runId as string)}
            >
              🔎 查看本次 run 日志（{latestTurn.runId}）
            </button>
          )}
        </aside>
      </div>

      {/* 工具清单抽屉 */}
      {toolsOpen && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-slate-900/50"
          onClick={() => setToolsOpen(false)}
        >
          <div
            className="flex h-full w-full max-w-lg flex-col bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <h3 className="text-sm font-semibold text-slate-800">
                🧰 已注册工具清单（{tools.length}）
              </h3>
              <button
                type="button"
                className="text-slate-400 hover:text-slate-700"
                onClick={() => setToolsOpen(false)}
              >
                ✕
              </button>
            </div>
            <div className="flex-1 space-y-3 overflow-y-auto p-4">
              {tools.length === 0 && (
                <p className="text-sm text-slate-400">暂无工具（后端可能未启动）。</p>
              )}
              {tools.map((tool) => (
                <div key={tool.name} className="card space-y-2 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-semibold text-slate-800">{tool.name}</span>
                    <span className={`tag ${RISK_STYLE[tool.risk_level] ?? "bg-slate-100 text-slate-600"}`}>
                      风险：{tool.risk_level}
                    </span>
                    {tool.is_blocking && (
                      <span className="tag bg-rose-100 text-rose-700">需人工审批</span>
                    )}
                    <span className="ml-auto text-[11px] text-slate-400">
                      v{tool.version} · 超时 {tool.timeout_sec}s
                    </span>
                  </div>
                  <p className="text-xs text-slate-600">{tool.description}</p>
                  <div className="space-y-1 text-[11px] text-slate-500">
                    <p>
                      <span className="font-semibold text-emerald-700">适用：</span>
                      {tool.when_to_use}
                    </p>
                    <p>
                      <span className="font-semibold text-rose-700">不适用：</span>
                      {tool.when_not_to_use}
                    </p>
                  </div>
                  <details className="text-[11px] text-slate-500">
                    <summary className="cursor-pointer select-none text-indigo-600 hover:text-indigo-800">
                      查看参数 JSON Schema
                    </summary>
                    <pre className="code-block mt-1.5 max-h-56 whitespace-pre-wrap break-all">
                      {JSON.stringify(tool.json_schema, null, 2)}
                    </pre>
                  </details>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* 执行日志弹窗 */}
      {logsModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4"
          onClick={() => setLogsModal(null)}
        >
          <div
            className="flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
              <h3 className="truncate text-sm font-semibold text-slate-800">{logsModal.title}</h3>
              <div className="ml-auto flex items-center gap-3">
                <button
                  type="button"
                  className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
                  onClick={() => {
                    void navigator.clipboard
                      ?.writeText(JSON.stringify(logsModal.data, null, 2))
                      .then(() => setNotice("JSON 已复制到剪贴板"))
                      .catch(() => setNotice("复制失败：浏览器不允许访问剪贴板"));
                  }}
                >
                  📋 复制 JSON
                </button>
                <button
                  type="button"
                  className="text-slate-400 hover:text-slate-700"
                  onClick={() => setLogsModal(null)}
                >
                  ✕
                </button>
              </div>
            </div>
            <div className="overflow-auto bg-slate-900 p-4">
              <pre className="whitespace-pre-wrap break-all font-mono text-xs leading-relaxed text-slate-100">
                {JSON.stringify(logsModal.data, null, 2)}
              </pre>
            </div>
          </div>
        </div>
      )}

      {/* 全局通知 */}
      {notice && (
        <div className="fixed bottom-4 right-4 z-[60] max-w-sm rounded-lg bg-slate-800 px-4 py-2.5 text-xs text-white shadow-lg">
          {notice}
        </div>
      )}
    </div>
  );
}