import {
  RESEARCH_EVENT_TYPES,
  TURN_EVENT_TYPES,
  type ResearchEvent,
  type TurnEvent,
} from "@/lib/backend/types";

/** Turn events include their discriminator in the JSON payload. */
export function parseTurnEvents(stream: ReadableStream<Uint8Array>): AsyncGenerator<TurnEvent> {
  return parseEvents(stream, (_, data) => {
    if (
      typeof data === "object" &&
      data !== null &&
      "type" in data &&
      isEventType(data.type, TURN_EVENT_TYPES)
    ) {
      return data as TurnEvent;
    }
    return null;
  });
}

/** Research events carry their discriminator in the SSE event field. */
export function parseResearchEvents(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<ResearchEvent> {
  return parseEvents(stream, (type, data) => {
    if (isEventType(type, RESEARCH_EVENT_TYPES) && typeof data === "object" && data !== null) {
      return { type, data } as ResearchEvent;
    }
    return null;
  });
}

function isEventType<T extends string>(value: unknown, types: readonly T[]): value is T {
  return typeof value === "string" && (types as readonly string[]).includes(value);
}

type FrameDecoder<T> = (type: string | undefined, data: unknown) => T | null;

/** Read blank-line-delimited SSE frames and ignore comments and invalid JSON. */
async function* parseEvents<T>(
  stream: ReadableStream<Uint8Array>,
  decode: FrameDecoder<T>,
): AsyncGenerator<T> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      // A chunk may end between the `\r` and `\n` of a CRLF: keep that `\r`
      // for the next chunk instead of reading it as a line break now.
      const carry = !done && buffer.endsWith("\r") ? "\r" : "";
      buffer = buffer.slice(0, buffer.length - carry.length).replace(/\r\n?/g, "\n");
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const event = parseFrame(buffer.slice(0, boundary), decode);
        buffer = buffer.slice(boundary + 2);
        if (event) {
          yield event;
        }
        boundary = buffer.indexOf("\n\n");
      }
      buffer += carry;
      if (done) {
        const event = parseFrame(buffer, decode);
        if (event) {
          yield event;
        }
        return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseFrame<T>(frame: string, decode: FrameDecoder<T>): T | null {
  const lines = frame.split("\n");
  const type = lines
    .findLast((line) => line.startsWith("event:"))
    ?.slice(6)
    .replace(/^ /, "");
  const data = lines
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).replace(/^ /, ""))
    .join("\n");
  if (data.length === 0) {
    return null;
  }
  try {
    return decode(type, JSON.parse(data));
  } catch {
    return null;
  }
}
