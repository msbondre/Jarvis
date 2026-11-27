import { FRAME_SAMPLES, SAMPLE_RATE, WORKLET_SOURCE } from "./pcm";

export interface MicFrame {
  pcm: Int16Array; // FRAME_SAMPLES samples, 16 kHz mono
  rms: number; // 0..1 loudness of this frame
}

/**
 * ONE open microphone shared by wake-word detection and command recording, so the two can never fight over
 * the device. While a MicSession exists the OS shows its microphone-in-use indicator; close() releases it.
 * Audio only ever flows to the callbacks given here (and from there to the local backend) - never anywhere else.
 */
export class MicSession {
  private constructor(
    private stream: MediaStream,
    private ctx: AudioContext,
    private nodes: AudioNode[],
  ) {}

  /** Asks for the microphone (the browser/Windows may prompt) and starts delivering frames. Throws the
   *  browser's DOMException on denial / no device (describe it with describeMicError). */
  static async open(onFrame: (f: MicFrame) => void, onEnded: () => void): Promise<MicSession> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new DOMException("This browser cannot access the microphone.", "NotSupportedError");
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    let ctx: AudioContext;
    try {
      ctx = new AudioContext({ sampleRate: SAMPLE_RATE }); // the browser resamples for us
    } catch {
      ctx = new AudioContext(); // the worklet resamples instead
    }
    try {
      const url = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: "application/javascript" }));
      try {
        await ctx.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      if (ctx.state === "suspended") await ctx.resume();
      const source = ctx.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(ctx, "pcm-framer", { numberOfInputs: 1, numberOfOutputs: 1 });
      node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; rms: number }>) => {
        const pcm = new Int16Array(e.data.pcm);
        if (pcm.length === FRAME_SAMPLES) onFrame({ pcm, rms: e.data.rms });
      };
      // The worklet is only pulled by the audio graph if it reaches the destination: route it through a
      // muted gain so nothing is ever played back.
      const mute = ctx.createGain();
      mute.gain.value = 0;
      source.connect(node);
      node.connect(mute);
      mute.connect(ctx.destination);
      stream.getAudioTracks().forEach((t) => (t.onended = onEnded)); // unplugged, or permission revoked
      return new MicSession(stream, ctx, [source, node, mute]);
    } catch (e) {
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close().catch(() => {});
      throw e;
    }
  }

  get live() {
    return this.stream.getAudioTracks().some((t) => t.readyState === "live");
  }

  /** Releases the microphone. */
  close(): void {
    this.stream.getAudioTracks().forEach((t) => (t.onended = null));
    this.stream.getTracks().forEach((t) => t.stop());
    this.nodes.forEach((n) => {
      try {
        n.disconnect();
      } catch {
        /* already disconnected */
      }
    });
    void this.ctx.close().catch(() => {});
  }
}
