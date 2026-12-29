@echo off
chcp 65001 >nul
title Word Editor Companion

cd /d "%~dp0"

set "LLAMA_SERVER_PATH="
set "GGUF_MODEL_PATH="
set "LLAMA_CTX_SIZE=8192"
set "LLAMA_GPU_LAYERS=99"

if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if /I "%%A"=="LLAMA_SERVER_PATH" set "LLAMA_SERVER_PATH=%%B"
        if /I "%%A"=="GGUF_MODEL_PATH" set "GGUF_MODEL_PATH=%%B"
        if /I "%%A"=="LLAMA_CTX_SIZE" set "LLAMA_CTX_SIZE=%%B"
        if /I "%%A"=="LLAMA_GPU_LAYERS" set "LLAMA_GPU_LAYERS=%%B"
    )
)

rem 127.0.0.1:8080 zaten dinliyor mu kontrol et
netstat -ano | findstr /R "127\.0\.0\.1:8080.*LISTENING" >nul
if errorlevel 1 (
    if not "%LLAMA_SERVER_PATH%"=="" if not "%GGUF_MODEL_PATH%"=="" (
        if exist "%LLAMA_SERVER_PATH%" if exist "%GGUF_MODEL_PATH%" (
            echo [WEC] Yerel llama-server baslatiliyor -ngl %LLAMA_GPU_LAYERS% -c %LLAMA_CTX_SIZE% --port 8080 --jinja -fa on --cache-reuse 256
            start "Word Editor Companion llama-server" /MIN "%LLAMA_SERVER_PATH%" -m "%GGUF_MODEL_PATH%" --host 127.0.0.1 --port 8080 -c %LLAMA_CTX_SIZE% -ngl %LLAMA_GPU_LAYERS% --jinja -fa on --reasoning off --cache-reuse 256
            timeout /t 2 /nobreak >nul
        ) else (
            echo [WEC] UYARI: .env icindeki llama-server veya GGUF yolu bulunamadi; yerel LLM olmadan devam ediliyor.
        )
    ) else (
        echo [WEC] BILGI: LLAMA_SERVER_PATH veya GGUF_MODEL_PATH bos; yerel LLM baslatilmadi.
    )
) else (
    echo [WEC] llama-server zaten 127.0.0.1:8080 portunda calisiyor.
)

if exist ".venv\Scripts\python.exe" (
    echo [WEC] Python HTTPS sunucusu baslatiliyor: https://localhost:3000
    ".venv\Scripts\python.exe" -m backend.main
) else (
    echo [HATA] .venv\Scripts\python.exe bulunamadi!
    pause
)
