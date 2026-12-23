import pathlib
p = pathlib.Path("utils.py"); t = p.read_text(encoding="utf-8")
t = t.replace("def divide(a, b):\n    return a / b",
              "def divide(a, b):\n    if b == 0:\n        return None\n    return a / b")
p.write_text(t, encoding="utf-8")
