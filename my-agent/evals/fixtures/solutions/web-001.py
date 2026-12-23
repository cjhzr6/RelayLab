import pathlib
pathlib.Path("index.html").write_text("""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>任务清单</title></head>
<body><h1>任务清单</h1><ul id="list"></ul><button id="add">新增</button></body></html>
""", encoding="utf-8")
