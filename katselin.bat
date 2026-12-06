@echo off
REM Kuvien katselin Windowsista: kaynnistaa katselimen Linux-koneella ja
REM avaa sen tassa selaimessa SSH-tunnelin kautta. Kuvat pysyvat Linux-
REM koneella (~/Pictures/export), muokkaukset tallentuvat sinne.
REM Lopeta painamalla Ctrl+C tassa ikkunassa.

set LINUX=koskenni@192.168.1.10
set PORT=8100

REM Selain avataan muutaman sekunnin kuluttua, kun yhteys on valmis.
start "" /b cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:%PORT%/"

ssh -t -L %PORT%:127.0.0.1:%PORT% %LINUX% "python3 ~/ai/kuva/viewer.py ~/Pictures/export --edit --no-browser --port %PORT%"

echo.
echo Katselin on suljettu.
pause
