<script lang="ts">
  import type { ListableConversationMessageProps } from "$lib/types/ConversationMessage";
  import ConversationMessageContainer from "$lib/components/ConversationMessageContainer.svelte";
  import QuestionForm from "$lib/components/QuestionForm.svelte";
  import type { SendMessageHandler } from "$lib/components/QuestionForm.svelte";
  import { v7 as uuid } from "uuid";
  import { ChatClient, type ChatMode } from "$lib/services/chatClient";
  import { markdownToHtml } from "$lib/utils/markdown";
  import { onMount } from "svelte";
  import { PUBLIC_CLIENT_WEBSOCKET_URL, PUBLIC_WEBSOCKET_AUTH_TOKEN } from "$app/env/public";

  let chatMode: ChatMode = $state("AI_CHAT");
  let isAiGenerating: boolean = $state(false);
  let messages: ListableConversationMessageProps[] = $state([]);
  let showTypingIndicator: boolean = $state(false);
  let responderName: string = $state("GOV.UK Chat");
  const threadId = uuid();
  let activeAiMessageId: string | null = null;
  let activeAiText = "";
  let typingTimeout: ReturnType<typeof setTimeout> | null = null;

  let isSendDisabled = $derived(chatMode === "AI_CHAT" && isAiGenerating);

  const clearTypingTimer = () => {
    if (typingTimeout) {
      clearTimeout(typingTimeout);
      typingTimeout = null;
    }
  };

  const appendSystemMessage = async (text: string) => {
    messages = [
      ...messages,
      {
        message: await markdownToHtml(text),
        user: "System",
        isSelf: false,
        id: uuid()
      }
    ];
  };

  const createChatClient = (): ChatClient | null => {
    const config = {
      "WebSocket URL": PUBLIC_CLIENT_WEBSOCKET_URL,
      "Auth Token": PUBLIC_WEBSOCKET_AUTH_TOKEN
    };

    const missingConfig = Object.entries(config)
      .filter(([, value]) => !value)
      .map(([name]) => name);

    if (missingConfig.length > 0) {
      console.warn(
        `Chat configuration incomplete (${missingConfig.join(", ")} missing). Chat will not be available.`
      );
      return null;
    }

    return new ChatClient(
      PUBLIC_CLIENT_WEBSOCKET_URL as string,
      PUBLIC_WEBSOCKET_AUTH_TOKEN as string,
      {
        onAiChunk: async (chunk) => {
          if (chatMode !== "AI_CHAT" || !activeAiMessageId) return;

          const targetId = activeAiMessageId;
          activeAiText += chunk;
          const textSnapshot = activeAiText;
          const renderedHtml = await markdownToHtml(textSnapshot);

          // Prevent stale async markdown renders from overwriting newer chunks
          if (activeAiMessageId !== targetId || activeAiText !== textSnapshot) return;

          messages = messages.map((m) =>
            m.id === targetId ? { ...m, message: renderedHtml } : m
          );
        },

        onAiResponse: async (fullText) => {
          console.log("AI response finished.");
          if (chatMode !== "AI_CHAT" || !activeAiMessageId) return;

          const targetId = activeAiMessageId;
          activeAiText = fullText; // Tells any in-flight onAiChunk render that it is now stale
          const finalHtml = await markdownToHtml(fullText);

          // Stop if an error or HUMAN_CHAT handoff happened while markdownToHtml was running
          if (activeAiMessageId !== targetId) return;

          messages = messages.map((m) =>
            m.id === targetId ? { ...m, message: finalHtml } : m
          );
        },

        onAiComplete: async () => {
          if (activeAiMessageId && !activeAiText.trim()) {
            const targetId = activeAiMessageId;
            const fallbackHtml = await markdownToHtml(
              "Sorry, I didn't receive a response in time. Please try asking again."
            );

            if (activeAiMessageId === targetId) {
              messages = messages.map((m) =>
                m.id === targetId ? { ...m, message: fallbackHtml } : m
              );
            }
          }
          activeAiMessageId = null;
          activeAiText = "";
          isAiGenerating = false;
        },

        onHumanMessage: async ({ text, agentName }) => {
          clearTypingTimer();
          showTypingIndicator = false;

          const senderName = agentName || "Adviser";
          responderName = senderName;

          messages = [
            ...messages,
            {
              message: await markdownToHtml(text),
              user: senderName,
              isSelf: false,
              id: uuid()
            }
          ];
        },

        onStateChange: async ({ state, text }) => {
          chatMode = state;
          clearTypingTimer();
          showTypingIndicator = false;

          if (state === "HUMAN_CHAT") {
            isAiGenerating = false;

            // Remove empty AI placeholder if handoff triggered before any AI text streamed
            if (activeAiMessageId && !activeAiText.trim()) {
              messages = messages.filter((m) => m.id !== activeAiMessageId);
            }
            activeAiMessageId = null;
            activeAiText = "";
            responderName = "Adviser";

            await appendSystemMessage(text || "You are now connected to a human adviser.");
          } else if (state === "AI_CHAT") {
            responderName = "GOV.UK Chat";
            await appendSystemMessage(
              text || "The adviser has ended the chat. You are now reconnected with GOV.UK Chat."
            );
          }
        },

        onTyping: ({ agentName, typingIndicator }) => {
          if (chatMode !== "HUMAN_CHAT") return;

          responderName = agentName || "Adviser";
          clearTypingTimer();

          // Hide if Storm explicitly sends a stop/null/empty indicator; otherwise show with a safety timeout
          const normalisedTypingIndicator = String(typingIndicator ?? "").trim().toLowerCase();
          const isTyping =
            normalisedTypingIndicator !== "" &&
            normalisedTypingIndicator !== "stopped" &&
            normalisedTypingIndicator !== "false";
          showTypingIndicator = isTyping;

          if (isTyping) {
            typingTimeout = setTimeout(() => {
              showTypingIndicator = false;
            }, 6000);
          }
        },

        onIdleTimeout: async () => {
          clearTypingTimer();
          showTypingIndicator = false;
          await appendSystemMessage(
            "Your connection was closed due to inactivity. Send a message whenever you're ready to reconnect."
          );
        },

        onError: async (err) => {
          console.error("ChatClient error:", err);
          clearTypingTimer();
          showTypingIndicator = false;
          isAiGenerating = false;

          const errorHtml = await markdownToHtml(
            "**Connection Error:** Unable to reach the chat service. Please try again."
          );

          if (activeAiMessageId) {
            const targetId = activeAiMessageId;
            activeAiMessageId = null;
            activeAiText = "";
            messages = messages.map((m) =>
              m.id === targetId ? { ...m, message: errorHtml } : m
            );
          } else {
            messages = [
              ...messages,
              {
                message: errorHtml,
                user: "System",
                isSelf: false,
                id: uuid()
              }
            ];
          }
        }
      }
    );
  };

  const chatClient = createChatClient();

  const handleAiMessage = async (userInput: string) => {
    if (!chatClient || isAiGenerating) return;

    isAiGenerating = true;
    responderName = "GOV.UK Chat";

    messages = [
      ...messages,
      {
        message: await markdownToHtml(userInput),
        isSelf: true,
        id: uuid()
      }
    ];

    activeAiMessageId = uuid();
    activeAiText = "";

    messages = [
      ...messages,
      {
        message: "",
        user: "GOV.UK Chat",
        isSelf: false,
        id: activeAiMessageId
      }
    ];

    chatClient.sendMessage(userInput, threadId);
  };

  const handleHumanMessage = async (userInput: string) => {
    if (!chatClient) return;

    messages = [
      ...messages,
      {
        message: await markdownToHtml(userInput),
        isSelf: true,
        id: uuid()
      }
    ];

    chatClient.sendMessage(userInput, threadId);
  };

  const sendMessageHandler: SendMessageHandler = (message) => {
    if (chatMode === "AI_CHAT") {
      handleAiMessage(message);
    } else {
      handleHumanMessage(message);
    }
  };

  onMount(() => {
    (async () => {
      messages = [
        ...messages,
        {
          message: await markdownToHtml(
            "Hi, I'm GOV.UK Chat 👋. I use AI to help you find what you need on GOV.UK."
          ),
          user: "GOV.UK Chat",
          isSelf: false,
          footerText: "Messages will be saved for 30 days.",
          id: uuid()
        }
      ];
    })();

    return () => {
      clearTypingTimer();
      chatClient?.disconnect();
    };
  });
</script>

<main class="app-conversation-layout__main" id="main-content">
  <div class="app-conversation-layout__wrapper app-conversation-layout__width-restrictor">
    <ConversationMessageContainer
      {messages}
      {showTypingIndicator}
      {responderName}
    />
    <QuestionForm
      messageHandler={sendMessageHandler}
      disabled={!chatClient}
      sendDisabled={isSendDisabled}
    />
  </div>
</main>
