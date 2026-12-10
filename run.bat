@echo off
rem ViVi Desktop Harness 启动脚本
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 未找到 python，请先安装 Python 3.9+ 并加入 PATH
    pause
    exit /b 1
)

python -c "import PySide6" >nul 2>nul
if errorlevel 1 (
    echo [INFO] 首次运行，正在安装依赖...
    python -m pip install -r requirements.txt
)

set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
python main.py
if errorlevel 1 pause
