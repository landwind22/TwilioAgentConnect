import type { RefCallback } from "react";

export const MAIN_CONTENT_ID = "main-content";

export function moveFocusTo(elementId: string): void {
  document.getElementById(elementId)?.focus();
}

export function returnFocusTo(elementId: string): RefCallback<HTMLElement> {
  return (node) => () => {
    if (node === document.activeElement) moveFocusTo(elementId);
  };
}

export const returnFocusToMain = returnFocusTo(MAIN_CONTENT_ID);
