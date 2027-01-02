# Rechnungen

| Typ | |
| --- | --- |
| Fixbetrag | Ein Betrag, mit Titel und Beschreibung. Der einfachste Typ, wenn die Rechnung die Leistungen nicht aufführen muss. |
| Anzahlung | Ein Betrag auf einem Projekt, der von späteren Rechnungen abgezogen wird. |
| Leistungen | Leistungen des Projekts, gemäss Offerte oder gemäss Logbuch. |
| Gutschrift | Ein Betrag zugunsten der Kundschaft, als positive Zahl eingegeben. |

## Eine Rechnung erstellen

Auf dem Projekt führt «Neu» die Typen unter «Rechnung» auf; «Rechnung
erstellen» im Menü einer Offerte erstellt eine Leistungsrechnung für
diese Offerte. Workbench warnt, wenn das Projekt
schon eine Rechnung in Vorbereitung hat und wenn Fixbetrags- und
Leistungsrechnungen gemischt werden, was dieselbe Arbeit doppelt
verrechnen könnte; auch beim Erstellen, auch über die API und `wb`.

Die Kundschaft ist immer eine Organisation. Für eine Privatperson
erstellst du eine Organisation und setzt «ist Privatperson»: Ihr Name
fällt dann in Adressen weg. Rechnungen ohne Projekt (z.B. für den
Verkauf alter Geräte) erstellst du bei einer Person oder Organisation mit
«Neu» → «Rechnung»; sie können nur Fixbeträge sein.

## Leistungsrechnungen

Wähle oben die Offerte, die du verrechnest, oder «Keine Offerte,
Leistungen selbst auswählen». Mit einer Offerte übernimmt die Rechnung
ihren Titel, ihre Beschreibung, ihre Leistungen und ihren Rabatt. Den
ganzen Rabatt, bis eine Rechnung über Leistungen der Offerte (nicht
storniert) einen Rabatt enthält: Eine erste Teilrechnung ohne Rabatt
verbraucht ihn nicht, die Verrechnung des Mehraufwands erhält ihn nicht
nochmals. Rechnungen ohne Offerte beginnen ohne Rabatt. Pro Leistung
wählt **Verrechnung** die Quelle:

- **gemäss Offerte**: die offerierten Stunden und Kosten. Vorgabe, wenn
  etwas offeriert wurde, die Offerte versendet und nicht abgelehnt ist
  (oder die Leistung keine Offerte hat oder zu einer Leistungsgruppe gehört) und die Leistung noch nicht
  verrechnet wurde (Leistungen ohne Offerte, die Budget einer
  akzeptierten Offerte freigeben, die Budget zurückbehält, verwenden
  standardmässig das Logbuch: Jene Offerte wurde verrechnet). Verknüpft
  auch die bisher erfassten Einträge.
- **gemäss Logbuch**: die erfassten und noch nicht verrechneten Stunden
  und Kosten. Nachdem die Offerte verrechnet wurde, ist das der
  **Mehraufwand**: die danach erfasste Arbeit.

Die Positionen lassen sich anpassen (Stunden, Ansatz, Kosten, Titel,
Beschreibung). Hinweise zeigen erfasste Stunden und Kosten, die gemäss
Offerte nicht verrechnet werden, und optionale Leistungen (eine Offerte zu
verrechnen wählt sie nur aus, wenn darauf erfasst wurde; gemäss Offerte
verrechnet die ganze Option). Der **Logbuch-Abgrenzungstermin** lässt
spätere Einträge für die nächste Rechnung übrig, und «Erfassung sperren»
schliesst eine Leistung für die Erfassung; das Projekt zeigt sie als
«Erfassung gesperrt», «Leistungserfassung erlauben» im Leistungsformular
öffnet sie wieder. Nur Leistungen mit etwas zu
verrechnen werden aufgeführt, «Alle Leistungen des Projekts anzeigen»
zeigt den Rest. Eine mit 0 verrechnete Leistung verknüpft trotzdem ihre
offenen Einträge und schreibt sie so ab. Werden Kosten unter die darin
enthaltenen Fremdkosten gesenkt, sinken diese mit; Fremdkosten, die höher als die Kosten sind, warnen, auch auf Fixbetrags- und Stapelrechnungen. Stunden auf Leistungen ohne
Stundenansatz warnen, wenn sie wie erfasst verrechnet werden: Setze einen
Ansatz, um sie zu verrechnen.
Einträge, die nach dem Öffnen des Formulars erfasst wurden, bleiben für
die nächste Rechnung; wurden Einträge inzwischen geändert, gelöscht oder
auf eine Leistung verschoben, gibt es eine Warnung: Öffne das Formular
erneut.

Die Positionen zeigen ihre Fremdkosten, die Totale die Leistungen ohne
Fremdkosten. Haben Offerten des Projekts einen Rabatt, führt die Hilfe
zum Rabatt sie auf (mit ihrem Prozentsatz der Leistungen ohne
Fremdkosten; Offerten in Vorbereitung zur Information), vergleicht, was die akzeptierten Offerten gewähren, mit den
Rabatten der bisher versandten Rechnungen (Rechnungen in Vorbereitung
separat) und setzt den verbleibenden Rabatt,
die Prozentsätze der Offerten auf die Leistungen ohne Fremdkosten dieser
Rechnung oder einen beliebigen Prozentsatz ein. Entscheidend ist, dass
die Kundschaft die Rabatte insgesamt einmal erhält, nicht welche Rechnung
sie enthält; wurde weniger geliefert als offeriert, kann ein kleinerer
Rabatt richtig sein.

## Fixbeträge und Anzahlungen

Die Hilfe zum Betrag zeigt das Total exkl. MwSt der akzeptierten
Offerten (nach ihren Rabatten) und was bisher verrechnet wurde. «Bisher
verrechnet» ist die verrechnete Arbeit (Zwischentotal minus Rabatt der
versandten oder bezahlten Fixbetrags- und Leistungsrechnungen, abzüglich
der Gutschriften), Anzahlungen stehen separat, mit dem Teil, der noch nicht angewendet
wurde, ebenso Rechnungen in Vorbereitung: Sie sind noch nicht
verrechnet. Eine Fixbetragsrechnung kann den
Rest einsetzen: Die Anzahlungen, die sie anwendet, werden davon
abgezogen, nicht doppelt gezählt. In Vorbereitung darf ihr Total negativ
sein, versenden lässt sie sich dann nicht, und versandte Rechnungen
werden nicht negativ (ausser Gutschriften).

Ein Prozentsatz setzt diesen Anteil der akzeptierten Offerten ein oder,
wenn ihre Leistungen Fremdkosten haben, der akzeptierten Offerten ohne
Fremdkosten, auf 5 Rappen gerundet. Anzahlungen und Fixbeträge zeigen
keinen Rabatt: Ihre Basis ist schon nach den Rabatten der Offerten.

## Anzahlungen

Die Seite «Aufräumen» führt offene Aufträge mit einer akzeptierten
Offerte oder erfassten Stunden und noch ohne Rechnung auf, damit zu
Beginn eine Anzahlungsrechnung versandt wird: Ohne schriftliche
Vereinbarung ist eine bezahlte Anzahlung oft der Auftrag. Stunden aus
der Akquise gehören stattdessen auf ein internes Projekt. Projekte, deren
Arbeit Budgetverschiebungen bezahlen (90% der erfassten Arbeit), brauchen
keine Anzahlung.

Fixbetrags- und Leistungsrechnungen auf einem Projekt mit Anzahlungen
bieten «Anzahlungen anwenden» an: Die versandten oder bezahlten und noch
nicht angewendeten Anzahlungen werden abgezogen. Workbench warnt, wenn
keine davon angekreuzt ist, beim Erstellen der Rechnung, beim
Entfernen der Häkchen oder beim Versenden. Eine auf eine versandte
Rechnung angewendete Anzahlung lässt sich nicht mehr ändern; storniere
zuerst jene Rechnung. Ebenso zieht eine versandte Rechnung weiterhin
dieselben Anzahlungen ab: Sie ändern sich erst, wenn sie wieder in
Vorbereitung ist, auch beim Stornieren. Decken die Anzahlungen das
ganze Total, verlangen PDF und Mail keine Zahlung und es gibt keinen
QR-Einzahlungsschein.

## Versenden, Zahlungen und Stornieren

| Status | |
| --- | --- |
| In Vorbereitung | Wird geschrieben, lässt sich löschen. |
| Versendet | Braucht Rechnungsdatum und Fälligkeitsdatum. Mehr als 31 Tage dazwischen musst Du bestätigen. |
| Bezahlt | Braucht eine Zahlungsnotiz. |
| Storniert | Braucht eine Zahlungsnotiz mit dem Grund. |

- **Freigeben und versenden** schickt das PDF an die Empfänger:in,
  markiert die Rechnung als versendet und schickt Owner eine Kopie.
  Weitere Empfänger:innen, z.B. die Kreditorenbuchhaltung, kommen ins Cc. Die
  Rechnung wird auf heute datiert und behält ihr Fälligkeitsdatum, ausser
  sie war früher datiert und es blieben weniger als 14 Tage: Dann beginnt
  auch die Zahlungsfrist heute. Der Text nennt das Fälligkeitsdatum und
  übernimmt es, wenn Du es im Dialog änderst. Wurde
  die Rechnung seit dem Öffnen des Dialogs geändert (z.B. in einem anderen
  Tab), gibt es eine Warnung: Der vorgeschlagene Text nennt das damalige
  Total.
- **Als bezahlt markieren** im Menü der Rechnung oder durch Zuweisen
  einer Zahlung (siehe unten). Zahlungen und Stornierungen können nicht
  nach heute datiert werden.
- Rechnungen **in Vorbereitung** werden gelöscht, versandte
  **storniert** («Rechnung stornieren»; ihr PDF hat keinen QR-Einzahlungsschein mehr). Beides gibt die erfassten
  Einträge und Anzahlungen für eine andere Rechnung frei, auch bei
  geschlossenen Projekten mit gesperrtem Logbuch: Die Einträge
  gelten wieder als nicht verrechnet, bis eine neue Rechnung sie
  übernimmt. Eine
  stornierte Leistungsrechnung oder eine mit Anzahlungen lässt sich nicht
  wieder öffnen: Erstelle stattdessen eine neue Rechnung. Beim Löschen
  warnt Workbench bei Rechnungen, die schon versandt waren (storniere
  sie, wenn die Kundschaft sie erhalten hat), bei Rechnungen von
  Stapelrechnungen (ihre Periode wird nicht nochmals erstellt, ein für
  die Rechnung erstelltes Projekt bleibt ohne Rechnungen offen) und bei
  Rechnungen geschlossener Projekte (das Projekt bleibt geschlossen).

Workbench lässt dich versandte Rechnungen ändern, warnt aber. Die
Warnungen sind als Hilfe gemeint: Wenn die geänderte Rechnung von Anfang
an richtig gewesen wäre, wähle «Warnungen ignorieren». Vorsicht, wenn die
Rechnung schon bezahlt wurde oder bei der Buchhaltung angekommen ist.
Nur Owner (z.B. beim Übergeben von Rechnungen, wenn jemand
geht), den Status, «Geschlossen am», die Zahlungsnotiz oder die
Fremdkosten zu ändern, warnt nicht.
Rechnungen am oder vor dem Einfrierdatum sind eingefroren:
Nur noch ihr Status und wenige Felder lassen sich ändern. Bezahlte lassen
sich wieder auf versandt setzen, wenn ihnen keine Zahlung mehr zugewiesen ist.

## Stapelrechnungen

«Zahlungen» → «Stapelrechnungen» erstellt periodisch (jährlich,
quartalsweise, monatlich oder wöchentlich) Fixbetragsrechnungen, einige
Tage bevor die jeweilige Periode beginnt. Die Perioden wiederholen sich
ab dem Startdatum: Eine Stapelrechnung ab dem 31. Januar umfasst den
31. Januar bis 28. Februar, den 1. bis 30. März, den 31. März bis
30. April und so weiter. Sobald Rechnungen erstellt wurden, lassen sich
Startdatum und Periodizität nicht mehr ändern; beende die Stapelrechnung
dafür und kopiere sie (die Kopie behält die Site, die Art, wie ihre
Rechnungen verschickt werden, und ob sie Projekte erstellt). Eine beendete Stapelrechnung zu
reaktivieren oder Rechnungen mehr Tage vor ihrer Periode zu erstellen
warnt, wenn dadurch die Rechnungen mehrerer Perioden auf einmal
entstehen, ebenso Stapelrechnungen, deren erste Periode schon vorbei ist.
Das Enddatum hebt die automatische Verlängerung auf: Die Periode, die an
diesem Tag läuft, wird noch ganz verrechnet, keine spätere.
Rechnungen entstehen im Voraus: Eine Stapelrechnung zu beenden oder ihre
Beträge, die Kundschaft oder den Kontakt zu ändern warnt vor den schon
erstellten Rechnungen späterer Perioden; ändere, storniere oder lösche sie
auch. Die Kundschaft zu ändern warnt auch, solange Empfänger:in oder
Postadresse noch zur bisherigen Kundschaft gehören. Owner zu ändern bietet
an, auch Owner der Rechnungen in Vorbereitung zu ändern (sonst behalten sie
ihre, eine Warnung). Neue Rechnungen werden in
Vorbereitung erstellt, als versendet markiert oder automatisch
verschickt (die Liste filtert danach); Owner erhält eine Mail (die Personen mit Buchhaltung, wenn Owner nicht mehr da ist, die Admins, solange niemand Buchhaltung hat; ihr Mail bittet sie, jemandem Buchhaltung zu geben). «Rechnungen erstellen» erstellt sie sofort:
Es schlägt so viele vor, wie fällig sind, und nimmt auch mehr, z.B. die zwölf
einer monatlichen Stapelrechnung für ein ganzes Jahr, ohne dass sich ändert, wann
Rechnungen sonst erstellt werden. Sie sind wie alle neuen Rechnungen datiert,
fällig und werden gleich verschickt; der Dialog sagt, was er erstellt und wie
viele Mails er verschickt, wenn es nicht die fälligen sind. Es und der tägliche
Lauf erstellen jede Periode einmal, auch wenn sie gleichzeitig laufen, der
tägliche Lauf fährt mit der Periode danach weiter. Im Voraus erstellte Rechnungen
in Vorbereitung erscheinen erst ab dem Tag im Aufräumen, an dem sie sonst
erstellt worden wären. Eine Rechnung, deren Mail sich nicht verschicken lässt, bleibt in Vorbereitung, das Mail an Owner und die Meldung nach «Rechnungen erstellen» sagen weshalb; verschicke sie von der Rechnung aus, die Empfänger:in, Betreff und Text der Stapelrechnung vorschlägt. Rechnungen sind auf den Beginn ihrer Periode datiert und 15 Tage später fällig, auch wenn sie von Hand verschickt werden: Sie am 15. Tag der Periode oder später als versendet zu markieren oder zu verschicken warnt, sie wären sofort überfällig; ebenso die Warnung vor den Rechnungen mehrerer Perioden für jene vergangener Perioden. Rechnungen erhalten den MwSt-Satz ihrer Leistungsperiode, auch wenn sie vor einer Änderung des Satzes erstellt oder wegen des Einfrierdatums später datiert werden. Ändert der Satz während der Periode, gilt der höhere Satz für die ganze Rechnung. Die Stapelrechnung zeigt die
Mail, die sie verschickt, mit Platzhaltern für die Werte jeder Rechnung. Solange es der Vorschlag ist, folgt es Owner, Kontakt, Kund:in und Titel; ein von Dir geändertes Mail bleibt, mit einer Warnung, falls es noch die bisherigen enthält und automatisch verschickt wird. Sie behält das Mail, wenn sich Anrede oder Du/Sie des Kontakts ändern: «Neu vorschlagen» unter dem Text schlägt es für Empfänger:in und Kontakt im Formular neu vor. Mit «Projekt
erstellen?» erhält jede Rechnung ihr eigenes Wartungsprojekt und ist eine
Anzahlung darauf, die beim Verrechnen der dort erfassten Arbeit
abgezogen wird. Auf dem Projekt kann bis zum Ende der Leistungsperiode
erfasst werden («Erfassen bis», siehe [Projekte](projects.de.md)). Die Rechnungen verlinken ihre Stapelrechnung, die sie
auflistet.

## Zahlungen und Zahlungserinnerungen

Mit Zugriff auf die Buchhaltung:

- **Zahlungseingänge**: «Kontoauszug hochladen» liest den Auszug der Bank
  ein, «Zahlungseingänge zuweisen» weist jede Zahlung der versandten
  Rechnung mit demselben Total zu und markiert sie damit als bezahlt
  (nicht Gutschriften, die zahlen wir). Eine Zahlung, die (in ihrem
  Formular) einer von Hand als bezahlt markierten Rechnung zugewiesen
  wird, setzt deren Zahlungsdatum ebenfalls auf die Valuta und ergänzt
  den Zahlungsvermerk. Eine Zahlung pro Rechnung: Weicht
  eine Zahlung vom Total der Rechnung ab, warnt Workbench, ebenso beim
  Entfernen der Rechnung von einer Zahlung (die Rechnung bleibt
  bezahlt), und beim Ändern des Status einer bezahlten Rechnung mit
  Zahlung (sie wäre überfällig und erhielte Zahlungserinnerungen).
  Zahlungen, die zu keiner Rechnung gehören, erhalten eine
  Notiz. Löschen lassen sich nur pendente Zahlungen (ohne Rechnung und
  Notiz), etwa irrtümlich erfasste oder auf das falsche Konto hochgeladene;
  Zahlungen eines Auszugs kommen mit dem nächsten Upload, der sie enthält,
  zurück.
- **Zahlungserinnerungen** führt Rechnungen auf, die seit 15 Tagen oder
  länger fällig sind, nach Kundschaft, und erstellt oder verschickt die
  Erinnerung. «Zahlungserinnerungen aufschieben» bei einer Rechnung
  schiebt sie bis zu 60 Tage auf. Die Seite «Aufräumen» führt überfällige
  Rechnungen auf, deren Erinnerung sich nicht mailen lässt: ohne Kontakt
  oder ohne Emailadresse (Kontakt, Kreditoren, Organisation), aber keine,
  deren Erinnerungen aufgeschoben sind. Gutschriften und Rechnungen, deren
  Total durch Anzahlungen gedeckt ist, erhalten keine Erinnerungen. Jeden
  Dienstag führt ein Mail die Kontakte mit Rechnungen auf, an die in den
  letzten 30 Tagen nicht erinnert wurde, mit dem Total aller ihrer
  überfälligen Rechnungen, und nennt die Anzahl der noch nicht zugewiesenen
  Zahlungen.

Die definierten Suchen der Liste finden Rechnungen, die einen Blick wert
sind: seit mehr als zwei Wochen überfällige, solche mit aufgeschobenen
Erinnerungen, mehr als 31 Tage nach dem Rechnungsdatum fällige, versendete
mit einem Rechnungsdatum in der Zukunft, seit mehr als 30 Tagen in
Vorbereitung stehende und Anzahlungen offener Projekte, die noch keine
Rechnung abzieht (ohne jene von Stapelrechnungen mit eigenem Projekt).

Wie Rechnungen beginnen: siehe [Offerten](offers.de.md).
