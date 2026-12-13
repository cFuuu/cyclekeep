from datetime import UTC, datetime, timedelta

import pytest

from cyclekeep.core.calculator import (
    Baseline,
    BaselineSource,
    HistoryEntry,
    RatePoint,
    actual_uses,
    current_rate,
    estimate,
    history_average,
    is_due_soon,
    is_overdue,
    normalized_uses,
    purchase_check,
    select_baseline,
    weekly_to_daily,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def day(n: float) -> datetime:
    return T0 + timedelta(days=n)


class TestActualUses:
    def test_single_rate(self):
        assert actual_uses([RatePoint(3, T0)], T0, day(10)) == pytest.approx(30)

    def test_fractional_days(self):
        assert actual_uses([RatePoint(2, T0)], T0, day(1.5)) == pytest.approx(3)

    def test_rate_changed_mid_cycle(self):
        # 前 10 天每日 3 次，之後 5 天每日 1 次
        points = [RatePoint(3, T0), RatePoint(1, day(10))]
        assert actual_uses(points, T0, day(15)) == pytest.approx(35)

    def test_unsorted_points(self):
        points = [RatePoint(1, day(10)), RatePoint(3, T0)]
        assert actual_uses(points, T0, day(15)) == pytest.approx(35)

    def test_pause_segment_counts_zero(self):
        points = [RatePoint(2, T0), RatePoint(0, day(5)), RatePoint(2, day(8))]
        assert actual_uses(points, T0, day(10)) == pytest.approx(10 + 0 + 4)

    def test_change_after_end_ignored(self):
        points = [RatePoint(2, T0), RatePoint(10, day(20))]
        assert actual_uses(points, T0, day(10)) == pytest.approx(20)

    def test_point_before_start_counted_from_start(self):
        assert actual_uses([RatePoint(2, day(-5))], T0, day(3)) == pytest.approx(6)

    def test_no_points(self):
        assert actual_uses([], T0, day(3)) == 0


def test_current_rate():
    points = [RatePoint(3, T0), RatePoint(0, day(5))]
    assert current_rate(points, day(1)) == 3
    assert current_rate(points, day(5)) == 0
    assert current_rate([], day(1)) == 0


class TestNormalized:
    def test_double_size(self):
        # 2 倍大包裝共用 120 次 → 標準化 60 次
        assert normalized_uses(120, 2.0) == 60

    def test_invalid_multiplier(self):
        with pytest.raises(ValueError):
            normalized_uses(10, 0)


class TestBaseline:
    def test_history_average_window_and_exclusion(self):
        history = [
            HistoryEntry(100, False),
            HistoryEntry(999, True),  # 排除
            HistoryEntry(80, False),
            HistoryEntry(60, False),
        ]
        assert history_average(history, window=2) == pytest.approx(90)
        assert history_average(history, window=5) == pytest.approx(80)

    def test_all_excluded_returns_none(self):
        assert history_average([HistoryEntry(50, True)], window=5) is None

    def test_history_preferred_over_initial(self):
        assert select_baseline(80, 60) == Baseline(80, BaselineSource.HISTORY)

    def test_fallback_to_initial_when_no_history(self):
        # 所有歷史週期都被排除時 avg 為 None，退回初始預估
        assert select_baseline(None, 60) == Baseline(60, BaselineSource.INITIAL)

    def test_cold_start_without_initial(self):
        assert select_baseline(None, None) is None


class TestEstimate:
    def test_basic_remaining_days(self):
        # 基準 90 次、每日 3 次、已過 10 天 → 已用 30，剩 60 次 = 20 天
        e = estimate(Baseline(90, BaselineSource.HISTORY), 1.0, [RatePoint(3, T0)], T0, day(10))
        assert e.used_uses == pytest.approx(30)
        assert e.target_uses == pytest.approx(90)
        assert e.remaining_days == pytest.approx(20)
        assert e.est_end_at == day(30)
        assert e.progress == pytest.approx(1 / 3)

    def test_size_multiplier_doubles_target(self):
        e = estimate(Baseline(90, BaselineSource.HISTORY), 2.0, [RatePoint(3, T0)], T0, day(10))
        assert e.target_uses == pytest.approx(180)
        assert e.remaining_days == pytest.approx(50)

    def test_rate_change_recalculates(self):
        # 前 10 天每日 3 次（30 次），之後改每日 1 次 → 剩 60 次需 60 天
        points = [RatePoint(3, T0), RatePoint(1, day(10))]
        e = estimate(Baseline(90, BaselineSource.HISTORY), 1.0, points, T0, day(10))
        assert e.remaining_days == pytest.approx(60)

    def test_paused_has_no_countdown(self):
        points = [RatePoint(3, T0), RatePoint(0, day(5))]
        e = estimate(Baseline(90, BaselineSource.HISTORY), 1.0, points, T0, day(10))
        assert e.paused
        assert e.used_uses == pytest.approx(15)
        assert e.remaining_days is None
        assert e.est_end_at is None

    def test_overdue_is_negative(self):
        e = estimate(Baseline(30, BaselineSource.HISTORY), 1.0, [RatePoint(3, T0)], T0, day(12))
        assert e.remaining_days == pytest.approx(-2)
        assert is_overdue(e.est_end_at, day(12))

    def test_cold_start_without_baseline(self):
        e = estimate(None, 1.0, [RatePoint(3, T0)], T0, day(4))
        assert not e.has_prediction
        assert e.used_uses == pytest.approx(12)
        assert e.remaining_days is None
        assert e.progress is None

    def test_cold_start_with_initial_estimate(self):
        # 預估 30 天 × 每日 2 次 = 60 次
        e = estimate(Baseline(60, BaselineSource.INITIAL), 1.0, [RatePoint(2, T0)], T0, day(25))
        assert e.remaining_days == pytest.approx(5)


class TestPurchase:
    def test_due_soon(self):
        assert is_due_soon(3, 3)
        assert not is_due_soon(3.1, 3)
        assert not is_due_soon(None, 3)

    def test_no_stock_triggers(self):
        assert purchase_check(0, 0, [2], 3).needs_purchase

    def test_has_spare_no_reminder(self):
        assert not purchase_check(1, 0, [2], 3).needs_purchase

    def test_multi_location_needs_more_than_stock(self):
        # 備品 1、兩處都快用完、安全庫存 0 → 少一瓶，應提醒
        check = purchase_check(1, 0, [2, 1], 3)
        assert check.due_soon_count == 2
        assert check.needs_purchase

    def test_safety_stock_respected(self):
        # 備品 2、一處快用完、安全庫存 2 → 開瓶後剩 1 < 2，應提醒
        assert purchase_check(2, 2, [1], 3).needs_purchase
        assert not purchase_check(3, 2, [1], 3).needs_purchase

    def test_nothing_due_no_reminder(self):
        check = purchase_check(0, 5, [10, None], 3)
        assert check.due_soon_count == 0
        assert not check.needs_purchase


def test_weekly_to_daily():
    assert weekly_to_daily(7) == 1
    assert weekly_to_daily(3.5) == 0.5
    with pytest.raises(ValueError):
        weekly_to_daily(-1)
