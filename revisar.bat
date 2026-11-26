@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - revisar perguntas
if not exist ".venv\Scripts\python.exe" (
  echo O ambiente ainda nao foi instalado. Rode primeiro o demo.bat ou o instalar.bat
  pause
  exit /b 1
)
echo Rodando as 130 SQLs de referencia na base e gerando a planilha de conferencia...
echo.
".venv\Scripts\python.exe" -m simjudge revisar
echo.
pause
