import { CircleHelp, Send } from "lucide-react";
import { useEffect, useState } from "react";
import type { QuestionPayload } from "../lib/types";
import { Sheet } from "./Sheet";
import { Button } from "./ui";

interface QuestionSheetProps {
  request: QuestionPayload | null;
  requestKey: string;
  onAnswer: (answer: string) => Promise<void> | void;
}

export function QuestionSheet({ request, requestKey, onAnswer }: QuestionSheetProps) {
  const [answer, setAnswer] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    setAnswer("");
    setSubmitting(false);
  }, [requestKey]);

  if (!request) return null;

  const submit = async () => {
    const text = answer.trim();
    if (!text || submitting) return;
    setSubmitting(true);
    try {
      await onAnswer(text);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Sheet
      open
      onOpenChange={() => undefined}
      dismissible={false}
      title="CCWerner 想问你"
      description="补充信息后，Agent 会继续这次运行。"
      icon={<CircleHelp size={23} />}
      size="small"
      footer={
        <div className="sheet-actions-stack">
          <Button
            variant="primary"
            pill
            icon={<Send size={15} />}
            loading={submitting}
            disabled={!answer.trim()}
            onClick={() => void submit()}
          >
            发送回答
          </Button>
        </div>
      }
    >
      <div className="question-card">{request.question}</div>
      {request.options.length > 0 && (
        <div className="question-options">
          {request.options.map((option) => (
            <button
              key={option}
              type="button"
              className={`question-option ${answer === option ? "is-selected" : ""}`}
              onClick={() => setAnswer(option)}
            >
              {option}
            </button>
          ))}
        </div>
      )}
      <label className="question-input-label" htmlFor="question-answer">
        你的回答
      </label>
      <textarea
        id="question-answer"
        className="question-input"
        rows={3}
        value={answer}
        placeholder="输入回答，或选择上面的选项"
        onChange={(event) => setAnswer(event.target.value)}
        disabled={submitting}
      />
    </Sheet>
  );
}
