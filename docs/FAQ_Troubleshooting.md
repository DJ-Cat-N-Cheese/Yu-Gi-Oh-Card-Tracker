# FAQ & Troubleshooting

## Frequently Asked Questions

### Is my data safe?
Yes. OpenYuGi is a **local-first** application. All your data is stored in JSON files in the `data/` directory. We do not upload your collection to any cloud server.

### Can I run this on a Raspberry Pi?
It is not tested. You need Python 3.11 and a 64-bit system. Scanning needs about 3 GB of free memory and will be slow.

### How do I backup my collection?
Download a backup under **System → Settings → Backup**, or stop OpenYuGi and copy the `data/` folder to a safe location (e.g.,
an external drive or cloud storage folder). Before an update changes your data, OpenYuGi makes a backup by itself in
`data/backups/`; it is on the same disk, so it does not replace a copy elsewhere.

---

## Troubleshooting

### Logs for rare problems
The folder `logs` beside `data` holds what is needed to see afterwards what happened. Nothing is sent anywhere.

- `app.log`: messages and errors of the server; since this version also the running version at each start.
- `events.log`: one line for each request that changes something, and for a reading one that failed or took over a second (method, address pattern such as `/api/v1/collections/{filename}`, status, error code, milliseconds, version); and what the web app reports: a change that was refused or got lost, an error of a page (kind, file and line, no text), a page movement that took over 2 seconds, what a card page showed first, how many products were put under a set and why, and for up to 100 a run which product (Cardmarket's number) got another set or none; this is worked out over the whole catalog, not over what you own. Requests that were refused because nobody was signed in (or of unknown addresses) are one line a minute with their number, and so are reports that were more than the server takes.
- `scan.log`: one line for each picture (when taken, received, how long it waited and was read, what became of it and why, and which earlier line shows the same card) and what the page saw (a card laid or moved, not read, queue full, why the server took none); and one line when a line of the list was made, joined into another, began to ask or was removed, with the rule.

A request has an id that the page chose, so one press can be followed from the page (`of` or `id`) to the server. Each line has the time (UTC) and the version (`v`); lines of a page also its browser and system.

Not written to `events.log` and `scan.log`: anything that says what you own or how you name things, such as names of cards, collections, storage places or decks, and names or codes of the sets of your cards. The one exception about sets: the `set-product` lines carry the public ids of sets of the card catalog, which contain the set's code and name; they are about the catalog and Cardmarket's list of products, not about what is owned. Also not written: quantities, prices, network addresses, tokens or accounts. Ids of scanned cards and pictures mean nothing outside your installation. `app.log` is older: it writes the addresses of failed requests, which can name collections, so look through it before you share it.

`events.log` and `scan.log` take at most 10 MB each (five files of 2 MB; the oldest goes first), `app.log` 60 MB. A card scanned writes about 1.5 KB, so `scan.log` reaches back over some 7000 cards, and `events.log` over weeks of normal use. If the disk is full, lines are lost and nothing else happens. To get the logs, copy the folder; the app has no page for it.

### Scanner Issues

#### "Scanner dependencies not found"
The scanner requires specific Python libraries to function. Ensure you have installed them:
```bash
pip install -r requirements.txt
```
**Note**: On a Mac text is read by macOS itself, on Windows and Linux by docTR, which is slower. You do not need to install Tesseract.

#### "Live Scan" is black / Camera not working
1. Check if your browser/OS has granted camera permissions to the terminal or browser running the app.
2. Ensure no other application (Zoom, Discord) is using the camera.
3. Try refreshing the page.
4. Browsers allow the live camera only on `localhost` or over HTTPS. Without it you can still take single pictures.

#### The Scanner isn't detecting my cards
- Ensure the card is fully visible and placed on a contrasting background (e.g., a dark playmat).
- Hold still for a moment and avoid reflections, above all on the lower edge of the card. See [Card scanning](CardScanning.md).

### Data & Images

#### "Images are missing"
OpenYuGi downloads card images on-demand to save disk space.
1. Ensure you have an active internet connection.
2. Check `data/images` folder permissions.
3. You can force a download of all images in **Updates → Do it by hand → Card pictures**.

#### "PermissionError" or "Access Denied" when saving
This often happens on **Windows** if:
- You have the `.json` file open in a text editor (like Notepad++ or VS Code).
- A cloud sync service (OneDrive, Dropbox) is locking the file to sync it.
- An antivirus is scanning the file.

**Solution**: Close any external programs using the file and try again. The app has a built-in retry mechanism, but persistent locks will cause saves to fail.

#### "More accurate reading needs 18 GB of free disk space"
Only on a Mac. macOS prepares its accurate text reader once and needs that much room for a moment. Until then a simpler
reader works and more cards need your confirmation. Make room; OpenYuGi looks again every 30 seconds and deletes nothing.

### Collections

#### Another device shows another collection
The collection you choose is remembered for all devices, but a page that is already open stays with its own until you
load it again. So nothing is saved into another collection because somebody chose one elsewhere.

#### OpenYuGi asks where new cards go
The collection they went to was deleted or merged. Choose one; nothing is put into another one by itself.

### Updates

#### How do I go back to the older version?
With the backup from before the update; see [Updating](../README.md#updating-from-a-version-before-december-2026).
An older version cannot read purchases and sales that the new one has saved.

#### The page does not open after an update
The first start of a new version makes a backup before it changes anything. With a few GB of data that takes some
minutes, and the page only opens when it is finished. The console shows it, with the size. Please do not stop the app.

#### App crashes on startup
Check the console output. Common causes:
- **An older Python**: the app needs 3.11 (`python --version`).
- **The web app is not built**: see "Run OpenYuGi" in the [README](../README.md#4-run-openyugi).
- **A package is missing** after an update: run `python -m pip install -r requirements.txt` again.
- **Port 8080 in use**: Another app is using the default port. Start with `python main.py --port 8081`.
- **Damaged settings**: move `config.json` (next to `main.py`) aside and start again. The password is then `admin` again.
