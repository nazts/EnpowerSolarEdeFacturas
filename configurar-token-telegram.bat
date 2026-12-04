@echo off
setlocal EnableDelayedExpansion
title Enpower Solar - Configurar token de Telegram
color 0A

set "PROY=%~1"
if "%PROY%"=="" set "PROY=%USERPROFILE%\Documents\proyectosGithub\EnpowerSolarEdeFacturas"
set "ENVFILE=%PROY%\.env"

echo.
echo  ============================================================
echo   ENPOWER SOLAR  -  Configurar token de Telegram
echo  ============================================================
echo.

if not exist "%ENVFILE%" (
  echo  [ERROR] No se encontro el archivo:
  echo          %ENVFILE%
  echo.
  pause
  exit /b 1
)

echo  Archivo de configuracion:
echo  %ENVFILE%
echo.

:pedir
set "TOKEN="
set /p "TOKEN=  Pega el token del bot y pulsa Enter (o escribe N para salir): "

if /i "%TOKEN%"=="N" exit /b 0
if "%TOKEN%"=="" (
  echo  [!] No escribiste nada.
  echo.
  goto pedir
)

rem --- Validacion de formato: <digitos>:<35 caracteres>
echo %TOKEN% | findstr /r /c:"^[0-9][0-9]*:[A-Za-z0-9_-][A-Za-z0-9_-]*$" >nul 2>&1
if errorlevel 1 (
  echo.
  echo  [X] El token no tiene el formato correcto.
  echo      Debe verse asi:  123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
  echo      - Parte antes de los dos puntos: solo numeros
  echo      - Parte despues: letras, numeros, guion o guion bajo
  echo.
  goto pedir
)

for /f "tokens=1 delims=:" %%A in ("%TOKEN%") do set "BOTID=%%A"

rem --- Aviso de seguridad, nunca se muestra el token
echo.
echo  Bot ID detectado: %BOTID%
echo  El token NO se mostrara en pantalla.
echo.

rem --- Verificar contra la API de Telegram
echo  Verificando con Telegram...
set "RESP="
for /f "delims=" %%R in ('curl -s -m 20 "https://api.telegram.org/bot%TOKEN%/getMe"') do set "RESP=%%R"

echo %RESP% | findstr /c:"\"ok\":true" >nul
if errorlevel 1 (
  echo.
  echo  [X] Telegram rechazo el token.
  echo      Respuesta: %RESP%
  echo.
  echo      Causas posibles:
  echo        - El token esta incompleto o le sobra un caracter
  echo        - El token fue revocado en BotFather
  echo        - Estas pegando el nombre del bot en vez del token
  echo.
  goto pedir
)

for /f "tokens=2 delims=:," %%N in ("%RESP%") do (
  set "NOMBRE=%%N"
)
set "NOMBRE=%NOMBRE:"=%"

echo  [OK] Token valido.
echo       El bot responde correctamente.
echo.

rem --- Probar acceso al grupo de facturas
echo  Probando acceso al grupo FACTURAS DE CLIENTES...
set "GRESP="
for /f "delims=" %%R in ('curl -s -m 20 "https://api.telegram.org/bot%TOKEN%/getChat?chat_id=-1004429453365"') do set "GRESP=%%R"

echo %GRESP% | findstr /c:"\"ok\":true" >nul
if errorlevel 1 (
  echo  [!] El bot NO tiene acceso al grupo.
  echo      Respuesta: %GRESP%
  echo      - Si dice "chat not found": agregalo al grupo.
  echo      - Si dice "bot was kicked": fue expulsado, vuelve a añadirlo.
  echo.
) else (
  echo  [OK] El bot ve el grupo FACTURAS DE CLIENTES.
  echo.
)

rem --- Enviar mensaje de prueba
echo  Enviando mensaje de prueba al grupo...
set "SENDRESP="
for /f "delims=" %%R in ('curl -s -m 20 -X POST "https://api.telegram.org/bot%TOKEN%/sendMessage" -d "chat_id=-1004429453365" --data-urlencode "text=Prueba de configuracion - Enpower Solar"') do set "SENDRESP=%%R"

echo %SENDRESP% | findstr /c:"\"ok\":true" >nul
if errorlevel 1 (
  echo  [!] No se pudo enviar. Respuesta: %SENDRESP%
  echo.
) else (
  echo  [OK] Mensaje enviado. Revisa el grupo de Telegram.
  echo.
)

rem --- Escribir en el .env
echo  Guardando en el .env...

set "TMPFILE=%ENVFILE%.tmp"
set "ENCONTRADO=0"
break > "%TMPFILE%"

for /f "usebackq delims=" %%L in ("%ENVFILE%") do (
  set "LINEA=%%L"
  echo !LINEA! | findstr /b /c:"TELEGRAM_BOT_TOKEN=" >nul
  if errorlevel 1 (
    echo(!LINEA!>>"%TMPFILE%"
  ) else (
    echo TELEGRAM_BOT_TOKEN=%TOKEN%>>"%TMPFILE%"
    set "ENCONTRADO=1"
  )
)

if "!ENCONTRADO!"=="0" (
  echo.>>"%TMPFILE%"
  echo TELEGRAM_BOT_TOKEN=%TOKEN%>>"%TMPFILE%"
  echo  [i] La variable no existia, se añadio al final.
)

move /y "%TMPFILE%" "%ENVFILE%" >nul

echo  [OK] Token guardado en el .env
echo.
echo  ============================================================
echo   LISTO
echo  ============================================================
echo.
echo   Siguiente paso:
echo     Reinicia el panel para que tome el token nuevo.
echo     Si estas en el servidor:
echo       sudo systemctl restart enpowersolar
echo.
echo   RECUERDA: este token no se comparte por chat ni por correo.
echo.
pause
endlocal
