"""HTTP 端到端：登录、补录、整袋发料、幂等重试、台账导出与角色限制。"""

import os
import tempfile
import unittest

_tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
_tmp.close()
os.environ['DATABASE_URL'] = f'sqlite:///{_tmp.name}'

from fastapi.testclient import TestClient

from src.config.database import Session
from src.constants.workflow import Decision, RunStatus
from src.domain.fixtures import demo_rows
from src.domain.project import SPEC, analyze
from src.main import app
from src.models.account import Account
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from sqlalchemy import select


class AssemblyApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()
        with Session.begin() as session:
            admin = session.scalar(select(Account).where(Account.email == 'admin@demo.local'))
            dataset = session.scalar(select(Dataset).where(Dataset.name == SPEC['dataset_name']))
            result = analyze(dataset.rows, {})
            run = Run(label='api-run', dataset_id=dataset.id, created_by=admin.id, created_at='t',
                      status=RunStatus.COMPLETED, settings={'max_rework_ratio': 0.25}, result=result)
            session.add(run)
            session.flush()
            session.add(Review(run_id=run.id, reviewer_id=admin.id, decision=Decision.APPROVED,
                               note='approved', created_at='t'))
            cls.run_id = run.id
        cls.holdout = [row for row in demo_rows() if row['split'] == 'holdout']

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def _token(self, email):
        resp = self.client.post('/api/auth/login', json={'email': email, 'password': 'Demo-2611!'})
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()['access_token']

    def test_full_assembly_flow(self):
        analyst = {'Authorization': f'Bearer {self._token("analyst@demo.local")}'}
        viewer = {'Authorization': f'Bearer {self._token("viewer@demo.local")}'}
        band = '1.00_to_1.50'

        # 无补录先请求发料：返工率 1.0 超上限，停发。
        blocked = self.client.post(f'/api/runs/{self.run_id}/dispense',
                                   json={'idempotency_key': 'http-block', 'planned_band_keys': [band]},
                                   headers=analyst)
        self.assertEqual(blocked.status_code, 201)
        self.assertEqual(blocked.json()['status'], 'blocked')
        self.assertEqual(blocked.json()['issued_pieces'], 0)

        # 补录全部成功。
        trials = [{'piece_id': row['id'], 'band_key': band, 'result': 'ok'} for row in self.holdout]
        recorded = self.client.post(f'/api/runs/{self.run_id}/trials', json={'trials': trials}, headers=analyst)
        self.assertEqual(recorded.status_code, 201, recorded.text)
        self.assertEqual(len(recorded.json()), len(self.holdout))

        # 查阅员不能补录或发料。
        denied = self.client.post(f'/api/runs/{self.run_id}/trials', json={'trials': trials}, headers=viewer)
        self.assertEqual(denied.status_code, 403)

        # 整袋发料成功。
        payload = {'idempotency_key': 'http-issue', 'planned_band_keys': [band]}
        issued = self.client.post(f'/api/runs/{self.run_id}/dispense', json=payload, headers=analyst)
        self.assertEqual(issued.status_code, 201, issued.text)
        body = issued.json()
        self.assertEqual(body['status'], 'issued')
        self.assertTrue(body['lines'])

        # 同幂等键重试：返回原单，不产生新单、不重复扣件。
        retry = self.client.post(f'/api/runs/{self.run_id}/dispense', json=payload, headers=analyst)
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(retry.json()['order_id'], body['order_id'])
        orders = self.client.get(f'/api/runs/{self.run_id}/dispense', headers=analyst).json()
        # 含 blocked 一单 + issued 一单，issued 仅一单。
        self.assertEqual(len([o for o in orders if o['status'] == 'issued']), 1)

        # 台账与 CSV 导出。
        report = self.client.get(f'/api/runs/{self.run_id}/assembly', headers=analyst)
        self.assertEqual(report.status_code, 200)
        keys = {table['key'] for table in report.json()['tables']}
        self.assertEqual(keys, {'merge_bands', 'trial_records', 'rework_ledger',
                                'dispense_orders', 'remaining_bags'})
        export = self.client.get(f'/api/runs/{self.run_id}/assembly/export/remaining_bags', headers=viewer)
        self.assertEqual(export.status_code, 200)
        self.assertTrue(export.text.startswith('﻿'))
        self.assertIn('group_id', export.text)
        # 三袋均已发出，导出里没有 remaining 行。
        self.assertNotIn('remaining', export.text)
        self.assertEqual(export.text.count('issued'), 3)

    def test_unknown_band_rejected(self):
        analyst = {'Authorization': f'Bearer {self._token("analyst@demo.local")}'}
        resp = self.client.post(f'/api/runs/{self.run_id}/dispense',
                                json={'idempotency_key': 'http-bad-band', 'planned_band_keys': ['nope']},
                                headers=analyst)
        self.assertEqual(resp.status_code, 422)


if __name__ == '__main__':
    unittest.main()
