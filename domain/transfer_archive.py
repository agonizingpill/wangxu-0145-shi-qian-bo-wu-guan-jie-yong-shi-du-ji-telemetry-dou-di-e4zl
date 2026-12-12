"""别名模块：展柜档案（transfer_archive）查询入口，实现见 domain.transfer。"""
from domain.transfer import *  # noqa: F401,F403
from domain import transfer as _core  # noqa: F401

archive = _core.archive
list_archives = _core.list_archives
plan = _core.plan
sign = _core.sign
admit_late = _core.admit_late
