# Berichte

Das Menü «Berichte» zeigt die Berichte, auf die du Zugriff hast. Die
meisten Zahlen sind Schätzungen, die eher unterschätzen: Im Zweifel
zählt Workbench Stunden und lässt Geld weg.

[Metrics](metrics.md) erklärt, wie jeder Bericht und jede Kennzahl
berechnet wird (auf Englisch): welche Einträge zählen, welche Felder und
Daten.

## Die Zahlen lesen

- **Stunden und Stunden für Verrechnung**: Alles rund um die Zeit
  (Arbeitszeit, Planung, Budgets in Stunden, grüne Stunden) verwendet die
  gearbeiteten Stunden. Alles rund um den Wert (erfasste Leistungen,
  Verrechnung) verwendet die Stunden für Verrechnung, wo sie ausgefüllt
  sind.
- **Offeriert und erfasst**: Budgets zählen auch Offerten in Vorbereitung
  und offerierte; «verkauft» und «Akzeptiertes Offertentotal» zählen nur
  akzeptierte Offerten.
- **Geschlossene Projekte**: Offerierte Beträge zählen nicht mehr, es
  bleiben verrechnete Beträge und erfasste Stunden.
- **Umsatz bereinigt** ist Umsatz ohne Fremdkosten. Fremdkosten werden
  einmal abgezogen, das Grössere von verrechnet und erfasst.
- Stornierte Rechnungen zählen nie.

## Damit die Zahlen stimmen

Jeder Bericht ist nur so gut wie das, was erfasst wird:

- Stunden zeitnah und auf der richtigen Leistung erfassen, auch über ihr
  Budget hinaus: Anderswo erfasste Stunden lassen Budgets und
  Rentabilität besser aussehen, als sie sind.
- Jede Leistung braucht einen Stundensatz: Stunden auf Leistungen ohne
  Stundensatz sind in den Berichten über erfasste Leistungen nichts wert.
- Den Status der Offerten aktuell halten: Vergessene Offerten in
  Vorbereitung blähen Budgets auf.
- Geplante Rechnungen erfassen und fertige Projekte schliessen: Offene
  Projekte verfälschen Abgrenzungen und Rentabilität.
- Abwesenheiten eintragen: Sie senken die Kapazität in der Planung.

## Arbeitszeit

- **Jahresarbeitszeit** und **Abwesenheitskalender**: siehe
  [Abwesenheiten und Arbeitszeit](absences.de.md).

## Controlling

- **Kennzahlen**: Umsatz pro Monat über die letzten Jahre, bereinigt um
  Fremdkosten und Abgrenzungen, Vollzeitstellen, eine Hochrechnung des
  laufenden Jahres und die Aufteilung der Stunden. Der letzte Monat ist
  endgültig, sobald die nächtlichen Aufgaben im neuen Monat gelaufen
  sind. Die Abgrenzungen lassen Arbeit zählen, wenn sie geleistet wird,
  nicht wenn sie verrechnet wird: Eine Anzahlung von 10'000 im März ohne
  Arbeit verdient im März nichts, 6'000 Arbeit im April ohne Rechnung
  verdienen im April 6'000. Ohne sie sähe der März wie ein Rekord aus und
  der April wie ein Einbruch.
- **Projekt-Budgetstatistik**: pro Projekt, was verkauft wurde, die
  erfassten Leistungen zu den Ansätzen der Leistungen, was verrechnet
  wurde, und die Differenz: noch nicht verrechnete Arbeit oder im Voraus
  verrechnet (Abgrenzungen). Stunden auf Leistungen, deren Stundensatz
  fehlt, werden nicht bewertet und separat aufgeführt.
  Budgetverschiebungen zählen als verrechnet auf dem Projekt, das die
  Arbeit leistet, sobald ihr Zielprojekt angegeben ist. Gib den
  Leistungen des Zielprojekts einen Stundenansatz, sonst sind ihre Stunden
  nichts wert und das verschobene Budget zählt als Abgrenzung (die
  Verschiebung warnt). Verschieben lässt
  sich nur Budget, das auf einem Projekt verrechnet wurde, und nur einmal:
  Verschiebungen lassen sich nicht verketten. Rechnungen stornieren,
  gutschreiben oder kürzen wird abgelehnt, solange ihr Budget verschoben
  ist; reduziere oder lösche zuerst die Verschiebung.
- **Geplanter bereinigter Umsatz**: die geplante Verrechnung offener Projekte, die
  noch nicht verrechnet ist, pro Monat, ohne Fremdkosten. Rechnungen
  brauchen die ältesten Planungen zuerst auf; nicht rechtzeitig
  verrechnete bleiben als überfällig in ihrem Monat. Nach der letzten
  Rechnung (jeder Art) datierte Fremdkosten zählen zur nächsten Rechnung,
  nicht zu vergangenen Planungen; früher datierte zählen gegen diese, auch
  wenn sie später erfasst werden. Die Seite
  «Aufräumen» führt überfällige Prognosen auf und akzeptierte Offerten,
  die weder verrechnet noch prognostiziert sind (ab 500).
- **Bank spielen**: pro Projekt die offerierten, erfassten und
  verrechneten Fremdkosten; eine positive Differenz ist vorgeschossenes,
  noch nicht weiterverrechnetes Geld.
- **Offene-Posten-Liste**: an einem Datum versandte und nicht bezahlte
  Rechnungen, mit ihren Fälligkeiten.

## Logbuch

- **Stunden pro Kundschaft**: Stunden pro Kundschaft und Person in einem
  Zeitraum. Wie Planung vs Logbuch zählt der Bericht die gearbeiteten
  Stunden; das Menü «Stunden» neben dem Titel wechselt zu den Stunden für
  Verrechnung.
- **Stunden pro Typ**: pro Person externe und interne Stunden gegenüber
  den Richtwerten. Die Totalzeile gewichtet die Richtwerte aller mit ihren
  Stunden: die Anteile, wenn alle ihre eigenen erreichen. Der Bericht reicht höchstens zehn Jahre zurück: Die internen Typen von Mitarbeiter:innen, die gegangen sind,
  werden dann gelöscht.
- **Planung vs Logbuch**: geplante und erfasste Stunden pro Kundschaft;
  «Zuteilung» ist der Anteil einer Kundschaft an den erfassten Stunden
  geteilt durch ihren Anteil an den geplanten Stunden. Mit den Stunden für
  Verrechnung vergleicht der Bericht die geplante Zeit mit dem Wert der
  Arbeit, nicht mit der aufgewendeten Zeit.
- **Grüne Stunden**: Stunden innerhalb des Budgets von Aufträgen,
  darüber hinaus, Wartung und intern. Das Budget ist das ganze Budget
  des Projekts, nicht das des Zeitraums, und sagt nichts darüber, ob die
  Stunden bezahlt werden.
- **Logbuch-Statistik**: wie viele Einträge, wie zeitnah sie erfasst
  wurden und Tage mit zu wenig Pausen.

## Geschäfte

Mit Zugriff auf Geschäfte: **gewonnene Geschäfte** (gewonnener Wert pro
Werttyp gegenüber den Zielen, auch archivierter Werttypen: Entferne das
Ziel beim Archivieren; akzeptierte Offerten ohne Geschäft, z.B.
Folgeaufträge, und die verrechnete Arbeit auf Wartungsprojekten ohne
Geschäft und ohne akzeptierte Offerte kommen mit eigenen Spalten und ohne
Fremdkosten dazu und zählen zu den Totalen), **verlorene Geschäfte** (mit den
Gründen) und die **Geschichte der Geschäfte** (Änderungen an Geschäften;
der Personenfilter ist, wer geändert hat).

Geschäfte gehören zu einem Projekt: Die akzeptierten Offerten eines
Projekts zählen, soweit sie seine akzeptierten Geschäfte übersteigen
(«Offerte über die Geschäfte hinaus»), im Monat der Offerte, die darüber
hinausgeht; solange das Projekt ein offenes Geschäft hat, warten seine
Offerten darauf. Offerten von Projekten ohne Geschäft zählen ganz.

## Projekte

Die Kacheln auf einem Projekt zeigen die erfassten gegenüber den
budgetierten Stunden und, mit Zugriff aufs Controlling, die erfassten
Leistungen und Kosten, die budgetierten Leistungen (teils noch nicht
akzeptiert), das akzeptierte Offertentotal, was noch keiner
Leistungsrechnung zugeordnet ist, und das Total verrechnet.
«Rentabilität» schätzt den Stundensatz des Projekts: den Umsatz
bereinigt geteilt durch die Stunden, die es braucht, das Grössere aus
budgetierten und erfassten Stunden auf seinen budgetierten Leistungen
plus die Stunden auf anderen Leistungen. Sie zeigt zwei Sichten: alles
Budgetierte, und nur die akzeptierten Offerten (wie wenn keine weiteren
Offerten akzeptiert würden und nichts ausserhalb von ihnen passiert).
Vergleiche sie mit deinem erwarteten Ansatz: Liegt sie darunter,
verhandle nach, prüfe den Umfang oder lerne fürs nächste Mal. Eine
**Budgetwarnung** auf dem Projekt schickt Owner einmal eine Mail, wenn
die erfassten Leistungen den eingestellten Betrag erreichen (den
Personen mit Buchhaltung, wenn Owner nicht mehr da ist, den Admins,
solange niemand Buchhaltung hat, mit einem Hinweis weshalb); ändert
sich der Betrag, gilt sie erneut.
