@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - preparar dados do DATASUS
if not exist ".venv\Scripts\python.exe" (
  echo O ambiente ainda nao foi instalado. Rode primeiro o arquivo instalar.bat
  pause
  exit /b 1
)
echo Baixando os arquivos do SIM (DOSC2018 a DOSC2022) e montando a base...
echo.
".venv\Scripts\python.exe" -m simjudge preparar
echo.
pause
