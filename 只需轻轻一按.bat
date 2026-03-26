chcp 936 >nul
set "PYTHONUTF8=0"
set "PYTHONIOENCODING=gbk"
@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

set "PYTHON_CMD="
if exist ".venv\Scripts\python.exe" set "PYTHON_CMD=.venv\Scripts\python.exe"
if not defined PYTHON_CMD if exist "venv\Scripts\python.exe" set "PYTHON_CMD=venv\Scripts\python.exe"
if not defined PYTHON_CMD where py >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD where python >nul 2>nul && set "PYTHON_CMD=python"

if not defined PYTHON_CMD (
    echo ==========================================
    echo 未检测到 Python，无法开始自动处理。
    echo 请联系技术人员安装 Python 3 后，再双击此文件。
    echo ==========================================
    echo.
    pause
    exit /b 1
)

echo ==========================================
echo        自动薪资处理程序正在启动
echo ==========================================
echo.
echo 当前目录：%cd%
echo 使用解释器：%PYTHON_CMD%
echo.

call :run_step 1/4 分析准时率 merge.py
if errorlevel 1 goto :failed

call :run_step 2/4 计算薪资并生成日报 insert.py
if errorlevel 1 goto :failed

echo [3/4] 正在归档原始文件...
if not exist "历史原始文件备份" md "历史原始文件备份"

for %%f in (*排班薪资表*.xlsx) do (
    move "%%f" "历史原始文件备份\" >nul 2>nul
)

for %%f in (202*) do (
    if not exist "%%f\" (
        move "%%f" "历史原始文件备份\" >nul 2>nul
    )
)

call :run_step 4/4 更新月度汇总 sum.py
if errorlevel 1 goto :failed

echo.
echo ==========================================
echo 全部处理完成。
echo 结果已写入对应月份文件夹。
echo 原始文件已归档到“历史原始文件备份”。
echo ==========================================
echo.
pause
exit /b 0

:run_step
set "STEP_NO=%~1"
set "STEP_NAME=%~2"
set "STEP_SCRIPT=%~3"
echo [%STEP_NO%] 正在%STEP_NAME%...
call %PYTHON_CMD% "%STEP_SCRIPT%"
if errorlevel 1 (
    echo.
    echo [错误] %STEP_SCRIPT% 执行失败。
    exit /b 1
)
echo.
exit /b 0

:failed
echo.
echo ==========================================
echo 处理中断，请把本窗口内容截图给技术人员。
echo ==========================================
echo.
pause
exit /b 1
