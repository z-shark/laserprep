@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if exist "%~dp0python\python.exe" goto run
echo.
echo   Програму ще не встановлено.
echo   Спершу двічі клацніть файл «Встановити (один раз)».
echo.
pause
exit /b
:run
"%~dp0python\python.exe" "%~dp0program\laserprep.py" %*
echo.
pause
