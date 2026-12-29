# Offerten

Workbench offeriert und verrechnet **Leistungen**: Arbeitspakete wie
«Kontaktformular», bepreist mit Stunden und einem Stundensatz und mit
Kosten, nicht blosse Stunden. Eine Offerte gehört zu einem Projekt und
besteht aus einigen seiner Leistungen. Offerten und Rechnungen brauchen
Zugriff aufs Controlling.

## Eine Offerte erstellen

Auf dem Projekt öffnet «Neu» → «Offerte» (oder «+ Offerte» bei «Noch
nicht offeriert») das Offertenformular. Der Titel ist zuerst derjenige
des Projekts. Unter den Angaben zur Offerte fügst du die Leistungen
hinzu:

- **Neue Leistung** fügt eine leere Zeile hinzu.
- **Bestehende Leistung** fügt eine Leistung des Projekts hinzu, die noch
  in keiner Offerte ist.
- **Zwischentitel** fügt einen Titel zwischen den Leistungen hinzu, mit
  Titel und Beschreibung und ohne Beträge.

Ziehe die Zeilen, um sie zu sortieren. Das Kreuz entfernt eine Leistung
aus der Offerte, sie kommt zurück zu «Noch nicht offeriert» und wird
nicht gelöscht.

Auf dem Projekt ziehst du Leistungen zwischen Offerten in Vorbereitung,
Leistungsgruppen und «Noch nicht offeriert» hin und her; das Menü neben
«+ Offerte» verschiebt alle noch nicht offerierten Leistungen in eine
Offerte. Leistungen von verschickten Offerten bleiben, wo sie sind.

Jede Leistung hat einen Titel, eine Beschreibung, Aufwandtyp und
Stundensatz (der Leistungstyp füllt beides aus), Stunden, Kosten und ob
sie optional ist. Fremdkosten, «Leistungserfassung erlauben» und die
externe Referenz stellst du im eigenen Formular der Leistung auf dem
Projekt ein.

## Preise

- Eine Leistung kostet ihre Stunden mal ihren Stundensatz plus ihre
  Kosten.
- Eine Leistung hat **einen** Aufwandtyp und Stundensatz, der auch für
  die darauf erfassten Stunden gilt. Offeriere Arbeit zu verschiedenen
  Ansätzen als verschiedene Leistungen.
- **Fremdkosten** sind der Teil der Kosten, der an andere bezahlt wird
  (inklusive MwSt), nicht zusätzlich.
- **Optionale** Leistungen zählen nicht zum Total; das PDF führt sie mit
  einem eigenen Total auf.
- Das Total ist die Summe der Leistungen minus Rabatt, plus MwSt,
  gerundet auf fünf Rappen.
- Der **Rabatt** ist ein Betrag. Er kann als Prozentsatz der Leistungen
  ohne Fremdkosten eingegeben werden (der nicht optionalen Leistungen, was
  wir anderen bezahlen, zählt nicht), gerundet auf fünf Rappen. Der
  Prozentsatz zeigt, was der Betrag ausmacht, und folgt den Leistungen;
  der Betrag ändert sich nicht, wenn sich die Leistungen ändern. Er kann
  nicht grösser sein als die Leistungen, auch nicht durch das
  Verschieben von Leistungen aus der Offerte.
- Auf Projekten mit [Pauschalsatz](projects.de.md#leistungen) erhalten
  neue Leistungen den Pauschalsatz.

## Status

| Status | |
| --- | --- |
| In Vorbereitung | Wird geschrieben, die Leistungen lassen sich ändern. |
| Leistungsgruppe | Nie versandt: gruppiert Leistungen, z.B. für die Erfassung und Budgets. Die Leistungen lassen sich ändern. |
| Offeriert | An die Kundschaft versandt; braucht «offeriert am» und «Gültig bis». |
| Akzeptiert | Die Kundschaft hat zugesagt. |
| Abgelehnt | Die Kundschaft hat abgesagt, oder eine versandte Offerte wird nicht mehr verfolgt. |
| Verworfen | Nie versandt und nicht mehr verfolgt. |

Die Seite «Aufräumen» führt versandte Offerten und solche in
Vorbereitung mit erfassten Stunden auf ihren Leistungen auf: Die Arbeit
hat begonnen, die Offerte wurde also wohl akzeptiert. Offerten, die schon
akzeptiert waren und zum Bearbeiten wieder in Vorbereitung sind, werden
dort wieder akzeptiert, mit dem Datum, an dem sie akzeptiert wurden.

«Status setzen» im Menü der Offerte beim Projekt ändert den Status, ohne
die Offerte zu öffnen, und fragt nur nach den Daten, die der neue Status
braucht (versandte Offerten sind 60 Tage gültig, ausser du änderst es).
Eine Offerte mit einem anderen MwSt-Satz als dem an diesem Tag gültigen zu
versenden warnt, z. B. wenn sie vor einer Änderung des Satzes vorbereitet
wurde.

Die Leistungen, der Rabatt und die Mehrwertsteuer offerierter, akzeptierter
und abgelehnter Offerten bleiben, wie sie versandt wurden. Um sie zu ändern, setze die Offerte zurück auf
«In Vorbereitung» und speichere, dann bearbeite die Leistungen und
setze die Offerte wieder auf ihren Status. «Geschlossen am» bietet das
Datum an, an dem sie zuletzt akzeptiert oder abgelehnt wurde, damit
Auswertungen sie weiterhin im Monat der Annahme zählen; Daten mehr als
drei Monate in der Zukunft warnen, wie bei Geschäften.
Das ist so vorgesehen:
Offerten sollen dem besten aktuellen Wissensstand entsprechen, z.B. wenn
eine optionale Leistung doch bestellt wird, eine Leistung wegfällt oder
sich die Stunden ändern, damit Budgets und Auswertungen stimmen.
Offerierte und akzeptierte Offerten lassen sich nicht löschen.

Beim Ablehnen oder Verwerfen einer Offerte fragt Workbench, ob ihre
geplante Arbeit nach der laufenden Woche gelöscht werden soll; behaltene
geplante Arbeit bleibt, spätere Änderungen fragen nicht mehr. Beim
Schliessen eines Projekts werden Offerten in Vorbereitung verworfen und
schon versandte abgelehnt; schon akzeptierte sind wieder akzeptiert.
Versandte Offerten ohne Antwort werden auch abgelehnt.

**Arbeit abgeschlossen am** beendet die Erfassung auf den Leistungen der
Offerte.

## Arten von Offerten

- **Offerten** werden der Kundschaft versandt, die sie akzeptiert oder
  ablehnt. Akzeptierte Offerten sind das, was verkauft ist.
- **Leistungsgruppen** werden nie versandt. Sie gruppieren Leistungen,
  z.B. pro Jahr oder pro Meilenstein, damit sich Stunden, Budgets und
  Rechnungen pro Gruppe verfolgen lassen. Ihre Leistungen lassen sich
  weiterhin ändern, und beim Erfassen lassen sich darin neue Leistungen
  erstellen. Ihre Leistungen zählen zum Budget, aber nicht als verkauft.
  Die Offertenliste zeigt sie nur, wenn nach ihrem Status gefiltert wird.
  Eine versandte Offerte zur Leistungsgruppe zu machen (im
  Offertformular) warnt.
- Offerten, die **Budget zurückbehalten** («behält Budget zurück»), sind
  akzeptierte Offerten, die nur Budget zurückbehalten und keines für
  Arbeit freigeben: Auf ihren Leistungen werden keine Stunden erfasst,
  Leistungen mit erfassten Stunden oder Kosten lassen sich deshalb nicht
  in sie verschieben.
  Leistungen ohne Offerte geben das zurückbehaltene Budget mit ihren
  budgetierten Stunden oder Kosten frei, auf ihnen wird die Arbeit
  erfasst. Das Projekt zeigt das noch zurückbehaltene Budget; das ist
  intern, die geplanten Rechnungen werden mit dem Verkauften verglichen.
  Weitere Offerten des Projekts werden zum zurückbehaltenen Budget
  dazugezählt, das Offertenformular warnt, wenn ein Projekt beides
  erhält.

## Kopien, PDFs und Geschäfte

- «Kopieren» im Menü der Offerte kopiert sie mit ihren Leistungen und
  Zwischentiteln in ein offenes Projekt, in Vorbereitung und ohne Daten;
  auf den kopierten Leistungen kann erfasst werden. Offerten, die Budget
  zurückbehalten, warnen wie im Formular der Offerte. Das Kopieren ins
  gleiche Projekt (z.B. um die Offerte zu ersetzen) warnt, wenn Leistungen
  der Offerte bereits verrechnet wurden: Die Kopie wie offeriert zu
  verrechnen, würde sie nochmals verrechnen.
- «PDF» zeigt die Offerte, ihr Menü lädt sie herunter, auch mit
  Unterschriftszeile. Offerten, die nicht offeriert oder akzeptiert sind,
  tragen ihren Status als Wasserzeichen. «Projektofferten» im Menü des
  Projekts fasst die Offerten des Projekts zusammen, ohne die
  abgelehnten und verworfenen.
- «Geschichte der Offerten» im Menü des Projekts zeigt die Offerten des
  Projekts nach jeder Arbeitssitzung der letzten fünf Jahre, aus dem
  Audit-Log, mit dem PDF jeder Offerte und der Projektofferten, wie sie
  damals waren. Eine Arbeitssitzung sind alle Änderungen einer Person ohne
  Pause von mehr als einer halben Stunde.
  Diese PDFs nennen den Stand, den sie zeigen. Vor November 2026 wurde das
  blosse Verschieben von Leistungen nicht aufgezeichnet, die Reihenfolge
  der Leistungen kann in älteren Ständen also von damals abweichen;
  inzwischen gelöschte Leistungen sind nach der Liste der Leistungstypen
  geordnet.
- Geschäfte gehören zu Projekten, nicht zu Offerten (siehe
  [Geschäfte](deals.de.md)). Das Abschliessen eines Geschäfts lässt die
  Offerten, wie sie sind. Beim Akzeptieren einer Offerte warnt Workbench,
  wenn ihr Projekt ein offenes Geschäft hat: Der Bericht der gewonnenen
  Geschäfte zählt die Offerte, sobald das Geschäft abgeschlossen ist.

Wie aus Offerten Rechnungen werden: siehe [Rechnungen](invoices.de.md).
