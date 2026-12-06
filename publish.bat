@echo off
REM Publishing from Windows: runs publish.sh on the Linux computer, which
REM sends the pictures to the web server and builds the web gallery. The
REM master copies of the pictures are on the Linux computer, so publishing
REM is always done from there.

REM Change these: your login and the Linux computer's address on the home
REM network, and the folder of the programs on the Linux computer.
set LINUX=me@192.168.1.10
set PROGRAMS=~/ai/kuva

ssh -t %LINUX% "sh %PROGRAMS%/publish.sh"

echo.
pause
