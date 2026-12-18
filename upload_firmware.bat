@echo off
setlocal

set "IP=%~1"
set "FILE=%~2"
set "USER=%~3"

if "%IP%"=="" set /p IP=Router IP: 
if "%FILE%"=="" set /p FILE=Firmware file path: 
if "%USER%"=="" set "USER=root"

if not exist "%FILE%" (
    echo [ERROR] File not found: %FILE%
    exit /b 1
)

for %%F in ("%FILE%") do set "NAME=%%~nxF"

echo Uploading %NAME% to %USER%@%IP%:/tmp/ ...

scp -O ^
 -o StrictHostKeyChecking=no ^
 -o UserKnownHostsFile=NUL ^
 -o GlobalKnownHostsFile=NUL ^
 -o LogLevel=ERROR ^
 -o KexAlgorithms=+diffie-hellman-group1-sha1 ^
 -o HostKeyAlgorithms=+ssh-rsa ^
 -o MACs=+hmac-sha1 ^
 "%FILE%" %USER%@%IP%:/tmp/%NAME%

if errorlevel 1 (
    echo [FAIL] Upload failed
    exit /b 1
)

echo [SUCCESS] Upload complete