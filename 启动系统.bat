@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem 依次尝试真实解释器；注意 Windows 自带的 python.exe 可能只是应用商店占位程序，
rem 直接 where python 会命中它并报「Python was not found」，因此逐个验证能否真正执行。
set "PY="
call :try "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
call :try "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :try "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :try "C:\Python314\python.exe"
call :try "C:\Python313\python.exe"
call :try "python"
call :try "python3"
if not defined PY (
  echo [错误] 未找到可用的 Python，请安装 Python 3.12 及以上版本。
  pause
  exit /b 1
)

echo 使用解释器：%PY%
"%PY%" -c "import flask, pandas, numpy, sklearn" >nul 2>nul
if errorlevel 1 (
  echo [提示] 缺少依赖，请先执行： pip install flask pandas numpy scikit-learn
  pause
  exit /b 1
)

if not exist "data\aqi.db" (
  echo 未找到分析库，正在生成数据管线……
  "%PY%" scripts\build_data.py
  if errorlevel 1 ( pause & exit /b 1 )
)

echo.
echo 正在启动系统，稍后浏览器会自动打开 http://127.0.0.1:5000
echo 按 Ctrl+C 停止服务。
echo.
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:5000"
"%PY%" app.py --port 5000

pause
exit /b 0

:try
if defined PY exit /b 0
if "%~1"=="python" goto :try_bare
if "%~1"=="python3" goto :try_bare
if not exist "%~1" exit /b 0
"%~1" -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0
:try_bare
where "%~1" >nul 2>nul || exit /b 0
"%~1" -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0
