@echo off
REM Julkaisu Windowsista: ajaa julkaise.sh:n Linux-koneella, joka lahettaa
REM kuvat Kapsiin ja rakentaa verkkogallerian. Kuvien paakopiot ovat Linux-
REM koneella, joten julkaisu tehdaan aina sielta.

REM Muuta nama: oma tunnus ja Linux-koneen osoite kotiverkossa, seka
REM kansio, jossa ohjelmat ovat Linux-koneella.
set LINUX=tunnus@192.168.1.10
set OHJELMAT=~/ai/kuva

ssh -t %LINUX% "sh %OHJELMAT%/julkaise.sh"

echo.
pause
