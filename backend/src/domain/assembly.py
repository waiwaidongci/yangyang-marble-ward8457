"""盲拼返工判定与整袋发料的纯领域规则。

本模块只依赖标准库，输入都是普通数据结构，方便在没有数据库和 Web 框架时
用 oracle 脚本直接验证。规则对应业务口令：

* 同一门课分次领料；每个留出批（holdout lot）留出一套，按件编号排序。
* 盲拼按 Ward 合并距离落档记录；某档没试或试坏一套，该批在该档算返工。
* 已发档和拟发档合并核算，同一留出批在多个档返工也只计一次。
* 返工率 = 返工批数 / 留出批数；超过比例上限即停发，否则整袋贪心发最多件。
"""

from math import isfinite

# Ward 合并距离分档边界（含下界侧的开区间处理见 band_key_for）。
DEFAULT_BAND_EDGES = (0.5, 1.0, 1.5, 2.0)

# 盲拼记录状态与返工判定原因。
TRIAL_OK = 'ok'
TRIAL_BROKEN = 'broken'
VERDICT_PASS = 'pass'
VERDICT_REWORK = 'rework'
REASON_NOT_TRIED = 'not_tried'
REASON_BROKEN = 'broken_set'


def band_specs(edges: tuple[float, ...] = DEFAULT_BAND_EDGES) -> list[dict]:
    """把分档边界展开为带开闭区间和稳定键的档位描述。"""
    if not edges or any(not isfinite(edge) for edge in edges):
        raise ValueError('合并距离分档边界须为有限数且至少一个。')
    bounds = list(edges)
    if any(bounds[index] >= bounds[index + 1] for index in range(len(bounds) - 1)):
        raise ValueError('合并距离分档边界须严格递增。')
    specs = []
    for index in range(len(bounds) + 1):
        lower = None if index == 0 else bounds[index - 1]
        upper = None if index == len(bounds) else bounds[index]
        if lower is None:
            key = f'le_{upper:.2f}'
            label = f'合并距离 ≤ {upper:g}'
        elif upper is None:
            key = f'gt_{lower:.2f}'
            label = f'合并距离 > {lower:g}'
        else:
            key = f'{lower:.2f}_to_{upper:.2f}'
            label = f'{lower:g} < 合并距离 ≤ {upper:g}'
        specs.append({'key': key, 'label': label, 'lower': lower, 'upper': upper})
    return specs


def band_key_for(distance: float, edges: tuple[float, ...] = DEFAULT_BAND_EDGES) -> str:
    """按 Ward 合并距离返回所在档位键，边界归入右侧档位（d ≤ upper）。"""
    if not isfinite(distance) or distance < 0:
        raise ValueError('合并距离须为非负有限数。')
    for spec in band_specs(edges):
        lower, upper = spec['lower'], spec['upper']
        if (lower is None or distance > lower) and (upper is None or distance <= upper):
            return spec['key']
    raise ValueError('合并距离未能落入任何分档。')


def holdout_sleeves(holdout_rows: list[dict]) -> dict[str, list[str]]:
    """每个留出批构成一套，返回 {lot_id: 排序后的单件编号}。"""
    sleeves: dict[str, list[str]] = {}
    for row in holdout_rows:
        sleeves.setdefault(row['lot_id'], []).append(row['id'])
    for pieces in sleeves.values():
        pieces.sort()
    return dict(sorted(sleeves.items()))


def _piece_sleeve(sleeves: dict[str, list[str]]) -> dict[str, str]:
    return {piece: lot for lot, pieces in sleeves.items() for piece in pieces}


def evaluate_rework(holdout_rows: list[dict], trials: list[dict],
                    scope_band_keys: set[str],
                    edges: tuple[float, ...] = DEFAULT_BAND_EDGES) -> dict:
    """对已发档∪拟发档核算每个留出套的返工情况。

    trials 为补录记录，字段：piece_id、band_key、result（ok/broken）。
    档位在核算范围内但该套没有任何补录，按“没试”判返工；试坏任意一件同样返工。
    """
    sleeves = holdout_sleeves(holdout_rows)
    if not sleeves:
        raise ValueError('台账没有留出标尺批，无法核算盲拼返工。')
    owner = _piece_sleeve(sleeves)
    known_bands = {spec['key'] for spec in band_specs(edges)}
    scope = sorted(set(scope_band_keys))
    unknown = [key for key in scope if key not in known_bands]
    if unknown:
        raise ValueError(f'未知合并距离档位：{", ".join(unknown)}。')

    # (lot, band_key) -> 汇总该套在该档的补录。
    ledger: dict[tuple[str, str], dict] = {}
    for trial in trials:
        lot = owner.get(trial['piece_id'])
        band = trial['band_key']
        if lot is None:
            raise ValueError(f"补录单件 {trial['piece_id']} 不属于任何留出批。")
        if band not in known_bands:
            raise ValueError(f'补录记录使用了未知档位 {band}。')
        entry = ledger.setdefault((lot, band), {'tried': 0, 'broken': 0})
        entry['tried'] += 1
        if trial['result'] == TRIAL_BROKEN:
            entry['broken'] += 1
        elif trial['result'] != TRIAL_OK:
            raise ValueError('盲拼结果须为 ok 或 broken。')

    rows = []
    rework_lots: set[str] = set()
    for band in scope:
        for lot, pieces in sleeves.items():
            entry = ledger.get((lot, band), {'tried': 0, 'broken': 0})
            if entry['tried'] == 0:
                verdict, reason = VERDICT_REWORK, REASON_NOT_TRIED
            elif entry['broken']:
                verdict, reason = VERDICT_REWORK, REASON_BROKEN
            else:
                verdict, reason = VERDICT_PASS, ''
            if verdict == VERDICT_REWORK:
                rework_lots.add(lot)
            rows.append({'band_key': band, 'lot_id': lot, 'sleeve_pieces': len(pieces),
                         'tried_pieces': entry['tried'], 'broken_pieces': entry['broken'],
                         'verdict': verdict, 'reason': reason})

    total_lots = len(sleeves)
    rework_count = len(rework_lots)
    ratio = rework_count / total_lots
    return {'sleeves': sleeves, 'rows': rows, 'scope_band_keys': scope,
            'rework_lots': sorted(rework_lots), 'rework_lot_count': rework_count,
            'total_lot_count': total_lots, 'rework_ratio': ratio}


def ready_bags(run_result: dict) -> list[dict]:
    """从获批建议切法的 kit_members 表提取可整袋发料的 ready 套件。"""
    recommended = next((table for table in run_result['tables']
                        if table['key'] == 'cut_candidates'
                        and any(row.get('recommended') for row in table['rows'])), None)
    if recommended is None:
        return []
    clusters = next(row['clusters'] for row in recommended['rows'] if row.get('recommended'))
    members = next(table for table in run_result['tables'] if table['key'] == 'kit_members')
    grouped: dict[str, list[str]] = {}
    sizes: dict[str, int] = {}
    for row in members['rows']:
        if row['clusters'] != clusters or row['kit_status'] != 'ready':
            continue
        grouped.setdefault(row['group_id'], []).append(row['id'])
        sizes[row['group_id']] = row['group_pieces']
    return [{'group_id': group_id, 'group_pieces': sizes[group_id],
             'piece_ids': sorted(grouped[group_id])} for group_id in sorted(grouped)]


def dispense_plan(run_result: dict, holdout_rows: list[dict], trials: list[dict],
                  issued_band_keys: set[str], planned_band_keys: set[str],
                  issued_group_ids: set[str], rework_cap: float,
                  edges: tuple[float, ...] = DEFAULT_BAND_EDGES) -> dict:
    """返工率闸门通过后，对未发的 ready 整袋贪心发最多件；超限则停发。"""
    if not isfinite(rework_cap) or not 0 <= rework_cap <= 1:
        raise ValueError('返工批比例上限须在 0 至 1 之间。')
    scope = set(issued_band_keys) | set(planned_band_keys)
    evaluation = evaluate_rework(holdout_rows, trials, scope, edges)
    issued_only = evaluate_rework(holdout_rows, trials, set(issued_band_keys), edges) \
        if issued_band_keys else None

    bags = ready_bags(run_result)
    available = [bag for bag in bags if bag['group_id'] not in set(issued_group_ids)]
    ratio = evaluation['rework_ratio']
    # 浮点容差，避免 0.25 之类的上限被二进制尾数误判为超限。
    over_cap = ratio > rework_cap + 1e-12
    already_over = bool(issued_only and issued_only['rework_ratio'] > rework_cap + 1e-12)
    blocked = over_cap or already_over
    chosen = [] if blocked else available
    blocked_reason = ''
    if already_over:
        blocked_reason = '仅已发档核算的返工率已超上限，停发。'
    elif over_cap:
        blocked_reason = '已发档连同拟发档核算的返工率超上限，停发。'
    return {'evaluation': evaluation,
            'issued_only_ratio': issued_only['rework_ratio'] if issued_only else 0.0,
            'rework_cap': rework_cap, 'blocked': blocked, 'blocked_reason': blocked_reason,
            'ready_bags': bags, 'available_bags': available, 'issued_bags': chosen,
            'issued_pieces': sum(bag['group_pieces'] for bag in chosen),
            'remaining_bags': [bag for bag in available if bag not in chosen]}
