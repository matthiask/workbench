# Projekte

Alles für eine Kundschaft passiert in einem Projekt: seine Leistungen und
erfassten Stunden und Kosten, Offerten, Rechnungen und die Planung.

## Ein Projekt erstellen

«Projekte» → «+ Projekt», oder «Neu» → «Projekt» bei einer Organisation
oder Person, was die Kundschaft ausfüllt. «Kopieren» im Menü eines
Projekts beginnt ein neues Projekt mit seinen Angaben und Einstellungen
(auch Kampagne, Kostenstelle und Budgetwarnung). Projekte werden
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
Logbucheinträge anderen Leistungen zu (verrechnete nur, wenn du es
angibst), führt sie mit einer anderen Leistung zusammen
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

Erstelle im Zweifel eine neue Leistung: Zusammenführen geht schnell,
Aufteilen ist aufwändiger (die neue Leistung erstellen, dann im Menü der
alten ihre Einträge zuweisen). Der Leistungstyp schlägt Aufwandtyp und
Stundensatz vor; beides lässt sich pro Leistung ändern, z.B. für einen
vereinbarten Ansatz. Halte den Grund in der Beschreibung oder einer Notiz
fest, damit die nächste Person ihn versteht. Ein **Pauschalsatz** auf
dem Projekt gilt für alle seine Leistungen: Neue erhalten ihn, und ihn
zu setzen oder zu ändern überschreibt Aufwandtyp und Stundensatz der
bestehenden, ausser verrechneter Leistungen und solcher versandter oder
akzeptierter Offerten.

Wartungsprojekte brauchen keine Anzahlung, aber die Seite «Aufräumen»
führt sie auf, wenn Stunden älter als drei Monate nicht verrechnet sind
(und mindestens 500 erfasste Arbeit nicht).

Die Seite «Aufräumen» führt Aufträge mit erfassten Stunden, aber ohne
budgetierte Stunden oder Kosten auf, die sofort im Minus sind: Füge eine
Leistung mit Budget hinzu, mache das Projekt intern, wenn es Akquise
ist, oder zur Wartung bei laufender Arbeit nach Aufwand. Budgetverschiebungen, die 90% der erfassten Arbeit decken, zählen als
Budget.

## Das Erfassen beenden, ohne zu schliessen

Jahresprojekte (Wartung, Mandate, interne Projekte) müssen im Januar oft
noch offen bleiben: Sie werden noch verrechnet und Stunden verschoben.
Setze **Erfassen bis** im Formular des Projekts (z.B. auf den
31. Dezember), damit niemand die Arbeit des neuen Jahres auf dem alten
Projekt erfasst: Später datierte Stunden und Kosten werden abgelehnt, für
alle und auch mit dem Timer, der API und `wb`
(`wb projects update ID --logging-until 2026-12-31`). Alles andere bleibt
möglich:

- bis zum Datum erfassen, soweit es sonst erlaubt ist (Stunden des
  vergangenen Jahres nur für Personen, die nachträglich erfassen dürfen),
- verrechnen, sowie Einträge korrigieren oder verschieben, innerhalb des
  Projekts oder auf andere; später datierte Einträge und Leistungen mit
  solchen können nicht auf das Projekt verschoben werden.

Sind schon Stunden oder Kosten später datiert, warnt das Formular; sie
bleiben, bis du sie verschiebst. Es warnt auch vor geplanter Arbeit in
späteren Wochen, und die Planung, wenn nach dem Datum Arbeit geplant wird. Kopien
des Projekts übernehmen das Datum nicht. Leere das Datum, um das Erfassen
wieder zuzulassen.

## Ein Projekt schliessen

Wähle «Projekt schliessen» im Menü des Projekts, oder setze «Geschlossen
am» im Formular des Projekts («heute» füllt es aus). Das Schliessen:

- verwirft Offerten in Vorbereitung und lehnt schon versandte ab
  (schon akzeptierte, die zum Bearbeiten wieder in Vorbereitung sind,
  sind wieder akzeptiert; Leistungsgruppen bleiben, wie sie sind),
- lehnt versandte Offerten ohne Antwort ab (mit einer Warnung vorher),
- lehnt die offenen Geschäfte des Projekts ab (mit einer Warnung vorher),
- fragt, ob die geplante Arbeit nach der laufenden Woche gelöscht werden
  soll,
- lässt das Erfassen noch 14 Tage mit einer Warnung zu und sperrt es
  dann,
- warnt vor Anzahlungen, die noch mit keiner Rechnung verrechnet wurden
  (ausser sie sind die einzigen Rechnungen, also Vorauszahlungen), vor
  Rechnungen, die noch in Vorbereitung sind, und vor geplanten Rechnungen,
  die noch nicht verrechnet wurden (geschlossene Projekte fallen aus der
  Rechnungsplanung), und vor Stunden, Kosten und Rechnungen, die nach einem
  Schliessungsdatum in der Vergangenheit datiert sind (das Projekt fällt ab
  diesem Datum aus den Abgrenzungen und der Projekt-Budgetstatistik; auch
  wenn das Schliessungsdatum auf ein früheres korrigiert wird).

Geschlossene Projekte erhalten keine neuen Offerten, und ihre Offerten
können nicht zurück in Vorbereitung, wieder offeriert oder zu
Leistungsgruppen werden (nichts würde sie erledigen); öffne das Projekt
zuerst wieder.

Leere das Datum, um das Projekt wieder zu öffnen; seine noch nicht
verrechneten geplanten Rechnungen zählen dann wieder, auch die für
vergangene Monate (mit einer Warnung). Geschäfte, die das Schliessen
abgelehnt hat, bleiben abgelehnt, das Wiederöffnen nennt sie (auch die
API und `wb`). Die Projektliste zeigt
standardmässig offene Projekte; «Alte Projekte» führt die ohne
Aktivität seit 60 Tagen auf, deren Schliessen auch die Seite
«Aufräumen» vorschlägt. Aufträge schlägt sie schon nach drei Wochen
ohne Stunden vor, interne Projekte nach sechs Wochen, wenn nichts mehr
geplant, offeriert oder zu verrechnen ist und keine Anzahlung Arbeit
bezahlt, die noch nicht geleistet wurde.

Workbench schliesst alte Aufträge und Wartungsprojekte selbst: Projekte
ohne Aktivität (Stunden und Kosten, auch später als ihr Datum erfasst,
nicht stornierte Rechnungen, Offerten, neue oder akzeptierte Geschäfte)
seit 120 Tagen
werden ihrem Owner montags angekündigt und zwei Wochen später
geschlossen. Projekte, die mit Anzahlungen für eine Leistungsperiode im
Voraus bezahlt sind, werden angekündigt, sobald die Periode ohne
Aktivität seither abgelaufen ist; das Mail sagt, bis wann sie bezahlt
sind. Das Mail führt auf, was das Schliessen wie oben bewirkt: Offerten
in Vorbereitung werden erledigt, versandte Offerten ohne Antwort und die
offenen Geschäfte des Projekts abgelehnt.
Nicht verrechnete Arbeit ab CHF 500 wird hervorgehoben: Verrechne sie
rechtzeitig, sonst wird sie abgeschrieben. Jede Aktivität hält das
Schliessen auf: Erfasse die Zeit, die du auf dem Projekt verbringst (auch
ein kurzes Nachfass-Mail oder einen Anruf), verrechne, was noch offen ist,
oder prüfe die offenen Todos. Projekte mit einer Rechnung in Vorbereitung, offenen Geschäften des
Projekts mit anstehendem Entscheid,
versandten, noch gültigen Offerten (auch solchen in Überarbeitung), geplanter Arbeit
in der Zukunft, noch nicht verrechneten geplanten Rechnungen (auch
überfälligen) oder nicht ganz
verrechneten akzeptierten Offerten werden nie automatisch geschlossen;
das Mail führt sie mit dem Grund auf. «Zu schliessen» in der
Projektliste zeigt beide, das Mail verlinkt darauf. Die Personen mit Produktivität erhalten eine
Liste dessen, was geschlossen wurde, der Rechnungen, deren Daten letzte Woche
mit mehr als 31 Tagen zwischen Rechnungs- und Fälligkeitsdatum gesetzt wurden,
und jede Woche jener, die seit mehr als 30 Tagen in Vorbereitung sind.
