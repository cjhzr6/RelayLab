import pathlib
p = pathlib.Path("README.md"); t = p.read_text(encoding="utf-8").rstrip("\n")
t += "\n\n## 修改记录\n\n- MAX_STEPS 当前取值为 24（尚未调整）\n"
p.write_text(t, encoding="utf-8")
