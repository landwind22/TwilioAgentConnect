import { AlertTriangle } from "lucide-react";
import { returnFocusToMain } from "@/lib/focus";

interface AlertBannerProps {
  message: string;
  actionLabel: string;
  onAction: () => void;
}

export function AlertBanner({ message, actionLabel, onAction }: AlertBannerProps) {
  return (
    <div
      role="alert"
      className="ops-no-print flex shrink-0 flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-[12px]"
      style={{
        backgroundColor: "var(--danger-tint)",
        borderColor: "var(--danger-border)",
        color: "var(--danger)",
      }}
    >
      <span className="inline-flex items-center gap-1.5 font-medium">
        <AlertTriangle className="h-4 w-4 shrink-0" strokeWidth={1.6} aria-hidden="true" />
        {message}
      </span>
      <button
        ref={returnFocusToMain}
        type="button"
        onClick={onAction}
        className="ops-transition ops-touch-target ops-btn-danger rounded-[5px] px-2.5 py-1 text-[11px] font-medium"
      >
        {actionLabel}
      </button>
    </div>
  );
}
