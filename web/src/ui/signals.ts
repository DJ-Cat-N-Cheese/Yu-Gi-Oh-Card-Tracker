/** Sound and vibration, so that nobody has to look at the page while scanning or putting cards into a binder. The picture says the same, always. */
export type Signal = "recognised" | "question" | "unreadable" | "dropped";

const TONES: Partial<Record<Signal, { pitch: number; starts: number[]; length: number }>> = {
  recognised: { pitch: 880, starts: [0], length: 90 },
  question: { pitch: 660, starts: [0, 130], length: 70 },
  unreadable: { pitch: 330, starts: [0], length: 120 },
};
const PULSES: Partial<Record<Signal, number[]>> = { recognised: [30], question: [30, 70, 30], dropped: [20] };
const VOLUME = 0.15;
const FADE = 0.008;
const PAUSE_MS = 400;

export const canVibrate = (): boolean => typeof navigator.vibrate === "function";

/** At most one signal in 400 ms. A question that comes in between wins and is given right after it. */
export class Signals {
  private sound = true;
  private vibration = true;
  private audio: AudioContext | undefined;
  private last = -PAUSE_MS;
  private later: ReturnType<typeof setTimeout> | undefined;
  private readonly play: (signal: Signal) => void;
  private readonly now: () => number;

  constructor(play?: (signal: Signal) => void, now: () => number = () => performance.now()) {
    this.play = play ?? ((signal) => this.sayIt(signal));
    this.now = now;
  }

  /** Browsers allow sound only after a tap; call it in one. */
  start(): void {
    this.audio ??= typeof AudioContext === "function" ? new AudioContext() : undefined;
    void this.audio?.resume();
  }

  allow(sound: boolean, vibration: boolean): void {
    this.sound = sound;
    this.vibration = vibration;
  }

  give(signal: Signal): void {
    const wait = this.last + PAUSE_MS - this.now();
    if (wait <= 0) return this.go(signal);
    if (signal !== "question") return;
    clearTimeout(this.later);
    this.later = setTimeout(() => this.go(signal), wait);
  }

  stop(): void {
    clearTimeout(this.later);
    void this.audio?.close();
    this.audio = undefined;
  }

  private go(signal: Signal): void {
    clearTimeout(this.later);
    this.last = this.now();
    this.play(signal);
  }

  private sayIt(signal: Signal): void {
    const pulse = PULSES[signal];
    if (this.vibration && pulse && canVibrate()) navigator.vibrate(pulse);
    const { audio } = this;
    const tones = TONES[signal];
    if (!this.sound || !tones || audio?.state !== "running") return;
    const { pitch, starts, length } = tones;
    for (const start of starts) {
      const from = audio.currentTime + start / 1000;
      const to = from + length / 1000;
      const tone = new OscillatorNode(audio, { frequency: pitch });
      const volume = new GainNode(audio, { gain: 0 });
      volume.gain.setValueAtTime(0, from);
      volume.gain.linearRampToValueAtTime(VOLUME, from + FADE); // without the fade it clicks
      volume.gain.setValueAtTime(VOLUME, to - FADE);
      volume.gain.linearRampToValueAtTime(0, to);
      tone.connect(volume).connect(audio.destination);
      tone.start(from);
      tone.stop(to);
    }
  }
}

/** The one of the app. The scan settings say what is allowed (`allow`). */
export const signals = new Signals();
