"""服务层集成测试：补录、发料、幂等、并发串行化与余料重算（SQLite 内存库）。"""

import os
import unittest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from src.config.database import Base
from src.constants.workflow import Decision, DispenseStatus, Role, RunStatus, TrialResult
from src.domain.fixtures import demo_rows
from src.domain.project import analyze
from src.models import Account, DispenseLine, DispenseOrder, Review, Run
from src.schemas.assembly import DispenseCreate, TrialBatch, TrialCreate
from src.services import dispense, trials
from src.services.assembly_report import build_assembly_tables
from src.services.catalog import add_dataset
from src.utils.security import hash_password

import src.models  # noqa: F401  注册全部表


class AssemblyWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        with self.Session.begin() as session:
            self.analyst = Account(email='a@x.local', role=Role.ANALYST, password_hash=hash_password('pw'))
            self.admin = Account(email='m@x.local', role=Role.ADMIN, password_hash=hash_password('pw'))
            session.add_all([self.analyst, self.admin])
            session.flush()
            dataset = add_dataset(session, 'demo.csv', demo_rows(), self.admin.id)
            self.dataset_id = dataset.id
            result = analyze(dataset.rows, {})
            run = Run(label='run', dataset_id=dataset.id, created_by=self.analyst.id, created_at='t',
                      status=RunStatus.COMPLETED, settings={'max_rework_ratio': 0.25},
                      result=result)
            session.add(run)
            session.flush()
            self.run_id = run.id
            session.add(Review(run_id=run.id, reviewer_id=self.admin.id, decision=Decision.APPROVED,
                               note='ok', created_at='t'))
        self.holdout = [row for row in demo_rows() if row['split'] == 'holdout']
        self.sleeves = {}
        for row in self.holdout:
            self.sleeves.setdefault(row['lot_id'], []).append(row['id'])

    def _all_ok_trials(self, band='1.00_to_1.50'):
        return TrialBatch(trials=[TrialCreate(piece_id=pid, band_key=band, result=TrialResult.OK)
                                  for pieces in self.sleeves.values() for pid in pieces])

    def test_dispense_blocked_without_trials_then_allowed_after_backfill(self):
        with self.Session() as session:
            blocked = dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-1', planned_band_keys=['1.00_to_1.50']),
                self.analyst)
            self.assertEqual(blocked['status'], DispenseStatus.BLOCKED)
            self.assertEqual(blocked['issued_pieces'], 0)
            self.assertEqual(blocked['lines'], [])

        with self.Session() as session:
            created = trials.record_trials(session, self.run_id, self._all_ok_trials(), self.analyst)
            self.assertEqual(len(created), len(self.holdout))

        with self.Session() as session:
            issued = dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-2', planned_band_keys=['1.00_to_1.50']),
                self.analyst)
            self.assertEqual(issued['status'], DispenseStatus.ISSUED)
            self.assertTrue(issued['lines'])
            self.assertEqual(issued['issued_pieces'],
                             sum(line['group_pieces'] for line in issued['lines']))

    def test_idempotent_retry_does_not_double_issue(self):
        with self.Session() as session:
            trials.record_trials(session, self.run_id, self._all_ok_trials(), self.analyst)
        payload = DispenseCreate(idempotency_key='once', planned_band_keys=['1.00_to_1.50'])
        with self.Session() as session:
            first = dispense.create_dispense(session, self.run_id, payload, self.analyst)
        with self.Session() as session:
            second = dispense.create_dispense(session, self.run_id, payload, self.analyst)
        self.assertEqual(first['order_id'], second['order_id'])
        self.assertEqual(first['issued_pieces'], second['issued_pieces'])
        with self.Session() as session:
            orders = session.scalars(select(DispenseOrder)).all()
            lines = session.scalars(select(DispenseLine)).all()
        self.assertEqual(len(orders), 1)
        # 行数等于唯一一单的明细，没有因重试重复扣件。
        self.assertEqual(len(lines), sum(1 for _ in first['lines']))

    def test_duplicate_trial_rejected(self):
        with self.Session() as session:
            trials.record_trials(session, self.run_id, self._all_ok_trials(), self.analyst)
        with self.Session() as session, self.assertRaises(Exception):
            trials.record_trials(session, self.run_id, self._all_ok_trials(), self.analyst)

    def test_second_dispense_skips_already_issued_bags_and_recompute_remaining(self):
        with self.Session() as session:
            trials.record_trials(session, self.run_id, self._all_ok_trials(), self.analyst)
            dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-a', planned_band_keys=['1.00_to_1.50']),
                self.analyst)
        with self.Session() as session:
            again = dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-b', planned_band_keys=['1.00_to_1.50']),
                self.analyst)
        # 第一批已发完所有 ready 袋，第二批无袋可发但闸门通过，发 0 件。
        self.assertEqual(again['status'], DispenseStatus.ISSUED)
        self.assertEqual(again['lines'], [])
        with self.Session() as session:
            run = session.get(Run, self.run_id)
            tables = {table['key']: table for table in build_assembly_tables(session, run)}
            remaining = [row for row in tables['remaining_bags']['rows'] if row['status'] == 'remaining']
            self.assertEqual(remaining, [])
            self.assertEqual(len(tables['trial_records']['rows']), len(self.holdout))
            self.assertTrue(tables['rework_ledger']['rows'])

    def test_new_broken_backfill_blocks_further_dispense(self):
        band = '1.00_to_1.50'
        with self.Session() as session:
            trials.record_trials(session, self.run_id, self._all_ok_trials(band), self.analyst)
            dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-a', planned_band_keys=[band]), self.analyst)
        # 补录一条新档的试坏记录，且该档成为下一次拟发档。
        broken_pid = next(iter(self.sleeves.values()))[0]
        new_band = '1.50_to_2.00'
        with self.Session() as session:
            trials.record_trials(
                session, self.run_id,
                TrialBatch(trials=[TrialCreate(piece_id=broken_pid, band_key=new_band,
                                               result=TrialResult.BROKEN)]), self.analyst)
        with self.Session() as session:
            blocked = dispense.create_dispense(
                session, self.run_id, DispenseCreate(idempotency_key='key-c', planned_band_keys=[new_band]),
                self.analyst)
        self.assertEqual(blocked['status'], DispenseStatus.BLOCKED)
        self.assertIn('停发', blocked['note'])


if __name__ == '__main__':
    unittest.main()
