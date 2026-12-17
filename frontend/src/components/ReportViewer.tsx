import { useMemo, useState } from "react";
import type { AnalysisReport, ChartEvidence, TableEvidence } from "../types";

interface Props {
  report: AnalysisReport;
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") {
    if (Number.isInteger(value)) return value.toLocaleString("zh-CN");
    return value.toLocaleString("zh-CN", { maximumFractionDigits: 4 });
  }
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") {
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

function compareValues(a: unknown, b: unknown): number {
  const aNull = a === null || a === undefined;
  const bNull = b === null || b === undefined;
  if (aNull && bNull) return 0;
  if (aNull) return 1;
  if (bNull) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  const na = Number(a);
  const nb = Number(b);
  if (typeof a !== "boolean" && typeof b !== "boolean" && !Number.isNaN(na) && !Number.isNaN(nb)) {
    return na - nb;
  }
  return String(a).localeCompare(String(b), "zh-CN");
}

function SortableTable({ table }: { table: TableEvidence }) {
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  const [expanded, setExpanded] = useState(false);

  const sorted = useMemo(() => {
    if (!sortCol) return table.rows;
    const copy = [...table.rows];
    copy.sort((r1, r2) => {
      const cmp = compareValues(r1[sortCol], r2[sortCol]);
      return sortDir === "asc" ? cmp : -cmp;
    });
    return copy;
  }, [table.rows, sortCol, sortDir]);

  const visibleRows = expanded ? sorted : sorted.slice(0, 20);
  const hiddenCount = sorted.length - visibleRows.length;

  const toggleSort = (col: string) => {
    if (sortCol === col) {
      if (sortDir === "asc") setSortDir("desc");
      else {
        setSortCol(null);
        setSortDir("asc");
      }
    } else {
      setSortCol(col);
      setSortDir("asc");
    }
  };

  return (
    <div className="overflow-hidden rounded-lg border border-slate-200">
      <div className="flex flex-wrap items-center gap-2 bg-slate-50 px-3 py-2">
        <span className="text-sm font-semibold text-slate-700">{table.title}</span>
        <span className="tag bg-indigo-50 font-mono text-indigo-600">{table.evidence_id}</span>
        <span className="tag bg-slate-200 text-slate-600">{table.row_count} 行</span>
        <span className="tag bg-slate-100 font-mono text-slate-500">{table.source_tool}</span>
        <span className="ml-auto text-[11px] text-slate-400">点击列头排序</span>
      </div>
      <div className="max-h-[420px] overflow-auto">
        <table className="min-w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 z-10 bg-white shadow-[inset_0_-1px_0_#e2e8f0]">
            <tr>
              {table.columns.map((col) => (
                <th
                  key={col}
                  onClick={() => toggleSort(col)}
                  className="cursor-pointer select-none whitespace-nowrap px-3 py-2 font-semibold text-slate-600 hover:bg-indigo-50 hover:text-indigo-700"
                  title="点击排序"
                >
                  {col}
                  <span className="ml-1 text-[10px] text-slate-400">
                    {sortCol === col ? (sortDir === "asc" ? "▲" : "▼") : "↕"}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((row, i) => (
              <tr key={i} className="border-t border-slate-100 hover:bg-slate-50">
                {table.columns.map((col) => (
                  <td key={col} className="whitespace-nowrap px-3 py-1.5 text-slate-700">
                    {formatCell(row[col])}
                  </td>
                ))}
              </tr>
            ))}
            {visibleRows.length === 0 && (
              <tr>
                <td colSpan={Math.max(table.columns.length, 1)} className="px-3 py-3 text-center text-slate-400">
                  无数据
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {hiddenCount > 0 && (
        <div className="border-t border-slate-100 bg-slate-50 px-3 py-1.5 text-center">
          <button
            type="button"
            className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
            onClick={() => setExpanded(true)}
          >
            展开全部 {sorted.length} 行（还有 {hiddenCount} 行）
          </button>
        </div>
      )}
    </div>
  );
}

function ChartCard({ chart, onZoom }: { chart: ChartEvidence; onZoom: (c: ChartEvidence) => void }) {
  return (
    <figure className="overflow-hidden rounded-lg border border-slate-200 bg-white">
      <div className="flex flex-wrap items-center gap-2 bg-slate-50 px-3 py-2">
        <span className="text-sm font-semibold text-slate-700">{chart.title}</span>
        <span className="tag bg-indigo-50 font-mono text-indigo-600">{chart.evidence_id}</span>
        <span className="tag bg-slate-200 text-slate-600">{chart.chart_type}</span>
        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
            onClick={() => onZoom(chart)}
          >
            🔍 放大
          </button>
          <a
            href={chart.image_url}
            download
            className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
          >
            ⬇ 下载 PNG
          </a>
        </div>
      </div>
      <button
        type="button"
        className="block w-full cursor-zoom-in bg-white p-2"
        onClick={() => onZoom(chart)}
        title="点击放大查看"
      >
        <img
          src={chart.image_url}
          alt={chart.title}
          className="mx-auto max-h-[460px] w-auto max-w-full rounded"
        />
      </button>
      {chart.description && (
        <figcaption className="border-t border-slate-100 px-3 py-2 text-xs text-slate-500">
          {chart.description}
        </figcaption>
      )}
    </figure>
  );
}

export default function ReportViewer({ report }: Props) {
  const [zoomChart, setZoomChart] = useState<ChartEvidence | null>(null);

  const evidenceLabel: Record<string, string> = {};
  for (const t of report.tables) evidenceLabel[t.evidence_id] = t.title;
  for (const c of report.charts) evidenceLabel[c.evidence_id] = c.title;

  return (
    <div className="space-y-4">
      {/* 文字结论 */}
      <section className="rounded-xl border border-indigo-100 bg-indigo-50/50 p-4">
        <h3 className="mb-1.5 flex items-center gap-1.5 text-sm font-semibold text-indigo-900">
          📝 结论摘要
        </h3>
        <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-700">{report.summary}</p>
      </section>

      {/* 关键发现与证据溯源 */}
      {report.findings.length > 0 && (
        <section>
          <h3 className="mb-2 text-sm font-semibold text-slate-700">🔍 关键发现与证据溯源</h3>
          <ul className="space-y-2">
            {report.findings.map((f, i) => (
              <li key={i} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">
                <p className="text-slate-700">
                  <span className="mr-1 font-semibold text-indigo-600">{i + 1}.</span>
                  {f.claim}
                </p>
                {f.evidence_ids.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                    <span className="text-[11px] text-slate-400">证据：</span>
                    {f.evidence_ids.map((id) => (
                      <span
                        key={id}
                        className="tag border border-indigo-200 bg-indigo-50 font-mono text-indigo-700"
                        title={evidenceLabel[id] ?? id}
                      >
                        {id}
                        {evidenceLabel[id] ? ` · ${evidenceLabel[id]}` : ""}
                      </span>
                    ))}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* 数据表格证据 */}
      {report.tables.length > 0 && (
        <section className="space-y-3">
          <h3 className="text-sm font-semibold text-slate-700">📊 数据表格</h3>
          {report.tables.map((t) => (
            <SortableTable key={t.evidence_id} table={t} />
          ))}
        </section>
      )}

      {/* 图表证据 */}
      {report.charts.length > 0 && (
        <section className="space-y-3">
          <h3 className="text-sm font-semibold text-slate-700">📈 图表</h3>
          <div className="grid gap-3 lg:grid-cols-1 xl:grid-cols-2">
            {report.charts.map((c) => (
              <ChartCard key={c.evidence_id} chart={c} onZoom={setZoomChart} />
            ))}
          </div>
        </section>
      )}

      {/* 局限性说明 */}
      {report.limitations.length > 0 && (
        <section className="rounded-xl border border-amber-200 bg-amber-50 p-3">
          <h3 className="mb-1 text-sm font-semibold text-amber-800">⚠️ 数据局限性与口径说明</h3>
          <ul className="list-inside list-disc space-y-0.5 text-xs text-amber-800">
            {report.limitations.map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        </section>
      )}

      {/* 图表放大灯箱 */}
      {zoomChart && (
        <div
          className="fixed inset-0 z-50 flex flex-col items-center justify-center bg-slate-900/80 p-4"
          onClick={() => setZoomChart(null)}
        >
          <div
            className="flex max-h-full w-full max-w-6xl flex-col overflow-hidden rounded-xl bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-2 border-b border-slate-200 px-4 py-2.5">
              <span className="text-sm font-semibold text-slate-800">{zoomChart.title}</span>
              <span className="tag bg-indigo-50 font-mono text-indigo-600">
                {zoomChart.evidence_id}
              </span>
              <div className="ml-auto flex items-center gap-3">
                <a
                  href={zoomChart.image_url}
                  download
                  className="text-xs font-medium text-indigo-600 hover:text-indigo-800"
                >
                  ⬇ 下载 PNG
                </a>
                <button
                  type="button"
                  className="text-slate-400 hover:text-slate-700"
                  onClick={() => setZoomChart(null)}
                >
                  ✕
                </button>
              </div>
            </div>
            <div className="overflow-auto bg-slate-50 p-4">
              <img
                src={zoomChart.image_url}
                alt={zoomChart.title}
                className="mx-auto max-h-[80vh] w-auto max-w-full"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}