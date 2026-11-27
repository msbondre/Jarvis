// Pure logic (no DOM, no imports): decides when the user's command starts and ends.
// Kept dependency-free so it can be unit-tested directly with synthetic frames.

export interface CaptureOptions {
  listenTimeoutMs: number; // give up if the command hasn't started by then
  silenceMs: number; // this much silence after speech ends the command
  maxMs: number; // hard cap on the whole capture
  /** The room's background loudness measured just before (0..1). Without it a constantly loud room (a fan,
   *  traffic) would look like speech until the noise floor had been learned. */
  initialFloor?: number;
}

export type CaptureResult =
  | { kind: "speech"; frames: Int16Array[] }
  | { kind: "timeout" } // nothing was said in time
  | { kind: "silence" } // stopped (by the user) before anything was said
  | { kind: "cancelled" };

const FRAME_MS = 80;
const PRE_ROLL_FRAMES = 5; // keep 400 ms before the detected start so the first syllable isn't clipped
const START_FRAMES = 2; // speech must persist 160 ms to count as the start (ignores clicks)
const MIN_SPEECH_FRAMES = 4; // a command shorter than 320 ms of speech is treated as noise
const ABS_MIN = 0.012; // never treat anything quieter than this as speech
const FLOOR_RATIO = 3.2; // speech must be this many times louder than the background noise

/**
 * Energy-based endpointing with an adaptive noise floor. It only decides *when* to stop recording; whether
 * the audio really contains speech is judged afterwards by the speech recogniser's own voice-activity filter.
 */
export class CommandCapture {
  private elapsedMs = 0;
  private floor: number;
  private started = false;
  private speechRun = 0;
  private silenceRun = 0;
  private speechFrames = 0;
  private pre: Int16Array[] = [];
  private frames: Int16Array[] = [];
  private done = false;

  constructor(
    private o: CaptureOptions,
    private onDone: (r: CaptureResult) => void,
  ) {
    this.floor = Math.min(0.05, Math.max(0.003, o.initialFloor ?? 0.004));
  }

  get active() {
    return !this.done;
  }
  get speaking() {
    return this.started;
  }

  push(pcm: Int16Array, rms: number): void {
    if (this.done) return;
    this.elapsedMs += FRAME_MS;
    const speech = rms > Math.max(ABS_MIN, this.floor * FLOOR_RATIO);

    if (!this.started) {
      if (speech) this.speechRun++;
      else {
        this.speechRun = 0;
        this.floor = Math.min(0.04, this.floor * 0.9 + rms * 0.1); // learn the room's background level
      }
      this.pre.push(pcm);
      if (this.pre.length > PRE_ROLL_FRAMES) this.pre.shift();
      if (this.speechRun >= START_FRAMES) {
        this.started = true;
        this.frames = [...this.pre];
        this.speechFrames = this.speechRun;
        this.silenceRun = 0;
      } else if (this.elapsedMs >= this.o.listenTimeoutMs) {
        this.finish({ kind: "timeout" });
      }
      return;
    }

    this.frames.push(pcm);
    if (speech) {
      this.speechFrames++;
      this.silenceRun = 0;
    } else {
      this.silenceRun++;
    }
    if (this.silenceRun * FRAME_MS >= this.o.silenceMs) {
      if (this.speechFrames >= MIN_SPEECH_FRAMES) this.finish({ kind: "speech", frames: this.frames });
      else this.restart(); // it was only a noise blip: keep waiting
    } else if (this.elapsedMs >= this.o.maxMs) {
      this.finish({ kind: "speech", frames: this.frames });
    }
  }

  /** The user pressed stop: deliver whatever has been said so far. */
  stop(): void {
    if (this.done) return;
    if (this.started && this.speechFrames >= MIN_SPEECH_FRAMES) this.finish({ kind: "speech", frames: this.frames });
    else this.finish({ kind: "silence" });
  }

  cancel(): void {
    if (!this.done) this.finish({ kind: "cancelled" });
  }

  private restart() {
    this.started = false;
    this.speechRun = 0;
    this.silenceRun = 0;
    this.speechFrames = 0;
    this.frames = [];
    this.pre = [];
  }

  private finish(r: CaptureResult) {
    this.done = true;
    this.onDone(r);
  }
}
