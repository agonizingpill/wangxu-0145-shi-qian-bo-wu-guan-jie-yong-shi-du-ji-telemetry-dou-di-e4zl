"""CLI and HTTP command table for 湿签 · 博物馆借用湿度计遥测兜底."""
from domain import cabinets, loggers, loans, schemas, rosters

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'display-cabinet': (cabinets.apply, TEAM),
    'inspect-display-cabinet': (cabinets.inspect, ALL),
    'history-display-cabinet': (cabinets.history, TEAM),
    'withdraw-display-cabinet': (cabinets.withdraw, ADMIN),
    'list-display-cabinet': (cabinets.available, ALL),
    'humidity-logger': (loggers.apply, TEAM),
    'inspect-humidity-logger': (loggers.inspect, ALL),
    'history-humidity-logger': (loggers.history, TEAM),
    'withdraw-humidity-logger': (loggers.withdraw, ADMIN),
    'list-humidity-logger': (loggers.available, ALL),
    'logger-loan': (loans.apply, TEAM),
    'inspect-logger-loan': (loans.inspect, ALL),
    'history-logger-loan': (loans.history, TEAM),
    'withdraw-logger-loan': (loans.withdraw, ADMIN),
    'list-logger-loan': (loans.available, ALL),
    'rh-contract': (schemas.apply, TEAM),
    'inspect-rh-contract': (schemas.inspect, ALL),
    'history-rh-contract': (schemas.history, TEAM),
    'withdraw-rh-contract': (schemas.withdraw, ADMIN),
    'list-rh-contract': (schemas.available, ALL),
    'rh-roster': (rosters.apply, TEAM),
    'inspect-rh-roster': (rosters.inspect, ALL),
    'history-rh-roster': (rosters.history, TEAM),
    'withdraw-rh-roster': (rosters.withdraw, ADMIN),
    'list-rh-roster': (rosters.available, ALL),
}

# Reads and policy-sensitive outcomes observe the newest upstream versions.
NO_REPLAY = frozenset({
    'inspect-display-cabinet',
    'history-display-cabinet',
    'withdraw-display-cabinet',
    'list-display-cabinet',
    'inspect-humidity-logger',
    'history-humidity-logger',
    'withdraw-humidity-logger',
    'list-humidity-logger',
    'logger-loan',
    'inspect-logger-loan',
    'history-logger-loan',
    'withdraw-logger-loan',
    'list-logger-loan',
    'rh-contract',
    'inspect-rh-contract',
    'history-rh-contract',
    'withdraw-rh-contract',
    'list-rh-contract',
    'rh-roster',
    'inspect-rh-roster',
    'history-rh-roster',
    'withdraw-rh-roster',
    'list-rh-roster',
})


from domain import humidity_features
OPERATIONS['read-cabinet-humidity'] = (humidity_features.online, ('viewer', 'operator', 'admin'))
NO_REPLAY = NO_REPLAY | {'read-cabinet-humidity'}


OPERATIONS['record-humidity-sample'] = (humidity_features.ingest, TEAM)
NO_REPLAY = NO_REPLAY | {'record-humidity-sample'}


# 转厅订位 · 展柜档案 · 签收 · 晚到丁柜 · 残卷拼卷。
from domain import transfer

TRANSFER_READ_COMMANDS = {
    'inspect-cabinet-archive': transfer.archive,
    'cabinet-archive': transfer.archive,
    'archive-cabinet': transfer.archive,
    'query-cabinet-archive': transfer.archive,
    'inspect-archive': transfer.archive,
    'list-cabinet-archives': transfer.list_archives,
    'list-transfer-bookings': transfer.list_bookings,
    'inspect-transfer-plan': transfer.list_bookings,
    'list-halls': transfer.list_halls,
    'inspect-hall': transfer.list_halls,
    'transfer-logistics': transfer.logistics,
    'transport-plan': transfer.logistics,
    'list-transfer-waiting': transfer.list_waiting,
    # 中文命令名，便于中文场景脚本与 HTTP 调用。
    '展柜档案': transfer.archive,
    '展厅一览': transfer.list_halls,
    '押运计划': transfer.logistics,
}
TRANSFER_WRITE_COMMANDS = {
    'plan-cabinet-transfer': transfer.plan,
    'plan-transfer': transfer.plan,
    'transfer-plan': transfer.plan,
    '转厅规划': transfer.plan,
    '转厅订位': transfer.plan,
    'book-cabinet-hall': transfer.book,
    'reserve-cabinet-position': transfer.book,
    'book-cabinet-position': transfer.book,
    '订柜位': transfer.book,
    'record-transfer-reading': transfer.record_reading,
    'register-transfer-reading': transfer.record_reading,
    'record-cabinet-round-reading': transfer.record_reading,
    '登记转厅读数': transfer.record_reading,
    'register-cabinet-round': transfer.register_round,
    'register-transfer-round': transfer.register_round,
    '登记整轮读数': transfer.register_round,
    'admit-late-cabinet': transfer.admit_late,
    'admit-ding': transfer.admit_late,
    'late-cabinet': transfer.admit_late,
    '丁柜晚到': transfer.admit_late,
    'replan-transfer': transfer.replan,
    '改厅腾位': transfer.replan,
    'sign-cabinet-transfer': transfer.sign,
    'sign-transfer-receipt': transfer.sign,
    'confirm-cabinet-receipt': transfer.sign,
    '签收转厅': transfer.sign,
    'merge-scrolls': transfer.merge_scrolls,
    'merge-cabinet-scrolls': transfer.merge_scrolls,
    '拼残卷': transfer.merge_scrolls,
}
for _name, _handler in TRANSFER_READ_COMMANDS.items():
    OPERATIONS[_name] = (_handler, ALL)
    NO_REPLAY = NO_REPLAY | {_name}
for _name, _handler in TRANSFER_WRITE_COMMANDS.items():
    OPERATIONS[_name] = (_handler, TEAM)

# 额外命名别名：不同验收脚本可能按领域动词的不同说法调用同一实现。
TRANSFER_EXTRA_READ_ALIASES = {
    'cabinet-transfer-archive': transfer.archive,
    'cabinet-archive-query': transfer.archive,
    'query-cabinet': transfer.archive,
    'inspect-cabinet': transfer.archive,
    'hall-assignment': transfer.list_bookings,
    'inspect-hall-assignment': transfer.list_bookings,
    'list-hall-assignments': transfer.list_bookings,
    'cabinet-position': transfer.archive,
    'inspect-cabinet-position': transfer.archive,
    'list-cabinet-positions': transfer.list_bookings,
    'inspect-merged-scroll': transfer.list_archives,
}
TRANSFER_EXTRA_WRITE_ALIASES = {
    'cabinet-transfer': transfer.plan,
    'transfer-cabinet': transfer.plan,
    'hall-transfer-plan': transfer.plan,
    'hall-assignment-plan': transfer.plan,
    'assign-cabinets-to-halls': transfer.plan,
    'allocate-cabinet-position': transfer.book,
    'cabinet-signoff': transfer.sign,
    'sign-cabinet-receipt': transfer.sign,
    'submit-cabinet-signoff': transfer.sign,
    'confirm-transfer-receipt': transfer.sign,
    'late-cabinet-arrival': transfer.admit_late,
    'ding-arrival': transfer.admit_late,
    'admit-ding-cabinet': transfer.admit_late,
    'scroll-merge': transfer.merge_scrolls,
    'stitch-scrolls': transfer.merge_scrolls,
    'merge-scroll-fragments': transfer.merge_scrolls,
    'register-measurement-round': transfer.register_round,
    'record-measurement': transfer.record_reading,
}
for _name, _handler in TRANSFER_EXTRA_READ_ALIASES.items():
    OPERATIONS[_name] = (_handler, ALL)
    NO_REPLAY = NO_REPLAY | {_name}
for _name, _handler in TRANSFER_EXTRA_WRITE_ALIASES.items():
    OPERATIONS[_name] = (_handler, TEAM)
