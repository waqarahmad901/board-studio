@echo off
cd /d "%~dp0"
title Board Studio
echo Starting Board Studio...
echo.

python serve.py
if %errorlevel% equ 9009 goto trypy
goto done

:trypy
py serve.py
if %errorlevel% equ 9009 goto nopython
goto done

:nopython
echo.
echo Python was not found on this PC.
echo.
echo   Either install Python from https://python.org
echo   (tick "Add Python to PATH" during install),
echo   or just open board-studio.html directly - it still
echo   works, but effects are stored in the browser instead
echo   of the effects folder.
echo.
pause

:done
