@echo off
setlocal
cd /d "%~dp0app"
set "GRADIO_ANALYTICS_ENABLED=False"
set "GRADIO_TEMP_DIR=%~dp0temp"
set "HF_HOME=%~dp0hf-cache"
set "TORCH_HOME=%~dp0torch-cache"
curl.exe --fail --silent --max-time 3 --output NUL http://127.0.0.1:7860/
if not errorlevel 1 (
    start "" "http://127.0.0.1:7860/"
    exit /b 0
)
"%~dp0venv\Scripts\python.exe" -u wgp.py --server-name 127.0.0.1 --server-port 7860 --config "%~dp0config" --mcp-webui --mcp-host 127.0.0.1 --mcp-port 8000 --mcp-api-version 2.1 --no-prevent-power-throttling --open-browser
if errorlevel 1 pause
