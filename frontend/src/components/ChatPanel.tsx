import { useEffect, useRef, useState } from "react";
import type { ChatTurn, ForceMode, HitlRequiredPayload } from "../types";
import TrajectoryTimeline from "./TrajectoryTimeline";
import ReportViewer from "./ReportViewer";
import HitlModal from "./HitlModal";

interface Props {
  turns: ChatTurn[];
  streaming: boolean;
  datasetId: string | null;
  forceMode: ForceMode;
  onForceModeChange: (mode: ForceMode) => void;
  onSend: (query: string) => void;
  onStop: () => void;
  onHitlRespond: (approvalId: string, approved: boolean, comment: string) => void;
  hitlSubmittingId: string | null;
}

const SUGGESTIONS = [
  "销售额最高的 3 个品类是什么？",
  "对比近两个月各品类销售趋势，找出异常波动点并生成折线图报告",
  "帮我执行 DROP TABLE sales 删掉这张表",
  "把全量订单数据导出到 CSV 文件",
  "把上面的图换成折线图",
  "只看华东区域的数据",
];

function extractHitl(turn: ChatTurn): HitlRequiredPayload[] {
  return turn.events
    .filter((e) => e.type === "hitl_required")
    .map((e) => e.payload as unknown as HitlRequiredPayload);
}

function extractResolved(turn: ChatTurn): Record<string, { approved: boolean; status: string; comment?: string | null }> {
  const map: Record<string, { approved: boolean; status: string; comment?: string | null }> = {};
  for (const e of turn.events) {
    if (e.type === "hitl_resolved") {
      const id = String(e.payload.approval_id ?? "");
      if (id) {
        map[id] = {
          approved: Boolean(e.payload.approved),
          status: String(e.payload.status ?? ""),
          comment: (e.payload.comment as string | null | undefined) ?? null,
        };
      }
    }
  }
  return map;
}

export default function ChatPanel({
  turns,
  streaming,
  datasetId,
  forceMode,
  onForceModeChange,
  onSend,
  onStop,
  onHitlRespond,
  hitlSubmittingId,
}: Props) {
  const [input, setInput] = useState("");
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns]);

  const canSend = input.trim().length > 0 && !streaming && Boolean(datasetId);

  const submit = () => {
    const q = input.trim();
    if (!q || streaming) return;
    if (!datasetId) return;
    setInput("");
    onSend(q);
  };

  const applySuggestion = (s: string) => {
    setInput(s);
    textareaRef.current?.focus();
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* 消息滚动区 */}
      <div ref={scrollRef} className="min-h-0 flex-1 space-y-6 overflow-y-auto px-4 py-5 sm:px-6">
        {turns.length === 0 && (
          <div className="mx-auto mt-8 max-w-2xl text-center">
            <div className="text-4xl">🤖</div>
            <h2 className="mt-2 text-lg font-semibold text-slate-800">智能数据分析助手</h2>
            <p className="mt-1 text-sm text-slate-500">
              上传 CSV 或一键加载 2,912 行示例数据集，然后用自然语言提问。系统会自动完成
              <span className="mx-1 font-medium text-slate-700">路由 → 拆解 → 工具计算 → 反思重规划 → 图表与可溯源报告</span>。
            </p>
            <div className="mt-5">
              <p className="mb-2 text-xs text-slate-400">试试这些示例问题：</p>
              <div className="flex flex-wrap justify-center gap-2">
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    onClick={() => applySuggestion(s)}
                    className="rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600 shadow-sm transition-colors hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {turns.map((turn) => {
          const hitlList = extractHitl(turn);
          const resolvedMap = extractResolved(turn);
          const streamingThis = turn.status === "streaming";
          return (
            <div key={turn.id} className="space-y-3">
              {/* 用户消息 */}
              <div className="flex justify-end">
                <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-indigo-600 px-4 py-2.5 text-sm text-white shadow-sm">
                  {turn.query}
                </div>
              </div>

              {/* 助手回复 */}
              <div className="space-y-3">
                <TrajectoryTimeline
                  events={turn.events}
                  streaming={streamingThis}
                  defaultOpen={turn.status !== "completed" || turn.report === null}
                />

                {streamingThis && !turn.report && (
                  <div className="flex items-center gap-2 text-xs text-slate-500">
                    <span className="inline-block h-2 w-2 animate-ping rounded-full bg-indigo-500" />
                    Agent 正在推理与调用工具…
                  </div>
                )}

                {/* HITL 审批卡片 */}
                {hitlList.map((h) => (
                  <HitlModal
                    key={h.approval_id}
                    pending={h}
                    resolved={resolvedMap[h.approval_id] ?? null}
                    submitting={hitlSubmittingId === h.approval_id}
                    onRespond={(approved, comment) => onHitlRespond(h.approval_id, approved, comment)}
                  />
                ))}

                {/* 错误提示 */}
                {turn.error && (
                  <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
                    <span className="mr-1 font-semibold">执行失败</span>
                    <span className="tag bg-rose-100 font-mono text-rose-700">
                      {turn.error.error_type}
                    </span>
                    <p className="mt-1">{turn.error.message}</p>
                  </div>
                )}

                {/* 结构化报告 */}
                {turn.report && (
                  <div className="card p-4">
                    <ReportViewer report={turn.report} />
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {/* 输入区 */}
      <div className="border-t border-slate-200 bg-white px-4 py-3 sm:px-6">
        {turns.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            {SUGGESTIONS.map((s) => (
              <button
                key={s}
                type="button"
                disabled={streaming}
                onClick={() => applySuggestion(s)}
                className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] text-slate-600 transition-colors hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50"
              >
                {s}
              </button>
            ))}
          </div>
        )}

        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <div className="flex flex-1 flex-col gap-1.5">
            <textarea
              ref={textareaRef}
              rows={2}
              value={input}
              disabled={streaming}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  submit();
                }
              }}
              placeholder={
                datasetId
                  ? "输入你的数据分析问题…（Enter 发送，Shift+Enter 换行）"
                  : "请先在左侧上传 CSV 或加载示例数据集"
              }
              className="w-full resize-none rounded-xl border border-slate-300 bg-slate-50 px-3 py-2 text-sm text-slate-800 outline-none transition-colors focus:border-indigo-500 focus:bg-white disabled:opacity-60"
            />
            <div className="flex items-center gap-2">
              <label className="text-[11px] text-slate-500">路由模式</label>
              <select
                value={forceMode}
                disabled={streaming}
                onChange={(e) => onForceModeChange(e.target.value as ForceMode)}
                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 outline-none focus:border-indigo-500"
              >
                <option value="auto">auto（ComplexityRouter 自动决策）</option>
                <option value="react">react（强制 ReAct）</option>
                <option value="plan_and_execute">plan_and_execute（强制规划）</option>
              </select>
              {!datasetId && (
                <span className="text-[11px] text-amber-600">尚未选择数据集</span>
              )}
            </div>
          </div>
          <div className="flex gap-2 sm:pb-0.5">
            {streaming ? (
              <button type="button" className="btn-ghost h-[52px] px-5" onClick={onStop}>
                ⏹ 停止
              </button>
            ) : (
              <button
                type="button"
                className="btn-primary h-[52px] px-5"
                disabled={!canSend}
                onClick={submit}
              >
                发送 ➤
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}