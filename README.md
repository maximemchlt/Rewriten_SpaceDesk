# Pseudospacedesk

The purpose of this repository is to have a safe "SpaceDesk" application

Utilise une tablette Android comme **second écran par câble USB**,
façon spacedesk : écran étendu, tactile multi-points et stylet avec pression.

```
PC (Windows)                                         Tablette (Chrome)
┌───────────────────────────────┐   câble USB    ┌──────────────────────┐
│ écran virtuel (pilote Parsec) │   adb reverse  │ page web plein écran │
│ capture DXGI → tuiles JPEG ───┼───────────────►│ affiche l'image      │
│ injection tactile/stylet ◄────┼────────────────┼─ doigts / stylet     │
└───────────────────────────────┘                └──────────────────────┘
```

Seul ce qui change à l'écran est envoyé. Quand une zone ne bouge plus, elle est renvoyée en haute
qualité pour que le texte soit net.

## Première installation (une seule fois)

1. **Sur la tablette, active le débogage USB** :
   - Paramètres › À propos de la tablette › touche **7 fois** « Numéro de build » (« Version de HyperOS » chez Xiaomi) ;
   - Paramètres › Paramètres supplémentaires › Options pour les développeurs › active **Débogage USB**.
2. **Sur le PC**, double-clique sur **`Pseudospacedesk.bat`**.
3. Dans la fenêtre de l'app :
   - clique sur **« Installer ADB »**. Le programme télécharge les outils Android officiels de Google
     (~8 Mo) dans le dossier `tools`. Rien n'est installé dans Windows ;
   - clique sur **« Installer le pilote »**. Le programme installe le pilote d'écran virtuel *Parsec
     Virtual Display* (~0,5 Mo) et Windows demande une autorisation administrateur. Sans ce pilote,
     l'app fonctionne quand même, mais en **miroir** (copie de l'écran du PC).
4. **Branche la tablette** et accepte la demande « Autoriser le débogage USB ? » (coche « Toujours
   autoriser »).

## Utilisation

- Lance `Pseudospacedesk.bat`. L'app démarre toute seule.
- Branche la tablette. Chrome s'ouvre automatiquement dessus. Touche **« Afficher l'écran du PC »**.
- L'écran virtuel apparaît dans Windows **à droite** de l'écran du portable. Fais glisser tes fenêtres
  dessus.
- Le **petit onglet sur le bord gauche** de la tablette ouvre le menu :
  - **Écran tactile** : comme un vrai écran tactile Windows. Toucher = clic, glisser = défiler,
    appui long = clic droit, pincer = zoom.
  - **Souris** : toucher = clic, glisser = glisser-déposer, deux doigts = molette, appui long = clic droit.
  - Plein écran, rafraîchir l'image, statistiques.
- Le **stylet** agit comme un stylet Windows, avec la pression et l'inclinaison. Ça marche dans
  OneNote, Krita, Photoshop, etc.
- Fermer la fenêtre de l'app retire l'écran virtuel. Même si l'app plante, le pilote retire l'écran
  au bout d'une seconde.

## Réglages (fenêtre du PC)

| Réglage | Conseil |
|---|---|
| Résolution | **1920 × 1200** : bon compromis. **2560 × 1600** : très net mais moins fluide. **1280 × 800** : le plus fluide. |
| Position | De quel côté de l'écran du PC se trouve la tablette. |
| Taille du texte | Échelle Windows de l'écran virtuel. Avec « Auto » : 125 % en 1920 × 1200, 175 % en 2560 × 1600. |
| Qualité | **Équilibrée** par défaut. **Nette** : texte parfait, plus lourd. **Rapide** : vidéos et animations. |
| Fluidité | 30 ou 60 images/s maximum. |

## Dépannage

- **« Aucune tablette détectée »** : vérifie que le câble transporte des données (pas seulement la
  charge) et que le débogage USB est activé. Débranche puis rebranche le câble.
- **Chrome ne s'ouvre pas tout seul** : clique sur « Ouvrir l'affichage sur la tablette », ou tape
  `localhost:8765` dans Chrome sur la tablette (l'adresse ne marche qu'avec le câble branché et
  l'app lancée).
- **Image saccadée** : baisse la résolution, ou choisis la qualité « Rapide ».
- **Le tactile ne marche pas sur une fenêtre** : c'est le cas des fenêtres lancées en administrateur
  (Gestionnaire des tâches…). C'est une protection de Windows.
- **Problème** : lance `Pseudospacedesk (depannage).bat` pour voir le journal, ou ouvre
  `pseudospacedesk.log`.
- **Désinstaller le pilote** : Paramètres Windows › Applications › « Parsec Virtual Display Driver ».

## Sécurité

Le serveur n'écoute que sur `127.0.0.1` : il n'est **pas** joignable depuis le réseau, seulement par
le tunnel USB d'ADB. Les connexions venant d'une autre page web sont refusées : un site ouvert sur
le PC ne peut donc ni voir ton écran ni piloter la souris.

## Fichiers

```
Pseudospacedesk.bat              lanceur (sans console)
Pseudospacedesk (depannage).bat  lanceur avec journal
app/main.py        interface Windows (tkinter)
app/core.py        orchestration
app/capture.py     capture DXGI Desktop Duplication (+ repli GDI) et curseur
app/encoder.py     tuiles modifiées → JPEG en parallèle, affinage
app/injector.py    tactile / stylet / souris (InjectSyntheticPointerInput)
app/vdd.py         pilotage du pilote d'écran virtuel Parsec (protocole de nomi-san/parsec-vdd)
app/adb.py         détection de la tablette, adb reverse, ouverture de Chrome
app/server.py      mini serveur HTTP + WebSocket
app/web/           page affichée sur la tablette
tools/             ADB et l'installeur du pilote, une fois téléchargés
config.json        tes réglages (créé automatiquement)
```

Dépendances : Windows 10/11, Python 3.12+ et `pip install numpy Pillow`.
