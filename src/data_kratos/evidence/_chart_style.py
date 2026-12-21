"""图的样式与小工具：设计令牌的图表色、轴标题、时间刻度和参照线标签。

页面预览、下载的 HTML、报告里的 PNG 与 PDF 都从同一份图出发，所以这些只在这里定一次。
方法只描述语义（哪条是实测、哪条是外推、切在哪里、轴叫什么），颜色由这里按图表色分配。
"""
from __future__ import annotations

import re

# 设计令牌「石墨与长春花」的六个图表色（浅色主题），与交互稿 assets/tokens.css 的 --chart-1..6 一致；
# 页面预览按当前主题把这六个值换成对应的 --chart-k。
PALETTE = ("#5455db", "#2e93dc", "#13a38f", "#e08a12", "#dc4f9a", "#86869b")
NEUTRAL = PALETTE[5]           # 逐条个体线、机制图箭头等不参与比较的元素
TEXT, TEXT_2, TEXT_3 = "#1b1a28", "#5a5974", "#6c6b84"
OK, WARN = "#137a57", "#a05e0a"
FONT = ("Segoe UI Variable Text, Segoe UI, system-ui, PingFang SC, Microsoft YaHei UI, "
        "Microsoft YaHei, Noto Sans SC, sans-serif")

_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]00:00(?::00(?:\.0+)?)?)?")


def _text(value) -> str:
    """图例与表注里的取值：整数不带 .0，其余按 6 位有效数字。"""
    if hasattr(value, "item") and not isinstance(value, str):
        value = value.item()
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.6g}"
    return str(value)


def _titled(title: str, unit) -> str:
    """轴标题带单位；单位与标题相同或是标题的一部分时不重复。"""
    if unit and unit != title and unit not in title:
        return f"{title}（{unit}）"
    return title


def _time_format(values) -> str | None:
    """x 列全是日期或零点时刻字符串时返回短刻度格式，否则返回 None（按文本逐项标出）。"""
    if not values or not all(isinstance(value, str) and _STAMP.fullmatch(value) for value in values):
        return None
    return "%m-%d" if len({value[:4] for value in values}) == 1 else "%Y-%m"


def _colour(style: dict) -> str | None:
    return PALETTE[style["tone"] % len(PALETTE)] if "tone" in style else None


def _line(style: dict) -> dict | None:
    line = dict(style.get("line") or {})
    if colour := _colour(style):
        line["color"] = colour
    if style.get("dash"):
        line["dash"] = style["dash"]
    if style.get("width"):
        line["width"] = style["width"]
    return line or None


def _legend(style: dict) -> dict:
    """图例项：一条曲线族只出现一次，区间带等辅助线不进图例。"""
    return {name: style[name] for name in ("showlegend", "legendgroup", "opacity") if name in style}


def _guide_position(ys, guide) -> str:
    """参照线标签放在图的右下角：数值标签都在点上方，线以下不与它们相遇，也不贴着纵轴刻度。
    右侧的点落在线下时改到左下角。"""
    above = lambda part: bool(part) and all(y is not None and y > guide for y in part)
    if not above(ys[len(ys)*3//4:]) and above(ys[:max(1, len(ys)//4)]):
        return "bottom left"
    return "bottom right"


