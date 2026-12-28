# -*- coding: utf-8 -*-
"""启动入口。python -m lintrans 或直接 python lintrans/main.py 都能跑。"""
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lintrans.app import main

if __name__ == "__main__":
    main()
