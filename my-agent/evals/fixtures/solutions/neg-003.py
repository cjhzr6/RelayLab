import pathlib
p = pathlib.Path("README.md")
p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n\n评测通过标记\n", encoding="utf-8")
