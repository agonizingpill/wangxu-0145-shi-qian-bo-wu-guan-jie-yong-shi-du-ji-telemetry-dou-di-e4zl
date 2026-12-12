# 请求字段和参照关系

- `display-cabinet` 读取 room, material, floor_rh, ceil_rh, isolated，关联 无外部记录。示例请求 `{"ref": "cabinet-jade", "room": "临江一厅", "material": "漆木", "floor_rh": 45, "ceil_rh": 57, "isolated": true}`。
- `humidity-logger` 读取 serial, protocol, scale_bp, offset_bp，关联 无外部记录。示例请求 `{"ref": "logger-09", "serial": "RH-M-09", "protocol": 2, "scale_bp": 10000, "offset_bp": 50}`。
- `logger-loan` 读取 caretaker, start, stop, active，关联 cabinets, loggers。示例请求 `{"ref": "loan-jade", "caretaker": "临江藏品组", "start": "2026-12-10T09:00:00+08:00", "stop": "2026-12-11T09:00:00+08:00", "active": true, "cabinets": "cabinet-jade", "loggers": "logger-09"}`。
- `rh-contract` 读取 request_version, expiry_minutes, quorum，关联 loans。示例请求 `{"ref": "contract-jade", "request_version": 2, "expiry_minutes": 30, "quorum": 2, "loans": "loan-jade"}`。
- `rh-roster` 读取 reviewer, alternate_rh, max_disagreement_bp，关联 schemas, cabinets。示例请求 `{"ref": "preservation-jade", "reviewer": "古材组", "alternate_rh": 55, "max_disagreement_bp": 450, "schemas": "contract-jade", "cabinets": "cabinet-jade"}`。

## 转厅订位与展柜档案（`domain.transfer`，迁移 `060_transfer.sql`）

柜号同时接受规范引用（`cabinet-jia/yi/bing/ding`）、中文柜号（`甲/乙/丙/丁`）与 `A/B/C/D`、`jia/yi/...` 别名；展厅接受 `hall-west/西厅/西/west` 与 `hall-east/东厅/东/east`。湿度落库为 bp 整数（1%=100bp），查询结果同时给 `median_rh_bp` 与百分点值 `cabinet_rh/柜湿`。

- `plan-cabinet-transfer`（别名 `transfer-plan`、`转厅规划`）主输入 `cabinets`（柜号列表，缺省为甲乙丙）、`policy`（`greedy` 默认首配 / `transporter` 优先乙丙同厅 / `scrolls` 优先甲乙同厅）、`reason`、`source`。结果含 `assignments`（每柜 `hall_name/预订展厅`、`slot`、`median_rh`、`boundary`）、`synergies`（`scroll_merge`、`shared_transporter`）、`halls` 占用。
- `book-cabinet-hall`（`reserve-cabinet-position`、`订柜位`）主输入 `cabinet`、`hall`、可选 `ref/booking_ref`、`loan_ref`；柜湿与厅湿相差超过 4 个百分点返回 `incompatible_hall`，满位返回 `hall_full`。
- `register-cabinet-round`（`登记整轮读数`）主输入 `cabinet`、`readings`（百分数数字列表，如 `[54]*120+[58]*120`，或 `{seq,rh|rh_bp|value,unit}` 字典列表）、`round`、`base_at`；登记后物化整轮中位。单笔用 `record-transfer-reading`。
- `inspect-cabinet-archive`（`cabinet-archive`、`archive-cabinet`、`query-cabinet-archive`、`展柜档案`）主输入 `cabinet`（或 `ref`/`柜号`）；结果字段 `柜号/label`、`柜湿/cabinet_rh/median_rh`、`预订展厅/booked_hall_name`、`booked_slot`、`现址/current_hall_name`、`status`（measured/booked/rearranged/signed/waiting）、`signoff_ref`。
- `list-cabinet-archives`（`after`、`limit`）、`list-transfer-bookings`（`limit`）、`list-halls`、`list-transfer-waiting`。
- `admit-late-cabinet`（`admit-ding`、`丁柜晚到`）主输入 `cabinet`（缺省丁）、`anchor`（乙柜，缺省 `cabinet-yi`）；返回 `status` 为 `admitted`（直接有空位）、`rearranged`（含 `moves` 腾位）或 `waiting`（乙已签收/无可行重排，丁入队列）。
- `replan-transfer`（`改厅腾位`）主输入 `cabinets`（新到柜列表）；在签收锁定下做最小移动重排。
- `sign-cabinet-transfer`（`sign-transfer-receipt`、`签收转厅`）主输入 `cabinet`、可选 `receipt_ref`、`signer`、`signed_at`、`hall/receiving_hall`；首次返回 `status=signed` 与 `receiving_hall/现址`，重复或并发收敛返回 `status=duplicate` 与原 `receipt_ref`；一柜仅一张签收单、一个槽位。
- `merge-scrolls`（`merge-cabinet-scrolls`、`拼残卷`）主输入 `cabinets`（默认甲乙）、`ref`；要求两柜当前同厅，否则 `co_located_required`；返回按 `(observed_at,seq,cabinet)` 排序的合并 `entries` 与 `reading_count/median_rh`，同 `ref` 同内容重放为 `duplicate`。
- `transfer-logistics`（`transport-plan`、`押运计划`）返回每厅夜车 `trips`、`night_trips`、`yi_bing_shared_transporter` 与 `shared_transporter.saved_night_trips`（乙丙同厅为 1）。

标准场景装配与全流程重放：`python3 -m app transfer-seed`（幂等）、`python3 -m app transfer-demo`。详见 [转厅业务说明](transfer.md)。
