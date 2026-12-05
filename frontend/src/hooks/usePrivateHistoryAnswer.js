import { useCallback, useEffect, useRef, useState } from "react";

// Keep private evidence outside the chat state used for autosave, sync and prompts.
export default function usePrivateHistoryAnswer(sessionId) {
  const [answer, setAnswer] = useState(null);
  const current = useRef(null);
  const dismiss = useCallback(() => setAnswer(null), []);
  useEffect(() => {
    const renew = () => {
      current.current = { sessionId };
      setAnswer(null);
    };
    renew();
    window.addEventListener("pagehide", renew);
    return () => {
      current.current = null;
      window.removeEventListener("pagehide", renew);
    };
  }, [sessionId]);
  const receiveFor = useCallback((sourceSession, messageId) => {
    const scope = current.current;
    return (text) => {
      if (scope && current.current === scope && scope.sessionId === sourceSession &&
        messageId && typeof text === "string" && text.trim()) {
        setAnswer({ sessionId: sourceSession, messageId, text });
      }
    };
  }, []);
  return { answer: answer?.sessionId === sessionId ? answer : null, receiveFor, dismiss };
}
