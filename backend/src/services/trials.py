"""盲拼补录：对运行行加锁后逐件写入，保证与发料请求串行、先确认者生效。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import Decision, RunStatus
from src.domain.assembly import band_specs
from src.domain.settings import BAND_EDGES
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
        raise HTTPException(409, '仅复核通过且计算成功的运行可补录盲拼结果')
    return run


def _holdout_map(run):
    rows = [row for row in run.dataset_rows() if row['split'] == 'holdout']
    return {row['id']: row for row in rows}


def record_trials(session, run_id, payload, actor):
    run = _locked_approved_run(session, run_id)
    holdout = _holdout_map(run)
    if not holdout:
        raise HTTPException(409, '该台账没有留出标尺批，无法补录盲拼结果')
    known_bands = {spec['key'] for spec in band_specs(BAND_EDGES)}

    incoming = [(item.piece_id, item.band_key) for item in payload.trials]
    if len(set(incoming)) != len(incoming):
        raise HTTPException(409, '同一单件在同一档位的补录在本次请求中重复')
    for piece_id, band_key in incoming:
        if band_key not in known_bands:
            raise HTTPException(422, f'未知合并距离档位：{band_key}')
        if piece_id not in holdout:
            raise HTTPException(422, f'补录单件 {piece_id} 不属于该运行的留出批')

    existing = session.scalars(select(TrialRecord).where(TrialRecord.run_id == run_id))
    taken = {(row.piece_id, row.band_key) for row in existing}
    duplicated = sorted(set(incoming) & taken)
    if duplicated:
        raise HTTPException(409, f'这些单件档位已补录：{duplicated}')

    stamp = utc_stamp()
    created = []
    for item in payload.trials:
        row = TrialRecord(run_id=run_id, piece_id=item.piece_id, lot_id=holdout[item.piece_id]['lot_id'],
                          band_key=item.band_key, result=item.result.value, recorded_by=actor.id, created_at=stamp)
        session.add(row)
        created.append(row)
    record(session, 'trial.recorded', run_id, actor.id)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, '盲拼补录与并发请求冲突，请刷新后重试')
    return created
