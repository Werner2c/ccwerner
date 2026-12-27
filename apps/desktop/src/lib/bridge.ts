import type { EventPayload, ServerRequest } from "./types";

export type BridgeMode = "demo" | "desktop";

export interface BridgeStatus {
  connected: boolean;
  message?: string;
}

export interface Bridge {
  readonly mode: BridgeMode;
  start(): Promise<void>;
  stop(): Promise<void> | void;
  request<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>;
  respond(id: string, result: Record<string, unknown>): Promise<void> | void;
  onEvent(handler: (event: EventPayload) => void): () => void;
  onServerRequest(handler: (request: ServerRequest) => void): () => void;
  onStatus(handler: (status: BridgeStatus) => void): () => void;
}

export function isTauriRuntime(): boolean {
  if (typeof window === "undefined") return false;
  return "__TAURI_INTERNALS__" in window || "__TAURI__" in window;
}

let bridgePromise: Promise<Bridge> | null = null;

async function createBridge(): Promise<Bridge> {
  if (isTauriRuntime()) {
    const { TauriBridge } = await import("./tauriBridge");
    return new TauriBridge();
  }
  const { MockBridge } = await import("./mockBridge");
  return new MockBridge();
}

export function getBridge(): Promise<Bridge> {
  if (!bridgePromise) bridgePromise = createBridge();
  return bridgePromise;
}
