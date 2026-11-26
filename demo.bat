@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - demonstracao

if exist ".venv\Scripts\python.exe" goto :bibliotecas
set "PY="
for %%V in (3.12 3.13 3.11) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Nao encontrei o Python 3.11, 3.12 ou 3.13.
  echo Instale o Python 3.12 em https://www.python.org/downloads/
  echo Na instalacao, marque a opcao "Add python.exe to PATH". Depois rode este arquivo de novo.
  pause
  exit /b 1
)
echo Preparando o ambiente com %PY%, so na primeira vez...
%PY% -m venv .venv
if errorlevel 1 goto :falha_venv

:bibliotecas
".venv\Scripts\python.exe" -c "import langgraph, duckdb, sqlglot, pyreaddbc, dbfread" >nul 2>nul
if not errorlevel 1 goto :iniciar
echo Instalando as bibliotecas, so na primeira vez...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :falha_pip

:iniciar
".venv\Scripts\python.exe" -m simjudge iniciar
pause
exit /b 0

:falha_venv
echo Falha ao criar o ambiente virtual.
pause
exit /b 1

:falha_pip
echo Falha ao instalar as bibliotecas. Confira a conexao com a internet e tente de novo.
pause
exit /b 1
