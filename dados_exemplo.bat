@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - dados de exemplo
if not exist ".venv\Scripts\python.exe" (
  echo O ambiente ainda nao foi instalado. Rode primeiro o arquivo instalar.bat
  pause
  exit /b 1
)
echo Gerando uma base SINTETICA para testar o programa (os numeros sao inventados).
echo.
".venv\Scripts\python.exe" -m simjudge preparar --sintetico
echo.
pause
