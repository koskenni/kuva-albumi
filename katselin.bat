@echo off
REM Kuvien katselin Windowsista: kaynnistaa katselimen Linux-koneella ja
REM avaa sen tassa selaimessa SSH-tunnelin kautta. Kuvat pysyvat Linux-
REM koneella (asetukset.conf), muokkaukset tallentuvat sinne.
REM Lopeta painamalla Ctrl+C tassa ikkunassa.

REM Muuta nama: oma tunnus ja Linux-koneen osoite kotiverkossa, seka
REM kansio, jossa ohjelmat ovat Linux-koneella.
set LINUX=tunnus@192.168.1.10
set OHJELMAT=~/ai/kuva
set PORT=8100

REM Selain avataan vasta, kun salasana on annettu ja yhteys on valmis
REM (odotetaan enintaan 5 minuuttia).
start "" /b powershell -NoProfile -NonInteractive -Command "$t=Get-Date; while (((Get-Date)-$t).TotalMinutes -lt 5) { $c=New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',%PORT%); $c.Close(); Start-Sleep 2; Start-Process 'http://127.0.0.1:%PORT%/'; break } catch { $c.Close(); Start-Sleep 1 } }"

ssh -t -L %PORT%:127.0.0.1:%PORT% %LINUX% "python3 %OHJELMAT%/viewer.py --edit --no-browser --port %PORT%"

echo.
echo Katselin on suljettu.
pause
