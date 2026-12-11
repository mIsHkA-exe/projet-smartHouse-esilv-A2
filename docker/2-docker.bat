@echo off
cd /d "%~dp0"
echo Lancement... > docker-log.txt
docker compose up -d --build --remove-orphans >> docker-log.txt 2>&1
docker compose restart mosquitto serveur >> docker-log.txt 2>&1
echo ===== TESTS ===== >> docker-log.txt
docker compose exec -T serveur python -m unittest discover -s tests >> docker-log.txt 2>&1
timeout /t 30 /nobreak > nul
echo ===== PS ===== >> docker-log.txt
docker compose ps >> docker-log.txt 2>&1
docker compose logs init mosquitto serveur >> docker-log.txt 2>&1
echo FIN >> docker-log.txt
