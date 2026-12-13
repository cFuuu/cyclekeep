"""週期計算（規劃書第 3 節）。

全部為純函式，不存取資料庫，以便完整測試。時間一律使用含時區的 datetime。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

SECONDS_PER_DAY = 86400


@dataclass(frozen=True)
class RatePoint:
    """某時間點起生效的每日使用次數（0 代表暫停）。"""

    daily_rate: float
    effective_at: datetime


@dataclass(frozen=True)
class HistoryEntry:
    """一筆已結算週期的標準化次數。"""

    normalized_uses: float
    excluded: bool


class BaselineSource(StrEnum):
    HISTORY = "HISTORY"  # 歷史平均
    INITIAL = "INITIAL"  # 冷啟動初始預估


@dataclass(frozen=True)
class Baseline:
    uses: float
    source: BaselineSource


@dataclass(frozen=True)
class Estimate:
    current_rate: float
    used_uses: float  # 本輪目前已累計次數
    target_uses: float | None  # 本輪預計總次數（基準 × 倍率），無基準時為 None
    remaining_days: float | None  # 負值代表已超過預估；無基準或暫停時為 None
    est_end_at: datetime | None
    paused: bool

    @property
    def has_prediction(self) -> bool:
        return self.target_uses is not None

    @property
    def progress(self) -> float | None:
        """已使用比例（0~1 以上），無基準時為 None。"""
        if not self.target_uses:
            return None
        return self.used_uses / self.target_uses


def days_between(start: datetime, end: datetime) -> float:
    """兩時間點相差天數（小數，不取整）。"""
    return (end - start).total_seconds() / SECONDS_PER_DAY


def _sorted(points: Iterable[RatePoint]) -> list[RatePoint]:
    return sorted(points, key=lambda p: p.effective_at)


def actual_uses(points: Sequence[RatePoint], start: datetime, end: datetime) -> float:
    """區段累計次數：Σ(區段天數 × 該區段每日次數)。

    早於 start 生效的頻率從 start 起算；晚於 end 的變更不計。
    """
    ordered = _sorted(points)
    total = 0.0
    for i, point in enumerate(ordered):
        seg_start = max(point.effective_at, start)
        seg_end = ordered[i + 1].effective_at if i + 1 < len(ordered) else end
        seg_end = min(seg_end, end)
        if seg_end > seg_start:
            total += days_between(seg_start, seg_end) * point.daily_rate
    return total


def current_rate(points: Sequence[RatePoint], at: datetime) -> float:
    """指定時間點生效中的每日次數；尚無任何紀錄時視為 0。"""
    rate = 0.0
    for point in _sorted(points):
        if point.effective_at <= at:
            rate = point.daily_rate
        else:
            break
    return rate


def normalized_uses(actual: float, size_multiplier: float) -> float:
    """換算為 1.0x 規格的次數。"""
    if size_multiplier <= 0:
        raise ValueError("容量倍率必須大於 0")
    return actual / size_multiplier


def history_average(history: Sequence[HistoryEntry], window: int) -> float | None:
    """取最近 window 筆未排除紀錄的簡單平均；history 須由新到舊排列。"""
    valid = [h.normalized_uses for h in history if not h.excluded][:window]
    if not valid:
        return None
    return sum(valid) / len(valid)


def select_baseline(avg_normalized_uses: float | None, initial_est_uses: float | None) -> Baseline | None:
    """基準來源優先順序：歷史平均 → 初始預估 → 無。"""
    if avg_normalized_uses is not None and avg_normalized_uses > 0:
        return Baseline(avg_normalized_uses, BaselineSource.HISTORY)
    if initial_est_uses is not None and initial_est_uses > 0:
        return Baseline(initial_est_uses, BaselineSource.INITIAL)
    return None


def estimate(
    baseline: Baseline | None,
    size_multiplier: float,
    points: Sequence[RatePoint],
    start: datetime,
    now: datetime,
) -> Estimate:
    """推算本輪剩餘天數與預計用完時間。"""
    used = actual_uses(points, start, now)
    rate = current_rate(points, now)
    paused = rate <= 0
    if baseline is None:
        return Estimate(rate, used, None, None, None, paused)

    target = baseline.uses * size_multiplier
    if paused:
        # 暫停期間不倒數
        return Estimate(rate, used, target, None, None, True)

    remaining = (target - used) / rate
    return Estimate(rate, used, target, remaining, now + timedelta(days=remaining), False)


def is_due_soon(remaining_days: float | None, lead_time_days: int) -> bool:
    """是否已進入提前提醒範圍（暫停或無預測時為否）。"""
    return remaining_days is not None and remaining_days <= lead_time_days


def is_overdue(est_end_at: datetime | None, now: datetime) -> bool:
    """已到預計用完時間仍未結算。"""
    return est_end_at is not None and now >= est_end_at


@dataclass(frozen=True)
class PurchaseCheck:
    due_soon_count: int  # K：即將用完的週期數
    needs_purchase: bool


def purchase_check(stock_qty: int, safety_stock: int, remaining_days: Iterable[float | None], lead_time_days: int) -> PurchaseCheck:
    """購買提醒判定：K >= 1 且 stock_qty - K < safety_stock。"""
    k = sum(1 for r in remaining_days if is_due_soon(r, lead_time_days))
    return PurchaseCheck(k, k >= 1 and stock_qty - k < safety_stock)


def weekly_to_daily(times_per_week: float) -> float:
    """「每週 N 次」換算為每日次數。"""
    if times_per_week < 0:
        raise ValueError("次數不可為負數")
    return times_per_week / 7
