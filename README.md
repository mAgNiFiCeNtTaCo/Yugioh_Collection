# Yu-Gi-Oh! Collection

An app for one collector's Yu-Gi-Oh! TCG cards. It runs on your own Windows PC in a window of its own.
You photograph or search a card, confirm which printing it is, and the app keeps your collection, what you
paid, what you sold, and a price estimate that always says where each number came from.

Yu-Gi-Oh! only. Your collection, photos and costs stay on your PC.

For day-to-day use, read [HOW_TO_USE.md](HOW_TO_USE.md). This page covers installing, starting and backing up.

## What it does

- **Add cards** from a photo (PC camera, a picture file, or your iPhone), or by searching a name or set code.
  The scanner suggests the card and set code; you confirm rarity, edition, condition, language and quantity.
  Rarity choices are limited to the rarities that set code was really printed in.
- **Collection** you can search, filter and sort. Edit, delete with undo, merge duplicates, and keep named
  lists (Binder, Deck, For sale, Whatnot stock, Graded, or your own). Every change is logged with its date.
- **Costs and sales**: price paid, grading fee, grading shipping, insurance, gain or loss. Sold cards stay
  as history with price, date and platform.
- **Prices** per exact printing, with a best estimate, a low-to-high range, a confidence label, and every
  source's own number and date. A card with no data says "no price data". It is never shown as $0.
- **Collection value** over time, per list, with gainers, losers and optional alerts (price moves, banlist).
- **CSV export** for insurance, taxes and listing; **CSV import** with a preview first; `.ydk` deck import.
- **Backups**: one a day by itself while the app is open, one click to a folder you choose, and restore.

## Where the data comes from

| Data | Source | Notes |
|---|---|---|
| Cards, sets, printings, pictures | [YGOPRODeck API](https://ygoprodeck.com/api-guide/) | Pictures are downloaded once and kept on your PC |
| TCGplayer prices | [TCGCSV](https://tcgcsv.com/) | Updated once a day; this is TCGplayer's market price, not sold listings |
| Photo of the exact printing | TCGplayer's picture server (`tcgplayer-cdn.tcgplayer.com`) | One photo per card you own or are looking at, at most one request every 2 seconds, kept on your PC only. A switch in Settings turns it off. Read the paragraph under this table before you use it |
| Japanese / Asian-English set numbers | [YAML Yugi](https://github.com/DawnbrandBots/yaml-yugi) | Looked up per card when you ask |
| Banlist | [EDOPro lists](https://github.com/ProjectIgnis/LFLists) | |
| Exchange rates | [Frankfurter](https://frankfurter.dev/) (European Central Bank) | The rate's date is shown |
| Your own numbers | Prices you type in, your TCGplayer seller export, your own Whatnot sales | The last two are off until you turn them on in Settings |
| PriceCharting (optional, paid) | Their API with your own key | Off unless you add a key |

The app never reads ebay.com or Konami's sites, and never reads tcgplayer.com's pages, search, prices or
API, because their terms do not allow it. For eBay it only opens the sold-listings search in your browser
so you can look yourself. The one thing it fetches from TCGplayer is the stock photo of a printing, as the
table says: that was the owner's own decision for their own copy, and nobody has confirmed that TCGplayer
allows it. The photos are never part of this repository.

## Install (Windows 10 or 11)

### The easy way: the installer

1. Open the project's [Releases page](https://github.com/mAgNiFiCeNtTaCo/Yugioh_Collection/releases) and
   download `YugiohCollection-Setup-<version>.exe` (about 25 MB).
2. Run it. It installs for your Windows user only, so it does not ask for an administrator password. It
   brings its own Python; nothing else on the PC changes.
3. Leave "Download the card scanner too (about 1 GB)" ticked if you want to scan cards from photos. You can
   also add the scanner later.
4. When the app opens, the **Getting Started** screen downloads the card list and prices, the card pictures
   (about 3 GB, 45 to 90 minutes), the scanner and its picture index. Press **Download everything** and keep
   using the app meanwhile. If you close the app, it carries on the next time it opens. You can open the
   screen again from the Backups and Settings tab.

The installer is not signed, so Windows may show a blue box: "Windows protected your PC". Press
**More info**, then **Run anyway**. If you would rather not run an installer, download
`YugiohCollection-<version>-portable.zip` from the same page instead, unzip it anywhere (a USB drive works)
and double-click **Start Yu-Gi-Oh! Collection**. The zip copy keeps its data in a `data` folder next to it.

Uninstalling (Settings, Apps, Yu-Gi-Oh! Collection) removes the program and leaves your collection, photos
and backups in the data folder. Install again and everything is still there.

### From the source

1. Install [Python 3.14](https://www.python.org/downloads/) (tick "Add python.exe to PATH").
2. Download this project and open a terminal in its folder.
3. Make the project's own Python environment and install the scanner's packages:

   ```
   py -3.14 -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   The scanner packages are large (PyTorch). You can skip the second line: the app then works without
   scanning, and you add cards by search. In that case install the window part on its own with
   `.venv\Scripts\python.exe -m pip install pywebview`; without it the app opens as a Microsoft Edge
   window instead.
4. Download the card list, prices and pictures (about 3 GB of pictures, 45 to 90 minutes, once):

   ```
   .venv\Scripts\python.exe tools\sync.py
   ```

   It can be stopped and started again; it carries on where it stopped.
5. Build the scanner's picture index (about 10 minutes with a graphics card, longer without):

   ```
   .venv\Scripts\python.exe tools\build_index.py
   ```
6. Put the app on the Desktop and in the Start menu:

   ```
   .venv\Scripts\python.exe tools\make_shortcut.py
   ```

   Run it again if a shortcut goes missing. `tools\make_shortcut.py --remove` takes both away.

## Start it

Double-click **Yu-Gi-Oh! Collection** on the Desktop (or open it from the Start menu). The app opens in its
own window. When the app was not running yet, the window shows "Starting..." for a few seconds. Opening it
again while the window is open brings that window to the front.

Closing the window closes only the window. The app keeps running in the background, so the iPhone page,
the daily price refresh and the backups keep working. To stop everything, open **Stop Yu-Gi-Oh! Collection**
from the Start menu (installer), double-click **Stop Yu-Gi-Oh! Collection** in the zip's folder, or, in a
copy from the source, run `.venv\Scripts\pythonw.exe launch.pyw --stop`. Everything is saved.

If you prefer your browser, run `.venv\Scripts\pythonw.exe launch.pyw --browser`. The page is at
`http://127.0.0.1:5680/`, and only this PC can reach that address. Links to other sites, such as eBay's
sold listings, always open in your browser.

If the app's window cannot start, the app opens as a Microsoft Edge window, and if that cannot start either,
in your browser. `server.log` in the data folder says which was used and why.

Prices refresh by themselves once a day while the app is running, and whenever you press Refresh prices.

## Use your iPhone as the camera (optional)

The phone page works over [Tailscale](https://tailscale.com/), a free private network between your own
devices. Nothing is opened to the internet.

1. Install Tailscale on the PC and the iPhone and sign in to the same account on both.
2. Run `.venv\Scripts\python.exe tools\phone_setup.py --print-commands` and run the one command it prints.
3. In the app on the PC, open the Backups and Settings tab, find Phone scanning, and press New PIN. Open
   the address shown there in Safari on the iPhone, enter the PIN, and add the page to your home screen.

## Your data and backups

Everything lives in `%LOCALAPPDATA%\Yugioh_Collection\data`: the database, your scan photos, the card
pictures, and the backups folder. The zip copy keeps the same things in the `data` folder next to it
instead.

- The app makes a backup once a day while it is open (it checks when it starts and every hour), and
  before every import and every restore.
- It keeps the newest 14 daily and manual backups, plus the newest 5 copies made before an import and the
  newest 5 made before a restore. Older ones are deleted.
- On the Backups and Settings tab, under Backups: **Back up now**, choose a second folder (a USB drive or
  a synced folder), and restore.
- A backup holds your collection and your photos. It does not hold keys or the phone PIN, and it does not
  hold the card pictures, which can be downloaded again.

## Tests

```
.venv\Scripts\python.exe -m unittest discover -s tests
```

The tests use made-up cards and temporary folders. They never touch your collection or the network.

## What it cannot do

- It cannot prove a card is real. You can flag a card as a suspected fake or proxy yourself.
- It does not pick the rarity for you. Look-alike rarities need your eyes; the app shows a guide.
- It has no sold-listing data from eBay or TCGplayer. No lawful source offers it for free. A card with
  only an asking price gets no value.
- Japanese (OCG) cards have no automatic price source yet. You can type in prices you saw.

## Licence

The code is under the MIT licence: see [LICENSE](LICENSE). It covers the code only. Card data, prices and
pictures belong to their sources and are downloaded by each user under those sources' own terms.

## Notes not included

Code comments mention `CONTRACT.md` (the design rulebook) and `research/` notes. They were written while
building the app, describe the author's own PC and setup, and are not part of the public copy.

## Credits

Yu-Gi-Oh! is a trademark of Konami. This project is not affiliated with or endorsed by Konami, TCGplayer,
YGOPRODeck or any other source named above. No card artwork is included in this repository. The card
finder in `ygocol/scan/detect.py` is adapted from MIT-licensed code; the notice is kept in the file.
The app's window uses [pywebview](https://pywebview.flowrl.com/) (BSD 3-Clause licence) with pythonnet (MIT),
and Microsoft Edge WebView2, which comes with Windows. The app icon in `assets/` is drawn by this project.
