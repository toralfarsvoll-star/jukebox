#!/usr/bin/env python3
"""Styrer Toshiba-varmepumpen gjennom Toshibas sky, for siden varmepumpe.html.

  test        spør om innlogging første gang, og viser hva pumpen svarer
  grader 24   endrer ønsket temperatur, og ingenting annet
  installer   setter opp en tjeneste som starter av seg selv med PC-en
  status      viser om tjenesten går, og de siste meldingene fra den
  kjor        selve tjenesten (startes av systemd)
  fjern       stopper tjenesten og sletter innloggingen fra denne PC-en

Pumpen er fasiten. Trykk på siden sendes én gang, og bare det som ble endret.
Velger man ønsket romtemperatur på siden, justerer tjenesten pumpen sakte etter Tapo-sensoren.
Den begynner to og en halv grad over ønsket ved varme, og flytter seg én grad om gangen når rommet er 0,3 unna.
Med vifte 1 og 2 går den høyst tre grader over. Holder ikke det, går viften opp ett trinn, høyst til 3.
Vifte 3 brukes bare fra midnatt til kl. 7, for den høres. Ellers er 2 høyest, og pumpen settes heller høyere.
Fra kl. 19 til midnatt brukes vifte 1 så lenge den holder temperaturen, og 2 når den ikke gjør det.
Mangler det en grad eller mer om natten, går den rett på 3 til det mangler en halv.
Er det under 10 grader ute når pumpen varmer, går viften bare ned til 1 når rommet har vært 0,3 for varmt en time.
Den går opp til 2 igjen så snart rommet er nede på ønsket temperatur.
«Raskere varme» setter viften på 4 til ønsket temperatur nesten er nådd, og så ned igjen.
Er det langt igjen, begynner den på 5, til det mangler en grad.
Kjøling virker på samme måte, bare motsatt vei.
Er rommet minst en halv grad forbi ønsket temperatur når den velges, hviler pumpen til temperaturen er nådd.
Endres temperaturen eller viften i appen eller med fjernkontrollen, slutter tjenesten å justere den.
Temperaturer og endringer de siste ukene ligger i logg.csv i samme mappe som programmet.
Innloggingen ligger kun på denne PC-en, i ~/.config/varmepumpe/config.json.
Siden har ingen innlogging. Alle på hjemmenettet kan styre pumpen der.
"""

import asyncio
import csv
import getpass
import ipaddress
import json
import logging
import math
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp import web
from azure.iot.device.exceptions import ClientError as AzureError
from toshiba_ac_community.device.fcu_state import ToshibaAcFcuState
from toshiba_ac_community.device.properties import (
    ToshibaAcFanMode,
    ToshibaAcMeritA,
    ToshibaAcMode,
    ToshibaAcStatus,
    ToshibaAcSwingMode,
)
from toshiba_ac_community.device_manager import ToshibaAcDeviceManager
from toshiba_ac_community.utils.http_api import (
    ToshibaAcHttpApi,
    ToshibaAcHttpApiAuthError,
    ToshibaAcHttpApiError,
)

CONFIG = Path.home() / ".config/varmepumpe/config.json"
APP = Path.home() / ".local/share/varmepumpe/varmepumpe.py"
UNIT = Path.home() / ".config/systemd/user/varmepumpe.service"
# Ligger i samme mappe som programmet, så siden også kan åpnes rett fra PC-en.
PAGE_FILES = ("varmepumpe.html", "skumring.svg")
PORT = 8767
LOG = APP.parent / "logg.csv"
# Én linje hvert femte minutt, og ved hver endring. Full logg blir liggende som logg-forrige.csv.
LOG_EVERY, LOG_SIZE = 300, 1_000_000
# Temperaturprogrammet (tapo_sensor.py) på samme PC viser målingene her.
TAPO_URL = "http://127.0.0.1:8765/"
ROOM_STATE = CONFIG.parent / "rom.json"
SITE = "https://toralfarsvoll-star.github.io"
# Biblioteket venter lenger og lenger når Toshiba ber om pause. Vi gir opp etter dette.
GIVE_UP_AFTER = 60
# Så lenge venter vi på at pumpen selv melder den nye temperaturen.
CONFIRM_WITHIN = 45
MIN_DEGREES, MAX_DEGREES = 17, 30
# Ventetid etter feil. Toshiba sperrer den som logger inn for ofte.
FIRST_RETRY, MAX_RETRY = 60, 3600
# Styring etter Tapo. Rommet svarer tregt, så pumpen flyttes høyst én grad hver halvtime.
ROOM_MIN, ROOM_MAX = 17, 25
# Moduser som kan styres etter Tapo. Pumpen må opp for å varme mer, og ned for å kjøle mer.
DIRECTION = {"HEAT": 1, "COOL": -1}
# Foreslås på siden til noen har valgt noe annet.
USUAL_ROOM = {"HEAT": 22.5, "COOL": 23}
STEP_EVERY = 1800
CLOSE_ENOUGH = 0.5
# Så mange grader feil gir en liten justering. Den får virke i STEP_EVERY, eller i CALM når det mangler mindre enn CLOSE_ENOUGH.
REACT = 0.3
CALM = 3600
# Er rommet alt CLOSE_ENOUGH forbi ønsket temperatur, hviler pumpen til temperaturen er nådd.
# Viften går ett trinn om gangen: opp tidligst etter en halvtime, ned først etter to timer.
# En styrke som ble for svak, prøves ikke igjen på et halvt døgn, så viften ikke går opp og ned.
ROOM_FANS = ("LOW", "MEDIUM_LOW", "MEDIUM")
# Så kaldt ute går viften bare ned til 1 når rommet har vært minst REACT for varmt hele den siste timen.
COLD_OUTSIDE = 10
FAN_DOWN_AFTER, TOO_WEAK_FOR = 2 * 3600, 12 * 3600
# Vifte 3 høres godt, så PC-en velger den bare fra midnatt til NIGHT_TO. Ellers settes heller pumpen høyere.
# Fra EVENING_FROM til midnatt sitter folk i stua. Da brukes vifte 1 så lenge den holder.
NIGHT_TO, EVENING_FROM = 7, 19
# Mangler det FAR grader eller mer, går viften rett på 3 i stedet for å prøve seg fram, og ned til 2 når det mangler NEAR.
FAR, NEAR = 1, 0.5
# «Raskere varme» slutter etter så lenge, selv om temperaturen ikke er nådd.
BOOST_FOR = 4 * 3600
# Styrkene den bruker: 4 er den vanlige, og 5 når det mangler mye.
BOOST_FANS = ("MEDIUM_HIGH", "HIGH")
# Den slutter når det bare mangler så mye, så viften alt er på 2 når temperaturen er nådd.
BOOST_DONE = 0.2
# Mangler det så mange grader, begynner den på 5 til det bare mangler STRONG_UNTIL.
STRONG_FROM, STRONG_UNTIL = 2.5, 1
# Så mange grader kan pumpen settes forbi ønsket romtemperatur for å varme eller kjøle mer, og så mange andre veien.
MORE, LESS = 6, {"HEAT": 0, "COOL": 2}
# Med vifte 1 eller 2 holder det med så mange. Trengs det mer, skal viften opp først.
USUAL_MORE = 3
# Så mye over ønsket romtemperatur begynner pumpen, til tjenesten har erfart noe annet. Med vifte 2 holder 25 rundt 22,5, og 26 rundt 23.
HEAT_LEAD = 2.5
# Har rommet holdt seg så lenge med samme innstilling, huskes forskjellen til neste gang.
HELD_FOR = 3 * 3600
AUTO_MAX = {"HEAT": 28, "COOL": 30}
# Huben kan vise en død sensor som tilkoblet. Står alt helt stille så lenge, stoler vi ikke på den.
OLD_READING, FROZEN_READING = 1200, 6 * 3600
STATUS = {"ON": "på", "OFF": "av"}
MODES = {"AUTO": "auto", "COOL": "kjøling", "HEAT": "varme", "DRY": "avfukting", "FAN": "bare vifte"}
FANS = {
    "AUTO": "auto", "QUIET": "stille", "LOW": "lav", "MEDIUM_LOW": "middels lav",
    "MEDIUM": "middels", "MEDIUM_HIGH": "middels høy", "HIGH": "høy",
}


def save_config(config):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(config, file)
    temporary.replace(CONFIG)


async def read_pumps(config):
    api = ToshibaAcHttpApi(
        config["username"], config["password"], config["device_id"],
        config.get("access_token"), config.get("token_type"), config.get("consumer_id"),
    )

    # Tar vare på innloggingen, så neste kjøring slipper å logge inn på nytt.
    async def keep_login(token, token_type, consumer_id):
        config.update(access_token=token, token_type=token_type, consumer_id=consumer_id)
        save_config(config)

    api.on_access_token_updated = keep_login
    try:
        if not api.access_token:
            await api.connect()
        pumps = []
        for device in await api.get_devices():
            info = await api.get_device_additional_info(device.ac_id)
            state = ToshibaAcFcuState.from_hex_state(await api.get_device_state(device.ac_id))
            pumps.append((device, info, state))
        return pumps
    finally:
        await api.shutdown()


def show(value, names):
    return names.get(value.name, "ukjent")


def degrees(value):
    return "ukjent" if value is None else f"{value} °C"


def explain(error):
    if isinstance(error, ToshibaAcHttpApiAuthError):
        print("\nFEIL: Toshiba godtok ikke innloggingen.")
        print("Prøv høyst én gang til, for kontoen kan bli låst etter flere feil.")
        if CONFIG.exists():
            print("Kjør «fjern» først hvis passordet er endret.")
        print(f"Detaljer: {error}")
    elif isinstance(error, asyncio.TimeoutError):
        print("\nFEIL: Toshiba svarte ikke i tide, eller ber om pause.")
        print("Vent et par timer før du prøver igjen.")
    else:
        print("\nFEIL: fikk ikke kontakt med varmepumpen.")
        print(f"Detaljer: {type(error).__name__}: {error}")


ERRORS = (ToshibaAcHttpApiError, aiohttp.ClientError, asyncio.TimeoutError, AzureError)


def test():
    if CONFIG.exists():
        config = json.loads(CONFIG.read_text())
        print("Bruker innloggingen som er lagret fra før.")
    else:
        print("Bruk samme brukernavn og passord som i Toshiba-appen.")
        print("Passordet vises ikke mens du skriver.")
        config = {
            "username": input("Brukernavn eller e-post: ").strip(),
            "password": getpass.getpass("Passord: "),
            "device_id": secrets.token_hex(8),
        }
    print(f"Spør Toshiba. Det kan ta opptil {GIVE_UP_AFTER} sekunder.")
    try:
        pumps = asyncio.run(asyncio.wait_for(read_pumps(config), GIVE_UP_AFTER))
    except ERRORS as error:
        explain(error)
        return 1
    if not pumps:
        print("\nInnloggingen virket, men kontoen har ingen varmepumpe.")
        return 1

    print("\nDET VIRKER!")
    for device, info, state in pumps:
        print(f"\n{device.ac_name}")
        print(f"  Innedel:    {info.fcu or 'ukjent'}")
        print(f"  Utedel:     {info.cdu or 'ukjent'}")
        print(f"  Status:     {show(state.ac_status, STATUS)}")
        print(f"  Modus:      {show(state.ac_mode, MODES)}")
        print(f"  Ønsket:     {degrees(state.ac_temperature)}")
        print(f"  Målt inne:  {degrees(state.ac_indoor_temperature)}")
        print(f"  Målt ute:   {degrees(state.ac_outdoor_temperature)}")
        print(f"  Vifte:      {show(state.ac_fan_mode, FANS)}")
    return 0


def create_manager(config):
    manager = ToshibaAcDeviceManager(
        config["username"], config["password"], config["device_id"],
        access_token=config.get("access_token"),
        access_token_type=config.get("token_type"),
        consumer_id=config.get("consumer_id"),
    )

    async def keep_login(login):
        config.update(access_token=login[0], token_type=login[1], consumer_id=login[2])
        save_config(config)

    manager.on_access_token_updated_callback.add(keep_login)
    return manager


async def change_temperature(config, wanted):
    manager = create_manager(config)
    try:
        async with asyncio.timeout(GIVE_UP_AFTER):
            await manager.connect()
            pumps = await manager.get_devices()
        if len(pumps) != 1:
            print(f"\nStopper: kontoen har {len(pumps)} varmepumper, og dette er laget for én.")
            return 1
        pump = pumps[0]
        if pump.ac_status != ToshibaAcStatus.ON or pump.ac_mode != ToshibaAcMode.HEAT:
            print("\nStopper: pumpen må være på og stå på varme. Ingenting er endret.")
            return 1
        if pump.ac_merit_a == ToshibaAcMeritA.HEATING_8C:
            print("\nStopper: pumpen står på vedlikeholdsvarme. Ingenting er endret.")
            return 1
        before = pump.ac_temperature
        if before == wanted:
            print(f"\nPumpen står allerede på {wanted} °C. Ingenting er endret.")
            return 0
        answer = await asyncio.to_thread(input, f"\nEndre fra {degrees(before)} til {wanted} °C? Skriv ja: ")
        if answer.strip().lower() != "ja":
            print("Ingenting er endret.")
            return 0
        async with asyncio.timeout(GIVE_UP_AFTER):
            await pump.set_ac_temperature(wanted)
        print("Sendt. Venter på svar fra pumpen.")
        # pump.ac_temperature endres bare når skyen melder ny status, ikke når vi sender.
        for second in range(1, CONFIRM_WITHIN + 1):
            await asyncio.sleep(1)
            if pump.ac_temperature != wanted and second % 15 == 0:
                try:
                    async with asyncio.timeout(10):
                        await pump.state_reload()
                except ERRORS:
                    pass
            if pump.ac_temperature == wanted:
                print(f"\nDET VIRKER! Pumpen melder {wanted} °C.")
                return 0
        print(f"\nUSIKKERT: pumpen har ikke meldt {wanted} °C ennå. Se hva Toshiba-appen viser.")
        return 1
    finally:
        await manager.shutdown()


def set_degrees(text):
    if not text.isdecimal() or not MIN_DEGREES <= int(text) <= MAX_DEGREES:
        print(f"Skriv et helt tall fra {MIN_DEGREES} til {MAX_DEGREES}.")
        return 1
    if not CONFIG.exists():
        print("Kjør «test» først.")
        return 1
    print(f"Spør Toshiba. Det kan ta opptil {GIVE_UP_AFTER} sekunder.")
    try:
        return asyncio.run(change_temperature(json.loads(CONFIG.read_text()), int(text)))
    except ERRORS as error:
        explain(error)
        return 1


def limits(mode, target):
    below, above = (LESS[mode], MORE) if mode == "HEAT" else (MORE, LESS[mode])
    return max(MIN_DEGREES, round(target) - below), min(AUTO_MAX[mode], round(target) + above)


def first_setpoint(mode, target, room, pump_reads, held=None):
    """held er forskjellen som holdt sist. Ellers brukes HEAT_LEAD ved varme, og det pumpens føler viser feil ved kjøling."""
    lead = held
    if lead is None:
        if mode == "HEAT":
            lead = HEAT_LEAD
        else:
            lead = 0 if pump_reads is None else pump_reads - room
    low, high = limits(mode, target)
    if mode == "HEAT":
        high = min(high, int(target + USUAL_MORE))
    else:
        low = max(low, math.ceil(target - USUAL_MORE))
    return max(low, min(high, int(target + lead + 0.5)))


def resting_setpoint(mode, target):
    """Lite varme eller kjøling, uten at pumpen må langt opp igjen etterpå."""
    return int(target + 1) if mode == "HEAT" else limits(mode, target)[1]


def left(mode, target, room, earlier):
    """Hvor mange grader som mangler, og hvor mye nærmere rommet er kommet. Likt for varme og kjøling."""
    way = DIRECTION[mode]
    return (target - room) * way, (room - earlier) * way


def too_far(missing, change):
    """Rommet er litt unna ønsket temperatur og ikke på vei tilbake, eller på rask vei bort fra den."""
    enough = 0.2 if missing >= CLOSE_ENOUGH else 0.1
    return missing >= REACT and change < enough or missing >= 0.2 and change <= -0.2


def next_setpoint(mode, target, room, earlier, setpoint, most=None):
    """Én grad opp eller ned før rommet er kommet for langt unna. most er så langt pumpen får gå med viften den har."""
    way, step = DIRECTION[mode], 0
    missing, change = (round(value, 1) for value in left(mode, target, room, earlier))
    if too_far(missing, change):
        if most is None or (setpoint - target) * way + 1 <= most:
            step = way
    elif too_far(-missing, -change):
        step = -way
    low, high = limits(mode, target)
    return max(low, min(high, setpoint + step))


def next_fan(mode, target, room, earlier, fan, unchanged_for, weak, lowest=0, highest=2, down_after=FAN_DOWN_AFTER):
    """Laveste styrke som holder. weak er styrkene som nylig viste seg for svake. Viften settes ikke ned under lowest."""
    level = ROOM_FANS.index(fan)
    missing, change = (round(value, 1) for value in left(mode, target, room, earlier))
    if too_far(missing, change):
        # 2 får tid til å virke før 3 prøves, når det ikke haster.
        if level == 1 and missing < CLOSE_ENOUGH and unchanged_for < FAN_DOWN_AFTER:
            return fan
        return ROOM_FANS[max(level, min(level + 1, highest))]
    if missing <= 0.2 and level > lowest and unchanged_for >= down_after and ROOM_FANS[level - 1] not in weak:
        return ROOM_FANS[level - 1]
    return fan


def boost_fan(missing, fan=None):
    """Viften under «Raskere varme». fan er styrken den har nå, None ved start. Den går bare nedover."""
    usual, strong = BOOST_FANS
    if missing >= STRONG_FROM if fan is None else fan == strong and missing > STRONG_UNTIL:
        return strong
    return usual


def highest_fan():
    """Plassen i ROOM_FANS til den høyeste styrken PC-en kan velge nå."""
    return 2 if datetime.now().hour < NIGHT_TO else 1


def evening():
    return datetime.now().hour >= EVENING_FROM


class Room:
    """Målingene fra Tapo, og ønsket temperatur i rommet når PC-en skal justere etter dem."""

    def __init__(self, sensor):
        self.sensor = sensor
        self.sensors = []
        self.updated = None
        self.history = deque(maxlen=60)
        self.same_since = time.time()
        saved = json.loads(ROOM_STATE.read_text()) if ROOM_STATE.exists() else {}
        self.target = saved.get("target")
        self.last_target = {**USUAL_ROOM, **saved.get("last_target", {})}
        self.mode = saved.get("mode")
        # Per modus: hvor langt fra ønsket temperatur pumpen sto da rommet holdt seg.
        self.held = saved.get("held", {})
        # Det pumpen skal settes til når den er ferdig med å hvile. None når den ikke hviler.
        self.after_rest = saved.get("after_rest")
        self.fan_auto = saved.get("fan_auto", False)
        # Under «Raskere varme»: viften som gjaldt før, og når den begynte.
        self.boost = saved.get("boost")
        # Viften står på 3 fordi det manglet FAR grader, og skal ned igjen ved NEAR.
        self.warming = saved.get("warming", False)
        # Etter en slik oppvarming, eller «Raskere varme»: pumpen skal ned til det som holder, så snart ønsket temperatur er nådd.
        self.arriving = saved.get("arriving", False)
        # Det tjenesten sist sendte: verdien, hva som gjaldt før (til pumpen har bekreftet), og når.
        self.sent = saved.get("sent", {})
        self.too_weak = saved.get("too_weak", {})
        self.note = saved.get("note", "")

    def save(self):
        names = ("target", "mode", "last_target", "held", "after_rest", "fan_auto", "boost", "warming", "arriving", "sent", "too_weak", "note")
        ROOM_STATE.write_text(json.dumps({name: getattr(self, name) for name in names}))

    async def read(self, session):
        try:
            async with session.get(TAPO_URL) as response:
                data = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return
        old = self.own()
        self.updated, self.sensors = data["updated"], data["sensors"]
        new = self.own()
        if new and new != old:
            self.same_since = time.time()
        if new:
            self.history.append((time.time(), new["temperature"]))

    def own(self):
        return next((sensor for sensor in self.sensors if sensor["name"] == self.sensor), None)

    def outside(self):
        """Sensoren som har «ute» som eget ord i navnet. Vises ved siden av pumpens egen føler ute."""
        return next((sensor for sensor in self.sensors if "ute" in sensor["name"].lower().split()), None)

    def long_warm(self):
        """Har rommet vært for varmt hele den siste timen?"""
        full = len(self.history) == self.history.maxlen
        if not full or self.target is None or self.temperature() is None:
            return False
        return all(round(degrees - self.target, 1) >= REACT for _, degrees in self.history)

    def temperature(self):
        """Målingen i rommet, eller None når den ikke er til å stole på."""
        if not self.updated or not self.own() or time.time() - self.same_since > FROZEN_READING:
            return None
        age = time.time() - datetime.fromisoformat(self.updated).timestamp()
        return self.own()["temperature"] if age < OLD_READING else None

    def half_hour_ago(self):
        old = [temperature for when, temperature in self.history if when > time.time() - STEP_EVERY - 120]
        return old[0]

    def expect(self, field, value, before):
        self.sent[field] = {"value": value, "before": before, "at": time.time()}
        self.save()

    def weak(self):
        return [fan for fan, when in self.too_weak.items() if time.time() - when < TOO_WEAK_FOR]

    def changed_at(self, field):
        return self.sent.get(field, {"at": 0})["at"]

    def waiting(self):
        return any(sent["before"] is not None for sent in self.sent.values())

    def stop(self, note=""):
        """Slutter å justere. Er «Raskere varme» på, setter adjust() viften tilbake etterpå."""
        self.target, self.after_rest, self.fan_auto, self.note = None, None, False, note
        self.warming = self.arriving = False
        self.sent.pop("temperature", None)
        if not self.boost:
            self.sent.pop("fan", None)
        self.save()

    def stop_fan(self, note=""):
        self.fan_auto, self.boost, self.warming, self.note = False, None, False, note
        self.sent.pop("fan", None)
        self.save()

    def check(self, reported):
        """Ser om noen andre har endret temperaturen, viften eller modusen. Da skal deres valg gjelde."""
        if self.target is not None and reported["mode"] not in (None, self.mode):
            self.stop(f"Modusen ble endret i appen eller med fjernkontrollen kl. {datetime.now():%H:%M}, så PC-en sluttet å justere.")
        for field, name, stop in (("temperature", "Temperaturen", self.stop), ("fan", "Viften", self.stop_fan)):
            sent, now = self.sent.get(field), reported[field]
            if not sent or now is None:
                continue
            if now == sent["value"]:
                if sent["before"] is not None:
                    sent["before"] = None
                    if field == "fan" and not self.fan_auto and not self.boost:
                        del self.sent["fan"]
                    self.save()
            elif now != sent["before"]:
                stop(f"{name} ble endret i appen eller med fjernkontrollen kl. {datetime.now():%H:%M}, så PC-en sluttet å justere den.")
            elif time.time() - sent["at"] > 300:
                stop(f"{name}: pumpen bekreftet ikke endringen, så PC-en sluttet å justere den.")


class Refused(Exception):
    """Endringen ble ikke sendt. Teksten vises på siden."""


class Pump:
    """Holder forbindelsen til Toshiba, og viser alltid det pumpen selv har meldt."""

    def __init__(self, config):
        self.config = config
        self.manager = None
        self.logged, self.logged_at = None, 0
        self.device = None
        self.updated = None
        self.problem = "Kobler til Toshiba."
        self.lost = asyncio.Event()
        self.sending = asyncio.Lock()
        self.room = Room(config.get("sensor"))

    def connected(self):
        return bool(self.device and self.manager and self.manager.amqp_api and self.manager.amqp_api.device.connected)

    async def heard(self, device):
        self.updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.room.check(self.reported(device))

    @staticmethod
    def reported(device):
        return {
            "temperature": device.ac_temperature,
            "fan": device.ac_fan_mode.name,
            "mode": None if device.ac_mode == ToshibaAcMode.NONE else device.ac_mode.name,
        }

    async def connect(self):
        self.manager = create_manager(self.config)
        async with asyncio.timeout(GIVE_UP_AFTER):
            await self.manager.connect()
            devices = await self.manager.get_devices()
        if len(devices) != 1:
            raise RuntimeError(f"Kontoen har {len(devices)} varmepumper, og dette er laget for én")
        device = devices[0]
        device.on_state_changed_callback.add(self.heard)
        device.on_heartbeat_callback.add(self.heard)
        await self.heard(device)
        self.device = device

    async def disconnect(self):
        manager, self.manager, self.device = self.manager, None, None
        if manager:
            try:
                async with asyncio.timeout(15):
                    await manager.shutdown()
            except Exception as error:
                print(f"Fikk ikke koblet pent fra: {type(error).__name__}", flush=True)

    async def stay_connected(self):
        retry = FIRST_RETRY
        while True:
            self.lost.clear()
            try:
                await self.connect()
            except ToshibaAcHttpApiAuthError as error:
                await self.disconnect()
                self.problem = "Toshiba godtok ikke innloggingen. Kjør «fjern», «test» og «installer» på PC-en."
                print(f"{self.problem} Detaljer: {error}", flush=True)
                # Flere forsøk kan låse kontoen, så vi venter til noen starter tjenesten på nytt.
                await asyncio.Event().wait()
            except Exception as error:
                await self.disconnect()
                self.problem = "PC-en får ikke kontakt med Toshiba. Den prøver igjen av seg selv."
                print(f"Feil, prøver igjen om {retry // 60} min: {type(error).__name__}: {error}", flush=True)
                await asyncio.sleep(retry)
                retry = min(retry * 2, MAX_RETRY)
                continue
            print("Koblet til varmepumpen.", flush=True)
            started = time.monotonic()
            await self.watch()
            self.problem = "Mistet kontakten med Toshiba. Kobler til igjen."
            print(self.problem, flush=True)
            await self.disconnect()
            # Varte forbindelsen en stund, var det bare et kort brudd.
            if time.monotonic() - started > MAX_RETRY:
                retry = FIRST_RETRY
            await asyncio.sleep(5 if retry == FIRST_RETRY else retry)
            retry = min(retry * 2, MAX_RETRY)

    async def watch(self):
        """Kommer tilbake når forbindelsen har vært borte i to minutter, eller en sending hang."""
        gone = 0
        while gone < 12 and not self.lost.is_set():
            try:
                await asyncio.wait_for(self.lost.wait(), 10)
            except asyncio.TimeoutError:
                gone = 0 if self.connected() else gone + 1

    async def follow_room(self):
        """Leser Tapo hvert minutt, og flytter pumpen når rommet trenger det."""
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            while True:
                await self.room.read(session)
                try:
                    await self.adjust()
                except Refused as error:
                    print(f"Justerte ikke: {error}", flush=True)
                try:
                    self.log()
                except OSError as error:
                    print(f"Fikk ikke skrevet loggen: {error}", flush=True)
                await asyncio.sleep(60)

    def log(self):
        if not self.connected():
            return
        room, state = self.room, self.status()
        own, outside = room.own() or {}, room.outside() or {}
        settings = {
            "på": int(state["on"]),
            "modus": state["mode"],
            "ønsket": state["room"],
            "innstilt": state["temperature"],
            "vifte": state["fan"],
            "pc_velger_vifte": int(state["fan_auto"]),
            "raskere": int(state["boost"]),
        }
        if settings == self.logged and time.time() - self.logged_at < LOG_EVERY:
            return
        self.logged, self.logged_at = settings, time.time()
        row = {
            "tid": f"{datetime.now():%Y-%m-%d %H:%M}",
            **settings,
            "stue": own.get("temperature"),
            "ute": outside.get("temperature"),
            "pumpe_inne": state["indoor"],
            "pumpe_ute": state["outdoor"],
        }
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > LOG_SIZE:
            LOG.replace(LOG.with_name("logg-forrige.csv"))
        new = not LOG.exists()
        with LOG.open("a", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, row)
            if new:
                writer.writeheader()
            writer.writerow(row)

    def can_follow(self):
        """Pumpen er på og varmer eller kjøler vanlig, så den kan styres etter Tapo."""
        device = self.device
        return (
            device.ac_status == ToshibaAcStatus.ON
            and device.ac_mode.name in DIRECTION
            and device.ac_merit_a != ToshibaAcMeritA.HEATING_8C
        )

    async def adjust(self):
        async with self.sending:
            room = self.room
            if self.connected():
                room.check(self.reported(self.device))
            if not self.connected() or not self.can_follow() or room.waiting():
                return
            now = room.temperature()
            if room.boost and room.target is not None and now is not None and self.missing(now) <= BOOST_DONE:
                return await self.calm_boost()
            if room.boost and (room.target is None or time.time() - room.boost["at"] > BOOST_FOR):
                return await self.end_boost()
            if room.target is None or now is None:
                return
            if room.boost:
                fan = room.sent["fan"]["value"]
                wanted = boost_fan(self.missing(now), fan)
                if wanted != fan:
                    await self.move("fan", wanted)
                    room.save()
                    return
            if room.fan_auto and not room.boost and await self.warm_up(now):
                return
            if room.arriving and self.missing(now) <= 0:
                return await self.settle(now)
            # Én under det som holder, for rommet har ofte litt ekstra varme fra før. Trengs mer, kommer det en time etter.
            if room.after_rest is not None and self.missing(now) >= 0:
                setpoint, room.after_rest = room.after_rest, None
                await self.move("temperature", setpoint - 1 if room.mode == "HEAT" else setpoint)
                await self.usual_fan()
                room.save()
                return
            # Vifte 1 er bare for når rommet er for varmt. Er temperaturen nådd, går viften opp uten å vente på tur.
            if room.after_rest is None and self.missing(now) >= 0 and await self.usual_fan():
                room.save()
                return
            wait = STEP_EVERY if abs(self.missing(now)) >= CLOSE_ENOUGH else CALM
            if time.time() - max(room.changed_at("temperature"), room.changed_at("fan")) < wait:
                return
            if room.after_rest is None and await self.back_up(now):
                return
            steady = abs(self.missing(now)) <= 0.3 and abs(now - room.half_hour_ago()) < 0.2
            usual_fan = room.sent.get("fan", {}).get("value", ROOM_FANS[1]) == ROOM_FANS[1]
            if room.after_rest is None and steady and usual_fan and time.time() - room.changed_at("temperature") > HELD_FOR:
                room.held[room.mode] = room.sent["temperature"]["value"] - room.target
                room.save()
            # Er viften under det den vanligvis skal være, går den opp først. Ellers pumpen, og viften når den ikke får gå lenger.
            tries = [self.adjust_setpoint, self.adjust_fan]
            if room.fan_auto and not room.boost and ROOM_FANS.index(room.sent["fan"]["value"]) < self.lowest_fan():
                tries.reverse()
            if not await tries[0](now):
                await tries[1](now)

    def missing(self, now):
        return round(left(self.room.mode, self.room.target, now, now)[0], 1)

    async def adjust_setpoint(self, now):
        room = self.room
        if room.after_rest is not None:
            return False
        calm = room.fan_auto and not room.boost and ROOM_FANS.index(room.sent["fan"]["value"]) < highest_fan()
        setpoint = next_setpoint(
            room.mode, room.target, now, room.half_hour_ago(), room.sent["temperature"]["value"], USUAL_MORE if calm else None,
        )
        return await self.move("temperature", setpoint)

    async def adjust_fan(self, now):
        room = self.room
        if not room.fan_auto or room.boost:
            return False
        fan = room.sent["fan"]["value"]
        unchanged_for = time.time() - room.changed_at("fan")
        wanted = next_fan(
            room.mode, room.target, now, room.half_hour_ago(), fan, unchanged_for, room.weak(),
            self.lowest_fan(), highest_fan(), STEP_EVERY if evening() else FAN_DOWN_AFTER,
        )
        if ROOM_FANS.index(wanted) > ROOM_FANS.index(fan):
            room.too_weak[fan] = time.time()
        return await self.move("fan", wanted)

    async def warm_up(self, now):
        """Rett på vifte 3 når det er langt igjen, og ned til 2 når det nærmer seg."""
        room, fan = self.room, self.room.sent["fan"]["value"]
        if ROOM_FANS.index(fan) > highest_fan():
            return await self.quieter(now)
        if self.missing(now) >= FAR and fan != ROOM_FANS[2] and highest_fan() == 2:
            # Holdt ikke 2 sist, blir viften stående på 3 etterpå.
            room.warming, wanted = ROOM_FANS[1] not in room.weak(), ROOM_FANS[2]
        elif room.warming and self.missing(now) <= NEAR:
            room.warming, room.arriving, wanted = False, True, ROOM_FANS[1]
        else:
            return False
        await self.move("fan", wanted)
        room.save()
        return True

    async def quieter(self, now):
        """Ned fra vifte 3 når dagen begynner. Pumpen settes opp til det som vanligvis holder med vifte 2."""
        room = self.room
        room.warming, room.arriving = False, room.arriving or room.warming
        room.too_weak.pop(ROOM_FANS[1], None)
        await self.move("fan", ROOM_FANS[highest_fan()])
        holds = first_setpoint(room.mode, room.target, now, self.device.ac_indoor_temperature, room.held.get(room.mode))
        if room.after_rest is None and self.missing(now) > -REACT and (holds - room.sent["temperature"]["value"]) * DIRECTION[room.mode] > 0:
            await self.move("temperature", holds)
        room.save()
        return True

    async def start_fan(self):
        """Begynner på den styrken viften har. Står den på noe annet enn 1 til 3, får den stå."""
        boost, self.room.boost = self.room.boost, None
        fan = boost["fan"] if boost else self.device.ac_fan_mode.name
        self.room.fan_auto = fan in ROOM_FANS
        self.room.too_weak = {}
        if self.room.fan_auto:
            fan = ROOM_FANS[min(highest_fan(), max(ROOM_FANS.index(fan), self.lowest_fan()))]
            now = self.room.temperature()
            if now is not None and self.missing(now) >= FAR and highest_fan() == 2:
                fan, self.room.warming = ROOM_FANS[2], True
        if self.room.fan_auto or boost:
            await self.move("fan", fan)

    def lowest_fan(self):
        if self.device.ac_mode != ToshibaAcMode.HEAT:
            return 0
        if self.room.long_warm():
            return 0
        now = self.room.temperature()
        if evening() and ROOM_FANS[0] not in self.room.weak() and (now is None or self.missing(now) < NEAR):
            return 0
        outside = self.device.ac_outdoor_temperature
        return 1 if outside is None or outside < COLD_OUTSIDE else 0

    async def usual_fan(self):
        """Setter viften opp til den laveste som brukes nå, hvis den står lavere."""
        room = self.room
        if not room.fan_auto or room.boost or ROOM_FANS.index(room.sent["fan"]["value"]) >= self.lowest_fan():
            return False
        return await self.move("fan", ROOM_FANS[self.lowest_fan()])

    async def end_boost(self):
        fan, self.room.boost = self.room.boost["fan"], None
        await self.move("fan", fan)
        self.room.save()

    async def calm_boost(self):
        """Avslutter «Raskere varme» litt før målet, med vifte 2 det siste stykket. Den som velger viften selv, får sin egen tilbake."""
        room = self.room
        if room.fan_auto:
            room.boost["fan"] = ROOM_FANS[1]
        room.warming, room.arriving = False, room.after_rest is None
        await self.end_boost()

    async def back_up(self, now):
        """Har pumpen vært trappet langt ned fordi det var for varmt, går den opp igjen før rommet faller langt forbi målet."""
        room = self.room
        if room.mode != "HEAT" or not 0.2 <= self.missing(now) < CLOSE_ENOUGH or now > room.half_hour_ago():
            return False
        holds = first_setpoint(room.mode, room.target, now, None, room.held.get(room.mode))
        if holds - room.sent["temperature"]["value"] < 2:
            return False
        await self.move("temperature", holds - 1)
        await self.usual_fan()
        room.save()
        return True

    async def settle(self, now):
        """Setter pumpen ned til det som holder temperaturen, så rommet ikke går forbi."""
        room = self.room
        room.arriving = False
        holds = first_setpoint(room.mode, room.target, now, self.device.ac_indoor_temperature, room.held.get(room.mode))
        if (room.sent["temperature"]["value"] - holds) * DIRECTION[room.mode] > 0:
            await self.move("temperature", holds)
        room.save()

    async def move(self, field, value):
        """Endrer pumpen på vegne av romstyringen, og husker det, så den kjenner igjen sin egen endring."""
        before = self.reported(self.device)[field]
        if value == before:
            if field not in self.room.sent or self.room.sent[field]["value"] != value:
                self.room.expect(field, value, None)
            return False
        print(f"Rommet er {self.room.temperature()}, ønsket {self.room.target}. {field}: {before} til {value}.", flush=True)
        self.room.expect(field, value, before)
        if field == "fan":
            await self.send(self.device.set_ac_fan_mode(ToshibaAcFanMode[value]))
        else:
            await self.send(self.device.set_ac_temperature(value))
        return True

    async def set_room(self, target):
        room = self.room
        if type(target) not in (int, float) or not ROOM_MIN <= target <= ROOM_MAX or target * 2 % 1:
            raise Refused("Ugyldig temperatur.")
        if not self.can_follow():
            raise Refused("Pumpen må stå på varme eller kjøling for å styres etter Tapo.")
        mode = self.device.ac_mode.name
        now, pump_reads = room.temperature(), self.device.ac_indoor_temperature
        if now is None:
            raise Refused("Mangler en fersk måling fra Tapo-sensoren.")
        held = room.held.get(mode)
        if mode == "HEAT" and target - now >= FAR:
            held = USUAL_MORE
        wanted = first_setpoint(mode, target, now, pump_reads, held)
        started = room.target is None
        room.target, room.mode, room.last_target[mode] = target, mode, target
        room.note, room.after_rest, room.arriving = "", None, target - now >= FAR and mode == "HEAT"
        if self.missing(now) <= -CLOSE_ENOUGH:
            room.after_rest, wanted = wanted, resting_setpoint(mode, target)
        await self.move("temperature", wanted)
        if started:
            await self.start_fan()
        elif room.after_rest is None:
            await self.usual_fan()
        room.save()

    async def set_fan_auto(self):
        if self.room.target is None:
            raise Refused("Velg ønsket temperatur etter Tapo først.")
        self.room.stop_fan()
        self.room.fan_auto = True
        fan = self.device.ac_fan_mode.name
        level = ROOM_FANS.index(fan) if fan in ROOM_FANS else 1
        await self.move("fan", ROOM_FANS[min(highest_fan(), max(level, self.lowest_fan()))])
        self.room.save()

    async def set_boost(self, on):
        room, now = self.room, self.room.temperature()
        if not on:
            return await self.end_boost() if room.boost else None
        if room.boost:
            return None
        if room.target is None:
            raise Refused("Velg ønsket temperatur etter Tapo først.")
        if now is None:
            raise Refused("Mangler en fersk måling fra Tapo-sensoren.")
        if self.missing(now) <= BOOST_DONE:
            raise Refused("Rommet er alt nesten på ønsket temperatur.")
        fan, wanted = self.device.ac_fan_mode.name, boost_fan(self.missing(now))
        if fan in BOOST_FANS[1:] and BOOST_FANS.index(fan) >= BOOST_FANS.index(wanted):
            raise Refused("Viften står alt så høyt.")
        room.boost, room.note = {"fan": fan, "at": time.time()}, ""
        await self.move("fan", wanted)

    def swings(self):
        supported = self.device.supported.ac_swing_mode
        return [mode for mode in supported if mode not in (ToshibaAcSwingMode.NONE, ToshibaAcSwingMode.HADA)]

    def status(self):
        room = self.room
        measured = {
            "tapo": room.own(),
            "tapoOutside": room.outside(),
            "measured": room.updated,
            "sensor": room.sensor,
            "room": room.target,
            "suggested": room.last_target.get(self.device.ac_mode.name) if self.device else None,
            "pending": room.waiting(),
            "roomMin": ROOM_MIN,
            "roomMax": ROOM_MAX,
            "fan_auto": room.fan_auto,
            "boost": bool(room.boost),
            "resting": room.after_rest is not None,
            "note": room.note,
            "trusted": room.temperature() is not None,
        }
        if not self.connected():
            return {"connected": False, "problem": self.problem, **measured}
        device = self.device
        return {
            "connected": True,
            "updated": self.updated,
            "on": device.ac_status == ToshibaAcStatus.ON,
            "mode": device.ac_mode.name,
            "modeName": show(device.ac_mode, MODES),
            "frost": device.ac_merit_a == ToshibaAcMeritA.HEATING_8C,
            "temperature": device.ac_temperature,
            "min": MIN_DEGREES,
            "max": MAX_DEGREES,
            "indoor": device.ac_indoor_temperature,
            "outdoor": device.ac_outdoor_temperature,
            "canFollow": self.can_follow(),
            **measured,
            "fan": device.ac_fan_mode.name,
            "swing": device.ac_swing_mode.name,
            "swings": [mode.name for mode in self.swings()],
        }

    async def send(self, sending):
        try:
            async with asyncio.timeout(10):
                await sending
        except Exception as error:
            # Kobler helt fra, så en sending som henger ikke når pumpen lenge etterpå.
            print(f"Fikk ikke sendt: {type(error).__name__}: {error}", flush=True)
            self.room.stop("En endring kom ikke fram til Toshiba, så PC-en sluttet å justere.")
            self.lost.set()
            raise Refused("Fikk ikke sendt til Toshiba. Prøv igjen om litt.") from error

    async def change(self, wanted):
        """Sender én endring. Bare feltet som er med, endres på pumpen."""
        if not isinstance(wanted, dict) or len(wanted) != 1:
            raise Refused("Ugyldig endring.")
        (field, value), = wanted.items()
        async with self.sending:
            if field == "room" and value is None:
                return self.room.stop()
            if not self.connected():
                raise Refused(self.problem)
            device = self.device
            if field == "on" and type(value) is bool:
                # Ønsket romtemperatur huskes. Styringen hviler til pumpen er på igjen.
                return await self.send(device.set_ac_status(ToshibaAcStatus.ON if value else ToshibaAcStatus.OFF))
            if device.ac_status != ToshibaAcStatus.ON:
                raise Refused("Pumpen er av.")
            if field == "room":
                return await self.set_room(value)
            if field == "fan_auto" and value is True:
                return await self.set_fan_auto()
            if field == "boost" and type(value) is bool:
                return await self.set_boost(value)
            if field == "temperature":
                if type(value) is not int or not MIN_DEGREES <= value <= MAX_DEGREES:
                    raise Refused("Ugyldig temperatur.")
                if device.ac_merit_a == ToshibaAcMeritA.HEATING_8C or device.ac_mode == ToshibaAcMode.FAN:
                    raise Refused("Temperaturen kan ikke endres slik pumpen står nå.")
                self.room.stop()
                sending = device.set_ac_temperature(value)
            elif field == "fan" and value in FANS:
                self.room.stop_fan()
                sending = device.set_ac_fan_mode(ToshibaAcFanMode[value])
            elif field == "mode" and value in DIRECTION:
                self.room.stop()
                sending = device.set_ac_mode(ToshibaAcMode[value])
            elif field == "swing" and value in [mode.name for mode in self.swings()]:
                sending = device.set_ac_swing_mode(ToshibaAcSwingMode[value])
            else:
                raise Refused("Ugyldig endring.")
            await self.send(sending)


def own_address(request):
    """Bare IP-adresser og localhost, så en fremmed nettside ikke kan late som den er denne PC-en."""
    host = request.url.host or ""
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@web.middleware
async def guard(request, handler):
    origin = request.headers.get("Origin")
    if not own_address(request) or origin not in (None, SITE, f"http://{request.host}"):
        raise web.HTTPForbidden()
    if request.method == "POST" and (origin is None or request.content_type != "application/json"):
        raise web.HTTPForbidden()
    response = web.Response() if request.method == "OPTIONS" else await handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Origin"
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


def history(hours=24):
    """Loggen for det siste døgnet, til grafen på siden."""
    def number(text):
        return float(text) if text else None

    since, points = time.time() - hours * 3600, []
    for path in (LOG.with_name("logg-forrige.csv"), LOG):
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                try:
                    at = datetime.strptime(row["tid"], "%Y-%m-%d %H:%M").timestamp()
                    if at < since:
                        continue
                    points.append({
                        "time": int(at * 1000),
                        "on": row["på"] == "1",
                        "room": number(row["stue"]),
                        "wanted": number(row["ønsket"]),
                        "outside": number(row["ute"]),
                        "temperature": number(row["innstilt"]),
                        "fan": row["vifte"],
                    })
                except (KeyError, TypeError, ValueError):
                    continue  # En linje som ble skrevet halvveis
    return points


def create_app(pump):
    async def get_status(_request):
        return web.json_response(pump.status())

    async def get_history(_request):
        return web.json_response(history())

    async def post_change(request):
        try:
            await pump.change(await request.json())
        except (ValueError, TypeError):
            return web.json_response({"error": "Ugyldig endring."}, status=400)
        except Refused as error:
            return web.json_response({"error": str(error)}, status=409)
        return web.json_response({"sent": True})

    def file(name):
        async def get_file(_request):
            return web.FileResponse(APP.parent / name)
        return get_file

    app = web.Application(middlewares=[guard], client_max_size=1024)
    app.router.add_get("/status", get_status)
    app.router.add_get("/logg", get_history)
    app.router.add_post("/endre", post_change)
    app.router.add_route("OPTIONS", "/{path:.*}", get_status)
    app.router.add_get("/", file("varmepumpe.html"))
    app.router.add_get("/skumring.svg", file("skumring.svg"))
    return app


async def serve():
    pump = Pump(json.loads(CONFIG.read_text()))
    runner = web.AppRunner(create_app(pump), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(pump.stay_connected())
            tasks.create_task(pump.follow_room())
    finally:
        await pump.disconnect()
        await runner.cleanup()


def run():
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
    asyncio.run(serve())


async def read_sensor_names():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(TAPO_URL) as response:
            return [sensor["name"] for sensor in (await response.json())["sensors"]]


def choose_sensor():
    """Spør hvilken Tapo-sensor som står i samme rom som pumpen."""
    config = json.loads(CONFIG.read_text())
    try:
        names = asyncio.run(read_sensor_names())
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        names = []
    if not names:
        print("Fikk ingen målinger fra temperaturprogrammet på denne PC-en.")
        print("Sjekk det med: systemctl --user status tapo-sensor")
        return False
    print("Hvilken sensor står i samme rom som varmepumpen?")
    for number, name in enumerate(names, 1):
        print(f"  {number}. {name}")
    answer = input("Skriv nummeret: ").strip()
    if not answer.isdecimal() or not 1 <= int(answer) <= len(names):
        print("Fant ikke det nummeret. Ingenting er satt opp.")
        return False
    config["sensor"] = names[int(answer) - 1]
    save_config(config)
    return True


def install():
    if not CONFIG.exists():
        print("Kjør «test» først. Den må virke før tjenesten kan settes opp.")
        return 1
    here = Path(__file__).resolve().parent
    missing = [name for name in PAGE_FILES if not (here / name).exists()]
    if missing:
        print(f"Mangler {' og '.join(missing)} i samme mappe som programmet.")
        return 1
    if not choose_sensor():
        return 1
    if here != APP.parent.resolve():
        for name in (Path(__file__).name, *PAGE_FILES):
            shutil.copy(here / name, APP.parent / name)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(
        "[Unit]\n"
        "Description=Styrer varmepumpen fra jukebox-siden\n\n"
        "[Service]\n"
        f'ExecStart="{sys.executable}" "{APP}" kjor\n'
        "Restart=always\n"
        # En krasj skal ikke gi tette innlogginger hos Toshiba.
        "RestartSec=300\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    systemctl = ["systemctl", "--user"]
    subprocess.run([*systemctl, "daemon-reload"], check=True)
    subprocess.run([*systemctl, "enable", "varmepumpe"], check=True)
    subprocess.run([*systemctl, "restart", "varmepumpe"], check=True)
    # Gjør at tjenesten starter selv om ingen har logget inn på PC-en.
    if subprocess.run(["loginctl", "enable-linger"]).returncode:
        print("Merk: tjenesten starter først når du logger inn på PC-en.")
    print(f"Tjenesten er satt opp. Se pumpen på http://localhost:{PORT}")
    return 0


def service_status():
    subprocess.run(["systemctl", "--user", "--no-pager", "status", "varmepumpe"])
    return 0


def remove():
    subprocess.run(["systemctl", "--user", "disable", "--now", "varmepumpe"], stderr=subprocess.DEVNULL)
    UNIT.unlink(missing_ok=True)
    ROOM_STATE.unlink(missing_ok=True)
    CONFIG.unlink(missing_ok=True)
    print("Tjenesten er stoppet, og innloggingen er slettet fra denne PC-en.")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    commands = {"test": test, "installer": install, "status": service_status, "kjor": run, "fjern": remove}
    if len(args) == 2 and args[0] == "grader":
        sys.exit(set_degrees(args[1]))
    if len(args) != 1 or args[0] not in commands:
        print(__doc__)
        sys.exit(1)
    sys.exit(commands[args[0]]())
