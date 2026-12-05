"""命令行入口：全局选项在前，子命令在后。"""

import sys

from data_kratos.app import run_cli

sys.exit(run_cli())
