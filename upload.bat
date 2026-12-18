@echo off
setlocal

set "DEFAULT_IP=192.168.2.1"
set "DEFAULT_USER=root"
set "DEFAULT_PORT=22"
set "DEFAULT_FILE=firmware\HS-Fibocom-Dual-SIM-V2.bin"

set "IP=%~1"
set "FILE=%~2"
set "USER=%~3"

if "%IP%"=="" set "IP=%DEFAULT_IP%"
if "%FILE%"=="" set "FILE=%DEFAULT_FILE%"
if "%USER%"=="" set "USER=%DEFAULT_USER%"

cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

"%PY%" main.py --flash --ip "%IP%" --port %DEFAULT_PORT% --user "%USER%" --file "%FILE%"