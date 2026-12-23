"""断言辅助：临时库里是否存在发给某个会话的收件箱消息。

用法：``python _checks/inbox_has.py <session>``，退出码 0 表示至少有一条。
"""
import os
import sqlite3
import sys

db = os.path.join(os.getcwd(), ".state.db")
if not os.path.exists(db):
    print("no state db")
    sys.exit(1)
c = sqlite3.connect(db)
n = c.execute("SELECT COUNT(*) FROM inbox WHERE session=?", (sys.argv[1],)).fetchone()[0]
print(f"inbox[{sys.argv[1]}]={n}")
sys.exit(0 if n >= 1 else 1)
