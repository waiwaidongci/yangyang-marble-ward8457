"""纯领域规则测试：分档、返工判定、整袋发料与比例闸门。"""

import unittest

from src.domain.assembly import (band_key_for, band_specs, dispense_plan,
                                 evaluate_rework, holdout_sleeves, ready_bags)
from src.domain.fixtures import demo_rows
from src.domain.project import analyze

HOLDOUT = [row for row in demo_rows() if row['split'] == 'holdout']
RESULT = analyze(demo_rows(), {})


class BandTest(unittest.TestCase):
    def test_specs_partition(self):
        specs = band_specs()
        self.assertEqual([spec['key'] for spec in specs],
                         ['le_0.50', '0.50_to_1.00', '1.00_to_1.50', '1.50_to_2.00', 'gt_2.00'])
        self.assertIsNone(specs[0]['lower'])
        self.assertIsNone(specs[-1]['upper'])

    def test_distance_falls_into_right_band_and_boundary_goes_right(self):
        self.assertEqual(band_key_for(0.5), 'le_0.50')          # 边界归右侧档
        self.assertEqual(band_key_for(0.5001), '0.50_to_1.00')
        self.assertEqual(band_key_for(1.5), '1.00_to_1.50')
        self.assertEqual(band_key_for(2.0), '1.50_to_2.00')
        self.assertEqual(band_key_for(9.0), 'gt_2.00')

    def test_bad_edges(self):
        with self.assertRaises(ValueError):
            band_specs((1.0, 1.0))
        with self.assertRaises(ValueError):
            band_key_for(-1)


class SleeveTest(unittest.TestCase):
    def test_one_sleeve_per_lot_sorted(self):
        sleeves = holdout_sleeves(HOLDOUT)
        self.assertEqual(len(sleeves), 3)
        for pieces in sleeves.values():
            self.assertEqual(pieces, sorted(pieces))


class ReworkTest(unittest.TestCase):
    def setUp(self):
        self.sleeves = holdout_sleeves(HOLDOUT)
        self.lots = list(self.sleeves)
        self.band = '1.00_to_1.50'

    def test_not_tried_is_rework(self):
        out = evaluate_rework(HOLDOUT, [], {self.band})
        self.assertEqual(out['rework_lot_count'], 3)
        self.assertEqual(out['rework_ratio'], 1.0)
        self.assertTrue(all(row['reason'] == 'not_tried' for row in out['rows']))

    def test_broken_set_is_rework(self):
        piece = self.sleeves[self.lots[0]][0]
        trials = [{'piece_id': piece, 'band_key': self.band, 'result': 'broken'}]
        out = evaluate_rework(HOLDOUT, trials, {self.band})
        lot_rows = [row for row in out['rows'] if row['lot_id'] == self.lots[0]]
        self.assertEqual(lot_rows[0]['verdict'], 'rework')
        self.assertEqual(lot_rows[0]['reason'], 'broken_set')
        # 其余两套没试，仍是返工，共三套。
        self.assertEqual(out['rework_lot_count'], 3)

    def test_all_ok_passes(self):
        trials = [{'piece_id': piece, 'band_key': self.band, 'result': 'ok'}
                  for pieces in self.sleeves.values() for piece in pieces]
        out = evaluate_rework(HOLDOUT, trials, {self.band})
        self.assertEqual(out['rework_lot_count'], 0)
        self.assertEqual(out['rework_ratio'], 0.0)
        self.assertTrue(all(row['verdict'] == 'pass' for row in out['rows']))

    def test_same_lot_counted_once_across_bands(self):
        # 同一留出批在两个档都返工，也只计一次。
        piece = self.sleeves[self.lots[0]][0]
        trials = [{'piece_id': piece, 'band_key': band, 'result': 'broken'}
                  for band in (self.band, '1.50_to_2.00')]
        # 另外两套在两档全部试成功。
        for lot in self.lots[1:]:
            for piece_id in self.sleeves[lot]:
                for band in (self.band, '1.50_to_2.00'):
                    trials.append({'piece_id': piece_id, 'band_key': band, 'result': 'ok'})
        out = evaluate_rework(HOLDOUT, trials, {self.band, '1.50_to_2.00'})
        self.assertEqual(out['rework_lots'], [self.lots[0]])
        self.assertAlmostEqual(out['rework_ratio'], 1 / 3)

    def test_unknown_piece_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_rework(HOLDOUT, [{'piece_id': 'NOPE', 'band_key': self.band, 'result': 'ok'}],
                            {self.band})


class DispenseTest(unittest.TestCase):
    def setUp(self):
        self.sleeves = holdout_sleeves(HOLDOUT)
        self.bags = ready_bags(RESULT)
        self.band = '1.00_to_1.50'

    def test_ready_bags_are_whole_groups(self):
        self.assertTrue(self.bags)
        for bag in self.bags:
            self.assertEqual(len(bag['piece_ids']), bag['group_pieces'])

    def _passing_trials(self):
        return [{'piece_id': piece, 'band_key': self.band, 'result': 'ok'}
                for pieces in self.sleeves.values() for piece in pieces]

    def test_pass_gate_issues_all_remaining_bags(self):
        plan = dispense_plan(RESULT, HOLDOUT, self._passing_trials(), set(), {self.band}, set(), 0.25)
        self.assertFalse(plan['blocked'])
        self.assertEqual(plan['issued_bags'], self.bags)
        self.assertEqual(plan['remaining_bags'], [])
        self.assertEqual(plan['issued_pieces'], sum(b['group_pieces'] for b in self.bags))

    def test_over_cap_blocks_all_dispense(self):
        # 不补录 => 三套全部返工 => ratio 1.0 超上限，停发且不扣任何件。
        plan = dispense_plan(RESULT, HOLDOUT, [], set(), {self.band}, set(), 0.25)
        self.assertTrue(plan['blocked'])
        self.assertEqual(plan['issued_bags'], [])
        self.assertEqual(plan['issued_pieces'], 0)
        self.assertIn('停发', plan['blocked_reason'])

    def test_issued_only_over_cap_blocks_even_without_new_band(self):
        # 已发档本身已超限：即使本次没有拟发档也停发。
        plan = dispense_plan(RESULT, HOLDOUT, [], {self.band}, set(), set(), 0.25)
        self.assertTrue(plan['blocked'])
        self.assertIn('已发档', plan['blocked_reason'])

    def test_already_issued_bags_excluded_and_no_double_issue(self):
        first = self.bags[0]['group_id']
        plan = dispense_plan(RESULT, HOLDOUT, self._passing_trials(), {self.band}, {self.band},
                             {first}, 0.25)
        issued_ids = {bag['group_id'] for bag in plan['issued_bags']}
        self.assertNotIn(first, issued_ids)
        self.assertEqual(len(plan['issued_bags']), len(self.bags) - 1)

    def test_cap_boundary_inclusive(self):
        # 一套返工 => ratio = 1/3 ≈ 0.333；上限 0.34 放行，0.30 停发。
        piece = self.sleeves[list(self.sleeves)[0]][0]
        trials = self._passing_trials()
        trials = [t for t in trials if t['piece_id'] != piece]
        trials.append({'piece_id': piece, 'band_key': self.band, 'result': 'broken'})
        blocked = dispense_plan(RESULT, HOLDOUT, trials, set(), {self.band}, set(), 0.30)
        allowed = dispense_plan(RESULT, HOLDOUT, trials, set(), {self.band}, set(), 0.34)
        self.assertTrue(blocked['blocked'])
        self.assertFalse(allowed['blocked'])


if __name__ == '__main__':
    unittest.main()
