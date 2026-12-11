import getpass
import sys
from pathlib import Path

sys.path.insert(0, "/app")
from smarthouse.hash_password import hash_password

env = Path("/app/.env")
password = getpass.getpass("Mot de passe du dashboard : ")
if not password:
    print("Mot de passe vide : abandon.")
    sys.exit(1)
if getpass.getpass("Confirmer le mot de passe : ") != password:
    print("Les deux saisies different : abandon.")
    sys.exit(1)
line = f"DASHBOARD_PASSWORD_HASH={hash_password(password)}"
lines = env.read_text(encoding="utf-8").splitlines()
lines = [line if l.startswith("DASHBOARD_PASSWORD_HASH=") else l for l in lines]
if line not in lines:
    lines.append(line)
env.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("Mot de passe enregistre (hache) dans Server/.env")
