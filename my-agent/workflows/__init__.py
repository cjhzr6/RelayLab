"""LangGraph 单流程试点（隔离目录）。

约定（任务书 S9）：
- ``agent.py`` 不 import 本目录，主流程一行都不改；
- 整个目录可以删掉，主程序行为不变；
- 对外接口只有 ``engine.start / resume / status``。
"""
