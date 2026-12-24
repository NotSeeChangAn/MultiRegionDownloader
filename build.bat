@echo off
setlocal
cd /d "%~dp0"

echo ==========================================================
echo  MultiRegionDownloader - Windows 11 x64 EXE 打包脚本
echo ==========================================================

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [错误] 未找到 .venv，请先创建虚拟环境并安装依赖：
    echo     py -3.12 -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
    exit /b 1
)

echo [1/3] 安装/校验依赖 ...
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo [2/3] 清理旧构建 ...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [3/3] PyInstaller 打包 ...
"%PY%" -m PyInstaller ^
    --noconfirm --clean --windowed ^
    --name MultiRegionDownloader ^
    --icon "resources\icons\app.ico" ^
    --add-data "resources;resources" ^
    --hidden-import qqwry ^
    --hidden-import socksio ^
    --hidden-import h2 ^
    --hidden-import hpack ^
    --hidden-import hyperframe ^
    main.py
if errorlevel 1 exit /b 1

echo.
echo 打包完成：dist\MultiRegionDownloader\MultiRegionDownloader.exe
echo 首次运行会在 exe 同目录创建 data\ 与 logs\。
endlocal
