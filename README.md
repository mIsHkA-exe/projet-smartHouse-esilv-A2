# Smart House — projet fil rouge ESILV A2

Maison connectée : une carte Arduino UNO R4 WiFi mesure l'ambiance, détecte une intrusion et envoie ses données en MQTT sur TLS à un serveur Python, qui les stocke et les affiche sur un dashboard HTTPS.

## Contenu du dépôt

| Dossier | Rôle |
|---|---|
| `Arduino/smart_house/` | Firmware UNO R4 WiFi conforme au contrat v0.10 (bibliothèque ArduCAM adaptée R4 incluse dans `src/`) |
| `Arduino/*_test/`, `Arduino/tools/` | Croquis de test des composants et outils, voir `Arduino/readme.md` |
| `Server/` | Serveur Python : client MQTT, stockage SQLite, images chiffrées, dashboard NiceGUI, tests |
| `docker/` | Broker Mosquitto (TLS 8883, comptes, ACL) et serveur Python (HTTPS 8443) sous Docker, avec scripts `.bat` |
| `docs/` | Contrat MQTT (`mqtt-topics.txt`), schémas de câblage, cahier des charges du serveur |

Aucun secret n'est versionné : pas de `.env`, pas de `arduino_secrets.h`, pas de `arduino_ca.h`, pas de clé privée, pas de `Server/data/`.
Chaque fichier secret a son modèle `.example`.

## Câblage

Voir `docs/schemas/schema-cablage-a-reproduire.png` et le brochage dans `Arduino/readme.md`.

- Caméra Arducam Mini 5MP Plus : CS D10, MOSI D11, MISO D12, SCK D13, SDA/SCL.
- HC-SR04 : TRIG D7, ECHO D8.
- LED RGB : R → résistance → D3, G → résistance → D5.
- BME680 : SDI → A4, SCK → A5 (I²C 0x77).
- L293D : 1A ← D2, 1Y → buzzer.

## Installation

1. Installer Docker Desktop et le lancer.
2. Mettre le PC et la carte sur le même Wi-Fi **2,4 GHz** (partage de connexion du téléphone par exemple).
3. `docker/.env` : copier `docker/.env.example`, renseigner `HOST_IP` (IP du PC, `ipconfig`) et deux mots de passe longs et aléatoires.
4. `Server/.env` : copier `Server/.env.example` et suivre `Server/readme.md`.
   `MQTT_USERNAME=smarthouse-serveur`, `MQTT_PASSWORD` = la valeur de `MQTT_SERVEUR_PASS`.
5. Dans `docker/` : double-clic sur `1-mot-de-passe-dashboard.bat` (choix du mot de passe), puis sur `2-docker.bat`.
   Le premier lancement crée l'autorité de certification et les certificats dans `docker/certs/`.
6. Arduino IDE :
   - bibliothèques ArduinoMqttClient et Adafruit BME680, carte « Arduino UNO R4 WiFi » ;
   - copier `docker/certs/arduino_ca.h` dans `Arduino/smart_house/` ;
   - créer `arduino_secrets.h` depuis `arduino_secrets.h.example` (Wi-Fi, IP du PC, `MQTT_CARTE_PASS`) ;
   - téléverser `smart_house.ino`.
7. Installer `docker/certs/ca.crt` comme autorité de confiance sur le PC et le téléphone,
   puis ouvrir `https://IP_DU_PC:8443`.

## Scripts (`docker/`)

| Script | Action |
|---|---|
| `1-mot-de-passe-dashboard.bat` | Prépare l'image du serveur et enregistre le mot de passe (haché) |
| `2-docker.bat` | Démarre broker + serveur, lance les tests, écrit `docker-log.txt` |
| `3-journaux.bat` | Écrit les 200 dernières lignes de journaux dans `docker-log.txt` |
| `4-arreter.bat` | Arrête broker et serveur (données conservées) |

Si l'IP du PC change : modifier `HOST_IP`, relancer `2-docker.bat`, mettre à jour `SECRET_BROKER` et re-téléverser.

## Tests du serveur

```
cd Server
python -m unittest discover -s tests
```
