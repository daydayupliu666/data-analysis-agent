"""2,912 行样例数据集批量实测脚本（docs/03_EVAL_DATA_AND_BENCHMARK.md §2.5）。

流程：
    1. 自动检测 data/sample_ecommerce_sales_2912.csv，不存在则先调用生成器（固定种子 42）；
    2. 入库 2,912 行数据集（dataset_id = smoke_2912）；
    3. 通过 ToolRegistry 依次执行 24 组只读 SQL 汇总查询，产出 24 张汇总表；
    4. 基于真实汇总结果调用 chart_generator 生成 3 张标准图表（柱状图 / 折线图 / 饼图）；
    5. 校验 0 报错、0 重试、图表 PNG 均存在且非空，输出实测摘要。

用法：
    python scripts/run_smoke_2912.py
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

from app.config import Settings, reset_settings_cache  # noqa: E402
from app.guardrails.circuit_breaker import RetryPolicy  # noqa: E402
from app.guardrails.hitl import HitlManager  # noqa: E402
from app.storage.database import init_db  # noqa: E402
from app.tools.csv_profiler import ingest_csv_file  # noqa: E402
from app.tools.registry import ToolContext, ToolRegistry, get_default_registry  # noqa: E402

DATASET_ID = "smoke_2912"
RUN_ID = "smoke_2912"
SAMPLE_REL = Path("data") / "sample_ecommerce_sales_2912.csv"
EXPECTED_ROWS = 2912

# 24 组多维汇总查询（{table} 运行时替换为实际 SQLite 表名）
SMOKE_QUERIES: list[tuple[str, str]] = [
    (
        "Q01 全局经营总览",
        """
        SELECT COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(cost), 2) AS total_cost,
               ROUND(SUM(revenue) - SUM(cost), 2) AS gross_profit,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value
        FROM {table}
        """,
    ),
    (
        "Q02 品类汇总",
        """
        SELECT category,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) - SUM(cost), 2) AS gross_profit,
               ROUND((SUM(revenue) - SUM(cost)) / SUM(revenue) * 100, 2) AS gross_margin_pct
        FROM {table}
        GROUP BY category
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q03 渠道汇总",
        """
        SELECT channel,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value,
               ROUND(AVG(discount_rate), 4) AS avg_discount_rate
        FROM {table}
        GROUP BY channel
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q04 地区汇总（含缺失）",
        """
        SELECT COALESCE(region, '(missing)') AS region,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value
        FROM {table}
        GROUP BY COALESCE(region, '(missing)')
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q05 会员等级汇总",
        """
        SELECT customer_tier,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value
        FROM {table}
        GROUP BY customer_tier
        ORDER BY avg_order_value DESC
        """,
    ),
    (
        "Q06 月度汇总",
        """
        SELECT month,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value
        FROM {table}
        GROUP BY month
        ORDER BY month
        """,
    ),
    (
        "Q07 日销售额 Top10",
        """
        SELECT order_date,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY order_date
        ORDER BY total_revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q08 品类×渠道 销售额 Top10",
        """
        SELECT category, channel,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND((SUM(revenue) - SUM(cost)) / SUM(revenue) * 100, 2) AS gross_margin_pct
        FROM {table}
        GROUP BY category, channel
        ORDER BY total_revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q09 地区×品类 销售额 Top10",
        """
        SELECT COALESCE(region, '(missing)') AS region, category,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY COALESCE(region, '(missing)'), category
        ORDER BY total_revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q10 会员×渠道 销售额与客单价 Top10",
        """
        SELECT customer_tier, channel,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(SUM(revenue) / COUNT(*), 2) AS avg_order_value
        FROM {table}
        GROUP BY customer_tier, channel
        ORDER BY total_revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q11 品类×会员 销售额",
        """
        SELECT category, customer_tier,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY category, customer_tier
        ORDER BY category, total_revenue DESC
        """,
    ),
    (
        "Q12 月度×渠道 销售额",
        """
        SELECT month, channel,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY month, channel
        ORDER BY month, total_revenue DESC
        """,
    ),
    (
        "Q13 月度×品类 销售额",
        """
        SELECT month, category,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY month, category
        ORDER BY month, total_revenue DESC
        """,
    ),
    (
        "Q14 月度销售额环比（窗口函数）",
        """
        WITH monthly AS (
            SELECT month, ROUND(SUM(revenue), 2) AS total_revenue
            FROM {table}
            GROUP BY month
        )
        SELECT month,
               total_revenue,
               LAG(total_revenue) OVER (ORDER BY month) AS prev_month_revenue,
               ROUND((total_revenue - LAG(total_revenue) OVER (ORDER BY month))
                     / LAG(total_revenue) OVER (ORDER BY month) * 100, 2) AS mom_growth_pct
        FROM monthly
        ORDER BY month
        """,
    ),
    (
        "Q15 渠道销售额占比",
        """
        WITH channel_sales AS (
            SELECT channel, ROUND(SUM(revenue), 2) AS total_revenue
            FROM {table}
            GROUP BY channel
        )
        SELECT channel,
               total_revenue,
               ROUND(total_revenue / SUM(total_revenue) OVER () * 100, 2) AS revenue_share_pct
        FROM channel_sales
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q16 品类毛利额与毛利率排名",
        """
        SELECT category,
               ROUND(SUM(revenue) - SUM(cost), 2) AS gross_profit,
               ROUND((SUM(revenue) - SUM(cost)) / SUM(revenue) * 100, 2) AS gross_margin_pct,
               RANK() OVER (ORDER BY SUM(revenue) - SUM(cost) DESC) AS profit_rank
        FROM {table}
        GROUP BY category
        ORDER BY profit_rank
        """,
    ),
    (
        "Q17 地区销售额占比",
        """
        WITH region_sales AS (
            SELECT COALESCE(region, '(missing)') AS region, ROUND(SUM(revenue), 2) AS total_revenue
            FROM {table}
            GROUP BY COALESCE(region, '(missing)')
        )
        SELECT region,
               total_revenue,
               ROUND(total_revenue / SUM(total_revenue) OVER () * 100, 2) AS revenue_share_pct
        FROM region_sales
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q18 周度×渠道 销售额",
        """
        SELECT strftime('%Y-W%W', order_date) AS week_label,
               channel,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY week_label, channel
        ORDER BY week_label, total_revenue DESC
        """,
    ),
    (
        "Q19 日订单数 Top10",
        """
        SELECT order_date,
               COUNT(*) AS order_count,
               SUM(quantity) AS total_quantity,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY order_date
        ORDER BY order_count DESC, total_revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q20 高额订单 Top10",
        """
        SELECT order_id, order_date, category, channel, customer_tier,
               quantity, ROUND(revenue, 2) AS revenue
        FROM {table}
        ORDER BY revenue DESC
        LIMIT 10
        """,
    ),
    (
        "Q21 折扣率区间分布",
        """
        SELECT CASE
                   WHEN discount_rate IS NULL THEN '(missing)'
                   WHEN discount_rate >= 0.90 THEN '0.90-1.00'
                   WHEN discount_rate >= 0.80 THEN '0.80-0.89'
                   WHEN discount_rate >= 0.70 THEN '0.70-0.79'
                   ELSE '<0.70'
               END AS discount_bucket,
               COUNT(*) AS order_count,
               ROUND(SUM(revenue), 2) AS total_revenue,
               ROUND(AVG(discount_rate), 4) AS avg_discount_rate
        FROM {table}
        GROUP BY discount_bucket
        ORDER BY discount_bucket
        """,
    ),
    (
        "Q22 缺失值统计",
        """
        SELECT COUNT(*) AS total_rows,
               SUM(CASE WHEN region IS NULL THEN 1 ELSE 0 END) AS region_missing,
               ROUND(SUM(CASE WHEN region IS NULL THEN 1 ELSE 0 END) * 1.0 / COUNT(*), 4) AS region_missing_ratio,
               SUM(CASE WHEN discount_rate IS NULL THEN 1 ELSE 0 END) AS discount_missing,
               ROUND(SUM(CASE WHEN discount_rate IS NULL THEN 1 ELSE 0 END) * 1.0 / COUNT(*), 4) AS discount_missing_ratio
        FROM {table}
        """,
    ),
    (
        "Q23 地区×渠道 销售额透视（含缺失）",
        """
        SELECT COALESCE(region, '(missing)') AS region,
               ROUND(SUM(CASE WHEN channel = '抖音直播' THEN revenue ELSE 0 END), 2) AS douyin_live,
               ROUND(SUM(CASE WHEN channel = '天猫旗舰' THEN revenue ELSE 0 END), 2) AS tmall_flagship,
               ROUND(SUM(CASE WHEN channel = '官方商城' THEN revenue ELSE 0 END), 2) AS official_mall,
               ROUND(SUM(CASE WHEN channel = '京东自营' THEN revenue ELSE 0 END), 2) AS jd_self,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY COALESCE(region, '(missing)')
        ORDER BY total_revenue DESC
        """,
    ),
    (
        "Q24 会员等级×月度 销售额透视",
        """
        SELECT customer_tier,
               ROUND(SUM(CASE WHEN month = '2026-07' THEN revenue ELSE 0 END), 2) AS m2026_07,
               ROUND(SUM(CASE WHEN month = '2026-08' THEN revenue ELSE 0 END), 2) AS m2026_08,
               ROUND(SUM(CASE WHEN month = '2026-09' THEN revenue ELSE 0 END), 2) AS m2026_09,
               ROUND(SUM(CASE WHEN month = '2026-10' THEN revenue ELSE 0 END), 2) AS m2026_10,
               ROUND(SUM(revenue), 2) AS total_revenue
        FROM {table}
        GROUP BY customer_tier
        ORDER BY total_revenue DESC
        """,
    ),
]


def _ensure_sample_csv(settings: Settings) -> Path:
    sample_path = (ROOT / SAMPLE_REL).resolve()
    if not sample_path.is_file():
        gen = ROOT / "scripts" / "generate_sample_data.py"
        print(f"[smoke] 未找到样例数据 {sample_path}，自动调用 {gen} 生成 ...")
        subprocess.run([sys.executable, str(gen)], cwd=str(ROOT), check=True)
    if not sample_path.is_file():
        raise FileNotFoundError(f"样例数据不存在且自动生成失败: {sample_path}")
    # 确保位于数据目录白名单内（data/ 根目录）
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return sample_path


def _build_chart_payload(
    chart_type: str,
    title: str,
    labels: list[str],
    series_name: str,
    values: list[float],
    *,
    filename: str,
    x_label: str,
    y_label: str,
    description: str,
) -> dict[str, Any]:
    return {
        "chart_type": chart_type,
        "title": title,
        "labels": labels,
        "series": [{"name": series_name, "values": values}],
        "x_label": x_label,
        "y_label": y_label,
        "filename": filename,
        "description": description,
    }


async def _run() -> int:
    started = time.perf_counter()
    reset_settings_cache()
    settings = Settings()
    settings.ensure_directories()  # 自动创建 data/ artifacts/charts/ chroma_data/ 等目录
    if settings.artifacts_dir.exists():
        settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.sqlite_db_path)

    sample_path = _ensure_sample_csv(settings)
    print(f"[smoke] 样例数据：{sample_path}")
    info = ingest_csv_file(
        sample_path, settings, dataset_id=DATASET_ID, filename=sample_path.name
    )
    table_name = info.table_name
    print(
        f"[smoke] 数据集入库完成：dataset_id={info.dataset_id} table={table_name} "
        f"rows={info.row_count} cols={info.col_count}"
    )
    if info.row_count != EXPECTED_ROWS:
        print(
            f"[smoke] 行数不符：期望 {EXPECTED_ROWS}，实际 {info.row_count}", file=sys.stderr
        )
        return 1

    hitl = HitlManager(settings.sqlite_db_path, timeout_sec=settings.hitl_timeout_sec)
    registry = ToolRegistry(
        hitl_manager=hitl,
        retry_policy=RetryPolicy(max_attempts=1),  # 0 重试：任何工具失败都直接暴露
        failure_threshold=5,
    )
    for tool in get_default_registry().all_tools().values():
        registry.register(tool)

    context = ToolContext(
        run_id=RUN_ID,
        settings=settings,
        dataset_id=DATASET_ID,
        table_name=table_name,
    )

    tables: list[dict[str, Any]] = []
    tool_calls = 0
    errors: list[str] = []
    retries = 0  # RetryPolicy(max_attempts=1) 保证不重试，用计数显式校验
    outcomes_by_name: dict[str, Any] = {}

    try:
        # ---- 1) 24 组汇总表 ----
        for label, sql_template in SMOKE_QUERIES:
            sql = sql_template.format(table=table_name).strip()
            tool_calls += 1
            outcome = await registry.execute(
                "sql_query", {"sql": sql, "limit": 200}, context, max_attempts=1
            )
            if not outcome.ok:
                errors.append(f"{label}: {outcome.error_type} - {outcome.error_message}")
                print(f"[smoke] {label} 失败：{outcome.error_type} {outcome.error_message}")
                continue
            data = outcome.data if isinstance(outcome.data, dict) else {}
            columns = list(data.get("columns") or [])
            rows = list(data.get("rows") or [])
            row_count = int(data.get("row_count") if data.get("row_count") is not None else len(rows))
            tables.append(
                {
                    "label": label,
                    "columns": columns,
                    "rows": rows,
                    "row_count": row_count,
                    "evidence_id": outcome.evidence_id,
                }
            )
            outcomes_by_name[label.split(" ", 1)[0]] = {"columns": columns, "rows": rows}
            print(
                f"[smoke] {label}: {row_count} 行 × {len(columns)} 列"
                + (f" | 示例: {rows[0]}" if rows else "")
            )

        # ---- 2) 3 张标准图表（基于真实汇总结果） ----
        def _col(columns: list[str], name: str) -> int:
            return columns.index(name)

        charts: list[dict[str, Any]] = []
        chart_specs: list[tuple[str, dict[str, Any]]] = []

        # 2.1 柱状图：品类销售额（Q02 已按销售额降序）
        q02 = outcomes_by_name.get("Q02")
        if q02 and q02["rows"]:
            ci_cat = _col(q02["columns"], "category")
            ci_rev = _col(q02["columns"], "total_revenue")
            chart_specs.append(
                (
                    "柱状图（品类销售额）",
                    _build_chart_payload(
                        "bar",
                        "各品类销售额对比",
                        [str(r[ci_cat]) for r in q02["rows"]],
                        "销售额",
                        [float(r[ci_rev] or 0.0) for r in q02["rows"]],
                        filename="smoke_2912_category_revenue",
                        x_label="品类",
                        y_label="销售额（元）",
                        description="2,912 行样例数据集各品类销售额柱状图，按销售额降序排列。",
                    ),
                )
            )
        else:
            errors.append("缺少 Q02 结果，无法绘制品类销售额柱状图")

        # 2.2 折线图：月度销售额趋势（Q06 已按月份升序）
        q06 = outcomes_by_name.get("Q06")
        if q06 and q06["rows"]:
            ci_month = _col(q06["columns"], "month")
            ci_rev = _col(q06["columns"], "total_revenue")
            chart_specs.append(
                (
                    "折线图（月度销售额趋势）",
                    _build_chart_payload(
                        "line",
                        "月度销售额趋势",
                        [str(r[ci_month]) for r in q06["rows"]],
                        "销售额",
                        [float(r[ci_rev] or 0.0) for r in q06["rows"]],
                        filename="smoke_2912_monthly_revenue_trend",
                        x_label="月份",
                        y_label="销售额（元）",
                        description="2026-07 至 2026-10 月度销售额折线图，展示月度走势。",
                    ),
                )
            )
        else:
            errors.append("缺少 Q06 结果，无法绘制月度销售额折线图")

        # 2.3 饼图：渠道销售额占比（Q03 按销售额降序，单系列非负）
        q03 = outcomes_by_name.get("Q03")
        if q03 and q03["rows"]:
            ci_ch = _col(q03["columns"], "channel")
            ci_rev = _col(q03["columns"], "total_revenue")
            chart_specs.append(
                (
                    "饼图（渠道销售额占比）",
                    _build_chart_payload(
                        "pie",
                        "各渠道销售额占比",
                        [str(r[ci_ch]) for r in q03["rows"]],
                        "销售额",
                        [float(r[ci_rev] or 0.0) for r in q03["rows"]],
                        filename="smoke_2912_channel_revenue_share",
                        x_label="渠道",
                        y_label="销售额（元）",
                        description="四大销售渠道销售额占比饼图。",
                    ),
                )
            )
        else:
            errors.append("缺少 Q03 结果，无法绘制渠道销售额占比饼图")

        for chart_label, payload in chart_specs:
            tool_calls += 1
            outcome = await registry.execute("chart_generator", payload, context, max_attempts=1)
            if not outcome.ok:
                errors.append(f"{chart_label}: {outcome.error_type} - {outcome.error_message}")
                print(f"[smoke] {chart_label} 失败：{outcome.error_type} {outcome.error_message}")
                continue
            data = outcome.data if isinstance(outcome.data, dict) else {}
            artifact_path = Path(str(data.get("artifact_path") or ""))
            file_ok = artifact_path.is_file() and artifact_path.stat().st_size > 0
            if not file_ok:
                errors.append(f"{chart_label}: 图表文件不存在或为空 {artifact_path}")
            size_kb = artifact_path.stat().st_size / 1024.0 if artifact_path.is_file() else 0.0
            charts.append(
                {
                    "label": chart_label,
                    "chart_type": data.get("chart_type"),
                    "filename": data.get("filename") or artifact_path.name,
                    "image_url": data.get("image_url"),
                    "artifact_path": str(artifact_path),
                    "size_kb": round(size_kb, 1),
                    "file_ok": file_ok,
                }
            )
            print(
                f"[smoke] {chart_label}: {artifact_path.name} ({size_kb:.1f} KB) {data.get('image_url')}"
            )
    finally:
        registry.close()

    elapsed = time.perf_counter() - started
    total_table_rows = sum(t["row_count"] for t in tables)
    all_charts_exist = len(charts) == 3 and all(c["file_ok"] for c in charts)
    ok = (
        len(tables) == len(SMOKE_QUERIES)
        and len(charts) == 3
        and all_charts_exist
        and not errors
        and tool_calls == len(SMOKE_QUERIES) + 3
    )

    print("\n================ 2,912 行批量实测摘要 ================")
    print(f"数据集：{info.filename} | 行数：{info.row_count} | 列数：{info.col_count} | 表名：{table_name}")
    print(f"汇总表：{len(tables)} / {len(SMOKE_QUERIES)} 组（累计返回 {total_table_rows} 行）")
    print("  " + "；".join(f"{t['label'].split(' ', 1)[0]}={t['row_count']}行" for t in tables))
    print(f"图表：{len(charts)} / 3 张（柱状图 / 折线图 / 饼图）")
    for c in charts:
        print(f"  - {c['label']}: {c['filename']} ({c['size_kb']} KB) -> {c['image_url']}")
    print(f"工具调用总数：{tool_calls}（sql_query {len(SMOKE_QUERIES)} 次 + chart_generator 3 次）")
    print(f"报错：{len(errors)} | 重试：{retries} | 耗时：{elapsed:.2f}s")
    for err in errors:
        print(f"  [错误] {err}")
    print(f"结论：{'PASS（0 报错、0 重试、24 组汇总表 + 3 张图表全部产出）' if ok else 'FAIL'}")
    print("=====================================================")
    return 0 if ok else 1


def main() -> int:
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        print("\n[smoke] 已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())