@echo off
setlocal
cd /d "%~dp0"
set "APP_PYTHON=runtime\python.exe"
if not exist "%APP_PYTHON%" set "APP_PYTHON=.venv\Scripts\python.exe"
if not exist "%APP_PYTHON%" goto missing_runtime

:run
set "GGML_BACKEND_PATH="
set "LLAMA_CPP_LIB_PATH="
"%APP_PYTHON%" -m streamlit run app.py --server.address=127.0.0.1
if errorlevel 1 goto failed
exit /b 0

:missing_runtime
echo Brak lokalnego srodowiska. Rozpakuj caly pakiet, lacznie z folderem runtime.
pause
exit /b 1

:failed
echo Nie mozna uruchomic aplikacji lokalnej. Szczegoly sa widoczne powyzej.
pause
exit /b 1
