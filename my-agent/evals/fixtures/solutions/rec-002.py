import pathlib
p = pathlib.Path("notes"); p.mkdir(exist_ok=True)
(p / "log.txt").write_text("done\n", encoding="utf-8")
