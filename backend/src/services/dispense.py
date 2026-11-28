"""整袋发料：返工率闸门 + 贪心整袋发最多件，幂等重试不重复扣件。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import Decision, DispenseStatus, RunStatus
from src.domain.assembly import band_specs, dispense_plan
from src.domain.settings import BAND_EDGES
from src.models.dispense import DispenseLine, DispenseOrder
from src.models.review import Review
from src.models.run import Run
from src.models.trial import TrialRecord
from src.services.audit import record
from src.utils.time import utc_stamp


def _locked_approved_run(session, run_id):
    run = session.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if run is None:
        raise LookupError('找不到运行')
    review = session.get(Review, run_id)
    if run.status != RunStatus.COMPLETED or review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '仅复核通过且计算成功的运行可整袋发料')
    return run


def _order_info(order, lines):
    return {'order_id': order.id, 'idempotency_key': order.idempotency_key, 'status': order.status,
            'planned_band_keys': order.planned_band_keys, 'rework_ratio': order.rework_ratio,
            'rework_cap': order.rework_cap, 'issued_pieces': order.issued_pieces, 'note': order.note,
            'lines': [{'group_id': line.group_id, 'group_pieces': line.group_pieces,
                       'piece_ids': line.piece_ids} for line in lines],
            'created_at': order.created_at}


def order_status(session, run_id):
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError('找不到运行')
    orders = session.scalars(select(DispenseOrder).where(DispenseOrder.run_id == run_id)
                             .order_by(DispenseOrder.id)).all()
    result = []
    for order in orders:
        lines = session.scalars(select(DispenseLine).where(DispenseLine.order_id == order.id)
                                .order_by(DispenseLine.id)).all()
        result.append(_order_info(order, lines))
    return result


def create_dispense(session, run_id, payload, actor):
    run = _locked_approved_run(session, run_id)

    # 幂等：同一运行同一键的重试直接回原单，绝不再次扣件。
    existing = session.scalar(select(DispenseOrder).where(
        DispenseOrder.run_id == run_id, DispenseOrder.idempotency_key == payload.idempotency_key))
    if existing is not None:
        lines = session.scalars(select(DispenseLine).where(DispenseLine.order_id == existing.id)
                                .order_by(DispenseLine.id)).all()
        return _order_info(existing, lines)

    known_bands = {spec['key'] for spec in band_specs(BAND_EDGES)}
    planned = list(dict.fromkeys(payload.planned_band_keys))
    unknown = [key for key in planned if key not in known_bands]
    if unknown:
        raise HTTPException(422, f'未知合并距离档位：{", ".join(unknown)}')

    holdout = [row for row in run.dataset_rows() if row['split'] == 'holdout']
    if not holdout:
        raise HTTPException(409, '该台账没有留出标尺批，无法核算返工比例')

    trial_rows = session.scalars(select(TrialRecord).where(TrialRecord.run_id == run_id)).all()
    trials = [{'piece_id': row.piece_id, 'band_key': row.band_key, 'result': row.result} for row in trial_rows]

    prior_orders = session.scalars(select(DispenseOrder).where(
        DispenseOrder.run_id == run_id, DispenseOrder.status == DispenseStatus.ISSUED)).all()
    issued_band_keys: set[str] = set()
    issued_group_ids: set[str] = set()
    for order in prior_orders:
        issued_band_keys.update(order.planned_band_keys)
        for line in session.scalars(select(DispenseLine).where(DispenseLine.order_id == order.id)):
            issued_group_ids.add(line.group_id)

    cap = run.settings.get('max_rework_ratio', 0.25)
    plan = dispense_plan(run.result, holdout, trials, issued_band_keys, set(planned),
                         issued_group_ids, cap, BAND_EDGES)

    order = DispenseOrder(run_id=run_id, idempotency_key=payload.idempotency_key,
                          status=DispenseStatus.BLOCKED if plan['blocked'] else DispenseStatus.ISSUED,
                          planned_band_keys=planned, rework_ratio=plan['evaluation']['rework_ratio'],
                          rework_cap=cap, issued_pieces=plan['issued_pieces'],
                          note=plan['blocked_reason'] or f"整袋发出 {len(plan['issued_bags'])} 袋共 {plan['issued_pieces']} 件。",
                          created_by=actor.id, created_at=utc_stamp())
    session.add(order)
    session.flush()
    for bag in plan['issued_bags']:
        session.add(DispenseLine(order_id=order.id, group_id=bag['group_id'],
                                 group_pieces=bag['group_pieces'], piece_ids=bag['piece_ids']))
    record(session, 'dispense.' + order.status, run_id, actor.id)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, '发料请求与并发补录冲突，请刷新后重试')
    lines = session.scalars(select(DispenseLine).where(DispenseLine.order_id == order.id)
                            .order_by(DispenseLine.id)).all()
    return _order_info(order, lines)
