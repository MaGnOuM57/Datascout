@echo off
cd /d "%~dp0"
title sneaker-arb - diagnostic
echo.
echo   Demarrage... laisse cette fenetre ouverte 2 a 4 minutes.
echo.

where py >nul 2>nul && (py -3 bootstrap.py & goto fin)
where python >nul 2>nul && (python bootstrap.py & goto fin)
where python3 >nul 2>nul && (python3 bootstrap.py & goto fin)

echo   PYTHON N'EST PAS INSTALLE.
echo.
echo   Va sur https://www.python.org/downloads/
echo   Installe-le en COCHANT "Add Python to PATH",
echo   puis relance ce fichier.

:fin
echo.
echo   Termine. Le fichier RAPPORT.TXT est dans ce dossier.
echo.
pause
