#!/usr/bin/env python3
"""Henter politiloggen for Nord-Jæren hvert 5. minutt og legger den på GitHub.

  installer    prøver én gang og setter opp en tjeneste som starter med PC-en
  status       viser om tjenesten går, og de siste meldingene fra den
  fjern        stopper og sletter tjenesten
  kjor         selve tjenesten (startes av systemd)

Bruker repoet og nøkkelen som temperaturprogrammet (tapo_sensor.py) alt har satt opp,
men en egen gren. Filen overskrives hver gang, så gamle meldinger om folk samles ikke opp.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TAPO = Path.home() / ".config/tapo-sensor"
SSH_KEY = TAPO / "github_key"
KNOWN_HOSTS = TAPO / "known_hosts"
APP = Path.home() / ".local/share/politiloggen/politiloggen.py"
CLONE = APP.parent / "data"
UNIT = Path.home() / ".config/systemd/user/politiloggen.service"
DATA_URL = "git@github.com:toralfarsvoll-star/jukebox-data.git"
BRANCH = "politilogg"
API_URL = (
    "https://api.politiloggen.politiet.no/messagethreads?TimeSpanType=LastDay&Take=50"
    "&Municipalities=Stavanger&Municipalities=Sandnes&Municipalities=Sola&Municipalities=Randaberg"
)
SOURCE = (
    "Politiloggen, Politiet. Norsk lisens for offentlige data (NLOD) 2.0: "
    "https://data.norge.no/nlod/no/2.0"
)
READ_EVERY = 300
# Uten nye saker sendes filen likevel så ofte, så siden kan vise at den er fersk.
SEND_EVERY = 600
FIRST_RETRY = 60
MAX_WAIT = 900


def fetch():
    request = urllib.request.Request(API_URL, headers={"User-Agent": "PolitiloggenIntegration Nyhetsside"})
    with urllib.request.urlopen(request, timeout=20) as response:
        found = json.load(response)["messageThreads"]
    threads = []
    for thread in found:
        messages = [
            {"text": message["text"], "createdOn": message["createdOn"]}
            for message in sorted(thread["messages"], key=lambda message: message["createdOn"])
            if message["type"] in ("Published", "Edited")
        ]
        if messages:
            fields = ("id", "category", "municipality", "area", "isActive", "lastMessageOn")
            threads.append({**{field: thread[field] for field in fields}, "messages": messages})
    return threads


def git(*args):
    ssh = (
        f'ssh -i "{SSH_KEY}" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 '
        f'-o StrictHostKeyChecking=yes -o UserKnownHostsFile="{KNOWN_HOSTS}"'
    )
    # Nøytralt navn, så verken e-post eller tidssone havner på GitHub.
    environment = {
        **os.environ,
        "TZ": "UTC",
        "GIT_SSH_COMMAND": ssh,
        "GIT_AUTHOR_NAME": "jukebox",
        "GIT_AUTHOR_EMAIL": "jukebox@localhost",
        "GIT_COMMITTER_NAME": "jukebox",
        "GIT_COMMITTER_EMAIL": "jukebox@localhost",
    }
    result = subprocess.run(
        ["git", "-C", str(CLONE), "-c", "commit.gpgsign=false", *args],
        env=environment, capture_output=True, text=True, timeout=90,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result.stdout.strip()


def send(threads):
    CLONE.mkdir(parents=True, exist_ok=True)
    if not (CLONE / ".git").exists():
        git("init", "-q")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = {"updated": now, "source": SOURCE, "threads": threads}
    (CLONE / "politiloggen.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    git("add", "politiloggen.json")
    commit = git("commit-tree", git("write-tree"), "-m", "data")
    git("push", "-q", "--force", DATA_URL, f"{commit}:refs/heads/{BRANCH}")


def run():
    sent, sent_at, retry = None, 0, FIRST_RETRY
    while True:
        try:
            threads = fetch()
            if threads != sent or time.monotonic() - sent_at >= SEND_EVERY:
                send(threads)
                sent, sent_at = threads, time.monotonic()
            wait, retry = READ_EVERY, FIRST_RETRY
        except Exception as error:
            # Vent lenger for hver feil, så vi ikke maser på politiet eller GitHub.
            wait, retry = retry, min(retry * 2, MAX_WAIT)
            print(f"Feil, prøver igjen om {wait // 60} min: {error}", flush=True)
        time.sleep(wait)


def install():
    if not SSH_KEY.exists() or not KNOWN_HOSTS.exists():
        print("Fant ikke GitHub-nøkkelen fra temperaturprogrammet. Er dette riktig PC og bruker?")
        return 1
    try:
        threads = fetch()
        send(threads)
    except Exception as error:
        print(f"FEIL: ingenting er satt opp.\nDetaljer: {error}")
        return 1
    if Path(__file__).resolve() != APP.resolve():
        shutil.copy(__file__, APP)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(
        "[Unit]\n"
        "Description=Henter politiloggen til nyhetssiden\n\n"
        "[Service]\n"
        f'ExecStart="{sys.executable}" "{APP}" kjor\n'
        "Restart=always\n"
        "RestartSec=30\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    systemctl = ["systemctl", "--user"]
    subprocess.run([*systemctl, "daemon-reload"], check=True)
    subprocess.run([*systemctl, "enable", "politiloggen"], check=True)
    subprocess.run([*systemctl, "restart", "politiloggen"], check=True)
    # Gjør at tjenesten starter selv om ingen har logget inn på PC-en.
    if subprocess.run(["loginctl", "enable-linger"]).returncode:
        print("Merk: tjenesten starter først når du logger inn på PC-en.")
    print(f"DET VIRKER! {len(threads)} saker er sendt, og politiloggen hentes nå hvert 5. minutt.")
    return 0


def status():
    subprocess.run(["systemctl", "--user", "--no-pager", "status", "politiloggen"])
    return 0


def remove():
    subprocess.run(["systemctl", "--user", "disable", "--now", "politiloggen"])
    UNIT.unlink(missing_ok=True)
    shutil.rmtree(APP.parent, ignore_errors=True)
    print("Tjenesten er slettet. Nyhetssiden bruker GitHub-jobben i stedet.")
    return 0


if __name__ == "__main__":
    commands = {"installer": install, "status": status, "fjern": remove, "kjor": run}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(__doc__)
        sys.exit(1)
    sys.exit(commands[sys.argv[1]]())
