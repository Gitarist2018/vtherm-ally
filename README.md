# <img src="custom_components/vtherm_ally/brand/icon.png" width="48" alt=""> Danfoss Ally for Versatile Thermostat

Eigenständige Community-Erweiterung für [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat). Kein offizieller Bestandteil des Projekts.

Danfoss Ally integration for Versatile Thermostat with automatic room temperature synchronization and device configuration

**0.1.7 · experimental** — Home Assistant custom component for Zigbee2MQTT and Danfoss Ally 014G2461. Independent of VT Quirks. Simulated tests only. No live hardware or Home Assistant validation yet.

## Installation und erster Test

1. Backup erstellen. Vorausgesetzt werden Home Assistant ab 2026.9 mit Celsius, MQTT, Zigbee2MQTT und Versatile Thermostat mit der Feature-Manager-API von vtherm_api ab 0.13.1 (VT ab 10.6.5.beta2 empfohlen). Verwende VT vom Typ over_climate ohne direkte Ventilsteuerung.
2. In HACS unter „Benutzerdefinierte Repositories“ https://github.com/Gitarist2018/vtherm-ally als **Integration** eintragen. Hauptzweig main herunterladen, Home Assistant neu starten.
3. Zuerst nur einen Raum testen. Den bisherigen Temperatur-Blueprint für diesen Raum vollständig abschalten. Einen vorhandenen Ally-Quirk und die VT-Synchronisierung der internen Gerätetemperatur deaktivieren. Nur ein Dienst darf den externen Temperatureingang beschreiben.
4. Unter Einstellungen → Geräte & Dienste → Integration hinzufügen **Danfoss Ally für Versatile Thermostat** wählen. Den Raumthermostat auswählen. Der Eintrag gilt für alle erkannten Ally dieses VT. Das erstmalige Einrichten kann den Raumthermostat neu laden.
5. Regelmodus **auto** und Profilpflege eingeschaltet lassen. Unter „Konfigurieren“ können die Werte später pro Raum angepasst werden. Die Profilprüfung startet beim Laden und läuft danach alle fünf Minuten. Bei nachträglichen Optionsänderungen die nächste Prüfung abwarten.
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

Das voreingestellte Ally-Profil aktiviert Radiator covered und automatische Ventilanpassung, deaktiviert Lastverteilung und verwendet Regelfaktor 1, Offset 0 und auto_system. Es handelt sich um anpassbare Startwerte. Lastverteilung benötigt einen separaten Koordinator. Die Integration berechnet keine gemeinsame Heizlast.

Bei unbekanntem Regelmodus, direkter Ventilsteuerung oder aktiver VT-Temperatursynchronisierung werden keine Werte geschrieben. Im Ally-Modus pausieren die Schreibvorgänge bei fehlendem VT-Messzeitpunkt, mehr als 30 Minuten alten Messwerten oder Temperaturen außerhalb 0 bis 35 °C. VT meldet den Zeitpunkt der letzten Aktualisierung, nicht zwingend eine neue physische Messung. Der Ally fällt erst nach seinem eigenen Zeitlimit auf seinen Sensor zurück.

Das Gerät muss in HA als MQTT-Gerät mit Modellkennung 014G2461 und einer aktiven number-Entität mit Endung external_measured_room_sensor und Grenzen -8000 bis 3500 erscheinen. Die Pflege nutzt die üblichen englischen Zigbee2MQTT-Entitätsendungen und die in HA gemeldeten Zustände. Fehlende, mehrdeutige oder nicht verfügbare Ziele werden übersprungen. Eine erfolgreiche Dienstanforderung garantiert keine Funkzustellung.

## Rückbau

Den Raumeintrag in Danfoss Ally für Versatile Thermostat entfernen. Änderungen am Gerät bleiben erhalten. Für die alte Automation anschließend den VT-Modus und das gewünschte Ally-Profil prüfen und den Blueprint wieder einschalten. Bei klassischer VT-Regelung zuerst im Modus auto mit aktiver VT-Selbstregulierung die Rückstellung prüfen.

## English quick start

Each valve gets the first valid reading on startup, changes of at least 0.1 °C at least five minutes apart, and a refresh after 25 minutes. Profile checks run independently every five minutes.

Add this repository to HACS as an integration, install main and restart HA. Disable competing temperature writers including VT device sync, the previous blueprint and any Ally quirk. Add Danfoss Ally for Versatile Thermostat once per over_climate room. Use auto to follow VT self-regulation. With self-regulation off, temperatures are sent in centidegrees and optional settings are maintained. With self-regulation on, the external input is disabled (-8000), covered mode and load balancing are switched off and the offset is reset to zero, regardless of profile maintenance. Fixed modes pause on mismatch. Removal leaves the last device settings in place.

## Development

Run `python3.13 -m unittest discover -s tests -v` from the repository root. Tests use simulated entities. See [Zigbee2MQTT](https://www.zigbee2mqtt.io/devices/014G2461.html) and [VTherm API](https://github.com/jmcollin78/vtherm_api).

## Zeitgesteuerte Ventiladaption ab 0.1.3

**Im normalen Heizbetrieb ausgeschaltet lassen.** Die Zeitplanung ist vor allem für die Ersteinrichtung bei Nachtabsenkung gedacht. Nach erfolgreichem Einlernen aller Ventile kann sie wieder ausgeschaltet werden. Die herstellereigene Nachtadaption ist eine separate Funktion.

Unter **Einstellungen → Geräte & Dienste → Danfoss Ally für Versatile Thermostat → Konfigurieren → Ventile einlernen (Ersteinrichtung)** die Option **Einlernen zur Wunschzeit planen** einschalten. Erst danach erscheinen Uhrzeit und Wiederholungen. Für die Regelung gibt es den separaten Menüpunkt **Heizbetrieb und Raumtemperatur**. Die Zeitsteuerung gilt je Raum. Sie ist standardmäßig aus. Der lokale Zeitplan arbeitet unabhängig von der Profilpflege und der Auswahl des Temperaturreglers. Bei erkannten, verfügbaren Ventilen schaltet er die Danfoss-Nachtadaption aus.

- Wähle eine Uhrzeit mit warmem Heizwasser und drei Stunden ohne Änderungen der Solltemperatur. Voreinstellung 09:00 Uhr Ortszeit, Sekunden werden ignoriert. Während des Tests kann der Heizkörper vorübergehend warm werden. Die Integration verändert dafür keine VT-Zeitpläne.
- Pro Ventil wird nur bei `none` oder `lost` gestartet. `found` bedeutet Erfolg. Laufende Tests werden weder neu gestartet noch abgebrochen. Bei ausgeschaltetem Home Assistant gibt es keinen nachträglichen Start außerhalb der gewählten Minute.
- Die MQTT-Entitäten mit den Endungen `adaptation_run_status` (sensor), `adaptation_run_control` (select) und `adaptation_run_settings` (switch) müssen aktiviert sein. Fehlende Werte werden übersprungen. Bei fehlender Geräteerkennung die Entitäten manuell prüfen.
- Ohne bestätigten Erfolg nach 3 Stunden und 5 Minuten erscheint optional eine dauerhafte HA-Meldung. Bei weiterhin fehlender Kennlinie wird am nächsten Tag erneut versucht. Standard sind maximal drei Starts je Ventil einschließlich des ersten. Fehlende Entitäten zählen nicht als Start. Ein bestätigter Erfolg beendet die Serie.
- Zum Zurücksetzen die Zeitsteuerung ausschalten und bei verfügbaren Geräten mindestens eine Minute warten. Die vorherige Einstellung der Nachtadaption wird wiederhergestellt. Anschließend gilt die normale Profilpflege. Vor dem Entfernen der Integration die Wiederherstellung prüfen.

**English:** Optional scheduling overrides overnight adaptation independently of profile management. Defaults to 09:00 local time, up to three daily attempts per valve, with persistent HA notifications on failure. Only missing or lost valve characteristics trigger a run. Keep heating water available and setpoints stable for three hours. Disable scheduling and allow one minute for restoration before removing the integration.

## Icon credits

The original Versatile Thermostat icons are used unchanged. © 2022 Jean-Marc Collin. Logo inspired by @Krzysztonek ([PR #1825](https://github.com/jmcollin78/versatile_thermostat/pull/1825)). [MIT license and attribution](custom_components/vtherm_ally/brand/LICENSE.txt). This independent community extension is not an official release of Versatile Thermostat.
