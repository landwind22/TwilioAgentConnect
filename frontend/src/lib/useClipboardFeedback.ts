"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export function useClipboardFeedback(resetKey?: string | null) {
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const [copyAnnouncement, setCopyAnnouncement] = useState("");
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generationRef = useRef(0);
  const sequenceRef = useRef(0);

  useEffect(() => {
    setCopyError(null);
    setCopiedId(null);
    setCopyAnnouncement("");
    return () => {
      generationRef.current += 1;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [resetKey]);

  const announce = useCallback((message: string) => {
    sequenceRef.current += 1;
    const sequence = sequenceRef.current;
    setCopyAnnouncement(sequence === 1 ? message : `${message} (${sequence})`);
  }, []);

  const copy = useCallback(
    async (id: string, text: string, label: string, errorMessage: string) => {
      const generation = generationRef.current;
      try {
        await navigator.clipboard.writeText(text);
        if (generation !== generationRef.current) return;
        setCopyError(null);
        setCopiedId(id);
        announce(`${label} copied.`);
        if (timerRef.current) clearTimeout(timerRef.current);
        timerRef.current = setTimeout(() => setCopiedId(null), 1500);
      } catch {
        if (generation !== generationRef.current) return;
        setCopiedId(null);
        setCopyError(errorMessage);
        announce(errorMessage);
      }
    },
    [announce],
  );

  return { copiedId, copyError, copyAnnouncement, copy };
}
