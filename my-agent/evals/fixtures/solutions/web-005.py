import pathlib
pathlib.Path("404.html").write_text("""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>404</title></head><body><h1>页面不存在</h1><a href="index.html">返回首页</a></body></html>
""", encoding="utf-8")
