from __future__ import annotations

"""项目根目录 —— 全项目只此一处定义。

拆模块之前 ui_theme 和 app_common 各算了一次 Path(__file__).resolve().parent。
同目录时两者相等，看不出问题；但只要有模块被挪进子包，两边就会算出不同的根，
state_data/ 会分裂成两份，主题记忆和状态文件静默写到不同位置且不报错。
"""

import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # PyInstaller 打包后：数据目录取 exe 所在目录，便于把 state.json / state_data 放到 exe 同级。
    # 源码运行（含 Tkinter 版）不会设置 sys.frozen，行为保持不变。
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent
