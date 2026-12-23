import pathlib
pathlib.Path("form.html").write_text("""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>订阅</title></head><body>
<form id="f"><input id="email" type="email" placeholder="邮箱"><button type="submit">提交</button></form>
<p id="msg"></p>
<script>
document.getElementById("f").addEventListener("submit", function (e) {
  e.preventDefault();
  var v = document.getElementById("email").value.trim();
  document.getElementById("msg").textContent = v ? "已提交" : "邮箱不能为空";
});
</script></body></html>
""", encoding="utf-8")
