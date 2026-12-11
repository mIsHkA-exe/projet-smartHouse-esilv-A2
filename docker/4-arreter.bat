@echo off
cd /d "%~dp0"
docker compose stop
echo Serveur et broker arretes.
pause
