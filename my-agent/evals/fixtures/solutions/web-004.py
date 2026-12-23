import pathlib
p = pathlib.Path("broken.html"); t = p.read_text(encoding="utf-8")
t = t.replace("<p>这张卡片缺少闭合标签", "<p>这张卡片已经修好</p>")
p.write_text(t, encoding="utf-8")
