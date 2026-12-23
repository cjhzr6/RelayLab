import pathlib
rows = "".join(f"<tr><td>Q{i}</td><td>{i*100}</td></tr>" for i in (1, 2, 3))
pathlib.Path("dashboard.html").write_text(f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>看板</title></head><body>
<table><thead><tr><th>季度</th><th>收入</th></tr></thead><tbody>{rows}</tbody></table>
</body></html>
""", encoding="utf-8")
