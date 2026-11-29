"""BabelDOC 独立工作进程入口（源码模式）。

主逻辑在 app/core/babeldoc_worker_main.py；打包模式由启动器路由。
用法：python scripts/babeldoc_worker.py '<json payload>'
"""
from app.core.babeldoc_worker_main import main

if __name__ == "__main__":
    main()
