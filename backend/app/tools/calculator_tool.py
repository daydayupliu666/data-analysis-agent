"""decimal_calculator 工具：使用 decimal.Decimal 执行精确四则运算、百分比与增长率计算（非阻塞协程）。"""

from __future__ import annotations

import ast
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.tool import ToolOutcome
from app.tools.registry import BaseTool, ToolContext, ToolInput, default_registry

_EXPR_CHARS = re.compile(r"^[0-9\s.+\-*/()]+$")


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


class DecimalCalculatorInput(ToolInput):
    operation: Literal[
        "add", "subtract", "multiply", "divide", "percentage", "growth_rate", "expression"
    ] = Field(
        default="expression",
        description=(
            "运算类型：add/subtract/multiply/divide 使用 operands；percentage 计算 value*percent/100；"
            "growth_rate 计算 (new_value-old_value)/old_value*100；expression 计算 expression 字符串"
        ),
    )
    operands: list[Decimal] = Field(
        default_factory=list,
        description="add/subtract/multiply 至少 2 个操作数；divide 恰好 2 个操作数（operands[0] / operands[1]）",
    )
    value: Decimal | None = Field(default=None, description="percentage 运算的基数")
    percent: Decimal | None = Field(default=None, description="percentage 运算的百分比数值（如 15 表示 15%）")
    old_value: Decimal | None = Field(default=None, description="growth_rate 的旧值（基期）")
    new_value: Decimal | None = Field(default=None, description="growth_rate 的新值（报告期）")
    expression: str | None = Field(
        default=None,
        description="operation=expression 时的四则运算表达式，仅支持数字、小数点与 + - * / ( )，如 (1234.5-1100)/1100*100",
    )
    round_places: int | None = Field(
        default=None, ge=0, le=12, description="可选：结果保留小数位数（四舍五入 ROUND_HALF_UP）"
    )

    @model_validator(mode="after")
    def _validate_operands(self) -> "DecimalCalculatorInput":
        nums = [v for v in [*self.operands, self.value, self.percent, self.old_value, self.new_value] if v is not None]
        for n in nums:
            if not n.is_finite():
                raise ValueError("操作数必须为有限数值（不支持 NaN / Infinity）")
        op = self.operation
        if op in ("add", "subtract", "multiply") and len(self.operands) < 2:
            raise ValueError(f"operation={op} 至少需要 2 个 operands")
        if op == "divide" and len(self.operands) != 2:
            raise ValueError("operation=divide 需要恰好 2 个 operands（被除数, 除数）")
        if op == "percentage" and (self.value is None or self.percent is None):
            raise ValueError("operation=percentage 需要同时提供 value 与 percent")
        if op == "growth_rate" and (self.old_value is None or self.new_value is None):
            raise ValueError("operation=growth_rate 需要同时提供 old_value 与 new_value")
        if op == "expression" and not (self.expression and self.expression.strip()):
            raise ValueError("operation=expression 需要提供非空的 expression 字符串")
        return self


def _eval_expression_node(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Expression):
        return _eval_expression_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if isinstance(node.value, bool):
            raise ValueError("表达式不支持布尔值")
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp):
        operand = _eval_expression_node(node.operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise ValueError("不支持的单元运算符")
    if isinstance(node, ast.BinOp):
        left = _eval_expression_node(node.left)
        right = _eval_expression_node(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise ZeroDivisionError("除数不能为 0")
            return left / right
        raise ValueError("不支持的二元运算符（仅支持 + - * /）")
    raise ValueError("表达式包含不支持的语法，仅允许数字与 + - * / ( )")


def _format_decimal(value: Decimal, round_places: int | None) -> str:
    if round_places is not None:
        quantum = Decimal(1).scaleb(-round_places)
        value = value.quantize(quantum, rounding=ROUND_HALF_UP)
        return format(value, "f")
    if value == 0:
        return "0"
    normalized = value.normalize()
    return format(normalized, "f")


def _compute(params: DecimalCalculatorInput) -> tuple[Decimal, str]:
    """返回 (精确 Decimal 结果, 可读表达式描述)。"""
    with localcontext() as ctx:
        ctx.prec = 28
        op = params.operation
        if op == "add":
            result = sum(params.operands, Decimal(0))
            desc = " + ".join(str(x) for x in params.operands)
        elif op == "subtract":
            result = params.operands[0] - sum(params.operands[1:], Decimal(0))
            desc = f"{params.operands[0]} - " + " - ".join(str(x) for x in params.operands[1:])
        elif op == "multiply":
            result = Decimal(1)
            for x in params.operands:
                result *= x
            desc = " × ".join(str(x) for x in params.operands)
        elif op == "divide":
            a, b = params.operands
            if b == 0:
                raise ZeroDivisionError("除数不能为 0")
            result = a / b
            desc = f"{a} ÷ {b}"
        elif op == "percentage":
            assert params.value is not None and params.percent is not None
            result = params.value * params.percent / Decimal(100)
            desc = f"{params.value} × {params.percent}%"
        elif op == "growth_rate":
            assert params.old_value is not None and params.new_value is not None
            if params.old_value == 0:
                raise ZeroDivisionError("基期值 old_value 为 0，无法计算增长率")
            result = (params.new_value - params.old_value) / params.old_value * Decimal(100)
            desc = f"({params.new_value} - {params.old_value}) ÷ {params.old_value} × 100%"
        else:  # expression
            expr = (params.expression or "").strip()
            if not _EXPR_CHARS.match(expr):
                raise ValueError("expression 仅允许数字、小数点、空白与 + - * / ( ) 字符")
            tree = ast.parse(expr, mode="eval")
            result = _eval_expression_node(tree)
            desc = expr
        return result, desc


class DecimalCalculatorTool(BaseTool):
    name = "decimal_calculator"
    version = "1.0.0"
    description = (
        "使用 decimal.Decimal 执行精确数值计算：加减乘除、百分比（value 的 percent%）、"
        "增长率 (new-old)/old*100、四则运算表达式，避免浮点误差（0.1+0.2=0.3）。"
    )
    when_to_use = (
        "需要对关键指标做精确数值校验与计算（客单价、环比/同比增长率、占比、汇总金额核对）时使用；"
        "可作为 SQL/Pandas 计算结果的二次精确校验。"
    )
    when_not_to_use = (
        "不要用于大表批量运算（请用 pandas_stats 或 sql_query）；"
        "不要用于绘图或文本生成；仅支持四则运算，不支持统计函数。"
    )
    risk_level = "low"
    is_blocking = False  # 非阻塞：纯 CPU 轻量十进制计算，直接在事件循环协程中执行
    timeout_sec = 5.0
    input_model = DecimalCalculatorInput

    def run(self, params: DecimalCalculatorInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        try:
            raw_result, desc = _compute(params)
        except ZeroDivisionError as exc:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="execution_error",
                error_message=f"计算失败: {exc}",
                repair_hint="请检查除数/基期值是否为 0；改写参数后重试。",
            )
        except (ValueError, InvalidOperation, SyntaxError) as exc:
            return ToolOutcome(
                ok=False,
                tool_name=self.name,
                error_type="validation_error",
                error_message=f"表达式或参数无效: {exc}",
                repair_hint="请确认 expression 仅包含数字与 + - * / ( )，或改用结构化 operation 字段。",
            )

        result_text = _format_decimal(raw_result, params.round_places)
        data: dict[str, Any] = {
            "result": result_text,
            "operation": params.operation,
            "expression": desc,
            "exact_decimal": True,
            "round_places": params.round_places,
        }
        summary = f"{desc} = {result_text}（Decimal 精确计算）"
        return ToolOutcome(ok=True, tool_name=self.name, data=data, summary=summary)

    async def arun(self, params: DecimalCalculatorInput, context: ToolContext) -> ToolOutcome:  # type: ignore[override]
        return self.run(params, context)


decimal_calculator_tool = DecimalCalculatorTool()
default_registry.register(decimal_calculator_tool)