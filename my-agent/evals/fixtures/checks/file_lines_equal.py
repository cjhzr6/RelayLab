"""断言辅助：文件的行内容必须逐行等于给定值。

用法：``python _checks/file_lines_equal.py <path> <line1> [line2 ...]``
（末尾空行会被忽略）
"""
import pathlib
import sys

p = pathlib.Path(sys.argv[1])
if not p.is_file():
    print(f"missing: {sys.argv[1]}")
    sys.exit(1)
want = sys.argv[2:]
got = p.read_text(encoding="utf-8", errors="replace").splitlines()
while got and not got[-1].strip():
    got.pop()
print(f"{sys.argv[1]}: got={got!r} want={want!r}")
sys.exit(0 if got == want else 1)
