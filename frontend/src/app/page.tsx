"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Lock, PhoneCall, WifiOff } from "lucide-react";
import { CallRoster } from "@/components/CallRoster";
import { CallSimulator } from "@/components/CallSimulator";
import { ContextInspector } from "@/components/ContextInspector";
import { EvalLab } from "@/components/EvalLab";
import { GuardrailStepper } from "@/components/GuardrailStepper";
import { DIAL_STATUS_TEXT, HandoffDesk, type HandoffAction } from "@/components/HandoffDesk";
import { LatencyWaterfall } from "@/components/LatencyWaterfall";
import { OpsSlaBar } from "@/components/OpsSlaBar";
import { TopBar, type ActiveTab } from "@/components/TopBar";
import { TranscriptStream } from "@/components/TranscriptStream";
import { AlertBanner } from "@/components/ui/AlertBanner";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { ShortcutsDialog } from "@/components/ui/ShortcutsDialog";
import tokens from "@/design-system/tokens.json";
import { ApiError, api, useOpsStream } from "@/lib/api";
import type {
  CallDetail,
  CallSummary,
  EvalRunReport,
  EvalScenarioMeta,
  HandoffRecord,
  OpsEvent,
  SystemStatus,
} from "@/lib/types";

const DEFAULT_SUPERVISOR = "Jordan Hayes";
const DIAL_RECHECK_MS = 31_000;

const TAB_ORDER: ActiveTab[] = ["ops", "handoffs", "simulator", "evals"];
const LIGHT_CANVAS = tokens.primitive.color["slate-50"].$value.hex;
const DARK_CANVAS = tokens.primitive.color["slate-950"].$value.hex;

function syncThemeColorMeta(theme: "light" | "dark"): void {
  const color = theme === "dark" ? DARK_CANVAS : LIGHT_CANVAS;
  const metas = document.querySelectorAll('meta[name="theme-color"]');
  if (metas.length > 0) {
    metas.forEach((meta) => meta.setAttribute("content", color));
  } else if (document.head) {
    const meta = document.createElement("meta");
    meta.name = "theme-color";
    meta.content = color;
    document.head.appendChild(meta);
  }
}

export default function CommandCenterPage() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("ops");
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [authState, setAuthState] = useState<"checking" | "authenticated" | "required" | "error">("checking");
  const [authRequired, setAuthRequired] = useState(false);
  const [authToken, setAuthToken] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [calls, setCalls] = useState<CallSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState<"ALL" | "LIVE" | "HANDOFF" | "CLOSED">("ALL");
  const [selectedCallSid, setSelectedCallSid] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<CallDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [handoffs, setHandoffs] = useState<HandoffRecord[]>([]);
  const [handoffsLoaded, setHandoffsLoaded] = useState(false);
  const [scenarios, setScenarios] = useState<EvalScenarioMeta[]>([]);
  const [loadingScenarios, setLoadingScenarios] = useState(false);
  const [evalRuns, setEvalRuns] = useState<EvalRunReport[]>([]);

  const [loadingCalls, setLoadingCalls] = useState(true);
  const [forcingHandoff, setForcingHandoff] = useState(false);
  const [pendingHandoffSid, setPendingHandoffSid] = useState<string | null>(null);
  const [confirmDrainOpen, setConfirmDrainOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [isOffline, setIsOffline] = useState(false);
  const [pendingActions, setPendingActions] = useState<Record<string, HandoffAction>>({});
  const [supervisorName, setSupervisorName] = useState(DEFAULT_SUPERVISOR);
  const [evalRunning, setEvalRunning] = useState(false);
  const [drainBusy, setDrainBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const refreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dirtyCallSidsRef = useRef<Set<string>>(new Set());
  const detailRequestSeqRef = useRef(0);
  const refreshSeqRef = useRef(0);
  const catalogSeqRef = useRef(0);
  const outdatedRefreshRef = useRef(0);
  const authEpochRef = useRef(0);
  const selectedCallRef = useRef<string | null>(null);
  selectedCallRef.current = selectedCallSid;
  const statusFilterRef = useRef(statusFilter);
  statusFilterRef.current = statusFilter;
  const prevConnectedRef = useRef<boolean | null>(null);

  const clearPendingWork = useCallback(() => {
    authEpochRef.current += 1;
    detailRequestSeqRef.current += 1;
    if (refreshTimerRef.current) {
      clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = null;
    }
    dirtyCallSidsRef.current.clear();
    prevConnectedRef.current = null;
  }, []);

  useEffect(() => {
    const current = document.documentElement.dataset.theme;
    const resolved = current === "dark" || current === "light" ? current : "light";
    setTheme(resolved);
    syncThemeColorMeta(resolved);
  }, []);

  useEffect(() => {
    const syncOnline = () => {
      const offline = !navigator.onLine;
      setIsOffline(offline);
      setAnnouncement(offline ? "Network connection lost." : "Network connection restored.");
    };
    setIsOffline(!navigator.onLine);
    window.addEventListener("offline", syncOnline);
    window.addEventListener("online", syncOnline);
    return () => {
      window.removeEventListener("offline", syncOnline);
      window.removeEventListener("online", syncOnline);
    };
  }, []);

  const handleToggleTheme = useCallback(() => {
    const next = theme === "light" ? "dark" : "light";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    syncThemeColorMeta(next);
    try {
      localStorage.setItem("aegis-theme", next);
    } catch {
      return;
    }
  }, [theme]);

  const anyModalOpen = confirmDrainOpen || Boolean(pendingHandoffSid) || shortcutsOpen;

  useEffect(() => {
    const handleShortcut = (event: KeyboardEvent) => {
      if (event.isComposing || anyModalOpen) return;
      const target = event.target as HTMLElement | null;
      const inEditable =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable);
      if (inEditable) return;

      if (!event.altKey || event.ctrlKey || event.metaKey) return;

      if (event.key === "/" || event.code === "Slash") {
        event.preventDefault();
        setShortcutsOpen(true);
        return;
      }

      if (event.shiftKey) return;
      const match = /^Digit([1-4])$/.exec(event.code);
      if (!match) return;
      const idx = Number(match[1]) - 1;
      event.preventDefault();
      setActiveTab(TAB_ORDER[idx]);
    };
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, [anyModalOpen]);

  const checkAuthStatus = useCallback(async () => {
    setAuthState("checking");
    setAuthError(null);
    try {
      const res = await api.getOpsAuthStatus();
      setAuthRequired(res.auth_required);
      if (res.authenticated) {
        setAuthState("authenticated");
      } else {
        setAuthState("required");
        setLoadingCalls(false);
      }
    } catch {
      setAuthError("Unable to verify operator session. Check server availability and retry.");
      setAuthState("error");
      setLoadingCalls(false);
    }
  }, []);

  useEffect(() => {
    void checkAuthStatus();
    return () => {
      if (refreshTimerRef.current) clearTimeout(refreshTimerRef.current);
    };
  }, [checkAuthStatus]);

  const handleAuthRequired = useCallback(
    (message?: string) => {
      clearPendingWork();
      setAuthRequired(true);
      setAuthState("required");
      setAuthError(message ?? "Operator session expired. Sign in to continue.");
      setError(null);
      setCatalogError(null);
      setActionError(null);
      setLoadingCalls(false);
      setSelectedDetail(null);
      setHandoffs([]);
      setHandoffsLoaded(false);
      setLoadingDetail(false);
      setDetailError(null);
      setPendingHandoffSid(null);
      setConfirmDrainOpen(false);
      setShortcutsOpen(false);
      setSupervisorName(DEFAULT_SUPERVISOR);
    },
    [clearPendingWork],
  );

  const trackSession = useCallback(() => {
    const epoch = authEpochRef.current;
    return () => epoch === authEpochRef.current;
  }, []);

  const handleActionError = useCallback(
    (err: unknown, fallback: string, subject = "") => {
      if (err instanceof ApiError && err.status === 401) {
        handleAuthRequired();
        return;
      }
      setActionError(subject + (err instanceof Error ? err.message : fallback));
    },
    [handleAuthRequired],
  );

  const loadScenarios = useCallback(async () => {
    const epoch = authEpochRef.current;
    const seq = ++catalogSeqRef.current;
    const isStale = () => epoch !== authEpochRef.current || seq !== catalogSeqRef.current;
    setLoadingScenarios(true);
    try {
      const res = await api.listEvalScenarios();
      if (isStale()) return;
      setScenarios(res.scenarios);
      setCatalogError(null);
    } catch (err) {
      if (isStale()) return;
      if (err instanceof ApiError && err.status === 401) {
        handleAuthRequired();
        return;
      }
      setCatalogError(
        err instanceof Error
          ? `Failed to load evaluation scenarios (${err.message}).`
          : "Failed to load evaluation scenarios.",
      );
    } finally {
      if (!isStale()) setLoadingScenarios(false);
    }
  }, [handleAuthRequired]);

  useEffect(() => {
    if (authState !== "authenticated") return;
    void loadScenarios();
  }, [authState, loadScenarios]);

  const refreshAll = useCallback(async (): Promise<boolean> => {
    const epoch = authEpochRef.current;
    const seq = ++refreshSeqRef.current;
    const filter = statusFilterRef.current;
    const isStale = () =>
      epoch !== authEpochRef.current ||
      seq <= outdatedRefreshRef.current ||
      filter !== statusFilterRef.current;
    try {
      const [sys, callRes, hoRes, runRes] = await Promise.all([
        api.getStatus(),
        api.listCalls(filter),
        api.listHandoffs(),
        api.listEvalRuns(),
      ]);
      if (isStale()) return false;
      outdatedRefreshRef.current = seq;
      setStatus(sys);
      setCalls(callRes.calls);
      setHandoffs(hoRes.handoffs);
      setHandoffsLoaded(true);
      setEvalRuns(runRes.runs);
      setError(null);
      setLoadingCalls(false);
      if (!selectedCallRef.current && callRes.calls.length > 0) {
        setSelectedCallSid(callRes.calls[0].call_sid);
      }
      return true;
    } catch (err) {
      if (epoch !== authEpochRef.current) return false;
      if (err instanceof ApiError && err.status === 401) {
        handleAuthRequired();
        return false;
      }
      if (isStale()) return false;
      outdatedRefreshRef.current = seq;
      setError(
        err instanceof Error
          ? `Backend unreachable (${err.message}). Start uvicorn on port 8000.`
          : "Backend unreachable.",
      );
      setLoadingCalls(false);
      return false;
    }
  }, [handleAuthRequired]);

  const refreshCallDetail = useCallback(
    async (callSid: string | null): Promise<boolean> => {
      if (callSid && callSid !== selectedCallRef.current) {
        return false;
      }
      const epoch = authEpochRef.current;
      const seq = ++detailRequestSeqRef.current;
      if (!callSid) {
        setSelectedDetail(null);
        setLoadingDetail(false);
        setDetailError(null);
        return true;
      }
      setLoadingDetail(true);
      setDetailError(null);
      try {
        const detail = await api.getCallDetail(callSid);
        if (
          epoch === authEpochRef.current &&
          seq === detailRequestSeqRef.current &&
          selectedCallRef.current === callSid
        ) {
          setSelectedDetail(detail);
          setDetailError(null);
          return true;
        }
        return false;
      } catch (err) {
        if (epoch !== authEpochRef.current) return false;
        if (err instanceof ApiError && err.status === 401) {
          handleAuthRequired();
          return false;
        }
        if (seq === detailRequestSeqRef.current && selectedCallRef.current === callSid) {
          setDetailError(err instanceof Error ? err.message : "Failed to load call telemetry.");
        }
        return false;
      } finally {
        if (
          epoch === authEpochRef.current &&
          seq === detailRequestSeqRef.current &&
          selectedCallRef.current === callSid
        ) {
          setLoadingDetail(false);
        }
      }
    },
    [handleAuthRequired],
  );

  useEffect(() => {
    if (authState !== "authenticated") return;
    void refreshAll();
  }, [authState, refreshAll, statusFilter]);

  useEffect(() => {
    if (authState !== "authenticated") return;
    void refreshCallDetail(selectedCallSid);
  }, [authState, selectedCallSid, refreshCallDetail]);

  const dialingHandoffs = handoffs
    .filter((h) => h.status === "CLAIMED" && h.dial_status === "specialist_dialing")
    .map((h) => h.handoff_id)
    .join();

  // The server reports a dial that a restart cut off as failed after 30 seconds, without an event.
  useEffect(() => {
    if (authState !== "authenticated" || !dialingHandoffs) return;
    const id = setInterval(() => void refreshAll(), DIAL_RECHECK_MS);
    return () => clearInterval(id);
  }, [authState, dialingHandoffs, refreshAll]);

  const handleOpsEvent = useCallback(
    (event: OpsEvent) => {
      const eventSid = String(event.payload.call_sid ?? "");
      if (eventSid) {
        dirtyCallSidsRef.current.add(eventSid);
      }
      if (refreshTimerRef.current) return;
      refreshTimerRef.current = setTimeout(() => {
        refreshTimerRef.current = null;
        const dirty = new Set(dirtyCallSidsRef.current);
        dirtyCallSidsRef.current.clear();
        void refreshAll();
        const activeSid = selectedCallRef.current;
        if (activeSid && dirty.has(activeSid)) {
          void refreshCallDetail(activeSid);
        }
      }, 250);
    },
    [refreshAll, refreshCallDetail],
  );

  const { connected: opsConnected } = useOpsStream(handleOpsEvent, {
    enabled: authState === "authenticated",
    onAuthRequired: handleAuthRequired,
  });

  useEffect(() => {
    const prev = prevConnectedRef.current;
    prevConnectedRef.current = opsConnected;
    if (authState !== "authenticated" || prev === null || prev === opsConnected) {
      return;
    }
    if (!opsConnected) {
      setAnnouncement("Telemetry feed disconnected; reconnecting.");
      return;
    }
    let cancelled = false;
    void (async () => {
      const ok = await refreshAll();
      const activeSid = selectedCallRef.current;
      const detailOk = !activeSid || (await refreshCallDetail(activeSid));
      if (!cancelled && ok && detailOk) {
        setAnnouncement("Live telemetry feed connected and synchronized.");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [authState, opsConnected, refreshAll, refreshCallDetail]);

  const executeForceHandoff = useCallback(
    async (callSid: string) => {
      const isSameSession = trackSession();
      setActionError(null);
      setForcingHandoff(true);
      try {
        await api.forceHandoff(callSid);
        if (!isSameSession()) return;
        setAnnouncement(`Warm handoff requested for ${callSid}.`);
      } catch (err) {
        if (!isSameSession()) return;
        handleActionError(err, "Failed to force handoff.");
        if (!(err instanceof ApiError && err.status === 404)) return;
      } finally {
        setForcingHandoff(false);
        setPendingHandoffSid(null);
      }
      void refreshAll();
      void refreshCallDetail(callSid);
    },
    [handleActionError, refreshAll, refreshCallDetail, trackSession],
  );

  const requestForceHandoff = useCallback((callSid: string) => {
    setPendingHandoffSid(callSid);
  }, []);

  const runHandoffAction = useCallback(
    async (
      id: string,
      action: HandoffAction,
      request: () => Promise<HandoffRecord>,
      outcome = "",
    ) => {
      const isSameSession = trackSession();
      setActionError(null);
      setPendingActions((prev) => ({ ...prev, [id]: action }));
      try {
        const updated = await request();
        if (!isSameSession()) return;
        outdatedRefreshRef.current = refreshSeqRef.current;
        setHandoffs((prev) =>
          prev.map((item) =>
            item.handoff_id === id && Date.parse(item.updated_at) <= Date.parse(updated.updated_at)
              ? { ...item, ...updated }
              : item,
          ),
        );
        setAnnouncement(outcome);
        if (updated.status === "CLAIMED" && updated.dial_status === "specialist_dial_failed") {
          setActionError(`Handoff ${id}: ${DIAL_STATUS_TEXT.specialist_dial_failed}`);
        }
      } catch (err) {
        if (!isSameSession()) return;
        setAnnouncement("");
        handleActionError(err, `Failed to ${action} handoff.`, `Handoff ${id}: `);
      } finally {
        setPendingActions((prev) => {
          const others = { ...prev };
          delete others[id];
          return others;
        });
      }
      if (isSameSession()) void refreshAll();
    },
    [handleActionError, refreshAll, trackSession],
  );

  const handleClaimHandoff = useCallback(
    (id: string, supervisorName: string) =>
      runHandoffAction(
        id,
        "claim",
        () => api.claimHandoff(id, supervisorName),
        `Handoff ${id} claimed by ${supervisorName}.`,
      ),
    [runHandoffAction],
  );

  const handleDialSpecialist = useCallback(
    (id: string) => {
      setAnnouncement(`Handoff ${id}: Calling the specialist again.`);
      return runHandoffAction(id, "dial", () => api.dialSpecialist(id));
    },
    [runHandoffAction],
  );

  const handleResolveHandoff = useCallback(
    (id: string) =>
      runHandoffAction(
        id,
        "resolve",
        () => api.resolveHandoff(id),
        `Handoff ${id} resolved.`,
      ),
    [runHandoffAction],
  );

  const handleRunEvalSuite = useCallback(async () => {
    const isSameSession = trackSession();
    setActionError(null);
    setEvalRunning(true);
    setAnnouncement("Running evaluation suite.");
    try {
      const report = await api.runEvalSuite();
      if (!isSameSession()) return;
      setAnnouncement(
        `Evaluation run ${report.run_id} finished: ${report.passed} of ${report.total} passed.`,
      );
      await refreshAll();
    } catch (err) {
      if (!isSameSession()) return;
      setAnnouncement("Evaluation suite failed.");
      handleActionError(err, "Evaluation run failed.");
    } finally {
      setEvalRunning(false);
    }
  }, [handleActionError, refreshAll, trackSession]);

  const executeSetDrain = useCallback(
    async (nextDrain: boolean) => {
      const isSameSession = trackSession();
      setActionError(null);
      setDrainBusy(true);
      try {
        const res = await api.setDrain(nextDrain);
        if (!isSameSession()) return;
        outdatedRefreshRef.current = refreshSeqRef.current;
        setStatus((prev) => (prev ? { ...prev, draining: res.draining } : prev));
        setAnnouncement(
          res.draining
            ? `Node entered drain mode.${
                res.resumes_in_seconds
                  ? ` Simulator mode resumes calls in ${res.resumes_in_seconds} seconds.`
                  : ""
              }`
            : "Node resumed accepting calls.",
        );
      } catch (err) {
        if (!isSameSession()) return;
        handleActionError(err, "Failed to toggle drain state.");
      } finally {
        setDrainBusy(false);
        setConfirmDrainOpen(false);
      }
      if (isSameSession()) void refreshAll();
    },
    [handleActionError, refreshAll, trackSession],
  );

  const requestToggleDrain = useCallback(() => {
    if (!status) return;
    if (status.draining) {
      void executeSetDrain(false);
      return;
    }
    setConfirmDrainOpen(true);
  }, [executeSetDrain, status]);

  const handleRefreshAll = useCallback(() => {
    void refreshAll();
  }, [refreshAll]);

  const handleOpenSimulator = useCallback(() => {
    setActiveTab("simulator");
  }, []);

  const handleOpenShortcuts = useCallback(() => {
    setShortcutsOpen(true);
  }, []);

  const handleSimulatorCallStarted = useCallback(
    (sid: string) => {
      setSelectedCallSid(sid);
      void refreshAll();
    },
    [refreshAll],
  );

  const handleSignIn = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const token = authToken.trim();
    if (!token) {
      setAuthError("Enter the operator console token.");
      return;
    }
    setAuthBusy(true);
    setAuthError(null);
    try {
      await api.signInOps(token);
      setAuthToken("");
      setLoadingCalls(true);
      setAuthRequired(true);
      setAuthState("authenticated");
      setAnnouncement("Operator session authenticated.");
    } catch (err) {
      setAuthError(
        err instanceof ApiError && err.status === 401
          ? "Invalid operator token."
          : "Unable to sign in right now.",
      );
    } finally {
      setAuthBusy(false);
    }
  };

  const handleSignOut = useCallback(async () => {
    setActionError(null);
    try {
      await api.signOutOps();
    } catch {
      setActionError("Sign-out failed. This operator session may still be open. Try again.");
      return;
    }
    clearPendingWork();
    setStatus(null);
    setCalls([]);
    setSelectedCallSid(null);
    setSelectedDetail(null);
    setLoadingDetail(false);
    setDetailError(null);
    setHandoffs([]);
    setHandoffsLoaded(false);
    setSupervisorName(DEFAULT_SUPERVISOR);
    setScenarios([]);
    setEvalRuns([]);
    setAuthToken("");
    setAuthError(null);
    setError(null);
    setCatalogError(null);
    setPendingHandoffSid(null);
    setConfirmDrainOpen(false);
    setShortcutsOpen(false);
    setAuthState("required");
    setAnnouncement("Signed out of operator session.");
  }, [clearPendingWork]);

  const queuedHandoffs = handoffs.filter((h) => h.status === "QUEUED").length;
  const pendingHandoffCall = pendingHandoffSid
    ? calls.find((c) => c.call_sid === pendingHandoffSid) ??
      (selectedDetail?.call_sid === pendingHandoffSid ? selectedDetail : null)
    : null;
  const loadError = error ?? catalogError;
  const isSwitchingCall = Boolean(
    selectedDetail && selectedCallSid && selectedDetail.call_sid !== selectedCallSid,
  );

  return (
    <div className="ops-canvas flex min-h-dvh flex-col pb-[calc(5.25rem+env(safe-area-inset-bottom))] md:pb-0 lg:h-dvh lg:overflow-hidden">
      <a href="#main-content" className="skip-link ops-no-print">
        Skip to main content
      </a>

      <div aria-live="polite" aria-atomic="true" className="sr-only">
        {announcement}
      </div>

      <TopBar
        activeTab={activeTab}
        onTabChange={setActiveTab}
        status={status}
        opsConnected={opsConnected}
        queuedHandoffs={queuedHandoffs}
        theme={theme}
        onToggleTheme={handleToggleTheme}
        drainBusy={drainBusy}
        onToggleDrain={requestToggleDrain}
        showSignOut={authRequired && authState === "authenticated"}
        onSignOut={handleSignOut}
        onOpenShortcuts={handleOpenShortcuts}
      />

      {isOffline && (
        <div
          role="status"
          className="ops-alert ops-alert-warn ops-no-print shrink-0 items-center rounded-none border-x-0 border-t-0"
        >
          <WifiOff className="h-4 w-4 shrink-0" strokeWidth={1.6} aria-hidden="true" />
          <span>Offline — waiting for network connection to resume live telemetry.</span>
        </div>
      )}

      {loadError && authState === "authenticated" && (
        <AlertBanner
          message={loadError}
          actionLabel="Retry"
          onAction={() => {
            void refreshAll();
            void loadScenarios();
          }}
        />
      )}

      {actionError && authState === "authenticated" && (
        <AlertBanner
          message={actionError}
          actionLabel="Dismiss"
          onAction={() => setActionError(null)}
        />
      )}

      {authState === "checking" ? (
        <main id="main-content" tabIndex={-1} className="flex min-h-0 flex-1 items-center justify-center p-6">
          <p className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
            Checking operator session…
          </p>
        </main>
      ) : authState === "error" ? (
        <main id="main-content" tabIndex={-1} className="flex min-h-0 flex-1 items-center justify-center p-6">
          <div
            role="alert"
            className="ops-card w-full max-w-sm space-y-3 p-6"
            style={{ borderColor: "var(--danger-border)" }}
          >
            <h1 className="text-[16px] font-semibold tracking-tight">Session Check Failed</h1>
            <p className="text-[13px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
              {authError ?? "Unable to verify operator session."}
            </p>
            <button
              type="button"
              onClick={() => void checkAuthStatus()}
              className="ops-transition ops-touch-target ops-btn-primary rounded-[6px] px-3 py-2 text-[13px] font-medium"
            >
              Retry
            </button>
          </div>
        </main>
      ) : authState === "required" ? (
        <main id="main-content" tabIndex={-1} className="flex min-h-0 flex-1 items-center justify-center p-6">
          <form onSubmit={(e) => void handleSignIn(e)} className="ops-card w-full max-w-sm space-y-4 p-6">
            <div className="flex items-center gap-2">
              <Lock
                className="h-4 w-4 shrink-0"
                strokeWidth={1.6}
                style={{ color: "var(--accent-text)" }}
                aria-hidden="true"
              />
              <h1 className="text-[16px] font-semibold tracking-tight">Operator Sign-In</h1>
            </div>
            <p className="text-[13px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
              Enter your console token to establish an HttpOnly operator session for live telemetry,
              handoffs, and drain controls.
            </p>
            <div className="space-y-1.5">
              <label htmlFor="ops-token" className="block text-[12px] font-medium">
                Operator token
              </label>
              <input
                id="ops-token"
                type="password"
                autoComplete="current-password"
                required
                value={authToken}
                onChange={(e) => setAuthToken(e.target.value)}
                className="ops-input ops-touch-target w-full rounded-[6px] px-3 py-2"
              />
            </div>
            {authError && (
              <p role="alert" className="ops-alert ops-alert-danger rounded-[6px]">
                {authError}
              </p>
            )}
            <button
              type="submit"
              disabled={authBusy}
              className="ops-transition ops-touch-target ops-btn-primary w-full rounded-[6px] px-3 py-2 text-[13px] font-medium disabled:cursor-not-allowed disabled:opacity-50"
            >
              {authBusy ? "Signing in…" : "Sign in"}
            </button>
          </form>
        </main>
      ) : (
        <>
          {activeTab === "ops" && (
            <div className="flex min-h-0 flex-1 flex-col">
              <OpsSlaBar status={status} />
              <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
                <CallRoster
                  calls={calls}
                  selectedCallSid={selectedCallSid}
                  statusFilter={statusFilter}
                  loading={loadingCalls}
                  budgetMs={status?.ttft_budget_ms ?? 500}
                  warnMs={status?.ttft_warn_ms ?? 700}
                  onFilterChange={setStatusFilter}
                  onSelectCall={setSelectedCallSid}
                  onRefresh={handleRefreshAll}
                  onOpenSimulator={handleOpenSimulator}
                />

                <main id="main-content" tabIndex={-1} className="flex min-h-0 min-w-0 flex-1 flex-col xl:flex-row">
                  {detailError && selectedCallSid ? (
                    <div className="flex flex-1 items-center justify-center p-6 sm:p-8">
                      <div
                        role="alert"
                        className="ops-card max-w-md space-y-3 p-6"
                        style={{ borderColor: "var(--danger-border)" }}
                      >
                        <h1 className="text-[16px] font-semibold tracking-tight">
                          Failed to Load Call Telemetry
                        </h1>
                        <p className="text-[13px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                          Unable to load details for <span className="font-mono-tech">{selectedCallSid}</span> ({detailError}).
                        </p>
                        <button
                          type="button"
                          onClick={() => void refreshCallDetail(selectedCallSid)}
                          className="ops-transition ops-touch-target ops-btn-primary rounded-[6px] px-3 py-1.5 text-[13px] font-medium"
                        >
                          Retry
                        </button>
                      </div>
                    </div>
                  ) : selectedDetail ? (
                    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
                      {isSwitchingCall && (
                        <div
                          role="status"
                          className="ops-alert ops-alert-accent shrink-0 rounded-none border-x-0 border-t-0 py-1"
                        >
                          Loading call {selectedCallSid}…
                        </div>
                      )}
                      <div
                        className={`flex min-h-0 min-w-0 flex-1 flex-col xl:flex-row ${
                          isSwitchingCall ? "opacity-75" : ""
                        }`}
                        aria-busy={isSwitchingCall}
                      >
                        <div className="flex min-h-0 min-w-0 flex-1 flex-col lg:h-full lg:overflow-y-auto">
                          <GuardrailStepper
                            call={selectedDetail}
                            forcingHandoff={forcingHandoff}
                            disabled={isSwitchingCall}
                            onForceHandoff={requestForceHandoff}
                          />
                          <div className="flex-1">
                            <TranscriptStream
                              turns={selectedDetail.turns}
                              budgetMs={status?.ttft_budget_ms ?? 500}
                              warnMs={status?.ttft_warn_ms ?? 700}
                            />
                          </div>
                          <LatencyWaterfall
                            turns={selectedDetail.turns}
                            budgetMs={status?.ttft_budget_ms ?? 500}
                            warnMs={status?.ttft_warn_ms ?? 700}
                          />
                        </div>
                        <ContextInspector call={selectedDetail} copyDisabled={isSwitchingCall} />
                      </div>
                    </div>
                  ) : loadingDetail && selectedCallSid ? (
                    <div
                      className="flex flex-1 flex-col gap-3 p-4"
                      aria-busy="true"
                      aria-label="Loading call details"
                    >
                      <div className="ops-card h-28 animate-pulse" />
                      <div className="ops-card h-48 animate-pulse" />
                      <div className="ops-card h-24 animate-pulse" />
                    </div>
                  ) : (
                    <div className="flex flex-1 items-center justify-center p-6 sm:p-8">
                      <div className="ops-card max-w-md space-y-3 p-6">
                        <PhoneCall
                          className="h-5 w-5"
                          strokeWidth={1.5}
                          style={{ color: "var(--accent-text)" }}
                          aria-hidden="true"
                        />
                        <h1 className="text-[16px] font-semibold tracking-tight">
                          Ready for Live Voice Telemetry
                        </h1>
                        <p className="text-[13px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                          Select a call from the roster, or launch a live ConversationRelay session
                          in the Call Simulator to watch deterministic guardrails, barge-in cuts,
                          spoken fillers, and TTFT waterfalls stream in real time.
                        </p>
                        <div className="flex flex-wrap gap-2 pt-1">
                          <button
                            type="button"
                            onClick={() => setActiveTab("simulator")}
                            className="ops-transition ops-touch-target ops-btn-primary rounded-[6px] px-3 py-1.5 text-[13px] font-medium"
                          >
                            Open Call Simulator
                          </button>
                          <button
                            type="button"
                            onClick={() => setActiveTab("evals")}
                            className="ops-transition ops-touch-target ops-btn-secondary rounded-[6px] px-3 py-1.5 text-[13px] font-medium"
                          >
                            Run Golden Evals
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </main>
              </div>
            </div>
          )}

          {activeTab === "handoffs" && (
            <HandoffDesk
              handoffs={handoffs}
              loaded={handoffsLoaded}
              pendingActions={pendingActions}
              supervisorName={supervisorName}
              onSupervisorNameChange={setSupervisorName}
              onClaim={handleClaimHandoff}
              onDial={handleDialSpecialist}
              onResolve={handleResolveHandoff}
            />
          )}

          <main
            id={activeTab === "simulator" ? "main-content" : undefined}
            tabIndex={activeTab === "simulator" ? -1 : undefined}
            hidden={activeTab !== "simulator"}
            className={activeTab === "simulator" ? "flex min-h-0 flex-1 flex-col" : undefined}
          >
            <CallSimulator
              onCallStarted={handleSimulatorCallStarted}
            />
          </main>

          {activeTab === "evals" && (
            <EvalLab
              scenarios={scenarios}
              runs={evalRuns}
              running={evalRunning}
              loadingScenarios={loadingScenarios}
              onRunSuite={handleRunEvalSuite}
              onRetryScenarios={loadScenarios}
            />
          )}
        </>
      )}

      <ConfirmDialog
        open={confirmDrainOpen}
        title="Drain this voice node?"
        description="This node starts reporting not-ready at once."
        consequence="Load balancers stop sending calls after their next failed health checks. Calls that arrive before then go to a specialist conference."
        confirmLabel="Confirm Drain"
        tone="danger"
        busy={drainBusy}
        onConfirm={() => void executeSetDrain(true)}
        onCancel={() => setConfirmDrainOpen(false)}
      />

      <ConfirmDialog
        open={Boolean(pendingHandoffSid)}
        title="Force warm handoff?"
        description={`Request a transfer of ${pendingHandoffCall?.customer_name ?? "this caller"} (${pendingHandoffSid ?? ""}) to the specialist queue with a redacted briefing.`}
        consequence="The AI agent session ends and the caller joins a conference, where a specialist must pick up."
        confirmLabel="Confirm Handoff"
        tone="danger"
        busy={forcingHandoff}
        onConfirm={() => {
          if (pendingHandoffSid) void executeForceHandoff(pendingHandoffSid);
        }}
        onCancel={() => setPendingHandoffSid(null)}
      />

      <ShortcutsDialog
        open={shortcutsOpen}
        status={status}
        onClose={() => setShortcutsOpen(false)}
      />
    </div>
  );
}
