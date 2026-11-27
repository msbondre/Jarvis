/** Audio constants and helpers shared by the hands-free (wake word) pieces. */

export const SAMPLE_RATE = 16000; // what the wake-word and speech models expect
export const FRAME_SAMPLES = 1280; // 80 ms: the unit the wake-word model works in
export const FRAME_MS = 80;

/**
 * Source of the AudioWorklet that turns the microphone into 80 ms frames of 16 kHz mono 16-bit PCM.
 * (A string, loaded through a Blob URL, so there is no extra static file to serve or cache.)
 * If the AudioContext already runs at 16 kHz the samples pass straight through; otherwise they are
 * linearly resampled (a fallback for browsers that refuse a 16 kHz context).
 */
export const WORKLET_SOURCE = `
class PcmFramer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(${FRAME_SAMPLES});
    this.n = 0;
    this.sumSq = 0;
    this.ratio = sampleRate / ${SAMPLE_RATE};
    this.pos = 0;
    this.last = 0;
  }
  push(s) {
    const v = Math.max(-1, Math.min(1, s));
    this.frame[this.n++] = Math.round(v * 32767);
    this.sumSq += v * v;
    if (this.n === ${FRAME_SAMPLES}) {
      this.port.postMessage({ pcm: this.frame.buffer, rms: Math.sqrt(this.sumSq / ${FRAME_SAMPLES}) }, [this.frame.buffer]);
      this.frame = new Int16Array(${FRAME_SAMPLES});
      this.n = 0;
      this.sumSq = 0;
    }
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch || ch.length === 0) return true;
    if (this.ratio === 1) {
      for (let i = 0; i < ch.length; i++) this.push(ch[i]);
      return true;
    }
    let pos = this.pos;
    while (pos < ch.length - 1) {
      const i0 = Math.floor(pos);
      const f = pos - i0;
      const a = i0 < 0 ? this.last : ch[i0];
      this.push(a * (1 - f) + ch[i0 + 1] * f);
      pos += this.ratio;
    }
    this.pos = pos - ch.length;
    this.last = ch[ch.length - 1];
    return true;
  }
}
registerProcessor("pcm-framer", PcmFramer);
`;

/** Wrap 16-bit mono PCM frames in a WAV container (what /api/stt/transcribe accepts). */
export function encodeWav(frames: Int16Array[], rate = SAMPLE_RATE): Blob {
  const samples = frames.reduce((n, f) => n + f.length, 0);
  const buf = new ArrayBuffer(44 + samples * 2);
  const v = new DataView(buf);
  const str = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  str(0, "RIFF");
  v.setUint32(4, 36 + samples * 2, true);
  str(8, "WAVE");
  str(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, 1, true); // mono
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, "data");
  v.setUint32(40, samples * 2, true);
  let off = 44;
  for (const f of frames) {
    for (let i = 0; i < f.length; i++, off += 2) v.setInt16(off, f[i], true);
  }
  return new Blob([buf], { type: "audio/wav" });
}
