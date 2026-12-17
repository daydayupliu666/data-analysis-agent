import { useRef, useState } from "react";
import type { DatasetInfo } from "../types";
import { loadSampleDataset, uploadCsv } from "../api/client";

interface Props {
  datasets: DatasetInfo[];
  currentDatasetId: string | null;
  onSelect: (datasetId: string) => void;
  onUploaded: (dataset: DatasetInfo) => void;
  onRefresh: () => void;
  onOpenTools: () => void;
}

function formatRatio(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  return `${(v * 100).toFixed(2)}%`;
}

function dtypeColor(dtype: string): string {
  const d = dtype.toLowerCase();
  if (d.includes("int") || d.includes("float") || d.includes("number")) {
    return "bg-sky-50 text-sky-700 border border-sky-200";
  }
  if (d.includes("date") || d.includes("time")) {
    return "bg-violet-50 text-violet-700 border border-violet-200";
  }
  if (d.includes("bool")) {
    return "bg-amber-50 text-amber-700 border border-amber-200";
  }
  return "bg-slate-100 text-slate-600 border border-slate-200";
}

export default function FileUpload({
  datasets,
  currentDatasetId,
  onSelect,
  onUploaded,
  onRefresh,
  onOpenTools,
}: Props) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState<"upload" | "sample" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showPreview, setShowPreview] = useState(false);

  const current = datasets.find((d) => d.dataset_id === currentDatasetId) ?? null;

  const handleFile = async (file: File | undefined | null) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".csv")) {
      setError("仅支持上传 .csv 文件");
      return;
    }
    setError(null);
    setBusy("upload");
    try {
      const ds = await uploadCsv(file);
      onUploaded(ds);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  const handleSample = async () => {
    setError(null);
    setBusy("sample");
    try {
      const ds = await loadSampleDataset();
      onUploaded(ds);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const previewRows = current?.profile.preview?.slice(0, 5) ?? [];
  const previewCols = current?.profile.columns.map((c) => c.name) ?? [];

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">数据源</h2>
        <button
          type="button"
          className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
          onClick={onRefresh}
        >
          刷新
        </button>
      </div>

      {/* 拖拽上传区 */}
      <div
        role="button"
        tabIndex={0}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") inputRef.current?.click();
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void handleFile(e.dataTransfer.files?.[0]);
        }}
        className={`cursor-pointer rounded-xl border-2 border-dashed p-4 text-center transition-colors ${
          dragging
            ? "border-indigo-500 bg-indigo-50"
            : "border-slate-300 bg-slate-50 hover:border-indigo-400 hover:bg-indigo-50/40"
        }`}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".csv,text/csv"
          className="hidden"
          onChange={(e) => void handleFile(e.target.files?.[0])}
        />
        <div className="text-2xl">📄</div>
        {busy === "upload" ? (
          <p className="mt-1 text-sm text-indigo-600">正在上传并解析…</p>
        ) : (
          <>
            <p className="mt-1 text-sm font-medium text-slate-700">拖拽 CSV 到此处，或点击上传</p>
            <p className="mt-0.5 text-xs text-slate-400">支持 UTF-8 / GBK 自动识别</p>
          </>
        )}
      </div>

      <button
        type="button"
        className="btn-ghost w-full"
        disabled={busy !== null}
        onClick={() => void handleSample()}
      >
        {busy === "sample" ? "正在生成 2,912 行示例数据…" : "⚡ 一键加载 2,912 行示例数据集"}
      </button>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      {/* 数据集切换 */}
      {datasets.length > 0 && (
        <div>
          <label className="mb-1 block text-xs font-medium text-slate-500">当前数据集</label>
          <select
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-700 outline-none focus:border-indigo-500"
            value={currentDatasetId ?? ""}
            onChange={(e) => onSelect(e.target.value)}
          >
            {datasets.map((d) => (
              <option key={d.dataset_id} value={d.dataset_id}>
                {d.filename} · {d.row_count.toLocaleString()} 行
              </option>
            ))}
          </select>
        </div>
      )}

      {/* 数据画像卡片 */}
      {current && (
        <div className="card space-y-3 p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold text-slate-800" title={current.filename}>
                {current.filename}
              </p>
              <p className="truncate font-mono text-[11px] text-slate-400">{current.table_name}</p>
            </div>
            <span className="tag shrink-0 bg-slate-100 text-slate-600">
              {current.encoding ?? "utf-8"}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-2 text-center">
            <div className="rounded-lg bg-slate-50 py-2">
              <div className="text-base font-semibold text-slate-800">
                {current.row_count.toLocaleString()}
              </div>
              <div className="text-[11px] text-slate-500">行数</div>
            </div>
            <div className="rounded-lg bg-slate-50 py-2">
              <div className="text-base font-semibold text-slate-800">{current.col_count}</div>
              <div className="text-[11px] text-slate-500">列数</div>
            </div>
            <div className="rounded-lg bg-slate-50 py-2">
              <div className="text-base font-semibold text-slate-800">
                {formatRatio(current.profile.missing_ratio)}
              </div>
              <div className="text-[11px] text-slate-500">缺失率</div>
            </div>
          </div>

          <div>
            <p className="mb-1.5 text-xs font-medium text-slate-500">字段类型</p>
            <div className="flex flex-wrap gap-1.5">
              {current.profile.columns.map((c) => (
                <span
                  key={c.name}
                  className={`tag ${dtypeColor(c.dtype)}`}
                  title={`${c.name}: ${c.dtype}，缺失 ${formatRatio(c.null_ratio)}`}
                >
                  {c.name}
                  <span className="ml-1 opacity-60">{c.dtype}</span>
                </span>
              ))}
            </div>
          </div>

          <button
            type="button"
            className="btn-ghost w-full text-xs"
            onClick={() => setShowPreview(true)}
          >
            👀 预览前 5 行数据
          </button>
        </div>
      )}

      <button type="button" className="btn-ghost w-full text-xs" onClick={onOpenTools}>
        🧰 已注册工具清单
      </button>

      {/* 前 5 行预览弹窗 */}
      {showPreview && current && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => setShowPreview(false)}
        >
          <div
            className="card max-h-[80vh] w-full max-w-4xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <h3 className="text-sm font-semibold text-slate-800">
                数据预览 · {current.filename}（前 {previewRows.length} 行）
              </h3>
              <button
                type="button"
                className="text-slate-400 hover:text-slate-700"
                onClick={() => setShowPreview(false)}
              >
                ✕
              </button>
            </div>
            <div className="max-h-[65vh] overflow-auto p-4">
              <table className="min-w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50">
                    {previewCols.map((col) => (
                      <th key={col} className="whitespace-nowrap px-2.5 py-2 font-semibold text-slate-600">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {previewRows.map((row, i) => (
                    <tr key={i} className="border-b border-slate-100 hover:bg-slate-50">
                      {previewCols.map((col) => (
                        <td key={col} className="whitespace-nowrap px-2.5 py-1.5 text-slate-700">
                          {row[col] === null || row[col] === undefined ? (
                            <span className="italic text-slate-300">null</span>
                          ) : (
                            String(row[col])
                          )}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}