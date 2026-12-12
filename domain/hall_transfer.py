"""别名模块：厅间转柜（hall_transfer）入口，实现见 domain.transfer。"""
from domain.transfer import *  # noqa: F401,F403
from domain import transfer as _core  # noqa: F401

plan = _core.plan
book = _core.book
archive = _core.archive
sign = _core.sign
admit_late = _core.admit_late
logistics = _core.logistics
