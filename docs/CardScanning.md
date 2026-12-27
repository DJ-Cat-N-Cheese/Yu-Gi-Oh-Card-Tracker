# Card scanning

Put cards under a camera one after the other. OpenYuGi recognises each one on your own computer; no picture is sent anywhere. How it decides is described in [Scanner core](ScannerCore.md).

<img src="images/scan-phone.jpg" alt="The scan page on a phone" width="260">

1. Open **Scan** and look at the line **New in**. It says which collection the cards go to and what they get. **Change** sets it.
2. Press **Start scanning**. The camera never starts by itself.
3. Put a card down and keep it still. The picture is taken by itself, unless you switch **Hands-free** off.
4. Answer the open questions, either right there with a press on the card in the list, or in **Review**, then save the cards to your collection.

## Where the cards go

* **A collection for scans.** Without a choice under **Change**, cards go to the collection that is open. If you choose one
  there, scans go to it whatever you look at meanwhile, on every device. If it is deleted, you are asked; no other one is
  taken by itself.
* **An opened product.** If you are opening a display or a pack, the page asks whether you scan into it. Its cards are then
  saved at once, each in its pack. **Pack ends here** starts the next one, **No product** is for other cards in between. The
  choice ends when the product is finished or after 12 hours without a card. See [Money and sealed products](Ledger.md#on-the-pages).

## What you need

* **A Mac, or Windows or Linux with more patience.** On a Mac recognition uses the text reader that is part of macOS. From the source it also needs the Xcode command line tools (`xcode-select --install`); the packaged app brings the helper along. Accurate reading needs **18 GB of free disk space**, because macOS prepares it once; with less, a simpler reader works and more cards need your confirmation. Windows and Linux use docTR: about three seconds per picture on a fast computer, about 3 GB of memory while scanning, and more cards that you confirm.
* **A camera** with 1080p or more, near enough that you can read the small set code in the picture. OpenYuGi always offers the camera; the browser decides whether it is available and asks for permission. Browsers normally allow live camera access on `localhost` or over HTTPS; single pictures also work on HTTP.
* **Even light from the side.** The most common trouble is a lamp reflected on the lower edge of the card, where the set code is.
* **Card pictures** in `data/images`. A name is accepted only together with the artwork or the printed set code.

After an update the first start can take a few minutes while macOS gets text recognition ready. The page says so.

## What is entered by itself, and what is asked

A card is ready only if its name, set code, rarity, language and edition are all certain. Everything else goes to Review with the most likely answer first, so often one tap is enough. Nothing is guessed:

* **Several rarities.** The set code does not tell them apart. You choose.
* **Edition.** "1st Edition" counts if its line was seen, also with a hardly readable "1st" (small misreadings and other languages count), and then it is not asked. "Limited Edition" stays apart. A missing line is no proof of an unlimited card: sleeves and light hide it. Say it once for the whole session if all cards are alike.
* **Language.** A language that is known stays, also when you choose or type a set code with other letters: `LOB-EN001` becomes
  `LOB-DE001` for a German card. Only the field **Language** changes it.
* **A set code the catalog does not have** is shown as read and never replaced by a similar one.
* **The same card again** may be another copy or the same one, moved. The page follows the movement in the picture; if that does not tell for certain, the card's line says "Seen again: one more?". Press it if you laid down one more copy; otherwise there is nothing to do.

## Trouble

| What you see | What helps |
|---|---|
| No card is found | Show the whole card on a plain background of another colour |
| Many questions about the set code | Go closer, hold still, wait for the focus; move the lamp until the lower edge has no reflection |
| "Getting text recognition ready" | Wait; it happens once after an update |
| "A simpler one helps out" | The accurate text reader of macOS does not answer. Scanning goes on with a weaker one, so more cards need your confirmation. It changes back by itself |
| "More accurate reading needs 18 GB of free disk space" | Make room on the disk. It is looked at again every 30 seconds; nothing is deleted for you |
| "1 picture will be read again" | The accurate text reader is still being prepared, for example at the first scan. The picture you chose is kept and read by itself later |
| "The scanner is paused" | Text recognition did not answer three times. It is tried again every minute; no picture is lost |
| Every card is a question, on Windows or Linux | The text reader there (docTR) is slower, and what it reads of the printing is only proposed. The first scan downloads 165 MB |
| Fewer sure set codes than before | The small print network may be missing. It is made once in the background and needs `python-doctr[torch]` and an internet connection |

**Second look at hard cards** in the scan settings is off at first. A small language model then reads what the scanner left
open, on your own computer. It is downloaded when you switch it on, 1.6 GB; [Scanner core](ScannerCore.md) has the details.

**Scan settings → Diagnostics** shows what the scanner is doing. **Read text with** chooses the text reader, for example if
one does not work on your computer; **Automatic** is right for nearly everybody.

**Scan lab** (System → Settings) puts one picture through the scanner and shows each step, what every text reader sees, and how
long it takes. Nothing there changes your collection.

## From another program

One photo can be sent to `POST /api/v1/scan`, see [REST API](API.md#photo-scan).

## Private field recording on a development Mac

For developers, on the page **Scan lab** (`/scan/lab`, a session or key with the scope `admin`). It is off until the
private folder exists on the computer that runs the scanner: `mkdir -m 700 ~/.openyugi-field-preview` (macOS and Linux
only). Open the camera there; the browser decides whether it is allowed for that address.

* **Take picture** asks the scanner about the present picture. During a recording the picture and the answer are kept
  with it.
* **Share picture** keeps the present picture in `latest.json`, about twice a second, for up to 60 minutes. It is
  removed when you stop, when the page is closed, and when no new one arrives for 15 seconds.
  It also ends with the camera. The camera and the sharing start only when somebody presses for it: not after
  switching off and on, plugging in, sleep or a lost connection.
* **Record** saves the video of the camera, without sound. Aim for 1080p at 15 to 30 pictures a second and keep private
  things out of view. In the background a browser can slow the video down.
* **Stop recording** sends what still waits, and then says **Saved**. Leaving the page does the same; closing the tab,
  a full disk or a minute without connection leave an incomplete recording with `camera.partial`.

**Record** and **Share picture** are also on the scan page, in the scan settings under **Diagnostics**. Such a recording
has every picture the hands-free scanner took or that was sent by hand, and what became of it: the card, or the reason why
it was turned down.

One recording runs at a time for up to 30 minutes. Budget 4 Mbit/s for the video
plus transfer overhead and scan JPEGs. Recording can end sooner at 2 GiB per run,
4 GiB across runs, or 1 GiB remaining disk space. Excess buffering stops recording
instead of delaying the scanner. Runs stay in
`~/.openyugi-field-preview/recordings/<session>/` until manually removed. Files
are private to the Mac user. Removing the preview or stopping preview sharing
does not delete recordings.

The lab also shows the last 50 decisions about camera pictures and the last 50 lines of the scanner's log. Both are only
in memory.

### Inspect and replay a run

The unrotated stream is in `camera.webm` or `camera.mp4`. In `events.jsonl`,
`start` and `chunk` include dimensions, scanner rotation and, when available,
source fps, displayed fps and encoder timecode. Displayed fps measures browser
playback and can drop in a hidden tab. Check encoded frames with
`ffprobe -count_frames -show_streams camera.webm`. Multiple transport chunks can
share one video blob timestamp. Use `browser_ms` minus the start value to align
captures, `previous_ms` for the preceding JPEG, and `epoch_ms` for the client wall
clock. Server timestamps and gate times are Unix seconds.

An `attempt` is a picture the scanner was asked about. One that was turned down has the
reason; recordings of the old scan page also have the frame before.
Join to `result` by `attempt_id` and `request_id`. Results can arrive after the
video ends. These are recognition outputs, not the final collection edits.
The optional `finish` object records visual signals, suggestions and the reason
separately from the scanner's rarity. It excludes the full OCR response.
