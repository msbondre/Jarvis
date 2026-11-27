/**
 * Reads a Server-Sent Events response body and yields each event's parsed JSON `data`.
 * Frames are "data: {json}" separated by a blank line. Closing the generator (break / return /
 * abort) cancels the underlying stream so the server stops producing.
 */
export async function* sseEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<any> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (value) buffer += decoder.decode(value, { stream: true });
      let end: number;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const data = frame
          .split("\n")
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trim())
          .join("\n");
        if (data) yield JSON.parse(data);
      }
      if (done) break;
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}
