@echo off
:: ============================================================
:: INVESAKK SAS - Programar Sync GestionLogistica
:: Ejecutar UNA SOLA VEZ como Administrador.
:: ============================================================

set NOMBRE=GestionLogistica_Sync
set SCRIPT=%~dp0actualizar_gestion_logistica.py
set PYTHON=python

echo ============================================================
echo   INVESAKK SAS - Configurar Sync Automatico Logistica
echo ============================================================
echo.

:: ── Configurar variables de entorno (editar antes de ejecutar) ──
echo Configurando variables de entorno...
setx GL_USUARIO  "admin"
setx GL_CLAVE    "admin2026"
setx GL_API_URL  "https://getionlogistica.onrender.com"
setx SQL_SERVER  "NOMBRE_O_IP_SQL_SERVER"
setx SQL_DB      "NOMBRE_BASE_DE_DATOS"
:: Dejar SQL_USER y SQL_PASS en blanco si se usa Windows Auth:
setx SQL_USER    ""
setx SQL_PASS    ""

echo.
echo Instalando dependencias Python...
pip install pyodbc pandas openpyxl requests

echo.
echo Creando tarea programada (cada hora, 07:00 - 20:00, Lun-Sab)...

:: Eliminar si ya existe
schtasks /delete /tn "%NOMBRE%" /f >nul 2>&1

:: Crear tarea: cada hora de lunes a sábado
schtasks /create ^
  /tn  "%NOMBRE%"            ^
  /tr  "%PYTHON% \"%SCRIPT%\"" ^
  /sc  HOURLY                ^
  /mo  1                     ^
  /st  07:00                 ^
  /et  20:00                 ^
  /k                         ^
  /d   MON,TUE,WED,THU,FRI,SAT ^
  /rl  HIGHEST               ^
  /f

echo.
echo ============================================================
echo   Tarea creada: %NOMBRE%
echo   Horario:      cada hora, 07:00-20:00, Lun-Sab
echo   Log:          C:\Automatizaciones\gestion_logistica\log.txt
echo.
echo   Para sync manual de un mes especifico:
echo   python actualizar_gestion_logistica.py --mes 2026-11
echo.
echo   Para forzar fuera de horario:
echo   python actualizar_gestion_logistica.py --forzar
echo ============================================================
pause
