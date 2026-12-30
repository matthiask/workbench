# Kontakte

«Kontakte» enthält Personen, Organisationen und Gruppen. Die Kundschaft
ist immer eine Organisation; für eine Privatperson erstellst du eine
Organisation und setzt «ist Privatperson», was ihren Namen in Adressen
weglässt. <kbd>Ctrl-Shift-C</kbd> springt zu einer Person.

## Organisationen und Personen

- Die **zentrale Emailadresse** (z.B. info@) und die **Telefonnummer**
  (der Empfang) einer Organisation gehören zur Organisation; ihre
  Personen zeigen sie ebenfalls an, sie lassen sich nicht bei den
  Personen erfassen. Sie bei der Organisation zu setzen, entfernt die
  Kopien bei ihren Personen (die API und `wb` führen sie auf). Die
  Emailadresse Kreditoren wird bei den Personen nicht angezeigt, sie darf
  auch die Adresse einer von ihnen sein. Personen
  ohne eigene Emailadresse oder
  Telefonnummer sind über die zentralen erreichbar: die Kontakte von Sites
  und Servern, die vCard und der XLSX-Export verwenden sie, und solchen
  Personen fehlt keine Emailadresse.
- Telefonnummern, Emailadressen und Postadressen einer Person lassen sich
  hinzufügen, sobald die Person gespeichert ist. «Von Kolleg:in
  übernehmen» übernimmt die Adresse einer Kolleg:in. Adressen eines Typs wie
  «Privat», «Zuhause» oder «Home» sind privat (auf der Seite der Person
  markiert): Sie lassen die Organisation weg und sind keine Adressen der
  Organisation (übernehmen, eine Adresse für ihre Personen ändern). Eine Emailadresse, die schon eine
  andere Person oder eine andere Organisation (als zentrale Adresse
  oder für die Kreditoren) verwendet, gibt eine Warnung; eine Person hat jede Emailadresse und
  Telefonnummer nur einmal.
- Die **erste** Telefonnummer, Emailadresse und Postadresse ist die
  primäre: Sie wird für Mailings und Integrationen verwendet. Ziehe die
  Angaben in die gewünschte Reihenfolge (oder verschiebe sie mit den
  Pfeiltasten auf dem Griff); neue kommen ans Ende.
- Die Suche findet Personen auch über ihre Organisation, ihre Funktion
  und ihre Angaben, Organisationen über ihre zentrale Telefonnummer und
  ihre Emailadressen (auch die «Emailadresse Kreditoren») und ihre
  Notizen.
  Telefonnummern werden gefunden, wie auch immer sie geschrieben sind
  (+41 79 555 12 34, 079 555 12 34), und über ihre ersten Ziffern. Umlaute lassen sich auch als ae, oe und ue eingeben
  (Mueller findet Müller), ß als ss. Auch kurze Wörter wie «Die» oder
  «An» (von Andreas) und Namen in anderen Schriften (z.B. Kyrillisch)
  werden gefunden.
- Die **Funktion** (z.B. Leiterin Kommunikation) gehört zur Person, nicht
  in die Adresse: Adressen werden ohne sie gedruckt.
- Adressen werden in der Reihenfolge der Post gedruckt: der
  **Adresszusatz** (c/o, eine Abteilung, ein Gebäude) über der Strasse,
  das **Postfach** darunter. Strasse und Postfach sind optional,
  manche kleine Organisationen haben nur Postleitzahl und Ort. «Übersteuern» ersetzt die ganze Adresse, samt Organisation und
  Name; verwende es nur, wenn die Felder die Adresse nicht abbilden.
- Wenn eine Organisation umzieht, ändert «Ändern» bei einer ihrer
  Adressen sie für die ausgewählten Personen auf einmal.
- Wenn jemand die Stelle wechselt und Projekte, Geschäfte oder Rechnungen
  hat, archiviere die Person und erstelle bei der neuen Organisation eine
  neue, statt die Organisation zu ändern.

## Gruppen

Gruppen fassen Kontakte zusammen, z.B. für Mailings. Gruppen, die **für
Organisationen gelten** (z.B. Branchen), gehören zur Organisation: Diese
Gruppe bei einer Person anzuhaken, fügt die ganze Organisation hinzu.
Angepinnte Gruppen stehen zuoberst. «Fehlende oder unvollständige
Postadresse» findet die Personen, die noch keinen Brief bekommen können,
auch jene, deren Adresse nicht sauber gedruckt wird (Zeilenumbrüche in
Feldern, Platzhalter wie «-» statt einer Strasse, eine ganze Adresse im
Namen der Organisation, ein Adresszusatz, der die Organisation
wiederholt); prüfe die Gruppe vor einem Versand. Die nach einer Gruppe
gefilterte Personenliste exportiert die Personen als XLSX oder vCards.
Das XLSX enthält die vollständige Postadresse in einer Zelle, wie sie
auf Rechnungen steht, bereit für Briefe und Etiketten; die einzelnen
Adressfelder folgen zum Sortieren und Filtern.

## Duplikate, Archivieren, Löschen

- **Führe** Duplikate **zusammen**, statt sie zu löschen: «Mit anderer
  Person zusammenführen» (oder Organisation) verschiebt Projekte,
  Geschäfte, Rechnungen, Kontaktangaben und Gruppen zum behaltenen
  Kontakt. Die Angaben der behaltenen Person bleiben vorne, die
  verschobenen folgen; die zentralen Angaben der Organisation gehen nicht
  an ihre Personen. Bemerkungen werden zusammengefügt, abweichende
  zentrale Angaben des Duplikats (E-Mail-Adressen, Telefonnummer,
  Rechnungsadresse) kommen in die Bemerkungen. Hat die behaltene Person
  keine Organisation, erhält sie die des Duplikats. Beim Zusammenführen einer
  Person einer anderen Organisation warnt Workbench vor ihren
  Geschäftsadressen, die zu Adressen der behaltenen Organisation würden.
  Beim Zusammenführen einer Organisation warnt Workbench vor laufenden
  Stapelrechnungen mit ihrem Namen in der Postadresse: Sie behalten sie.
  «Mögliche Duplikate» auf den Listen und bei Personen findet
  Kandidaten.
- **Archiviere** Kontakte, die nicht mehr gebraucht werden: Sie bleiben
  mit ihrer Geschichte erhalten, werden aber für neue Projekte, Geschäfte
  und Rechnungen nicht mehr angeboten. Die Suche (als archiviert
  markiert, nach den aktiven) und die Filter der Listen (z.B. der Kunde
  bei Projekten) finden sie weiterhin. Werden sie wieder als Kunde oder
  Kontakt, Kontakt einer Site oder für Kundenarbeit («Erbracht von») verwendet (auch
  über die API), sind sie nicht mehr archiviert, ebenso Kunde und Kontakt
  eines wieder geöffneten Projekts oder Geschäfts, einer nicht mehr
  archivierten Site (ihre Kontakte für Störungen) oder einer
  Stapelrechnung, die wieder läuft.
  Beim Archivieren einer
  Organisation werden auch ihre Personen archiviert; Workbench warnt
  davor sowie vor ihren offenen Projekten, Geschäften und Rechnungen, ihrer
  Kundenarbeit auf offenen Projekten, ihren aktiven Sites und laufenden
  Stapelrechnungen sowie vor ihren Personen, die Kontaktperson offener
  Projekte, Geschäfte und Rechnungen oder laufender Stapelrechnungen
  anderer Kundschaft sind; wird
  ihre letzte Person archiviert (oder zu einer anderen Organisation
  verschoben, mit einer Person einer anderen Organisation
  zusammengeführt oder gelöscht), wird auch die Organisation archiviert,
  ausser sie hat offene Projekte oder Geschäfte, Kundenarbeit auf offenen
  Projekten, aktive Sites, laufende Stapelrechnungen oder offene Rechnungen
  (in Vorbereitung oder versendet). Wird eine Organisation mit solchen oder mit aktiven
  Personen mit einer archivierten zusammengeführt, ist diese nicht mehr
  archiviert, ebenso Personen, die Kontaktperson offener Projekte,
  Geschäfte oder Rechnungen oder laufender Stapelrechnungen sind.
  Workbench warnt, wenn die letzte Kontaktperson für
  Störungen einer aktiven Site archiviert wird, auch mit ihrer
  Organisation, und wenn die Kontaktperson offener Projekte, Geschäfte
  oder Rechnungen oder laufender Stapelrechnungen archiviert wird.
- Kontakte, die fünf Jahre nicht verwendet wurden, werden automatisch
  archiviert, ausser Personen in aktiven Gruppen (offene Rechnungen und solche in Vorbereitung behalten sie, egal wie alt
  sie sind; Änderungen zählen, wenn Mitarbeiter:innen sie gemacht haben,
  nicht jene von Updates von Workbench oder seinen nächtlichen Aufgaben).
  Ebenso jene, deren Hauptkontakt vor zehn Jahren gegangen ist und
  anonymisiert wird, ausser Kontakte, die noch verwendet werden, wie beim
  Archivieren von Hand (offene Projekte, Geschäfte oder Rechnungen, laufende
  Stapelrechnungen, aktive Sites, die letzten Kontaktpersonen für
  Störungen aktiver Sites, Personen aktiver Mitarbeiter:innen) und
  Organisationen mit aktiven Personen anderer.
- Organisationen mit verknüpften Einträgen (Personen, Projekte, Rechnungen
  usw.) lassen sich nicht löschen: Führe sie zusammen oder archiviere
  sie.

## Sites

Installationen, die Websites hosten, führen sie unter «Sites» (nur mit
dem Feature Hosting). Eine Site ist eine Website auf einem Server, mit
ihrer Kundschaft, weiteren Domains, der Person bei uns, die sie am besten
kennt, und einem Link zu den Zugangsdaten im Passwortmanager (nie die
Zugangsdaten selbst). Die Suche findet Sites über ihre Domains, Notizen,
Kundschaft und ihren Server, archivierte als solche markiert nach den
aktiven.

- **Kontakte** einer Site: wen wir über **Störungen und Wartungen**
  informieren und wen wir bei **IT**-Fragen wie DNS-Einträgen fragen,
  z.B. beim IT-Dienstleister der Kundschaft. Beim Zusammenführen von
  Personen wandern ihre Site-Kontakte mit; das Löschen einer Person, die
  Site-Kontakt ist, gibt eine Warnung. Erhält eine Site eine andere
  Kundschaft, warnt Workbench vor Kontakten, die bei der bisherigen
  arbeiten.
- **Stapelrechnungen** nennen ihre Site; eine Site kann mehrere
  haben (z.B. mit anderer Periodizität). «Stapelrechnung» auf der
  Site erstellt eine für sie.
- Aktive Sites ohne laufende Stapelrechnung (und ohne Grund
  dafür, z.B. einen Wartungsvertrag), ohne Kontakt für Störungen oder
  deren Owner nicht mehr da ist, stehen unter «Mit Problemen».
- Eine tägliche Mail (falls die Installation sie verschickt) sagt, ob alle
  Hostnamen der aktiven Sites antworten und wie lange ihre Zertifikate
  gültig sind. Sie listet Hostnamen ohne Antwort, solche, deren Server
  meldet, dass die Site nicht antwortet (502, 503 oder 504), und
  Zertifikate, die ungültig sind oder in weniger als zwei Wochen ablaufen.
  Andere Fehler einer Site gelten als Antwort. Ein Zertifikat für mehrere
  Hostnamen lässt sich nur erneuern, wenn alle einen DNS-Eintrag haben:
  Fehlt einer (auch für einen Hostnamen, der nur im Zertifikat steht, nicht
  in Workbench), warnt die Mail, lange bevor das Zertifikat abläuft. **Jetzt
  prüfen** auf der Seite einer Site wiederholt die Prüfung nur für diese
  Site, z.B. nach dem Beheben eines Problems.
- Ein **Server** listet die Kontakte für Störungen all seiner aktiven
  Sites mit ihren Emailadressen, zum Kopieren für eine Mail zu einem
  Wartungsfenster. Zieht eine Site um, ändert sich nur ihr Server. Seine
  Notizen sagen, wie man die Sites auf ihm auflistet (Befehl, wo
  ausführen), nie Zugangsdaten.
- Sites, die nicht mehr laufen, archivieren statt löschen, und ihre
  Stapelrechnungen beenden: Das Archivieren oder Löschen einer Site mit
  laufenden Stapelrechnungen warnt, ebenso der Wechsel zu einer anderen Kundschaft
  (die Rechnungen gehen weiter an die bisherige) und das Archivieren
  eines Servers mit aktiven Sites, das Aufheben der Archivierung einer
  Site auf einem archivierten Server oder das Entfernen der letzten
  Kontaktperson für Störungen einer aktiven Site oder das Ändern ihrer Rolle. Ein Titel, den schon eine andere Site hat, gibt
  eine Warnung: Läuft eine Site wieder, hebe stattdessen ihre Archivierung
  auf.

## Newsletter-Outreach (optional)

Wo deine Installation es eingeschaltet hat, erhält die Hauptkontaktperson
neuer Personen mit E-Mail-Adresse ein Basecamp-To-Do, ebenso für
Adressen, die bestehenden Personen hinzugefügt, bei ihnen korrigiert oder
beim Zusammenführen übernommen wurden: Das To-Do sagt, weshalb, und
nennt die E-Mails, welche die Person schon erhalten hat. Schreibe die
Grussbotschaft als ersten Kommentar und schliesse das To-Do: Workbench
sendet ihnen dann eine Willkommens-E-Mail in deinem Namen, mit deinem
Porträt, mit der Einladung zum Newsletter. Soll nichts versendet werden,
schliesse das To-Do ohne Kommentar oder lösche es. Jede Adresse erhält sie nur
einmal, auch wenn mehrere Personen sie teilen; im Namen von Personen, die
gegangen sind, wird nichts versendet, stattdessen sendet die aktuelle
Hauptkontaktperson der Person sie. Personen, die mit einer
Hauptkontaktperson erfasst werden, die gegangen ist, erhalten kein To-Do
(die API warnt, `primary-contact-left`).
