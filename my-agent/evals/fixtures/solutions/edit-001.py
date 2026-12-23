import pathlib, re
p = pathlib.Path("config.py"); t = p.read_text(encoding="utf-8")
p.write_text(re.sub(r"MAX_STEPS = 24", "MAX_STEPS = 32", t), encoding="utf-8")
