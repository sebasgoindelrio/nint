@echo off
rem Instala el nodo NINT (sin permisos de administrador).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
