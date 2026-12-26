# Meine To-Dos 🎀

Eigene To-Do-App (statt Trello) mit Telegram-Bot und Erinnerungen.

**Privat:** 🎀 Sunny · 🩷 Franny
**Business:** 🎓 School-Life-Balance · 🏚️ Michelle Miller · 🏡 Markus Wagner · 🌐 Stefan Falk

- **App** (`docs/`): läuft im Browser und lässt sich aufs Handy legen wie eine echte App.
  **Liste oder Kanban-Board** (🆕 New · 📋 To-Do · 🔨 In Bearbeitung · ⏳ Wait · ✅ Erledigt) – pro Kunde oder als Gesamtübersicht;
  Karten am Laptop per Maus verschieben, am Handy im Bearbeiten-Fenster den Status wählen.
  To-Dos anlegen, Datum/Uhrzeit, Erinnerung (zum Termin, 15 Min., 1 Std., 3 Std., 1 Tag vorher oder am Vorabend um 19 Uhr), Notizen, abhaken.
- **Telegram-Bot** (`bot.py`): läuft in einer **Telegram-Gruppe** (Sunny, Franz und der Bot). To-Dos per Text oder Sprachnachricht
  werden **Karten im Trello-Board „Franny's To-Do's“** (Liste „💡 To-Do's Franny“), der Absender ist automatisch **Verantwortlicher**.
  `/offen` zeigt alles Offene, `/id` zeigt die eigene Telegram-ID (für die Einrichtung).
- **Erinnerungen** kommen in die Gruppe mit den Tasten **✅ Erledigt** (Karte wird abgehakt und nach „✅ Done“ verschoben),
  **😴 1 Std**, **🌤️ Heute 15 Uhr**, **🌆 Heute 17 Uhr** und **🌅 Morgen 8 Uhr**.
  Der Bot liest dafür die Fälligkeitsdaten der Karten aus Trello und merkt sich nur, wann er schon erinnert hat.
- **Die eigene App** (`docs/`) bleibt bestehen, wird vom Bot aber nicht mehr gelesen oder beschrieben.

- **Abend-Check** jeden Tag um 18 Uhr (Europe/Vienna) aus Trello: Was ist überfällig, was steht heute noch und morgen an?
  Uhrzeit änderbar über die Variable `EVENING_HOUR`, Zeitzone über `TIMEZONE`.

Die **Aufgaben liegen in Trello**. Die geheime GitHub-Gist hält nur noch die App-Daten (`todos.json`) und das Gedächtnis des Bots (`bot.json`) – nicht in diesem (öffentlichen) Repo.

## Einrichtung (einmalig, ca. 10 Minuten)

### 1. GitHub-Token für die Daten
1. GitHub → Settings → Developer settings → **Fine-grained tokens** → *Generate new token*
2. Name: `To-Dos`, Ablauf: z. B. 1 Jahr
3. Unter **Account permissions** → **Gists** → *Read and write*. Sonst nichts.
4. Token kopieren (`github_pat_…`).

### 2. App online stellen (GitHub Pages)
1. Diesen Branch in `main` mergen.
2. Repo → Settings → **Pages** → Source: *Deploy from a branch* → Branch `main`, Ordner **`/docs`** → Save.
3. Nach 1–2 Minuten läuft die App unter `https://sunny281186.github.io/todo-bot/`.
4. App öffnen → Token eintragen → **Verbinden**. Die App legt die geheime Gist an und zeigt dir die **Gist-ID**.
5. Aufs Handy legen: iPhone → Safari → Teilen → *Zum Home-Bildschirm*; Android → Chrome → ⋮ → *App installieren*.
   Auf weiteren Geräten einfach denselben Token eintragen – die Gist wird automatisch gefunden.
   **iPhone:** Die Home-Bildschirm-App hat einen eigenen Speicher. Deshalb vorher in Safari ⚙️ →
   **📱 Für den Home-Bildschirm vorbereiten** tippen, dann erst *Zum Home-Bildschirm*. Das Symbol bringt die Verbindung dann selbst mit.
   Nach einem neuen Token das Symbol einmal löschen und so neu anlegen.

### 3. Bot & Erinnerungen
Repo → Settings → Secrets and variables → **Actions** → diese Secrets anlegen:

| Secret | Inhalt |
|---|---|
| `GIST_TOKEN` | der Token aus Schritt 1 |
| `TODO_GIST_ID` | die Gist-ID aus der App (⚙️) |
| `TELEGRAM_TOKEN`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | wie bisher |
| `TELEGRAM_CHAT_ID` | **Chat-ID der Gruppe** (negative Zahl, per `/id` in der Gruppe) |
| `TELEGRAM_USERS` | wer ist wer, z. B. `111111=sunny,222222=franz` (Telegram-IDs per `/id`) |
| `TRELLO_KEY`, `TRELLO_TOKEN` | Trello-Zugang des Bots |

In der Gruppe muss bei BotFather der **Datenschutzmodus aus** sein (`/setprivacy` → Disable), sonst sieht der Bot weder normale noch Sprachnachrichten.

Der Bot läuft durchgehend (je Lauf knapp 6 Stunden, danach übernimmt der nächste Lauf). Er antwortet in Telegram sofort
und verschickt Erinnerungen auf ca. 1 Minute genau. Für öffentliche Repos kostet das bei GitHub nichts.
Hinweis: GitHub pausiert geplante Workflows, wenn im Repo 60 Tage lang nichts passiert – dann unter *Actions* wieder aktivieren.

### 4. Jolie (eigener Chat nur mit Sunny)
`jolie_bot.py` ist ein zweiter, eigener Bot (Workflow *Jolie*). Er liest das Trello-Board, schlägt Änderungen mit Ja/Nein-Tasten vor
und schickt Briefings um 8 und 16 Uhr. Zusätzliche Secrets: `JOLIE_TELEGRAM_TOKEN` (Token des Jolie-Bots) und
`CLAUDE_CODE_OAUTH_TOKEN` (am Mac mit `claude setup-token` erzeugt, gilt ein Jahr, nutzt das Claude-Abo).

Erinnerungen zu einer Uhrzeit kommen nur in Jolies Chat. Mit dem Zusatz „auch ins Dashboard“ entsteht zusätzlich eine Karte mit
„⏰ Jolie-Erinnerung“ in der Beschreibung. Um diese Karten kümmert sich der To-Do-Bot in der Gruppe nicht.

## Warum Telegram und nicht WhatsApp?
WhatsApp erlaubt automatische Nachrichten nur über die *WhatsApp Business Cloud API* von Meta
(Business-Konto, eigene Telefonnummer, genehmigte Nachrichtenvorlagen, ggf. Kosten pro Nachricht).
Telegram ist kostenlos, der Bot existiert schon, und die Nachrichten kommen als ganz normale Push-Benachrichtigung aufs Handy –
inklusive Tasten zum Abhaken.
