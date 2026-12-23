import pathlib
p = pathlib.Path("utils.py"); t = p.read_text(encoding="utf-8")
t = t.replace("def load_cfg():", "def load_cfg() -> dict:")
t = t.replace("def divide(a, b):", "def divide(a: float, b: float) -> float:")
p.write_text(t, encoding="utf-8")
