"""别名模块：转厅拼音命名（zhuanting）入口，实现见 domain.transfer。"""
from domain.transfer import *  # noqa: F401,F403
from domain import transfer as _core  # noqa: F401

zhuanting_plan = _core.plan
dangan = _core.archive
qianshou = _core.sign
dingui = _core.admit_late
pinjuan = _core.merge_scrolls
