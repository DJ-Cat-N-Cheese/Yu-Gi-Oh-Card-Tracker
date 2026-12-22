import { afterEach, expect, test, vi } from "vitest";

import { aimCamera } from "./useCamera";

afterEach(() => vi.unstubAllGlobals());

class Stream {
  readonly applyConstraints = vi.fn(() => Promise.resolve());
  readonly capabilities: object;
  constructor(capabilities: object = {}) {
    this.capabilities = capabilities;
  }
  getVideoTracks() {
    return [{ applyConstraints: this.applyConstraints, getCapabilities: () => this.capabilities }];
  }
}
const showing = (srcObject: unknown) => ({ srcObject }) as HTMLVideoElement;
function browser(can: Record<string, boolean>): void {
  vi.stubGlobal("MediaStream", Stream);
  vi.stubGlobal("navigator", { mediaDevices: { getSupportedConstraints: () => can } });
}

test("the camera measures light and focus at the small print, where the browser can", async () => {
  browser({ pointsOfInterest: true });
  const stream = new Stream({ exposureMode: ["continuous", "manual"], focusMode: ["manual"] });
  expect(await aimCamera(showing(stream), 0.5, 0.7)).toBe(true);
  expect(stream.applyConstraints).toHaveBeenCalledWith({ advanced: [{ pointsOfInterest: [{ x: 0.5, y: 0.7 }], exposureMode: "continuous" }] });
});

test("a browser that cannot, a camera that refuses and one that is off change nothing", async () => {
  browser({});
  const stream = new Stream();
  expect(await aimCamera(showing(stream), 0.5, 0.7)).toBe(false);
  expect(stream.applyConstraints).not.toHaveBeenCalled();
  browser({ pointsOfInterest: true });
  stream.applyConstraints.mockRejectedValueOnce(new Error("refused"));
  expect(await aimCamera(showing(stream), 0.5, 0.7)).toBe(false);
  expect(await aimCamera(showing(null), 0.5, 0.7)).toBe(false);
});
