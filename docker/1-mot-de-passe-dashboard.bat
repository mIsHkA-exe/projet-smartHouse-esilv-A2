@echo off
cd /d "%~dp0"
echo Preparation du serveur (premiere fois : quelques minutes, ne ferme pas)...
docker compose build serveur > build-log.txt 2>&1
if errorlevel 1 (
  echo ECHEC de la preparation : voir build-log.txt
  pause
  exit /b 1
)
echo.
echo Tape le mot de passe du dashboard (rien ne s affiche, c est normal) puis Entree :
docker compose run --rm serveur python /tools/set_password.py
pause
