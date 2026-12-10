@echo off
rem Open Desktop Harness 打包脚本：目录模式 + 无控制台窗口（等价于 pyinstaller -D -w）
rem 通过 harness.spec 打包，确保：
rem   1) harness/sandbox_guard.py 等运行时文件被包含；
rem   2) 项目目录下的 python3.12.10 作为内置 Python 环境随包分发。
cd /d "%~dp0"

if not exist "python3.12.10\python.exe" (
    echo [ERROR] 未找到内置 Python 环境: %~dp0python3.12.10\python.exe
    echo         请确认已把 Python 3.12.10 环境放在项目根目录的 python3.12.10 文件夹。
    pause
    exit /b 1
)

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 未找到 python，请先安装 Python 3.9+ 并加入 PATH
    pause
    exit /b 1
)

python -c "import PySide6" >nul 2>nul
if errorlevel 1 (
    echo [INFO] 安装运行依赖...
    python -m pip install -r requirements.txt
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [INFO] 安装 PyInstaller...
    python -m pip install pyinstaller
)

python -m PyInstaller --noconfirm --clean harness.spec
if errorlevel 1 (
    echo [ERROR] 打包失败，请查看上方日志
    pause
    exit /b 1
)

if not exist "dist\Harness\python3.12.10\python.exe" (
    echo [WARN] 未在产物中找到 python3.12.10，正在从项目目录复制...
    xcopy /E /I /Y /Q "python3.12.10" "dist\Harness\python3.12.10" >nul
)

echo.
echo [OK] 已生成 dist\Harness\Harness.exe
echo      内置 Python 环境：dist\Harness\python3.12.10\python.exe
echo      如需验证打包结果，可执行：
echo      python _sandbox_pack_check.py