@echo off
REM Переходим в директорию, где лежит скрипт
cd /d "%~dp0"

REM Запуск бота
python bot.py

pause
