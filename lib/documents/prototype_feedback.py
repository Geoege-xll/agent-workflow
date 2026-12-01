"""旧反馈模块的兼容入口。"""

import sys

from lib.prototype import feedback

# 旧调用方能导入原有名称，也能在同一模块对象上替换依赖。
sys.modules[__name__] = feedback
