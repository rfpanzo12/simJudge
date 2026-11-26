@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - avaliacao
if not exist ".venv\Scripts\python.exe" (
  echo O ambiente ainda nao foi instalado. Rode primeiro o arquivo instalar.bat
  pause
  exit /b 1
)
echo Rodando o experimento (C1, C2, C3a e C3b) no conjunto de teste.
echo Pode levar horas. Se parar, rode de novo: ele continua de onde parou.
echo.
".venv\Scripts\python.exe" -m simjudge avaliar %*
echo.
pause
