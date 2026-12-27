import { Command, type Child } from "@tauri-apps/plugin-shell";
import type { Bridge, BridgeStatus } from "./bridge";
import type { EventPayload, ServerRequest } from "./types";

interface PendingRequest {
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
  timer: number;
}

/**
 * Desktop transport: Tauri plugin-shell owns the bundled Python sidecar and
 * exchanges newline-delimited JSON-RPC over stdin/stdout. No network port opens.
 */
export class TauriBridge implements Bridge {
  readonly mode = "desktop" as const;
  private command: Command<string> | null = null;
  private child: Child | null = null;
  private buffer = "";
  private nextId = 0;
  private pending = new Map<number, PendingRequest>();
  private eventHandlers = new Set<(event: EventPayload) => void>();
  private serverRequestHandlers = new Set<(request: ServerRequest) => void>();
  private statusHandlers = new Set<(status: BridgeStatus) => void>();
  private stopped = false;

  async start(): Promise<void> {
    const { appDataDir, join } = await import("@tauri-apps/api/path");
    const base = await appDataDir();
    const dataDir = await join(base, "data");
    const workspace = await join(base, "workspace");
    const command = Command.sidecar("binaries/ccwerner-sidecar", [
      "--data-dir",
      dataDir,
      "--workspace",
      workspace,
    ]);
    this.command = command;
    command.stdout.on("data", (chunk) => this.handleChunk(String(chunk)));
    command.stderr.on("data", (chunk) => {
      console.debug("[ccwerner-sidecar]", String(chunk).trimEnd());
    });
    command.on("error", (error) => {
      this.emitStatus({ connected: false, message: String(error) });
    });
    command.on("close", (payload) => {
      if (this.stopped) return;
      this.failPending("CCWerner 后端已退出");
      this.emitStatus({
        connected: false,
        message: `sidecar 进程已退出（code ${payload.code ?? "null"}）`,
      });
    });
    this.child = await command.spawn();
  }

  private handleChunk(chunk: string): void {
    this.buffer += chunk;
    let newline = this.buffer.indexOf("\n");
    while (newline >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      if (line) this.handleLine(line);
      newline = this.buffer.indexOf("\n");
    }
  }

  private handleLine(line: string): void {
    let message: Record<string, unknown>;
    try {
      message = JSON.parse(line) as Record<string, unknown>;
    } catch (error) {
      console.warn("[ccwerner-sidecar] malformed line", line.slice(0, 200), error);
      return;
    }
    if (message.method === "event") {
      const params = (message.params ?? {}) as EventPayload;
      this.eventHandlers.forEach((handler) => handler(params));
      return;
    }
    if (typeof message.method === "string") {
      const request: ServerRequest = {
        id: String(message.id ?? ""),
        method: message.method,
        params: (message.params ?? {}) as ServerRequest["params"],
      };
      this.serverRequestHandlers.forEach((handler) => handler(request));
      return;
    }
    const id = typeof message.id === "number" ? message.id : Number(message.id);
    const pending = this.pending.get(id);
    if (!pending) return;
    window.clearTimeout(pending.timer);
    this.pending.delete(id);
    if (message.error) {
      const error = message.error as { message?: string };
      pending.reject(new Error(error.message ?? "RPC 调用失败"));
    } else {
      pending.resolve(message.result);
    }
  }

  async request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    if (!this.child) throw new Error("sidecar 尚未启动");
    this.nextId += 1;
    const id = this.nextId;
    return new Promise<T>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`请求超时：${method}`));
      }, 15 * 60 * 1000);
      this.pending.set(id, {
        resolve: resolve as (value: unknown) => void,
        reject,
        timer,
      });
      void this.write({ jsonrpc: "2.0", id, method, params });
    });
  }

  async respond(id: string, result: Record<string, unknown>): Promise<void> {
    await this.write({ jsonrpc: "2.0", id, result });
  }

  private async write(message: Record<string, unknown>): Promise<void> {
    if (!this.child) throw new Error("sidecar 尚未启动");
    await this.child.write(`${JSON.stringify(message)}\n`);
  }

  private emitStatus(status: BridgeStatus): void {
    this.statusHandlers.forEach((handler) => handler(status));
  }

  private failPending(message: string): void {
    for (const [id, pending] of this.pending) {
      window.clearTimeout(pending.timer);
      pending.reject(new Error(message));
      this.pending.delete(id);
    }
  }

  onEvent(handler: (event: EventPayload) => void): () => void {
    this.eventHandlers.add(handler);
    return () => this.eventHandlers.delete(handler);
  }

  onServerRequest(handler: (request: ServerRequest) => void): () => void {
    this.serverRequestHandlers.add(handler);
    return () => this.serverRequestHandlers.delete(handler);
  }

  onStatus(handler: (status: BridgeStatus) => void): () => void {
    this.statusHandlers.add(handler);
    return () => this.statusHandlers.delete(handler);
  }

  async stop(): Promise<void> {
    this.stopped = true;
    this.failPending("CCWerner 正在退出");
    try {
      await this.child?.kill();
    } catch {
      // The process may already be gone.
    }
    this.child = null;
    this.command = null;
  }
}
