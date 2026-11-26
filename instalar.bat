@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title SimJudge - instalacao
echo ===============================================
echo  SimJudge: Data Agent + Judge sobre o SIM
echo  Instalacao
echo ===============================================
echo.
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
  echo Na instalacao, marque a opcao "Add python.exe to PATH".
  echo Depois rode este arquivo de novo.
  pause
  exit /b 1
)
echo Usando o Python: %PY%
echo.
if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Criando o ambiente virtual...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Falha ao criar o ambiente virtual.
    pause
    exit /b 1
  )
)
echo [2/3] Instalando as bibliotecas...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Falha ao instalar as bibliotecas. Confira a conexao com a internet e tente de novo.
  pause
  exit /b 1
)
echo.
echo [3/3] Baixando os modelos no Ollama...
where ollama >nul 2>nul
if errorlevel 1 (
  echo O Ollama nao foi encontrado.
  echo Instale em https://ollama.com/download e rode este arquivo de novo para baixar os modelos.
  pause
  exit /b 0
)
echo Sao cerca de 18 GB no total; pode demorar.
ollama pull qwen2.5-coder:14b
ollama pull gemma3:12b
ollama pull bge-m3
echo.
echo Instalacao concluida.
echo Proximo passo: preparar_dados.bat (dados reais do DATASUS)
echo            ou: dados_exemplo.bat (dados sinteticos, so para testar)
pause
