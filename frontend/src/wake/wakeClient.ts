import { ApiError } from "../api";

export interface WakeReady {
  model: string;
  phrase: string;
  threshold: number;
}

export interface WakeHandlers {
  onWake: (score: number) => void;
  onError: (e: ApiError) => void; // the engine reported a problem, or the connection dropped unexpectedly
}

/** WebSocket to the local backend's wake-word engine. Audio frames go in; "wake" events come out. */
export class WakeClient {
  private closedByUs = false;

  private constructor(
    private ws: WebSocket,
    readonly ready: WakeReady,
  ) {}

  static connect(model: string | undefined, handlers: WakeHandlers): Promise<WakeClient> {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const query = model ? `?model=${encodeURIComponent(model)}` : "";
    const ws = new WebSocket(`${scheme}://${location.host}/api/wake/ws${query}`);
    ws.binaryType = "arraybuffer";

    return new Promise<WakeClient>((resolve, reject) => {
      let client: WakeClient | null = null;
      let settled = false;
      let reported = false; // an error message is usually followed by the socket closing: report only the first
      const fail = (e: ApiError) => {
        if (reported) return;
        if (!settled) {
          settled = true;
          reported = true;
          reject(e);
        } else if (client && !client.closedByUs) {
          reported = true;
          handlers.onError(e);
        }
      };

      ws.onmessage = (ev) => {
        if (typeof ev.data !== "string") return;
        let msg: { type?: string; error?: { code: string; message: string }; score?: number } & Partial<WakeReady>;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "ready") {
          client = new WakeClient(ws, { model: msg.model ?? "", phrase: msg.phrase ?? "", threshold: msg.threshold ?? 0.5 });
          settled = true;
          resolve(client);
        } else if (msg.type === "wake") handlers.onWake(msg.score ?? 1);
        else if (msg.type === "error" && msg.error) fail(new ApiError(0, msg.error.code, msg.error.message));
      };
      ws.onerror = () => fail(new ApiError(0, "wake_connect_failed", "Cannot reach the wake-word engine. Is the JARVIS backend running?"));
      ws.onclose = () => fail(new ApiError(0, "wake_disconnected", "The wake-word engine disconnected."));
    });
  }

  /** Send one 80 ms frame. Drops it if the socket is backed up (live audio must never queue up). */
  sendFrame(pcm: Int16Array): void {
    if (this.ws.readyState === WebSocket.OPEN && this.ws.bufferedAmount < 256 * 1024) {
      this.ws.send(pcm.buffer as ArrayBuffer);
    }
  }

  private control(msg: object) {
    if (this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(msg));
  }
  /** Forget buffered audio (so an old "Hey Jarvis" can't fire again) and stay quiet for a moment. */
  reset(quietSeconds = 0.7) {
    this.control({ type: "reset", quiet_seconds: quietSeconds });
  }
  /** While JARVIS is speaking, demand a stronger match so its own voice can't trigger it. */
  setStrict(on: boolean) {
    this.control({ type: "strict", on });
  }

  close(): void {
    this.closedByUs = true;
    try {
      this.ws.close();
    } catch {
      /* already closed */
    }
  }
}
