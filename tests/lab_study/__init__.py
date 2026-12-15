"""lab_study 包的离线测试。

新代码采用 src 布局，这里把 src/ 加进导入路径，测试就不需要先 pip install。
运行：python -m unittest discover -s tests/lab_study -t .
"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
