"""盲拼与发料的实时台账：补录后余料连同已发档按新记录重算。"""

from sqlalchemy import select

from src.domain.assembly import band_specs, evaluate_rework, ready_bags
from src.domain.settings import BAND_EDGES
from src.models.dispense import DispenseLine, DispenseOrder
from src.models.trial import TrialRecord


def build_assembly_tables(session, run):
    holdout = [row for row in run.dataset_rows() if row['split'] == 'holdout']
    trial_rows = session.scalars(select(TrialRecord).where(TrialRecord.run_id == run.id)
                                 .order_by(TrialRecord.band_key, TrialRecord.lot_id, TrialRecord.piece_id)).all()
    orders = session.scalars(select(DispenseOrder).where(DispenseOrder.run_id == run.id)
                             .order_by(DispenseOrder.id)).all()

    trial_table = {
        'key': 'trial_records', 'title': '盲拼逐件补录记录',
        'columns': ['piece_id', 'lot_id', 'band_key', 'result', 'created_at'],
        'labels': {'piece_id': '留出单件编号', 'lot_id': '留出批次', 'band_key': '合并距离档位',
                   'result': '盲拼结果', 'created_at': '补录时间'},
        'rows': [{'piece_id': row.piece_id, 'lot_id': row.lot_id, 'band_key': row.band_key,
                  'result': row.result, 'created_at': row.created_at} for row in trial_rows],
    }

    issued_band_keys: set[str] = set()
    issued_groups: set[str] = set()
    order_rows = []
    for order in orders:
        lines = session.scalars(select(DispenseLine).where(DispenseLine.order_id == order.id)
                                .order_by(DispenseLine.id)).all()
        if order.status == 'issued':
            issued_band_keys.update(order.planned_band_keys)
            issued_groups.update(line.group_id for line in lines)
        order_rows.append({'order_id': order.id, 'idempotency_key': order.idempotency_key,
                           'status': order.status, 'planned_band_keys': '|'.join(order.planned_band_keys),
                           'rework_ratio': round(order.rework_ratio, 4), 'rework_cap': order.rework_cap,
                           'issued_bags': len(lines), 'issued_pieces': order.issued_pieces,
                           'note': order.note, 'created_at': order.created_at})
    order_table = {
        'key': 'dispense_orders', 'title': '整袋发料单',
        'columns': ['order_id', 'idempotency_key', 'status', 'planned_band_keys', 'rework_ratio',
                    'rework_cap', 'issued_bags', 'issued_pieces', 'note', 'created_at'],
        'labels': {'order_id': '发料单号', 'idempotency_key': '幂等键', 'status': '状态',
                   'planned_band_keys': '拟发档位', 'rework_ratio': '核算返工率', 'rework_cap': '返工比例上限',
                   'issued_bags': '发出袋数', 'issued_pieces': '发出件数', 'note': '说明',
                   'created_at': '创建时间'},
        'rows': order_rows,
    }

    bags = ready_bags(run.result)
    remaining = [bag for bag in bags if bag['group_id'] not in issued_groups]
    remaining_table = {
        'key': 'remaining_bags', 'title': '余料整袋（按最新记录重算）',
        'columns': ['group_id', 'group_pieces', 'piece_ids', 'status'],
        'labels': {'group_id': '候选组编号', 'group_pieces': '组内件数', 'piece_ids': '成员单件',
                   'status': '余料状态'},
        'rows': [{'group_id': bag['group_id'], 'group_pieces': bag['group_pieces'],
                  'piece_ids': '|'.join(bag['piece_ids']),
                  'status': 'issued' if bag['group_id'] in issued_groups else 'remaining'}
                 for bag in bags],
    }

    rework_table = {'key': 'rework_ledger', 'title': '返工核算（已发档）',
                    'columns': ['band_key', 'lot_id', 'sleeve_pieces', 'tried_pieces',
                                'broken_pieces', 'verdict', 'reason'],
                    'labels': {'band_key': '合并距离档位', 'lot_id': '留出批次', 'sleeve_pieces': '套内件数',
                               'tried_pieces': '已试件数', 'broken_pieces': '试坏件数',
                               'verdict': '判定', 'reason': '返工原因'}, 'rows': []}
    if holdout and issued_band_keys:
        trials = [{'piece_id': row.piece_id, 'band_key': row.band_key, 'result': row.result}
                  for row in trial_rows]
        evaluation = evaluate_rework(holdout, trials, issued_band_keys, BAND_EDGES)
        rework_table['rows'] = evaluation['rows']

    band_table = {'key': 'merge_bands', 'title': 'Ward 合并距离分档',
                  'columns': ['key', 'label', 'lower', 'upper'],
                  'labels': {'key': '档位键', 'label': '档位说明', 'lower': '下界（不含）',
                             'upper': '上界（含）'},
                  'rows': band_specs(BAND_EDGES)}
    return [band_table, trial_table, rework_table, order_table, remaining_table]
