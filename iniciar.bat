@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
echo Atualizando dependencias...
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -U -r requirements.txt
echo.
echo Abra http://localhost:8000 no navegador. Feche esta janela para desligar.
.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000
pause
