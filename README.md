# 大理石边角料拼板分拣 · yangyang-marble-ward

河埠共享石工坊用外接矩形长短边和色卡明度来配教学用料。后端接收测量 CSV，用历史台账冻结特征缩放，对符合尺寸的待分拣料建立 Ward 树，再比较不同切树簇数下能交接的套件。复核通过后，拣料员可下载成员明细和搁置清单。

## 启动

```bash
cp -n .env.example .env
docker compose build backend
docker compose up -d --no-build --wait
```

| 入口 | 地址或端口 |
|---|---|
| API | `http://127.0.0.1:19437/api` |
| 健康检查 | `http://127.0.0.1:19437/api/health` |
| OpenAPI JSON | `http://127.0.0.1:19437/api/openapi.json` |
| MySQL 宿主机端口 | `17937` |

四个 Compose 服务为 `backend`（Python 3.11、FastAPI）、`worker`（异步分拣）、`db`（MySQL 8.0）和 `redis`（任务通知）。在 `.env` 中用 `BACKEND_PORT`、`DB_PORT` 更改端口，用 `SEED_DEMO` 控制启动时导入演示数据。`JWT_SECRET` 用于签发本地令牌。容器的 MySQL 和 Redis 连接由 `DATABASE_URL`、`REDIS_URL` 配置。

手工导入或复跑演示数据可执行 `docker compose exec -T backend python -m scripts.seed_demo`。默认台账名为 `20261125-河埠石材边角料.csv`。

| 角色 | 账号 | 演示密码 | 权限 |
|---|---|---|---|
| 分析员 `analyst` | `analyst@demo.local` | `Demo-2611!` | 导入台账、提交计算、查看计算结果及下载获批 CSV |
| 复核负责人 `admin` | `admin@demo.local` | `Demo-2611!` | 分析员权限、复核签核和审计查询 |
| 查阅员 `viewer` | `viewer@demo.local` | `Demo-2611!` | 查阅台账、查看获批运行及下载获批 CSV |

## API 工作流

| 操作 | 请求 | 请求或返回内容 |
|---|---|---|
| 获取 CSV 结构和参数 | `GET /api/spec` | 输入列及顺序、运行参数及业务模块 |
| 登录 | `POST /api/auth/login` | 传 `email` 和 `password`，取得 `access_token`，其余业务请求使用 Bearer 认证 |
| 导入台账 | `POST /api/datasets` | JSON 包含 `name` 和 `csv`，其中 `csv` 是完整 CSV 文本 |
| 找到台账 | `GET /api/datasets` | 返回台账编号、名称、行数和校验和 |
| 提交运行 | `POST /api/runs` | 传 `label`、`dataset_id` 和 `settings`，空对象使用默认门槛，返回 HTTP 202 和运行编号 |
| 查看结果 | `GET /api/runs/{id}` | 等待 `status` 为 `completed`，查看 `result.tables`，`failed` 时查看 `error` |
| 签核 | `POST /api/runs/{id}/review` | 管理员提交 `{"decision":"approved","note":"已核对套件与搁置清单"}`，每次完成运行可签核一次 |
| 下载正式 CSV | `GET /api/runs/{id}/export/{key}` | 签核通过后按表键下载 |
| 盲拼补录 | `POST /api/runs/{id}/trials` | 逐件提交 `piece_id`、合并距离档位 `band_key` 与结果 `ok`/`broken`，同件同档只可补录一次 |
| 整袋发料 | `POST /api/runs/{id}/dispense` | 传 `idempotency_key` 与拟发档位，过返工率闸门后从建议套件整袋发最多件；重试同键返回原单 |
| 发料台账 | `GET /api/runs/{id}/dispense` | 列出该运行全部发料单（含被闸门拦下的 blocked 单） |
| 盲拼发料台账 | `GET /api/runs/{id}/assembly` | 分档、补录、返工核算、发料单与余料整袋，按最新补录实时重算 |
| 导出盲拼台账 CSV | `GET /api/runs/{id}/assembly/export/{key}` | 键为 `merge_bands`、`trial_records`、`rework_ledger`、`dispense_orders`、`remaining_bags` |

| 表键 | 用途 |
|---|---|
| `cut_candidates` | 比较簇数、可交接件数、簇内 SSE、切树两侧合并距离 |
| `kit_members` | 每个候选的逐件归组、批次、测量值、交接状态与待核原因 |
| `ward_merges` | 完整合并顺序、左右节点、各步 Ward 距离与 SSE 增量 |
| `scaling` | 历史标尺参数及留出批均值偏移 |
| `set_aside` | 尺寸不足的单件、原始尺寸与搁置原因 |

例如，签核后用查阅员的令牌和运行编号下载成员表。按 `clusters` 筛选已复核的候选，再用 `kit_status` 和 `group_id` 分装。

```bash
curl --fail-with-body -sS \
  -H "Authorization: Bearer ${viewer_token}" \
  "http://127.0.0.1:19437/api/runs/${run_id}/export/kit_members" \
  -o kit-members.csv
```

## 本地开发

领域接口位于 `backend/src/domain/project.py`。`records.py` 校验台账和尺寸，`scaling.py` 冻结历史标尺，`ward.py` 建树，`cuts.py` 比选切树和套件，`reports.py` 生成导出，`assembly.py` 实现盲拼返工核算与整袋发料的纯规则（Ward 距离分档、每留出批一套、返工率闸门、整袋贪心）。角色、运行状态、复核决定、盲拼结果与发料状态分别由 `Role`、`RunStatus`、`Decision`、`TrialResult`、`DispenseStatus` 定义于 `backend/src/constants/workflow.py`，用于鉴权、运行详情、签核及发料。台账用途 `train`、`holdout`、`pending` 定义于领域 `settings.py`，由导入校验和计算入口共用；同处的 `BAND_EDGES` 固定合并距离分档边界，运行参数 `max_rework_ratio`（默认 0.25）是返工批占留出批的比例上限。

在 `backend/` 安装 `requirements.txt` 并配置数据库、Redis 和令牌密钥后，可分别运行 `python -m uvicorn src.main:app --port 19437` 和 `python -m src.worker`。领域规则、服务层（SQLite 内存库）和 HTTP 端到端测试不依赖外部服务，在 `backend/` 下直接运行：

```bash
PYTHONPATH=. python3 -m unittest discover -s tests
```

补录与发料都在事务内对运行行加行锁（`SELECT … FOR UPDATE`）串行化，先提交者生效；发料单带 `(run_id, idempotency_key)` 唯一约束，同键重试返回原单、不重复扣件。新表 `trial_records`、`dispense_orders`、`dispense_lines` 由启动时的 `bootstrap()` 自动创建。

[CSV 示例、Ward 合并代价与交班剧本、盲拼返工与整袋发料规则](BUSINESS.md)
