export type ChatMode = "AI_CHAT" | "HUMAN_CHAT";

export interface HumanMessageEvent {
    text: string;
    sender: string;
    agentName?: string;
}

export interface StateChangeEvent {
    state: ChatMode;
    reason?: string;
    text?: string;
}

export interface TypingEvent {
    agentName?: string;
    typingIndicator?: string | null;
}

export interface ChatClientHandlers {
    // AI Mode callbacks
    onAiChunk?: (chunk: string) => void;
    onAiResponse: (fullText: string) => Promise<void> | void;
    onAiComplete: () => Promise<void> | void;

    // Human Mode & Global callbacks
    onHumanMessage: (event: HumanMessageEvent) => Promise<void> | void;
    onStateChange: (event: StateChangeEvent) => Promise<void> | void;
    onTyping?: (event: TypingEvent) => void;
    onIdleTimeout?: () => void;
    onError: (error: Error) => void;
}

export interface ChatClientOptions {
    aiFirstChunkTimeoutMs?: number; // Default: 60_000 (allows for AgentCore + RDS/CRM tool calls)
    aiStreamSilenceTimeoutMs?: number; // Default: 45_000
    humanIdleTimeoutMs?: number; // Default: 20 * 60_000 (20 mins)
}

interface WebSocketFrame {
    type?: string;
    text?: string;
    message?: string;
    sender?: string;
    state?: string;
    reason?: string;
    metadata?: {
        agent_name?: string;
        typing_indicator?: string | null;
    };
}

export class ChatClient {
    private url: string;
    private authToken: string;
    private handlers: ChatClientHandlers;
    private options: Required<ChatClientOptions>;

    private ws: WebSocket | null = null;
    private mode: ChatMode = "AI_CHAT";
    private isAiGenerating = false;
    private aiBuffer = "";
    private pendingPayloads: string[] = [];

    private aiTimeout: ReturnType<typeof setTimeout> | null = null;
    private humanIdleTimeout: ReturnType<typeof setTimeout> | null = null;

    constructor(
        url: string,
        authToken: string,
        handlers: ChatClientHandlers,
        options: ChatClientOptions = {}
    ) {
        if (!url) throw new Error("Configuration error: url is missing.");
        if (!authToken) {
            throw new Error("Configuration error: PUBLIC_WEBSOCKET_AUTH_TOKEN is missing.");
        }

        this.url = url;
        this.authToken = authToken;
        this.handlers = handlers;
        this.options = {
            aiFirstChunkTimeoutMs: options.aiFirstChunkTimeoutMs ?? 60_000,
            aiStreamSilenceTimeoutMs: options.aiStreamSilenceTimeoutMs ?? 45_000,
            humanIdleTimeoutMs: options.humanIdleTimeoutMs ?? 20 * 60_000,
        };
    }

    get currentMode(): ChatMode {
        return this.mode;
    }

    get isBusy(): boolean {
        return this.mode === "AI_CHAT" && this.isAiGenerating;
    }

    setMode(mode: ChatMode) {
        if (this.mode !== mode) {
            console.log(`[WebSocket] Mode switched: ${this.mode} -> ${mode}`);
        }
        this.mode = mode;
        if (mode === "HUMAN_CHAT") {
            this.clearAiTimeout();
            this.isAiGenerating = false;
            this.aiBuffer = "";
            this.resetHumanIdleTimer();
        } else {
            this.clearHumanIdleTimer();
        }
    }

    sendMessage(message: string, threadId: string) {
        if (this.mode === "AI_CHAT" && this.isAiGenerating) {
            throw new Error("Cannot send message while AI is generating a response.");
        }

        try {
            this.ensureConnected();

            const payload = JSON.stringify({ message, thread_id: threadId });

            if (this.mode === "AI_CHAT") {
                this.isAiGenerating = true;
                this.aiBuffer = "";
                this.startAiTimeout(this.options.aiFirstChunkTimeoutMs);
            } else {
                this.resetHumanIdleTimer();
            }

            if (this.ws!.readyState === WebSocket.OPEN) {
                this.ws!.send(payload);
            } else if (this.ws!.readyState === WebSocket.CONNECTING) {
                this.pendingPayloads.push(payload);
            } else {
                throw new Error("WebSocket is in a closing or closed state.");
            }
        } catch (error) {
            this.isAiGenerating = false;
            this.clearAiTimeout();
            this.reportSafeError(error);
        }
    }

    disconnect(code = 1000, reason = "Client disconnected") {
        this.clearAiTimeout();
        this.clearHumanIdleTimer();
        this.pendingPayloads = [];
        this.isAiGenerating = false;
        this.aiBuffer = "";

        if (this.ws) {
            this.detachListeners(this.ws);
            if (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING) {
                this.ws.close(code, reason);
            }
            this.ws = null;
        }
    }

    private ensureConnected() {
        if (
            this.ws &&
            (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)
        ) {
            return;
        }

        const socketUrl = new URL(this.url);
        socketUrl.searchParams.set("auth_token", this.authToken);

        const socket = new WebSocket(socketUrl.toString());
        socket.addEventListener("open", this.handleOpen);
        socket.addEventListener("message", this.handleMessage);
        socket.addEventListener("error", this.handleError);
        socket.addEventListener("close", this.handleClose);

        this.ws = socket;
    }

    private detachListeners(socket: WebSocket) {
        socket.removeEventListener("open", this.handleOpen);
        socket.removeEventListener("message", this.handleMessage);
        socket.removeEventListener("error", this.handleError);
        socket.removeEventListener("close", this.handleClose);
    }

    private handleOpen = () => {
        console.log("[WebSocket] Connected successfully.");
        while (this.pendingPayloads.length > 0 && this.ws?.readyState === WebSocket.OPEN) {
            const payload = this.pendingPayloads.shift()!;
            this.ws.send(payload);
        }
    };

    private handleMessage = async (event: MessageEvent) => {
        let frame: WebSocketFrame;
        try {
            frame = JSON.parse(event.data);
        } catch {
            console.error("[WebSocket] Failed to parse frame. Raw data:", event.data);
            return;
        }

        switch (frame.type) {
            case "chunk":
                if (this.mode !== "AI_CHAT") return;
                this.aiBuffer += frame.text ?? "";
                this.handlers.onAiChunk?.(frame.text ?? "");
                this.startAiTimeout(this.options.aiStreamSilenceTimeoutMs);
                break;

            case "done":
                if (this.mode !== "AI_CHAT") return;
                await this.finalizeAiTurn();
                break;

            case "human_message":
                this.resetHumanIdleTimer();
                await this.handlers.onHumanMessage({
                    text: frame.text ?? frame.message ?? "",
                    sender: frame.sender ?? "adviser",
                    agentName: frame.metadata?.agent_name,
                });
                break;

            case "state_change": {
                const nextState = frame.state as ChatMode;
                if (nextState === "AI_CHAT" || nextState === "HUMAN_CHAT") {
                    this.setMode(nextState);
                }
                await this.handlers.onStateChange({
                    state: nextState,
                    reason: frame.reason,
                    text: frame.text ?? frame.message,
                });
                break;
            }

            case "typing": {
                this.resetHumanIdleTimer();
                const rawIndicator = frame.metadata?.typing_indicator;
                const normalisedIndicator =
                    typeof rawIndicator === "string"
                        ? rawIndicator.trim().toLowerCase()
                        : null;
                this.handlers.onTyping?.({
                    agentName: frame.metadata?.agent_name,
                    typingIndicator: normalisedIndicator,
                });
            break;
        }

            case "error":
                this.isAiGenerating = false;
                this.clearAiTimeout();
                this.handlers.onError(new Error(frame.message || "Server returned an error."));
                break;

            default:
                console.warn("[WebSocket] Unknown frame type received:", frame.type);
        }
    };

    private handleError = () => {
        console.error("[WebSocket Error] Connection failed.");
        this.teardownDeadSocket(new Error("WebSocket connection failed."));
    };

    private handleClose = async (event: CloseEvent) => {
        const wasGeneratingAi = this.mode === "AI_CHAT" && this.isAiGenerating;

        if (event.code !== 1000) {
            console.warn(`[WebSocket Closed] Code: ${event.code}, Reason: ${event.reason || "None"}`);

            // Idle drop between AI turns (e.g. API Gateway 10-min idle timeout):
            // clean up silently so the next sendMessage() reconnects transparently.
            if (this.mode === "AI_CHAT" && !wasGeneratingAi) {
                this.disconnect();
                return;
            }

            this.teardownDeadSocket(new Error(`WebSocket closed unexpectedly (Code: ${event.code})`));
        } else {
            if (wasGeneratingAi) {
                if (this.ws) {
                    this.detachListeners(this.ws);
                    this.ws = null;
                }
                this.pendingPayloads = [];
                await this.finalizeAiTurn();
            } else {
                this.disconnect(1000, "Closed cleanly");
            }
        }
    };

    private teardownDeadSocket(error: Error) {
        this.clearAiTimeout();
        this.clearHumanIdleTimer();
        this.pendingPayloads = [];
        this.isAiGenerating = false;
        this.aiBuffer = "";

        if (this.ws) {
            this.detachListeners(this.ws);
            this.ws = null;
        }
        this.handlers.onError(error);
    }

    private async finalizeAiTurn() {
        this.clearAiTimeout();
        const finalText = this.aiBuffer.trim();
        this.aiBuffer = "";
        this.isAiGenerating = false;

        if (finalText) {
            await this.handlers.onAiResponse(finalText);
        }
        await this.handlers.onAiComplete();
    }

    private startAiTimeout(durationMs: number) {
        this.clearAiTimeout();
        this.aiTimeout = setTimeout(() => {
            console.warn(`[WebSocket] AI silence timeout (${durationMs}ms) reached. Finalizing turn.`);
            this.finalizeAiTurn();
        }, durationMs);
    }

    private clearAiTimeout() {
        if (this.aiTimeout) {
            clearTimeout(this.aiTimeout);
            this.aiTimeout = null;
        }
    }

    private resetHumanIdleTimer() {
        if (this.mode !== "HUMAN_CHAT") return;
        this.clearHumanIdleTimer();
        this.humanIdleTimeout = setTimeout(() => {
            console.warn("[WebSocket] Human chat idle timeout reached. Closing connection.");
            this.disconnect(1000, "Human chat idle timeout");
            this.handlers.onIdleTimeout?.();
        }, this.options.humanIdleTimeoutMs);
    }

    private clearHumanIdleTimer() {
        if (this.humanIdleTimeout) {
            clearTimeout(this.humanIdleTimeout);
            this.humanIdleTimeout = null;
        }
    }

    private reportSafeError(error: unknown) {
        let safeMessage = "An unexpected error occurred.";
        if (error instanceof Error) {
            safeMessage = error.message.replaceAll(this.authToken, "***REDACTED***");
        }
        this.handlers.onError(new Error(safeMessage));
    }
}
