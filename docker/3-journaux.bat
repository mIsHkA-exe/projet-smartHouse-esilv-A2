@echo off
cd /d "%~dp0"
docker compose logs --tail 200 mosquitto serveur > docker-log.txt 2>&1
echo FIN >> docker-log.txt
