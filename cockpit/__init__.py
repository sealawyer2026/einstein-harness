"""cockpit — L5 指挥层：老板的一屏总览 + 四动词遥控 + 定时战报。

- dashboard.py  任务看板：实体状态 / 运行中任务 / 审批队列 / 组织脉搏
- remote.py     远程干预：steer / approve / deny / cancel（手机插话场景）
- briefing.py   定时战报：增量口径（总线 seq 游标）+ 三要素（动作/数字/坑）

依赖单向：cockpit → org / guard / bus / core（只读投影，绝不反向）。
"""

from .dashboard import TaskBoard, TaskRecord, CockpitDashboard
from .remote import RemoteControl, RemoteControlError
from .briefing import Briefing, BriefingGenerator, BriefingState

__all__ = [
    "TaskBoard", "TaskRecord", "CockpitDashboard",
    "RemoteControl", "RemoteControlError",
    "Briefing", "BriefingGenerator", "BriefingState",
]
