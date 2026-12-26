# Red tests in Safari's engine (WebKit) on GitHub: where the work stopped

Only a note and measuring tools. Nothing here belongs into the app.

## Repaired

| Commit | What |
| :--- | :--- |
| 7be58138 | Cards that are not owned are drawn without a filter. Time per frame on GitHub, WebKit 1440, old and new: page of a set 498 and 179 ms, all cards 676 and 222 ms, Add 424 and 139 ms |
| 3e446925, c8b28254 | WebKit uses no loaded style sheet while another one is still loading, so a window stood without styles and then flew in. Take both or neither |

## Open

* **`standsStill.spec.ts:13`, "Page crashed":** WebKit itself breaks off while it clears away an old page (`Document::~Document`, in all 15 dumps that showed a cause). It is not memory, and fewer workers did not help: 4 of 90 with two, 2 of 90 with three. A shortened copy of the test crashed in 72 of 1,800 runs, without the test's own watcher of positions in 0 of 400. One normal job of 200 runs also had 0, so the trigger is not proven.
* **`storage.spec.ts:346`:** the page stood still for 84 seconds while its timers and requests ran on. Not explained.
* **`wayBack.spec.ts:81`:** no answer after slow frames. Not explained.
* **`scan.spec.ts:1141`:** failed once at 390 pixels: 0 copies saved after Save. Not explained.
* The shadow of the cards is now what costs most to draw: 179 ms per frame with it, 74 ms without. Left as it is.

## The measurements

Each patch is one commit that replaces `web.yml` with measuring jobs. Use it on a branch of its own and never merge it: `git apply dev/safari-tests/<name>.patch`. `paint` fits c5cd6372, `trigger` fits 3e446925, the others fit 7be58138.

| Patch | Question |
| :--- | :--- |
| `webkit-paint` | What does a page cost to draw, and what becomes of memory? |
| `webkit-freeze` | What do the threads wait for when no frame is drawn any more? |
| `webkit-abort` | Why does it break off when a page is loaded anew? |
| `webkit-home` | Why does it break off at Home with late notes? |
| `webkit-trigger` | What makes it break off at Home? |

A fast Mac does not show the slow drawing. It has to be measured on GitHub's machines.
