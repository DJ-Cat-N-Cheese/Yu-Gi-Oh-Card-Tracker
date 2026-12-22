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
