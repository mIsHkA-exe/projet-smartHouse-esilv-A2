# Serveur Python — Smart House

Le serveur reçoit les données de la carte Arduino par MQTT, les stocke dans
SQLite, garde les images d'intrusion chiffrées, envoie les commandes à la
carte et sert le dashboard NiceGUI (HTTPS, port 8443).

Un seul programme, `main.py` :

- le client MQTT (paho-mqtt) tourne dans son propre fil d'exécution ;
- NiceGUI tourne dans la boucle asyncio du fil principal ;
- les deux ne communiquent que par la base SQLite et un petit état partagé
  protégé par un verrou. Le fil MQTT n'appelle jamais NiceGUI.

Référence du contrat MQTT : `docs/mqtt-topics.txt` **v0.10** (responsable :
NetSec ; toute modification passe par NetSec).

## Prérequis

- Windows 11, **Python 3.14** (`py -3.14 --version`).
- Un broker Mosquitto local sur `127.0.0.1:1883` et un compte de test sur ce
  broker : configuration et comptes fournis par **NetSec**.
- Pour le HTTPS : le certificat du dashboard signé par l'autorité de
  l'équipe (fourni hors dépôt).

## Installation

Depuis le dossier `Server/` :

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Les versions sont figées dans `requirements.txt` (`nicegui==4.0.0`,
`paho-mqtt==2.2.0`, `cryptography==50.0.2`, `python-dotenv==1.2.4`).
Éviter toute nouvelle dépendance ; si elle est indispensable, l'installer
puis refaire `pip freeze > requirements.txt` dans le même commit.

## Créer le fichier `.env`

Chaque développeur crée **son propre** `Server/.env` et ses propres comptes
de test. Ce fichier n'est **jamais** commité (il est dans `.gitignore`) et
ses valeurs ne passent jamais par un message, une conversation ou Git.

1. Copier le modèle :

   ```powershell
   Copy-Item .env.example .env
   ```

2. Remplir les valeurs :

   | Variable | Contenu | Comment l'obtenir |
   |---|---|---|
   | `MQTT_HOST` / `MQTT_PORT` | `127.0.0.1` / `1883` | broker local |
   | `MQTT_USERNAME` / `MQTT_PASSWORD` | compte du serveur sur le broker | fourni par NetSec |
   | `IMAGE_KEY` | clé Fernet des images | commande ci-dessous |
   | `DASHBOARD_USERNAME` | nom du compte du dashboard | au choix |
   | `DASHBOARD_PASSWORD_HASH` | hachage scrypt du mot de passe | commande ci-dessous |
   | `STORAGE_SECRET` | signature des sessions NiceGUI | commande ci-dessous |
   | `HTTPS_CERTFILE` / `HTTPS_KEYFILE` | chemins du certificat et de sa clé, **hors du dépôt** | autorité de l'équipe |
   | `DATA_DIR` | base + images chiffrées, relatif à `Server/` | `data` |

   Clé des images (une clé perdue = images illisibles) :

   ```powershell
   .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Secret des sessions :

   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

   Hachage du mot de passe du dashboard (le mot de passe est demandé deux
   fois sans être affiché ; l'outil imprime la ligne à copier dans `.env`) :

   ```powershell
   .\.venv\Scripts\python.exe -m smarthouse.hash_password
   ```

Un secret manquant arrête le serveur avec un message qui nomme la variable,
sans jamais afficher de valeur.

## Lancer le serveur

```powershell
.\.venv\Scripts\python.exe main.py
```

- Dashboard : `https://<adresse du PC>:8443` depuis le PC ou le téléphone
  (même partage de connexion). Toutes les pages demandent une connexion.
- **Mode non protégé (E6)** : si `HTTPS_CERTFILE` et `HTTPS_KEYFILE` sont
  vides, le serveur démarre en **HTTP** et l'annonce au démarrage et sur
  chaque page. Réservé à la phase 1 de la démonstration d'attaque.
- Arrêt : `Ctrl+C`.

Le serveur crée au premier lancement :

- `data/smarthouse.db` (SQLite, mode WAL) et `data/images/*.enc` (images
  d'intrusion chiffrées) ;
- `.nicegui/` (sessions du dashboard, côté serveur).

Les deux sont ignorés par Git.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

`unittest` seulement (pas de pytest). Les tests n'utilisent ni broker, ni
vraie donnée, ni vrai secret (valeurs factices `password-example`…).

## Organisation du code

```
Server/
  main.py              point d'entrée : assemblage, tâches périodiques, ui.run
  smarthouse/
    config.py          paramètres de fonctionnement + lecture du .env
    contract.py        contrat MQTT v0.10 (seul endroit avec les noms français)
    storage.py         base SQLite
    state.py           état partagé fil MQTT / dashboard (verrou)
    mqtt_link.py       client MQTT, abonnement, aiguillage, reconnexion
    images.py          réassemblage, contrôle FF D8 / FF D9, chiffrement Fernet
    commands.py        envoi des commandes, accusés, arrêt de la diffusion à 60 s
    alerts.py          alerte de température (consigne, seuils, hystérésis)
    energy.py          consommation estimée (segments, voyant rouge à 50 %)
    hash_password.py   hachage scrypt du mot de passe du dashboard (outil)
    dashboard/
      auth.py          connexion, blocage, sessions
      view.py          textes français, heure de Paris, unités, courbes
      pages.py         pages NiceGUI /login et / (supervision)
  tests/               un fichier de tests par module
```

Règles de nommage : code, tables, colonnes et variables en anglais ; textes
du dashboard en français ; noms du contrat en français, uniquement dans
`contract.py`.

## Paramètres à confirmer

Les valeurs marquées `[TO VERIFY]` ou `[PROPOSED]` s'appliquent telles
quelles et se changent en une ligne dans `smarthouse/config.py` :

| Constante | Valeur actuelle | Qui tranche |
|---|---|---|
| `GAS_WARMUP_S` (→ `GAS_WARMUP_SEQ`) | 600 s (→ 40) | NetSec, relevé `gas_warmup_test` phase A |
| `TEMP_OFFSET_C` | 0.0 °C | NetSec, même relevé phase B |
| `BUZZER_INSTALLED` | `False` | Electronics, test du buzzer avec le L293D |
| `CURRENT_LIGHT_GREEN_MA` / `CURRENT_LIGHT_RED_MA` | `None` (non comptés) | Electronics, résistances de la LED RGB |
| `CURRENT_L293D_MA` | `None` | Electronics |
| `SUPPLY_VOLTAGE_V` | 5.0 V | Electronics |
| `COMMAND_ACK_TIMEOUT_S` | 10 s | Utilisateur |
| `LOGIN_MAX_FAILURES` / `LOGIN_WINDOW_S` / `LOGIN_BLOCK_S` | 5 / 900 / 900 | Utilisateur |
| `SESSION_IDLE_S` / `SESSION_MAX_S` | 900 / 28 800 | Utilisateur |

## Sécurité

- Jamais de `.env`, de `data/`, de clé privée, de fichier de mots de passe
  du broker ni de `C:\smarthouse-test\` dans un commit.
- Aucun identifiant réel dans le code, les tests, les exemples, les journaux
  ou les messages de commit. Avant de coller un journal ou un terminal dans
  une conversation, masquer tout secret (ou passer les secrets par des
  variables `$env:`).
- Le serveur se connecte au broker sur `127.0.0.1:1883` uniquement ; ne pas
  ouvrir le port 1883 sur le réseau hors de la phase 1 de E6.
- Images : conservées seulement en état `intrusion` ou `alerte`, chiffrées,
  supprimées après 7 jours, visibles uniquement dans le dashboard connecté.
  Limite connue : la clé est sur le même PC que les images.

## Dépannage

- **« database … uses an old contract schema: delete it »** : la base a été
  créée avec un ancien contrat (v0.8 ou v0.9). Le schéma a été modifié sans
  migration : supprimer `data/smarthouse.db` (et `-wal`, `-shm`) puis
  relancer.
- **« Serveur déconnecté du broker »** sur le dashboard : vérifier que
  Mosquitto tourne et le compte dans `.env`. Le serveur se reconnecte seul.
- **« Carte hors ligne »** : état normal quand la carte est débranchée
  (alimentée par l'USB-C du PC) ; les commandes sont désactivées.
