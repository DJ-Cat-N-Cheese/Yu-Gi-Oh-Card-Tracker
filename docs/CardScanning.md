# Card scanning

Put cards under a camera one after the other. OpenYuGi recognises each one on your own computer; no picture is sent anywhere. How it decides is described in [Scanner core](ScannerCore.md).

## What you need

* **A Mac.** Recognition uses the text reader that is part of macOS. From the source it also needs the Xcode command line tools (`xcode-select --install`); the packaged app brings the helper along. **Windows and Linux have no text reader yet:** the scan page says so, and everything else in OpenYuGi works there.
* **A camera** with 1080p or more, near enough that you can read the small set code in the picture. Browsers allow the camera only on `localhost` or over HTTPS.
* **Even light from the side.** The most common trouble is a lamp reflected on the lower edge of the card, where the set code is.
* **Card pictures** in `data/images`. A name is accepted only together with the artwork or the printed set code.

After an update the first start can take a few minutes while macOS gets text recognition ready. The page says so.

## What is entered by itself, and what is asked

A card is ready only if its name, set code, rarity, language and edition are all certain. Everything else goes to Review with the most likely answer first, so often one tap is enough. Nothing is guessed:

* **Several rarities.** The set code does not tell them apart. You choose.
* **Edition.** "1st Edition" counts only if it was read. A missing line is no proof of an unlimited card: sleeves and light hide it. Say it once for the whole session if all cards are alike.
* **A set code the catalog does not have** is shown as read and never replaced by a similar one.
* **The same card again** may be another copy or the same one, moved. A picture cannot tell, so you are asked.

## Trouble

| What you see | What helps |
|---|---|
| No card is found | Show the whole card on a plain background of another colour |
| Many questions about the set code | Go closer, hold still, wait for the focus; move the lamp until the lower edge has no reflection |
| "Getting text recognition ready" | Wait; it happens once after an update |
| "The scanner is paused" | Text recognition did not answer three times. It is tried again every minute; no picture is lost |
| Every card is a question, on Windows or Linux | The text reader there (docTR) is slower, and what it reads of the printing is only proposed. The first scan downloads 165 MB |
| Fewer sure set codes than before | The small print network may be missing. It is made once in the background and needs `python-doctr[torch]` and an internet connection |

## From another program

One photo can be sent to `POST /api/v1/scan`, see [REST API](API.md#photo-scan).
