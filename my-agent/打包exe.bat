@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   打包原生桌面 exe（PyInstaller，耗时数分钟）
echo ============================================

echo [1/3] 构建 ...
python -m PyInstaller --noconfirm --clean --windowed --name "认知智能体" --icon "app.ico" ^
  --collect-all gradio --collect-all gradio_client ^
  --collect-all uvicorn --collect-all fastapi --collect-all starlette ^
  --collect-all openai --collect-all dotenv ^
  --add-data "assets;assets" ^
  --add-data "skills;skills" ^
  --add-data "mcp_servers;mcp_servers" ^
  --add-data ".agents;.agents" ^
  --add-data "mcp_servers.json;." ^
  --add-data "hooks.json;." ^
  desktop.py
if errorlevel 1 goto :fail

echo [2/3] 检查构建产物是否夹带密钥 ...
set LEAK=0
for /f "delims=" %%f in ('dir /s /b "dist\.env" 2^>nul') do (
  echo [泄漏] 产物里含 .env：%%f
  set LEAK=1
)
findstr /s /m /r /c:"sk-[A-Za-z0-9]\{16,\}" "dist\*" >nul 2>&1 && (
  echo [泄漏] dist 内出现疑似 API Key 字符串（sk-...）
  set LEAK=1
)
if "%LEAK%"=="1" goto :leak

echo [3/3] 通过：dist 内无 .env、无 sk- 密钥
echo.
echo 完成：dist\认知智能体.exe
echo 提示：密钥请放在 %APPDATA%\lwcagent\.env，或用环境变量 DEEPSEEK_API_KEY 传入。
pause
exit /b 0

:leak
echo.
echo 构建产物含密钥，已中止发布。
echo 请检查 --add-data 是否又带进了 .env，或代码/日志里是否硬编码了密钥。
pause
exit /b 1

:fail
echo.
echo 构建失败，请查看上面的 PyInstaller 输出。
pause
exit /b 1
