# 帛页装框·织物展框防滑垫预压

把背衬档位和试片停滑压力换成样框预压力及补测清单。

帛页装框展陈接样组 · 8 人，为织物巡展制作同材质样框。接样员按照试片级别、克重和厚度查以前的压机记录，再由台架工按记录逐框调加载力。

- 中衬和薄衬的停滑需求跳变，旧表按等间距档位加压。
- 相同压强换成不同垫面后，台架上应设不同的总加载力。
- 厚度超经验范围的展框与可预压样件混在一起，开工时才发现需要补片。

**上游** 接收同种软垫材料下的防滑试片停滑压强、背衬档、试样厚度、载荷和展框压痕限值。

**下游** 接样组领取压机的三段加载力和停机检查提示，补片工位领取超范围或超过压痕限值的样框。

## 业务接口

| 模块 | 接口 |
|---|---|
| 停滑试片批 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 预压计算单 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 样框压强建议 | `GET /api/domain/frame-press-sheet/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 台架加载表 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 台架档位分派 | `POST /api/runs/{id}/dispatch` 并发分派细档/粗档名额，`GET /api/runs/{id}/dispatch` 读取交接数据，`GET /api/runs/{id}/dispatch-handoff.csv` 导出交接单 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、分派记录 |

## 模型与输入

**累计有序阈值编码与岭回归**

背衬四级按裸背、薄衬、中衬、厚衬排序，以是否达到薄衬、中衬、厚衬三个累计标记表示。与试片载荷和厚度共同标准化输入 α=0.25 岭回归。留出与相同连续字段加等间距整数档位的基线比较。安全预留加至停滑预测值后向上取 0.1 kPa，核对压痕限值，并将合格预计压强乘以垫片总面积换成牛顿。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 试片或样框编号 | text |
| `split` | 用途 | 训练 / 留出 / 待压 |
| `frame` | 展框标样 | text |
| `backing_grade` | 背衬等级 | 裸背 / 薄衬 / 中衬 / 厚衬 |
| `coupon_load_g` | 挂样载荷（g） | 1–500 |
| `fabric_mm` | 织物与背衬实测厚度（mm） | 0.1–8 |
| `surface_limit_kpa` | 允许压强（kPa） | 1–30 |
| `pad_area_cm2` | 单垫接触面积（cm²） | 0.1–20 |
| `pad_count` | 垫片数量 | 2–12 |
| `slip_stop_kpa` | 试片停滑压强（kPa） | 0.1–30 · 可空 |

运行参数 `reserve_kpa` 默认 0.8，范围 0.1–3。加在估算停滑压强上的样框预压余量。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 台架档位分派（细档 / 粗档）

薄纱巡展的小垫面样框总加载力很小。台架粗档按 1 N 步进量化，三段（50%/75%/100%）力在粗档上常被量化成同一个数或零，分不清三段；只有细档（0.01 N 分辨率）能保留三段区别。细档台架全局只有 20 个名额，两个接样员可并发分派。

- **粗档可执行**须同时满足：量化后三段力严格递增且首档为正；三段实际压强相对理想比例（建议预压 × 0.5/0.75/1）的偏差都不超过 0.05 kPa。
- 粗档不可分或压强超差的样框（小垫面为主）按确定顺序占用细档名额；细档 0.01 N 分辨率把压强偏差控制在 0.05 kPa 内，因此小垫面与大垫面在同一预压值下三段比例一致。
- 细档名额占满后仍不可分的样框转人工，交接单写明具体原因（三段重合/为零，或压强超差）。
- 并发安全由数据库事务保证：`(run_id, sample_id)` 唯一约束杜绝重复分派，插入后原子统计细档总数，超额即回滚幂等重试，**重试不重复占名额**，全局细档绝不超过 20。
- 分派规划为 O(n) 纯函数，交接单 CSV 分块流式生成；5,000 个样框规划约 30 ms、内存峰值约 14 MiB，含持久化整轮远低于 10 s / 256 MiB 预算。

交接单逐条写明台架档位（细档/粗档/人工）、是否小垫面、三段加载力（N）与对应实际压强（kPa）、转人工原因及签出接样员。


## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19520/healthz
```

API `http://127.0.0.1:19520`，OpenAPI 入口 `/docs`，数据库端口 `18020`（loopback）。
网关、FastAPI、计算 worker、PostgreSQL 16、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19520/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `帛页_织物样框试片_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 08:20 台架工导出帛页_织物样框试片_2026-11-29.csv。
2. 08:27 接样员核对 104 条训练、32 条留出与 5 个待压件。
3. 08:36 分析员输入 0.8 kPa 预留后提交计算。
4. 08:44 核对中衬停滑压力和两种编码的留出 MAE。
5. 08:52 密绒边样改衬，双层覆样排补片。
6. 09:00 签发蓝经标样预压，按 50%、75%、100% 三级逐档加载。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
