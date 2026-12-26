@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
if not exist output mkdir output
echo 啟動翻譯工具（Whisper 會在子程序執行，避免 CUDA 錯誤拖垮視窗）
echo 記錄：%~dp0output\translation_tool.log
echo.
python translation_tool.py
echo.
echo 程式已結束，exit=%ERRORLEVEL%；如果仍有錯誤，請查看 output\translation_tool.log
pause
