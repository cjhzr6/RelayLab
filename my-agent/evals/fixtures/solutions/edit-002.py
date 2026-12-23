import pathlib
for name in ("utils.py", "main.py"):
    p = pathlib.Path(name)
    p.write_text(p.read_text(encoding="utf-8").replace("load_cfg", "read_config"), encoding="utf-8")
