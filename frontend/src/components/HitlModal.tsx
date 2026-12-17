import { useState } from "react";
import type { HitlRequiredPayload } from "../types";

interface Props {
  pending: HitlRequiredPayload;
  resolved?: { approved: boolean; status: string; comment?: string | null } | null;
  submitting: boolean;
  onRespond: (approved: boolean, comment: string) => void;
}

const RISK_LABEL: Record<string, string> = {
  low: "低风险",
  medium: "中风险",
  high: "高风险",
};

export default function HitlModal({ pending, resolved, submitting, onRespond }: Props) {
  const [comment, setComment] = useState("");
  const risk = pending.risk_level;
  const riskClass =
    risk === "high"
      ? "bg-rose-600 text-white"
      : risk === "medium"
        ? "bg-amber-500 text-white"
        : "bg-slate-500 text-white";

  if (resolved) {
    return (
      <div
        className={`rounded-xl border p-4 ${
          resolved.approved
            ? "border-emerald-200 bg-emerald-50"
            : "border-rose-200 bg-rose-50"
        }`}
      >
        <div className="flex items-center gap-2 text-sm font-semibold">
          <span>{resolved.approved ? "✅ 已批准执行" : "⛔ 已拒绝执行"}</span>
          <span className="tag bg-white/70 font-mono text-slate-600">{pending.tool_name}</span>
        </div>
        {resolved.comment && (
          <p className="mt-1 text-xs text-slate-600">审批意见：{resolved.comment}</p>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-xl border-2 border-rose-300 bg-rose-50/70 p-4 shadow-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-bold text-rose-800">🛡️ 人工审批（Human-in-the-Loop）</span>
        <span className="tag bg-rose-100 font-mono text-rose-700">{pending.tool_name}</span>
        <span className={`tag ${riskClass}`}>{RISK_LABEL[risk] ?? risk}</span>
        <span className="ml-auto text-[11px] text-rose-500">
          将在 {pending.timeout_sec}s 后超时自动拒绝
        </span>
      </div>

      <p className="mt-2 text-sm text-slate-700">
        <span className="font-medium">审批原因：</span>
        {pending.reason}
      </p>

      <div className="mt-2">
        <p className="mb-1 text-xs font-medium text-slate-500">待审批操作参数</p>
        <pre className="code-block max-h-48 whitespace-pre-wrap break-all">
          {JSON.stringify(pending.arguments, null, 2)}
        </pre>
      </div>

      <div className="mt-3">
        <label className="mb-1 block text-xs font-medium text-slate-500">审批意见（可选）</label>
        <input
          type="text"
          className="w-full rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-rose-400"
          placeholder="例如：批准导出 / 仅允许导出前 100 行"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          disabled={submitting}
        />
      </div>

      <div className="mt-3 flex gap-2">
        <button
          type="button"
          className="btn-success flex-1"
          disabled={submitting}
          onClick={() => onRespond(true, comment)}
        >
          {submitting ? "提交中…" : "批准执行"}
        </button>
        <button
          type="button"
          className="btn-danger flex-1"
          disabled={submitting}
          onClick={() => onRespond(false, comment)}
        >
          {submitting ? "提交中…" : "拒绝"}
        </button>
      </div>
    </div>
  );
}