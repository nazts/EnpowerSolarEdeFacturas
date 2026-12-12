@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ================================================
echo   Configurar token de Telegram
echo ================================================
echo.
echo   1. Abre Telegram y habla con @BotFather
echo   2. Escribe:  /mybots
echo   3. Elige tu bot  -^>  API Token
echo   4. Toca "Revoke current token"
echo   5. Copia el token nuevo (NO lo pegues en chats)
echo.

:pedir
set "TG_TOKEN="
set /p "TG_TOKEN=Token (Enter para salir): "
if "!TG_TOKEN!"=="" goto :fin

rem --- quitar espacios, comillas y CR ---
set "TG_TOKEN=!TG_TOKEN: =!"
set "TG_TOKEN=!TG_TOKEN:"=!"
set "TG_TOKEN=!TG_TOKEN:,=!"

rem --- validar formato: numeros:35caracteres (46 total) ---
echo !TG_TOKEN! | findstr /r /c:"^[0-9][0-9]*:[A-Za-z0-9_-][A-Za-z0-9_-]*$" >nul
if errorlevel 1 (
    echo.
    echo [X] Formato invalido. Debe ser: 1234567890:AAAbbbCCC...
    echo.
    goto :pedir
)

set /a LARGO=0
for /l %%i in (0,1,200) do (
    set "C=!TG_TOKEN:~%%i,1!"
    if "!C!"=="" goto :sigue
    set /a LARGO+=1
)
:sigue
if not "!LARGO!"=="46" (
    echo.
    echo [X] Longitud !LARGO! - deben ser 46 caracteres.
    echo     Revisa que copiaste el token completo.
    echo.
    goto :pedir
)

echo.
echo Probando token...
for /f "delims=" %%R in ('curl -s "https://api.telegram.org/bot!TG_TOKEN!/getMe"') do set "RESP=%%R"

echo !RESP! | findstr /c:"\"ok\":true" >nul
if errorlevel 1 (
    echo.
    echo [X] Telegram rechazo el token.
    echo     Respuesta: !RESP!
    echo.
    echo     Si dice Unauthorized: vuelve a hacer /revoke.
    echo.
    goto :pedir
)

echo [OK] Token valido.
echo      !RESP!
echo.

rem --- enviar mensaje de prueba ---
set "CHAT="
for /f "tokens=2 delims==" %%c in ('findstr /b /c:"TELEGRAM_CHAT_ID=" .env') do set "CHAT=%%c"
set "CHAT=!CHAT: =!"
if not "!CHAT!"=="" (
    echo Probando envio al grupo !CHAT!...
    for /f "delims=" %%R in ('curl -s -X POST "https://api.telegram.org/bot!TG_TOKEN!/sendMessage" -d "chat_id=!CHAT!" -d "text=Prueba de configuracion OK"') do set "RESP2=%%R"
    echo !RESP2! | findstr /c:"\"ok\":true" >nul
    if errorlevel 1 (
        echo [X] No se pudo enviar al grupo: !RESP2!
        echo     Revisa que el bot siga dentro del grupo como administrador.
        echo.
    ) else (
        echo [OK] Mensaje enviado al grupo.
    )
)

rem --- escribir .env conservando el resto de lineas ---
echo.
echo Guardando en .env ...
set "TMPF=.env.nuevo"
if exist "!TMPF!" del "!TMPF!"
set "HECHO="
for /f "usebackq delims=" %%L in (".env") do (
    set "LINEA=%%L"
    echo !LINEA! | findstr /b /c:"TELEGRAM_BOT_TOKEN=" >nul
    if errorlevel 1 (
        echo(!LINEA!>>"!TMPF!"
    ) else (
        if not defined HECHO (
            echo TELEGRAM_BOT_TOKEN=!TG_TOKEN!>>"!TMPF!"
            set "HECHO=1"
        )
    )
)
if not defined HECHO echo TELEGRAM_BOT_TOKEN=!TG_TOKEN!>>"!TMPF!"

move /y "!TMPF!" ".env" >nul
echo [OK] .env actualizado correctamente.
echo.
echo ================================================
echo   Listo. Reinicia el panel/servicio para que
echo   tome el token nuevo.
echo ================================================
goto :fin

:fin
echo.
pause
endlocal
