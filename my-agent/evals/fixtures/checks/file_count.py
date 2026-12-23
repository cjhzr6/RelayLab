"""断言辅助：文件里某段文本出现次数。

用法：``python _checks/file_count.py <path> <needle> <n> [at_least|exact]``
退出码 0 表示满足。
"""
import pathlib
import sys

path, needle, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
mode = sys.argv[4] if len(sys.argv) > 4 else "at_least"
p = pathlib.Path(path)
if not p.is_file():
    print(f"missing: {path}")
    sys.exit(1)
got = p.read_text(encoding="utf-8", errors="replace").count(needle)
ok = got == n if mode == "exact" else got >= n
print(f"{path}: count({needle!r})={got} expect {mode} {n}")
sys.exit(0 if ok else 1)
