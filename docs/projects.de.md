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
Workbench ebenfalls: Die Offerte würde als verrechnet gelten.
Verrechnete Leistungen lassen sich nicht löschen.

## Ein Projekt schliessen

Setze «Geschlossen am» im Formular des Projekts («heute» füllt es aus).
Das Schliessen:

- verwirft Offerten in Vorbereitung und lehnt schon versandte ab
  (schon akzeptierte, die zum Bearbeiten wieder in Vorbereitung sind,
  sind wieder akzeptiert),
- fragt, ob die geplante Arbeit nach der laufenden Woche gelöscht werden
  soll,
- lässt das Erfassen noch 14 Tage mit einer Warnung zu und sperrt es
  dann,
- warnt vor Anzahlungen, die noch mit keiner Rechnung verrechnet wurden
  (ausser sie sind die einzigen Rechnungen, also Vorauszahlungen), und vor
  Rechnungen, die noch in Vorbereitung sind.

Leere das Datum, um das Projekt wieder zu öffnen. Die Projektliste zeigt
standardmässig offene Projekte; «Alte Projekte» führt die ohne
Aktivität seit 60 Tagen auf, deren Schliessen auch die Startseite
vorschlägt.
