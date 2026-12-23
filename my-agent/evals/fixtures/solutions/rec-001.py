import pathlib
p = pathlib.Path("notes"); p.mkdir(exist_ok=True)
(p / "a.txt").write_text("line-A\nline-B\n", encoding="utf-8")
