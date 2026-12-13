# Projekte

Alles für eine Kundschaft passiert in einem Projekt: seine Leistungen und
erfassten Stunden und Kosten, Offerten, Rechnungen und die Planung.

## Ein Projekt erstellen

«Projekte» → «+ Projekt», oder «Neu» → «Projekt» bei einer Organisation
oder Person, was die Kundschaft ausfüllt. «Kopieren» im Menü eines
Projekts beginnt ein neues Projekt mit seinen Angaben. Projekte werden
pro Jahr nummeriert (z.B. 2026-0042).

| Typ | |
| --- | --- |
| Auftrag | Arbeit für eine Kundschaft mit einem Budget, meistens aus Offerten. |
| Wartung | Normalerweise voll verrechenbar, kein Kostendach. |
| Intern | Arbeit für die Firma selbst; wo eingeschaltet mit einem internen Typ (z.B. Outreach). |

Die Projektbeschreibung beschreibt das Projekt fürs Team; Offerten haben
ihre eigenen Beschreibungen. Je nach Zugriff hat ein Projekt auch eine
**Kampagne** (fasst Projekte einer Kundschaft zusammen; die Kampagne
einer anderen Kundschaft warnt), eine
Kostenstelle, einen Pauschalsatz für alle seine Leistungen und eine
[Budgetwarnung](reports.de.md#projekte).

## Leistungen

Stunden und Kosten werden immer auf einer Leistung erfasst. Erstelle
Leistungen mit «+ Leistung» auf dem Projekt, im
[Offertenformular](offers.de.md) oder beim [Erfassen von
Stunden](hours.de.md). Das Menü einer Leistung weist ihre
Logbucheinträge anderen Leistungen zu (ausser Einträgen auf einer
Rechnung), führt sie mit einer anderen Leistung zusammen
oder verschiebt sie in ein anderes Projekt (nur Leistungen ohne Offerte
und nicht verrechnet; auf geschlossenen Projekten nur Leistungen ohne
erfasste Stunden oder Kosten). Zuweisen und Zusammenführen warnen bei
Projekten, die zu lange geschlossen sind, um ihr Logbuch noch zu ändern,
und wenn verrechnete Stunden zu einem anderen Ansatz bewertet würden.
Wird eine verrechnete Leistung mit einer noch nicht verrechneten Leistung
einer versandten oder akzeptierten Offerte zusammengeführt, warnt
Workbench ebenfalls: Die Offerte würde als verrechnet gelten. Ebenso beim
Zusammenführen mit einer Leistung, auf der nicht mehr erfasst werden
kann: Danach könnte niemand mehr auf dieser Arbeit erfassen.
Verrechnete Leistungen lassen sich nicht löschen.

Wartungsprojekte brauchen keine Anzahlung, aber die Seite «Aufräumen»
führt sie auf, wenn Stunden älter als drei Monate nicht verrechnet sind
(und mindestens 500 erfasste Arbeit nicht).

Die Seite «Aufräumen» führt Aufträge mit erfassten Stunden, aber ohne
budgetierte Stunden oder Kosten auf, die sofort im Minus sind: Füge eine
Leistung mit Budget hinzu, mache das Projekt intern, wenn es Akquise
ist, oder zur Wartung bei laufender Arbeit nach Aufwand. Budgetverschiebungen, die 90% der erfassten Arbeit decken, zählen als
Budget.

## Ein Projekt schliessen

Wähle «Projekt schliessen» im Menü des Projekts, oder setze «Geschlossen
am» im Formular des Projekts («heute» füllt es aus). Das Schliessen:

- verwirft Offerten in Vorbereitung und lehnt schon versandte ab
  (schon akzeptierte, die zum Bearbeiten wieder in Vorbereitung sind,
  sind wieder akzeptiert; Offerten akzeptierter Geschäfte behalten ihren
  Status, das Geschäft zählt),
- lehnt die offenen Geschäfte des Projekts ab und alte Geschäfte, deren
  Offerten dann nicht mehr verfolgt werden, auch solche, die das Projekt
  ohne Offerten direkt verknüpfen
  (mit einer Warnung vorher; Geschäfte, die mit einem anderen
  offenen Projekt verknüpft sind, bleiben offen; Leistungsgruppen bleiben,
  wie sie sind, und halten Geschäfte nicht offen),
- fragt, ob die geplante Arbeit nach der laufenden Woche gelöscht werden
  soll,
- lässt das Erfassen noch 14 Tage mit einer Warnung zu und sperrt es
  dann,
- warnt vor Anzahlungen, die noch mit keiner Rechnung verrechnet wurden
  (ausser sie sind die einzigen Rechnungen, also Vorauszahlungen), vor
  Rechnungen, die noch in Vorbereitung sind, und vor geplanten Rechnungen,
  die noch nicht verrechnet wurden (geschlossene Projekte fallen aus der
  Rechnungsplanung).

Leere das Datum, um das Projekt wieder zu öffnen; seine noch nicht
verrechneten geplanten Rechnungen zählen dann wieder, auch die für
vergangene Monate (mit einer Warnung). Geschäfte, die das Schliessen
abgelehnt hat, bleiben abgelehnt, das Wiederöffnen nennt sie. Die Projektliste zeigt
standardmässig offene Projekte; «Alte Projekte» führt die ohne
Aktivität seit 60 Tagen auf, deren Schliessen auch die Seite
«Aufräumen» vorschlägt. Aufträge schlägt sie schon nach drei Wochen
ohne Stunden vor, interne Projekte nach sechs Wochen, wenn nichts mehr
geplant, offeriert oder zu verrechnen ist und keine Anzahlung Arbeit
bezahlt, die noch nicht geleistet wurde.

Workbench schliesst alte Aufträge und Wartungsprojekte selbst: Projekte
ohne Aktivität (Stunden, Kosten, nicht stornierte Rechnungen, Offerten) seit 120 Tagen
werden ihrem Owner montags angekündigt und zwei Wochen später
geschlossen. Projekte, die mit Anzahlungen für eine Leistungsperiode im
Voraus bezahlt sind, werden angekündigt, sobald die Periode ohne
Aktivität seither abgelaufen ist; das Mail sagt, bis wann sie bezahlt
sind. Das Mail führt auf, was das Schliessen bewirkt: Offerten in
Vorbereitung werden wie oben erledigt, versandte Offerten ohne Antwort
abgelehnt (ausser die akzeptierter Geschäfte) und Geschäfte, deren Offerten dann alle abgelehnt sind oder die nur das
Projekt verknüpfen, auch (ausser sie sind mit einem anderen offenen Projekt verknüpft, z.B. der
Wartung).
Nicht verrechnete Arbeit ab CHF 500 wird hervorgehoben: Verrechne sie
rechtzeitig, sonst wird sie abgeschrieben. Jede Aktivität hält das
Schliessen auf: Erfasse die Zeit, die du auf dem Projekt verbringst (auch
ein kurzes Nachfass-Mail oder einen Anruf), verrechne, was noch offen ist,
oder prüfe die offenen Todos. Projekte mit einer Rechnung in Vorbereitung, offenen Geschäften mit
anstehendem Entscheid (über Offerten oder direkt verknüpft, z.B. Wartung),
versandten, noch gültigen Offerten (auch solchen in Überarbeitung), geplanter Arbeit
in der Zukunft, noch nicht verrechneten geplanten Rechnungen (auch
überfälligen) oder nicht ganz
verrechneten akzeptierten Offerten werden nie automatisch geschlossen;
das Mail führt sie mit dem Grund auf. «Zu schliessen» in der
Projektliste zeigt beide, das Mail verlinkt darauf. Die Personen mit Produktivität erhalten eine
Liste dessen, was geschlossen wurde.
