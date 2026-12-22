# FAQ & Troubleshooting

## Frequently Asked Questions

### Is my data safe?
Yes. OpenYuGi is a **local-first** application. All your data is stored in JSON files in the `data/` directory. We do not upload your collection to any cloud server.

### Can I run this on a Raspberry Pi?
Yes, provided you can install Python 3.10+ and the required dependencies (OpenCV, etc.). Performance of the AI scanner might be limited on older models.

### How do I backup my collection?
Download a backup under **System → Settings → Data**, or stop OpenYuGi and copy the `data/` folder to a safe location (e.g.,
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

#### The page does not open after an update
The first start of a new version makes a backup before it changes anything. With a few GB of data that takes some
minutes, and the page only opens when it is finished. The console shows it, with the size. Please do not stop the app.

#### App crashes on startup
Check the console output. Common causes:
- **Port 8080 in use**: Another app is using the default port. Start with `python main.py --port 8081`.
- **Damaged settings**: move `config.json` (next to `main.py`) aside and start again. The password is then `admin` again.
