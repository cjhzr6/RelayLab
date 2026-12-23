"""断言辅助：临时库里是否存在某个会话（前缀匹配）的 run。

用法：``python _checks/runs_has_session.py sub2``，退出码 0 表示存在。
"""
import os
import sqlite3
import sys

db = os.path.join(os.getcwd(), ".state.db")
if not os.path.exists(db):
    print("no state db")
    sys.exit(1)
c = sqlite3.connect(db)
rows = c.execute("SELECT id, session FROM runs").fetchall()
hit = [r for r in rows if str(r[1]).startswith(sys.argv[1])]
print(f"runs={len(rows)} matching[{sys.argv[1]}]={len(hit)}")
sys.exit(0 if hit else 1)
