# sysmon
Stand: 2026-12-09, geprüft gegen Commit d42221d (plus eMMC-Verschleißprüfung, siehe CHANGELOG.md)

## Zweck
Systems-Monitoring der Digital-Signage-Systeme. Ein Dienst sammelt periodisch
Statusinformationen der Systeme (Erreichbarkeit, Applikations-Zustand, SMART,
Speicher, Sensoren u. v. m.) und schreibt sie in eine Datenbank. Zusätzlich ein
Web-Application-Backend, um diese Informationen berechtigten Nutzern anzuzeigen
(sysmon.homeinfo.de), plus Statistik-/Warnungs-Mailings.

## Stack & Einstiegspunkte
Python 3, Flask über das Homeinfo-`his`-Framework (WSGI), Peewee-ORM via
`peeweeplus` (MySQL-DB `sysmon`). Package `sysmon` + Subpackage `sysmon.checks`.
Frontend-Modul `sysmon.mjs`; JSON-Schemas unter `jsonschema/`.

Console-Scripts (`setup.py`):
- `sysmon` = `sysmon.daemon:spawn` — Monitoring-Daemon (Sammellauf).
- `sysmon-cleanup`, `sysmon-notify`, `sysmon-generate-blacklist`,
  `sysmon-send-statistic`, `sysmon-send-warning`.

Blacklist (`sysmon-generate-blacklist` → `/tmp/sysmon-blacklist.json`, Route
`/blacklist`): ein System steht darauf, wenn es in den letzten 90 Tagen
(`MAX_RETENTION`) offline, unter `MIN_DOWNLOAD` und nicht synchron war, jeweils
zu mehr als 80 %. Seit 2026-12-05 zählt dabei jeder geprüfte Tag gleich
(Anteil je System und Tag, dann Mittel über die Tage), nicht mehr jeder Check;
so hängt das Ergebnis nicht an der Check-Frequenz und nicht am Zusammenfassen
alter Tage in `checkresults`.

Cleanup (`sysmon-cleanup`, `sysmon/cleanup.py`): löscht Checks älter als
`--days` (Standard 90 = `MAX_RETENTION`). Mit `--rollup` fasst es zusätzlich
jeden System-Tag älter als `--rollup-after` (Standard 7 Tage) zu einer Zeile
zusammen, wenn alle Checks des Tages dasselbe Ergebnis hatten: gleiche
`STATUS_COLUMNS` (Ping, SSH, HTTP, App-Zustand/-Modus/-Version, SMART,
Baytrail, fsck, EFI, Root rw, Sensoren, Sync, `offline_since`,
`blackscreen_since`) und gleiches „Download/Upload fehlt oder unter Minimum“.
Behalten wird der neueste Check mit Bandbreitenwert, sonst der neueste. Tage mit
unterschiedlichen Ergebnissen bleiben vollständig. Damit bleiben alle
Auswertungen alter Tage gleich (sysmon2/smitrac schlechtester Wert des Tages,
Newsletter und Blacklist mit Anteilen je Tag, `MeanStats`); verloren gehen nur
RAM, Touch-Events, HD-Werte und Logs der übrigen Checks. Jeder Tag läuft in
einer eigenen Transaktion und wird zurückgerollt, wenn die Zahl gelöschter
Zeilen nicht passt; ein zweiter Lauf ändert nichts. `--dry-run` zählt nur.
`sysmon-cleanup.service` ruft das Script seit 2026-12-05 mit `--rollup` auf
(täglich über `sysmon-cleanup.timer`). Der Unit-File wird von `./setup.py
install` nicht zuverlässig erneuert: auf cthulhu liegt er unter
`/usr/lib/systemd/system`, auf rlyeh unter `/etc/systemd/system`.

Der Daemon iteriert über `hwdb.System` (deployt, nicht virtuell) und führt die
Checks in `sysmon/checks/` aus (parallel via Pool, Standard 24 Prozesse, in
`sysmon.conf` per `[checks] processes` einstellbar; höchstens 8 iperf3-Tests
gleichzeitig, `[checks] iperf_parallel`): `application` (Zustand/
Version), `black_screen`, `baytrail`, `efi`, `icmp`, `iperf3`, `meminfo`,
`offline`, `root_partition`, `sensors`, `smart`, `ssh`, `synchronization`,
`touchscreen`, `logs`. `smart` wertet die SMART-Ergebnisse aus dem sysinfo von
`digsigctl` aus; Systeme, deren Root-Platte eMMC ist (kein SMART), bekommen
stattdessen die Verschleißwerte des eMMC: `logs.get_smartctl_full()` legt dann
statt der smartctl-JSON ein kleines JSON `{"device": {"type": "emmc"}, "emmc":
{"life_time", "pre_eol_info"}}` ab (aus `/sys/block/mmcblkN/device/`), und
`smart.get_emmc_health()` setzt `smart_check` = failed ab `life_time` 0x0A
(90–100 % der Löschzyklen) oder `pre_eol_info` ≥ 0x02 (Reserveblöcke knapp).
Die Log-Abrufe (`logs`) eines Checks teilen sich per SSH
`ControlMaster` eine Verbindung (Socket `/tmp/sysmon-ssh-%C`, 30 s Persist).
Ein fehlgeschlagener iperf3-Lauf (3 s je Richtung) wird einmal wiederholt;
meldet iperf3 einen hängenden Server („server is busy", Timeout, 0 bit/s),
startet sysmon vorher per SSH `iperf3.service` auf dem Terminal neu.
iperf3-Fehler landen als Warnung im Journal. Voraussetzung auf dem Terminal:
`iperf3.service` und eine nftables-Regel `tcp dport 5201 accept` in Chain
`terminals` (sonst „Bad file descriptor"; dieselbe Meldung kommt auch bei
Verbindungs-Timeout auf einer gestörten Leitung).
Bandbreite wird einmal pro Tag gemessen (Nachtlauf ab 00:00), spätere Checks
kopieren den Tageswert. Ausnahme: War das System beim letzten Check offline
und ohne Wert und ist jetzt online, wird es einmal nachgemessen.

## Schnittstellen
### Konsumiert
- **`hwdb`** — `System`-Modell/Selektion als Prüfziel; `ApplicationMode`/`Connection`.
- **Systeme selbst** — Checks per ICMP (Ping), SSH, HTTP-Request an die
  Geräte-RPC (`digsigctl`), iperf3, Screenshot-Abruf.
- **Weitere Homeinfo-Libraries:** `digsigdb`, `his` (Auth), `mdb`, `previewlib`,
  `termacls` (ACLs), `notificationlib`, `emaillib` (Mailversand), `configlib`,
  `functoolsplus`, `wsgilib`.

### Bietet an
- **Eigene MySQL-DB `sysmon`** mit Modellen: `CheckResults`,
  `NewestCheckResults`, `Warningmail`, Notification-Email-Modelle
  (`UserNotificationEmail`, `ExtraUserNotificationEmail`,
  `StatisticUserNotificationEmail`). ⚠️ Das entfernte Newsletter-Feature ließ die
  DB-Tabellen `newsletter`/`newsletterlistitems` verwaist zurück (bei Bedarf droppen).
  `checkresults.smartctl_full` wird seit 2026-12-04 nicht mehr geschrieben
  (`CheckResults.NOT_STORED`, war ~94 % der Tabelle); die SMART-Rohausgabe steht nur
  in `newestcheckresults` und behält dort den letzten gelesenen Wert, wenn ein Check
  keine liefert (offline, SSH-Fehler). `hd_uptime` wird weiter pro Check gespeichert.
  Indizes `checkresults` (live und in `CheckResults.Meta.indexes`): `(system, timestamp)`
  für alle Abfragen pro System und den FK, `(timestamp)` für `sysmon-cleanup`; kein
  eigener Index auf `system`. Die Tabelle wurde am 2026-12-04 per Kopie + RENAME neu
  aufgebaut (52 GB → 0,5 GB); die IDs springen dort um 5000.
- **HTTP-Endpoints** (Auth via `his`: alle Routen `@authenticated` + `@authorized("sysmon")`, Admin-Routen zusätzlich `@root`; `@APPLICATION.route` muss oberster Decorator sein), u. a.:
  `GET /checks` (alle Check-Ergebnisse), `GET /check/<system>` (Live-Check),
  `GET /screenshot/<system>` (JPEG), `GET /serverchecks` (letzte Ergebnisse der AlertScript-Serverchecks, Proxy auf `http://135.181.45.249/api.php`, für das Servicetool-Dashboard), sowie Warningmail-/Customer-/
  Notification-Email-Endpoints. Details in `doc/apidoc.md`.
- **systemd-Units + Timer** (installiert nach `/usr/lib/systemd/system`):
  `sysmon`, `sysmon-cleanup`, `sysmon-generate-blacklist`,
  `sysmon-statistic`, `sysmon-warning` — je `.service` + `.timer`.
- **JSON-Schemas** für Check-Ergebnisse (`check-results`, `checked-systems` …).

## Deployment / Laufzeit
Python-Package (`setuptools_scm`-Versionierung). Der Sammellauf läuft
timer-gesteuert (`sysmon.timer`) als systemd-Dienst; weitere Timer für Cleanup,
Blacklist-Generierung und Mailings. ⚠️ Auf cthulhu ist `sysmon.timer` deaktiviert und
`sysmon.service` läuft wegen `Restart=always` Runde an Runde (seit den Beschleunigungen
vom 2026-11-30 ~13,5 min pro Runde, ~104 Checks pro System und Tag). Das WSGI-Backend wird unter
`sysmon.homeinfo.de` bereitgestellt. ⚠️ ANNAHME: Auslieferung per mod_wsgi/uwsgi
hinter dem HIS-Stack; genaues Webserver-Setup nicht aus dem Repo ersichtlich.

## Ersetzbarkeit
Kopplungsgrad: **mittel–hoch**. Fachlich in sich geschlossen (eigene DB, eigene
Checks), aber fest an `hwdb` (Prüfziele/Modell), die HIS-Authentifizierung und
die Geräte-Schnittstellen (digsigctl-RPC, SSH, ICMP) gebunden. Die Check-Logik
in `sysmon/checks/` ist modular erweiterbar; ein Komplettersatz müsste das
Datenmodell, die Endpoints (siehe `apidoc.md`) und die Timer-Dienste nachbilden.

## Weitere Doku
- `README.md` (Kurzbeschreibung: Monitoring-Backend).
- `doc/apidoc.md` — **API-Dokumentation** (Base-URL `sysmon.homeinfo.de`,
  Endpoints/Responses); bei API-Änderungen dort ergänzen statt hier doppeln.
- `jsonschema/` — Schemas der Check-Ergebnisse.
- Abhängige/verwandte Komponenten: `hwdb`, `digsigctl`.
- ⚠️ ANNAHME: Zentrales Repo `homeinfo-architektur` (Ordner `komponenten/`) noch
  nicht geprüft — dort ggf. übergeordnete Doku ergänzen/verlinken.
