@echo off
REM Julkaisu Windowsista: ajaa julkaise.sh:n Linux-koneella, joka lahettaa
REM kuvat Kapsiin ja rakentaa verkkogallerian. Kuvien paakopiot ovat Linux-
REM koneella, joten julkaisu tehdaan aina sielta.

set LINUX=koskenni@192.168.1.10

ssh -t %LINUX% "sh ~/ai/kuva/julkaise.sh"

echo.
pause
