# How to use Yu-Gi-Oh! Collection

Start the app by double-clicking **Yu-Gi-Oh! Collection** on the Desktop. It opens in its own window.
Closing the window leaves the app running for the iPhone page and the daily price refresh. Installing, the
first download and how to stop everything are in [README.md](README.md).

**Getting Started.** The first time the app opens with nothing in it, the **Getting Started** screen shows
four steps: the card list and prices, the card pictures (about 3 GB, 45 to 90 minutes), the card scanner
(optional) and the scanner's picture index. Press **Download everything**, or start or skip each step on its
own. You can keep using the app meanwhile; closing the screen or the app does not lose the work. To open it
again, press **Getting Started** on the Backups and Settings tab.

The pictures on this page use made-up cards, sets and prices, so no real card art is shown.

Along the top are six tabs: **Collection**, **Add**, **Review**, **Value**, **Import / Export**, and
**Backups and Settings**. The **Rarity guide** link is at the top right.

![The Collection tab](docs/img/collection-grid.png)

**Card art in the background.** The app puts darkened card art behind a few places: the top of a card's
page, the totals on the Value and Collection tabs, the match in Review, and the empty screens. It uses the
art of your own most valuable cards, from the pictures already on this PC; nothing extra is downloaded. Text
stays easy to read over it. To turn it off, untick **Card art in the background** under Backups and
Settings.

**The logo and the guide.** The app's logo, its window icon and the desktop shortcut use Blue-Eyes White
Dragon's art, made from the card pictures on this PC. **How to use** at the top opens this guide inside the
app. To show pictures of your own cards in it instead of the made-up ones, run
`.venv\Scripts\python.exe tools\private_guide.py` while the app is open. It only looks at your app, and the
pictures stay on this PC.

**Profiles.** Under the tabs is a row of buttons: **All cards**, then one for each of your lists. Click one
and the Collection and Value tabs show only that list, and cards you add go into it. **All cards** shows
everything again. **+ New profile** makes a new list and switches to it. The app remembers your choice
after a restart. (The **Lists** button on the Collection tab still renames or deletes them.)

Every card is in a profile. A card you add while **All cards** is picked goes into your default profile
(Backups and Settings) or, without one, the first profile in the row. Cards can move between profiles but
never out of all of them, and a profile that still holds cards cannot be deleted.

**Lowest asking price.** Under each card's price, the Collection tab shows **TCGplayer lowest ask**: the
lowest price a seller asks on TCGplayer for that printing and edition in Near Mint. Point at it to see the
day it was seen. It is what sellers ask, not what buyers paid, so it never counts toward your value.
Graded cards don't show it.

**Sorting by price.** On the Collection tab, press **Price: high to low** to see your most valuable cards
first. Cards with no price data go at the end. You can also pick **Price per copy** or **Total price** in
the sort box; the button next to it switches between **High to low** and **Low to high**.

## 1. Add a card by scanning

You can take the photo three ways:

- **iPhone**: open the phone page (set-up is in the README), tap **Take a photo**, and take the photo. It
  is ready for the next card at once, so you can go through a stack. Photos wait on the phone if the PC is
  not reachable and are sent when it is back. **Choose from your photos** sends photos you took earlier
  with the Camera app.
- **PC camera**: Add tab, choose the camera, take the photo.
- **A picture file**: Add tab, drop one or more photos on the page, or paste one.

Each photo goes to the **Review** tab. One photo can hold several cards, for example a binder page; each
card is reviewed by itself.

![The Review tab](docs/img/review.png)

On the left is your photo with the card outlined. On the right:

1. **Set code read** shows the code the scanner read off the card, and whether it read it clearly.
2. The line under it says how sure the scanner is, and why. "Confident" means two readings agree: the
   picture and the set code, or the set code and the card's printed name or number.
3. The **top matches** are shown as pictures. Click the right one, or press 1 to 5.
4. Pick the **rarity**. Only the rarities that set code was printed in are listed. The app never picks
   the rarity for you when there is more than one.
5. Set edition, condition, language, quantity and list, then press **Enter** to add the card.

**Accept all confident** adds every card the scanner is sure about that has only one possible rarity, each
as 1 copy with your usual condition and language. It asks first.

### Prices on the iPhone

The phone's **Cards** tab lists your cards with what one copy is worth, where that price came from and its
date, for example "$12.50 each" and "TCGplayer market price, 2026-12-08". Under it is TCGplayer's lowest
asking price, the same line as on the PC (not shown for graded cards). A card without a price says "no price
data". The most valuable cards come first; the **Sort** box also has Price: low to high, Name A to Z and
Newest first, and the phone remembers your choice. The list follows the profile you picked. What you paid and
your profits are never sent to the phone: they stay on the PC. Anyone holding your unlocked phone can see
these prices. If the tab asks for a restart, close the app on the PC and open it again.

### Photos that scan well

The phone's Scan screen shows these four tips with a small drawing. Tap **Hide** to fold it away.

![The photo guide on the phone](docs/img/phone-guide.png)

- Hold the phone 20 to 25 cm away, so the card fills about half the picture. Closer is worse: up close an
  iPhone switches to a softer lens and the small print comes out faint.
- Lay the card flat on a plain dark surface.
- Light from the side, flash off. A reflection over the set code is the most common problem. The set code
  is the small code under the right side of the picture, like `LOB-EN001`.
- One or two cards per photo, and let them fill the picture: empty table around them only makes the set code
  smaller. For a valuable card printed in several sets, tap **2x** in the camera so the card fills the screen;
  that doubles the size of the code.

Sleeves and toploaders are fine if there is no reflection. Take a card out of a scratched toploader.

The phone checks every photo before sending it. A good photo is sent at once. If one looks blurry, too
dark or washed out, the phone shows it with one sentence and two buttons: **Retake** and **Send anyway**.

![The phone asks about a blurry photo](docs/img/phone-blurry.png)

After the PC has read a photo, it may add its own tip, for example "Taken very close: hold the phone
further back so the card fills about half the picture."

**Close-up of the set code.** The set code is small, and on a shiny card the reader often misses it. For a
card printed with only one set code that does not matter: Review fills the code in. For a card printed in
several sets, the phone's Review shows **Close-up of the set code** when the code was not read. Take a photo
of just the code, about 10 cm away, flat, with no reflection on it. The PC reads it against that card's own
codes only and picks the right one; a code it is not sure of says "not sure: check it". The close-up is not
kept.

For the sharpest photos, take them in the iPhone's Camera app and send them with **Choose from your
photos**. Use the 2x lens from 30 to 40 cm, press and hold on the card to lock the focus, and wipe the
lens first.

### How good is the scanner?

The scanner reads the print on the card first (name, set code, the number at the bottom left, edition) and
then compares the picture. That is what lets it cope with foil cards, toploaders and a busy background.

- **Real phone photos**: 13 photos holding 14 cards, mostly foil cards in toploaders. All 14 cards were
  named correctly. The set code was right for 9 and left open for 5 (faint print on foil), never wrong.
  8 were marked confident and all 8 were right. That is one evening's photos, and the scanner was adjusted
  while looking at them, so expect new photos to do somewhat worse. Check each card in Review.
- **Computer-made test photos**: 300 against the real card data (14,686 pictures). It found 287, named
  every card it found correctly, and got the set code right for 286. Those photos are easier than real
  ones.

It never marked a wrong card as confident in either test. A scan takes about 2.5 seconds.

Known weak spots: small print on foil (the set code is left open and you pick it), Pendulum cards, and
cards held in a hand.

## 2. Fix a wrong match

- **Before adding**: in Review, click the correct picture in the top matches. If the right card is not
  among them, use the search box right there and type the name or the set code.
- **Nothing matched**: Review shows the closest matches and the search box. You can also press
  **Discard** and add the card by search on the Add tab.
- **After adding**: open the card in Collection and change it under **Edit this card**. Every change can
  be undone with the **Undo** button that appears, and is kept in the card's **Change history**. The
  history of every change is at the bottom of Backups and Settings.
- **The card is too new to be in the data**: on the Add tab choose the temporary entry and type the name,
  set code and rarity. When the set appears in the data, a banner offers to link your entry to it.

### The card's picture

Some cards have several artworks, and the picture data does not hold every one. The scanner only names an
artwork when your photo clearly matches it. The picture a card shows is, in this order:

1. the one you picked yourself;
2. the photo of that exact printing from TCGplayer, when the app has it;
3. the artwork the scanner was sure of;
4. your own photo, cut to the card and turned upright;
5. the card's first artwork.

To choose, use **Which picture is yours?** in Review or under **Edit this card**. It shows the photo of
the printing, the card's artworks, and **None of these: use my photo**.

![Which picture is yours?](docs/img/which-picture.png)

The printing photos come from TCGplayer's picture server, one card at a time, only for cards you own or
open, and are kept on your PC. A card page shows "Photo: TCGplayer" under such a photo. You can switch
them off in Backups and Settings: **Show TCGplayer's photo of the exact printing**.

![A card showing the photo of its printing](docs/img/card-printing-photo.png)

### Add a card without a photo

On the Add tab, type a name or set code, pick the card, pick its set code, then confirm.

![Confirming a card](docs/img/add-confirm.png)

Some printings exist as two different products, for example an original run and a later reprint with the
same set code and rarity. They can have very different prices, so the app asks **Which version is
yours?** and shows each one's price. Choose "Not sure yet" to decide later; the card then shows a small
"Which version?" mark in your collection.

![Which version is yours?](docs/img/add-which-version.png)

## 3. Tell look-alike rarities apart

Open the **Rarity guide** (top right), or click **Guide** next to any rarity while confirming a card. The
guide has a drawn example for each rarity and side-by-side comparisons of the ones people mix up.

![Rarity guide: side by side](docs/img/guide-pairs.png)

The short version. Tilt the card under a light and look at three things: the name, the picture, and the
rest of the card.

| If you see | It is probably |
|---|---|
| Plain name, plain picture | Common |
| Silver name, plain picture | Rare |
| Plain name, foil picture | Super Rare |
| Gold name, smooth foil picture | Ultra Rare |
| Gold name, picture you can feel with a finger | Ultimate Rare |
| Rainbow name, diagonal foil lines in the picture | Secret Rare |
| Rainbow name, foil lines in a square grid | Prismatic Secret Rare |
| Foil over the whole card, "25" watermark in the text box | Quarter Century Secret Rare |
| Foil over the whole card in a grid pattern, no watermark | Starlight Rare |
| Silver-white foil with diagonal lines | Platinum Secret Rare |
| Rough texture on the picture and the borders | Collector's Rare |

Some guide entries say "not confirmed". Those descriptions could not be checked against a source, so
treat them as a hint.

The scanner does not decide the rarity. A photo cannot show foil reliably, so the choice is yours. Because
the list only holds rarities that really exist for the set code, many cards have just one choice.

## 4. How prices are worked out

Open any card to see its price.

![A card's estimate and sources](docs/img/card-estimate.png)

The example shows a made-up euro price to show how a converted price looks.

The **best estimate** is one sentence: the estimated price, the range, how confident the app is, each
source's number with its date, what you paid, and your gain. Below it, **Every source and its own
number** lists every price the app has for that exact card, whether it was used, and why not if it was
left out.

The rules, in order:

1. **Only prices for your exact card count**: same set code, rarity, edition and language. A lot, a
   playset or another printing is left out.
2. **Sold prices count more than asking prices.** TCGplayer's market price counts as sold-based, because
   it is worked out from recent sales. If asking prices are all there is, the asking price is shown on
   its own line with its source and date and is never the value (see rule 10 for what happens then).
3. **Newer prices count more.** A price loses half its weight every 14 days. Prices older than 180 days
   are ignored unless nothing else exists, and are then marked as old.
4. **Prices far from the rest are removed** before the estimate is taken.
5. **The estimate is the middle price** of what is left, with weights, not the average. One extreme price
   cannot drag it.
6. **Condition adjusts the price** of ungraded cards: Near Mint 100%, Lightly Played 85%, Moderately
   Played 70%, Heavily Played 50%, Damaged 35%. These percentages are the app's own assumption. You can
   change them in Settings.
7. **Graded cards are priced only from graded prices** of the same grading company and grade. Without
   such a price a graded card gets the projection of rule 10 for an ungraded copy, as a floor, or else
   shows "no price data".
8. **Other currencies are converted** with the European Central Bank rate, and the rate's date is shown.
9. **Confidence** is high only when at least three prices from at least two separate sources agree and one
   is recent. One recent TCGplayer market price alone is medium. Old prices only: low.
10. **No sale of the card itself: a projected price from similar sales.** Some cards are so rare that
   TCGplayer has never recorded a sale, like most Grand Master Rares. Then the app looks at the same card
   in another rarity that does sell (for example its Starlight Rare) and at other cards that sold in BOTH
   rarities. If two Grand Master Rares sold for about 20 and 24 times their Starlight Rare, and your card's
   Starlight Rare sells for $124, your Grand Master Rare is projected at about 22 x $124 = $2,725. It needs
   at least two such sales from the last 30 days that agree within 3 times each other; a sale far off the
   rest (a $20 Grand Master Rare) is left out. The projection is never above the card's own cheapest
   TCGplayer listing. Confidence is always low, the card and the totals say **projected**, and the card
   page lists the sales it came from. For a graded card it is the price of an ungraded copy, used as a
   floor. A price you type in replaces it.

**No price data** means no allowed source has a price for that exact card and nothing similar sold. The
app does not guess, and the card adds nothing to your total.

**Your asking price.** Under **Edit this card**, **Your asking price (each)** is what you want for one copy
(for a Whatnot listing, say). The card page and the Collection tile show it as **Your ask**. It is yours,
not market data, so it never changes the value or the totals.

**Projected** prices count in your collection value. The Value tab shows how much of the total is
projected, and the Collection tab has a **Projected** box, so you always see how much rests on similar
sales.

The boxes above your collection keep the gaps in view: how many cards have no cost entered, no price
data, an asking price only, or an old price. Gain is worked out only over cards that have both a price
and a cost. A cost you did not enter is treated as unknown, not as $0. If a card was free, type 0.00.

A card you flag as a suspected fake or proxy is not given a value.

### Where prices come from

- **TCGplayer market price** and **lowest ask**. TCGplayer's numbers come out once a day (about 2 PM US
  Central time); the app looks for them every hour while it runs, so they arrive within the hour. The market
  price is TCGplayer's own figure based on recent sales there. It is available for English cards.
- **Open on TCGplayer** opens that exact printing on TCGplayer in your browser, with the live listings: use it
  right before a sale. The app reads nothing from TCGplayer's website.
- **Prices you type in**: on a card press **Add a price you saw** and say whether it was a sold price or
  an asking price, and where.
- **Open eBay sold listings** opens eBay's own search in your browser so you can look. The app does not
  read or store eBay's data, because eBay's terms do not allow it.
- **Look up on PriceCharting** opens PriceCharting's search for that card in your browser. Their website is
  free to read; the app itself can only fetch their prices with a paid key ($49 a month), so it reads
  nothing from it. If you see a price there you want to keep, use **Add a price you saw**.
- **Japanese and Asian-English cards** get two more buttons: **Look up on Yuyu-tei** (Japanese cards: the
  Japanese shop most collectors go by, prices in yen) and **Look up on TCG Republic** (a web search of their
  pages). The eBay button adds "Japanese" or "Asian English" to its search. These shops have no feed the app
  may read, so their prices only get in when you type them. The buttons search for the code printed on
  your copy when the app can work it out. The first time you open such a card, the app looks the card up in YAML Yugi (a free list of
  Japanese set codes) and keeps the answer for 30 days. It takes the Japanese code from the same set as your
  card's English code (BETB-EN017 becomes BETB-JP017), or from a set with the same name, or the card's only
  Japanese print. An Asian-English card gets the Japanese code with AE (BETB-AE017). When several Japanese
  codes could fit, the app does not pick one: the buttons search by the card's name, and resting the mouse
  on a button lists the codes it found. If the app cannot reach YAML Yugi, the buttons fall back to a guess
  (RA05-EN085 becomes RA05-JP085). A card you saved with its own Japanese or Asian-English code keeps it.
- **Add a price you saw** remembers where, what kind and which currency you used last, so pricing a stack
  of cards from one site takes a few keys each. Picking Yuyu-tei sets yen and "asking"; **eBay Terapeak
  (sold)** is for sold prices from eBay's free research tool in Seller Hub. A sold price you type counts in
  full; an asking price counts only a little, and asking prices alone never make a value.
- **Your TCGplayer seller export** and **your own Whatnot sales** can be added in Settings. Both are off
  until you turn them on.
- **PriceCharting** is a paid service with graded prices. It is off unless you buy a key and enter it.

Japanese and other non-English cards have no automatic price source. Type in prices you see.

### Costs, sales and value

- When adding or editing a card, open **Costs, grading and notes** to enter what you paid, grading fee,
  grading shipping and insurance. Gain or loss is the estimate minus all of those.
- To enter what you paid for many cards at once, press **Enter costs** on the Collection tab. The list gets
  a **Paid (total for the row)** box on each row, starting with **Only cards with no cost** ticked. Type
  the amount for all copies in that row, like 12.50, and press Enter or Tab: it saves and moves to the next
  row. A green "Saved" shows beside the box, and the message at the bottom has **Undo**. Leave a box empty
  when you do not know; type 0 for a card you got for free. Press **Done** to go back.
- **Mark as sold** on a card records quantity, price, fees, date and platform. Sold cards move to the
  **Sold** view and stay there as history. Open a sold card to correct or remove the sale.
- The **Value** tab shows your total, the change since yesterday, last week and last month, a chart, each
  list's total, the biggest gainers and losers, your most valuable cards and your sales. You can add
  alerts there, for example "any card up or down 10% in 7 days" or a banlist change.
- **Being told about an alert.** Alerts are checked after each price refresh, while the app is running on
  the PC. A new one puts a number on the **Value** tab and can also reach you in three places, set up under
  **Backups and Settings**, **Alert notifications**:
  - **Pop-up on this PC**: a Windows notification in the corner of the screen. On unless you untick it.
  - **iPhone**: open the app from its home screen icon (iOS 16.4 or newer), go to the bottom of the
    **Scan** tab and press **Turn on notifications**, then **Allow**. The message goes through Apple's
    push service, scrambled so only your phone can read it. Signing out on the phone, or making a new PIN,
    stops them.
  - **Discord**: in your Discord server, open a channel's settings, then **Integrations**, **Webhooks**,
    **New Webhook**, **Copy Webhook URL**, and paste it into the app. Card names and values go to that
    channel. The address is kept on the PC and never shown again.

  **Send a test** sends one message to every place that is set up and says how each went. Each alert is
  sent once; alerts you already marked as seen are not sent.

![The Value tab](docs/img/value.png)

The Value tab has three different totals:

- **Collection value** is the app's own estimate, worked out by the rules above and adjusted for each
  card's condition.
- **Market price total** adds up TCGplayer's market price for each card's exact printing and edition,
  times the copies you own.
- **Asking price total** does the same with the lowest TCGplayer asking price.

The last two are TCGplayer's listed numbers for a Near Mint copy. They are not lowered for condition and
they leave out graded cards. Each tile says how many cards it covers. A card with no such number adds
nothing, and with none at all the tile says "no price data". An asking price alone still never becomes a
card's value in the Collection value.

## 5. Back up

Open **Backups and Settings**.

![Backups and Settings](docs/img/settings.png)

- The app makes a backup by itself once a day while it is open, and before every import and every restore.
- It keeps the newest 14 daily and manual backups, plus the newest 5 copies made before an import and the
  newest 5 made before a restore.
- **Back up now** makes one at once.
- **Second backup folder**: type a folder on another drive, for example a USB drive, and press **Save
  folder**. Every backup is then written there too. If the drive is unplugged you get a warning and the
  normal backup is still made.
- **Restore** next to a backup puts your collection back to that moment. The app asks first and makes a
  safety backup of the current state before it restores.

A backup holds your collection, costs, sales, lists and scan photos. It does not hold the card pictures
or the printing photos (they can be downloaded again) or keys and the phone PIN.

## 6. Export and import

On the **Import / Export** tab:

- **Export** a CSV file for insurance, for your tax records (purchases and sales), or as a listing sheet
  for Whatnot or TCGplayer. Each price column has its source and date next to it. A card with no price
  data has an empty price cell. Before the download, the page says how many cards the file leaves out and
  why. The Whatnot and TCGplayer sheets are helpers: check their columns against
  the site's own template before uploading.
- **Import** a CSV file. You first get a preview that shows, line by line, what would be added and what
  is wrong. Nothing is saved until you press Import, and one Undo removes the whole import. Importing the
  same file twice does not double your collection.
- **Import a deck** from a `.ydk` file. A deck file does not say which printing you own, so you pick a
  printing for each card.

![Import preview](docs/img/import-preview.png)
