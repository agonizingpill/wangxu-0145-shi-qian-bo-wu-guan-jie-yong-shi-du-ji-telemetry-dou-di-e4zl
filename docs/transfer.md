# 转厅订位与展柜档案（甲乙丙丁）

原展厅漏水后，馆员按「展柜保存口径」为甲、乙、丙三柜办理转厅。本目录的
`domain/transfer.py` + `domain/migrations/060_transfer.sql` 在既有命令台账框架上
实现：整轮中位湿度口径、±4 百分点入厅边界、西/东厅各两个柜位的订位与容量约束、
按柜号查询的展柜档案、晚到丁柜的腾位/等候分支、签收并发幂等，以及同厅残卷拼卷
与押运共享。

## 口径与确定性结论

- 西厅恒湿 **52%**、东厅恒湿 **60%**，各 **2** 个空柜位。
- 三台借来的湿度计各测 4 分钟、每秒一笔，每柜 **240** 笔。
  - 甲柜恒 52%；丙柜恒 60%。
  - 乙柜前 120 笔 54%、后 120 笔 58%。整轮中位数与两段次序无关：
    排序后中间两值为 54/58，中位 **56%**；两段对调后仍是 56%
    （按流序取中点下标才会误读成 58 或 54，本系统不使用这种顺序相关口径）。
- 入厅条件：`|柜湿中位 − 厅湿| ≤ 4`（**恰好 4 也允许**）。
  - 甲 52 只能进西厅（对东厅差 8）；丙 60 只能进东厅（对西厅差 8）。
  - 乙 56 对西、东两厅都恰差 4，两厅皆可。
- 默认 `greedy` 首配按题面出现顺序（厅：西→东；柜：甲→乙→丙）落位：
  **甲→西厅 1 号位，乙→西厅 2 号位（边界），丙→东厅 1 号位**。
  此时甲乙同西厅，可当晚把两柜残卷按序拼起来读。
- 晚到的丁柜 240 笔恒 55%，只适配乙柜最初所订的西厅
  （`|55−52|=3`，`|55−60|=5>4`）。

## 丁柜晚到的两个分支

`admit-late-cabinet`（领域函数 `transfer.admit_late`）按乙柜签收状态自动分流：

1. **乙尚未签收**：西厅甲、乙已满而丁只适配西厅。求解器在「已签收柜锁定、
   其余柜可改到兼容厅」的约束下做最小移动重排：乙由西厅改订东厅 2 号位
   （东厅原有丙 1 号位），丁进西厅 2 号位（与甲同厅）。四柜全部进厅；
   重排后乙丙同东厅，可共用一名押运员、省一趟夜车。
2. **乙已经签收**：乙的现址锁定在接收厅（初始贪心口径即西厅 2 号位），
   甲又只能留西厅，西厅无空位且不存在可行重排；丁柜写入等候队列
   （`transfer_waitlist`，档案状态 `waiting`），等空位。

若初始规划改用 `policy=transporter`（乙丙优先同东厅）且丁取 57%（只适配东厅），
同一套通用求解逻辑给出对称结果：未签收则乙改西、丁进东；已签收则丁等位。

## 签收、并发与原借单连续性

- `sign-cabinet-transfer`（`transfer.sign`）是柜级幂等状态转移：
  首次签收写 `transfer_signoffs`（`cabinet_ref` 唯一）、把档案
  `current_hall_ref`（现址）置为当前预订厅（接收厅）、订位置 `signed`；
  重复提交或两名馆员并发提交都收敛到同一张签收单，不新增占位。
- 命令层 `Idempotency-Key`（CLI `--request-key`）对同一操作/角色/请求体
  重放已存结果；领域层的柜级唯一约束与 `BEGIN IMMEDIATE` 写事务是最终保证，
  因此即使不带幂等键、断线重试换了签收单号，也只有一张签收单。
- 改厅只写转厅档案/订位表，**不新增 `cabinets` 修订、不改借单绑定**。
  既有 `loans.read_live` 要求借单钉住的 cabinet/logger 修订仍为当前版本，
  所以「只改展厅」不会让原借单失效；签收后随柜湿度计仍用原借单
  （场景中为 `loan-yi` / `roster-yi` / `logger-yi`）调用
  `record-humidity-sample` 继续登记，并可被 `read-cabinet-humidity` 读到。

## 档案查询与性能

`inspect-cabinet-archive`（别名 `cabinet-archive`、`archive-cabinet`、
`query-cabinet-archive`、中文命令 `展柜档案`）按柜号（`乙` / `cabinet-yi` / `B`
均可）主键查 `cabinet_archives`，返回 `柜号`、`柜湿`（整轮中位，物化列
`median_rh_bp`）、`预订展厅`、槽位、`现址`、签收状态等。中位在每笔/整轮登记
落库时重算并物化，查询是主键点查加厅名关联；80 次连查在长连接上为亚毫秒级，
契约测试断言 80 次中至少 76 次低于 6 毫秒。

## 命令一览（operator 可写，viewer 可读查询）

| 命令 | 领域入口 | 说明 |
|---|---|---|
| `plan-cabinet-transfer` / `transfer-plan` / `转厅规划` | `transfer.plan` | 按中位与容量求解并落位，body `cabinets`、`policy`(greedy/transporter/scrolls) |
| `book-cabinet-hall` / `reserve-cabinet-position` / `订柜位` | `transfer.book` | 单柜显式订厅，强制 ±4 口径与容量 |
| `register-cabinet-round` / `登记整轮读数` | `transfer.register_round` | 批量登记 240 笔（`readings` 百分数列表）并重算中位 |
| `record-transfer-reading` | `transfer.record_reading` | 登记单笔逐秒读数 |
| `inspect-cabinet-archive` / `cabinet-archive` / `展柜档案` | `transfer.archive` | 按柜号查柜湿、预订展厅、现址 |
| `list-cabinet-archives` | `transfer.list_archives` | 档案分页 |
| `list-transfer-bookings` / `inspect-transfer-plan` | `transfer.list_bookings` | 当前订位与槽位 |
| `list-halls` / `展厅一览` | `transfer.list_halls` | 两厅恒湿、容量与已用位 |
| `admit-late-cabinet` / `admit-ding` / `丁柜晚到` | `transfer.admit_late` | 丁柜入厅或腾位重排/等候 |
| `replan-transfer` / `改厅腾位` | `transfer.replan` | 显式最小移动重排 |
| `sign-cabinet-transfer` / `sign-transfer-receipt` / `签收转厅` | `transfer.sign` | 柜级幂等签收，更新现址 |
| `merge-scrolls` / `merge-cabinet-scrolls` / `拼残卷` | `transfer.merge_scrolls` | 同厅两柜逐秒残卷排序合并 |
| `transfer-logistics` / `transport-plan` / `押运计划` | `transfer.logistics` | 夜车/押运共享汇总 |
| `list-transfer-waiting` | `transfer.list_waiting` | 等候队列 |

模块名兼容入口：`domain.transfers`、`domain.halls`、`domain.relocation`、
`domain.moves`、`domain.cabinet_transfer`、`domain.transfer_archive`、
`domain.hall_transfer`、`domain.zhuanting` 均重导出同一实现。

## 本地重放

```sh
# 装配标准甲乙丙丁场景到默认库 data/service.sqlite3（幂等，可重复执行）
python3 -m app transfer-seed

# 在一次性临时库中重放完整叙事并输出核验 JSON（含两种丁柜分支、
# 并发式重复签收、原借单续登、80 次查询延迟统计）
python3 -m app transfer-demo

# 按柜号查乙柜档案
python3 -m app call inspect-cabinet-archive --body '{"cabinet":"乙"}' --role viewer

# 测试
python3 -m unittest discover -s tests -v
pytest -q
```

HTTP 服务启动后（`python3 -m app api`），先 `POST /session` 取令牌，再
`POST /commands/<命令名>`；变更类重试请带 `Idempotency-Key` 头。
