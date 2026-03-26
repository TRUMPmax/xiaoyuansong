@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion
set "PYTHONUTF8=0"
set "PYTHONIOENCODING=gbk"
cd /d "%~dp0"

set "PYTHON_CMD="
if exist ".venv\Scripts\python.exe" set "PYTHON_CMD=.venv\Scripts\python.exe"
if not defined PYTHON_CMD if exist "venv\Scripts\python.exe" set "PYTHON_CMD=venv\Scripts\python.exe"
if not defined PYTHON_CMD where py >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD where python >nul 2>nul && set "PYTHON_CMD=python"

if not defined PYTHON_CMD (
    echo ==========================================
    echo 未检测到 Python，无法开始月度汇总。
    echo 请联系技术人员安装 Python 3 后，再双击此文件。
    echo ==========================================
    echo.
    pause
    exit /b 1
)

echo ==========================================
echo        月度汇总程序正在启动
echo ==========================================
echo.
echo 当前目录：%cd%
echo 使用解释器：%PYTHON_CMD%
echo.

call %PYTHON_CMD% "sum.py"
if errorlevel 1 goto :failed

echo.
echo ==========================================
echo 月度汇总已完成。
echo 结果已写入各月份文件夹。
echo ==========================================
echo.
pause
exit /b 0

:failed
echo.
echo ==========================================
echo 月度汇总执行失败，请把本窗口内容截图给技术人员。
echo ==========================================
echo.
pause
exit /b 1