#!/usr/bin/env python3
"""To-Do-Bot: Telegram-Gruppe (Text oder Sprachnachricht) -> Trello-Karten + Erinnerungen per Telegram.

Ablauf: Nachricht kommt in der Gruppe an -> bei Sprache wird sie in Text umgewandelt (Google Gemini)
-> Claude sortiert in To-Dos + Termin + Erinnerung -> jedes To-Do wird eine Karte in der Trello-Liste
"💡 To-Do's Franny", mit dem Absender (Sunny oder Franz) als Verantwortlichem.
Erinnerungen und Abend-Check liest der Bot aus dem Board und schickt sie in die Gruppe
(Tasten: Erledigt / spaeter erinnern). "Erledigt" hakt die Karte ab und verschiebt sie nach "✅ Done".
Der Bot merkt sich nur, wann er schon erinnert hat (geheime Gist-Datei bot.json).
Die eigene To-Do-App (Ordner docs/) bleibt bestehen, wird vom Bot aber weder gelesen noch beschrieben.
Keine Schluessel im Code: alles kommt aus Umgebungsvariablen (.env lokal, Secrets in der Cloud).
"""
import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

# --- Einstellungen (aus Umgebungsvariablen) ---------------------------------
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()  # Chat-ID der Gruppe (eine negative Zahl)
TG_USERS_RAW = os.environ.get("TELEGRAM_USERS", "")  # "123456=sunny,789012=franz"
GIST_TOKEN = os.environ.get("GIST_TOKEN", "")
GIST_ID = os.environ.get("TODO_GIST_ID", "").strip()
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "")  # bevorzugtes Modell, sonst automatisch das neueste Flash-Modell
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-4-5-20251001")
TZ = ZoneInfo(os.environ.get("TIMEZONE", "Europe/Vienna"))

TRELLO_KEY = os.environ.get("TRELLO_KEY", "")
TRELLO_TOKEN = os.environ.get("TRELLO_TOKEN", "")
TRELLO_BOARD = os.environ.get("TRELLO_BOARD", "650afb3aff362a82a66495ce")  # Franny's To-Do's
LIST_NEW = os.environ.get("TRELLO_LIST_NEU", "650afb53504a3c905fc814b3")  # 💡 To-Do's Franny
LIST_DONE = os.environ.get("TRELLO_LIST_DONE", "651d04cc32f597be1586459f")  # ✅ Done

TG = f"https://api.telegram.org/bot{TG_TOKEN}"
GH = "https://api.github.com"
TR = "https://api.trello.com/1"
STATE_FILE = "bot.json"  # Gist-Datei des Bots: wann schon erinnert wurde, Abend-Check von heute

EVENING = int(os.environ.get("EVENING_HOUR", "18"))  # Abend-Check (und "am Vorabend") um 18 Uhr Ortszeit
SNOOZE_AFTERNOON = 15  # Taste "Heute 15 Uhr"
SNOOZE_EVENING = 17  # Taste "Heute 17 Uhr"
SNOOZE_MORNING = 8  # Taste "Morgen 8 Uhr"
MORNING = int(os.environ.get("MORNING_HOUR", "8"))  # Morgen-Erinnerung pro Person um 8 Uhr
MAX_LINES = 15  # so viele Zeilen pro Abschnitt, sonst "... und X weitere"

# Wer ist wer: Trello-Mitglieds-ID (aus dem Board). Die Telegram-IDs kommen aus TELEGRAM_USERS.
PEOPLE = {
    "sunny": {"name": "Sunny", "emoji": "🎀", "trello": "63d7ed7a59d9b8ad83c2ba01"},
    "franz": {"name": "Franz", "emoji": "🧢", "trello": "6511a40805ea1bb6b2b2fd46"},
}
PERSON_BY_TRELLO = {p["trello"]: k for k, p in PEOPLE.items()}


def parse_users(raw):
    """'123=sunny,456=franz' -> {'123': 'sunny', '456': 'franz'}"""
    out = {}
    for part in raw.replace(";", ",").split(","):
        tg_id, _, who = part.strip().partition("=")
        if tg_id.strip() and who.strip().lower() in PEOPLE:
            out[tg_id.strip()] = who.strip().lower()
    return out


TG_USERS = parse_users(TG_USERS_RAW)


# --- Zeit ----------------------------------------------------------------------
def utc_iso(dt):
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def due_local(due):
    """'YYYY-MM-DD' (ganztags = 09:00) oder 'YYYY-MM-DDTHH:MM' -> datetime in TZ."""
    if len(due) == 10:
        due += "T09:00"
    return datetime.fromisoformat(due).replace(tzinfo=TZ)


def fmt_due(due):
    return f"{parse_iso(due).astimezone(TZ):%d.%m. %H:%M}" if due else ""


def remind_at_of(due, remind):
    """remind = Minuten vor dem Termin oder 'abend' (= am Vorabend um EVENING Uhr). Ohne Angabe: zum Termin."""
    if not due:
        return None
    d = due_local(due)
    if remind == "abend":
        return utc_iso((d - timedelta(days=1)).replace(hour=EVENING, minute=0, second=0, microsecond=0))
    return utc_iso(d - timedelta(minutes=int(remind or 0)))


def snooze_time(code, now):
    """Ziel der Tasten: '1h', 'nm' (heute 15 Uhr), 'ab' (heute 17 Uhr), 'mo' (morgen 8 Uhr). Schon vorbei = naechster Tag."""
    if code == "mo":
        return (now + timedelta(days=1)).replace(hour=SNOOZE_MORNING, minute=0, second=0, microsecond=0)
    hour = {"nm": SNOOZE_AFTERNOON, "ab": SNOOZE_EVENING}.get(code)
    if hour is None:
        return now + timedelta(hours=1)
    t = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def snooze_text(when, now):
    if when.date() == now.date():
        return f"heute um {when:%H:%M} Uhr"
    if when.date() == (now + timedelta(days=1)).date():
        return f"morgen um {when:%H:%M} Uhr"
    return f"am {when:%d.%m. um %H:%M} Uhr"


# --- Telegram ----------------------------------------------------------------
def tg_send(chat_id, text, buttons=None, reply_to=None):
    body = {"chat_id": chat_id, "text": text}
    if buttons:
        body["reply_markup"] = {"inline_keyboard": buttons}
    if reply_to:
        body["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    res = requests.post(f"{TG}/sendMessage", json=body, timeout=30).json()
    if not res.get("ok"):
        print("Telegram hat die Antwort abgelehnt:", res.get("description"), flush=True)
    return res


def tg_edit(chat_id, message_id, text):
    requests.post(f"{TG}/editMessageText",
                  json={"chat_id": chat_id, "message_id": message_id, "text": text}, timeout=30)


# --- Trello --------------------------------------------------------------------
def trello(method, path, **params):
    """Ruft Trello auf. Zugang per Header (nicht in der URL), Fehlertexte ohne Schluessel."""
    headers = {"Authorization": f'OAuth oauth_consumer_key="{TRELLO_KEY}", oauth_token="{TRELLO_TOKEN}"'}
    r = requests.request(method, f"{TR}{path}", headers=headers, params=params, timeout=30)
    if not r.ok:
        raise RuntimeError(f"Trello {method} {path}: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


def board_cards():
    return trello("GET", f"/boards/{TRELLO_BOARD}/cards", filter="open",
                  fields="name,desc,due,dueComplete,idList,idMembers,shortUrl")


JOLIE_MARK = "⏰ Jolie-Erinnerung"  # steht in der Beschreibung von Karten, an die Jolie in ihrem eigenen Chat erinnert


def group_cards():
    """Karten, um die sich der Bot in der Gruppe kuemmert (ohne die von Jolie)."""
    return [c for c in board_cards() if JOLIE_MARK not in (c.get("desc") or "")]


def is_active(card):
    return not card.get("dueComplete") and card.get("idList") != LIST_DONE


def who(card):
    ps = [PEOPLE[PERSON_BY_TRELLO[m]] for m in card.get("idMembers", []) if m in PERSON_BY_TRELLO]
    return " & ".join(f"{p['emoji']} {p['name']}" for p in ps) or "ihr zwei"


def who_emoji(card):
    return "".join(PEOPLE[PERSON_BY_TRELLO[m]]["emoji"] for m in card.get("idMembers", []) if m in PERSON_BY_TRELLO) or "👤"


# --- Gedaechtnis des Bots (geheime Gist-Datei bot.json) ------------------------
_state = None


def gh_headers():
    return {"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json"}


def get_state():
    """Wird einmal geladen und dann im Speicher gehalten - nur dieser eine Bot schreibt die Datei."""
    global _state
    if _state is None:
        r = requests.get(f"{GH}/gists/{GIST_ID}", headers=gh_headers(), timeout=30)
        r.raise_for_status()
        f = r.json()["files"].get(STATE_FILE)
        content = (f["content"] if not f.get("truncated") else requests.get(f["raw_url"], timeout=30).text) if f else ""
        _state = json.loads(content or "{}")
        _state.setdefault("cards", {})
    return _state


def save_state():
    r = requests.patch(f"{GH}/gists/{GIST_ID}", headers=gh_headers(), timeout=30,
                       json={"files": {STATE_FILE: {"content": json.dumps(_state, ensure_ascii=False, indent=1)}}})
    r.raise_for_status()


# --- Sprache -> Text (Gemini) --------------------------------------------------
def gemini_candidates():
    """Stabile Gemini-Flash-Modelle, neueste zuerst (Modellnamen aendern sich bei Google oefter)."""
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers={"x-goog-api-key": GEMINI_KEY}, params={"pageSize": 200}, timeout=30)
    r.raise_for_status()
    skip = ("lite", "image", "tts", "live", "preview", "exp", "thinking", "robotics", "computer", "embedding")
    found = []
    for m in r.json().get("models", []):
        n = m["name"].split("/")[-1]
        if (n.startswith("gemini-") and "flash" in n and "generateContent" in m.get("supportedGenerationMethods", [])
                and not any(x in n for x in skip)):
            v = re.match(r"gemini-(\d+(?:\.\d+)?)", n)
            found.append((float(v.group(1)) if v else 0, n))
    if not found:
        raise RuntimeError("Kein passendes Gemini-Modell gefunden")
    names = [n for _, n in sorted(found, reverse=True)]
    if GEMINI_MODEL:  # bevorzugtes Modell zuerst, die anderen als Ersatz
        names = [GEMINI_MODEL] + [n for n in names if n != GEMINI_MODEL]
    return names


_gemini_ok = None  # Modell, das schon funktioniert hat


# Dateiendung -> Format, falls Telegram keins mitschickt (Sprachnachrichten sind meist .oga/.ogg)
AUDIO_TYPES = {"oga": "audio/ogg", "ogg": "audio/ogg", "opus": "audio/ogg", "m4a": "audio/mp4", "mp4": "audio/mp4",
               "aac": "audio/aac", "mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac"}
NOT_UNDERSTOOD = "???"


def transcribe(file_id, mime=None):
    global _gemini_ok
    info = requests.get(f"{TG}/getFile", params={"file_id": file_id}, timeout=30).json()
    path = info["result"]["file_path"]
    audio = requests.get(f"https://api.telegram.org/file/bot{TG_TOKEN}/{path}", timeout=60).content
    mime = mime or AUDIO_TYPES.get(path.rsplit(".", 1)[-1].lower(), "audio/ogg")
    print(f"Sprachnachricht: {len(audio) // 1024} KB, {mime}", flush=True)  # Inhalt nie ins (oeffentliche) Protokoll
    body = {"contents": [{"parts": [
        {"text": "Schreibe diese deutsche Sprachnachricht wortgetreu auf. Gib nur den Text aus. "
                 f"Wenn du nichts verstehst, antworte nur mit {NOT_UNDERSTOOD}"},
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(audio).decode()}},
    ]}]}
    last = None
    for model in ([_gemini_ok] if _gemini_ok else gemini_candidates()[:4]):
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": GEMINI_KEY}, json=body, timeout=40,
            )
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            # neuere Modelle schicken teils Denk-Abschnitte mit - nur den eigentlichen Text nehmen
            text = " ".join(p["text"] for p in parts if p.get("text") and not p.get("thought")).strip()
            _gemini_ok = model
            print("Gemini-Modell:", model, "-", len(text), "Zeichen", flush=True)
            return text
        except Exception as e:
            print(f"Gemini {model} ging nicht: {e!r}", flush=True)
            last = e
    raise last


# --- Text -> To-Dos (Claude) ---------------------------------------------------
def sort_todos(text, sender):
    now = datetime.now(TZ)
    system = (
        "Du sortierst gesprochene oder getippte To-Dos fuer Sunny und Franz, die eine gemeinsame Gruppe nutzen.\n"
        f"Heute ist {now:%A, %d.%m.%Y}, {now:%H:%M} Uhr (Zeitzone {TZ.key}).\n"
        f"Die Nachricht schreibt {sender}.\n"
        "Regeln:\n"
        "- Nur echte Aufgaben anlegen. Smalltalk, Fragen, Reaktionen ('ok', 'danke', 'haha') und Gespraeche "
        "zwischen den beiden sind KEINE To-Dos: dann ist die Liste leer.\n"
        "- Mehrere To-Dos in einer Nachricht = mehrere To-Dos.\n"
        "- title kurz und konkret, mit Verb am Anfang, Sprache wie der Absender sie sagt (Deutsch).\n"
        "- due: nur wenn ein Termin genannt wird, als ISO-Zeit lokal (YYYY-MM-DDTHH:MM). Ohne Uhrzeit 09:00. "
        "'morgen', 'Freitag' usw. ab heute ausrechnen. Sonst null.\n"
        "- remind: Minuten VOR dem Termin, zu denen erinnert werden soll (z. B. 'eine Stunde vorher' = 60, "
        "'am Vortag' = 1440), oder \"abend\" fuer 'am Vorabend' / 'abends vorher'. "
        "Bei Termin ohne Angabe 0 (= zum Termin). Ohne Termin null.\n"
        "- notes: nur Zusatzdetails, die nicht in den Titel passen, sonst leer.\n"
        "- wer: fuer wen die Aufgabe ist, aber NUR wenn die Nachricht es sagt ('fuer Franz', 'Franz soll ...', 'fuer Sunny', 'fuer uns beide' = beide). Sonst null (= der Absender selbst, auch bei 'ich' und 'mir').\n"
        "- Erfinde nichts."
    )
    tool = {
        "name": "todos_anlegen",
        "description": "Legt die erkannten To-Dos an. Leere Liste, wenn die Nachricht kein To-Do enthaelt.",
        "input_schema": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "due": {"type": ["string", "null"]},
                            "remind": {"type": ["integer", "string", "null"]},
                            "notes": {"type": "string"},
                            "wer": {"type": ["string", "null"], "enum": ["sunny", "franz", "beide", None]},
                        },
                        "required": ["title", "due", "remind"],
                    },
                }
            },
            "required": ["todos"],
        },
    }
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01"},
        json={
            "model": MODEL,
            "max_tokens": 1000,
            "system": system,
            "tools": [tool],
            "tool_choice": {"type": "tool", "name": "todos_anlegen"},
            "messages": [{"role": "user", "content": text}],
        },
        timeout=60,
    )
    r.raise_for_status()
    for block in r.json()["content"]:
        if block["type"] == "tool_use":
            return block["input"]["todos"]
    return []


# --- Nachrichten -----------------------------------------------------------------
def open_list():
    cards = [c for c in board_cards() if is_active(c) and (c.get("due") or c["idList"] == LIST_NEW)]
    if not cards:
        return "🎉 Nichts offen – ihr seid komplett durch!"
    out = []
    for key in list(PEOPLE) + [None]:
        # Karten fuer beide stehen bei beiden; ohne bekannte Person unter "Ohne Verantwortlichen"
        mine = [c for c in cards if (key in {PERSON_BY_TRELLO.get(m) for m in c.get("idMembers", [])} if key
                                     else not any(m in PERSON_BY_TRELLO for m in c.get("idMembers", [])))]
        if not mine:
            continue
        out.append(f"{PEOPLE[key]['emoji']} {PEOPLE[key]['name']}" if key else "👤 Ohne Verantwortlichen")
        mine.sort(key=lambda c: c.get("due") or "9999")
        out += [f"  • {c['name']}" + (f" ⏰ {fmt_due(c['due'])}" if c.get("due") else "") for c in mine[:MAX_LINES]]
        if len(mine) > MAX_LINES:
            out.append(f"  … und {len(mine) - MAX_LINES} weitere")
    return "\n".join(out)


def handle(msg):
    chat_id = str(msg["chat"]["id"])
    sender = msg.get("from") or {}
    if sender.get("is_bot"):
        return
    uid = str(sender.get("id", ""))
    text = (msg.get("text") or "").strip()
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

    if cmd == "/id":  # Hilfe bei der Einrichtung: zeigt die Zahlen, die in die Secrets gehoeren
        tg_send(chat_id, f"Hier, deine Daten 😎\nTelegram-ID: {uid}\nChat-ID: {chat_id}", reply_to=msg.get("message_id"))
        return
    if not TG_CHAT:
        tg_send(chat_id, f"Hey! Die Chat-ID dieser Gruppe ist {chat_id}. Trag sie bitte als TELEGRAM_CHAT_ID ein.")
        return
    if chat_id != TG_CHAT:
        return  # Fremde Chats werden ignoriert
    person = TG_USERS.get(uid)
    if not person:
        if cmd:
            tg_send(chat_id, f"Dich kenn ich noch nicht 🤷 Deine Telegram-ID ist {uid} – die muss noch in TELEGRAM_USERS rein.")
        return  # Unbekannte schreiben keine Karten

    print("Nachricht erhalten:", person, "-", "Sprache" if (msg.get("voice") or msg.get("audio")) else "Text", flush=True)
    reply_to = msg.get("message_id")
    if cmd in ("/start", "/hilfe"):
        tg_send(chat_id, "Moin! 👋 Schreibt oder sprecht mir einfach eure Aufgaben rein, z. B. 'Wasser kaufen am Dienstag' "
                         "oder 'Für Franz: Angebot schreiben bis Freitag 14 Uhr, eine Stunde vorher erinnern'. "
                         "Ich mach daraus Trello-Karten und trag den Verantwortlichen ein. "
                         "Mit /offen siehst du, was noch ansteht.")
        return
    if cmd in ("/offen", "/listen"):
        tg_send(chat_id, open_list())
        return

    voice = msg.get("voice") or msg.get("audio")
    if voice:
        text = transcribe(voice["file_id"], voice.get("mime_type"))
        if len(text) < 3 or text.strip(" .!?").lower() in ("", "unknown", "unbekannt", NOT_UNDERSTOOD.lower()):
            tg_send(chat_id, "🎤 Hm, die Sprachnachricht hab ich nicht verstanden. "
                             "Sprich sie nochmal ein oder tipp's kurz ab.", reply_to=reply_to)
            return
        tg_send(chat_id, f"🎤 Hab ich verstanden: {text}", reply_to=reply_to)
    if not text or cmd:
        return

    found = sort_todos(text, PEOPLE[person]["name"])
    if not found:  # in dieser Gruppe stehen nur Aufgaben - also Bescheid sagen, wenn keine erkannt wurde
        tg_send(chat_id, "🤔 Da hab ich keine Aufgabe rausgehört. Schreib's mir nochmal anders, "
                         "z. B. 'Wasser kaufen am Dienstag' oder 'Für Franz: Angebot schreiben bis Freitag 14 Uhr'.",
                reply_to=reply_to)
        return
    state = get_state()  # vorher laden: scheitert das, wird noch keine Karte angelegt
    lines = []
    for t in found:
        remind = t.get("remind")
        if remind not in (None, "abend") and not isinstance(remind, int):
            remind = 0
        due = t.get("due") or None
        try:
            due_utc = utc_iso(due_local(due)) if due else None
        except ValueError:
            due_utc = due = None  # unbrauchbares Datum: Karte ohne Termin
        owners = list(PEOPLE) if t.get("wer") == "beide" else [t["wer"] if t.get("wer") in PEOPLE else person]
        card = trello("POST", "/cards", idList=LIST_NEW, name=t["title"], pos="bottom",
                      idMembers=",".join(PEOPLE[o]["trello"] for o in owners), **({"due": due_utc} if due_utc else {}),
                      **({"desc": t["notes"]} if t.get("notes") else {}))
        if card.get("due"):
            state["cards"][card["id"]] = {"due": card["due"], "remindAt": remind_at_of(due, remind), "reminded": False}
        lines.append(f"✅ Ist drin: {t['title']}" + (f" (⏰ {fmt_due(card['due'])})" if card.get("due") else "")
                     + f"\n    → {' '.join(PEOPLE[o]['emoji'] + ' ' + PEOPLE[o]['name'] for o in owners)} · 💡 To-Do's Franny")
    try:
        save_state()
    except Exception as e:  # Karten sind angelegt; ohne Gedaechtnis erinnert der Bot dann zum Termin
        print("Gedaechtnis konnte nicht gespeichert werden:", repr(e), flush=True)
    tg_send(chat_id, "\n".join(lines), reply_to=reply_to)


def reminder_buttons(card_id, now):
    later = [{"text": "😴 1 Std", "callback_data": f"S:{card_id}:1h"}]
    if now.hour < SNOOZE_AFTERNOON:
        later.append({"text": f"🌤️ Heute {SNOOZE_AFTERNOON} Uhr", "callback_data": f"S:{card_id}:nm"})
    if now.hour < SNOOZE_EVENING:
        later.append({"text": f"🌆 Heute {SNOOZE_EVENING} Uhr", "callback_data": f"S:{card_id}:ab"})
    return [[{"text": "✅ Erledigt", "callback_data": f"D:{card_id}"}],
            later,
            [{"text": f"🌅 Morgen {SNOOZE_MORNING} Uhr", "callback_data": f"S:{card_id}:mo"}]]


def handle_callback(cb):
    msg = cb["message"]
    chat_id = str(msg["chat"]["id"])
    if chat_id != TG_CHAT:
        return
    requests.post(f"{TG}/answerCallbackQuery", json={"callback_query_id": cb["id"]}, timeout=30)
    if str(cb["from"]["id"]) not in TG_USERS:
        return
    kind, _, arg = cb["data"].partition(":")
    state = get_state()

    if kind == "D":  # Erledigt: abhaken und nach "✅ Done" verschieben
        try:
            card = trello("PUT", f"/cards/{arg}", idList=LIST_DONE, dueComplete="true", pos="top")
        except RuntimeError as e:
            print("Erledigt ging nicht:", e, flush=True)
            tg_edit(chat_id, msg["message_id"], "Die Karte find ich in Trello nicht mehr 🤷")
            return
        state["cards"].pop(arg, None)
        save_state()
        tg_edit(chat_id, msg["message_id"], f"✅ Stark, erledigt: {card['name']}\n    → ab nach ✅ Done 🎉")
    elif kind == "S":  # Spaeter nochmal erinnern: S:<kartenid>:<code>
        card_id, _, code = arg.partition(":")
        try:
            card = trello("GET", f"/cards/{card_id}", fields="name,due")
        except RuntimeError as e:
            print("Spaeter ging nicht:", e, flush=True)
            tg_edit(chat_id, msg["message_id"], "Die Karte find ich in Trello nicht mehr 🤷")
            return
        now = datetime.now(TZ)
        when = snooze_time(code, now)
        state["cards"][card_id] = {"due": card.get("due"), "remindAt": utc_iso(when), "reminded": False}
        save_state()
        tg_edit(chat_id, msg["message_id"], f"😴 {card['name']}\nAlles klar, ich melde mich {snooze_text(when, now)} nochmal.")


# --- Erinnerungen und Abend-Check ------------------------------------------------
def check_reminders():
    """Schickt alle faelligen Erinnerungen in die Gruppe und merkt sich, dass sie raus sind."""
    if not TG_CHAT:
        return
    state = get_state()
    now = datetime.now(ZoneInfo("UTC"))
    cards = {c["id"]: c for c in group_cards() if is_active(c) and c.get("due")}
    changed = False
    for card_id, c in cards.items():
        entry = state["cards"].get(card_id)
        due = parse_iso(c["due"])
        if entry is None or not entry.get("due") or parse_iso(entry["due"]) != due:
            # von Hand in Trello angelegt oder Termin dort geaendert: neu, Erinnerung zum Termin
            # (liegt der Termin schon laenger zurueck, wird nicht mehr nachtraeglich erinnert)
            entry = state["cards"][card_id] = {"due": c["due"], "remindAt": c["due"],
                                               "reminded": due < now - timedelta(minutes=30)}
            changed = True
        if entry.get("reminded") or not entry.get("remindAt") or parse_iso(entry["remindAt"]) > now:
            continue
        text = f"🔔 Hey {who(c)}, das steht an:\n👉 {c['name']}\n⏰ {fmt_due(c['due'])}"
        if c.get("desc"):
            text += f"\n📝 {c['desc'][:300]}"
        text += f"\n🔗 {c['shortUrl']}"
        res = tg_send(TG_CHAT, text, reminder_buttons(card_id, datetime.now(TZ)))
        if res.get("ok"):  # nur als erinnert merken, wenn die Nachricht wirklich raus ist
            entry["reminded"] = True
            changed = True
    for card_id in [k for k in state["cards"] if k not in cards]:  # erledigte/geloeschte Karten vergessen
        del state["cards"][card_id]
        changed = True
    if changed:
        save_state()


def morning_check():
    """Jeden Morgen ab 8 Uhr (bis 12 Uhr) einmal: fuer Sunny und fuer Franz getrennt, was ueberfaellig ist und heute ansteht,
    dazu eine Erinnerung an Karten, die noch in der Eingangsliste liegen."""
    if not TG_CHAT:
        return
    now = datetime.now(TZ)
    if not MORNING <= now.hour < 12:
        return
    state = get_state()
    today = f"{now:%Y-%m-%d}"
    if state.get("morning") == today:
        return
    everything = [c for c in group_cards() if is_active(c)]
    cards = sorted((c for c in everything if c.get("due")), key=lambda c: c["due"])
    when = lambda c: parse_iso(c["due"]).astimezone(TZ)  # noqa: E731
    ok = True
    for key, p in PEOPLE.items():
        mine = [c for c in cards if p["trello"] in c.get("idMembers", [])]
        overdue = [c for c in mine if when(c) < now and when(c).date() < now.date()]
        today_ = [c for c in mine if when(c).date() == now.date()]
        if not overdue and not today_:
            continue  # nichts los: keine Nachricht
        lines = [f"☀️ Moin {p['name']} {p['emoji']}! Das steht bei dir an:"]
        for label, items, fmt in (("⚠️ Überfällig", overdue, "%d.%m. %H:%M"), ("📌 Heute", today_, "%H:%M")):
            if items:
                lines.append(f"\n{label}")
                lines += [f"  • {c['name']} ⏰ {when(c):{fmt}}" for c in items[:MAX_LINES]]
                if len(items) > MAX_LINES:
                    lines.append(f"  … und {len(items) - MAX_LINES} weitere")
        ok = tg_send(TG_CHAT, "\n".join(lines)).get("ok") and ok
    unsorted = [c for c in everything if c["idList"] == LIST_NEW]
    if unsorted:  # neue Karten, die noch niemand aus der Eingangsliste einsortiert hat
        lines = [f"📥 Ey, in „💡 To-Do's Franny“ liegen noch {len(unsorted)} Aufgaben, die keiner einsortiert hat. "
                 "Schiebt die bitte aufs Board:"]
        lines += [f"  • {who_emoji(c)} {c['name']}" for c in unsorted[:MAX_LINES]]
        if len(unsorted) > MAX_LINES:
            lines.append(f"  … und {len(unsorted) - MAX_LINES} weitere")
        ok = tg_send(TG_CHAT, "\n".join(lines)).get("ok") and ok
    if ok:
        state["morning"] = today
        save_state()


def evening_check():
    """Jeden Abend ab 18 Uhr einmal: Was ist ueberfaellig, was steht heute noch und morgen an?"""
    if not TG_CHAT:
        return
    now = datetime.now(TZ)
    if now.hour < EVENING:
        return
    state = get_state()
    today = f"{now:%Y-%m-%d}"
    if state.get("evening") == today:
        return
    tomorrow = (now + timedelta(days=1)).date()
    cards = sorted((c for c in group_cards() if is_active(c) and c.get("due")), key=lambda c: c["due"])
    when = lambda c: parse_iso(c["due"]).astimezone(TZ)  # noqa: E731
    groups = [
        ("⚠️ Überfällig", [c for c in cards if when(c) < now]),
        ("📌 Heute noch", [c for c in cards if when(c) >= now and when(c).date() == now.date()]),
        ("🌅 Morgen", [c for c in cards if when(c).date() == tomorrow]),
    ]
    lines = ["🌙 Abend-Check, ihr Lieben! Hier der Stand:"]
    for label, items in groups:
        if items:
            lines.append(f"\n{label}")
            lines += [f"  • {who_emoji(c)} {c['name']} ⏰ {when(c):%H:%M}" if label != groups[0][0]
                      else f"  • {who_emoji(c)} {c['name']} ⏰ {when(c):%d.%m. %H:%M}" for c in items[:MAX_LINES]]
            if len(items) > MAX_LINES:
                lines.append(f"  … und {len(items) - MAX_LINES} weitere")
    if len(lines) == 1:
        lines.append("Heute und morgen ist nichts Festes dran – chillt schön! ✨")
    res = tg_send(TG_CHAT, "\n".join(lines))
    if res.get("ok"):
        state["evening"] = today
        save_state()


def main():
    missing = [k for k, v in {"TELEGRAM_TOKEN": TG_TOKEN, "GIST_TOKEN": GIST_TOKEN, "TODO_GIST_ID": GIST_ID,
                              "ANTHROPIC_API_KEY": ANTHROPIC_KEY, "GEMINI_API_KEY": GEMINI_KEY,
                              "TRELLO_KEY": TRELLO_KEY, "TRELLO_TOKEN": TRELLO_TOKEN}.items() if not v]
    if missing:
        sys.exit("Fehlt: " + ", ".join(missing))
    once = "--once" in sys.argv  # offene Nachrichten abarbeiten, Erinnerungen schicken, beenden
    # --minuten N: so lange durchgehend laufen, dann sauber beenden (GitHub Actions startet den naechsten Lauf)
    minutes = next((int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--minuten=")), 0)
    deadline = time.time() + minutes * 60 if minutes else None
    print("To-Do-Bot läuft." + (f" (für {minutes} Minuten)" if minutes else ""), flush=True)
    print("Bekannte Personen:", ", ".join(sorted(set(TG_USERS.values()))) or "keine - /id in der Gruppe schicken", flush=True)
    offset = None
    while True:
        if deadline and time.time() > deadline:
            if offset is not None:  # Verarbeitetes bei Telegram bestaetigen, damit der naechste Lauf es nicht doppelt macht
                requests.get(f"{TG}/getUpdates", params={"timeout": 0, "offset": offset}, timeout=30)
            print("Zeit um, bis zum nächsten Lauf.", flush=True)
            return
        try:
            r = requests.get(f"{TG}/getUpdates", params={"timeout": 0 if once else 50, "offset": offset}, timeout=70).json()
        except Exception as e:
            print("Telegram-Fehler:", e, flush=True)
            if once:
                sys.exit(1)
            time.sleep(5)
            continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            cb = u.get("callback_query")
            msg = u.get("message") or (cb or {}).get("message")
            if not msg:
                continue
            try:
                handle_callback(cb) if cb else handle(msg)
            except Exception as e:
                print("Fehler:", repr(e), flush=True)
                try:
                    tg_send(msg["chat"]["id"], "⚠️ Uff, das hat nicht geklappt. Probier's bitte nochmal.")
                except Exception:
                    pass
        if once and r.get("result"):
            continue  # weitere Nachrichten abholen
        try:
            check_reminders()
            morning_check()
            evening_check()
        except Exception as e:
            print("Erinnerungs-Fehler:", repr(e), flush=True)
        if once:
            return


if __name__ == "__main__":
    main()
