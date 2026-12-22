import type { Rotation, Shot, View } from "./capture";
import { HEIGHT, type Point, sharpness, WIDTH } from "./follow";

const LARGEST = 1920;
const QUALITY = 0.9;

/** How the camera picture lies on the page: the size of the upright picture, and the part in it that is followed. */
export interface Plane {
  width: number;
  height: number;
  crop: { x: number; y: number; width: number; height: number };
}

export function planeOf(videoWidth: number, videoHeight: number, rotation: Rotation): Plane {
  const [width, height] = rotation % 180 ? [videoHeight, videoWidth] : [videoWidth, videoHeight];
  // The largest upright 9:16 part in the middle; a phone's whole picture, a webcam's middle.
  const cropWidth = Math.min(width, (height * WIDTH) / HEIGHT);
  const cropHeight = (cropWidth * HEIGHT) / WIDTH;
  return { width, height, crop: { x: (width - cropWidth) / 2, y: (height - cropHeight) / 2, width: cropWidth, height: cropHeight } };
}

/** From the cells of `follow.ts` to the upright picture. */
export const onPlane = ({ crop }: Plane, [x, y]: Point): Point => [crop.x + (x / WIDTH) * crop.width, crop.y + (y / HEIGHT) * crop.height];

/** A place of the upright picture as the camera gives it, 0 to 1 across: before it is turned clockwise by `rotation`. */
export function inCamera({ width, height }: Plane, rotation: Rotation, [x, y]: Point): Point {
  const [across, down] = [x / width, y / height];
  if (rotation === 90) return [down, 1 - across];
  if (rotation === 180) return [1 - across, 1 - down];
  if (rotation === 270) return [1 - down, across];
  return [across, down];
}

/** Where the plane lies in a view: whole and as large as it fits, in the middle. */
export function placeInView({ width, height }: Plane, viewWidth: number, viewHeight: number): { left: number; top: number; scale: number } {
  const scale = Math.min(viewWidth / width, viewHeight / height);
  return { scale, left: (viewWidth - width * scale) / 2, top: (viewHeight - height * scale) / 2 };
}

/** Puts later drawings of the video upright; the picture is turned clockwise by `rotation`. */
function turn(context: CanvasRenderingContext2D, plane: Plane, rotation: Rotation): void {
  if (rotation === 90) context.transform(0, 1, -1, 0, plane.width, 0);
  if (rotation === 180) context.transform(-1, 0, 0, -1, plane.width, plane.height);
  if (rotation === 270) context.transform(0, -1, 1, 0, 0, plane.height);
}

function canvasOf(width: number, height: number, often = false): [HTMLCanvasElement, CanvasRenderingContext2D] {
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(width);
  canvas.height = Math.round(height);
  const context = canvas.getContext("2d", { willReadFrequently: often });
  if (!context) throw new Error("This browser cannot draw pictures.");
  return [canvas, context];
}

export const jpegOf = (canvas: HTMLCanvasElement): Promise<Blob> =>
  new Promise((resolve, reject) => canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("The picture could not be made."))), "image/jpeg", QUALITY));

function grayOf(context: CanvasRenderingContext2D, width: number, height: number): Float32Array {
  const { data } = context.getImageData(0, 0, width, height);
  const gray = new Float32Array(width * height);
  for (let at = 0, pixel = 0; at < gray.length; at++, pixel += 4) gray[at] = 0.299 * data[pixel]! + 0.587 * data[pixel + 1]! + 0.114 * data[pixel + 2]!;
  return gray;
}

/** Reads the running video. Canvases are used again, because a phone has little memory for them. */
export class Frames {
  private readonly small = canvasOf(WIDTH, HEIGHT, true);
  private detail: [HTMLCanvasElement, CanvasRenderingContext2D] | undefined;
  private readonly spare: [HTMLCanvasElement, CanvasRenderingContext2D][] = [];
  private readonly video: HTMLVideoElement;

  constructor(video: HTMLVideoElement) {
    this.video = video;
  }

  view(plane: Plane, rotation: Rotation): View {
    this.draw(this.small, plane, rotation, plane.crop);
    return { gray: grayOf(this.small[1], WIDTH, HEIGHT), sharp: () => this.sharp(plane, rotation), shot: () => this.shot() };
  }

  /** The part of the picture where the code usually lies, at half size, as in `follow.py`. */
  private sharp(plane: Plane, rotation: Rotation): number {
    const { crop } = plane;
    const part = { x: crop.x + 0.5 * crop.width, y: crop.y + 0.42 * crop.height, width: 0.42 * crop.width, height: 0.2 * crop.height };
    const [width, height] = [Math.round(part.width / 2), Math.round(part.height / 2)];
    if (this.detail?.[0].width !== width || this.detail[0].height !== height) this.detail = canvasOf(width, height, true);
    this.draw(this.detail, plane, rotation, part);
    return sharpness(grayOf(this.detail[1], width, height), width, height);
  }

  /** The whole picture as the camera gives it; the server turns it. */
  private shot(): Shot {
    const { videoWidth, videoHeight } = this.video;
    const scale = Math.min(1, LARGEST / Math.max(videoWidth, videoHeight));
    const [width, height] = [Math.round(videoWidth * scale), Math.round(videoHeight * scale)];
    const place = this.spare.findIndex(([canvas]) => canvas.width === width && canvas.height === height);
    const own = place >= 0 ? this.spare.splice(place, 1)[0]! : canvasOf(width, height);
    own[1].drawImage(this.video, 0, 0, width, height);
    return { jpeg: () => jpegOf(own[0]), free: () => void (this.spare.length < 3 && this.spare.push(own)) };
  }

  private draw([canvas, context]: [HTMLCanvasElement, CanvasRenderingContext2D], plane: Plane, rotation: Rotation, part: Plane["crop"]): void {
    const [x, y] = [canvas.width / part.width, canvas.height / part.height];
    context.setTransform(x, 0, 0, y, -part.x * x, -part.y * y);
    turn(context, plane, rotation);
    context.drawImage(this.video, 0, 0);
  }
}

/** A file from the camera app or the disk as an upright JPEG that the server takes: also HEIC, where the browser knows it. */
export async function pictureOf(file: Blob): Promise<Blob> {
  const image = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, 2400 / Math.max(image.width, image.height));
  const [canvas, context] = canvasOf(image.width * scale, image.height * scale);
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  image.close();
  return jpegOf(canvas);
}
