"""D-1401 churn budget: the independent oracle reproduces every literal vector."""
import importlib.util
import json
from pathlib import Path
import unittest
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('reconnect_budget', ROOT / 'conformance/control/reconnect_budget.py')
budget = importlib.util.module_from_spec(spec); spec.loader.exec_module(budget)
VECTORS = json.loads((ROOT / 'conformance/control/reconnect-budget-vectors.json').read_text())


class ReconnectBudgetTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(VECTORS['constants'], dict(CHURN_WINDOW=budget.CHURN_WINDOW, CHURN_LIMIT=budget.CHURN_LIMIT,
                                                    HEALTHY_AFTER=budget.HEALTHY_AFTER, HOLD_BASE=budget.HOLD_BASE,
                                                    HOLD_MAX=budget.HOLD_MAX))
        self.assertEqual(VECTORS['constants'], dict(CHURN_WINDOW=60000, CHURN_LIMIT=3, HEALTHY_AFTER=60000,
                                                    HOLD_BASE=30000, HOLD_MAX=300000))

    def test_literal_cases(self):
        self.assertEqual(len({case['name'] for case in VECTORS['cases']}), len(VECTORS['cases']))
        for case in VECTORS['cases']:
            with self.subTest(case=case['name']):
                for step in case['steps']:
                    self.assertEqual(('ended' in step) + ('check' in step), 1, step)
                    self.assertTrue('stored' not in step or 'check' in step, step)
                self.assertEqual(budget.run(case), [step['expect'] for step in case['steps']])

    def test_bounded_under_a_tight_loop(self):
        # 2026-12-10: ~2.5 starts a second, each living 400 ms. However fast the ends
        # arrive, an honoured budget allows CHURN_LIMIT, then one per growing hold.
        state, now, starts = budget.fresh(), 1000000, 0
        while now < 1000000 + 600000:
            state, wait = budget.check(state, now)
            if wait:
                now += wait
                continue
            starts += 1
            state, _ = budget.ended(state, now + 400, 400)
            now += 400
        self.assertLessEqual(starts, budget.CHURN_LIMIT + 5)

    def test_a_healthy_link_is_never_held(self):
        state = budget.fresh()
        for minute in range(10):
            state, hold = budget.ended(state, 1000000 + minute * 60000, budget.HEALTHY_AFTER)
            self.assertEqual(hold, 0)


if __name__ == '__main__':
    unittest.main()
