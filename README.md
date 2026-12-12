# 湿签 · 博物馆借用湿度计遥测兜底

临江博物馆把便携湿度记录器借给展陈班组。值班员按出借区间和校对版本读取展柜特征，并据确认读数或保守兜底决定人工复核。

## 工作台命令

| 操作 | HTTP / CLI 命令 | 主输入 | 结果字段 |
|---|---|---|---|
| 展柜保存口径 | `display-cabinet` | room, material, floor_rh, ceil_rh, isolated | baseline, conservancy |
| 借用湿度记录器档案 | `humidity-logger` | serial, protocol, scale_bp, offset_bp | format, calibration |
| 湿度计跨柜借用单 | `logger-loan` | caretaker, start, stop, active | first_at, last_at, loan_state |
| 在线特征契约 | `rh-contract` | request_version, expiry_minutes, quorum | source_protocol, value_origin |
| 馆方保守读数值班配置 | `rh-roster` | reviewer, alternate_rh, max_disagreement_bp | conservative_rh, route |

首次启动需要 Python 3.11.2，无需安装依赖。数据库默认写到 `data/service.sqlite3`。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app commands --role operator
python3 -m app call inspect-rh-roster --body '{"ref": "preservation-jade"}' 
python3 -m unittest
pytest -q
docker compose up -d --build --wait
```

HTTP 的 `POST /session` 接收 `role` 与 `password`，业务指令由 `POST /commands/<命令>` 执行。观测、操作、管理角色的本地开发密码依次为 `viewer-demo`、`operator-demo`、`admin-demo`。

每个业务命令都有 `inspect-`、`history-`、`withdraw-` 和 `list-` 对应入口。首次登记使用 0 版；更新携带 `expected_revision`。查询会逐层核对发布或撤回记录。只有管理角色可撤回记录，历史读取限于操作和管理角色。

运行说明见 [HTTP 命令](docs/http.md)、[持久化](docs/persistence.md)、[业务操作](docs/workflow.md)。采用 MIT 许可证。


## 在线接口

按设备协议换算并校准湿度，班组每次读取只使用本展柜、本借用版及当前时点窗口的样本。样本不足、借用冲突、值差过大及协议不兼容均返回人工复核。

```sh
python3 -m app call read-cabinet-humidity --body '{"roster": "preservation-jade", "read_version": 2, "as_of": "2026-12-10T09:35:00+08:00"}'
```

确认数据的在线传播时，查询 `inspect-rh` 可读取持久化回执。

## 转厅订位与展柜档案（甲乙丙丁）

原展厅漏水后，系统按整轮实测中位湿度为甲、乙、丙三柜在西厅（恒湿 52%）、东厅（恒湿 60%）各两个柜位中订位：甲 52 只进西厅，丙 60 只进东厅，乙两段读数 54/58 的整轮中位在两种段序下均为 56%，与两厅都恰差 4 个百分点（边界允许）。默认首配为甲→西厅 1 位、乙→西厅 2 位、丙→东厅 1 位；按柜号查 `inspect-cabinet-archive`（中文命令 `展柜档案`）即可得到柜湿与预订展厅，签收后档案现址更新为接收厅，随柜湿度计仍用原借单登记。

晚到的丁柜（恒 55%，只适配乙所订的西厅）在乙未签收时触发最小移动重排，让四柜全部进厅（乙改东厅与丙共用押运员，丁进西厅与甲同厅拼残卷）；乙已签收则锁定原厅，丁进入等候队列。两名馆员并发提交乙的签收单或断线重试，都只收敛到一张签收单、一次占位。80 次乙柜档案连查契约要求至少 76 次在 6 毫秒内返回（中位湿度物化、主键点查）。

```sh
python3 -m app transfer-seed     # 装配标准甲乙丙丁场景（幂等）
python3 -m app transfer-demo     # 临时库重放完整叙事并输出核验 JSON
python3 -m app call inspect-cabinet-archive --body '{"cabinet": "乙"}' --role viewer
python3 -m app call plan-cabinet-transfer --body '{"cabinets":["cabinet-jia","cabinet-yi","cabinet-bing"]}'
python3 -m app call 丁柜晚到 --body '{"cabinet": "cabinet-ding"}' --role operator
python3 -m app call 签收转厅 --body '{"cabinet": "乙"}' --role operator --request-key sign-yi-1
```

完整口径、命令与字段见 [转厅业务说明](docs/transfer.md) 与 [请求字段和参照关系](docs/commands-and-fields.md)；验收测试见 `tests/test_transfer.py`。
