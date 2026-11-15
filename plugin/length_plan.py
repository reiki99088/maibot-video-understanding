"""/watch 详细解读的篇幅：按视频本身的素材量压缩，而不是所有视频套一个固定字数。

素材量 = 文字稿字数（只算纳入提示词的部分）+ 不同画面数 × 每个画面折算的字数 + 简介（封顶）。
目标字数 = 素材量 × 档位比例，再夹在档位的上下限之间，且不超过素材量本身（不注水）。
各节条数（时间线、画面细节、关键信息）按目标字数折算。纯函数，不依赖 maibot_sdk。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence

__all__ = [
    "LEVELS",
    "LEVEL_LABELS",
    "DEFAULT_LEVEL",
    "CHARS_PER_FRAME",
    "DESCRIPTION_CAP",
    "TARGET_HARD_MAX",
    "LengthRatio",
    "Material",
    "LengthPlan",
    "measure",
    "plan_length",
    "summary_limit",
]

LEVELS = ("brief", "standard", "full")
LEVEL_LABELS = {"brief": "简要", "standard": "标准", "full": "详尽"}
DEFAULT_LEVEL = "standard"
CHARS_PER_FRAME = 50  # 一个不同的画面大约值一两句话
DESCRIPTION_CAP = 500  # 简介最多算这么多字（很多简介是推广和链接）
TARGET_HARD_MAX = 8000  # 配置写得再大，目标字数也不超过这个
MIN_TARGET = 100

TIMELINE_SHARE = 0.5  # 时间线大约占全文一半
CHARS_PER_TIMELINE_ENTRY = 100


@dataclass
class LengthRatio:
    """一个档位：素材量 × ratio，夹在 [min_chars, max_chars]。"""

    ratio: float = 0.2
    min_chars: int = 300
    max_chars: int = 4000


@dataclass
class Material:
    transcript_chars: int = 0
    frames: int = 0
    description_chars: int = 0

    @property
    def total(self) -> int:
        return self.transcript_chars + self.frames * CHARS_PER_FRAME + self.description_chars


@dataclass
class LengthPlan:
    level: str
    material: Material
    target: int
    timeline_entries: int
    visual_items: int
    key_items: int

    @property
    def overview_chars(self) -> int:
        return _clamp(round(self.target * 0.15), 60, 400)

    @property
    def entry_chars(self) -> int:
        """时间线每段大约多少字。"""
        return _clamp(round(self.target * TIMELINE_SHARE / max(1, self.timeline_entries)), 50, 250)

    @property
    def low(self) -> int:
        return max(MIN_TARGET // 2, int(self.target * 0.8))

    @property
    def high(self) -> int:
        return int(math.ceil(self.target * 1.2))


def measure(
    transcript_segments: Sequence[tuple[int, str]],
    frames: int,
    description: str,
    *,
    transcript_char_limit: int = 30000,
) -> Material:
    """文字稿只算正文字数（不含时间戳），且不超过纳入提示词的上限。"""
    spoken = sum(len((t or "").strip()) for _, t in transcript_segments)
    return Material(
        transcript_chars=min(spoken, max(0, int(transcript_char_limit))),
        frames=max(0, int(frames)),
        description_chars=min(len((description or "").strip()), DESCRIPTION_CAP),
    )


def _clamp(n: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, n))


def plan_length(material: Material, ratio: LengthRatio, level: str = DEFAULT_LEVEL) -> LengthPlan:
    hi = _clamp(int(ratio.max_chars), MIN_TARGET, TARGET_HARD_MAX)
    lo = _clamp(int(ratio.min_chars), MIN_TARGET, hi)
    total = material.total
    n = int(math.floor(total * max(0.0, float(ratio.ratio)) + 0.5))
    target = _clamp(n, lo, hi)
    if total > 0:  # 素材本身就很少时不注水：不超过素材量（但至少 MIN_TARGET）
        target = min(target, max(MIN_TARGET, total))
    timeline = _clamp(round(target * TIMELINE_SHARE / CHARS_PER_TIMELINE_ENTRY), 2, 30)
    visual = _clamp(round(target / 500) + 1, 2, 10) if material.frames else 0
    keys = _clamp(round(target / 400) + 2, 3, 12)
    return LengthPlan(level if level in LEVELS else DEFAULT_LEVEL, material, target, timeline, visual, keys)


def summary_limit(plan: Optional[LengthPlan], fallback: int) -> int:
    """截断兜底：目标的 2 倍（至少多留 500 字），不超过原来的上限。

    只防写得离谱；模型对字数只能大致遵守（实测短目标会超出五六成），兜底太紧会把最后一节切掉。
    """
    if plan is None:
        return fallback
    return min(fallback, max(int(plan.target * 2), plan.target + 500))
