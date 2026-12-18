
# SSH Firmware Management System

## Project Description

A Python-based application developed on Windows
to remotely manage Embedded Linux devices using SSH.

## Features

1. SSH connection
2. Device connectivity checking
3. Firmware upload
4. File download
5. Remote Linux command execution
6. CPU, RAM and storage monitoring
7. Firmware integrity verification
8. Remote firmware update script
9. Remote device reboot
10. CSV report generation

## Technologies

- Windows 10
- Python 3.12
- Ubuntu WSL
- Paramiko
- OpenSSH
- SFTP
- SHA-256

## Installation

Install dependencies:

python -m pip install -r requirements.txt

## Run Application

python main.py

## Project Architecture

Windows Laptop
    |
    | SSH / SFTP
    |
Embedded Linux Device
    |
    | Firmware Management
    |
Update Scripts and Reports

## Important

The included update script only stages firmware.
Actual hardware flashing requires a device-specific
update procedure.
