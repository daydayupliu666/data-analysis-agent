import type { ChatTurn, HealthStatus } from "../types";

interface Props {
  turn: ChatTurn | null;
  health: HealthStatus | null;
  healthError: string | null;
  sessionTokens: number;
  sessionCost: number;
  onViewLogs: () => void;
  onRefreshHealth: () => void;
}

function Light({ ok, label, detail }: { ok: boolean; label: string; detail?: string }) {
  return (
    <div className="flex items-center justify-between text-xs">
      <span className="flex items-center gap-2 text-slate-600">
        <span
          className={`inline-block h-2.5 w-2.5 rounded-full ${
            ok ? "bg-emerald-500 shadow-[0_0_0_3px_rgba(16,185,129,0.2)]" : "bg-amber-500 shadow-[0_0_0_3px_rgba(245,158,11,0.2)]"
          }`}
        />
        {label}
      </span>
      <span className={ok ? "font-medium text-emerald-600" : "font-medium text-amber-600"}>
        {detail ?? (ok ? "正常" : "异常")}
      </span>
    </div>
  );
}

function Metric({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg bg-slate-50 px-2.5 py-2">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className="mt-0.5 truncate text-sm font-semibold text-slate-800" title={value}>
        {value}
      </div>
      {hint && <div className="text-[10px] text-slate-400">{hint}</div>}
    </div>
  );
}

export default function UsageDashboard({
  turn,
  health,
  healthError,
  sessionTokens,
  sessionCost,
  onViewLogs,
  onRefreshHealth,
}: Props) {
  const tokens = turn?.tokens ?? null;
  const routeMode = turn?.route?.mode ?? null;

  const backendOk = health !== null && health.status === "ok" && !healthError;
  const sqliteOk = Boolean(health?.sqlite_ok);
  const chromaOk = Boolean(health?.chroma_ok);
  const chromaDegraded = Boolean(health?.chroma_degraded);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">运行观测</h2>
        <button
          type="button"
          className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
          onClick={onRefreshHealth}
        >
          刷新
        </button>
      </div>

      {/* 系统健康 */}
      <div className="card space-y-2 p-3">
        <p className="text-xs font-semibold text-slate-700">系统健康</p>
        {healthError && (
          <div className="rounded-md bg-rose-50 px-2 py-1 text-[11px] text-rose-700">
            无法连接后端：{healthError}
          </div>
        )}
        <Light ok={backendOk} label="Backend API" detail={backendOk ? "正常" : "离线"} />
        <Light ok={sqliteOk} label="SQLite" detail={sqliteOk ? "正常" : "不可用"} />
        <Light
          ok={chromaOk}
          label="ChromaDB"
          detail={chromaOk ? "正常" : chromaDegraded ? "已降级 (SQLite 副本)" : "不可用"}
        />
        {health && (
          <div className="flex items-center justify-between border-t border-slate-100 pt-2 text-[11px] text-slate-400">
            <span>
              LLM 模式：
              <span className="font-mono font-medium text-slate-600">{health.llm_mode}</span>
            </span>
            <span className="font-mono">v{health.version}</span>
          </div>
        )}
      </div>

      {/* 本次任务 */}
      <div className="card space-y-2.5 p-3">
        <div className="flex items-center justify-between">
          <p className="text-xs font-semibold text-slate-700">本次任务</p>
          <span
            className={`tag ${
              routeMode === "plan_and_execute"
                ? "bg-violet-100 text-violet-700"
                : routeMode === "react"
                  ? "bg-sky-100 text-sky-700"
                  : "bg-slate-100 text-slate-500"
            }`}
          >
            {routeMode === "plan_and_execute"
              ? "Plan-and-Execute"
              : routeMode === "react"
                ? "ReAct"
                : "未路由"}
          </span>
        </div>
        {turn ? (
          <>
            <div className="grid grid-cols-2 gap-2">
              <Metric label="Prompt Tokens" value={tokens ? tokens.prompt_tokens.toLocaleString() : "—"} />
              <Metric
                label="Completion Tokens"
                value={tokens ? tokens.completion_tokens.toLocaleString() : "—"}
              />
              <Metric label="Total Tokens" value={tokens ? tokens.total_tokens.toLocaleString() : "—"} />
              <Metric
                label="估算成本"
                value={tokens ? `¥${tokens.estimated_cost_cny.toFixed(6)}` : "—"}
              />
              <Metric
                label="执行步数"
                value={turn.stepCount !== null ? String(turn.stepCount) : "—"}
              />
              <Metric
                label="响应耗时"
                value={turn.durationMs !== null ? `${turn.durationMs} ms` : "—"}
              />
            </div>
            {turn.route && (
              <div className="rounded-lg border border-slate-100 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600">
                <span className="font-medium text-slate-700">复杂度得分：</span>
                {turn.route.complexity_score.toFixed(2)} / 1.00 · {turn.route.reason}
              </div>
            )}
          </>
        ) : (
          <p className="text-xs text-slate-400">发送问题后，此处将实时展示 Token / 成本 / 步数与耗时。</p>
        )}
        <div className="border-t border-slate-100 pt-2">
          <p className="mb-1.5 text-[11px] font-medium text-slate-500">当前会话累计</p>
          <div className="grid grid-cols-2 gap-2">
            <Metric label="累计 Tokens" value={sessionTokens.toLocaleString()} />
            <Metric label="累计成本" value={`¥${sessionCost.toFixed(6)}`} />
          </div>
        </div>
      </div>

      <button type="button" className="btn-ghost w-full text-xs" onClick={onViewLogs}>
        📜 查看执行日志（JSON 轨迹）
      </button>
    </div>
  );
}