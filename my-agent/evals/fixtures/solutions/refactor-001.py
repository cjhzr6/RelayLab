import pathlib
for name in ("config.py", "utils.py"):
    p = pathlib.Path(name)
    p.write_text(p.read_text(encoding="utf-8").replace("DEFAULT_MODEL", "MODEL_NAME"), encoding="utf-8")
