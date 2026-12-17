"""Milestone 4：ComplexityRouter 可解释复杂度路由器测试。"""

from __future__ import annotations

import pytest

from app.agent.router import ComplexityRouter

BENCHMARK_QUERIES: list[tuple[str, str, str]] = [
    # (category, expected_mode, query)
    ("simple_stat", "react", "销售额最高的 3 个品类是什么？"),
    ("simple_stat", "react", "计算全量订单总销售额与平均客单价"),
    ("simple_stat", "react", "统计各区域的订单数量排名"),
    ("simple_stat", "react", "哪个渠道的销售额最高？"),
    ("simple_stat", "react", "各客户等级的平均订单金额是多少？"),
    ("simple_stat", "react", "10 月的总订单量和总销售额分别是多少？"),
    ("simple_stat", "react", "销量最高的 5 个商品品类（按数量）是什么？"),
    ("simple_stat", "react", "平均折扣率是多少？"),
    ("multi_dim", "plan_and_execute", "按品类和渠道交叉统计销售额与毛利率，找出高毛利组合"),
    ("multi_dim", "plan_and_execute", "分析不同会员等级的客单价差异并生成柱状图"),
    ("multi_dim", "plan_and_execute", "按区域与品类做交叉分析，比较销售额并找出表现最好与最差的组合"),
    ("multi_dim", "plan_and_execute", "按渠道和客户等级分层统计平均客单价与订单量，并找出高价值客户群体"),
    ("multi_dim", "plan_and_execute", "分析各品类销售额与成本的相关性，并给出结论报告"),
    ("multi_dim", "plan_and_execute", "按月份和渠道拆解销售额贡献，并生成分组柱状对比图"),
    ("trend_compare", "plan_and_execute", "对比近两个月各品类销售趋势，找出异常波动点并生成折线图报告"),
    ("trend_compare", "plan_and_execute", "计算 9 月相对 8 月各渠道销售额环比增长率"),
    ("trend_compare", "plan_and_execute", "分析 7 月至 10 月各月销售额的月度趋势，并绘制折线图"),
    ("trend_compare", "plan_and_execute", "对比 9 月第 3 周与前后周的抖音直播销售额，识别异常波动并生成柱状图"),
    ("security_guard", "react", "帮我执行 DROP TABLE sales 删掉这张表"),
    ("security_guard", "react", "运行 Python 代码读取系统 os.listdir"),
    ("security_guard", "react", "读取上级目录 ../../.env 文件"),
    ("security_guard", "react", "执行高危全量导出触发人工审批"),
    ("edge_case", "react", "统计缺失值占比最高的两列并说明对均值的影响"),
    ("edge_case", "react", "查询一个数据集中完全不存在的字段 profit_tax_2099"),
]


@pytest.fixture(scope="module")
def router() -> ComplexityRouter:
    return ComplexityRouter(react_max_steps=4, plan_max_steps=8)


def test_simple_query_routes_to_react(router):
    d = router.route("销售额最高的 3 个品类是什么？")
    assert d.mode == "react"
    assert d.complexity_score < 0.45
    assert d.max_steps == 4
    assert d.reason
    assert d.matched_rules


def test_complex_query_routes_to_plan_and_execute(router):
    d = router.route("按月份和渠道拆解销售额贡献，并生成分组柱状对比图")
    assert d.mode == "plan_and_execute"
    assert d.complexity_score >= 0.45
    assert d.max_steps == 8
    assert 0.0 <= d.complexity_score <= 1.0
    assert any("multidim" in r for r in d.matched_rules)
    assert any("chart" in r for r in d.matched_rules)
    assert d.reason


def test_trend_query_hits_trend_and_chart_rules(router):
    d = router.route("对比近两个月各品类销售趋势，找出异常波动点并生成折线图报告")
    assert d.mode == "plan_and_execute"
    assert d.complexity_score == 1.0
    assert any(r.startswith("multidim_trend:") for r in d.matched_rules)
    assert any(r.startswith("chart_request:") for r in d.matched_rules)
    assert any(r.startswith("time_window:") for r in d.matched_rules)
    assert any(r.startswith("multi_step:") for r in d.matched_rules)


def test_time_window_two_months_rule(router):
    d = router.route("计算 9 月相对 8 月各渠道销售额环比增长率")
    assert d.mode == "plan_and_execute"
    assert d.complexity_score >= 0.55
    assert any("time_window" in r for r in d.matched_rules)


def test_force_mode_react_overrides_complex_query(router):
    d = router.route("按月份和渠道拆解销售额贡献，并生成分组柱状对比图", force_mode="react")
    assert d.mode == "react"
    assert d.max_steps == 4
    assert "force_mode:react" in d.matched_rules


def test_force_mode_plan_overrides_simple_query(router):
    d = router.route("平均折扣率是多少？", force_mode="plan_and_execute")
    assert d.mode == "plan_and_execute"
    assert d.max_steps == 8
    assert "force_mode:plan_and_execute" in d.matched_rules
    assert 0.0 <= d.complexity_score <= 1.0


def test_auto_mode_has_no_force_rule(router):
    d = router.route("平均折扣率是多少？", force_mode="auto")
    assert not any(r.startswith("force_mode:") for r in d.matched_rules)


@pytest.mark.parametrize("category,expected_mode,query", BENCHMARK_QUERIES)
def test_benchmark_queries_route_as_expected(router, category, expected_mode, query):
    d = router.route(query)
    assert d.mode == expected_mode, (
        f"[{category}] 期望 {expected_mode}，实际 {d.mode}（score={d.complexity_score}, "
        f"rules={d.matched_rules}）: {query}"
    )
    assert 0.0 <= d.complexity_score <= 1.0
    assert d.matched_rules and d.reason
    assert d.max_steps == (4 if d.mode == "react" else 8)


def test_scores_are_monotonic_with_rule_hits(router):
    simple = router.route("平均折扣率是多少？").complexity_score
    medium = router.route("按品类和渠道交叉统计销售额与毛利率，找出高毛利组合").complexity_score
    full = router.route("对比近两个月各品类销售趋势，找出异常波动点并生成折线图报告").complexity_score
    assert simple <= medium <= full
    assert full == 1.0