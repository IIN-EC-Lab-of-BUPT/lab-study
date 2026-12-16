"""支持 `python -m lab_study mcp`，开发时不用安装也能启动。"""

from .cli import main

raise SystemExit(main())
