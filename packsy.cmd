@echo off
setlocal

set SCRIPT=%~dp0packsy.py

python "%SCRIPT%" %*

endlocal