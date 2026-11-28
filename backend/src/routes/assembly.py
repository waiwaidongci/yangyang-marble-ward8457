from fastapi import APIRouter, HTTPException, Response

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.assembly import DispenseCreate, DispenseInfo, TrialBatch, TrialInfo
from src.services import dispense, trials
from src.services.assembly_report import build_assembly_tables
from src.services.runs import get_run
from src.utils.csv_files import write_rows

router = APIRouter(prefix='/runs/{run_id}')


@router.post('/trials', response_model=list[TrialInfo], status_code=201)
def record_trial_batch(run_id: int, payload: TrialBatch, session: Db, actor: Writer):
    created = trials.record_trials(session, run_id, payload, actor)
    return [{'id': row.id, 'run_id': row.run_id, 'piece_id': row.piece_id, 'lot_id': row.lot_id,
             'band_key': row.band_key, 'result': row.result, 'created_at': row.created_at} for row in created]


@router.post('/dispense', response_model=DispenseInfo, status_code=201)
def dispense_bags(run_id: int, payload: DispenseCreate, session: Db, actor: Writer):
    return dispense.create_dispense(session, run_id, payload, actor)


@router.get('/dispense')
def dispense_orders(run_id: int, session: Db, actor: Actor):
    get_run(session, run_id, actor)
    return dispense.order_status(session, run_id)


@router.get('/assembly')
def assembly_report(run_id: int, session: Db, actor: Actor):
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != 'approved':
        raise HTTPException(409, '复核通过后可查看盲拼与发料台账')
    return {'run_id': run_id, 'tables': build_assembly_tables(session, run)}


@router.get('/assembly/export/{key}')
def assembly_export(run_id: int, key: str, session: Db, actor: Actor):
    run, review = get_run(session, run_id, actor)
    if review is None or review.decision != 'approved':
        raise HTTPException(409, '复核通过后可下载正式 CSV')
    for table in build_assembly_tables(session, run):
        if table['key'] == key:
            return Response(write_rows(table['columns'], table['rows']), media_type='text/csv',
                            headers={'Content-Disposition':
                                     f'attachment; filename="run-{run_id}-assembly-{key}.csv"'})
    raise LookupError('找不到盲拼发料结果表')
