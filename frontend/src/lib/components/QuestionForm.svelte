<script lang="ts">
  export type SendMessageHandler = (message: string) => void;

  interface Props {
    messageHandler: SendMessageHandler;
    disabled?: boolean;
    sendDisabled?: boolean;
  }

  let { messageHandler, disabled = false, sendDisabled = false }: Props = $props();
  let message = $state("");

  const isSubmitBlocked = $derived(disabled || sendDisabled);

  const handleSubmit = () => {
    if (!isSubmitBlocked && message.trim()) {
      messageHandler(message);
      message = "";
    }
  };
</script>

<div class="app-conversation-layout__form-region">
  <div class="app-c-question-form">
    <form
      class="app-c-question-form__form"
      onsubmit={(e) => {
        e.preventDefault();
        handleSubmit();
      }}
    >
      <div class="app-c-question-form__form-group">
        <div class="app-c-question-form__textarea-wrapper">
          <textarea
            class="app-c-question-form__textarea"
            name="message"
            placeholder="Enter your question or message"
            rows={1}
            bind:value={message}
            {disabled}
            onkeydown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                handleSubmit();
              }
            }}
          ></textarea>
        </div>
        <div class="app-c-question-form__button-wrapper">
          <button
            class="app-c-blue-button govuk-button app-c-blue-button--question-form"
            disabled={isSubmitBlocked}
          >
            Start
          </button>
        </div>
      </div>
    </form>
  </div>
</div>
