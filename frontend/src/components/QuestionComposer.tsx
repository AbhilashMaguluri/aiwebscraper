import { FormEvent, KeyboardEvent } from "react";

type QuestionComposerProps = {
  value: string;
  disabled: boolean;
  isLoading: boolean;
  onChange: (nextValue: string) => void;
  onSubmit: () => void;
};

export function QuestionComposer({
  value,
  disabled,
  isLoading,
  onChange,
  onSubmit,
}: QuestionComposerProps) {
  const submitDisabled = disabled || isLoading || !value.trim();

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitDisabled) {
      return;
    }
    onSubmit();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter") {
      return;
    }
    event.preventDefault();
    if (submitDisabled) {
      return;
    }
    onSubmit();
  }

  return (
    <form className="space-y-2" onSubmit={handleSubmit}>
      <div className="flex items-center gap-2 rounded-xl border border-ink-900/15 bg-white p-2">
        <input
          type="text"
          value={value}
          placeholder="Ask something about the indexed website..."
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={handleKeyDown}
          disabled={disabled || isLoading}
          className="w-full border-none bg-transparent px-2 py-2 text-sm text-ink-900 outline-none"
        />
        <button
          type="submit"
          disabled={submitDisabled}
          className="rounded-lg bg-tide-500 px-4 py-2 text-sm font-semibold text-white transition hover:bg-tide-400 disabled:cursor-not-allowed disabled:opacity-55"
        >
          {isLoading ? "Asking..." : "Ask"}
        </button>
      </div>
      <p className="px-2 text-xs text-ink-800/70">Press Enter or click Ask</p>
    </form>
  );
}
