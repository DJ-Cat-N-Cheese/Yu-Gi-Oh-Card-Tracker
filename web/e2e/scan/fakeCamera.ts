import type { Page } from "@playwright/test";

declare const Buffer: { from: (text: string, as: "base64") => never }; // no Node types are installed

/** What the picture says about a card; the numbers of `stand_in.py`. */
export const SHOWS = { card: 0, rarityUnclear: 1, blurry: 2, unreadable: 3, editionUnclear: 4, sameCard: 5, nothingClear: 6, sameCardEditionUnclear: 7 } as const;
type Shows = keyof typeof SHOWS;

interface FakeCamera {
  /** Lays a card down; null takes it away. */
  lay: (number: number | null, kind?: number) => void;
  /** A lamp mirrors on the card as a white bar. */
  lamp: (on: boolean) => void;
  /** Pulls the plug. */
  unplug: () => void;
  picture: (number: number, kind: number) => string;
  asked: number;
  stopped: number;
}
declare global {
  interface Window {
    fakeCamera: FakeCamera;
  }
}

/** Call before the page opens. `refuse`: the browser says no. `none`: there is no camera at all, as without https. `rotation`: its picture is upright when it is turned so far. */
export async function fakeCamera(page: Page, { refuse, none = false, rotation = 0 }: { refuse?: "NotAllowedError" | "NotFoundError"; none?: boolean; rotation?: 0 | 90 | 180 | 270 } = {}): Promise<void> {
  const phone = (page.viewportSize()?.width ?? 0) < 700;
  await page.addInitScript(
    ({ phone: upright, refuse: problem, none: missing, rotation: turned }) => {
      const [rawWidth, rawHeight] = upright ? [720, 1280] : [1280, 720];
      const [width, height] = turned % 180 ? [rawHeight, rawWidth] : [rawWidth, rawHeight];
      const crop = Math.min(width, (height * 9) / 16);
      const place = { x: (width - crop) / 2 + (16 / 135) * crop, y: (height - (crop * 16) / 9) / 2 + (18 / 135) * crop, width: (103 / 135) * crop, height: (150 / 135) * crop };
      let mirrors = false;
      const draw = (context: CanvasRenderingContext2D, number: number | null, kind: number) => {
        if (turned === 90) context.setTransform(0, -1, 1, 0, 0, width);
        if (turned === 180) context.setTransform(-1, 0, 0, -1, width, height);
        if (turned === 270) context.setTransform(0, 1, -1, 0, height, 0);
        const table = context.createLinearGradient(0, 0, width, height);
        table.addColorStop(0, "#6b5a46");
        table.addColorStop(1, "#4b3f33");
        context.fillStyle = table;
        context.fillRect(0, 0, width, height);
        if (number === null) return;
        const { x, y, width: w, height: h } = place;
        const colour = (number * 47) % 360;
        context.fillStyle = `hsl(${colour} 35% 62%)`;
        context.fillRect(x, y, w, h);
        context.fillStyle = "#1c1820";
        context.font = `700 ${w * 0.065}px sans-serif`;
        context.fillText(`Test card ${number}`, x + w * 0.06, y + h * 0.085, w * 0.88);
        // Every card has a pattern of its own, coarse enough to be followed and with sharp edges.
        const [columns, rows] = [5 + (number % 3), 6 + (number % 4)];
        for (let column = 0; column < columns; column++) {
          for (let row = 0; row < rows; row++) {
            const light = 15 + (((column + 3) * (row + 5) * (number + 11) * 37) % 70);
            context.fillStyle = `hsl(${(colour + column * 25) % 360} 45% ${light}%)`;
            context.fillRect(x + w * (0.08 + (0.84 * column) / columns), y + h * (0.12 + (0.68 * row) / rows), (w * 0.84) / columns + 1, (h * 0.68) / rows + 1);
          }
        }
        if (mirrors) {
          context.fillStyle = "#fff";
          context.fillRect(x, y + h * 0.4, w, h * 0.07);
        }
        for (let block = 0; block < 12; block++) {
          context.fillStyle = ((number + kind * 512) >> block) & 1 ? "#fff" : "#000";
          context.fillRect(x + w * (0.05 + block * 0.075), y + h * 0.84, w * 0.075, h * 0.06);
        }
      };
      const canvasOf = (): [HTMLCanvasElement, CanvasRenderingContext2D] => {
        const canvas = document.createElement("canvas");
        canvas.width = rawWidth;
        canvas.height = rawHeight;
        return [canvas, canvas.getContext("2d")!];
      };
      let shown: [number | null, number] = [null, 0];
      let stream: MediaStream | undefined;
      const camera: FakeCamera = {
        lay: (number, kind = 0) => (shown = [number, kind]),
        lamp: (on) => (mirrors = on),
        unplug: () => stream?.getTracks().forEach((track) => track.dispatchEvent(new Event("ended"))),
        picture: (number, kind) => {
          const [canvas, context] = canvasOf();
          draw(context, number, kind);
          return canvas.toDataURL("image/png");
        },
        asked: 0,
        stopped: 0,
      };
      window.fakeCamera = camera;
      if (missing) return Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: undefined });
      const devices = Object.assign(new EventTarget(), {
        getUserMedia: () => {
          camera.asked++;
          if (problem) return Promise.reject(new DOMException("Refused by the test", problem));
          const [canvas, context] = canvasOf();
          let tick = 0;
          const timer = setInterval(() => {
            draw(context, ...shown);
            context.fillStyle = tick++ % 2 ? "#4b3f33" : "#4c4034"; // so that every picture is a new one
            context.fillRect(width - 4, height - 4, 4, 4);
          }, 40);
          draw(context, ...shown);
          stream = canvas.captureStream(25);
          for (const track of stream.getTracks()) {
            const stop = track.stop.bind(track);
            track.stop = () => {
              camera.stopped++;
              clearInterval(timer);
              stop();
            };
          }
          return Promise.resolve(stream);
        },
        enumerateDevices: () => Promise.resolve([{ kind: "videoinput", deviceId: "test", label: "Test camera", groupId: "" }]),
      });
      Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: devices });
    },
    { phone, refuse, none, rotation },
  );
}

export const lay = (page: Page, number: number | null, shows: Shows = "card") =>
  page.evaluate(([card, kind]) => window.fakeCamera.lay(card!, kind!), [number, SHOWS[shows]]);

/** A picture as a file, for the way without a live camera. */
export async function pictureFile(page: Page, number: number, shows: Shows = "card") {
  const address = await page.evaluate(([card, kind]) => window.fakeCamera.picture(card!, kind!), [number, SHOWS[shows]]);
  return { name: `card-${number}.png`, mimeType: "image/png", buffer: Buffer.from(address.split(",")[1]!, "base64") };
}

/** The lamp mirrors on the card, or it was moved to the side. */
export const lamp = (page: Page, on: boolean) => page.evaluate((mirrors) => window.fakeCamera.lamp(mirrors), on);
