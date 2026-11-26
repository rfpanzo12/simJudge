@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - gerar executavel
if not exist ".venv\Scripts\python.exe" (
  echo O ambiente ainda nao foi instalado. Rode primeiro o arquivo instalar.bat
  pause
  exit /b 1
)
echo Instalando o PyInstaller...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q pyinstaller
if errorlevel 1 (
  echo Falha ao instalar o PyInstaller.
  pause
  exit /b 1
)
echo Gerando o executavel (leva alguns minutos)...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean SimJudge.spec
if errorlevel 1 (
  echo Falha ao gerar o executavel.
  pause
  exit /b 1
)
if exist "config.toml" copy /y "config.toml" "dist\SimJudge\config.toml" >nul
if exist "conjuntos" xcopy /e /i /y "conjuntos" "dist\SimJudge\conjuntos" >nul
if exist "dados\sim_sc.duckdb" (
  if not exist "dist\SimJudge\dados" mkdir "dist\SimJudge\dados"
  copy /y "dados\sim_sc.duckdb" "dist\SimJudge\dados\sim_sc.duckdb" >nul
)
echo.
echo Pronto: dist\SimJudge\SimJudge.exe
echo Para levar para outro computador, copie a pasta dist\SimJudge inteira.
echo O outro computador tambem precisa do Ollama com os modelos instalados.
pause
