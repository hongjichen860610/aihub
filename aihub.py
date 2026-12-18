#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI Hub —— 本地统一面板，管理 Ollama / Claude Code / OpenClaw / 本地项目。

用法：python3 aihub.py
仅使用 Python 标准库，无第三方依赖。
"""

import argparse

from hub import __version__
from hub.core import BASE_DIR
from hub.database import export_initial
from hub.server import main


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Hub 本地面板")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--export-initial", metavar="DIR", help="把首次迁移备份导出到新目录")
    args = parser.parse_args()
    if args.export_initial:
        export_initial(BASE_DIR, args.export_initial)
    else:
        main()
