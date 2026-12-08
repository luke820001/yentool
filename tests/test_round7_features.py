"""
Round 7 feature code: timing and class rules on synthetic arrays (no
database, no network). ASCII only.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "archive", "research"))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

import sandbox_r7_features as ft  # noqa: E402


def _S(n=40):
    nan = np.full(n, np.nan)
    S = {k: {} for k in ("Volume_Lot", "Foreign_Net", "Trust_Net", "Dealer_Net", "fin_bal", "sht_bal")}
    S["Volume_Lot"]["X"] = np.full(n, 100.0)
    S["Foreign_Net"]["X"] = np.arange(n, dtype=float)
    S["Trust_Net"]["X"] = np.where(np.arange(n) % 2 == 0, 5.0, -5.0)
    S["Dealer_Net"]["X"] = nan.copy()
    S["fin_bal"]["X"] = np.arange(n, dtype=float) + 1000.0
    S["sht_bal"]["X"] = np.full(n, 100.0)
    return S


class Timing(unittest.TestCase):
    def test_flow_uses_only_sessions_before_t(self):
        S = _S()
        ci = 30
        f1 = ft.chip_features("X", ci, S)
        S["Foreign_Net"]["X"][ci] = 1e9            # the signal day itself must not matter
        S["Foreign_Net"]["X"][ci + 1] = 1e9
        f2 = ft.chip_features("X", ci, S)
        self.assertEqual(f1["for5"], f2["for5"])
        self.assertAlmostEqual(f1["for5"], sum(range(25, 30)) / 500.0)

    def test_margin_change_uses_t_minus_1_vs_t_minus_6(self):
        S = _S()
        f = ft.chip_features("X", 30, S)
        self.assertAlmostEqual(f["mrg5"], (1000 + 29) / (1000 + 24) - 1)
        self.assertAlmostEqual(f["mrg20"], (1000 + 29) / (1000 + 9) - 1)
        S["fin_bal"]["X"][30] = 1e9                  # signal day balance ignored
        self.assertAlmostEqual(ft.chip_features("X", 30, S)["mrg5"], f["mrg5"])

    def test_small_margin_denominator_is_missing(self):
        S = _S()
        S["fin_bal"]["X"][:] = 50.0
        f = ft.chip_features("X", 30, S)
        self.assertTrue(np.isnan(f["mrg5"]) and np.isnan(f["sht_ratio"]))

    def test_trust_streak_and_first_flag(self):
        S = _S()
        S["Trust_Net"]["X"][:] = -1.0
        S["Trust_Net"]["X"][29] = 3.0                # only t-1 positive, nothing earlier
        f = ft.chip_features("X", 30, S)
        self.assertEqual(f["tru_streak"], 1.0)
        self.assertEqual(f["tru_first"], 1.0)
        S["Trust_Net"]["X"][15] = 3.0
        self.assertEqual(ft.chip_features("X", 30, S)["tru_first"], 0.0)

    def test_missing_flow_days_are_not_zero(self):
        S = _S()
        S["Foreign_Net"]["X"][26:30] = np.nan        # only 1 of 5 days observed
        self.assertTrue(np.isnan(ft.chip_features("X", 30, S)["for5"]))


class Announcements(unittest.TestCase):
    def test_classes_multi_label_and_other(self):
        self.assertIn("buyback", ft.classify("\u8cb7\u56de\u672c\u516c\u53f8\u80a1\u4efd"))
        hit = ft.classify("\u76c8\u9918\u5206\u914d")
        self.assertTrue({"dividend", "results"} <= hit)
        self.assertEqual(ft.classify("zzz"), {"other"})

    def test_window_and_pre_close_rule(self):
        cal = ["2024-01-%02d" % d for d in range(1, 20)]
        ann = {"X": [("2024-01-10", "14:00:00", "\u6cd5\u8aaa\u6703"),     # after 13:30 on t: known
                     ("2024-01-05", "09:00:00", "\u6cd5\u8aaa\u6703"),     # t-5: outside the 5-session window
                     ("2024-01-11", "09:00:00", "\u6cd5\u8aaa\u6703")]}    # after t: not known
        okd = set(cal)
        ci = cal.index("2024-01-10")
        f = ft.announcement_features("X", ci, cal, ann, okd)
        self.assertEqual(f["ann_n"], 1.0)
        self.assertEqual(f["ann_conf"], 1.0)
        self.assertEqual(f["annpre_any"], 0.0)       # the only one was after 13:30
        f2 = ft.announcement_features("X", ci, cal, ann, okd - {"2024-01-08"})
        self.assertEqual(f2["ann_covered"], 0.0)
        self.assertTrue(np.isnan(f2["ann_any"]))


if __name__ == "__main__":
    unittest.main()
