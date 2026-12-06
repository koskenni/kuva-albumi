@echo off
REM The picture viewer from Windows: starts the viewer on the Linux computer
REM and opens it in this computer's browser through an SSH tunnel. The
REM pictures stay on the Linux computer; edits are saved there.
REM Stop with Ctrl+C in this window.

REM Change these: your login and the Linux computer's address on the home
REM network, and where the kuva commands are on the Linux computer
REM (pipx puts them in ~/.local/bin).
set LINUX=me@192.168.1.10
set KUVA=~/.local/bin
set PORT=8100

REM The browser opens only after the password is given and the connection
REM is ready (waits at most 5 minutes).
start "" /b powershell -NoProfile -NonInteractive -Command "$t=Get-Date; while (((Get-Date)-$t).TotalMinutes -lt 5) { $c=New-Object Net.Sockets.TcpClient; try { $c.Connect('127.0.0.1',%PORT%); $c.Close(); Start-Sleep 2; Start-Process 'http://127.0.0.1:%PORT%/'; break } catch { $c.Close(); Start-Sleep 1 } }"

ssh -t -L %PORT%:127.0.0.1:%PORT% %LINUX% "%KUVA%/kuva-viewer --edit --no-browser --port %PORT%"

echo.
echo The viewer has stopped.
pause
