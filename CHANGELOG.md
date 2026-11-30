# Changelog

- 2026-11-30 — Tobias Erlacher: `create_check_bw_once_a_day(..., fresh_bandwidth=True)` misst die Bandbreite immer frisch (für den manuellen Systemcheck `/usr/local/bin/check` auf archtypo); Offline/LTE weiterhin ohne Test, Daemon unverändert
- 2026-11-30 — Tobias Erlacher: Höchstens 8 iperf3-Tests gleichzeitig über alle Worker (`[checks] iperf_parallel`, Semaphore per Pool-Initializer), damit die Tests nicht cthulhus Uplink statt der Terminals messen
- 2026-11-30 — Tobias Erlacher: LTE-Systeme bekommen wirklich keinen Bandbreitentest mehr: `islte` wurde in `check_system`/`check_system_bw_once_a_day` erst nach dem Aufruf gesetzt (LTE-Zweig lief nie), und der tägliche iperf3-Block prüfte LTE gar nicht
- 2026-11-30 — Tobias Erlacher: Offline-Systeme (weder Ping noch HTTP) überspringen SSH-Logs, SSH-Login, application-Abfrage und iperf3 statt jeden Timeout abzuwarten (~80 s → ~10 s pro Offline-System); gespeicherte Werte wie bisher bei Timeouts
- 2026-11-30 — Tobias Erlacher: Checks schneller: 24 statt 6 Worker-Prozesse (`[checks] processes` in sysmon.conf), die vier SSH-Log-Abrufe teilen sich per `ControlMaster` eine Verbindung (gemessen 3,2 s → 0,9 s), DDBOS-`application()` nur noch einmal statt dreimal pro Check
- 2026-11-30 — Tobias Erlacher: `create_check_bw_once_a_day` speicherte Up- und Download vertauscht (ohne `-R` misst iperf3 den Download des Terminals); Blacklist/„low bandwidth“ bewertete dadurch den Upload gegen `MIN_DOWNLOAD`
- 2026-11-30 — Tobias Erlacher: iperf3-Bandbreitentest läuft nur noch 3 s statt 10 s pro Richtung (`-t 3`): ~70 GB → ~21 GB VPN-Traffic pro Nacht auf cthulhu; `-n` (Byte-Grenze) verworfen, weil es mit `-R` in iperf3 3.9 hängt
- 2026-11-29 — Tobias Erlacher: `sysmon-generate-blacklist` zählt offline/low-bandwidth/out-of-sync per `GROUP BY` in der DB statt alle CheckResults (inkl. `smartctl_full`/Logs, 90 Tage) zu laden: ~17 GB → 154 MB RAM, ~12 min → ~20 s; hatte cthulhu am 2026-11-29 00:38–01:48 eingefroren
- 2026-11-24 — Tobias Erlacher: `/checks` und Offline-Historie laden `smartctl_full` (37 von 38 MB) nicht mehr: `CheckResults.select(cascade=True, skip=...)`; nginx-vhost sysmon komprimiert JSON (`gzip_types`, nur auf cthulhu)
- 2026-11-23 — Tobias Erlacher: Auth-Bypass behoben: `@APPLICATION.route` stand bei /patch_warningmail, /test_warningmail, /warningmail, /customer_add, /send_statistic_test_mail unter den Auth-Decorators (Flask registrierte die ungeschützte Funktion); `@authenticated` bei den *-user-notification-emails-Routen ergänzt
- 2026-08-04 — Tobias Erlacher: Zeilenenden auf LF normalisiert (setup.py/Makefile) + .gitattributes; behebt `env: python3\r` bei `make install`
- 2026-08-04 — Tobias Erlacher: Newsletter-Feature aus sysmon entfernt (ORM Newsletter/Newsletterlistitems, WSGI-Routen /newsletter*, Console-Script sysmon-send-mailing, systemd sysmon-mailing.service/.timer)
- 2026-07-29 — Tobias Erlacher: CHANGELOG eingeführt (Claude-Onboarding)
