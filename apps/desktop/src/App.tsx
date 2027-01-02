import { AlertTriangle, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Toaster, toast } from "sonner";
import { getBridge, type Bridge, type BridgeMode } from "./lib/bridge";
import type {
  AppView,
  ApprovalChoice,
  ApprovalRequestPayload,
  AttachmentInput,
  AttachmentMeta,
  ChatMessage,
  DeliverableMeta,
  EventPayload,
  HelloInfo,
  LiveTurn,
  ModelSettings,
  ExtensionSummary,
  PermissionMode,
  QueuedMessage,
  QuestionPayload,
  RunRecord,
  ServerRequest,
  SessionSummary,
  SkillSummary,
  ToolCallView,
} from "./lib/types";
import { useTheme } from "./lib/useTheme";
import { pickAttachmentInputs, pickDirectory } from "./lib/nativeFiles";
import { ApprovalSheet } from "./components/ApprovalSheet";
import { QuestionSheet } from "./components/QuestionSheet";
import { ConfirmSheet } from "./components/ConfirmSheet";
import { Sidebar } from "./components/Sidebar";
import { BrandMark, Button, Spinner } from "./components/ui";
import { ChatPage } from "./pages/ChatPage";
import { PluginsPage } from "./pages/PluginsPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SkillsPage } from "./pages/SkillsPage";

type BootState = "loading" | "ready" | "error";

interface DraftControls {
  workspace: string;
  provider_id: string;
  model: string;
  reasoning_effort: string;
  permission_mode: PermissionMode;
}

const INITIAL_DRAFT: DraftControls = {
  workspace: "",
  provider_id: "",
  model: "",
  reasoning_effort: "default",
  permission_mode: "workspace_write",
};

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export default function App() {
  const { theme, setTheme, resolvedTheme } = useTheme();
  const [bridge, setBridge] = useState<Bridge | null>(null);
  const [mode, setMode] = useState<BridgeMode>("demo");
  const [bootState, setBootState] = useState<BootState>("loading");
  const [bootError, setBootError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [connected, setConnected] = useState(true);

  const [hello, setHello] = useState<HelloInfo | null>(null);
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [extensions, setExtensions] = useState<ExtensionSummary[]>([]);
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [runs, setRuns] = useState<RunRecord[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [liveTurns, setLiveTurns] = useState<Record<string, LiveTurn>>({});
  const [queuedMessages, setQueuedMessages] = useState<QueuedMessage[]>([]);
  const [view, setView] = useState<AppView>("chat");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [approvalQueue, setApprovalQueue] = useState<ServerRequest[]>([]);
  const [questionQueue, setQuestionQueue] = useState<ServerRequest[]>([]);
  const [draftControls, setDraftControls] = useState<DraftControls>(INITIAL_DRAFT);
  const [pendingAttachments, setPendingAttachments] = useState<AttachmentMeta[]>([]);
  const [sessionToDelete, setSessionToDelete] = useState<SessionSummary | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);

  const activeSessionRef = useRef<string | null>(null);
  const liveTurnsRef = useRef<Record<string, LiveTurn>>({});
  const sessionLoadSeqRef = useRef(0);
  const attachmentEpochRef = useRef(0);
  const draftControlsRef = useRef<DraftControls>(INITIAL_DRAFT);
  const pendingAttachmentsRef = useRef<AttachmentMeta[]>([]);
  const queuedMessagesRef = useRef<QueuedMessage[]>([]);
  const drainingSessionsRef = useRef<Set<string>>(new Set());
  const queueDrainRef = useRef<(sessionId: string) => void>(() => undefined);
  const draftInitializedRef = useRef(false);
  const liveTurn = activeSessionId ? liveTurns[activeSessionId] ?? null : null;

  useEffect(() => {
    activeSessionRef.current = activeSessionId;
  }, [activeSessionId]);
  useEffect(() => {
    draftControlsRef.current = draftControls;
  }, [draftControls]);
  useEffect(() => {
    pendingAttachmentsRef.current = pendingAttachments;
  }, [pendingAttachments]);
  useEffect(() => {
    queuedMessagesRef.current = queuedMessages;
  }, [queuedMessages]);

  // Boot: start the transport, then load first-run state.
  useEffect(() => {
    let disposed = false;
    void (async () => {
      try {
        const transport = await getBridge();
        await transport.start();
        const [helloRes, settingsRes, extensionsRes, skillsRes, sessionsRes, runsRes] =
          await Promise.all([
          transport.request<HelloInfo>("system.hello"),
          transport.request<ModelSettings>("settings.get"),
          transport.request<ExtensionSummary[]>("extensions.list"),
          transport.request<SkillSummary[]>("extensions.list_skills"),
          transport.request<SessionSummary[]>("sessions.list"),
          transport.request<RunRecord[]>("runs.list", { limit: 100 }),
        ]);
        if (disposed) return;
        setHello(helloRes);
        setSettings(settingsRes);
        setExtensions(extensionsRes);
        setSkills(skillsRes);
        setSessions(sessionsRes);
        setRuns(runsRes);
        setMode(transport.mode);
        if (sessionsRes.length > 0) {
          const first = sessionsRes[0];
          const session = await transport.request<{ messages?: ChatMessage[] }>("sessions.get", {
            session_id: first.id,
          });
          if (disposed) return;
          setActiveSessionId(first.id);
          activeSessionRef.current = first.id;
          setMessages(session.messages ?? []);
        }
        setBridge(transport);
        setConnected(true);
        setBootState("ready");
      } catch (error) {
        if (disposed) return;
        setBootError(errorMessage(error));
        setBootState("error");
      }
    })();
    return () => {
      disposed = true;
    };
  }, []);

  useEffect(() => {
    if (!bridge || bridge.mode !== "desktop") return;
    const handleUnload = () => {
      void bridge.stop();
    };
    window.addEventListener("beforeunload", handleUnload);
    return () => {
      window.removeEventListener("beforeunload", handleUnload);
    };
  }, [bridge]);

  // Initialize the draft controls from the first settings view and recover if
  // the selected draft provider is deleted while composing.
  useEffect(() => {
    if (!settings) return;
    const providers = settings.providers ?? [];
    const defaultProvider =
      providers.find((provider) => provider.is_default) ??
      providers.find((provider) => provider.id === settings.default_provider_id) ??
      providers[0];
    setDraftControls((previous) => {
      if (draftInitializedRef.current && providers.some((p) => p.id === previous.provider_id)) {
        return previous;
      }
      draftInitializedRef.current = true;
      return {
        workspace: settings.default_workspace ?? previous.workspace ?? "",
        provider_id: defaultProvider?.id ?? "",
        model: defaultProvider?.model ?? "",
        reasoning_effort: "default",
        permission_mode: "workspace_write",
      };
    });
  }, [settings]);

  const refreshSessions = useCallback(async () => {
    if (!bridge) return;
    try {
      setSessions(await bridge.request<SessionSummary[]>("sessions.list"));
    } catch (error) {
      console.warn("refresh sessions failed", error);
    }
  }, [bridge]);

  const refreshExtensions = useCallback(async () => {
    if (!bridge) return;
    try {
      const [nextExtensions, nextSkills] = await Promise.all([
        bridge.request<ExtensionSummary[]>("extensions.list"),
        bridge.request<SkillSummary[]>("extensions.list_skills"),
      ]);
      setExtensions(nextExtensions);
      setSkills(nextSkills);
    } catch (error) {
      console.warn("refresh extensions failed", error);
    }
  }, [bridge]);

  const refreshRuns = useCallback(async () => {
    if (!bridge) return;
    try {
      setRuns(await bridge.request<RunRecord[]>("runs.list", { limit: 100 }));
    } catch (error) {
      console.warn("refresh runs failed", error);
    }
  }, [bridge]);

  const commitLiveTurns = useCallback(
    (updater: (turns: Record<string, LiveTurn>) => Record<string, LiveTurn>) => {
      const next = updater(liveTurnsRef.current);
      liveTurnsRef.current = next;
      setLiveTurns(next);
    },
    [],
  );

  const updateLive = useCallback(
    (payload: EventPayload, updater: (turn: LiveTurn) => LiveTurn) => {
      const sessionId = typeof payload.session_id === "string" ? payload.session_id : null;
      const runId = typeof payload.run_id === "string" ? payload.run_id : null;
      if (!sessionId) return;
      commitLiveTurns((previous) => {
        const turn = previous[sessionId];
        if (!turn) return previous;
        if (runId && turn.runId && turn.runId !== runId) return previous;
        const withRun = !turn.runId && runId ? { ...turn, runId } : turn;
        return { ...previous, [sessionId]: updater(withRun) };
      });
    },
    [commitLiveTurns],
  );

  const handleEvent = useCallback(
    (event: EventPayload) => {
      const type = event.type;
      const sessionId = typeof event.session_id === "string" ? event.session_id : "";
      switch (type) {
        case "run.started":
          updateLive(event, (turn) => ({ ...turn, status: "running" }));
          break;
        case "message.delta": {
          const delta = typeof event.delta === "string" ? event.delta : "";
          if (!delta) break;
          updateLive(event, (turn) => ({ ...turn, assistantText: turn.assistantText + delta }));
          break;
        }
        case "reasoning.delta": {
          const delta = typeof event.delta === "string" ? event.delta : "";
          if (!delta) break;
          updateLive(event, (turn) => ({ ...turn, reasoningText: turn.reasoningText + delta }));
          break;
        }
        case "tool.started": {
          const id =
            typeof event.tool_call_id === "string"
              ? event.tool_call_id
              : `${String(event.run_id ?? "")}-${String(event.name ?? "tool")}`;
          const call: ToolCallView = {
            id,
            name: String(event.name ?? "tool"),
            input: event.input,
            status: "running",
          };
          updateLive(event, (turn) => ({
            ...turn,
            toolCalls: [...turn.toolCalls.filter((item) => item.id !== id), call],
          }));
          break;
        }
        case "gpu.status": {
          const message = typeof event.message === "string" ? event.message : "";
          updateLive(event, (turn) => ({ ...turn, gpuStatus: message || undefined }));
          break;
        }
        case "deliverables.updated": {
          const deliverables = Array.isArray(event.deliverables)
            ? (event.deliverables as DeliverableMeta[])
            : [];
          updateLive(event, (turn) => ({ ...turn, deliverables }));
          break;
        }
        case "tool.finished": {
          const id = typeof event.tool_call_id === "string" ? event.tool_call_id : "";
          updateLive(event, (turn) => ({
            ...turn,
            toolCalls: turn.toolCalls.map((item) =>
              item.id === id
                ? {
                  ...item,
                  status: event.is_error ? "error" : "done",
                  duration_ms:
                    typeof event.duration_ms === "number" ? event.duration_ms : item.duration_ms,
                  error_code:
                    typeof event.error_code === "string" ? event.error_code : null,
                  job_id: typeof event.job_id === "string" ? event.job_id : null,
                  output:
                      typeof event.output === "string"
                        ? event.output
                        : JSON.stringify(event.output ?? ""),
                  }
                : item,
            ),
          }));
          break;
        }
        case "run.finished":
          updateLive(event, (turn) => ({ ...turn, status: "completed" }));
          void refreshSessions();
          void refreshRuns();
          if (sessionId) queueDrainRef.current(sessionId);
          break;
        case "run.failed": {
          const message = String(event.error ?? "运行失败");
          updateLive(event, (turn) => ({ ...turn, status: "failed", error: message }));
          void refreshSessions();
          void refreshRuns();
          toast.error("运行没有完成", { description: message });
          if (sessionId) queueDrainRef.current(sessionId);
          break;
        }
        case "run.cancelled": {
          updateLive(event, (turn) => ({ ...turn, status: "cancelled" }));
          setApprovalQueue((queue) =>
            queue.filter((item) => String(item.params.session_id ?? "") !== sessionId),
          );
          setQuestionQueue((queue) =>
            queue.filter((item) => String(item.params.session_id ?? "") !== sessionId),
          );
          void refreshSessions();
          void refreshRuns();
          toast.info("对话已终止", { description: "当前生成已停止，可以继续发送消息。" });
          if (sessionId) queueDrainRef.current(sessionId);
          break;
        }
        case "extension.changed":
          void refreshExtensions();
          break;
        case "settings.changed": {
          const { type: _type, ...rest } = event;
          setSettings(rest as unknown as ModelSettings);
          void refreshSessions();
          break;
        }
        default:
          break;
      }
    },
    [refreshExtensions, refreshRuns, refreshSessions, updateLive],
  );

  const handleServerRequest = useCallback((request: ServerRequest) => {
    if (request.method === "approval.request") {
      setApprovalQueue((queue) => [...queue, request]);
    } else if (request.method === "user.question") {
      setQuestionQueue((queue) => [...queue, request]);
    }
  }, []);

  useEffect(() => {
    if (!bridge) return;
    const offEvent = bridge.onEvent(handleEvent);
    const offRequest = bridge.onServerRequest(handleServerRequest);
    const offStatus = bridge.onStatus((status) => {
      setConnected(status.connected);
      if (!status.connected && status.message) {
        setConnectionError(status.message);
      }
    });
    return () => {
      offEvent();
      offRequest();
      offStatus();
    };
  }, [bridge, handleEvent, handleServerRequest]);

  const handleDecision = useCallback(
    async (decision: ApprovalChoice) => {
      const current = approvalQueue[0];
      if (!current || !bridge) return;
      try {
        await bridge.respond(current.id, { decision });
        setApprovalQueue((queue) => queue.filter((item) => item.id !== current.id));
      } catch (error) {
        toast.error("无法提交权限决定", { description: errorMessage(error) });
      }
    },
    [approvalQueue, bridge],
  );

  const handleAnswer = useCallback(
    async (answer: string) => {
      const current = questionQueue[0];
      if (!current || !bridge) return;
      try {
        await bridge.respond(current.id, { answer });
        setQuestionQueue((queue) => queue.filter((item) => item.id !== current.id));
      } catch (error) {
        toast.error("无法提交回答", { description: errorMessage(error) });
      }
    },
    [bridge, questionQueue],
  );

  const defaultProvider = (() => {
    if (!settings) return null;
    return (
      settings.providers.find((provider) => provider.is_default) ??
      settings.providers.find((provider) => provider.id === settings.default_provider_id) ??
      settings.providers[0] ??
      null
    );
  })();
  const activeSession = sessions.find((session) => session.id === activeSessionId) ?? null;

  const ensureSession = useCallback(async (): Promise<string | null> => {
    if (!bridge) return null;
    if (activeSessionRef.current) return activeSessionRef.current;
    const controls = draftControlsRef.current;
    try {
      const created = await bridge.request<SessionSummary>("sessions.create", {
        title: "New chat",
        workspace: controls.workspace || settings?.default_workspace || undefined,
        permission_mode: controls.permission_mode,
        provider_id: controls.provider_id || undefined,
        model: controls.model || undefined,
        reasoning_effort: controls.reasoning_effort || undefined,
      });
      activeSessionRef.current = created.id;
      setActiveSessionId(created.id);
      setSessions((previous) => [created, ...previous]);
      setMessages([]);
      return created.id;
    } catch (error) {
      toast.error("无法准备会话", { description: errorMessage(error) });
      return null;
    }
  }, [bridge, settings]);

  const discardPendingAttachments = useCallback(async () => {
    attachmentEpochRef.current += 1;
    const items = pendingAttachmentsRef.current;
    if (items.length === 0) return;
    const sessionId = activeSessionRef.current;
    setPendingAttachments([]);
    if (!bridge || !sessionId) return;
    await Promise.all(
      items.map((item) =>
        bridge
          .request("attachments.remove", {
            session_id: sessionId,
            attachment_id: item.id,
          })
          .catch(() => undefined),
      ),
    );
  }, [bridge]);

  const addAttachments = useCallback(
    async (inputs: AttachmentInput[]) => {
      if (!bridge || inputs.length === 0) return;
      const remaining = 10 - pendingAttachmentsRef.current.length;
      if (remaining <= 0) {
        toast.info("每条消息最多添加 10 个附件");
        return;
      }
      if (inputs.length > remaining) {
        toast.info(`每条消息最多 10 个附件，已忽略超出的 ${inputs.length - remaining} 个`);
      }
      const generation = attachmentEpochRef.current;
      const sessionId = await ensureSession();
      if (!sessionId) return;
      if (generation !== attachmentEpochRef.current || activeSessionRef.current !== sessionId) {
        return;
      }
      const added: AttachmentMeta[] = [];
      for (const input of inputs.slice(0, remaining)) {
        try {
          const meta = await bridge.request<AttachmentMeta>("attachments.add", {
            session_id: sessionId,
            ...input,
          });
          added.push(meta);
          if (generation !== attachmentEpochRef.current || activeSessionRef.current !== sessionId) {
            break;
          }
        } catch (error) {
          if (generation === attachmentEpochRef.current && activeSessionRef.current === sessionId) {
            toast.error("附件添加失败", {
              description: `${input.name ?? "文件"}：${errorMessage(error)}`,
            });
          }
        }
      }
      if (generation !== attachmentEpochRef.current || activeSessionRef.current !== sessionId) {
        await Promise.all(
          added.map((item) =>
            bridge
              .request("attachments.remove", {
                session_id: sessionId,
                attachment_id: item.id,
              })
              .catch(() => undefined),
          ),
        );
        return;
      }
      if (added.length > 0) {
        setPendingAttachments((previous) => [...previous, ...added]);
        void refreshSessions();
      }
    },
    [bridge, ensureSession, refreshSessions],
  );

  const pickAttachments = useCallback(async () => {
    try {
      const inputs = await pickAttachmentInputs();
      if (inputs.length > 0) await addAttachments(inputs);
    } catch (error) {
      toast.error("无法选择附件", { description: errorMessage(error) });
    }
  }, [addAttachments]);

  const removePendingAttachment = useCallback(
    async (attachmentId: string) => {
      if (!bridge) return;
      const sessionId = activeSessionRef.current;
      if (!sessionId) {
        setPendingAttachments((previous) =>
          previous.filter((item) => item.id !== attachmentId),
        );
        return;
      }
      try {
        await bridge.request("attachments.remove", {
          session_id: sessionId,
          attachment_id: attachmentId,
        });
        setPendingAttachments((previous) =>
          previous.filter((item) => item.id !== attachmentId),
        );
      } catch (error) {
        toast.error("移除附件失败", { description: errorMessage(error) });
      }
    },
    [bridge],
  );

  const updateSessionControls = useCallback(
    async (patch: Record<string, unknown>): Promise<boolean> => {
      if (!bridge) return false;
      if (!activeSessionRef.current) {
        setDraftControls((previous) => ({ ...previous, ...patch }));
        return true;
      }
      if (
        activeSessionRef.current &&
        liveTurnsRef.current[activeSessionRef.current]?.status === "running"
      ) {
        toast.info("运行期间不能更改模型、权限模式或工作区");
        return false;
      }
      const sessionId = activeSessionRef.current;
      try {
        const updated = await bridge.request<SessionSummary>("sessions.update", {
          session_id: sessionId,
          ...patch,
        });
        setSessions((previous) =>
          previous.map((session) => (session.id === sessionId ? updated : session)),
        );
        return true;
      } catch (error) {
        toast.error("更新会话设置失败", { description: errorMessage(error) });
        return false;
      }
    },
    [bridge],
  );

  const changeModel = useCallback(
    async (providerId: string, model: string) => {
      await updateSessionControls({ provider_id: providerId, model });
    },
    [updateSessionControls],
  );

  const changeReasoning = useCallback(
    async (effort: string) => {
      await updateSessionControls({ reasoning_effort: effort });
    },
    [updateSessionControls],
  );

  const changePermissionMode = useCallback(
    async (nextMode: PermissionMode) => {
      if (nextMode === "full_access") {
        toast.warning("已启用完全权限", {
          description:
            "内置文件工具可访问工作区外，但这不是系统沙箱；Shell/Python 仍逐次确认，插件声明范围不会扩大。",
        });
      }
      await updateSessionControls({ permission_mode: nextMode });
    },
    [updateSessionControls],
  );

  const changeWorkspace = useCallback(async () => {
    if (
      activeSessionRef.current &&
      liveTurnsRef.current[activeSessionRef.current]?.status === "running"
    ) {
      return;
    }
    let selected: string | null = null;
    try {
      if (bridge?.mode === "desktop") {
        selected = await pickDirectory();
      } else {
        selected = draftControlsRef.current.workspace || settings?.default_workspace || null;
        if (!selected) {
          toast.info("演示模式没有可选择的工作区");
          return;
        }
      }
    } catch (error) {
      toast.error("无法选择工作区", { description: errorMessage(error) });
      return;
    }
    if (!selected) return;
    await updateSessionControls({ workspace: selected });
  }, [bridge, settings, updateSessionControls]);

  const commitQueue = useCallback(
    (updater: (queue: QueuedMessage[]) => QueuedMessage[]) => {
      const next = updater(queuedMessagesRef.current);
      queuedMessagesRef.current = next;
      setQueuedMessages(next);
    },
    [],
  );

  const startRunForSession = useCallback(
    async (
      sessionId: string,
      text: string,
      attachments: AttachmentMeta[],
      showLive: boolean,
    ): Promise<{ ok: boolean; error?: unknown }> => {
      if (!bridge) return { ok: false };
      const loadSeq = sessionLoadSeqRef.current;
      if (showLive) {
        try {
          const session = await bridge.request<{ messages?: ChatMessage[] }>("sessions.get", {
            session_id: sessionId,
          });
          if (activeSessionRef.current === sessionId && sessionLoadSeqRef.current === loadSeq) {
            setMessages(session.messages ?? []);
          }
        } catch (error) {
          return { ok: false, error };
        }
      }
      const turn: LiveTurn = {
        runId: "",
        sessionId,
        userText: text,
        assistantText: "",
        reasoningText: "",
        attachments,
        toolCalls: [],
        deliverables: [],
        status: "running",
        startedAt: Date.now(),
      };
      // Every run gets a live entry, including a queued run in a background
      // session. Selecting that session later then shows the same live turn.
      commitLiveTurns((turns) => ({ ...turns, [sessionId]: turn }));
      try {
        const response = await bridge.request<{ run_id: string }>("chat.send", {
          session_id: sessionId,
          text,
          attachment_ids: attachments.map((item) => item.id),
        });
        commitLiveTurns((turns) => {
          const current = turns[sessionId];
          if (!current) return turns;
          return {
            ...turns,
            [sessionId]: { ...current, runId: current.runId || response.run_id },
          };
        });
        return { ok: true };
      } catch (error) {
        commitLiveTurns((turns) => {
          if (!turns[sessionId]) return turns;
          const next = { ...turns };
          delete next[sessionId];
          return next;
        });
        return { ok: false, error };
      }
    },
    [bridge, commitLiveTurns],
  );

  const sendMessage = useCallback(
    async (text: string): Promise<boolean> => {
      if (!bridge) return false;
      const trimmed = text.trim();
      const attachments = pendingAttachmentsRef.current;
      if (!trimmed && attachments.length === 0) return false;
      const sessionId = await ensureSession();
      if (!sessionId) return false;
      const activeRun = liveTurnsRef.current[sessionId];
      if (activeRun?.status === "running") {
        const item: QueuedMessage = {
          id: `queued-${Date.now()}-${Math.random().toString(36).slice(2)}`,
          sessionId,
          text: trimmed,
          attachments,
        };
        commitQueue((queue) => [...queue, item]);
        attachmentEpochRef.current += 1;
        pendingAttachmentsRef.current = [];
        setPendingAttachments([]);
        toast.info("消息已插入", { description: "当前回复结束后会自动发送。" });
        return true;
      }
      const result = await startRunForSession(sessionId, trimmed, attachments, true);
      if (!result.ok) {
        toast.error("消息没有发送", { description: errorMessage(result.error) });
        return false;
      }
      attachmentEpochRef.current += 1;
      pendingAttachmentsRef.current = [];
      setPendingAttachments([]);
      return true;
    },
    [bridge, commitQueue, ensureSession, startRunForSession],
  );

  const drainQueue = useCallback(
    async (sessionId: string) => {
      if (!bridge) return;
      if (drainingSessionsRef.current.has(sessionId)) return;
      const item = queuedMessagesRef.current.find((entry) => entry.sessionId === sessionId);
      if (!item) return;
      drainingSessionsRef.current.add(sessionId);
      commitQueue((queue) => queue.filter((entry) => entry.id !== item.id));
      try {
        const showLive = activeSessionRef.current === sessionId;
        const result = await startRunForSession(sessionId, item.text, item.attachments, showLive);
        if (!result.ok) {
          commitQueue((queue) => [item, ...queue]);
          const message = errorMessage(result.error);
          if (message.includes("active run")) {
            window.setTimeout(() => queueDrainRef.current(sessionId), 160);
          } else if (showLive) {
            toast.error("插入的消息没有发送", { description: message });
          }
        }
      } finally {
        drainingSessionsRef.current.delete(sessionId);
      }
    },
    [bridge, commitQueue, startRunForSession],
  );
  queueDrainRef.current = (sessionId) => {
    void drainQueue(sessionId);
  };

  const stopRun = useCallback(async () => {
    if (!bridge) return;
    const sessionId = activeSessionRef.current;
    if (!sessionId) return;
    try {
      await bridge.request<{ cancelled: boolean }>("chat.cancel", { session_id: sessionId });
    } catch (error) {
      toast.error("终止失败", { description: errorMessage(error) });
    }
  }, [bridge]);

  const selectSession = useCallback(
    async (sessionId: string) => {
      if (!bridge) return;
      sessionLoadSeqRef.current += 1;
      const loadSeq = sessionLoadSeqRef.current;
      void discardPendingAttachments();
      const switching = activeSessionRef.current !== sessionId;
      setView("chat");
      activeSessionRef.current = sessionId;
      setActiveSessionId(sessionId);
      if (switching) setMessages([]);
      try {
        const session = await bridge.request<{ messages?: ChatMessage[] }>("sessions.get", {
          session_id: sessionId,
        });
        if (loadSeq !== sessionLoadSeqRef.current || activeSessionRef.current !== sessionId) return;
        setMessages(session.messages ?? []);
        const currentLive = liveTurnsRef.current[sessionId];
        if (currentLive && currentLive.status !== "running") {
          commitLiveTurns((turns) => {
            if (!turns[sessionId] || turns[sessionId].status === "running") return turns;
            const next = { ...turns };
            delete next[sessionId];
            return next;
          });
        }
      } catch (error) {
        if (loadSeq === sessionLoadSeqRef.current && activeSessionRef.current === sessionId) {
          toast.error("无法读取会话", { description: errorMessage(error) });
        }
      }
    },
    [bridge, commitLiveTurns, discardPendingAttachments],
  );

  const newChat = useCallback(() => {
    sessionLoadSeqRef.current += 1;
    void discardPendingAttachments();
    setView("chat");
    setActiveSessionId(null);
    activeSessionRef.current = null;
    setMessages([]);
    setDraftControls({
      workspace: settings?.default_workspace ?? hello?.workspace ?? "",
      provider_id: defaultProvider?.id ?? "",
      model: defaultProvider?.model ?? "",
      reasoning_effort: "default",
      permission_mode: "workspace_write",
    });
  }, [defaultProvider, discardPendingAttachments, hello, settings]);

  const renameSession = useCallback(
    async (sessionId: string, title: string): Promise<boolean> => {
      if (!bridge) return false;
      try {
        const updated = await bridge.request<SessionSummary>("sessions.update", {
          session_id: sessionId,
          title,
        });
        setSessions((previous) =>
          previous.map((session) => (session.id === sessionId ? updated : session)),
        );
        return true;
      } catch (error) {
        toast.error("重命名失败", { description: errorMessage(error) });
        return false;
      }
    },
    [bridge],
  );

  const confirmDeleteSession = useCallback(async () => {
    if (!bridge || !sessionToDelete) return;
    const sessionId = sessionToDelete.id;
    setDeletingSession(true);
    try {
      await bridge.request("sessions.delete", { session_id: sessionId });
      setSessions((previous) => previous.filter((session) => session.id !== sessionId));
      commitQueue((queue) => queue.filter((item) => item.sessionId !== sessionId));
      commitLiveTurns((turns) => {
        if (!turns[sessionId]) return turns;
        const next = { ...turns };
        delete next[sessionId];
        return next;
      });
      setSessionToDelete(null);
      if (activeSessionRef.current === sessionId) {
        sessionLoadSeqRef.current += 1;
        activeSessionRef.current = null;
        setActiveSessionId(null);
        setMessages([]);
        setPendingAttachments([]);
        setDraftControls((previous) => ({ ...previous }));
      }
      void refreshRuns();
      void refreshSessions();
      toast.success("会话已删除");
    } catch (error) {
      toast.error("删除会话失败", { description: errorMessage(error) });
    } finally {
      setDeletingSession(false);
    }
  }, [bridge, commitLiveTurns, commitQueue, refreshRuns, refreshSessions, sessionToDelete]);

  const navigate = useCallback((next: AppView) => {
    setView(next);
  }, []);

  const applySettings = useCallback(
    (next: ModelSettings) => {
      setSettings(next);
      void refreshSessions();
    },
    [refreshSessions],
  );

  const runActive = liveTurn?.status === "running";
  const runningSessionIds = new Set(
    Object.entries(liveTurns)
      .filter(([, turn]) => turn.status === "running")
      .map(([sessionId]) => sessionId),
  );

  if (bootState !== "ready" || !bridge) {
    const failed = bootState === "error" || (!connected && mode === "desktop");
    return (
      <div className="boot-screen">
        <BrandMark size={54} />
        <h1>{failed ? "CCWerner 无法启动" : "正在启动 CCWerner"}</h1>
        {failed ? (
          <>
            <p>{bootError || connectionError || "sidecar 后端没有连接成功。"}</p>
            <Button
              variant="primary"
              pill
              icon={<RefreshCw size={15} />}
              onClick={() => window.location.reload()}
            >
              重新加载
            </Button>
          </>
        ) : (
          <p className="boot-loading">
            <Spinner size={15} />
            正在连接本地 sidecar
          </p>
        )}
        <Toaster theme={resolvedTheme} position="top-center" />
      </div>
    );
  }

  if (bridge.mode === "desktop" && (!connected || connectionError)) {
    return (
      <div className="boot-screen">
        <AlertTriangle size={36} />
        <h1>与 sidecar 的连接已中断</h1>
        <p>{connectionError || "CCWerner 后端已经退出。"}</p>
        <Button
          variant="primary"
          pill
          icon={<RefreshCw size={15} />}
          onClick={() => window.location.reload()}
        >
          重新加载
        </Button>
      </div>
    );
  }

  const activeApproval = (approvalQueue[0]?.params as ApprovalRequestPayload | undefined) ?? null;
  const activeQuestion = (questionQueue[0]?.params as QuestionPayload | undefined) ?? null;

  const controlProviderId = activeSession
    ? activeSession.provider_id || defaultProvider?.id || ""
    : draftControls.provider_id || defaultProvider?.id || "";
  const controlProvider =
    settings?.providers.find((provider) => provider.id === controlProviderId) ??
    defaultProvider ??
    null;
  const controlModel = activeSession
    ? activeSession.model || controlProvider?.model || settings?.model || ""
    : draftControls.model || controlProvider?.model || settings?.model || "";
  const controlReasoning = String(
    (activeSession ? activeSession.reasoning_effort : draftControls.reasoning_effort) || "default",
  );
  const controlPermission = ((activeSession
    ? activeSession.permission_mode
    : draftControls.permission_mode) ?? "workspace_write") as PermissionMode;
  const controlWorkspace =
    (activeSession ? activeSession.workspace : draftControls.workspace) ||
    settings?.default_workspace ||
    hello?.workspace ||
    "";
  const reasoningOptions = settings?.reasoning_effort_options ?? [
    "default",
    "none",
    "low",
    "medium",
    "high",
    "xhigh",
  ];

  return (
    <div className="app-shell">
      <Sidebar
        collapsed={sidebarCollapsed}
        onToggleCollapsed={() => setSidebarCollapsed((value) => !value)}
        view={view}
        onNavigate={navigate}
        sessions={sessions}
        activeSessionId={activeSessionId}
        onSelectSession={(id) => void selectSession(id)}
        onNewChat={newChat}
        onRenameSession={renameSession}
        onRequestDeleteSession={setSessionToDelete}
      runningSessionIds={runningSessionIds}
        mode={bridge.mode}
        connected={connected}
      />
      <main className="app-main">
        {view === "chat" && (
          <ChatPage
            messages={messages}
            liveTurn={liveTurn}
            activeSessionId={activeSessionId}
            sessions={sessions}
            workspace={controlWorkspace}
            providers={settings?.providers ?? []}
            providerId={controlProvider?.id ?? controlProviderId}
            modelName={controlModel}
            reasoningEffort={controlReasoning}
            reasoningOptions={reasoningOptions}
            permissionMode={controlPermission}
            pendingAttachments={pendingAttachments}
            queuedMessages={queuedMessages.filter(
              (item) => item.sessionId === activeSessionId,
            )}
            showReasoning={settings?.show_reasoning !== false}
            busy={runActive}
            onSend={sendMessage}
            onStop={stopRun}
            onOpenSkills={() => setView("skills")}
            onModelChange={changeModel}
            onReasoningChange={changeReasoning}
            onPermissionChange={changePermissionMode}
            onWorkspaceChange={changeWorkspace}
            onPickAttachments={pickAttachments}
            onRemoveAttachment={removePendingAttachment}
          />
        )}
        {view === "skills" && (
          <SkillsPage
            key="skills"
            bridge={bridge}
            skills={skills}
            extensions={extensions}
            onChanged={refreshExtensions}
          />
        )}
        {view === "plugins" && (
          <PluginsPage
            key="plugins"
            bridge={bridge}
            extensions={extensions}
            onChanged={refreshExtensions}
          />
        )}
        {view === "runs" && (
          <RunsPage
            bridge={bridge}
            runs={runs}
            sessions={sessions}
            onRefresh={refreshRuns}
          />
        )}
        {view === "settings" && (
          <SettingsPage
            bridge={bridge}
            settings={settings}
            hello={hello}
            mode={bridge.mode}
            theme={theme}
            onThemeChange={setTheme}
            onSettingsUpdated={applySettings}
          />
        )}
      </main>

      <ApprovalSheet
        request={activeApproval}
        requestKey={approvalQueue[0]?.id ?? ""}
        onDecision={handleDecision}
      />
      <QuestionSheet
        request={activeQuestion}
        requestKey={questionQueue[0]?.id ?? ""}
        onAnswer={handleAnswer}
      />
      <ConfirmSheet
        open={sessionToDelete != null}
        onOpenChange={(open) => {
          if (!open) setSessionToDelete(null);
        }}
        title="删除这个会话？"
        description={
          sessionToDelete
            ? `将永久删除“${sessionToDelete.title}”的消息、上下文检查点、运行记录、权限审计和附件，无法恢复。`
            : ""
        }
        confirmLabel="删除会话"
        busy={deletingSession}
        onConfirm={() => void confirmDeleteSession()}
      />
      <Toaster theme={resolvedTheme} position="top-center" />
    </div>
  );
}
