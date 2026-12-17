@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   录音纪要助手 - Windows 打包脚本
echo ==========================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Python。请先安装 Python 3.10 ~ 3.12，安装时勾选 "Add Python to PATH"。
  pause
  exit /b 1
)

if not exist ".venv" (
  echo [1/5] 创建虚拟环境...
  python -m venv .venv
  if errorlevel 1 ( echo 创建虚拟环境失败 & pause & exit /b 1 )
)
call .venv\Scripts\activate.bat

echo [2/5] 安装依赖...
python -m pip install --upgrade pip -q
pip install -q -r requirements.txt pyinstaller
if errorlevel 1 ( echo 依赖安装失败，请检查网络或换用国内镜像源 & pause & exit /b 1 )

echo [3/5] 准备 ffmpeg...
if not exist "ffmpeg.exe" (
  echo     正在下载 ffmpeg（约 80MB）...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' -OutFile 'ffmpeg.zip'"
  if not exist "ffmpeg.zip" (
    echo 下载失败：请手动下载 https://www.gyan.dev/ffmpeg/builds/ 中的 release-essentials 压缩包，
    echo 解压后把 bin\ffmpeg.exe 复制到本目录，然后重新运行本脚本。
    pause
    exit /b 1
  )
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Force 'ffmpeg.zip' 'ffmpeg_tmp'"
  for /d %%D in (ffmpeg_tmp\*) do if exist "%%D\bin\ffmpeg.exe" copy /y "%%D\bin\ffmpeg.exe" "ffmpeg.exe" >nul
  if exist "ffmpeg_tmp" rmdir /s /q "ffmpeg_tmp"
  if exist "ffmpeg.zip" del /q "ffmpeg.zip"
)
if not exist "ffmpeg.exe" (
  echo 未找到 ffmpeg.exe，请手动放置到本目录后重试。
  pause
  exit /b 1
)

echo [4/5] 打包 exe...
pyinstaller --noconfirm --clean --onefile --noconsole --name HuiJi ^
  --add-data "app\static;app\static" ^
  --add-binary "ffmpeg.exe;." ^
  --hidden-import uvicorn.logging ^
  --hidden-import uvicorn.loops.asyncio ^
  --hidden-import uvicorn.protocols.http.h11_impl ^
  --hidden-import uvicorn.protocols.websockets.auto ^
  --hidden-import uvicorn.lifespan.on ^
  run.py
if errorlevel 1 ( echo 打包失败，请查看上面的错误信息 & pause & exit /b 1 )

echo [5/5] 整理产物...
if exist "dist\录音纪要助手.exe" del /q "dist\录音纪要助手.exe"
ren "dist\HuiJi.exe" "录音纪要助手.exe" 2>nul

echo.
echo 打包完成：dist\录音纪要助手.exe
echo 双击运行，首次使用请在「设置」中填写语音识别与大模型的 API Key。
pause
