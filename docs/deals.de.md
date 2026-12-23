# Geschäfte

Geschäfte sind die Akquise-Pipeline: was zu einem Auftrag werden könnte,
wie wahrscheinlich und wann es entschieden wird. Sie brauchen Zugriff
auf Geschäfte.

## Ein Geschäft erstellen

«Geschäfte» → «+ Geschäft», oder «Neu» → «Geschäft» bei einer
Organisation, einer Person oder einem Projekt.

- **Kundschaft** und **Kontakt** (die Person bei der Kundschaft);
  **Owner** ist, wer für das Geschäft verantwortlich ist, standardmässig
  du.
- **Projekt**: das Projekt, für das das Geschäft Arbeit verkauft, falls
  es eines gibt. Ein Projekt kann mehrere Geschäfte haben, ein Geschäft
  gehört zu höchstens einem Projekt. Interne Projekte haben keine
  Geschäfte (und Projekte von Geschäften werden nicht intern); ein Projekt einer anderen Kundschaft braucht eine
  Bestätigung (z.B. eine Agentur und ihre Kundschaft).
- **Wahrscheinlichkeit**: tief, normal oder hoch. Hoch braucht das
  erwartete Entscheidungsdatum.
- **Entscheidung erwartet am**, mit Abkürzungen von einer Woche bis drei
  Monate.
- **Wert**: ein Betrag pro Werttyp (z.B. pro Art der Arbeit); der Wert
  des Geschäfts ist ihre Summe.
  Erfasse den bereinigten Umsatz, also ohne Fremdkosten: Berichte
  vergleichen ihn mit dem der Offerten.
- **Treibende Kraft**: wer beiträgt, normal oder als hauptsächlich
  treibende Kraft. Wer Owner ist, trägt immer bei. Der Bericht der
  gewonnenen Geschäfte teilt gewonnene Werte nach diesen Beiträgen auf.

## Die Pipeline

Die Liste der Geschäfte zeigt offene Geschäfte nach Wahrscheinlichkeit
und erwartetem Entscheid gruppiert: hoch in den nächsten 4 Wochen
(überfällige eingeschlossen), in den nächsten 12 Wochen, später, dann
normale und tiefe Wahrscheinlichkeit, jeweils mit ihrer Summe. Filtere
nach Beitragenden, um deine Geschäfte zu sehen. Das Abzeichen eines
Geschäfts wird orange, wenn der Entscheid überfällig ist oder es lange
offen ist. Die Startseite führt offene Geschäfte auf, zu denen du
beiträgst, ihre Offerten nicht noch einmal. Geschäfte, deren Entscheid
in mehr als vier Wochen erwartet wird, erscheinen dort erst, wenn er
näher rückt. Offene Geschäfte, deren
Projekt geschlossen ist, stehen separat: Nichts schliesst das Geschäft
dann; entscheide, ob es gewonnen oder verloren ist. Das Schliessen eines
Projekts lehnt seine offenen Geschäfte ab.

## Geschäfte und Offerten

Die Seite eines Geschäfts vergleicht die akzeptierten Offerten seines
Projekts (Umsatz bereinigt, ohne Fremdkosten) mit den Geschäften, die es
verkaufen: den akzeptierten und dem Geschäft selbst. Der Bericht der
gewonnenen Geschäfte zählt die akzeptierten Offerten eines Projekts,
soweit sie seine akzeptierten Geschäfte übersteigen; ein zu tiefer
Geschäftswert zeigt sich also dort, die Seite des Geschäfts zählt sie
gleich. Offerten mit negativem bereinigtem Umsatz (z.B. Gutschriften) zählen
nichts: Sie nehmen nicht zurück, was frühere Offerten gezählt haben. Solange ein Projekt ein
offenes Geschäft hat, warten seine akzeptierten Offerten darauf;
Workbench warnt beim Akzeptieren einer solchen Offerte, und ebenso
beim Verbinden eines Geschäfts mit einem Projekt, dessen akzeptierte
Offerten oder verrechnete Wartung separat zählen (sie verlassen ihre
Monate, auch vergangene), beim Wiedereröffnen oder Akzeptieren eines
abgelehnten Geschäfts eines solchen Projekts und beim Verschieben eines
offenen oder gewonnenen Geschäfts weg von einem Projekt, beim Ablehnen
eines offenen (auch durch das Schliessen des Projekts von Hand) oder
gewonnenen Geschäfts oder beim Löschen, wenn dessen Offerten dann separat
zählen (sie kommen in ihre Monate). Auch das Akzeptieren der ersten
Offerte eines Wartungsprojekts ohne Geschäft warnt: Die verrechnete Wartung
verlässt ihre Monate, auch vergangene, und stattdessen zählt die Offerte.
Das Projekt zeigt seine Geschäfte im Kopf der Seite.

Bis Dezember 2026 wurden Geschäfte stattdessen mit Offerten und Projekten
verbunden. Aus diesen Verbindungen wurde das Projekt des Geschäfts;
Geschäfte mit mehreren Projekten wurden in ein Geschäft pro Projekt
aufgeteilt, ihre Werte nach den akzeptierten Offerten.

## Ein Geschäft abschliessen

Die Status-Knöpfe zeigen den Status des Geschäfts. **Akzeptiert**
schliesst das Geschäft mit der Projektvergabe, **Abgelehnt** mit dem
Verlustgrund, beide an einem Datum und mit einer optionalen Notiz. Die
Offerten behalten ihren Status: Akzeptiere oder lehne sie separat ab.

Bei abgeschlossenen Geschäften ändert der Knopf ihres Status Datum, Typ
und Notiz, ohne das Geschäft wieder zu öffnen, **Offen** öffnet sie
wieder. Wechselt ein Geschäft von akzeptiert zu abgelehnt oder zurück,
gilt das heutige Datum, ausser du gibst ein anderes ein; das Ablehnen
eines gewonnenen Geschäfts warnt, es verschwindet aus den gewonnenen
Geschäften seines Monats, auch in vergangenen Monaten. Ein wieder
geöffnetes Geschäft verliert Abschlussdatum, -typ und -notiz; beim
erneuten Abschliessen schlägt Workbench das letzte Abschlussdatum vor.
Das Löschen eines gewonnenen Geschäfts warnt: Die Auswertungen zählen
es, auch in vergangenen Monaten. Lösche nur Duplikate. Auch das
Wiedereröffnen eines gewonnenen Geschäfts warnt: Bis es wieder
abgeschlossen ist, zählt es nicht, auch in vergangenen Monaten. Auch das
Ändern der Werte, der Beiträge, des Owners oder des Projekts eines
gewonnenen Geschäfts warnt, die vergangenen Monate der Auswertungen
ändern sich.
