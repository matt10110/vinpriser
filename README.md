# vinpriser

Daglig tilbudsvagt for Matt. En Raspberry Pi henter kl. 06:15 tilbud hos Supervin, Jysk Vin,
Uhrskov Vine, Laudrup Vin, Theis Vin, Philipson Wine og Løgismose, fører prishistorik og skubber resultatet hertil. En planlagt
Claude-opgave læser `candidates.json` hver morgen og skriver kun, når der er et reelt kup.

## Hvad overvåges
| Gruppe | Prisloft (1–3 fl.) |
|---|---|
| Bourgogne (Pinot Noir, Chardonnay, Aligoté) | 350 kr. |
| Tysk Riesling | 250 kr. |
| Tysk Spätburgunder (Pinot Noir) | 250 kr. |
| Piemonte/Nebbiolo | 250 kr. |
| Etna | 250 kr. |
| Jura | 250 kr. |
| Bierzo/Galicien (Mencía, Godello m.fl.) | 250 kr. |
| Loire, Beaujolais og Alsace (kun kandidater anbefalet af René Langdahl) | 250 kr. |

Kilder: Supervins vine på tilbud, Jysk Vins `/vintilbud` (druefiltre), Uhrskovs Bourgogne (rød/hvid),
Nebbiolo, tysk hvidvin og outlet, Laudrups tilbudsliste, Theis Vins tilbudsliste og kategorierne Bourgogne,
Piemonte, tysk hvidvin og Spanien (alle sider), Philipson Wines tilbud, Bourgogne, Piemonte, Tyskland og Jura
(kun første side: robots.txt spærrer sidenummeret) og Løgismoses Bourgogne (sidens egen "Vis flere"-knap).
Vinova hentes som hele sortimentet på én side, Bichel kun som udvalgte producentsider (`BICHEL_PRODUCERS`).
Viser en af dem et bot-tjek, springes butikken over den dag; tjekket forsøges ikke omgået.
Adresser, som butikkens robots.txt spærrer, hentes ikke.

Nye butikker giver først prisfald efter 14 dages historik og først `billigst_dk` efter 7 dage.

## Hvornår er noget en kandidat (`watch.py`)
- **fald**: prisen ved 1–3 fl. er mindst 15 % under vinens egen tidsvægtede 60-dages pris i butikken
  (kræver 14 dages historik), og under prisloftet.
- **fald_6**: 6-flaskeprisen er mindst 20 % under vinens egen 60-dages 6-pris.
- **ny**: ny vin på listen med mindst 30 % angivet rabat ved 1–3 fl., og mindst 10 point mere end
  butikkens sædvanlige rabat (butikkens ankre tæller ikke). Først efter 7 dages overvågning.
- **ny_6**: ny vin kun med 6-pris: mindst 45 % og 15 point over butikkens sædvane. Højst 8 nye pr. dag.
- **billigst_dk**: prisen ved 1–3 fl. er mindst 15 % under den laveste nuværende pris for samme vin og
  årgang i en anden overvåget butik. Navnene matches forsigtigt (samme årgang, og producent/mark/cuvée skal
  gå igen i begge navne); Claude tjekker hvert match. Højst 8 pr. dag.
- Samme vin meldes kun igen, hvis prisen falder yderligere 5 %.
- Fejler en kilde, eller giver den under halvt så mange vine som dagen før, røres dens historik ikke.

## Filer
- `scrape.py` – henter siderne i headless Chromium (med sandbox) og gemmer JSON i `snapshots/<dato>/`
- `watch.py` – prishistorik i `state/` og dagens kandidater i `snapshots/<dato>/candidates.json`
- `run.sh` – kører begge, rydder snapshots ældre end 30 dage ud af mappen (de ligger i git-historikken),
  committer og pusher. Kaldes af cron.
- `setup.sh` – engangsopsætning på Pi'en (venv, Chromium, cron)

Ingen automatisk `git pull` på Pi'en: ny kode køres kun, når den er læst og hentet manuelt.
Stop det hele med `crontab -e` (fjern linjen), slet deploy-nøglen under Settings → Deploy keys
og slet `~/.ssh/vinpriser` på Pi'en.
