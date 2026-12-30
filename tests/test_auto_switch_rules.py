"""자동 전환 판정 규칙을 값만 넣어 검증한다."""
import unittest

from claude_account_manager.auto_switch_rules import Account, Window, decide, reason_not_to_use

NOW = 1000000.0
HOUR = 3600.0


def account(name, five_hour=0, seven_day=0, **changes):
    """5시간 창은 1시간 뒤, 주간 창은 100시간 뒤에 리셋되는 계정. 창의 값은 changes로 바꾼다."""
    limits = changes.pop("limits", (90, 95))
    resets_in = changes.pop("resets_in", (1, 100))
    windows = [Window(used, None if hours is None else NOW + hours * HOUR, limit)
               for used, hours, limit in zip((five_hour, seven_day), resets_in, limits)]
    return Account(**dict(
        {"id": name, "is_used": True, "priority": 5, "five_hour": windows[0], "seven_day": windows[1]}, **changes))


FULL = account("active", 100, 100)


class LeaveTest(unittest.TestCase):
    """활성 계정을 떠날지."""

    def leaves(self, active):
        return decide(active, [account("other")], NOW).target == "other"

    def test_leaves_only_when_a_window_is_at_its_own_limit(self):
        for used, leaves in (
            ((89, 94), False), ((90, 0), True), ((0, 95), True), ((91, 96), True),
        ):
            with self.subTest(used=used):
                self.assertEqual(leaves, self.leaves(account("active", *used)))
        self.assertTrue(self.leaves(account("active", 50, 0, limits=(50, 95))))
        self.assertFalse(self.leaves(account("active", 90, 0, limits=(91, 95))))

    def test_window_past_its_reset_counts_as_empty(self):
        self.assertFalse(self.leaves(account("active", 100, 0, resets_in=(0, 100))))
        self.assertTrue(self.leaves(account("active", 100, 0, resets_in=(0.01, 100))))
        self.assertFalse(self.leaves(account("active", 0, 100, resets_in=(1, -1))))
        self.assertTrue(self.leaves(account("active", 100, 0, resets_in=(None, 100))))

    def test_unknown_usage_keeps_the_account_unless_the_known_window_is_full(self):
        for used, leaves in (((None, None), False), ((None, 94), False), ((89, None), False),
                             ((90, None), True), ((None, 95), True)):
            with self.subTest(used=used):
                decision = decide(account("active", *used), [account("other")], NOW)
                self.assertEqual("other" if leaves else None, decision.target)
                self.assertEqual(not leaves, "알 수 없습니다" in decision.reason)
        self.assertIn("토큰 만료", decide(account("active", None, None, problem="토큰 만료"), [], NOW).reason)

    def test_account_excluded_from_auto_switching_is_never_left(self):
        self.assertFalse(self.leaves(FULL._replace(is_used=False)))

    def test_recovered_account_of_higher_priority_does_not_pull_back(self):
        active = account("active", 10, 10, priority=9)
        self.assertIsNone(decide(active, [account("first", priority=1)], NOW).target)


class CandidateTest(unittest.TestCase):
    """어느 계정으로 옮길지."""

    def chosen(self, *candidates):
        """후보를 어떤 순서로 주어도 같은 계정이 나와야 한다."""
        targets = {decide(FULL, list(order), NOW).target for order in (candidates, reversed(candidates))}
        self.assertEqual(1, len(targets))
        return targets.pop()

    def test_candidate_needs_headroom_below_both_of_its_limits(self):
        for used, limits, is_usable in (
            ((80, 85), (90, 95), True), ((81, 0), (90, 95), False), ((0, 86), (90, 95), False),
            ((40, 0), (50, 95), True), ((41, 0), (50, 95), False),
        ):
            with self.subTest(used=used, limits=limits):
                candidate = account("other", *used, limits=limits)
                self.assertEqual("other" if is_usable else None, self.chosen(candidate))

    def test_unusable_accounts_are_passed_over_with_a_reason(self):
        for candidate, reason in (
            (account("other", is_used=False), "사용 안 함"),
            (account("other", problem="토큰 만료"), "토큰 만료"),
            (account("other", None, 0), "5시간 사용률을 모름"),
            (account("other", 0, None), "주간 사용률을 모름"),
            (account("other", 85, 0), "5시간 여유가 10%p보다 적음"),
            (account("other", 0, 90), "주간 여유가 10%p보다 적음"),
        ):
            with self.subTest(reason):
                self.assertIn(reason, reason_not_to_use(candidate, NOW))
                self.assertEqual("spare", self.chosen(candidate, account("spare", 70, 80, priority=99)))

    def test_no_candidate_keeps_the_account_and_says_which_limit_was_reached(self):
        decision = decide(account("active", 92, 40), [account("other", is_used=False)], NOW)
        self.assertIsNone(decision.target)
        self.assertIn("옮길 수 있는 계정이 없습니다", decision.reason)
        self.assertIn("5시간 92% (한도 90%)", decision.reason)
        self.assertNotIn("주간", decision.reason)

    def test_candidate_window_past_its_reset_counts_as_empty(self):
        self.assertEqual("other", self.chosen(account("other", 100, 100, resets_in=(0, 0))))

    def test_priority_comes_before_usage(self):
        self.assertEqual("first", self.chosen(
            account("first", 79, 84, priority=1), account("empty", 0, 0, priority=2)))

    def test_less_used_five_hour_band_comes_first(self):
        # 두 번째 계정은 주간 몫이 훨씬 커서 구간이 같으면 먼저 뽑힌다.
        self.assertEqual("low", self.chosen(account("low", 19, 80), account("high", 20, 0)))
        self.assertEqual("high", self.chosen(account("low", 10, 80), account("high", 19, 0)))

    def test_same_band_prefers_the_larger_weekly_share_per_hour(self):
        for left, right, chosen in (
            # 남은 몫이 같으면 먼저 리셋되는 계정
            (account("a", 0, 45, resets_in=(1, 100)), account("b", 0, 45, resets_in=(1, 50)), "b"),
            # 25%p / 10시간 > 85%p / 100시간
            (account("a", 0, 10, resets_in=(1, 100)), account("b", 0, 70, resets_in=(1, 10)), "b"),
            # 몫은 자기 한도에서 뺀다: 70%p > 45%p
            (account("a", 0, 10, limits=(90, 80)), account("b", 0, 50), "a"),
            # 한 시간 안에 리셋되는 두 계정은 남은 시간으로 가르지 않는다
            (account("a", 0, 40, resets_in=(1, 0.9)), account("b", 0, 50, resets_in=(1, 0.1)), "a"),
            # 리셋이 지난 주간 창은 빈 채로 7일이 남은 것으로 본다: 95/168 > 45/100
            (account("a", 0, 90, resets_in=(1, 0)), account("b", 0, 50, resets_in=(1, 100)), "a"),
            (account("a", 0, 0, resets_in=(1, None)), account("b", 0, 35, resets_in=(1, 100)), "b"),
        ):
            with self.subTest(left=left, right=right):
                self.assertEqual(chosen, self.chosen(left, right))

    def test_equal_accounts_are_ordered_by_id(self):
        self.assertEqual("a", self.chosen(account("a"), account("b")))


if __name__ == "__main__":
    unittest.main()
