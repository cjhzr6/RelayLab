import pathlib
p = pathlib.Path("reports"); p.mkdir(exist_ok=True)
(p / "summary.md").write_text("# 概要\n\n步骤：2/2\n", encoding="utf-8")
