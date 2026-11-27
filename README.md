# 定尺构件加工与领料平台

把回收建材加工成项目定尺构件的加工 / 领料平台。**逐根排料、逐刀报工、按实际成品签收**：
相同总长度不代表可互换，成品不得跨越禁切区，每刀扣 5mm 锯缝，余料只有实际切出、量测合格且
≥1000mm 才取得独立可回用编号。

- 后端：FastAPI（Python 3.12）+ PostgreSQL 18
- 前端：Vue 3 + Vite + Pinia（含扫码枪 / 锯床模拟端、客户权益门户）
- 交付：Dockerfile + docker-compose（一键启动），另有本地直跑脚本

> **本题新增「客户来料所有权与权益」子系统**（独立于自有库存，绝不把客户来料混进 `bars`）：
> 来料收货与客户实测确认、逐根隔离 / 双方授权后的共同加工池、同级等量代用与**一次结转**的权益移转、
> 毫米权益流水与账实对账、具体退料单（批准预占、真实裁切才扣新锯缝）、分不出实物转待协商、
> 授权开切前撤销、丢失/降级/隐蔽缺陷按受影响权益立补偿案件。详见第 5 节。

---

## 1. 一键启动

### 1.1 Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:8000
```

Compose 会启动 PostgreSQL 18 与应用容器；首次启动自动建表并写入虚构库存与演示账号。
应用容器同时托管构建好的前端页面与 `/api`。

> 本仓库的 Docker 镜像在**当前开发容器内未实际构建**（该容器无 Docker 守护进程）。
> 等价的本地链路（PostgreSQL 18 + FastAPI + 构建后的 Vue）已实际运行并完成验证，见第 5 节。

### 1.2 本地直接运行（已实测）

前置：PostgreSQL 已运行在 `127.0.0.1:5432`（库/用户/密码 `ccdev`）。

```bash
./scripts/run_local.sh
# 打开 http://localhost:8000
```

脚本会：检查/创建 `cutplan` 库 → 建 venv 装依赖 → 构建前端 → 启动后端并托管前端。

前后端分离开发（可选）：

```bash
./scripts/dev_backend.sh          # http://localhost:8000
./scripts/dev_frontend.sh         # http://localhost:5173 （/api 代理到 8000，支持热更新）
```

重置演示数据：

```bash
./scripts/reset_db.sh && ./scripts/dev_backend.sh
```

---

## 2. 测试账号（虚构）

| 账号 | 密码 | 角色 | 可做操作 |
| --- | --- | --- | --- |
| `planner` | `planner123` | 项目负责人 / 工艺员 | 需求录入、排料比较、批准方案、生成领料单、项目签收 |
| `picker` | `picker123` | 领料员 | 扫码领料、确认锁定物理原材、退单 |
| `picker2` | `picker123` | 第二领料员 | 并发领料演示（两人领同一根） |
| `cutter` | `cutter123` | 锯切员 | 开切、分刀报工、结束并登记余料 |
| `inspector` | `inspector123` | 余料验收员 | 实测余料、判定是否取得可回用编号、补录缺陷 |
| `customera` | `cust123` | 来料客户 A（甲钢结构） | 确认实测、**本人签署/撤销混用授权**、逐笔查权益与代用来源、申请退料、查补偿 |
| `customerb` | `cust123` | 来料客户 B（乙机械） | 同上；A/B 共同加工算例的另一方 |

客户账号由种子自动创建；也可用 `POST /api/inbound/customers`（planner）带 `username/password` 新建客户登录账号。

如需在本会话内执行交互式命令，可在 Claude Code 提示符输入 `! command`（例如 `! docker compose up -d`），输出会回到会话。

---

## 3. 核心业务规则（系统如何落地）

| 规则 | 实现位置 |
| --- | --- |
| 原材按物理编号保存材质、等级、实测长度、缺陷禁切区 | `bars` 表；`models.py` |
| 排料逐根进行，禁切区把原材切成可用段，成品不得跨越 | `optimizer.py: BarSnapshot.segments / BarLayout` |
| 每刀扣 5mm 锯缝，切割自料头顺序推进 | `Placement.kerf_mm`、`_plan_segments()` |
| 方案逐根列出切割顺序、合格件、锯缝、预计余料 | `plans` / `plan_bars.segments`（`cut`/`offcut`/`defect`） |
| 两种目标：少领料优先 / 余料回用优先，并说明代价 | `optimizer.solve()` → `comparison.explanation` |
| 领料确认才锁定物理原材（行级锁，防两人领同一根） | `planning.confirm_pick_ticket()`（`SELECT … FOR UPDATE`） |
| 未领整材仍如实保留 | 方案 `untouched_bars`；库存不变 |
| 开切后取消订单不能返库成整材 | `planning.cancel_pick_ticket()`：未切返库、已切保持 `in_process` |
| 分刀报工幂等、防重复切同一件、强制顺序 | `execution.report_cut()`（唯一约束 + 幂等键 + `cut_no` 校验） |
| 成品、余料、损耗、锯缝与领出长度守恒 | `CutJob` 台账 + 每根 `conservation` 校验 |
| 预计余料不是库存；≥1000mm 实测验收才入可回用库 | `Remnant` 状态机；`accept_remnant()` |
| 报废/少切/实测偏短进入处理，由项目方确认补做，不改旧计划 | `ReworkTask`；缺件只在 `recompute_requirement_progress()` 呈现 |

---

## 4. 例题复现（题目算例）

库存：同等级 `6000mm ×2`、`4000mm ×1`；需求：`2500mm ×2` + `1500mm ×2`。

**少领料方案**（领出 10,000mm）

| 原材 | 切割顺序 | 成品 | 锯缝 | 余料 |
| --- | --- | --- | --- | --- |
| Y-A-6000-01 | 0–2500、2505–5005 | 2500×2 | 10 | 990（不足门槛） |
| Y-A-4000-01 | 0–1500、1505–3005 | 1500×2 | 10 | 990（不足门槛） |

**余料回用方案**（领出 12,000mm，多领 2000mm）

| 原材 | 切割顺序 | 成品 | 锯缝 | 余料 |
| --- | --- | --- | --- | --- |
| Y-A-6000-01 | 0–2500、2505–5005 | 2500×2 | 10 | 990（不足门槛） |
| Y-A-6000-02 | 0–1500、1505–3005 | 1500×2 | 10 | **2990（达回用门槛）** |

两案均满足当前订单；代价是少领料方案只剩两段不可回用小料，余料方案多领一根长料、少保留
一根完整长料（例中未领的整材仍如实保留）。可用脚本复现：

```bash
./scripts/reproduce_example.py     # 需后端已在 8000 端口运行
```

---

## 5. 客户来料：收货 · 替代授权 · 消耗结转 · 余料权益 · 退料 · 补偿（本题）

设计选型与完整分录见 [`docs/design.md` 第 7 节](docs/design.md)。本实现采用**权益流水模型**：
权益按 `客户 × 材质 × 等级` 以毫米记账、不绑死某根实物；退料时重新求一组具体可交付材料并最终批准。

### 5.1 两条都必须可办、且不替客户同意混用的路线

- **逐根隔离（默认）**：来料 `custody_mode=isolated / pooled=false`，只能用于本客户订单，容易归还原物。
- **共同加工池 + 获准代用**：必须**双方**都有客户本人签署的有效 `SubstitutionAuthorization`
  （同材质、同级或明确许可等级、等量约定、项目范围覆盖），且物料被显式置为 `pooled`。
  员工只能建 `pending` 邀请；`active` 只能由客户账号在「我的来料权益 → 混用/代用授权」本人签署。
  未授权 / 仅一方授权 / 开切前已撤销，分别返回 409 `isolated_material`、
  `substitution_not_authorized`、`authorization_revoked`，且不扣任何权益或物料。

### 5.2 A/B 数字（与题目逐毫米一致，已被测试与复现脚本断言）

A、B 各带同级 6000mm 一根，锯缝 5mm 各自承担。

- **隔离**：A 切 2400 → 余 3595；B 切 3400 → 余 2595。
- **共同池，两件都从 A 根切**：共耗 2400+3400+2×5 = **5810**，A 根实物余 **190**，B 根完整 **6000**。
  分录（同一 `settlement_group`）：
  - A：`consume −2405`；B 件从 A 根出：A `consume −3405` 与 `substitution_transfer_in +3405` 配对；
  - B：仅一笔 `substitution_transfer_out −3405`（**这一笔既是代用消耗又是权益移转，不再重复扣 B**）。
  - 结果 **A=3595、B=2595，合计 6190 = 实物 190+6000**。
- **A 再从 B 的完整 6000 根裁 3590 退料**：新锯缝 5，权益成本 3595；批准只预占（`returned_net_mm=0`，
  B 根仍 6000、`reserved=3595`），真实裁切后 A→0，B 根 6000→**2405**；2405+原 190 = **B 权益 2595**。

对账恒等式（`GET /api/inbound/reconciliation` 实时校验 `balanced`）：

```
Σ 客户权益(按材质) = Σ 在库来料 remaining_length_mm + Σ 未结丢失案件 affected_equity_mm
```

### 5.3 六个指定的对抗/边界场景如何落地

| 场景 | 系统行为 | 自动化测试 |
| --- | --- | --- |
| 同一原材并发领用 | 客户行锁 + 物料 `FOR UPDATE … populate_existing()` 读最新剩余；一成一败 `insufficient_material`，不双花 | `test_concurrent_claims_on_same_bar` |
| 授权在开切前撤销 | 开切时再次校验双向有效授权 → 409 `authorization_revoked`，零分录；此前代用结转保留 | `test_revoke_before_cut_blocks_new_only` |
| 客户要求整根退回 | `kind=whole` 分配、无新锯缝，批准预占整根，交付后权益清 0、物料 `returned` | `test_whole_bar_return` |
| 来料发现隐蔽缺陷 | `POST /inbound/materials/{id}/defects` 补录禁切区；跨越开切区被 409 `defect_zone_violation` 拦截且不扣料；可立 `hidden_defect` 案件 | `test_hidden_defect_blocks_cut_without_any_posting` |
| 收货单重复扫码 | 扫码幂等返回原单并标 `duplicate`、只累加 `scan_count`；同 `scan_code` 重复建单也返回原单；权益仅 +6000 一次 | `test_duplicate_receipt_scan_and_resubmit_no_double_equity` |
| 分不出合格实物 | 试算 `feasible=false`；批准丢失/不可交付料被 409；转 `negotiation`，`returned_net_mm=0`、权益不动 | `test_return_without_physical_goes_negotiation_not_fake_return` |

另覆盖：隔离/共同池 A/B 精确数字、B 不重复扣款、项目白名单 `project_not_allowed`、
丢失案等量补料与现金核销、超权益立案拒绝、客户门户逐笔追踪、题样一键装载幂等。

### 5.4 页面与操作路径

- **planner 登录**：左侧新增「来料加工 · 所有权与权益」分组 ——
  来料收货/实物（登记、扫码、代客户确认、入池、补缺陷、**一键载入题样 A/B**）、
  客户权益/加工结转（对账恒等式、全部流水、建服务订单、开切结转、代用来源）、
  替代授权（员工邀请/撤销）、退料办理（指定具体实物、自动试算、批准、真实裁切交付、待协商）、补偿案件。
- **客户登录**（`customera/cust123` 或 `customerb/cust123`）：进入「我的来料权益」，
  六个页签逐笔追到余额/冻结/可用、确认实测、本人签署或撤销授权、查看每件成品来自哪根料/谁的代用料、
  申请退料并看是否已真实交还、查看补偿案件。

### 5.5 主要新增 API

```
/api/inbound/customers[/{id}]
/api/inbound/receipts · /receipts/scan · /receipts/{id}/confirm
/api/inbound/materials[/{id}] · /materials/{id}/pool · /materials/{id}/defects
/api/inbound/authorizations[/{id}/revoke]
/api/inbound/service-orders · /api/inbound/processings
/api/inbound/returns · /returns/suggest · /returns/{id}/allocations|approve|deliver|negotiate|cancel
/api/inbound/compensations[/{id}/resolve]
/api/inbound/equity · /api/inbound/reconciliation · /api/inbound/demo/ab
/api/my/overview · /api/my/equity · /api/my/receipts/{id}/confirm
/api/my/authorizations[/{id}/consent|revoke] · /api/my/returns
```

---

## 6. 验证方式与实测结论

### 6.1 后端场景测试（本次实际执行：**29 passed**）

```bash
./scripts/run_tests.sh          # 自动重建 cutplan_test 库并跑全部用例
# 或：cd backend && ./.venv/bin/python -m pytest -q
```

其中原有 **15** 个排料/领料/锯切/余料/签收场景全部保持通过，新增
`backend/tests/test_inbound_ownership.py` 的 **14** 个来料所有权场景，精确覆盖第 5.3 节六类对抗场景与 A/B 数字。

原有 15 个场景覆盖题目要求的五类关键场景，并额外验证两条边界：

1. **两人领同一根**：两份方案含同一物理原材，先确认者锁定；后确认者返回 409 `bar_already_locked`，
   库存中该原材仅有一个持有者。
2. **禁切区恰在成品内部**：排料将成品避开禁切区（从缺陷段之后起切）；若事后补录缺陷使成品跨越，
   锯切报工被 409 `defect_zone_violation` 拒绝，且不扣料。
3. **切到一半退单**：已切原材保持 `in_process`、不返库成整材；未切整材 `available` 返库；
   生成 `cancel` 补做任务，已切成品仍作为实际产出保留。
4. **重复报工**：同一幂等键返回首次结果且不二次扣料；同一成品换键再报返回 `piece_already_cut`；
   乱序报工返回 `out_of_order`。
5. **实测余料不足门槛**：实测 820mm（或 990mm）低于 1000mm → 不生成可回用原材、按损耗登记，
   台账仍守恒；实测 ≥1000mm 则生成新的可用原材编号。
6. 附加：**预计余料不可提前验收**（409 `not_cut_yet`）；**签收缺件/拒收生成补做任务**且旧方案不改写；
   **退单后重排只补缺件**（已切成品抵扣需求，不重复生产）；**余料实测不得超过原材可登记剩余**。

### 6.2 来料 A/B 实时算例脚本（本次实际执行：ALL INBOUND CHECKS PASSED）

先 `./scripts/run_local.sh`（或起 docker compose / 8011 端口的 uvicorn），再：

```bash
CUTPLAN_API=http://127.0.0.1:8000/api \
  backend/.venv/bin/python scripts/reproduce_inbound.py
```

脚本用唯一编号经**真实 HTTP** 自建 A/B 来料、客户本人授权、两次开切结转、对账，再做 3590 退料裁切，
逐断言：A/B=3595/2595、B 仅一次 −3405、实物 190/6000→退料后 190/2405、批准后未交付 `returned_net_mm=0`、
全程 `reconciliation.balanced=true`，末行打印 `ALL INBOUND CHECKS PASSED`。

也可在页面「来料收货 / 实物」右上角点**一键载入题样 A/B（共同加工后）**，直接得到 190+6000 实物与 3595/2595 权益。

### 6.3 前端生产构建（本次实际执行：`✓ built`，含 6 个新页面分包）

```bash
cd frontend && /opt/node-22/bin/npm install --registry=https://registry.npmmirror.com && npm run build
```

### 6.4 既有排料/领料 UI 的 Playwright 脚本（基线交付；本会话未重跑浏览器）

> 说明：当前开发容器缺少运行 Chromium 所需的系统库且无 root 安装权限，因此**本会话没有重新驱动真实浏览器**；
> 新增页面已通过 Vue 生产构建（模板/脚本编译）与上述 14 个 HTTP 场景 + 实时断言脚本验证。
> 以下 Playwright 流程与 `docs/screenshots/` 截图为仓库基线保留，可在具备浏览器依赖的环境复跑。

```bash
cd scripts/ui && npm i && node flow.mjs   # 截图输出到 ui-shots/
```

在真实浏览器中跑通：新建例题需求 → 生成两方案并比较代价 → 批准 → 生成领料单 →
领料员扫码确认锁定 → 锯切员开切 → 两刀报工 → 重复报工被拦截 → 结束登记 990mm 余料 →
长度守恒平衡 → 验收员判为低于门槛不入库 → 物理库存与余料台账状态一致。
另有 `extra.mjs` 复现「两人领同一根」的 409 冲突与项目签收缺件/补做。

实测环境：Linux 容器内 PostgreSQL 18 + FastAPI + 构建后的 Vue；关键页面截图保存在 `docs/screenshots/`。

![排料比较](docs/screenshots/01-plans.png)

![领料锁定](docs/screenshots/02-picking.png)

![分刀报工与守恒](docs/screenshots/03-cutting.png)

![两人领同一根冲突](docs/screenshots/06-conflict.png)

![余料实测验收](docs/screenshots/07-remnant.png)

---

## 7. 目录结构

```
backend/
  app/
    main.py             # FastAPI 入口，托管前端静态文件，挂载 api + inbound 两个路由
    models.py           # 自有库存：物理原材/需求/方案/成品/余料/领料/锯切/签收/补做 + customer 角色
    inbound_models.py   # 【本题】客户/收货单/来料实物/替代授权/服务订单/加工/权益流水/退料/补偿
    services/
      optimizer.py      # 逐根排料求解器（两目标 + 代价说明）
      planning.py       # 需求、排料、领料锁定与退单
      execution.py      # 开切、分刀报工、结束、余料验收、签收
      inbound.py        # 【本题】收货确认、双向授权校验、加工结转、退料分配/裁切、补偿、对账、A/B 样例
      common.py         # 领域异常、编号、进度与库存快照
    routers/api.py      # 自有库存/排料 REST API
    routers/inbound.py  # 【本题】/api/inbound/* 员工端 + /api/my/* 客户自助 API
    seed.py             # 虚构库存、演示账号与 customera/customerb
  tests/                # test_scenarios.py(15) + test_inbound_ownership.py(14)
frontend/
  src/views/            # 既有 8 视图 + 【本题】CustomerPortal + InboundReceipts/Equity/Auth/Returns/Comp
  src/lib/inbound.js    # 来料域状态/类型中文标签
  src/components/       # 原材切割可视化、方案卡片
scripts/
  reproduce_example.py  # 既有排料例题
  reproduce_inbound.py  # 【本题】来料 A/B 权益与 3590 退料全断言实时脚本
  run_tests.sh · run_local.sh · reset_db.sh · ui/
docker-compose.yml · backend/Dockerfile   # 多阶段构建：node 构建前端 -> python 运行并托管 /app/static
```

## 8. 主要 API（全栈项目，不要求 OpenAPI UI，FastAPI 自动生成 `/docs`）

自有库存/排料：

`/api/auth/login` · `/api/requirements` · `/api/requirements/{id}/plans` · `/api/plans/{id}/approve`
· `/api/plans/{id}/pick-tickets` · `/api/pick-tickets/{id}/scan|confirm|cancel` · `/api/plan-bars/{id}/start`
· `/api/cut-jobs/{id}/report|close` · `/api/remnants/{id}/accept` · `/api/requirements/{id}/deliveries`
· `/api/inventory/bars` · `/api/inventory/remnants` · `/api/rework-tasks` · `/api/meta`

客户来料/权益（完整清单见第 5.5 节）：

`/api/inbound/receipts[/scan|/{id}/confirm]` · `/api/inbound/materials/{id}/pool|defects`
· `/api/inbound/authorizations/{id}/revoke` · `/api/inbound/service-orders` · `/api/inbound/processings`
· `/api/inbound/returns/suggest|{id}/allocations|approve|deliver|negotiate` · `/api/inbound/compensations/{id}/resolve`
· `/api/inbound/equity` · `/api/inbound/reconciliation` · `/api/inbound/demo/ab`
· `/api/my/overview|equity|receipts/{id}/confirm|authorizations[/{id}/consent|revoke]|returns`

## 9. 设计取舍与边界

- 默认「同根同定尺」批量切割（换规格少、误切风险低）；当单根同规格无法完成排料时自动放宽为允许同根混切，
  并在方案 `policy` 字段标注 `fallback_mixed`，不会把可行需求误判为不可行。
- 「余料回用优先」只在「少领料长度 + 预算（默认 2000mm）」内搜索，避免为堆余料而无节制多领；预算可通过
  `CUTPLAN_REUSE_EXTRA_ALLOWANCE_MM` 配置。
- 锯缝固定 5mm、余料门槛固定 1000mm，均作为服务端硬约束（不接受前端传入）。
- 全流程写审计日志 `audit_logs`；库存/余料状态机只由实际动作推进，预计余料永不进入可售库存。
- 来料域选**权益流水模型**（非所有权份额段模型）：历史只追加、一次代用结转分组清晰、退料重新求实物分配；
  代价是权益不直接绑某根料，故用「具体退料单批准 + 行锁预占 + 真实裁切才扣权益/锯缝 + 对账恒等式」兜底，
  杜绝把额度当已交还。两种模型的详细比较见 `docs/design.md` 第 7.2 节。
- 混用同意权只在客户本人账号；planner 端授权接口只能产生 `pending` 邀请，无法替客户激活共同加工。
