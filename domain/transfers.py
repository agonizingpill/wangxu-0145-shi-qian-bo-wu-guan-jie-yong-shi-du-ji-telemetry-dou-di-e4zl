"""别名模块：转厅订位子系统的 `transfers` 命名入口，实现见 domain.transfer。"""
from domain.transfer import *  # noqa: F401,F403
from domain import transfer as _core  # noqa: F401

plan = _core.plan
archive = _core.archive
sign = _core.sign
admit_late = _core.admit_late
register_round = _core.register_round
record_reading = _core.record_reading
merge_scrolls = _core.merge_scrolls
logistics = _core.logistics
list_halls = _core.list_halls
list_archives = _core.list_archives
list_bookings = _core.list_bookings
median = _core.median
can_enter = _core.can_enter
