"""ComplexityRouter：可解释的任务复杂度路由器（docs/02 §5）。

设计原则：确定性规则打分 + 可解释原因（响应 < 5ms，不额外消耗 LLM 推理）。
- 复杂度特征加分项（每类规则命中一次，按最高权重计一次）：
  1. 多维/趋势/对比词：+0.35
  2. 图表可视化诉求：+0.25
  3. 多步骤连接词 / 复合指令：+0.25
  4. 跨月 / 多时间窗口对比：+0.20
  5. 问题长度 > 35 字且包含多个实体条件：+0.15
- 阈值：score < 0.45 -> react(max_steps=4)；score >= 0.45 -> plan_and_execute(max_steps=8)
- force_mode: auto | react | plan_and_execute 可覆盖自动路由（用于消融实验对照）。
"""

from __future__ import annotations

import re
from typing import Literal

from app.schemas.agent import RouteDecision

ForceMode = Literal["auto", "react", "plan_and_execute"]

_MULTIDIM_KEYWORDS = (
    "趋势", "环比", "同比", "异常波动", "异常", "相关性", "交叉", "分层", "拆解", "报告",
    "对比", "比较", "差异", "贡献", "波动", "高毛利", "高价值", "最好", "最差",
    "多维", "多维度", "多维分析", "预测", "相对",
)
_CHART_KEYWORDS = (
    "画图", "柱状图", "折线图", "饼图", "可视化", "图表", "绘制", "画一张", "生成图",
    "对比图", "趋势图", "分组柱状", "图形",
)
_TIME_WINDOW_KEYWORDS = (
    "近两个月", "近两月", "近三个月", "各季度", "每季度", "每个季度", "各月", "每月",
    "按月", "按月份", "月度", "各周", "每周", "按周", "周环比", "月环比", "季度环比",
    "分月", "逐月", "去年同期", "各月份",
)
_ENTITY_KEYWORDS = (
    "品类", "渠道", "区域", "会员", "客户等级", "客户", "月份", "周", "折扣", "成本",
    "毛利", "订单", "销量", "销售额", "客单价", "收入", "数量", "金额",
)

_MULTI_STEP_RE = re.compile(
    r"先.{0,15}再|并且|同时(找出|生成|绘制|统计|分析|计算|对比|给出)?|然后|"
    r"找出|识别出|筛选出|"
    r"并(生成|绘制|给出|找出|统计|说明|计算|做|输出|重新|对比|分析|渲染|保存|附上|提供|进行|按|将|把|用|对|判断|识别)"
)
_MONTH_RE = re.compile(r"(?<!\d)(\d{1,2})\s*月")
_YEAR_MONTH_RE = re.compile(r"\d{4}-\d{1,2}")

_W_MULTIDIM = 0.35
_W_CHART = 0.25
_W_MULTISTEP = 0.25
_W_TIME = 0.20
_W_LENGTH = 0.15
_THRESHOLD = 0.45


class ComplexityRouter:
    """可解释任务复杂度路由器：输出 RouteDecision（路由模式、得分与命中规则）。"""

    def __init__(
        self,
        *,
        react_max_steps: int = 4,
        plan_max_steps: int = 8,
        threshold: float = _THRESHOLD,
    ) -> None:
        self.react_max_steps = max(1, min(12, int(react_max_steps)))
        self.plan_max_steps = max(1, min(12, int(plan_max_steps)))
        self.threshold = float(threshold)

    # ------------------------------------------------------------------ 规则
    @staticmethod
    def _hits(text: str, keywords: tuple[str, ...]) -> list[str]:
        return [k for k in keywords if k in text]

    def _time_window_hits(self, query: str) -> list[str]:
        hits = self._hits(query, _TIME_WINDOW_KEYWORDS)
        months = {int(m) for m in _MONTH_RE.findall(query) if 1 <= int(m) <= 12}
        if len(months) >= 2:
            hits.append(f"多月份({','.join(str(m) + '月' for m in sorted(months))})")
        elif len({int(m) for m in _YEAR_MONTH_RE.findall(query)}) >= 2:
            hits.append("多月份(YYYY-MM)")
        return hits

    def route(self, query: str, force_mode: ForceMode = "auto") -> RouteDecision:
        text = (query or "").strip()
        matched_rules: list[str] = []
        score = 0.0
        reasons: list[str] = []

        # 规则 1：多维 / 趋势 / 对比词
        hits = self._hits(text, _MULTIDIM_KEYWORDS)
        if hits:
            score += _W_MULTIDIM
            matched_rules.append(f"multidim_trend:{hits[0]}")
            reasons.append(f"命中多维/趋势/对比词（{', '.join(hits[:4])}）+{_W_MULTIDIM:.2f}")

        # 规则 2：图表可视化诉求
        hits = self._hits(text, _CHART_KEYWORDS)
        if hits:
            score += _W_CHART
            matched_rules.append(f"chart_request:{hits[0]}")
            reasons.append(f"命中图表/可视化诉求（{', '.join(hits[:3])}）+{_W_CHART:.2f}")

        # 规则 3：多步骤连接词 / 复合指令
        m = _MULTI_STEP_RE.search(text)
        if m:
            score += _W_MULTISTEP
            matched_rules.append(f"multi_step:{m.group(0)[:8]}")
            reasons.append(f"命中多步骤连接词/复合指令（“{m.group(0)[:8]}”）+{_W_MULTISTEP:.2f}")

        # 规则 4：跨月 / 多时间窗口
        hits = self._time_window_hits(text)
        if hits:
            score += _W_TIME
            matched_rules.append(f"time_window:{hits[0]}")
            reasons.append(f"命中跨月/多时间窗口对比（{', '.join(hits[:3])}）+{_W_TIME:.2f}")

        # 规则 5：长问题 + 多实体条件
        entities = self._hits(text, _ENTITY_KEYWORDS)
        if len(text) > 35 and len(set(entities)) >= 2:
            score += _W_LENGTH
            matched_rules.append("length_entities:long_multi_entity")
            reasons.append(f"问题长度 {len(text)}>35 且含多实体条件（{', '.join(entities[:4])}）+{_W_LENGTH:.2f}")

        score = round(min(1.0, score), 2)

        # 路由判定
        if force_mode in ("react", "plan_and_execute"):
            mode = force_mode
            max_steps = self.react_max_steps if mode == "react" else self.plan_max_steps
            matched_rules.append(f"force_mode:{force_mode}")
            reasons.append(f"force_mode={force_mode} 覆盖自动路由")
        elif score < self.threshold:
            mode = "react"
            max_steps = self.react_max_steps
            reasons.append(
                f"复杂度得分 {score:.2f} < 阈值 {self.threshold:.2f}：任务较简单，路由至 react（步数上限 {max_steps}）"
                if reasons
                else f"未命中复杂特征（得分 {score:.2f} < {self.threshold:.2f}）：路由至轻量 react（步数上限 {max_steps}）"
            )
        else:
            mode = "plan_and_execute"
            max_steps = self.plan_max_steps
            reasons.append(
                f"复杂度得分 {score:.2f} >= 阈值 {self.threshold:.2f}：需要多步骤规划，路由至 plan_and_execute（步数上限 {max_steps}）"
            )

        if not matched_rules:
            matched_rules.append("default:simple")

        return RouteDecision(
            mode=mode,  # type: ignore[arg-type]
            complexity_score=score,
            matched_rules=matched_rules,
            reason="；".join(reasons),
            max_steps=max_steps,
        )