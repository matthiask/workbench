# Planung

Die Planung zeigt, wer in welchen Wochen woran arbeitet, neben den
Abwesenheiten und der verbleibenden Kapazität. Es geht um Stunden pro
Woche, nicht um Tage oder einzelne Aufgaben: Ein grobes Budget über ein
paar Wochen («Design, 3 Wochen, total 40 h») zeigt, ob die Arbeit Platz
hat und wann es eng wird, und bleibt gültig, wenn sich Tage verschieben.
Wer genauer plant, muss ständig nachführen; an welchem Tag etwas passiert
und die Aufgaben selbst gehören ins Aufgabenmanagement-Tool. Die Planung steht zur Verfügung, wo
deine Installation sie eingeschaltet hat.

## Wo

- **Projekt**: «Planung» auf der Projektseite, mit den Meilensteinen des
  Projekts, seinen Offerten und der dafür geplanten Arbeit.
- **Person**: «Planung» auf deiner Seite (oder «geplante Arbeit» im Menü
  mit deinem Namen) zeigt deine Wochen über alle Projekte;
  «Retrospektive» zeigt die vergangenen Monate.
- **Team**- und **Kampagnen**-Seiten haben ihre eigene Planung.
- «Gantt-Chart herunterladen» in der Planung des Projekts speichert sie
  als Excel-Datei. Die Version «Für Kunden» daneben hat nur die
  Meilensteine und die feste Arbeit darunter: keine Stunden, Personen
  oder Status, keine provisorische Arbeit und keine Arbeit von Offerten,
  die nicht akzeptiert sind.

## Was geplant wird

- **Geplante Arbeit**: eine Person, ein Titel, die Wochen (sie müssen
  nicht aufeinander folgen, höchstens zwei Jahre voraus) und die Stunden
  insgesamt oder pro Woche. Optional eine Offerte und ein Meilenstein.
  **Provisorische** Arbeit ist geplant, aber nicht fest, z.B. bevor eine
  Offerte akzeptiert ist.
- **Meilensteine**: ein Datum (höchstens zwei Jahre voraus), optional der Beginn ihrer Phase und eine
  Farbe; Arbeit eines Meilensteins wird in seiner Farbe gezeichnet.
- **Kundenarbeit**: Arbeit der Kundschaft oder anderer (z.B.
  Feedbackrunden, eine Druckerei), ohne Stunden.

## Arbeit planen

- Ziehe über Wochen in der Zeile des Projekts, einer Offerte oder eines
  Meilensteins, oder klicke eine einzelne Woche an: Das Formular öffnet
  sich mit diesen Wochen. In der Planung einer Person ist neue
  Arbeit für diese Person.
- Ziehe einen Balken, um ihn zu verschieben, oder seine Enden, um ihn zu
  verlängern oder zu verkürzen. Änderungen werden sofort
  gespeichert; gibt es Warnungen (z.B. Wochen nach dem Meilenstein),
  speichert «Warnungen ignorieren» sie trotzdem.
- «Arbeit planen» im Menü einer Offerte oder Leistung auf der
  Projektseite füllt Titel, Bemerkungen und Stunden aus.
- Im Formular sind die Wochen ein Kalender mit einer Zeile pro Monat:
  Ziehe über Wochen, um sie auszuwählen (beginnend auf einer
  ausgewählten Woche wird abgewählt), klicke eine Woche, um sie hinzuzufügen
  oder zu entfernen, Shift-Klick erweitert die letzte Auswahl.
- Gib «Stunden insgesamt» oder «Stunden pro Woche» ein. Unter dem Kalender
  siehst du den berechneten Wert. Beim Bearbeiten und Kopieren bleibt das
  Feld ausgefüllt, das du verwendet hast. Wenn du die Wochenauswahl änderst
  oder am Balken ziehst, verteilt Workbench ein festes Total gleichmässig
  auf die Wochen. Bei festen Wochenstunden ändert sich das Total. So ergeben
  5 Stunden pro Woche über 3 Wochen 15 Stunden, über 4 Wochen 20 Stunden.
- «Batch-Bearbeitung» im Menü des Projekts verschiebt, weist zu oder
  löscht mehrere Einträge auf einmal, oder macht sie fest. Über Projekte
  hinweg, z.B. um die künftige Arbeit von jemandem zu übergeben, der
  geht, mit `wb planning work batch`.

Workbench warnt, wenn Arbeit nach ihrem Meilenstein oder nach dem Datum
geplant ist, bis zu dem auf ihrem Projekt erfasst werden kann, oder zu
einer abgelehnten Offerte gehört, auch in der Batch-Bearbeitung, und
wenn Arbeit mit Wochen vor dieser Woche jemand anderem zugewiesen wird
(sie gehen ebenfalls an die neue Person).
Geschlossene Projekte erhalten keine neue geplante Arbeit. Beim
Schliessen eines Projekts oder Ablehnen einer Offerte fragt Workbench,
ob die geplante Arbeit nach der laufenden Woche gelöscht werden soll;
vergangene Arbeit bleibt. Ein gewonnenes oder verlorenes Geschäft ändert
die Planung nicht: Mache provisorische Arbeit selbst
fest. Wann immer geplante Arbeit oder Kundenarbeit gelöscht oder
geplante Arbeit in ein anderes Projekt verschoben wird, werden
Meilensteine nach der laufenden Woche mitgelöscht, wenn ihnen keine
Arbeit mehr bleibt.

## Kapazität

Die verbleibende Kapazität pro Woche sind deine Arbeitstage mal deine
«Planungsstunden pro Tag» (in deinen Einstellungen) und dein Pensum,
minus Feiertage, Abwesenheiten und **alle** deine geplante Arbeit, auch
die provisorische. Negative Kapazität erscheint orange: Jemand ist
überbucht. Wochen ausserhalb einer Anstellung (z.B. nach dem Austritt)
haben keine Kapazität; Workbench warnt, wenn dort Arbeit geplant wird.
Die Teamplanung führt auch Mitglieder auf, die gegangen sind, solange sie
in den gezeigten Wochen geplante Arbeit haben, damit diese übergeben
wird; wer das Team speichert, entfernt Mitglieder, die gegangen sind,
also übergib ihre Arbeit vorher. Wer eine Anstellung beendet oder eine:n Mitarbeiter:in deaktiviert,
wird auf geplante Arbeit nach dem letzten Arbeitstag hingewiesen; sie
bleibt, bis jemand sie verschiebt. Die Seite «Aufräumen» führt provisorische Arbeit der nächsten Wochen
auf (der geplanten Person, wer sie geplant hat und der Projektleitung), damit sie entschieden wird, nicht aber auf geschlossenen Projekten;
Arbeit abgelehnter Offerten ist als solche markiert.

## Eine Planung importieren

«Planung importieren» im Menü des Projekts erstellt einen Prompt für ein
KI-Werkzeug mit dem Projekt, seinen Offerten, den Personen (mit
Kurznamen) und ihren Abwesenheiten (ohne Gründe). Der Prompt enthält die
Beschreibung und die Kundschaft des Projekts; füge ihn nur in Werkzeuge
ein, mit denen du das teilen darfst. Füge die Antwort wieder ein:
«Prüfen» zeigt Fehler, Warnungen und eine Vorschau, «Importieren»
übernimmt sie. Warnungen, z.B. zu Arbeit in der Woche ihres
Meilensteins, lassen sich ignorieren.

## Mails

Am Montag erhalten Beteiligte eine Mail mit den Änderungen der letzten
Woche an geplanter Arbeit, Meilensteinen und Kundenarbeit ihrer Projekte und mit den
Abwesenheiten von Personen in ihren Projekten (Arbeitszeit-Korrekturen
sind keine Abwesenheiten: Eine in eine Korrektur geänderte Abwesenheit
erscheint als gelöscht; bezahlten Urlaub zu bestätigen ist keine
Änderung, ebensowenig die Notizen oder der Leistungstyp geplanter
Arbeit und von Kundenarbeit). Niemand erhält eine Mail,
die nur eigene Änderungen aufführt. Ein Projekt kann diese Mails für
alle abschalten (dorthin verschobene Arbeit erscheint beim Projekt, von
dem sie kommt).
