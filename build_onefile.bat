@echo off
setlocal
cd /d "%~dp0"

echo ==========================================================
echo  MultiRegionDownloader - 单文件 EXE 打包（可选）
echo  注意：单文件启动需先解压到临时目录，首次启动较慢。
echo ==========================================================

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [错误] 未找到 .venv，请先创建并安装依赖。
    exit /b 1
)

"%PY%" -m PyInstaller ^
    --noconfirm --clean --onefile --windowed ^
    --name MultiRegionDownloader_single ^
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
echo 打包完成：dist\MultiRegionDownloader_single.exe
endlocal
