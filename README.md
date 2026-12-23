# <img src="custom_components/vtherm_ally/brand/icon.png" width="48" alt=""> Danfoss Ally for Versatile Thermostat

Eigenständige Community-Erweiterung für [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat). Kein offizieller Bestandteil des Projekts.

Danfoss Ally integration for Versatile Thermostat with automatic room temperature synchronization and device configuration

**0.1.13 · experimental** — Home Assistant custom component for Zigbee2MQTT and Danfoss Ally 014G2461. Independent of VT Quirks. Simulated tests only. No live hardware or Home Assistant validation yet.

## Installation und erster Test

1. Backup erstellen. Vorausgesetzt werden Home Assistant ab 2026.9 mit Celsius, MQTT, Zigbee2MQTT und Versatile Thermostat mit der Feature-Manager-API von vtherm_api ab 0.13.1 (VT ab 10.6.5.beta2 empfohlen). Verwende VT vom Typ over_climate ohne direkte Ventilsteuerung.
2. In HACS unter „Benutzerdefinierte Repositories“ https://github.com/Gitarist2018/vtherm-ally als **Integration** eintragen. Hauptzweig main herunterladen, Home Assistant neu starten.
3. Zuerst nur einen Raum testen. Den bisherigen Temperatur-Blueprint für diesen Raum vollständig abschalten. Einen vorhandenen Ally-Quirk und die VT-Synchronisierung der internen Gerätetemperatur deaktivieren. Nur ein Dienst darf den externen Temperatureingang beschreiben.
4. Unter **Einstellungen → Geräte & Dienste → Integration hinzufügen → Danfoss Ally für Versatile Thermostat** einmal den VT des Raums auswählen. VT bleibt für die Wunschtemperatur zuständig. Für die Regelung durch die Ally in VT Selbstregulierung, Temperaturausgleich und interne Gerätesynchronisierung ausschalten.
5. Die voreingestellte Nachtadaption benötigt warmes Heizwasser. Bei Nachtabsenkung **Zu einer bestimmten Uhrzeit über Home Assistant** wählen oder **Nur bei manuellem Start** für einen späteren Sofortstart. Bei der Wunschzeit folgt ein zusätzlicher Schritt. Unter **Raum prüfen und speichern** Heizkörper und Regelung kontrollieren. Die voreingestellte Automatik braucht keine weiteren Eingaben. **Heizbetrieb anpassen (optional)** öffnet die Details. Das Speichern kann VT für den Raum neu laden. Bereits eingerichtete Räume behalten ihre Werte.
6. In Zigbee2MQTT den externen Temperaturwert und Radiator covered an jedem Ventil prüfen. Bei fehlenden Werten im HA-Protokoll nach vtherm_ally suchen. Ein nicht erkanntes Gerät kann übersprungen werden, auch wenn ein anderes Ventil im Raum funktioniert.

## Temperaturübertragung ab 0.1.2

Jedes Ventil erhält beim Start den ersten gültigen Messwert. Danach löst eine Abweichung von mindestens 0,1 °C zum zuletzt gesendeten Wert eine Übertragung aus, frühestens nach fünf Minuten. Nach Ablauf der Wartezeit wird der aktuelle Wert erneut geprüft. Bei gleichbleibender Temperatur erfolgt nach 25 Minuten eine Auffrischung. Ein gemeldeter Rückfall auf -8000 erlaubt eine erneute Übertragung nach der fünfminütigen Sperrzeit. Ein Moduswechsel oder Neustart beginnt einen neuen Zyklus. Messwertschutz und Geräteverfügbarkeit haben Vorrang.

## Verhalten

VT gibt weiterhin die Solltemperatur vor. Die Integration schreibt weder den Sollwert noch die Ventilstellung und ändert die Einstellungen in VT selbst nicht.

| Selbstregulierung in VT | Verhalten bei auto |
| --- | --- |
| Keine | Die Ally erhalten die VT-Raumtemperatur in Hundertstelgrad, etwa 2100 für 21 °C. Bei aktivierter Profilpflege wird das gewählte Ally-Profil angewendet. Für diesen Betrieb auch den VT-Gerätetemperaturausgleich deaktivieren. |
| Leicht, Mittel, Stark oder anderer aktiver Modus | Die Integration setzt den externen Messwert auf -8000, schaltet Radiator covered und Load balancing aus und setzt den Sollwertoffset auf 0. Adaptionslauf, Regelfaktor und Heizsystem bleiben unverändert. |

Die erkennbare Umschaltung beruht auf dem VT-Attribut is_regulated. Die festen Optionen ally und vt erlauben nur die jeweils passende Betriebsart. Bei einer Abweichung pausiert die Integration. Die VT-Rückstellung ist ein festes Profil, keine Sicherung früherer Gerätewerte. Sie gilt auch bei abgeschalteter Ally-Profilpflege. Für die automatische Rückkehr zum Raumsensormodus muss die Profilpflege aktiv sein.

Das voreingestellte Ally-Profil aktiviert Radiator covered und automatische Ventilanpassung, wählt die automatische Lastverteilung und verwendet Regelfaktor 1, Offset 0 und auto_system. Es handelt sich um anpassbare Startwerte.

### Lastverteilung im Raum

Bei neuen Räumen ist **Automatisch (empfohlen)** vorausgewählt. Bestehende Einstellungen bleiben erhalten, einschließlich **Aus** und **Externer Dienst**. Der bisherige Modus „Automatisch mit dieser Integration“ heißt jetzt „Automatisch (empfohlen)“.

Bei aktiver Profilpflege und ausgeschalteter VT-Selbstregulierung prüft die Integration alle fünf Minuten die diesem VT zugeordneten Ally. Ab zwei erreichbaren Empfängern mit gültigen Lastdaten startet die Verteilung. Ein einzelner Ally bleibt im Einzelbetrieb. Fällt einer von zwei Ally aus, wird beim verbleibenden Gerät die Verteilung abgeschaltet. Sobald beide wieder erreichbar sind, erhalten sie bei der nächsten Prüfung einen neuen Mittelwert. Die Erkennung hängt von den Verfügbarkeitsmeldungen in Home Assistant ab. Bei aktivierter VT-Selbstregulierung wird die Lastverteilung abgeschaltet. **Externer Dienst** nur wählen, wenn eine andere Anwendung den Mittelwert übermittelt.

Alle 15 Minuten erhalten die Ally den gerundeten Mittelwert von `sensor.*_load_estimate` über `number.*_load_room_mean`. Die Integration steuert `switch.*_load_balancing_enable`. Alle drei MQTT-Entitäten aktivieren und Namensendungen beibehalten. Die Last ist weder Watt noch Ventilöffnung. Werte unter −500 oder älter als 90 Minuten entfallen. Bei zwei erreichbaren Empfängern kann ein gültiger Messwert genügen. Ohne gültigen Wert oder bei weniger als zwei erreichbaren Empfängern wird die automatische Verteilung bei der nächsten Profilprüfung abgeschaltet. Die Prüfung läuft alle fünf Minuten. Das Alter beruht auf dem letzten Bericht in Home Assistant. Wiederholte MQTT-Daten können älter sein. Nach 90 Minuten ohne Mittelwert kehrt der Ally selbst zur Einzelregelung zurück. Zum Abschalten bei aktiver Profilpflege **Aus** wählen und die nächste Prüfung abwarten.

[Danfoss, Abschnitt 2.2](https://assets.danfoss.com/documents/latest/602270/AU417130778872en-000201.pdf#page=23)

Bei unbekanntem Regelmodus, direkter Ventilsteuerung oder aktiver VT-Temperatursynchronisierung werden keine Werte geschrieben. Im Ally-Modus pausieren die Schreibvorgänge bei fehlendem VT-Messzeitpunkt, mehr als 30 Minuten alten Messwerten oder Temperaturen außerhalb 0 bis 35 °C. VT meldet den Zeitpunkt der letzten Aktualisierung, nicht zwingend eine neue physische Messung. Der Ally fällt erst nach seinem eigenen Zeitlimit auf seinen Sensor zurück.

Das Gerät muss in HA als MQTT-Gerät mit Modellkennung 014G2461 und einer aktiven number-Entität mit Endung external_measured_room_sensor und Grenzen -8000 bis 3500 erscheinen. Die Pflege nutzt die üblichen englischen Zigbee2MQTT-Entitätsendungen und die in HA gemeldeten Zustände. Fehlende, mehrdeutige oder nicht verfügbare Ziele werden übersprungen. Eine erfolgreiche Dienstanforderung garantiert keine Funkzustellung.

## Rückbau

Den Raumeintrag in Danfoss Ally für Versatile Thermostat entfernen. Änderungen am Gerät bleiben erhalten. Für die alte Automation anschließend den VT-Modus und das gewünschte Ally-Profil prüfen und den Blueprint wieder einschalten. Bei klassischer VT-Regelung zuerst im Modus auto mit aktiver VT-Selbstregulierung die Rückstellung prüfen.

## English quick start

Each valve gets the first valid reading on startup, changes of at least 0.1 °C at least five minutes apart, and a refresh after 25 minutes. Profile checks run independently every five minutes.

Add this repository to HACS as an integration, install main and restart HA. Disable competing temperature writers including VT device sync, the previous blueprint and any Ally quirk. Add Danfoss Ally for Versatile Thermostat once per over_climate room. Choose overnight, scheduled or manual calibration. The default flow goes directly to a review of the detected valves and control mode. Expand **Customize heating (optional)** only if you wish to adjust the defaults. Use auto to follow VT self-regulation. With self-regulation off, temperatures are sent in centidegrees and optional settings are maintained. With self-regulation on, the external input is disabled (-8000), covered mode and load balancing are switched off and the offset is reset to zero, regardless of profile maintenance. Fixed modes pause on mismatch. Removal leaves the last device settings in place.

## Development

Run `python3.13 -m unittest discover -s tests -v` from the repository root. Tests use simulated entities. See [Zigbee2MQTT](https://www.zigbee2mqtt.io/devices/014G2461.html) and [VTherm API](https://github.com/jmcollin78/vtherm_api).

## Zeitgesteuerte Ventiladaption ab 0.1.3

### Einmalig starten – ohne Zeitplan

Im bereits eingerichteten Raum unter **Konfigurieren → Jetzt einlernen (mit VT-Pause)** die gewünschten Ally auswählen und bestätigen. Der Sofortstart benötigt die VT-Raumsperre, auch wenn sie im Zeitplan nicht ausgewählt wurde. **Während der Pause sind auch Fenster- und Frostschutzbefehle von VT für den ganzen Raum blockiert.** Nur beaufsichtigt verwenden und die Hinweise zur Freigabe unten beachten.

Pro Raum bleibt ein Konfigurationseintrag. Ab Version 0.1.12 entfallen die separaten Starttasten je Heizkörper. Beim Laden werden die alten Starttasten dieser Integration aus der Home-Assistant-Registrierung entfernt. Die MQTT-Thermostate bleiben bestehen.

Bei Sofortstart und Zeitplan gilt dieselbe Prüfung. Steht der letzte Befehl noch auf `initiate_adaptation` und der Teststatus auf `none` oder `lost`, sendet die Integration zunächst `cancel_adaptation`. Sie wartet bis zu fünf Sekunden auf die Rückmeldung `cancel_adaptation` oder `idle` in Home Assistant und prüft erneut den Status. Bleibt die Rückmeldung aus, entfällt der Start. Bei `idle` startet der Test direkt. Laufende und erfolgreich eingemessene Ventile bleiben unangetastet.

Der Sofortstart ändert weder Zeitplan noch Versuchszähler. Nur `none` und `lost` werden gestartet. `found` wird übersprungen. Bei einem bereits gemeldeten Lauf im Raum ist kein weiterer Start möglich. Nach dem Test erscheint eine Home-Assistant-Benachrichtigung mit dem Ergebnis je ausgewähltem Test. Ein direkt in Zigbee2MQTT gestarteter Test erhält keine nachträgliche VT-Sperre. Vor einem Update laufende Tests abschließen lassen.

### Einzelne Heizkörper und geschützter Start

Im Einlernzeitplan unter **Heizkörper zum Einlernen** die physischen MQTT-Thermostate auswählen. Leer bedeutet alle passenden Ally des Raums. Der Zeitplan bleibt gemeinsam. Bei manuellem Start direkt am Gerät oder in Zigbee2MQTT pausiert nur diese Integration für den betroffenen Ally, sobald der aktivierte Statussensor `in_progress` oder `lost_in_progress` meldet. Bei unbekanntem Status wartet sie auf einen eindeutigen Wert. Nach dem Ende wird die Temperatur bei gültiger Messung erneut gesendet.

**Geschützter Start mit VT-Pause im ganzen Raum** ist optional und standardmäßig aus. Diese Option betrifft den Zeitplan. Der Sofortstart erfordert immer eine kompatible VT-Inhibition-API. Die Integration wartet auf die Bestätigung der VT-Befehlssperre, bevor sie den Start sendet. Ohne Bestätigung entfällt der Start. Die Ventile erhalten keinen zusätzlichen Ausschaltbefehl. Während der Pause entfallen auch die Raumtemperatur, Lastverteilung und Profilpflege der Integration im ganzen Raum. Der Ally kann nach 35 Minuten auf seinen internen Fühler zurückfallen. Der zweite Heizkörper kann mit seinem letzten Sollwert weiterheizen.

**Während der Pause erreichen auch Fenster- und Frostschutzbefehle von VT die Heizkörper nicht.** Nur beaufsichtigt einsetzen. Keine anderen Inhibition-Plugins für denselben VT verwenden. Die Sperre kann direkte MQTT-, Geräte- oder Zigbee2MQTT-Befehle und bereits laufende Übertragungen nicht verhindern. Andere Schreiber zuerst deaktivieren.

Nach der Freigabe übernimmt VT die aktuell angeforderte Einstellung. Ein manuell deaktivierter Zeitplan bleibt aus. Ein fest eingestelltes Eco-Profil bleibt aktiv, bis es geändert wird.

Der Status wird minütlich geprüft. Bei ausbleibender Startmeldung wartet die Integration zwei Minuten. Nach Abschluss aller gestarteten Tests, spätestens nach 3 h 5 min oder beim Entladen der Integration, versucht sie die eigene Raumsperre freizugeben. Die Einzelpause gilt während eines gemeldeten Laufs weiter. Bei HA-Ausfall ist die Freigabe erst nach Wiederanlauf möglich. Nach einem Neustart wird der gespeicherte VT-Zeitstempel geprüft. Wenn sich die Sperre geändert hat, bleibt sie unangetastet. Bei Problemen VT-Status und Protokoll prüfen.

**Im normalen Heizbetrieb ausgeschaltet lassen.** Die Zeitplanung ist vor allem für die Ersteinrichtung bei Nachtabsenkung gedacht. Nach erfolgreichem Einlernen aller Ventile kann sie wieder ausgeschaltet werden. Die herstellereigene Nachtadaption ist eine separate Funktion.

Unter **Einstellungen → Geräte & Dienste → Danfoss Ally für Versatile Thermostat → Konfigurieren → Einlernen planen oder ausschalten** die Option **Zu einer bestimmten Uhrzeit über Home Assistant** auswählen. Erst danach erscheinen Uhrzeit und Wiederholungen. Für die Regelung gibt es den separaten Menüpunkt **Heizbetrieb und Raumtemperatur**. Die Zeitsteuerung gilt je Raum. Sie ist standardmäßig aus. Der lokale Zeitplan arbeitet unabhängig von der Profilpflege und der Auswahl des Temperaturreglers. Bei erkannten, verfügbaren Ventilen schaltet er die Danfoss-Nachtadaption aus.

- Wähle eine Uhrzeit mit warmem Heizwasser und drei Stunden ohne Änderungen der Solltemperatur. Voreinstellung 09:00 Uhr Ortszeit, Sekunden werden ignoriert. Während des Tests kann der Heizkörper vorübergehend warm werden. Die Integration verändert dafür keine VT-Zeitpläne.
- Pro Ventil wird nur bei `none` oder `lost` gestartet. `found` bedeutet Erfolg. Laufende Tests werden weder neu gestartet noch abgebrochen. Bei ausgeschaltetem Home Assistant gibt es keinen nachträglichen Start außerhalb der gewählten Minute.
- Die MQTT-Entitäten mit den Endungen `adaptation_run_status` (sensor), `adaptation_run_control` (select) und `adaptation_run_settings` (switch) müssen aktiviert sein. Fehlende Werte werden übersprungen. Bei fehlender Geräteerkennung die Entitäten manuell prüfen.
- Ohne bestätigten Erfolg nach 3 Stunden und 5 Minuten erscheint optional eine dauerhafte HA-Meldung. Bei weiterhin fehlender Kennlinie wird am nächsten Tag erneut versucht. Standard sind maximal drei Starts je Ventil einschließlich des ersten. Fehlende Entitäten zählen nicht als Start. Ein bestätigter Erfolg beendet die Serie.
- Zum Zurücksetzen die Zeitsteuerung ausschalten und bei verfügbaren Geräten mindestens eine Minute warten. Die vorherige Einstellung der Nachtadaption wird wiederhergestellt. Anschließend gilt die normale Profilpflege. Vor dem Entfernen der Integration die Wiederherstellung prüfen.

**English:** Optional scheduling overrides overnight adaptation independently of profile management. Defaults to 09:00 local time, up to three daily attempts per valve, with persistent HA notifications on failure. Only missing or lost valve characteristics trigger a run. Keep heating water available and setpoints stable for three hours. Disable scheduling and allow one minute for restoration before removing the integration.

## Icon credits

The original Versatile Thermostat icons are used unchanged. © 2022 Jean-Marc Collin. Logo inspired by @Krzysztonek ([PR #1825](https://github.com/jmcollin78/versatile_thermostat/pull/1825)). [MIT license and attribution](custom_components/vtherm_ally/brand/LICENSE.txt). This independent community extension is not an official release of Versatile Thermostat.

### Room load balancing

New rooms default to **Automatic (recommended)**. Existing settings are preserved. With VT self-regulation off and profile maintenance on, sharing starts with at least two reachable valves in the same VT room. With a single valve, sharing stays off. Availability is based on Home Assistant reports and checked every five minutes. Choose **External service** only for a separate load writer. Enable MQTT load_estimate, load_room_mean and load_balancing_enable entities. Every 15 minutes the integration sends the rounded room mean, excluding values below −500 or reported to HA over 90 minutes ago. Cached MQTT reports can mask older readings. One valid estimate suffices with two reachable recipients. Without valid estimates or two recipients, the next five-minute check turns sharing off. Select Off before disabling profile maintenance.

### Per-valve commissioning

Select physical MQTT valves in the schedule or leave empty for all. The add-on skips writes to a running valve, including manually started runs, when the adaptation status sensor is enabled. Optional protected scheduled starts require confirmed VT inhibition and pause all room writes from VT and this add-on. VT window and frost commands are blocked too. Use supervised, without other inhibition plugins. Other MQTT or Zigbee writers and queued commands are outside this gate. External readings may expire after 35 minutes. Status is checked every minute. Release is attempted after all tests finish, after two minutes without start confirmation, after 185 minutes at the latest, or on unload. HA must be running. After restart the stored transition timestamp must match.


### Start immediately

In an existing room choose **Configure → Calibrate now (pause VT)** and select valves. Separate device buttons have been retired. Scheduled and immediate starts clear a latched start command only for idle tests (none or lost) and require a control state update within five seconds before retrying. Immediate starts require confirmed whole-room VT inhibition, even with scheduling disabled. Supervise the test because VT window and frost commands are blocked as described above. No change to schedule or retry counters. Already calibrated valves are skipped. A running test in the room prevents another start. Results appear in HA notifications. Wait for any ongoing test to finish before upgrading.
