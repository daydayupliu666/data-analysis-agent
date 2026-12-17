"""生成 2,912 行仿真电商业务 CSV：data/sample_ecommerce_sales_2912.csv

设计要点（与 docs/03_EVAL_DATA_AND_BENCHMARK.md §2 严格对齐）：
- 固定随机种子 RANDOM_SEED = 42，每次生成完全一致的 2,912 行、12 列数据；
- 时间跨度 2026-07-01 ~ 2026-10-31（连续 4 个自然月）；
- UTF-8-SIG 编码保存（Excel 直接打开不乱码，同时可被编码检测器识别）；
- 预埋可验证特征：
  1) 销售额 Top 3 品类：智能家居 > 数码配件 > 服饰箱包（与第 4 名存在明显差距）；
  2) 2026-09-14 ~ 2026-09-20（9 月第 3 周）抖音直播渠道：订单密度提升 + 数量 ×4，
     形成清晰的异常销量激增波动点；
  3) 在 region 与 discount_rate 两列均匀注入约 1.5% 的受控缺失值（占全部单元格的 1.5%）。
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "sample_ecommerce_sales_2912.csv"

RANDOM_SEED = 42
TARGET_ROWS = 2912

DATE_START = date(2026, 7, 1)
DATE_END = date(2026, 10, 31)
SPIKE_START = date(2026, 9, 14)  # 9 月第 3 周（周一）
SPIKE_END = date(2026, 9, 20)  # 9 月第 3 周（周日）
SPIKE_CHANNEL = "抖音直播"
SPIKE_DATE_WEIGHT = 6.0  # 抖音直播在异常周的日期抽样权重倍数
SPIKE_QTY_MULTIPLIER = 4  # 异常周抖音直播订单数量倍数

MISSING_TARGET_RATIO = 0.015  # 缺失单元格占全部单元格比例

COLUMNS = [
    "order_id",
    "order_date",
    "month",
    "region",
    "category",
    "channel",
    "customer_tier",
    "quantity",
    "unit_price",
    "discount_rate",
    "revenue",
    "cost",
]

# ---- 字段取值分布 ----
REGIONS = ["华东", "华南", "华北", "西南", "华中"]
REGION_WEIGHTS = [0.30, 0.22, 0.20, 0.14, 0.14]

# category -> (unit_price_low, unit_price_high, row_weight, cost_ratio)
CATEGORY_SPECS: dict[str, tuple[float, float, float, float]] = {
    "智能家居": (400.0, 1200.0, 1.10, 0.62),
    "数码配件": (150.0, 500.0, 1.35, 0.68),
    "服饰箱包": (180.0, 560.0, 1.10, 0.55),
    "运动户外": (150.0, 500.0, 0.72, 0.60),
    "美妆个护": (80.0, 300.0, 0.70, 0.48),
    "食品饮料": (30.0, 120.0, 0.65, 0.70),
}
CATEGORIES = list(CATEGORY_SPECS.keys())
CATEGORY_WEIGHTS = [CATEGORY_SPECS[c][2] for c in CATEGORIES]

CHANNELS = ["官方商城", "天猫旗舰", "京东自营", "抖音直播"]
CHANNEL_WEIGHTS = [0.28, 0.30, 0.24, 0.18]

# customer_tier -> (weight, discount_low, discount_high)
TIER_SPECS: dict[str, tuple[float, float, float]] = {
    "普通会员": (0.40, 0.92, 1.00),
    "银卡": (0.28, 0.86, 0.96),
    "金卡": (0.20, 0.80, 0.92),
    "黑卡": (0.12, 0.72, 0.86),
}
TIERS = list(TIER_SPECS.keys())
TIER_WEIGHTS = [TIER_SPECS[t][0] for t in TIERS]

QTY_CHOICES = [1, 2, 3, 4, 5, 6]
QTY_WEIGHTS = [0.28, 0.25, 0.18, 0.13, 0.09, 0.07]

MONTH_DATE_WEIGHTS = {"2026-07": 0.88, "2026-08": 1.00, "2026-09": 1.08, "2026-10": 1.18}


def _all_days() -> list[date]:
    days: list[date] = []
    cur = DATE_START
    while cur <= DATE_END:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def _weighted_date(rng: random.Random, days: list[date], boost_spike: bool) -> date:
    weights: list[float] = []
    for d in days:
        w = MONTH_DATE_WEIGHTS[f"{d.year:04d}-{d.month:02d}"]
        if boost_spike and SPIKE_START <= d <= SPIKE_END:
            w *= SPIKE_DATE_WEIGHT
        weights.append(w)
    return rng.choices(days, weights=weights, k=1)[0]


def generate_dataframe(seed: int = RANDOM_SEED, n_rows: int = TARGET_ROWS) -> pd.DataFrame:
    """生成确定性仿真业务数据 DataFrame（12 列，n_rows 行）。"""
    rng = random.Random(seed)
    days = _all_days()

    rows: list[dict[str, object]] = []
    for _ in range(n_rows):
        category = rng.choices(CATEGORIES, weights=CATEGORY_WEIGHTS, k=1)[0]
        region = rng.choices(REGIONS, weights=REGION_WEIGHTS, k=1)[0]
        channel = rng.choices(CHANNELS, weights=CHANNEL_WEIGHTS, k=1)[0]
        tier = rng.choices(TIERS, weights=TIER_WEIGHTS, k=1)[0]

        order_date = _weighted_date(rng, days, boost_spike=(channel == SPIKE_CHANNEL))
        is_spike = channel == SPIKE_CHANNEL and SPIKE_START <= order_date <= SPIKE_END

        qty = rng.choices(QTY_CHOICES, weights=QTY_WEIGHTS, k=1)[0]
        if is_spike:
            qty *= SPIKE_QTY_MULTIPLIER

        low, high, _w, cost_ratio = CATEGORY_SPECS[category]
        unit_price = round(rng.uniform(low, high), 2)

        _tw, d_low, d_high = TIER_SPECS[tier]
        discount_rate = round(rng.uniform(d_low, d_high), 2)
        discount_rate = min(1.00, max(0.70, discount_rate))

        revenue = round(qty * unit_price * discount_rate, 2)
        cost = round(qty * unit_price * cost_ratio, 2)

        rows.append(
            {
                "order_date": order_date,
                "month": f"{order_date.year:04d}-{order_date.month:02d}",
                "region": region,
                "category": category,
                "channel": channel,
                "customer_tier": tier,
                "quantity": qty,
                "unit_price": unit_price,
                "discount_rate": discount_rate,
                "revenue": revenue,
                "cost": cost,
            }
        )

    # 按日期排序并生成唯一订单号
    rows.sort(key=lambda r: r["order_date"])  # type: ignore[arg-type,return-value]
    for idx, r in enumerate(rows, start=1):
        d: date = r["order_date"]  # type: ignore[assignment]
        r["order_id"] = f"ORD-{d.strftime('%Y%m%d')}-{idx:05d}"

    # 注入受控缺失值：region 与 discount_rate 各承担约一半，总计约占全部单元格 1.5%
    total_cells = n_rows * len(COLUMNS)
    target_missing = round(total_cells * MISSING_TARGET_RATIO)
    half = target_missing // 2
    region_missing = set(rng.sample(range(n_rows), half))
    rate_missing = set(rng.sample(range(n_rows), target_missing - half))
    for i in range(n_rows):
        if i in region_missing:
            rows[i]["region"] = None
        if i in rate_missing:
            rows[i]["discount_rate"] = None

    df = pd.DataFrame(rows, columns=COLUMNS)
    df["quantity"] = df["quantity"].astype(int)
    for col in ("unit_price", "discount_rate", "revenue", "cost"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def save_dataframe(df: pd.DataFrame, output_path: Path = DEFAULT_OUTPUT) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False, encoding="utf-8-sig")
    return output_path


def print_summary(df: pd.DataFrame, output_path: Path) -> None:
    top3 = (
        df.groupby("category", dropna=False)["revenue"]
        .sum()
        .sort_values(ascending=False)
        .head(3)
        .round(2)
    )
    total_cells = df.shape[0] * df.shape[1]
    missing_cells = int(df.isna().sum().sum())
    spike = df[
        (df["channel"] == SPIKE_CHANNEL)
        & (df["order_date"].astype(str) >= SPIKE_START.isoformat())
        & (df["order_date"].astype(str) <= SPIKE_END.isoformat())
    ]
    print(f"[OK] 已生成: {output_path}")
    print(f"     行数={df.shape[0]}  列数={df.shape[1]}  编码=utf-8-sig")
    print(
        f"     缺失单元格={missing_cells}/{total_cells} "
        f"({missing_cells / total_cells * 100:.2f}%)  "
        f"region={int(df['region'].isna().sum())}  discount_rate={int(df['discount_rate'].isna().sum())}"
    )
    print("     销售额 Top3 品类:")
    for cat, val in top3.items():
        print(f"       - {cat}: {val:,.2f}")
    print(
        f"     9月第3周抖音直播异常: 订单数={len(spike)}  销售额={spike['revenue'].sum():,.2f}  "
        f"平均数量={spike['quantity'].mean():.2f}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 2,912 行仿真电商业务 CSV")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="输出 CSV 路径（默认 data/sample_ecommerce_sales_2912.csv）",
    )
    args = parser.parse_args(argv)
    df = generate_dataframe()
    out = save_dataframe(df, args.output)
    print_summary(df, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())