import { useState } from "react";
import type { ExecutionPlan, TimelineItem } from "../types";

interface Props {
  events: TimelineItem[];
  streaming: boolean;
  defaultOpen?: boolean;
}

const HIDDEN_TYPES = new Set(["run_started", "report_final", "token_usage", "done"]);

function JsonBlock({ value }: { value: unknown }) {
  let text = "";
  try {
    text = JSON.stringify(value, null, 2);
  } catch {
    text = String(value);
  }
  return <pre className="code-block mt-1 max-h-48 whitespace-pre-wrap break-all">{text}</pre>;
}

function PlanView({ plan, replanned }: { plan: ExecutionPlan; replanned: boolean }) {
  const statusStyle: Record<string, string> = {
    pending: "bg-slate-100 text-slate-600",
    running: "bg-sky-100 text-sky-700",
    completed: "bg-emerald-100 text-emerald-700",
    failed: "bg-rose-100 text-rose-700",
    skipped: "bg-amber-100 text-amber-700",
  };
  return (
    <div className="mt-1 space-y-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="tag bg-indigo-100 text-indigo-700">v{plan.plan_version}</span>
        {replanned && <span className="tag bg-amber-100 text-amber-700">已重规划</span>}
        <span className="text-slate-700">{plan.objective}</span>
      </div>
      {plan.replan_reason && (
        <p className="rounded-md bg-amber-50 px-2 py-1 text-xs text-amber-800">
          重规划原因：{plan.replan_reason}
        </p>
      )}
      <ol className="space-y-1">
        {plan.steps.map((s) => (
          <li
            key={s.step_id}
            className="flex items-start gap-2 rounded-md bg-slate-50 px-2 py-1.5 text-xs"
          >
            <span className={`tag shrink-0 ${statusStyle[s.status] ?? "bg-slate-100 text-slate-600"}`}>
              {s.step_id} · {s.status}
            </span>
            <div className="min-w-0">
              <div className="font-medium text-slate-700">{s.title}</div>
              <div className="text-slate-500">
                {s.goal}
                {s.suggested_tool && (
                  <span className="ml-1 font-mono text-indigo-600">[{s.suggested_tool}]</span>
                )}
              </div>
              {s.result_summary && (
                <div className="mt-0.5 text-slate-600">↳ {s.result_summary}</div>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

export default function TrajectoryTimeline({ events, streaming, defaultOpen = true }: Props) {
  const [open, setOpen] = useState(defaultOpen);

  const visible = events.filter((e) => !HIDDEN_TYPES.has(e.type));
  if (visible.length === 0) return null;

  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/70">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between px-3 py-2 text-left"
      >
        <span className="flex items-center gap-2 text-xs font-semibold text-slate-600">
          <span>{open ? "▾" : "▸"}</span>
          🧠 推理与执行轨迹
          <span className="tag bg-slate-200 text-slate-600">{visible.length} 步</span>
          {streaming && (
            <span className="tag bg-sky-100 text-sky-700">
              <span className="mr-1 inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-sky-500" />
              实时
            </span>
          )}
        </span>
        <span className="text-[11px] text-slate-400">{open ? "收起" : "展开"}</span>
      </button>

      {open && (
        <ol className="space-y-2 border-t border-slate-200 px-3 py-2.5">
          {visible.map((ev, idx) => {
            const p = ev.payload;
            const time = new Date(ev.timestamp).toLocaleTimeString("zh-CN", { hour12: false });

            if (ev.type === "route_decision") {
              const mode = String(p.mode ?? "");
              const score = typeof p.complexity_score === "number" ? p.complexity_score : 0;
              const rules = Array.isArray(p.matched_rules) ? (p.matched_rules as string[]) : [];
              return (
                <li key={idx} className="rounded-lg border-l-4 border-indigo-400 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-semibold text-slate-700">🎯 路由决策</span>
                    <span
                      className={`tag ${
                        mode === "plan_and_execute"
                          ? "bg-violet-100 text-violet-700"
                          : "bg-sky-100 text-sky-700"
                      }`}
                    >
                      {mode === "plan_and_execute" ? "Plan-and-Execute" : "ReAct"}
                    </span>
                    <span className="tag bg-slate-100 text-slate-600">复杂度 {score.toFixed(2)}</span>
                    {typeof p.max_steps === "number" && (
                      <span className="tag bg-slate-100 text-slate-600">最大步数 {p.max_steps}</span>
                    )}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  {typeof p.reason === "string" && p.reason && (
                    <p className="mt-1 text-slate-600">{p.reason}</p>
                  )}
                  {rules.length > 0 && (
                    <div className="mt-1 flex flex-wrap gap-1">
                      {rules.map((r) => (
                        <span key={r} className="tag bg-indigo-50 font-mono text-indigo-600">
                          {r}
                        </span>
                      ))}
                    </div>
                  )}
                </li>
              );
            }

            if (ev.type === "plan_created" || ev.type === "plan_replanned") {
              const plan = p.plan as ExecutionPlan | undefined;
              if (!plan) return null;
              const replanned = ev.type === "plan_replanned" || plan.plan_version > 1;
              return (
                <li
                  key={idx}
                  className={`rounded-lg border-l-4 bg-white p-2.5 text-xs shadow-sm ${
                    replanned ? "border-amber-400" : "border-violet-400"
                  }`}
                >
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">
                      {replanned ? "🔁 计划重规划" : "🗂️ 执行计划"}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  <PlanView plan={plan} replanned={replanned} />
                </li>
              );
            }

            if (ev.type === "thought") {
              const thought = typeof p.thought === "string" ? p.thought : "";
              const action = typeof p.action === "string" ? p.action : "";
              const finalAnswer = typeof p.final_answer === "string" ? p.final_answer : "";
              if (!thought && !action && !finalAnswer) return null;
              return (
                <li key={idx} className="rounded-lg border-l-4 border-slate-300 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">
                      💭 Thought{typeof p.step === "number" ? ` #${p.step}` : ""}
                    </span>
                    {action && (
                      <span className="tag bg-indigo-50 font-mono text-indigo-600">{action}</span>
                    )}
                    {p.plan_step_id ? (
                      <span className="tag bg-slate-100 text-slate-500">{String(p.plan_step_id)}</span>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  {thought && <p className="mt-1 whitespace-pre-wrap text-slate-600">{thought}</p>}
                  {finalAnswer && (
                    <p className="mt-1 whitespace-pre-wrap text-slate-500">最终答复：{finalAnswer}</p>
                  )}
                </li>
              );
            }

            if (ev.type === "tool_call") {
              return (
                <li key={idx} className="rounded-lg border-l-4 border-sky-400 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">🔧 Action</span>
                    <span className="tag bg-sky-100 font-mono text-sky-700">
                      {String(p.tool ?? "")}
                    </span>
                    {p.plan_step_id ? (
                      <span className="tag bg-slate-100 text-slate-500">{String(p.plan_step_id)}</span>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  <JsonBlock value={p.arguments ?? {}} />
                </li>
              );
            }

            if (ev.type === "tool_outcome") {
              const ok = Boolean(p.ok);
              const errType = p.error_type ? String(p.error_type) : "";
              const isBlocked = errType === "security_blocked";
              return (
                <li
                  key={idx}
                  className={`rounded-lg border-l-4 bg-white p-2.5 text-xs shadow-sm ${
                    ok ? "border-emerald-400" : isBlocked ? "border-rose-500" : "border-amber-400"
                  }`}
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-semibold text-slate-700">👁️ Observation</span>
                    <span className="tag bg-slate-100 font-mono text-slate-600">
                      {String(p.tool ?? "")}
                    </span>
                    <span
                      className={`tag ${
                        ok
                          ? "bg-emerald-100 text-emerald-700"
                          : isBlocked
                            ? "bg-rose-100 text-rose-700"
                            : "bg-amber-100 text-amber-700"
                      }`}
                    >
                      {ok ? "成功" : isBlocked ? "安全拦截" : "失败"}
                    </span>
                    {typeof p.duration_ms === "number" && (
                      <span className="tag bg-slate-100 text-slate-600">{p.duration_ms} ms</span>
                    )}
                    {p.evidence_id ? (
                      <span className="tag bg-indigo-50 font-mono text-indigo-600">
                        {String(p.evidence_id)}
                      </span>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  {p.summary ? (
                    <p className="mt-1 whitespace-pre-wrap text-slate-600">{String(p.summary)}</p>
                  ) : null}
                  {!ok && p.error_message ? (
                    <p className="mt-1 rounded-md bg-rose-50 px-2 py-1 text-rose-700">
                      [{errType || "error"}] {String(p.error_message)}
                    </p>
                  ) : null}
                  {!ok && p.repair_hint ? (
                    <p className="mt-1 rounded-md bg-amber-50 px-2 py-1 text-amber-800">
                      💡 修复建议：{String(p.repair_hint)}
                    </p>
                  ) : null}
                </li>
              );
            }

            if (ev.type === "hitl_required") {
              return (
                <li key={idx} className="rounded-lg border-l-4 border-rose-500 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-rose-700">🛡️ 人工审批请求</span>
                    <span className="tag bg-rose-100 font-mono text-rose-700">
                      {String(p.tool_name ?? "")}
                    </span>
                    {p.risk_level ? (
                      <span className="tag bg-rose-600 text-white">{String(p.risk_level)}</span>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  <p className="mt-1 text-slate-600">{String(p.reason ?? "")}</p>
                </li>
              );
            }

            if (ev.type === "hitl_resolved") {
              const approved = Boolean(p.approved);
              return (
                <li key={idx} className="rounded-lg border-l-4 border-slate-400 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">
                      {approved ? "✅ 人工审批：已批准" : "⛔ 人工审批：已拒绝"}
                    </span>
                    {p.comment ? (
                      <span className="text-slate-500">（{String(p.comment)}）</span>
                    ) : null}
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                </li>
              );
            }

            if (ev.type === "context_compressed") {
              return (
                <li key={idx} className="rounded-lg border-l-4 border-violet-300 bg-white p-2.5 text-xs shadow-sm">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-700">🗜️ 短期记忆压缩</span>
                    <span className="tag bg-violet-50 text-violet-700">
                      {String(p.tokens_before ?? "?")} → {String(p.tokens_after ?? "?")} tokens
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  {p.summary ? (
                    <p className="mt-1 whitespace-pre-wrap text-slate-600">{String(p.summary)}</p>
                  ) : null}
                </li>
              );
            }

            if (ev.type === "error") {
              return (
                <li key={idx} className="rounded-lg border-l-4 border-rose-600 bg-rose-50 p-2.5 text-xs">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-rose-700">⚠️ 错误</span>
                    <span className="tag bg-rose-100 font-mono text-rose-700">
                      {String(p.error_type ?? "error")}
                    </span>
                    <span className="ml-auto font-mono text-[10px] text-slate-400">{time}</span>
                  </div>
                  <p className="mt-1 text-rose-700">{String(p.message ?? "")}</p>
                </li>
              );
            }

            return (
              <li key={idx} className="rounded-lg border-l-4 border-slate-200 bg-white p-2 text-xs text-slate-500">
                <span className="font-mono">{ev.type}</span>
                <span className="ml-auto float-right font-mono text-[10px] text-slate-400">{time}</span>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}