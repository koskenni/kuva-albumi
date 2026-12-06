@echo off
REM Publishing from Windows: runs kuva-publish on the Linux computer, which
REM sends the pictures to the web server and builds the web gallery. The
REM master copies of the pictures are on the Linux computer, so publishing
REM is always done from there.

REM Change these: your login and the Linux computer's address on the home
REM network, and where the kuva commands are on the Linux computer
REM (pipx puts them in ~/.local/bin).
set LINUX=me@192.168.1.10
set KUVA=~/.local/bin

ssh -t %LINUX% "%KUVA%/kuva-publish"

echo.
pause
