import { vi, expect, describe, it, beforeEach, afterEach } from "vitest";
import {
    ChatClient,
    type ChatClientHandlers,
    type ChatClientOptions,
} from "./chatClient";

// ---------------------------------------------------------------------------
// Mock WebSocket
// ---------------------------------------------------------------------------
type MockCallback = (event: MessageEvent & Event) => void | Promise<void>;

class MockWebSocket {
    static instances: MockWebSocket[] = [];
    static initialReadyState: number = 1; // Default to OPEN

    static readonly CONNECTING = 0;
    static readonly OPEN = 1;
    static readonly CLOSING = 2;
    static readonly CLOSED = 3;

    url: string;
    readyState: number;
    send = vi.fn();
    close = vi.fn();

    private listeners: Record<string, Array<{ callback: MockCallback; once: boolean }>> = {
        open: [],
        message: [],
        error: [],
        close: [],
    };

    constructor(url: string) {
        this.url = url;
        this.readyState = MockWebSocket.initialReadyState;
        MockWebSocket.instances.push(this);
    }

    addEventListener(event: string, callback: MockCallback, options?: { once?: boolean }) {
        if (!this.listeners[event]) this.listeners[event] = [];
        this.listeners[event].push({ callback, once: options?.once ?? false });
    }

    removeEventListener(event: string, callback: MockCallback) {
        if (!this.listeners[event]) return;
        this.listeners[event] = this.listeners[event].filter((l) => l.callback !== callback);
    }

    listenerCount(event: string): number {
        return this.listeners[event]?.length ?? 0;
    }

    private dispatchEvent(event: string, payload?: unknown) {
        const currentListeners = [...(this.listeners[event] ?? [])];
        for (const listener of currentListeners) {
            listener.callback(payload as MessageEvent & Event);
            if (listener.once) {
                this.removeEventListener(event, listener.callback);
            }
        }
    }

    emitOpen() {
        this.readyState = MockWebSocket.OPEN;
        this.dispatchEvent("open");
    }

    emitMessage(data: object | string) {
        const dataStr = typeof data === "string" ? data : JSON.stringify(data);
        this.dispatchEvent("message", { data: dataStr });
    }

    emitError(error: unknown = new Event("error")) {
        this.dispatchEvent("error", error);
    }

    emitClose(code: number, reason = "") {
        this.readyState = MockWebSocket.CLOSED;
        this.dispatchEvent("close", { code, reason });
    }
}

// ---------------------------------------------------------------------------
// Test Helpers
// ---------------------------------------------------------------------------
const MOCK_URL = "wss://api.example.com/ws";
const MOCK_TOKEN = "mock-auth-token";
const THREAD_ID = "thread-1234567890";

const flushMicrotasks = async () => {
    await Promise.resolve();
    await Promise.resolve();
};

const createHandlers = (): ChatClientHandlers => ({
    onAiChunk: vi.fn(),
    onAiResponse: vi.fn(),
    onAiComplete: vi.fn(),
    onHumanMessage: vi.fn(),
    onStateChange: vi.fn(),
    onTyping: vi.fn(),
    onIdleTimeout: vi.fn(),
    onError: vi.fn(),
});

// ---------------------------------------------------------------------------
// Test Suite
// ---------------------------------------------------------------------------
describe("ChatClient", () => {
    let handlers: ChatClientHandlers;
    let client: ChatClient;

    const createClient = (options?: ChatClientOptions) => {
        client?.disconnect();
        return new ChatClient(MOCK_URL, MOCK_TOKEN, handlers, options);
    };

    beforeEach(() => {
        vi.useFakeTimers();
        MockWebSocket.instances = [];
        MockWebSocket.initialReadyState = MockWebSocket.OPEN;
        global.WebSocket = MockWebSocket as unknown as typeof WebSocket;

        handlers = createHandlers();
        client = createClient();
    });

    afterEach(() => {
        client.disconnect();
        vi.restoreAllMocks();
        vi.useRealTimers();
    });

    // -----------------------------------------------------------------------
    // 1. Configuration
    // -----------------------------------------------------------------------
    describe("Configuration", () => {
        it("throws if url is missing", () => {
            expect(() => new ChatClient("", MOCK_TOKEN, handlers)).toThrow(
                "Configuration error: url is missing."
            );
        });

        it("throws if auth token is missing", () => {
            expect(() => new ChatClient(MOCK_URL, "", handlers)).toThrow(
                "Configuration error: PUBLIC_WEBSOCKET_AUTH_TOKEN is missing."
            );
        });

        it("defaults to AI_CHAT mode and not busy", () => {
            expect(client.currentMode).toBe("AI_CHAT");
            expect(client.isBusy).toBe(false);
        });
    });

    // -----------------------------------------------------------------------
    // 2. Connection & Persistent Listener Lifecycle
    // -----------------------------------------------------------------------
    describe("Connection & Listener Lifecycle", () => {
        it("connects with auth_token query param and sends payload immediately when OPEN", () => {
            client.sendMessage("hello", THREAD_ID);

            expect(MockWebSocket.instances).toHaveLength(1);
            const ws = MockWebSocket.instances[0];

            expect(ws.url).toBe(`${MOCK_URL}?auth_token=${MOCK_TOKEN}`);
            expect(ws.send).toHaveBeenCalledWith(
                JSON.stringify({ message: "hello", thread_id: THREAD_ID })
            );
        });

        it("attaches a single persistent set of listeners and isolates buffers across turns", async () => {
            client.sendMessage("turn 1", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({ type: "chunk", text: "Reply 1" });
            ws.emitMessage({ type: "done" });
            await flushMicrotasks();

            client.sendMessage("turn 2", THREAD_ID);
            ws.emitMessage({ type: "chunk", text: "Reply 2" });
            ws.emitMessage({ type: "done" });
            await flushMicrotasks();

            expect(MockWebSocket.instances).toHaveLength(1);
            expect(handlers.onAiResponse).toHaveBeenCalledTimes(2);
            expect(handlers.onAiResponse).toHaveBeenNthCalledWith(1, "Reply 1");
            expect(handlers.onAiResponse).toHaveBeenNthCalledWith(2, "Reply 2");
        });

        it("queues payloads while CONNECTING and flushes them in order on open", () => {
            MockWebSocket.initialReadyState = MockWebSocket.CONNECTING;
            client.setMode("HUMAN_CHAT");

            client.sendMessage("first", THREAD_ID);
            client.sendMessage("second", THREAD_ID);

            const ws = MockWebSocket.instances[0];
            expect(ws.send).not.toHaveBeenCalled();

            ws.emitOpen();

            expect(ws.send).toHaveBeenCalledTimes(2);
            expect(ws.send).toHaveBeenNthCalledWith(
                1,
                JSON.stringify({ message: "first", thread_id: THREAD_ID })
            );
            expect(ws.send).toHaveBeenNthCalledWith(
                2,
                JSON.stringify({ message: "second", thread_id: THREAD_ID })
            );
        });

        it("creates a new WebSocket if the existing socket is CLOSING or CLOSED", () => {
            client.setMode("HUMAN_CHAT");
            client.sendMessage("msg 1", THREAD_ID);

            const firstWs = MockWebSocket.instances[0];
            firstWs.readyState = MockWebSocket.CLOSING;

            client.sendMessage("msg 2", THREAD_ID);

            expect(MockWebSocket.instances).toHaveLength(2);
            expect(MockWebSocket.instances[1].send).toHaveBeenCalledWith(
                JSON.stringify({ message: "msg 2", thread_id: THREAD_ID })
            );
        });

        it("detaches listeners and closes the socket cleanly on disconnect()", () => {
            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            client.disconnect();

            expect(ws.close).toHaveBeenCalledWith(1000, "Client disconnected");
            expect(ws.listenerCount("open")).toBe(0);
            expect(ws.listenerCount("message")).toBe(0);
            expect(ws.listenerCount("error")).toBe(0);
            expect(ws.listenerCount("close")).toBe(0);
            expect(client.isBusy).toBe(false);
        });
    });

    // -----------------------------------------------------------------------
    // 3. AI Mode (AI_CHAT)
    // -----------------------------------------------------------------------
    describe("AI Mode (AI_CHAT)", () => {
        it("streams chunks and finalizes on 'done'", async () => {
            client.sendMessage("hello", THREAD_ID);
            expect(client.isBusy).toBe(true);

            const ws = MockWebSocket.instances[0];
            ws.emitMessage({ type: "chunk", text: "Hello " });
            ws.emitMessage({ type: "chunk", text: "world!" });

            expect(handlers.onAiChunk).toHaveBeenNthCalledWith(1, "Hello ");
            expect(handlers.onAiChunk).toHaveBeenNthCalledWith(2, "world!");

            ws.emitMessage({ type: "done" });
            await flushMicrotasks();

            expect(handlers.onAiResponse).toHaveBeenCalledWith("Hello world!");
            expect(handlers.onAiComplete).toHaveBeenCalledTimes(1);
            expect(client.isBusy).toBe(false);
        });

        it("throws if sendMessage is called while AI is already generating without unlocking active turn", () => {
            client.sendMessage("first question", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            expect(() => client.sendMessage("overlapping question", THREAD_ID)).toThrow(
                "Cannot send message while AI is generating a response."
            );

            expect(ws.send).toHaveBeenCalledTimes(1);
            expect(client.isBusy).toBe(true);
        });

        it("finalizes turn if first-chunk timeout elapses with no response", async () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            client = createClient({ aiFirstChunkTimeoutMs: 60_000 });

            client.sendMessage("slow query", THREAD_ID);
            expect(client.isBusy).toBe(true);

            vi.advanceTimersByTime(60_000);
            await flushMicrotasks();

            expect(handlers.onAiResponse).not.toHaveBeenCalled();
            expect(handlers.onAiComplete).toHaveBeenCalledTimes(1);
            expect(client.isBusy).toBe(false);

            warnSpy.mockRestore();
        });

        it("uses the inter-chunk silence timeout if 'done' frame is dropped", async () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            client = createClient({
                aiFirstChunkTimeoutMs: 60_000,
                aiStreamSilenceTimeoutMs: 45_000,
            });

            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({ type: "chunk", text: "Partial reply" });

            // Still waiting just before 45s
            vi.advanceTimersByTime(44_999);
            await flushMicrotasks();
            expect(handlers.onAiResponse).not.toHaveBeenCalled();

            // Finalizes at 45s
            vi.advanceTimersByTime(1);
            await flushMicrotasks();

            expect(handlers.onAiResponse).toHaveBeenCalledWith("Partial reply");
            expect(handlers.onAiComplete).toHaveBeenCalledTimes(1);
            expect(client.isBusy).toBe(false);

            warnSpy.mockRestore();
        });

        it("does not double-fire onAiComplete when 'done' arrives before timeout", async () => {
            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({ type: "chunk", text: "Hi" });
            ws.emitMessage({ type: "done" });
            await flushMicrotasks();

            vi.advanceTimersByTime(120_000);
            await flushMicrotasks();

            expect(handlers.onAiComplete).toHaveBeenCalledTimes(1);
        });
    });

    // -----------------------------------------------------------------------
    // 4. Mode Transitions (state_change)
    // -----------------------------------------------------------------------
    describe("Mode Transitions (state_change)", () => {
        it("switches to HUMAN_CHAT, unlocks AI state, and forwards event details", async () => {
            client.sendMessage("speak to human", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({
                type: "state_change",
                state: "HUMAN_CHAT",
                reason: "handoff_accepted",
                text: "Connected to adviser.",
            });
            await flushMicrotasks();

            expect(client.currentMode).toBe("HUMAN_CHAT");
            expect(client.isBusy).toBe(false);
            expect(handlers.onStateChange).toHaveBeenCalledWith({
                state: "HUMAN_CHAT",
                reason: "handoff_accepted",
                text: "Connected to adviser.",
            });

            // AI chunks arriving after switching to HUMAN_CHAT are ignored
            ws.emitMessage({ type: "chunk", text: "stray chunk" });
            ws.emitMessage({ type: "done" });
            await flushMicrotasks();

            expect(handlers.onAiChunk).not.toHaveBeenCalled();
            expect(handlers.onAiComplete).not.toHaveBeenCalled();
        });

        it("switches back to AI_CHAT and cancels the human idle timer", async () => {
            client = createClient({ humanIdleTimeoutMs: 60_000 });
            client.setMode("HUMAN_CHAT");
            client.sendMessage("hi", THREAD_ID);

            const ws = MockWebSocket.instances[0];
            ws.emitMessage({
                type: "state_change",
                state: "AI_CHAT",
                reason: "adviser_disconnected",
                text: "The adviser has ended the chat.",
            });
            await flushMicrotasks();

            expect(client.currentMode).toBe("AI_CHAT");
            expect(handlers.onStateChange).toHaveBeenCalledWith({
                state: "AI_CHAT",
                reason: "adviser_disconnected",
                text: "The adviser has ended the chat.",
            });

            // Advancing past human idle timeout should no longer trigger disconnect
            vi.advanceTimersByTime(120_000);
            expect(handlers.onIdleTimeout).not.toHaveBeenCalled();
        });
    });

    // -----------------------------------------------------------------------
    // 5. Human Mode (HUMAN_CHAT)
    // -----------------------------------------------------------------------
    describe("Human Mode (HUMAN_CHAT)", () => {
        beforeEach(() => {
            client.setMode("HUMAN_CHAT");
        });

        it("allows rapid-fire user messages without cross-talk when the adviser replies", async () => {
            client.sendMessage("msg 1", THREAD_ID);
            client.sendMessage("msg 2", THREAD_ID);
            client.sendMessage("msg 3", THREAD_ID);

            const ws = MockWebSocket.instances[0];
            ws.emitMessage({ type: "human_message", text: "Got all three!" });
            await flushMicrotasks();

            expect(ws.send).toHaveBeenCalledTimes(3);
            expect(handlers.onHumanMessage).toHaveBeenCalledTimes(1);
            expect(handlers.onHumanMessage).toHaveBeenCalledWith(
                expect.objectContaining({ text: "Got all three!" })
            );
        });

        it("dispatches incoming human_message frames immediately without needing 'done'", async () => {
            client.sendMessage("hello adviser", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({
                type: "human_message",
                text: "Hi, I'm Dave from DVLA.",
                sender: "adviser",
                metadata: { agent_name: "Dave" },
            });
            await flushMicrotasks();

            expect(handlers.onHumanMessage).toHaveBeenCalledWith({
                text: "Hi, I'm Dave from DVLA.",
                sender: "adviser",
                agentName: "Dave",
            });
            expect(handlers.onAiChunk).not.toHaveBeenCalled();
            expect(handlers.onAiResponse).not.toHaveBeenCalled();
        });

        it("normalises typing indicator frames to lowercase (or null when omitted)", () => {
            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({
                type: "typing",
                metadata: { agent_name: "Dave", typing_indicator: "Started" },
            });
            ws.emitMessage({
                type: "typing",
                metadata: { agent_name: "Dave", typing_indicator: "  Stopped  " },
            });
            ws.emitMessage({
                type: "typing",
                metadata: { agent_name: "Dave" },
            });

            expect(handlers.onTyping).toHaveBeenNthCalledWith(1, {
                agentName: "Dave",
                typingIndicator: "started",
            });
            expect(handlers.onTyping).toHaveBeenNthCalledWith(2, {
                agentName: "Dave",
                typingIndicator: "stopped",
            });
            expect(handlers.onTyping).toHaveBeenNthCalledWith(3, {
                agentName: "Dave",
                typingIndicator: null,
            });
        });

        it("closes cleanly and triggers onIdleTimeout after prolonged inactivity", () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            client = createClient({ humanIdleTimeoutMs: 10 * 60_000 });
            client.setMode("HUMAN_CHAT");

            client.sendMessage("anyone there?", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            vi.advanceTimersByTime(10 * 60_000);

            expect(ws.close).toHaveBeenCalledWith(1000, "Human chat idle timeout");
            expect(handlers.onIdleTimeout).toHaveBeenCalledTimes(1);
            expect(handlers.onError).not.toHaveBeenCalled();

            warnSpy.mockRestore();

            // User sends a new message after idle disconnect -> transparently reconnects
            client.sendMessage("I'm back", THREAD_ID);
            expect(MockWebSocket.instances).toHaveLength(2);
            expect(MockWebSocket.instances[1].send).toHaveBeenCalledWith(
                JSON.stringify({ message: "I'm back", thread_id: THREAD_ID })
            );
        });

        it("resets the human idle timer on outgoing messages, incoming replies, and typing", () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            client = createClient({ humanIdleTimeoutMs: 60_000 });
            client.setMode("HUMAN_CHAT");

            client.sendMessage("msg 1", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            // 50s pass -> adviser starts typing -> timer resets
            vi.advanceTimersByTime(50_000);
            ws.emitMessage({ type: "typing", metadata: { agent_name: "Dave" } });

            // 50s pass -> adviser replies -> timer resets
            vi.advanceTimersByTime(50_000);
            ws.emitMessage({ type: "human_message", text: "Still here!" });

            // 50s pass -> still active
            vi.advanceTimersByTime(50_000);
            expect(handlers.onIdleTimeout).not.toHaveBeenCalled();

            // Final 10s -> idle timeout fires
            vi.advanceTimersByTime(10_000);
            expect(handlers.onIdleTimeout).toHaveBeenCalledTimes(1);

            warnSpy.mockRestore();
        });
    });

    // -----------------------------------------------------------------------
    // 6. Error Handling & Resilience
    // -----------------------------------------------------------------------
    describe("Error Handling & Resilience", () => {
        it("logs malformed JSON frames without throwing or calling onError", () => {
            const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

            client.sendMessage("hello", THREAD_ID);
            MockWebSocket.instances[0].emitMessage("not-valid-json");

            expect(errorSpy).toHaveBeenCalledWith(
                "[WebSocket] Failed to parse frame. Raw data:",
                "not-valid-json"
            );
            expect(handlers.onError).not.toHaveBeenCalled();

            errorSpy.mockRestore();
        });

        it("warns on unknown frame types without breaking state", () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

            client.sendMessage("hello", THREAD_ID);
            MockWebSocket.instances[0].emitMessage({ type: "mystery_frame" });

            expect(warnSpy).toHaveBeenCalledWith(
                "[WebSocket] Unknown frame type received:",
                "mystery_frame"
            );
            expect(handlers.onError).not.toHaveBeenCalled();

            warnSpy.mockRestore();
        });

        it("handles server 'error' frames and unlocks AI generation", () => {
            client.sendMessage("hello", THREAD_ID);
            expect(client.isBusy).toBe(true);

            MockWebSocket.instances[0].emitMessage({
                type: "error",
                message: "Upstream timeout",
            });

            expect(client.isBusy).toBe(false);
            expect(handlers.onError).toHaveBeenCalledWith(
                expect.objectContaining({ message: "Upstream timeout" })
            );
        });

        it("tears down socket and reports error on WebSocket error event", () => {
            const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];
            ws.emitError();

            expect(client.isBusy).toBe(false);
            expect(ws.listenerCount("message")).toBe(0);
            expect(handlers.onError).toHaveBeenCalledWith(
                expect.objectContaining({ message: "WebSocket connection failed." })
            );

            errorSpy.mockRestore();
        });

        it("tears down socket on abnormal close (e.g. 1008) during active AI turn and reconnects on retry", () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            MockWebSocket.initialReadyState = MockWebSocket.CONNECTING;

            client.sendMessage("hello", THREAD_ID);
            const firstWs = MockWebSocket.instances[0];

            firstWs.emitClose(1008, "Policy Violation");

            expect(handlers.onError).toHaveBeenCalledWith(
                expect.objectContaining({ message: "WebSocket closed unexpectedly (Code: 1008)" })
            );
            expect(firstWs.listenerCount("open")).toBe(0);
            expect(client.isBusy).toBe(false);

            // Next message opens a fresh socket
            MockWebSocket.initialReadyState = MockWebSocket.OPEN;
            client.sendMessage("retry", THREAD_ID);
            expect(MockWebSocket.instances).toHaveLength(2);

            warnSpy.mockRestore();
        });

        it("silently cleans up idle abnormal close (e.g. 1006) between AI turns and reconnects transparently", async () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

            // Complete an AI turn normally
            client.sendMessage("first question", THREAD_ID);
            const firstWs = MockWebSocket.instances[0];
            firstWs.emitMessage({ type: "chunk", text: "Answer 1" });
            firstWs.emitMessage({ type: "done" });
            await flushMicrotasks();

            // Simulate API Gateway dropping the idle socket 10 minutes later
            firstWs.emitClose(1006, "Abnormal Closure");
            await flushMicrotasks();

            expect(handlers.onError).not.toHaveBeenCalled();
            expect(firstWs.listenerCount("message")).toBe(0);

            // Next user question transparently dials a fresh WebSocket
            client.sendMessage("follow-up question", THREAD_ID);
            expect(MockWebSocket.instances).toHaveLength(2);
            expect(MockWebSocket.instances[1].send).toHaveBeenCalledWith(
                JSON.stringify({ message: "follow-up question", thread_id: THREAD_ID })
            );

            warnSpy.mockRestore();
        });

        it("reports an error on abnormal close (e.g. 1006) during HUMAN_CHAT so the user knows pushes stopped", () => {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});

            client.setMode("HUMAN_CHAT");
            client.sendMessage("hello adviser", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitClose(1006, "Abnormal Closure");

            expect(handlers.onError).toHaveBeenCalledWith(
                expect.objectContaining({ message: "WebSocket closed unexpectedly (Code: 1006)" })
            );

            warnSpy.mockRestore();
        });

        it("finalizes active AI turn without reporting an error on a clean server close (code 1000)", async () => {
            client.sendMessage("hello", THREAD_ID);
            const ws = MockWebSocket.instances[0];

            ws.emitMessage({ type: "chunk", text: "Partial before clean close" });
            ws.emitClose(1000, "Normal Closure");
            await flushMicrotasks();

            expect(handlers.onError).not.toHaveBeenCalled();
            expect(handlers.onAiResponse).toHaveBeenCalledWith("Partial before clean close");
            expect(handlers.onAiComplete).toHaveBeenCalledTimes(1);
            expect(client.isBusy).toBe(false);
        });

        it("redacts the auth token from synchronous connection errors", () => {
            const originalWebSocket = global.WebSocket;
            global.WebSocket = class {
                constructor(url: string) {
                    throw new Error(`Failed to connect to ${url} with token ${MOCK_TOKEN}`);
                }
            } as unknown as typeof WebSocket;

            const badClient = createClient();
            badClient.sendMessage("hello", THREAD_ID);

            const capturedError = vi.mocked(handlers.onError).mock.calls[0][0];
            expect(capturedError.message).not.toContain(MOCK_TOKEN);
            expect(capturedError.message).toContain("***REDACTED***");

            global.WebSocket = originalWebSocket;
        });
    });
});
