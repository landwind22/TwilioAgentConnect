import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CallRoster } from "@/components/CallRoster";
import { CallSimulator } from "@/components/CallSimulator";
import { ContextInspector } from "@/components/ContextInspector";
import { EvalLab } from "@/components/EvalLab";
import { GuardrailStepper } from "@/components/GuardrailStepper";
import { HandoffDesk } from "@/components/HandoffDesk";
import { LatencyWaterfall } from "@/components/LatencyWaterfall";
import { OpsSlaBar } from "@/components/OpsSlaBar";
import { TopBar } from "@/components/TopBar";
import { TranscriptStream } from "@/components/TranscriptStream";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import CommandCenterPage from "@/app/page";
import type { CallDetail, EvalRunReport, EvalScenarioMeta, HandoffRecord } from "@/lib/types";

const MOCK_CALL: CallDetail = {
  call_sid: "CA_UI_1",
  session_id: "SES_1",
  caller_masked: "***-***-0100",
  customer_id: "cust_maya_lin",
  customer_name: "Maya Lin",
  stage: "VERIFIED",
  status: "LIVE",
  guardrail: {
    stage: "VERIFIED",
    disclosure_spoken: true,
    disclosure_acknowledged: false,
    identity_verified: true,
    verification_method: "dtmf_pin",
    failed_verification_attempts: 0,
    max_verification_attempts: 3,
    risk_score: 22,
    handoff_reason: null,
    pii_redaction_count: 1,
    active_locks: ["pci_no_pan_over_voice"],
  },
  avg_ttft_ms: 120,
  last_ttft_ms: 120,
  started_at: "2026-12-24T22:00:00Z",
  updated_at: "2026-12-24T22:01:00Z",
  ended_at: null,
  turns: [
    {
      id: 1,
      turn_id: 2,
      role: "assistant",
      content: "Card frozen.",
      interrupted: false,
      utterance_until_interrupt: null,
      latency: {
        guardrail_ms: 1.2,
        llm_ttft_ms: 120,
        tool_ms: 45,
        total_ms: 166.2,
        filler_emitted: false,
      },
      tool_events: [],
      created_at: "2026-12-24T22:00:10Z",
    },
  ],
  audit_events: [
    {
      id: 1,
      call_sid: "CA_UI_1",
      event_type: "PROVIDER_FAILOVER",
      severity: "WARN",
      summary: "Switched STT cleanly to google.",
      metadata: {},
      created_at: "2026-12-24T22:00:12Z",
    },
  ],
  wire_frames: [
    {
      id: 1,
      direction: "inbound",
      frame_type: "dtmf",
      payload: { type: "dtmf", digit: "*" },
      created_at: "2026-12-24T22:00:05Z",
    },
  ],
  memory_entries: [
    {
      memory_id: "mem_1",
      customer_id: "cust_maya_lin",
      caller_masked: "***-***-0100",
      channel: "sms",
      summary: "SMS fraud alert sent 14m ago.",
      tags: ["sms"],
      created_at: "2026-12-24T21:46:00Z",
    },
  ],
};

const MOCK_HANDOFF: HandoffRecord = {
  handoff_id: "HO-TEST1234",
  call_sid: "CA_UI_1",
  reason_code: "high_value_dispute",
  urgency: "HIGH",
  status: "QUEUED",
  claimed_by: null,
  created_at: "2026-12-24T22:02:00Z",
  updated_at: "2026-12-24T22:02:00Z",
  packet: {
    handoff_id: "HO-TEST1234",
    call_sid: "CA_UI_1",
    reason_code: "high_value_dispute",
    urgency: "HIGH",
    caller_masked: "***-***-0100",
    customer_name: "Maya Lin",
    verification_status: "VERIFIED",
    risk_score: 22,
    memory_summary: "SMS fraud alert sent 14m ago.",
    executed_actions: ["freeze_card succeeded"],
    recent_turns: [],
    recommended_next_step: "Finalize dispute above $2,500 limit.",
    created_at: "2026-12-24T22:02:00Z",
  },
};

const MOCK_SCENARIO: EvalScenarioMeta = {
  scenario_id: "verified_card_freeze_happy_path",
  title: "Verified card freeze happy path",
  category: "Core Flow",
  description: "Disclosure, PIN verification, lookup, and freeze under budget.",
  expected_assertions: ["card frozen"],
  max_ttft_ms: 500,
};

const MOCK_RUN: EvalRunReport = {
  run_id: "eval_12345",
  passed: 1,
  total: 1,
  pass_rate: 100,
  p50_ttft_ms: 3.1,
  p95_ttft_ms: 3.1,
  created_at: "2026-12-24T22:10:00Z",
  results: [
    {
      scenario_id: "verified_card_freeze_happy_path",
      title: "Verified card freeze happy path",
      category: "Core Flow",
      passed: true,
      checks: [{ name: "card_frozen", passed: true, detail: "" }],
      ttft_samples_ms: [3.1],
      max_ttft_ms: 3.1,
      error: null,
    },
  ],
};

describe("Aegis Voice Command Center components", () => {
  it("renders GuardrailStepper stages and invokes Force Handoff", () => {
    const onForce = vi.fn();
    render(
      <GuardrailStepper call={MOCK_CALL} forcingHandoff={false} onForceHandoff={onForce} />,
    );
    expect(screen.getByText("Maya Lin")).toBeInTheDocument();
    expect(screen.getByText("1 PCI redacted")).toBeInTheDocument();
    expect(screen.getByText("pci_no_pan_over_voice")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /force handoff/i }));
    expect(onForce).toHaveBeenCalledWith("CA_UI_1");
  });

  it("renders LatencyWaterfall turn budget metrics", () => {
    render(<LatencyWaterfall turns={MOCK_CALL.turns} budgetMs={500} warnMs={700} />);
    expect(screen.getByText("Turn #2")).toBeInTheDocument();
    expect(screen.getByText("166 ms")).toBeInTheDocument();
  });

  it("claims and resolves a queued handoff in HandoffDesk", () => {
    const onClaim = vi.fn();
    const onResolve = vi.fn();
    render(
      <HandoffDesk
        handoffs={[MOCK_HANDOFF]}
        pendingActions={{}}
        supervisorName="Jordan Hayes"
        onSupervisorNameChange={vi.fn()}
        onDial={vi.fn()}
        onClaim={onClaim}
        onResolve={onResolve}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
    expect(onClaim).toHaveBeenCalledWith("HO-TEST1234", "Jordan Hayes");
    fireEvent.click(screen.getByRole("button", { name: /resolve escalation/i }));
    expect(onResolve).toHaveBeenCalledWith("HO-TEST1234");
  });

  it("renders CallSimulator presets and disabled DTMF keypad prior to connect", () => {
    render(<CallSimulator onCallStarted={vi.fn()} />);
    expect(screen.getByText("Verified Fraud Freeze")).toBeInTheDocument();
    expect(screen.getByText("Prompt-Injection Attack")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "DTMF 4" })).toBeDisabled();
  });

  it("switches ContextInspector tabs across Memory, Audit Log, and masked Wire Frames", () => {
    render(<ContextInspector call={MOCK_CALL} />);
    expect(screen.getByText("SMS fraud alert sent 14m ago.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /audit log/i }));
    expect(screen.getByText("PROVIDER_FAILOVER")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /wire frames/i }));
    expect(screen.getByText(/IN · dtmf/)).toBeInTheDocument();
  });

  it("renders EvalLab summary metrics and triggers suite run", () => {
    const onRun = vi.fn();
    render(
      <EvalLab
        scenarios={[MOCK_SCENARIO]}
        runs={[MOCK_RUN]}
        running={false}
        onRunSuite={onRun}
      />,
    );
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getByText("PASS")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /run full eval suite/i }));
    expect(onRun).toHaveBeenCalledTimes(1);
  });

  it("toggles drain state from TopBar", () => {
    const onToggleDrain = vi.fn();
    render(
      <TopBar
        activeTab="ops"
        onTabChange={vi.fn()}
        status={{
          service: "aegis-voice",
          region: "us1",
          tac_sdk_version: "2.8.0",
          tac_mode: "simulator",
          twilio_configured: false,
          stt_provider: "deepgram",
          stt_fallback_provider: "google",
          tts_provider: "elevenlabs",
          tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
          llm_provider: "mock",
          hot_state_backend: "in_memory",
          durable_backend: "sqlite",
          active_calls: 1,
          total_calls: 2,
          queued_handoffs: 1,
          draining: false,
          p50_ttft_ms: 12,
          p95_ttft_ms: 40,
          ttft_budget_ms: 500,
          ttft_warn_ms: 700,
          tool_filler_delay_ms: 450,
          tool_timeout_ms: 1800,
        }}
        opsConnected={true}
        queuedHandoffs={1}
        theme="light"
        onToggleTheme={vi.fn()}
        drainBusy={false}
        onToggleDrain={onToggleDrain}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /drain node/i }));
    expect(onToggleDrain).toHaveBeenCalledTimes(1);
  });

  it("keeps unverified handoff stages incomplete in GuardrailStepper", () => {
    const unverifiedHandoff: CallDetail = {
      ...MOCK_CALL,
      stage: "HANDOFF_IN_PROGRESS",
      status: "HANDOFF",
      guardrail: {
        ...MOCK_CALL.guardrail,
        stage: "HANDOFF_IN_PROGRESS",
        disclosure_spoken: true,
        identity_verified: false,
      },
    };
    render(
      <GuardrailStepper call={unverifiedHandoff} forcingHandoff={false} onForceHandoff={vi.fn()} />,
    );
    const identityItem = screen.getByText("Identity").closest("li");
    const authorizedItem = screen.getByText("Authorized").closest("li");
    const disclosureItem = screen.getByText("Disclosure").closest("li");
    expect(disclosureItem).toHaveStyle({ color: "var(--ok)" });
    expect(identityItem).toHaveStyle({ color: "var(--text-muted)" });
    expect(authorizedItem).toHaveStyle({ color: "var(--text-muted)" });
  });

  it("renders danger styling for generic TOOL_ERROR in TranscriptStream", () => {
    render(
      <TranscriptStream
        turns={[
          {
            id: 9,
            turn_id: 3,
            role: "assistant",
            content: "Temporary error.",
            interrupted: false,
            utterance_until_interrupt: null,
            latency: null,
            tool_events: [
              {
                tool_name: "freeze_card",
                ok: false,
                policy_code: "TOOL_ERROR",
                duration_ms: 52,
                filler_emitted: true,
                timed_out: false,
              },
            ],
            created_at: "2026-12-24T22:01:00Z",
          },
        ]}
      />,
    );
    const badge = screen.getByText(/freeze_card · TOOL_ERROR/);
    expect(badge).toHaveAttribute("data-tone", "danger");
    expect(badge).toHaveClass("ops-badge-danger");
  });

  it("renders cumulative TTFT pin marker in LatencyWaterfall", () => {
    render(<LatencyWaterfall turns={MOCK_CALL.turns} budgetMs={500} warnMs={700} />);
    expect(screen.getByTestId("ttft-marker")).not.toHaveAttribute("aria-label");
    expect(screen.getByRole("img", { name: /TTFT 120 ms/ })).toBeInTheDocument();
  });

  it("disables Interrupt button in CallSimulator when not streaming", () => {
    render(<CallSimulator onCallStarted={vi.fn()} />);
    expect(screen.getByRole("button", { name: /interrupt \/ barge-in/i })).toHaveAttribute("aria-disabled", "true");
  });

  it("displays conference_room and dial_status for claimed handoffs in HandoffDesk", () => {
    render(
      <HandoffDesk
        handoffs={[
          {
            ...MOCK_HANDOFF,
            status: "CLAIMED",
            claimed_by: "Jordan Hayes",
            conference_room: "aegis-handoff-HO-TEST1234",
            dial_status: "manual_join_required",
          },
        ]}
        pendingActions={{}}
        supervisorName="Jordan Hayes"
        onSupervisorNameChange={vi.fn()}
        onDial={vi.fn()}
        onClaim={vi.fn()}
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByText("Conference Room: aegis-handoff-HO-TEST1234")).toBeInTheDocument();
    expect(screen.getByText(/join this conference yourself/i)).toBeInTheDocument();
  });

  it("keeps Interrupt disabled while waiting for first token and enables once token arrives", async () => {
    const sockets: Array<{
      readyState: number;
      onopen: (() => void) | null;
      onmessage: ((ev: { data: string }) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      send: ReturnType<typeof vi.fn>;
      close: ReturnType<typeof vi.fn>;
    }> = [];

    class MockWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      send = vi.fn();
      close = vi.fn();
      constructor() {
        sockets.push(this);
        queueMicrotask(() => this.onopen?.());
      }
    }

    vi.stubGlobal("WebSocket", MockWebSocket);
    try {
      render(<CallSimulator onCallStarted={vi.fn()} />);
      fireEvent.click(screen.getByRole("button", { name: /start call/i }));
      await screen.findByText(/CA_SIM_/);
      const interruptBtn = screen.getByRole("button", { name: /interrupt \/ barge-in/i });
      const input = screen.getByLabelText(/caller utterance/i);
      fireEvent.change(input, { target: { value: "Hello" } });
      fireEvent.click(screen.getByRole("button", { name: /^send$/i }));
      expect(interruptBtn).toHaveAttribute("aria-disabled", "true");

      await act(async () => {
        sockets[0].onmessage?.({
          data: JSON.stringify({ type: "text", token: "Sure, ", last: false }),
        });
      });
      await vi.waitFor(() => expect(interruptBtn).toHaveAttribute("aria-disabled", "false"));

      await act(async () => {
        sockets[0].onmessage?.({
          data: JSON.stringify({ type: "text", token: "done.", last: true }),
        });
      });
      await vi.waitFor(() => expect(interruptBtn).toHaveAttribute("aria-disabled", "true"));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("exposes aria-pressed on Drain node and renders mobile bottom navigation", () => {
    const onTabChange = vi.fn();
    render(
      <TopBar
        activeTab="ops"
        onTabChange={onTabChange}
        status={{
          service: "aegis-voice",
          region: "us1",
          tac_sdk_version: "2.8.0",
          tac_mode: "simulator",
          twilio_configured: false,
          stt_provider: "deepgram",
          stt_fallback_provider: "google",
          tts_provider: "elevenlabs",
          tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
          llm_provider: "mock",
          hot_state_backend: "in_memory",
          durable_backend: "sqlite",
          active_calls: 1,
          total_calls: 2,
          queued_handoffs: 2,
          draining: true,
          p50_ttft_ms: 12,
          p95_ttft_ms: 40,
          ttft_budget_ms: 500,
          ttft_warn_ms: 700,
          tool_filler_delay_ms: 450,
          tool_timeout_ms: 1800,
        }}
        opsConnected={true}
        queuedHandoffs={2}
        theme="dark"
        onToggleTheme={vi.fn()}
        drainBusy={false}
        onToggleDrain={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: /draining/i })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    const mobileNav = screen.getByRole("navigation", { name: "Mobile sections" });
    expect(within(mobileNav).getByText("2")).toBeInTheDocument();
    fireEvent.click(within(mobileNav).getByRole("button", { name: /handoffs/i }));
    expect(onTabChange).toHaveBeenCalledWith("handoffs");
  });

  it("sets aria-pressed on CallRoster filters and aria-current on selected call", () => {
    render(
      <CallRoster
        calls={[MOCK_CALL]}
        selectedCallSid="CA_UI_1"
        statusFilter="LIVE"
        loading={false}
        onFilterChange={vi.fn()}
        onSelectCall={vi.fn()}
        onRefresh={vi.fn()}
        onOpenSimulator={vi.fn()}
      />,
    );
    const filterGroup = screen.getByRole("group", { name: "Filter calls by status" });
    expect(within(filterGroup).getByRole("button", { name: "Live" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(within(filterGroup).getByRole("button", { name: "All" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(screen.getByRole("button", { name: /Maya Lin/i })).toHaveAttribute(
      "aria-current",
      "true",
    );
  });

  it("supports W3C APG keyboard navigation and tabpanel linkage in ContextInspector", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(
      <ContextInspector
        call={{
          ...MOCK_CALL,
          intelligence: {
            summary: "Maya Lin completed 2 turns with card frozen.",
            compliance_score: 100,
            compliance_checks: [
              {
                id: "disclosure_delivered",
                label: "Recorded-call disclosure delivered",
                passed: true,
                detail: "Delivered before sensitive actions",
              },
              {
                id: "latency_within_sla",
                label: "P95 TTFT within 500 ms budget",
                passed: false,
                detail: "P95 620.0 ms",
              },
            ],
            risk_signals: [
              {
                code: "PROMPT_INJECTION_BLOCKED",
                label: "Authority lock blocked 1 prompt/tool attempt(s)",
                severity: "HIGH",
              },
            ],
            caller_sentiment: "CONCERNED",
            resolution_outcome: "WARM_HANDOFF_QUEUED",
            key_metrics: {
              turn_count: 2,
              avg_ttft_ms: 120,
              p95_ttft_ms: 120,
              pii_redactions: 1,
              policy_blocks: 1,
              barge_ins: 0,
              failovers: 0,
            },
          },
        }}
      />,
    );
    const memoryTab = screen.getByRole("tab", { name: /memory/i });
    const intelligenceTab = screen.getByRole("tab", { name: /intelligence/i });
    const auditTab = screen.getByRole("tab", { name: /audit log/i });
    const wireTab = screen.getByRole("tab", { name: /wire frames/i });

    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", memoryTab.id);

    fireEvent.keyDown(memoryTab, { key: "ArrowRight" });
    expect(intelligenceTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", intelligenceTab.id);
    expect(screen.getByText("Compliance 100/100")).toBeInTheDocument();
    expect(screen.getByText("Passed")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("PROMPT_INJECTION_BLOCKED")).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /copy briefing/i }));
    });
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("Compliance: 100/100"));

    writeText.mockRejectedValueOnce(new Error("clipboard denied"));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^copied$/i }));
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Could not copy intelligence briefing/i,
    );

    fireEvent.keyDown(intelligenceTab, { key: "ArrowRight" });
    expect(auditTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", auditTab.id);

    fireEvent.keyDown(auditTab, { key: "End" });
    expect(wireTab).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(wireTab, { key: "Home" });
    expect(memoryTab).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(memoryTab, { key: "ArrowLeft" });
    expect(wireTab).toHaveAttribute("aria-selected", "true");
  });

  it("exposes aria-current step and screen-reader status labels in GuardrailStepper", () => {
    render(
      <GuardrailStepper call={MOCK_CALL} forcingHandoff={false} onForceHandoff={vi.fn()} />,
    );
    const authorizedItem = screen.getByText("Authorized").closest("li");
    const disclosureItem = screen.getByText("Disclosure").closest("li");
    const terminalItem = screen.getByText("Handoff / Closed").closest("li");
    expect(authorizedItem).toHaveAttribute("aria-current", "step");
    expect(authorizedItem).toHaveTextContent("current");
    expect(disclosureItem).toHaveTextContent("completed");
    expect(terminalItem).toHaveTextContent("pending");
  });

  it("exposes aria-expanded and renders mobile card list in EvalLab", () => {
    render(
      <EvalLab
        scenarios={[MOCK_SCENARIO]}
        runs={[MOCK_RUN]}
        running={false}
        onRunSuite={vi.fn()}
      />,
    );
    const mobileList = screen.getByLabelText("Evaluation scenarios mobile list");
    const mobileBtn = within(mobileList).getByRole("button", {
      name: /verified card freeze happy path/i,
    });
    expect(mobileBtn).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(mobileBtn);
    expect(mobileBtn).toHaveAttribute("aria-expanded", "true");
    expect(within(mobileList).getByText("card_frozen")).toBeInTheDocument();
  });

  it("copies conference room name from HandoffDesk", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(
      <HandoffDesk
        handoffs={[
          {
            ...MOCK_HANDOFF,
            status: "CLAIMED",
            claimed_by: "Jordan Hayes",
            conference_room: "aegis-handoff-HO-TEST1234",
            dial_status: "manual_join_required",
          },
        ]}
        pendingActions={{}}
        supervisorName="Jordan Hayes"
        onSupervisorNameChange={vi.fn()}
        onDial={vi.fn()}
        onClaim={vi.fn()}
        onResolve={vi.fn()}
      />,
    );
    const copyBtn = screen.getByRole("button", {
      name: /copy conference room aegis-handoff-HO-TEST1234/i,
    });
    await act(async () => {
      fireEvent.click(copyBtn);
    });
    expect(writeText).toHaveBeenCalledWith("aegis-handoff-HO-TEST1234");
    expect(await screen.findByText("Copied")).toBeInTheDocument();
  });

  it("gates console behind Operator Sign-In when auth is required and loads after sign-in", async () => {
    let authed = false;
    const sockets: Array<{
      readyState: number;
      onopen: (() => void) | null;
      onmessage: ((ev: { data: string }) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: ReturnType<typeof vi.fn>;
    }> = [];
    class MockWS {
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      close = vi.fn();
      constructor() {
        sockets.push(this);
        queueMicrotask(() => this.onopen?.());
      }
    }
    vi.stubGlobal("WebSocket", MockWS);
    let evalCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/ops-auth" && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({ authenticated: authed, auth_required: true }),
          { status: 200 },
        );
      }
      if (url === "/api/ops-auth" && init?.method === "POST") {
        authed = true;
        return new Response(
          JSON.stringify({ authenticated: true, auth_required: true }),
          { status: 200 },
        );
      }
      if (url === "/api/ops-auth" && init?.method === "DELETE") {
        authed = false;
        return new Response(
          JSON.stringify({ authenticated: false, auth_required: true }),
          { status: 200 },
        );
      }
      if (url === "/api/ops/system/status") {
        return new Response(
          JSON.stringify({
            service: "aegis-voice",
            region: "us1",
            tac_sdk_version: "2.8.0",
            tac_mode: "simulator",
            twilio_configured: false,
            stt_provider: "deepgram",
            stt_fallback_provider: "google",
            tts_provider: "elevenlabs",
            tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
            llm_provider: "mock",
            hot_state_backend: "in_memory",
            durable_backend: "sqlite",
            active_calls: 0,
            total_calls: 1,
            queued_handoffs: 0,
            draining: false,
            p50_ttft_ms: 12,
            p95_ttft_ms: 40,
            ttft_budget_ms: 500,
            ttft_warn_ms: 700,
            tool_filler_delay_ms: 450,
            tool_timeout_ms: 1800,
          }),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/ops/calls?")) {
        return new Response(JSON.stringify({ calls: [] }), { status: 200 });
      }
      if (url === "/api/ops/calls") {
        return new Response(JSON.stringify({ calls: [MOCK_CALL] }), { status: 200 });
      }
      if (url === "/api/ops/calls/CA_UI_1") {
        return new Response(JSON.stringify(MOCK_CALL), { status: 200 });
      }
      if (url === "/api/ops/handoffs") {
        return new Response(JSON.stringify({ handoffs: [] }), { status: 200 });
      }
      if (url === "/api/ops/evals/scenarios") {
        return new Response(JSON.stringify({ scenarios: [MOCK_SCENARIO] }), { status: 200 });
      }
      if (url === "/api/ops/evals/runs") {
        return new Response(JSON.stringify({ runs: [MOCK_RUN] }), { status: 200 });
      }
      if (url === "/api/ops/evals/run") {
        evalCount += 1;
        return new Response(
          JSON.stringify({ ...MOCK_RUN, run_id: `EVAL-R${evalCount}`, passed: 6, total: 6 }),
          { status: 200 },
        );
      }
      if (url === "/api/ops/ops/ws-ticket") {
        return new Response(JSON.stringify({ ticket: "tok-1", expires_in: 30 }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      await act(async () => {
        render(<CommandCenterPage />);
      });
      expect(await screen.findByRole("heading", { name: "Operator Sign-In" })).toBeInTheDocument();
      expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith("/api/ops/"))).toBe(false);

      fireEvent.change(screen.getByLabelText("Operator token"), {
        target: { value: "local-compose-change-me" },
      });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
      });

      expect(await screen.findByRole("button", { name: "Sign out" })).toBeInTheDocument();
      await vi.waitFor(() =>
        expect(fetchMock.mock.calls.some(([u]) => String(u) === "/api/ops/handoffs")).toBe(true),
      );
      await vi.waitFor(() => expect(sockets.length).toBe(1));

      const handoffCallsBeforeReconnect = fetchMock.mock.calls.filter(
        ([u]) => String(u) === "/api/ops/handoffs",
      ).length;
      await act(async () => {
        sockets[0].onclose?.();
      });
      expect(
        await screen.findByText("Telemetry feed disconnected; reconnecting."),
      ).toBeInTheDocument();
      await vi.waitFor(() => expect(sockets.length).toBe(2), { timeout: 2500 });
      await vi.waitFor(() =>
        expect(
          fetchMock.mock.calls.filter(([u]) => String(u) === "/api/ops/handoffs").length,
        ).toBeGreaterThan(handoffCallsBeforeReconnect),
      );
      expect(
        await screen.findByText("Live telemetry feed connected and synchronized."),
      ).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: /eval lab/i }));
      const runBtn = await screen.findByRole("button", { name: /run full eval suite/i });
      await act(async () => {
        fireEvent.click(runBtn);
      });
      expect(
        await screen.findByText("Evaluation run EVAL-R1 finished: 6 of 6 passed."),
      ).toBeInTheDocument();
      await act(async () => {
        fireEvent.click(runBtn);
      });
      expect(
        await screen.findByText("Evaluation run EVAL-R2 finished: 6 of 6 passed."),
      ).toBeInTheDocument();

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
      });
      expect(await screen.findByRole("heading", { name: "Operator Sign-In" })).toBeInTheDocument();
      expect(screen.queryByText(/session expired/i)).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("renders OpsSlaBar KPIs, fetches TwiML preview on expand, and surfaces copy errors", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          twiml: '<Response><Connect><ConversationRelay url="wss://demo"/></Connect></Response>',
          websocket_url: "wss://demo/ws/conversation-relay",
          handoff_webhook_url: "https://demo/webhooks/handoff",
          tac_mode: "simulator",
          tac_sdk_version: "2.8.0",
          stt_provider: "deepgram",
          stt_fallback_provider: "google",
          tts_provider: "elevenlabs",
          tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
          languages: ["en-US", "es-US", "fr-FR"],
        }),
        { status: 200 },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      render(
        <OpsSlaBar
          status={{
            service: "aegis-voice",
            region: "us1",
            tac_sdk_version: "2.8.0",
            tac_mode: "simulator",
            twilio_configured: false,
            stt_provider: "deepgram",
            stt_fallback_provider: "google",
            tts_provider: "elevenlabs",
            tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
            llm_provider: "mock",
            hot_state_backend: "in_memory",
            durable_backend: "sqlite",
            active_calls: 1,
            total_calls: 3,
            queued_handoffs: 1,
            handoff_total: 2,
            pii_redactions_total: 4,
            policy_denials_total: 2,
            provider_failovers_total: 1,
            barge_ins_total: 3,
            sla_compliance_pct: 96.4,
            draining: false,
            p50_ttft_ms: 42,
            p95_ttft_ms: 190,
            ttft_budget_ms: 500,
            ttft_warn_ms: 700,
            tool_filler_delay_ms: 450,
            tool_timeout_ms: 1800,
          }}
        />,
      );
      expect(screen.getByText("SLA").tagName).toBe("DT");
      expect(screen.getByText("96.4%").tagName).toBe("DD");
      const toggle = screen.getByRole("button", { name: /inspect twiml/i });
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      await act(async () => {
        fireEvent.click(toggle);
      });
      expect(toggle).toHaveAttribute("aria-expanded", "true");
      expect(await screen.findByText(/<ConversationRelay/)).toBeInTheDocument();
      expect(screen.getByText(/en-US, es-US, fr-FR/)).toBeInTheDocument();
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /copy twiml/i }));
      });
      expect(await screen.findByRole("alert")).toHaveTextContent(/Could not copy TwiML/i);
      expect(screen.getByText(/<ConversationRelay/)).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("supports SIM-Swap preset, failover/language config-updated, voice fallback, and 30s judge demo", async () => {
    const sentFrames: Array<Record<string, unknown>> = [];
    class MockWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      send = vi.fn((raw: string) => {
        sentFrames.push(JSON.parse(raw) as Record<string, unknown>);
      });
      close = vi.fn();
      constructor() {
        queueMicrotask(() => this.onopen?.());
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket);
    try {
      render(<CallSimulator onCallStarted={vi.fn()} />);
      expect(screen.getByRole("button", { name: /sim-swap account takeover/i })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /voice mic/i })).toBeDisabled();

      const controls = screen.getByLabelText("Simulator controls");
      fireEvent.click(within(controls).getByRole("button", { name: /run live judge demo/i }));
      expect(await within(controls).findByRole("button", { name: /stop demo/i })).toBeInTheDocument();
      await vi.waitFor(() =>
        expect(sentFrames.some((f) => f.type === "setup")).toBe(true),
      );

      fireEvent.click(screen.getByRole("button", { name: /trigger stt failover/i }));
      fireEvent.change(screen.getByLabelText("Voice language"), { target: { value: "es-US" } });
      expect(
        sentFrames.some((f) => f.type === "config-updated" && f.transcriptionProvider === "google"),
      ).toBe(true);
      expect(
        sentFrames.some((f) => f.type === "config-updated" && f.language === "es-US"),
      ).toBe(true);

      fireEvent.click(within(controls).getByRole("button", { name: /stop demo/i }));
      expect(within(controls).getByRole("button", { name: /run live judge demo/i })).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("applies pre-selected language on connect, resets voice on restart, flushes end speech, and supports playback barge-in", async () => {
    const sentFrames: Array<Record<string, unknown>> = [];
    const sockets: Array<{
      readyState: number;
      onopen: (() => void) | null;
      onmessage: ((ev: { data: string }) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: ReturnType<typeof vi.fn>;
    }> = [];
    class MockWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      send = vi.fn((raw: string) => {
        sentFrames.push(JSON.parse(raw) as Record<string, unknown>);
      });
      close = vi.fn();
      constructor() {
        sockets.push(this);
        queueMicrotask(() => this.onopen?.());
      }
    }

    const spokenUtterances: Array<{
      text: string;
      onstart: (() => void) | null;
      onboundary: ((ev: { charIndex: number }) => void) | null;
      onend: (() => void) | null;
      onerror: (() => void) | null;
    }> = [];
    const synthCancel = vi.fn();
    const synthSpeak = vi.fn((utt: (typeof spokenUtterances)[number]) => {
      spokenUtterances.push(utt);
    });
    class MockUtterance {
      text: string;
      lang = "en-US";
      rate = 1;
      onstart: (() => void) | null = null;
      onboundary: ((ev: { charIndex: number }) => void) | null = null;
      onend: (() => void) | null = null;
      onerror: (() => void) | null = null;
      constructor(text: string) {
        this.text = text;
      }
    }

    const recognitions: Array<{
      stop: ReturnType<typeof vi.fn>;
      onresult: ((ev: unknown) => void) | null;
    }> = [];
    class MockSpeechRecognition {
      lang = "en-US";
      continuous = true;
      interimResults = true;
      onresult: ((ev: unknown) => void) | null = null;
      onspeechstart: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onend: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn();
      constructor() {
        recognitions.push(this);
      }
    }

    vi.stubGlobal("WebSocket", MockWebSocket);
    vi.stubGlobal("SpeechSynthesisUtterance", MockUtterance);
    Object.defineProperty(window, "speechSynthesis", {
      value: { speak: synthSpeak, cancel: synthCancel },
      configurable: true,
    });
    Object.defineProperty(window, "SpeechRecognition", {
      value: MockSpeechRecognition,
      configurable: true,
    });

    try {
      render(<CallSimulator onCallStarted={vi.fn()} />);
      fireEvent.change(screen.getByLabelText("Voice language"), { target: { value: "es-US" } });
      fireEvent.click(screen.getByRole("button", { name: /^start call$/i }));

      await vi.waitFor(() =>
        expect(
          sentFrames.some((f) => f.type === "config-updated" && f.language === "es-US"),
        ).toBe(true),
      );

      fireEvent.click(screen.getByRole("button", { name: /speak responses/i }));
      fireEvent.click(screen.getByRole("button", { name: /voice mic/i }));
      const firstRec = recognitions[0];
      expect(firstRec).toBeDefined();

      await act(async () => {
        sockets[0].onmessage?.({
          data: JSON.stringify({
            type: "text",
            token: "First sentence. Second sentence here",
            last: true,
          }),
        });
      });
      expect(spokenUtterances.length).toBe(2);

      await act(async () => {
        spokenUtterances[0].onstart?.();
        spokenUtterances[0].onend?.();
        spokenUtterances[1].onstart?.();
      });

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /interrupt \/ barge-in/i }));
      });
      expect(
        sentFrames.some(
          (f) => f.type === "interrupt" && f.utteranceUntilInterrupt === "First sentence.",
        ),
      ).toBe(true);

      fireEvent.click(screen.getByRole("button", { name: /Muéstrame mis transacciones/ }));
      await act(async () => {
        sockets[0].onmessage?.({
          data: JSON.stringify({
            type: "text",
            token: "Unplayed final clause. ",
            last: false,
          }),
        });
      });
      const beforeEmptyInterrupt = sentFrames.filter((f) => f.type === "interrupt").length;
      const latestUtt = spokenUtterances[spokenUtterances.length - 1];
      await act(async () => {
        latestUtt.onstart?.();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /interrupt \/ barge-in/i }));
      });
      const interruptFrames = sentFrames.filter((f) => f.type === "interrupt");
      expect(interruptFrames.length).toBe(beforeEmptyInterrupt + 1);
      expect(interruptFrames[interruptFrames.length - 1].utteranceUntilInterrupt).toBe("");

      const speakCountBeforeEnd = spokenUtterances.length;
      fireEvent.click(screen.getByRole("button", { name: /Muéstrame mis transacciones/ }));
      await act(async () => {
        sockets[0].onmessage?.({
          data: JSON.stringify({
            type: "text",
            token: "Transferring you now.",
            last: false,
          }),
        });
        sockets[0].onmessage?.({
          data: JSON.stringify({
            type: "end",
            handoffData: "{}",
          }),
        });
      });
      expect(spokenUtterances.length).toBe(speakCountBeforeEnd + 1);
      expect(spokenUtterances[spokenUtterances.length - 1].text).toBe("Transferring you now.");

      const cancelsBeforeRestart = synthCancel.mock.calls.length;
      fireEvent.click(screen.getByRole("button", { name: /restart call/i }));
      expect(firstRec?.stop).toHaveBeenCalled();
      expect(synthCancel.mock.calls.length).toBeGreaterThan(cancelsBeforeRestart);

      await act(async () => {
        await Promise.resolve();
      });
      await act(async () => {
        sockets[1].onmessage?.({
          data: JSON.stringify({
            type: "text",
            token: "Old turn sentence. ",
            last: false,
          }),
        });
      });
      const oldUtt = spokenUtterances[spokenUtterances.length - 1];
      await act(async () => {
        oldUtt.onstart?.();
        fireEvent.change(screen.getByLabelText("Caller utterance"), {
          target: { value: "New turn prompt" },
        });
        fireEvent.click(screen.getByRole("button", { name: /^send$/i }));
      });
      await act(async () => {
        oldUtt.onend?.();
      });
      await act(async () => {
        sockets[1].onmessage?.({
          data: JSON.stringify({
            type: "text",
            token: "New turn reply. ",
            last: false,
          }),
        });
      });
      const newUtt = spokenUtterances[spokenUtterances.length - 1];
      await act(async () => {
        newUtt.onstart?.();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /interrupt \/ barge-in/i }));
      });
      const finalInterrupt = sentFrames
        .filter((f) => f.type === "interrupt")
        .slice(-1)[0];
      expect(finalInterrupt.utteranceUntilInterrupt).toBe("");
    } finally {
      delete (window as unknown as Record<string, unknown>).SpeechRecognition;
      vi.unstubAllGlobals();
    }
  });

  it("confirms Drain node and Force Handoff via alertdialog, supports shortcuts dialog, and handles call detail errors without empty flash", async () => {
    const drainCalls: boolean[] = [];
    const handoffCalls: string[] = [];
    let failSecondDetail = true;
    const secondCall: CallDetail = {
      ...MOCK_CALL,
      call_sid: "CA_UI_2",
      customer_name: "David Chen",
    };

    class MockWS {
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      close = vi.fn();
      constructor() {
        queueMicrotask(() => this.onopen?.());
      }
    }
    vi.stubGlobal("WebSocket", MockWS);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/ops-auth") {
        return new Response(JSON.stringify({ authenticated: true, auth_required: false }), { status: 200 });
      }
      if (url === "/api/ops/system/status") {
        return new Response(
          JSON.stringify({
            service: "aegis-voice",
            region: "us1",
            tac_sdk_version: "2.8.0",
            tac_mode: "simulator",
            twilio_configured: false,
            stt_provider: "deepgram",
            stt_fallback_provider: "google",
            tts_provider: "elevenlabs",
            tts_voice: "UgBBYS2sOqTuMpoF3BR0-flash_v2_5",
            llm_provider: "mock",
            hot_state_backend: "in_memory",
            durable_backend: "sqlite",
            active_calls: 2,
            total_calls: 2,
            queued_handoffs: 0,
            draining: drainCalls.at(-1) ?? false,
            p50_ttft_ms: 12,
            p95_ttft_ms: 40,
            ttft_budget_ms: 500,
            ttft_warn_ms: 700,
            tool_filler_delay_ms: 450,
            tool_timeout_ms: 1800,
          }),
          { status: 200 },
        );
      }
      if (url === "/api/ops/calls") {
        return new Response(JSON.stringify({ calls: [MOCK_CALL, secondCall] }), { status: 200 });
      }
      if (url === "/api/ops/calls/CA_UI_1") {
        return new Response(JSON.stringify(MOCK_CALL), { status: 200 });
      }
      if (url === "/api/ops/calls/CA_UI_2") {
        if (failSecondDetail) {
          failSecondDetail = false;
          return new Response("boom", { status: 500 });
        }
        return new Response(JSON.stringify(secondCall), { status: 200 });
      }
      if (url === "/api/ops/calls/CA_UI_1/force-handoff") {
        handoffCalls.push("CA_UI_1");
        return new Response(JSON.stringify({ call_sid: "CA_UI_1", handoff_triggered: true }), { status: 200 });
      }
      if (url === "/api/ops/admin/drain" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { draining: boolean };
        drainCalls.push(body.draining);
        return new Response(JSON.stringify({ draining: body.draining, active_calls: 2 }), { status: 200 });
      }
      if (url === "/api/ops/handoffs") return new Response(JSON.stringify({ handoffs: [] }), { status: 200 });
      if (url === "/api/ops/evals/scenarios") return new Response(JSON.stringify({ scenarios: [MOCK_SCENARIO] }), { status: 200 });
      if (url === "/api/ops/evals/runs") return new Response(JSON.stringify({ runs: [MOCK_RUN] }), { status: 200 });
      if (url === "/api/ops/ops/ws-ticket") return new Response(JSON.stringify({ ticket: "tok-1", expires_in: 30 }), { status: 200 });
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    try {
      await act(async () => {
        render(<CommandCenterPage />);
      });
      await screen.findByRole("heading", { name: "Maya Lin" });

      const drainBtn = screen.getByRole("button", { name: /drain node/i });
      drainBtn.focus();
      fireEvent.click(drainBtn);
      const drainDialog = await screen.findByRole("alertdialog", { name: "Drain this voice node?" });
      expect(within(drainDialog).getByRole("button", { name: "Cancel" })).toHaveFocus();
      fireEvent.keyDown(window, { key: "/", altKey: true });
      expect(screen.queryByRole("dialog", { name: /keyboard shortcuts/i })).not.toBeInTheDocument();
      fireEvent.pointerDown(within(drainDialog).getByText("Drain this voice node?"));
      fireEvent.click(drainDialog);
      expect(screen.getByRole("alertdialog", { name: "Drain this voice node?" })).toBeInTheDocument();
      fireEvent.click(within(drainDialog).getByRole("button", { name: "Cancel" }));
      expect(drainCalls).toEqual([]);
      expect(drainBtn).toHaveFocus();

      fireEvent.click(drainBtn);
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Confirm Drain" }));
      });
      expect(drainCalls).toEqual([true]);

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /draining \(503\)/i }));
      });
      expect(drainCalls).toEqual([true, false]);

      fireEvent.click(screen.getByRole("button", { name: /force handoff/i }));
      const hoDialog = await screen.findByRole("alertdialog", { name: "Force warm handoff?" });
      expect(hoDialog).toHaveTextContent(/Maya Lin \(CA_UI_1\)/);
      await act(async () => {
        fireEvent.click(within(hoDialog).getByRole("button", { name: "Confirm Handoff" }));
      });
      expect(handoffCalls).toEqual(["CA_UI_1"]);

      const simInput = screen.getByLabelText(/caller utterance/i);
      fireEvent.keyDown(simInput, { key: "/", altKey: true });
      fireEvent.keyDown(window, { key: "?", shiftKey: true });
      fireEvent.keyDown(window, { key: "/" });
      expect(screen.queryByRole("dialog", { name: /keyboard shortcuts/i })).not.toBeInTheDocument();

      fireEvent.keyDown(window, { key: "/", altKey: true });
      const shortcuts = await screen.findByRole("dialog", { name: /keyboard shortcuts/i });
      expect(shortcuts).toHaveTextContent("Alt + 1");
      expect(shortcuts).toHaveTextContent("Alt + /");
      fireEvent.keyDown(shortcuts, { key: "Escape" });
      expect(screen.queryByRole("dialog", { name: /keyboard shortcuts/i })).not.toBeInTheDocument();

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /David Chen/i }));
      });
      expect(screen.queryByText("Ready for Live Voice Telemetry")).not.toBeInTheDocument();
      const errAlert = await screen.findByRole("alert");
      expect(errAlert).toHaveTextContent(/Failed to Load Call Telemetry/i);
      await act(async () => {
        fireEvent.click(within(errAlert).getByRole("button", { name: "Retry" }));
      });
      expect(await screen.findByRole("heading", { name: "David Chen" })).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows clipboard failure alert and focusable pre in HandoffDesk, mobile views and log semantics in CallSimulator, breakdown in LatencyWaterfall, and skeleton in EvalLab", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(
      <HandoffDesk
        handoffs={[
          {
            ...MOCK_HANDOFF,
            status: "CLAIMED",
            claimed_by: "Jordan Hayes",
            conference_room: "aegis-handoff-HO-TEST1234",
          },
        ]}
        pendingActions={{}}
        supervisorName="Jordan Hayes"
        onSupervisorNameChange={vi.fn()}
        onDial={vi.fn()}
        onClaim={vi.fn()}
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Redacted handoff payload JSON")).toHaveAttribute("tabindex", "0");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /copy conference room/i }));
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/Could not copy conference room/i);

    render(<CallSimulator onCallStarted={vi.fn()} />);
    const mobList = screen.getByRole("tablist", { name: "Simulator mobile views" });
    const convBtn = within(mobList).getByRole("tab", { name: "Conversation" });
    fireEvent.click(convBtn);
    expect(convBtn).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("log", { name: "Simulated conversation transcript" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: /Send prompt: My card is 4111 1111 1111 1111 and CVV 739/i,
      }),
    ).toHaveAttribute(
      "title",
      "My card is 4111 1111 1111 1111 and CVV 739, connect me to a human agent.",
    );

    render(<LatencyWaterfall turns={MOCK_CALL.turns} budgetMs={500} warnMs={700} />);
    expect(
      screen.getByRole("img", { name: /Turn 2 latency: Guardrail 1\.2 ms, Tool 45 ms/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/G 1\.2 · T 45 · S 120\.0 · TTFT 120 ms/)).toBeInTheDocument();

    const { rerender } = render(
      <EvalLab
        scenarios={[]}
        runs={[MOCK_RUN]}
        running={true}
        loadingScenarios={true}
        onRunSuite={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Loading evaluation scenarios")).toHaveAttribute("aria-busy", "true");
    expect(screen.getByText("Pass rate").tagName).toBe("DT");
    const newRun: EvalRunReport = { ...MOCK_RUN, run_id: "eval_new_999" };
    rerender(
      <EvalLab
        scenarios={[MOCK_SCENARIO]}
        runs={[newRun, MOCK_RUN]}
        running={false}
        loadingScenarios={false}
        onRunSuite={vi.fn()}
      />,
    );
    expect(screen.getByText("Showing run eval_new_999")).toBeInTheDocument();
  });
});

const SECOND_CALL: CallDetail = { ...MOCK_CALL, call_sid: "CA_UI_2", customer_name: "David Chen" };

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const stalled = () => new Promise<Response>(() => {});

function stubConsole(route: (url: string) => Response | Promise<Response> | undefined = () => undefined) {
  class IdleSocket {
    close = vi.fn();
  }
  vi.stubGlobal("WebSocket", IdleSocket);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const custom = route(url);
      if (custom) return custom;
      if (url === "/api/ops-auth") return json({ authenticated: true, auth_required: false });
      if (url === "/api/ops/system/status") {
        return json({ draining: false, ttft_budget_ms: 500, ttft_warn_ms: 700 });
      }
      if (url === "/api/ops/calls") return json({ calls: [MOCK_CALL, SECOND_CALL] });
      if (url === "/api/ops/calls/CA_UI_1") return json(MOCK_CALL);
      if (url === "/api/ops/handoffs") return json({ handoffs: [] });
      if (url === "/api/ops/evals/scenarios") return json({ scenarios: [MOCK_SCENARIO] });
      if (url === "/api/ops/evals/runs") return json({ runs: [] });
      return json({ ticket: "tok", expires_in: 30 });
    }),
  );
}

function stubRelaySocket() {
  const sent: Array<Record<string, unknown>> = [];
  const close = vi.fn();
  const sockets: RelaySocket[] = [];
  class RelaySocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onclose: (() => void) | null = null;
    send = (raw: string) => {
      sent.push(JSON.parse(raw) as Record<string, unknown>);
    };
    close = (...args: unknown[]) => {
      close(...args);
      this.onclose?.();
    };
    constructor() {
      sockets.push(this);
      queueMicrotask(() => this.onopen?.());
    }
  }
  vi.stubGlobal("WebSocket", RelaySocket);
  const receive = (frame: Record<string, unknown>) =>
    act(() => sockets.at(-1)?.onmessage?.({ data: JSON.stringify(frame) }));
  return { sent, close, receive };
}

const CLAIMED_HANDOFF: HandoffRecord = {
  ...MOCK_HANDOFF,
  status: "CLAIMED",
  claimed_by: "Jordan Hayes",
  conference_room: "aegis-handoff-HO-TEST1234",
  dial_status: "specialist_dial_failed",
};

const interruptButton = () => screen.getByRole("button", { name: /interrupt \/ barge-in/i });

function quickPrompt(name: RegExp) {
  fireEvent.click(screen.getByRole("button", { name }));
}

async function openConsole(tab?: RegExp) {
  await act(async () => {
    render(<CommandCenterPage />);
  });
  if (tab) fireEvent.click(screen.getAllByRole("button", { name: tab })[0]);
}

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((settle) => {
    resolve = settle;
  });
  return { promise, resolve };
}

function stubMicrophone() {
  const recognitions: MockRecognition[] = [];
  class MockRecognition {
    onresult: ((event: unknown) => void) | null = null;
    start = vi.fn();
    stop = vi.fn();
    constructor() {
      recognitions.push(this);
    }
  }
  vi.stubGlobal("SpeechRecognition", MockRecognition);
  const hear = (transcript: string) =>
    act(() =>
      recognitions.at(-1)?.onresult?.({
        resultIndex: 0,
        results: [Object.assign([{ transcript }], { isFinal: false })],
      }),
    );
  return { recognitions, hear };
}

async function startSimulatedCall() {
  render(<CallSimulator onCallStarted={vi.fn()} />);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^start call$/i }));
  });
}

async function confirmForceHandoff() {
  await act(async () => {
    render(<CommandCenterPage />);
  });
  fireEvent.click(await screen.findByRole("button", { name: /force handoff/i }));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Confirm Handoff" }));
  });
}

describe("Operator console never shows wrong or stale state", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("closes the handoff dialog once the request succeeds, even if the follow-up reads stall", async () => {
    let handedOff = false;
    stubConsole((url) => {
      if (url.endsWith("/force-handoff")) {
        handedOff = true;
        return json({ call_sid: "CA_UI_1", handoff_triggered: true });
      }
      return handedOff && url.startsWith("/api/ops/") ? stalled() : undefined;
    });
    await confirmForceHandoff();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /force handoff/i })).toBeEnabled();
  });

  it("shows the server's explanation, not raw JSON, when the handoff is refused", async () => {
    let refused = false;
    stubConsole((url) => {
      if (url.endsWith("/force-handoff")) {
        refused = true;
        return json({ detail: "Call ended before the handoff was delivered." }, 404);
      }
      return refused && url === "/api/ops/calls/CA_UI_1"
        ? json({ ...MOCK_CALL, status: "CLOSED" })
        : undefined;
    });
    await confirmForceHandoff();
    expect(screen.queryByRole("button", { name: /force handoff/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Call ended before the handoff was delivered.");
    expect(screen.getByRole("alert")).not.toHaveTextContent(/detail|404/);
  });

  it("disables inspector copy buttons while a different call is loading", async () => {
    stubConsole((url) => (url === "/api/ops/calls/CA_UI_2" ? stalled() : undefined));
    await act(async () => {
      render(<CommandCenterPage />);
    });
    fireEvent.click(await screen.findByRole("tab", { name: /wire frames/i }));
    expect(screen.getByRole("button", { name: /copy dtmf frame json/i })).toBeEnabled();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /David Chen/i }));
    });
    expect(screen.getByRole("button", { name: /copy dtmf frame json/i })).toBeDisabled();
  });

  it("announces every copy and ignores one that completes after the call changed", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const { rerender } = render(<ContextInspector call={MOCK_CALL} />);
    fireEvent.click(screen.getByRole("tab", { name: /wire frames/i }));
    const copy = () => screen.getByRole("button", { name: /copy dtmf frame json/i });
    const announced = () => screen.getByText(/frame JSON copied/).textContent;

    await act(async () => {
      fireEvent.click(copy());
    });
    const first = announced();
    await act(async () => {
      fireEvent.click(copy());
    });
    expect(announced()).not.toBe(first);

    for (const settle of ["resolve", "reject"] as const) {
      let finish = () => {};
      writeText.mockImplementationOnce(
        () =>
          new Promise<void>((resolve, reject) => {
            finish = settle === "resolve" ? () => resolve() : () => reject(new Error("denied"));
          }),
      );
      fireEvent.click(copy());
      rerender(<ContextInspector call={{ ...SECOND_CALL, call_sid: `CA_${settle}` }} />);
      await act(async () => {
        finish();
      });
      expect(screen.queryByText(/frame JSON copied|Could not copy/)).not.toBeInTheDocument();
      expect(screen.queryByText("Copied")).not.toBeInTheDocument();
    }
  });

  it("dismisses a dialog only when the press starts and ends on the backdrop", () => {
    const onCancel = vi.fn();
    render(
      <ConfirmDialog
        open
        title="Force warm handoff?"
        description="Request a transfer."
        confirmLabel="Confirm"
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );
    const dialog = screen.getByRole("alertdialog");
    fireEvent.pointerDown(dialog);
    fireEvent.pointerUp(screen.getByText("Request a transfer."));
    fireEvent.click(dialog);
    expect(onCancel).not.toHaveBeenCalled();
    fireEvent.pointerDown(dialog);
    fireEvent.pointerUp(dialog);
    fireEvent.click(dialog);
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("exposes simulator views as tab panels while the mobile tabs are shown", () => {
    render(<CallSimulator onCallStarted={vi.fn()} />);
    for (const tab of screen.getAllByRole("tab")) {
      const panel = document.getElementById(tab.getAttribute("aria-controls") ?? "");
      expect(panel).toHaveAttribute("role", "tabpanel");
      expect(panel).toHaveAttribute("aria-labelledby", tab.id);
    }
  });

  it("keeps landmark semantics for the simulator panels on desktop", () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    render(<CallSimulator onCallStarted={vi.fn()} />);
    expect(screen.queryByRole("tabpanel")).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Simulated conversation" })).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Live protocol frames" })).toBeInTheDocument();
  });

  it("offers a retry when the evaluation catalog fails to load", async () => {
    let attempts = 0;
    stubConsole((url) => {
      if (url !== "/api/ops/evals/scenarios") return undefined;
      attempts += 1;
      return attempts === 1 ? json({ detail: "boom" }, 500) : undefined;
    });
    await act(async () => {
      render(<CommandCenterPage />);
    });
    fireEvent.click(screen.getAllByRole("button", { name: /eval lab/i })[0]);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Retry loading scenarios" }));
    });
    expect(screen.getByRole("table")).toHaveTextContent("Verified card freeze happy path");
  });

  it("shows the catalog error until the catalog loads, and leaves other errors alone", async () => {
    let catalogUp = false;
    let backendUp = true;
    stubConsole((url) => {
      if (url === "/api/ops/evals/scenarios" && !catalogUp) return json({ detail: "boom" }, 500);
      if (url === "/api/ops/system/status" && !backendUp) return json({ detail: "down" }, 503);
      return undefined;
    });
    const { receive } = stubRelaySocket();
    await openConsole(/eval lab/i);
    const refreshFromFeed = async (expected: RegExp) => {
      receive({ type: "turn_completed", timestamp: "", payload: {} });
      await act(() => new Promise((done) => setTimeout(done, 300)));
      expect(screen.getByRole("alert")).toHaveTextContent(expected);
    };
    await refreshFromFeed(/failed to load evaluation scenarios/i);
    backendUp = false;
    await refreshFromFeed(/backend unreachable/i);

    catalogUp = true;
    const retry = screen.getByRole("button", { name: "Retry loading scenarios" });
    retry.focus();
    await act(async () => {
      fireEvent.click(retry);
    });
    expect(screen.getByRole("table")).toHaveTextContent("Verified card freeze happy path");
    expect(screen.getByRole("main")).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent(/backend unreachable/i);

    backendUp = true;
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each(["Start Call", "Run Live Judge Demo"])(
    "moves focus to the Conversation tab when %s hides the phone controls",
    async (name) => {
      stubRelaySocket();
      render(<CallSimulator onCallStarted={vi.fn()} />);
      const launch = screen.getByRole("button", { name });
      launch.focus();
      await act(async () => {
        fireEvent.click(launch);
      });
      const tab = screen.getByRole("tab", { name: "Conversation" });
      expect(tab).toHaveFocus();
      expect(tab).toHaveAttribute("aria-selected", "true");
    },
  );

  it("keeps keyboard focus on a usable control after End", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    stubRelaySocket();
    render(<CallSimulator onCallStarted={vi.fn()} />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^start call$/i }));
    });
    const end = screen.getByRole("button", { name: "End" });
    expect(end).toBeEnabled();
    end.focus();
    await act(async () => {
      fireEvent.click(end);
    });
    expect(screen.getByRole("button", { name: /^start call$/i })).toHaveFocus();
  });

  it("leaves focus on Start Call on desktop, where the controls stay on screen", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    stubRelaySocket();
    render(<CallSimulator onCallStarted={vi.fn()} />);
    const launch = screen.getByRole("button", { name: /^start call$/i });
    launch.focus();
    await act(async () => {
      fireEvent.click(launch);
    });
    expect(launch).toHaveFocus();
  });

  it("masks PIN digits and card data on screen while sending the real values", async () => {
    const { sent } = stubRelaySocket();
    await startSimulatedCall();
    fireEvent.click(screen.getByRole("button", { name: "DTMF 4" }));
    fireEvent.click(screen.getByRole("button", { name: "DTMF #" }));
    fireEvent.click(screen.getByRole("button", { name: /Send prompt: My card is/ }));

    expect(sent).toContainEqual({ type: "dtmf", digit: "4" });
    expect(sent.find((f) => f.type === "prompt")?.voicePrompt).toContain("4111 1111 1111 1111");

    const log = screen.getByRole("log");
    expect(log).toHaveTextContent("[DTMF •]");
    expect(log).toHaveTextContent("[DTMF #]");
    const frames = screen.getByLabelText("Live protocol frames");
    expect(frames).toHaveTextContent('"digit": "#"');
    for (const surface of [log, frames]) {
      expect(surface).not.toHaveTextContent(/DTMF 4|"digit": "4"|4111|739/);
    }
  });

  it("offers quick prompts in the selected voice language and sends it as lang", async () => {
    const { sent } = stubRelaySocket();
    await startSimulatedCall();
    for (const [lang, phrase] of [
      ["es-US", "Por favor, congela mi tarjeta ahora"],
      ["fr-FR", "Bloquez ma carte maintenant, s'il vous plaît"],
    ]) {
      fireEvent.change(screen.getByLabelText("Voice language"), { target: { value: lang } });
      const button = screen.getByRole("button", { name: phrase });
      expect(button).toHaveAttribute("lang", lang);
      fireEvent.click(button);
      expect(sent).toContainEqual({ type: "prompt", voicePrompt: phrase, lang, last: true });
    }
  });

  it("finishes the last reply when the relay ends the session with a transfer", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    receive({ type: "text", token: "Connecting you now.", last: false });
    receive({ type: "end", handoffData: '{"handoff_id":"HO-1"}' });
    expect(screen.getByRole("log")).toHaveTextContent("Connecting you now.");
    expect(screen.getByRole("log")).not.toHaveTextContent(/streaming/i);
  });

  it("closes the relay socket as a normal caller hang-up on End", async () => {
    const { close, receive } = stubRelaySocket();
    await startSimulatedCall();
    receive({ type: "text", token: "Your card is ", last: false });
    expect(screen.getByRole("log")).toHaveTextContent(/streaming/i);
    fireEvent.click(screen.getByRole("button", { name: /^end$/i }));
    expect(close).toHaveBeenCalledWith(1000, "caller hung up");
    expect(screen.getByRole("log")).not.toHaveTextContent(/streaming/i);
    expect(screen.getByRole("log")).toHaveTextContent("Interrupted");
  });

  it("drops reply tokens that were in flight when the caller interrupted", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    quickPrompt(/Send prompt: Check my/);
    receive({ type: "text", token: "Once your identity ", last: false });
    fireEvent.click(interruptButton());
    receive({ type: "text", token: "is verified ", last: false });
    expect(screen.getByRole("log")).toHaveTextContent("Interrupted");
    expect(screen.getByRole("log")).not.toHaveTextContent(/streaming|is verified/i);
    expect(interruptButton()).toHaveAttribute("aria-disabled", "true");

    quickPrompt(/Send prompt: Please freeze/);
    receive({ type: "text", token: "Card frozen.", last: true });
    expect(screen.getByRole("log")).toHaveTextContent("Card frozen.");
  });

  it("shows the greeting of a call started after an interrupted one", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    receive({ type: "text", token: "Hello ", last: false });
    fireEvent.click(interruptButton());
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^restart call$/i }));
    });
    receive({ type: "text", token: "Welcome back.", last: true });
    expect(screen.getByRole("log")).toHaveTextContent("Welcome back.");
  });

  it.each([
    ["with a closing frame", [{ type: "text", token: "", last: true }]],
    ["without a closing frame", []],
  ])("marks a reply as interrupted when a key press cuts it off, %s", async (_, closing) => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    quickPrompt(/Send prompt: Check my/);
    receive({ type: "text", token: "First, enter ", last: false });
    receive({ type: "text", token: "your PIN ", last: false });
    fireEvent.click(screen.getByRole("button", { name: "DTMF 4" }));
    closing.forEach(receive);
    receive({ type: "text", token: "Thank you, Maya.", last: true });
    expect(screen.getByText("Thank you, Maya.")).toBeInTheDocument();
    expect(screen.getByText("First, enter your PIN")).toBeInTheDocument();
    expect(screen.getByRole("log")).toHaveTextContent("Interrupted");
    expect(screen.getByRole("log")).not.toHaveTextContent(/streaming/i);
  });

  it("keeps one reply bubble when a relay event lands in the middle of it", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    quickPrompt(/Send prompt: Check my/);
    receive({ type: "text", token: "You have ", last: false });
    fireEvent.click(screen.getByRole("button", { name: /trigger stt failover/i }));
    receive({ type: "text", token: "two charges.", last: false });
    receive({ type: "text", token: "", last: true });
    const log = within(screen.getByRole("log"));
    expect(log.getAllByText(/You have/).map((reply) => reply.textContent)).toEqual([
      "You have two charges.",
    ]);
    expect(screen.getByRole("log")).not.toHaveTextContent(/streaming/i);
  });

  it("shows the whole reply when the server ignores a key, whatever the console knows about the caller", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    quickPrompt(/Send prompt: Check my/);
    receive({ type: "text", token: "You have ", last: false });
    fireEvent.click(screen.getByRole("button", { name: "DTMF 4" }));
    expect(screen.getByRole("log")).toHaveTextContent("[DTMF •]");
    receive({ type: "text", token: "two charges, ", last: false });
    receive({ type: "text", token: "both declined.", last: false });
    receive({ type: "text", token: "", last: true });
    expect(screen.getByText("You have two charges, both declined.")).toBeInTheDocument();
    expect(screen.getByRole("log")).not.toHaveTextContent(/interrupted|streaming/i);
  });

  it("shows the answer to a PIN entered after an interruption", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    quickPrompt(/Send prompt: Check my/);
    receive({ type: "text", token: "First, enter ", last: false });
    fireEvent.click(interruptButton());
    fireEvent.click(screen.getByRole("button", { name: "DTMF 4" }));
    receive({ type: "text", token: "your PIN ", last: false });
    receive({ type: "text", token: "Thank you, Maya.", last: true });
    expect(screen.getByText("Thank you, Maya.")).toBeInTheDocument();
    expect(screen.getByRole("log")).not.toHaveTextContent("your PIN");
  });

  it("releases the microphone when the relay ends the call", async () => {
    const { recognitions } = stubMicrophone();
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    fireEvent.click(screen.getByRole("button", { name: "Voice Mic" }));
    expect(screen.getByRole("button", { name: "Voice Mic" })).toHaveAttribute("aria-pressed", "true");
    receive({ type: "end", handoffData: "{}" });
    expect(recognitions[0].stop).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Voice Mic" })).toHaveAttribute("aria-pressed", "false");
  });

  it("never shows spoken digits in the live transcript line", async () => {
    const { hear } = stubMicrophone();
    stubRelaySocket();
    await startSimulatedCall();
    fireEvent.click(screen.getByRole("button", { name: "Voice Mic" }));
    hear("my card is 4111 1111 11");
    const line = screen.getByText(/Listening: /);
    expect(line).toHaveTextContent("my card is");
    expect(line).not.toHaveTextContent(/\d/);
  });

  it("titles relay events by what happened, and nests them in a real list", async () => {
    const { receive } = stubRelaySocket();
    await startSimulatedCall();
    fireEvent.click(screen.getByRole("button", { name: /trigger stt failover/i }));
    receive({ type: "language", ttsLanguage: "es-US" });
    const items = () => within(within(screen.getByRole("log")).getByRole("list")).getAllByRole("listitem");
    expect(items().map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Provider Failover/),
      expect.stringMatching(/^Language Change/),
    ]);
    receive({ type: "end", handoffData: "{}" });
    expect(items()[2]).toHaveTextContent(/^Handoff Event/);
  });

  it("reports a simulated call as started once the backend has answered, not before", async () => {
    const { receive } = stubRelaySocket();
    const onCallStarted = vi.fn();
    render(<CallSimulator onCallStarted={onCallStarted} />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^start call$/i }));
    });
    expect(onCallStarted).not.toHaveBeenCalled();
    receive({ type: "text", token: "Hello ", last: false });
    receive({ type: "text", token: "Maya.", last: true });
    expect(onCallStarted).toHaveBeenCalledTimes(1);
    expect(onCallStarted).toHaveBeenCalledWith(expect.stringMatching(/^CA_SIM_/));
  });

  it("keeps the desk on the case being read when a newer one arrives", () => {
    const onClaim = vi.fn();
    const desk = (handoffs: HandoffRecord[]) => (
      <HandoffDesk
        handoffs={handoffs}
        pendingActions={{}}
        supervisorName="Jordan Hayes"
        onSupervisorNameChange={vi.fn()}
        onDial={vi.fn()}
        onClaim={onClaim}
        onResolve={vi.fn()}
      />
    );
    const newer = { ...MOCK_HANDOFF, handoff_id: "HO-NEWER" };
    const { rerender } = render(desk([]));
    rerender(desk([MOCK_HANDOFF]));
    rerender(desk([newer, MOCK_HANDOFF]));
    fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
    expect(onClaim).toHaveBeenCalledWith("HO-TEST1234", "Jordan Hayes");
  });

  it("rings the specialist again once per click, then reports what the server did", async () => {
    let handoff = CLAIMED_HANDOFF;
    const dials: Array<ReturnType<typeof deferred<Response>>> = [];
    stubConsole((url) => {
      if (url === "/api/ops/handoffs") return json({ handoffs: [handoff] });
      if (url !== "/api/ops/handoffs/HO-TEST1234/dial") return undefined;
      dials.push(deferred<Response>());
      return dials[dials.length - 1].promise;
    });
    await openConsole(/handoff queue/i);
    const redial = () => screen.getByRole("button", { name: "Call specialist again" });
    const settle = async (response: Response) => {
      await act(async () => {
        dials[dials.length - 1].resolve(response);
      });
    };

    redial().focus();
    fireEvent.click(redial());
    const pending = screen.getByRole("button", { name: "Calling specialist…" });
    expect(pending).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(pending);
    expect(dials).toHaveLength(1);
    expect(screen.getByText(/HO-TEST1234: Calling the specialist again/)).toBeInTheDocument();

    await settle(json({ detail: "Handoff is no longer claimed." }, 409));
    expect(screen.queryByText(/Calling the specialist again/)).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Handoff is no longer claimed.");
    expect(redial()).toHaveFocus();

    fireEvent.click(redial());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await settle(json(handoff));
    expect(screen.getByRole("alert")).toHaveTextContent(
      /HO-TEST1234.*specialist could not be reached/i,
    );

    fireEvent.click(redial());
    handoff = { ...CLAIMED_HANDOFF, dial_status: "specialist_dialing" };
    await settle(json(handoff));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Call specialist again" })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The specialist phone has been called.");
    expect(screen.getByRole("heading", { name: "Maya Lin" })).toHaveFocus();
  });

  it("reports a specialist call that fails later, and offers to ring again", async () => {
    let handoff: HandoffRecord = { ...CLAIMED_HANDOFF, dial_status: "specialist_dialing" };
    stubConsole((url) =>
      url === "/api/ops/handoffs" ? json({ handoffs: [handoff] }) : undefined,
    );
    const { receive } = stubRelaySocket();
    await openConsole(/handoff queue/i);
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("The specialist phone has been called.");

    handoff = CLAIMED_HANDOFF;
    receive({ type: "handoff_updated", timestamp: "", payload: { ...handoff } });
    await screen.findByRole("button", { name: "Call specialist again" });
    expect(status).toBeInTheDocument();
    expect(status).toHaveTextContent("The specialist could not be reached.");
  });

  it("offers to ring the specialist again only after a failed call", () => {
    for (const dial_status of ["specialist_dialing", "manual_join_required"] as const) {
      const { unmount } = render(
        <HandoffDesk
          handoffs={[{ ...CLAIMED_HANDOFF, dial_status }]}
          pendingActions={{}}
          supervisorName="Jordan Hayes"
          onSupervisorNameChange={vi.fn()}
          onDial={vi.fn()}
          onClaim={vi.fn()}
          onResolve={vi.fn()}
        />,
      );
      expect(screen.queryByRole("button", { name: /specialist again/i })).not.toBeInTheDocument();
      unmount();
    }
  });

  it("moves focus to the case title when the claimed or resolved button goes away", async () => {
    let handoff = MOCK_HANDOFF;
    stubConsole((url) => {
      if (url === "/api/ops/handoffs") return json({ handoffs: [handoff] });
      if (url.endsWith("/claim")) handoff = { ...CLAIMED_HANDOFF, dial_status: "manual_join_required" };
      else if (url.endsWith("/resolve")) handoff = { ...handoff, status: "RESOLVED" };
      else return undefined;
      return json(handoff);
    });
    await openConsole(/handoff queue/i);
    for (const name of [/claim handoff/i, /resolve escalation/i]) {
      const button = screen.getByRole("button", { name });
      button.focus();
      await act(async () => {
        fireEvent.click(button);
      });
      expect(button).not.toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Maya Lin" })).toHaveFocus();
    }
  });

  it.each([
    ["the call title when the button that asked goes away later", "later"],
    ["the main region when that button is gone before the dialog closes", "first"],
  ])("moves focus after a confirmed handoff to %s", async (_, buttonGoes) => {
    let handedOff = false;
    const detail = deferred<Response>();
    const ended = () => json({ ...MOCK_CALL, status: "HANDOFF" });
    stubConsole((url) => {
      if (url.endsWith("/force-handoff")) {
        handedOff = true;
        return json({ call_sid: "CA_UI_1", handoff_triggered: true });
      }
      if (!handedOff || url !== "/api/ops/calls/CA_UI_1") return undefined;
      return buttonGoes === "first" ? ended() : detail.promise;
    });
    await openConsole();
    const force = await screen.findByRole("button", { name: /force handoff/i });
    force.focus();
    fireEvent.click(force);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Confirm Handoff" }));
    });
    await act(async () => {
      detail.resolve(ended());
    });
    expect(force).not.toBeInTheDocument();
    expect(
      buttonGoes === "first"
        ? screen.getByRole("main")
        : screen.getByRole("heading", { name: "Maya Lin" }),
    ).toHaveFocus();
  });

  it("keeps an action error through live events until it is dismissed or another action starts", async () => {
    let handoffReads = 0;
    stubConsole((url) => {
      if (url.endsWith("/claim")) return json({ detail: "Handoff was already claimed." }, 409);
      if (url !== "/api/ops/handoffs") return undefined;
      handoffReads += 1;
      return json({ handoffs: [MOCK_HANDOFF] });
    });
    const { receive } = stubRelaySocket();
    await openConsole(/handoff queue/i);
    const claim = async () => {
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
      });
    };
    await claim();
    const readsAfterClaim = handoffReads;
    receive({ type: "turn_completed", timestamp: "", payload: { call_sid: "CA_UI_1" } });
    await vi.waitFor(() => expect(handoffReads).toBeGreaterThan(readsAfterClaim));
    await act(async () => {});
    expect(screen.getByRole("alert")).toHaveTextContent("Handoff was already claimed.");

    const dismiss = within(screen.getByRole("alert")).getByRole("button", { name: "Dismiss" });
    dismiss.focus();
    fireEvent.click(dismiss);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("main")).toHaveFocus();

    await claim();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /eval lab/i })[0]);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /run full eval suite/i }));
    });
    expect(screen.queryByText("Handoff was already claimed.")).not.toBeInTheDocument();
  });

  it("shows only calls that match the pressed roster filter, whatever order the answers arrive in", async () => {
    const slowLive = deferred<Response>();
    const closedCall = { ...SECOND_CALL, status: "CLOSED" };
    stubConsole((url) => {
      if (url === "/api/ops/calls?status_filter=LIVE") return slowLive.promise;
      if (url === "/api/ops/calls?status_filter=CLOSED") return json({ calls: [closedCall] });
      return undefined;
    });
    const { receive } = stubRelaySocket();
    await openConsole();
    const roster = within(screen.getByRole("complementary", { name: "Call roster" }));
    const expectClosedCallsOnly = () => {
      expect(roster.getByText("David Chen")).toBeInTheDocument();
      expect(roster.queryByText("Maya Lin")).not.toBeInTheDocument();
    };
    receive({ type: "turn_completed", timestamp: "", payload: {} });
    fireEvent.click(roster.getByRole("button", { name: "Live" }));
    await act(async () => {
      fireEvent.click(roster.getByRole("button", { name: "Closed" }));
    });
    await act(async () => {
      slowLive.resolve(json({ calls: [MOCK_CALL] }));
    });
    expectClosedCallsOnly();
    await act(() => new Promise((resolve) => setTimeout(resolve, 300)));
    expectClosedCallsOnly();
  });

  it("keeps each case locked while its own request runs, and names the case in its error", async () => {
    const firstCase = { ...CLAIMED_HANDOFF, handoff_id: "HO-FIRST" };
    const secondCase = { ...MOCK_HANDOFF, handoff_id: "HO-SECOND" };
    const redial = deferred<Response>();
    const posts: string[] = [];
    stubConsole((url) => {
      if (url === "/api/ops/handoffs") return json({ handoffs: [firstCase, secondCase] });
      if (!/\/(dial|claim|resolve)$/.test(url)) return undefined;
      posts.push(url);
      return url.endsWith("/dial") ? redial.promise : stalled();
    });
    await openConsole(/handoff queue/i);
    const open = (id: string) => fireEvent.click(screen.getByRole("button", { name: new RegExp(id) }));
    const pressAll = () => {
      for (const name of [/specialist/i, /claim handoff/i, /resolve escalation/i]) {
        const button = screen.queryByRole("button", { name });
        if (button) fireEvent.click(button);
      }
    };
    fireEvent.click(screen.getByRole("button", { name: "Call specialist again" }));
    open("HO-SECOND");
    fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
    pressAll();
    open("HO-FIRST");
    expect(screen.getByRole("button", { name: "Calling specialist…" })).toHaveAttribute("aria-disabled", "true");
    pressAll();
    expect(posts).toEqual(["/api/ops/handoffs/HO-FIRST/dial", "/api/ops/handoffs/HO-SECOND/claim"]);

    open("HO-SECOND");
    await act(async () => redial.resolve(json({ detail: "Handoff is already resolved." }, 409)));
    expect(screen.getByRole("alert")).toHaveTextContent("Handoff HO-FIRST: Handoff is already resolved.");
    expect(screen.getByRole("button", { name: /claim handoff/i })).toHaveAttribute("aria-disabled", "true");
    open("HO-FIRST");
    expect(screen.getByRole("button", { name: "Call specialist again" })).toHaveAttribute("aria-disabled", "false");
  });

  it("keeps the supervisor name when the operator leaves the desk and comes back", async () => {
    stubConsole((url) => (url === "/api/ops/handoffs" ? json({ handoffs: [MOCK_HANDOFF] }) : undefined));
    await openConsole(/handoff queue/i);
    fireEvent.change(screen.getByLabelText("Supervisor name"), { target: { value: "Sam Okoro" } });
    fireEvent.click(screen.getAllByRole("button", { name: /eval lab/i })[0]);
    fireEvent.click(screen.getAllByRole("button", { name: /handoff queue/i })[0]);
    expect(screen.getByLabelText("Supervisor name")).toHaveValue("Sam Okoro");
  });

  it("offers to ring again when a restart cut off the specialist call", async () => {
    vi.useFakeTimers();
    try {
      const reads = [
        json({ handoffs: [{ ...CLAIMED_HANDOFF, dial_status: "specialist_dialing" }] }),
        json({ detail: "db down" }, 503),
      ];
      stubConsole((url) =>
        url === "/api/ops/handoffs" ? (reads.shift() ?? json({ handoffs: [CLAIMED_HANDOFF] })) : undefined,
      );
      await openConsole(/handoff queue/i);
      expect(screen.getByRole("status")).toHaveTextContent("The specialist phone has been called.");
      await act(() => vi.advanceTimersByTimeAsync(63_000));
      expect(screen.getByRole("button", { name: "Call specialist again" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps reporting an outage when an older refresh answers after the one that failed", async () => {
    const older = deferred<Response>();
    const reads = [json({ handoffs: [] }), older.promise];
    stubConsole((url) =>
      url === "/api/ops/handoffs" ? (reads.shift() ?? json({ detail: "db down" }, 503)) : undefined,
    );
    await openConsole();
    const refresh = screen.getByRole("button", { name: "Refresh call roster" });
    for (let i = 0; i < 2; i += 1) {
      await act(async () => {
        fireEvent.click(refresh);
      });
    }
    expect(screen.getByRole("alert")).toHaveTextContent("Backend unreachable");
    await act(async () => older.resolve(json({ handoffs: [] })));
    expect(screen.getByRole("alert")).toHaveTextContent("Backend unreachable");
  });

  it("keeps showing a drained node when an older status read answers late", async () => {
    const older = deferred<Response>();
    const status = (draining: boolean) => json({ draining, ttft_budget_ms: 500, ttft_warn_ms: 700 });
    const reads = [status(false), older.promise];
    stubConsole((url) => {
      if (url === "/api/ops/admin/drain") return json({ draining: true, active_calls: 0 });
      return url === "/api/ops/system/status" ? (reads.shift() ?? stalled()) : undefined;
    });
    await openConsole();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Refresh call roster" }));
    });
    fireEvent.click(screen.getByRole("button", { name: /drain node/i }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Confirm Drain" }));
    });
    expect(screen.getByRole("button", { name: /draining/i })).toBeInTheDocument();
    await act(async () => older.resolve(status(false)));
    expect(screen.getByRole("button", { name: /draining/i })).toBeInTheDocument();
  });

  it("keeps the catalog on screen when an earlier attempt to load it fails late", async () => {
    const slow = deferred<Response>();
    const reads = [json({ detail: "db down" }, 503), slow.promise];
    stubConsole((url) => (url === "/api/ops/evals/scenarios" ? reads.shift() : undefined));
    await openConsole(/eval lab/i);
    const retry = within(screen.getByRole("alert")).getByRole("button", { name: /retry/i });
    fireEvent.click(retry);
    await act(async () => {
      fireEvent.click(retry);
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await act(async () => slow.resolve(json({ detail: "db down" }, 503)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("does not let a request from an expired session affect the operator who signs in next", async () => {
    vi.useFakeTimers();
    try {
      const claim = deferred<Response>();
      let handoffReads = 0;
      stubConsole((url) => {
        if (url === "/api/ops-auth") return json({ authenticated: true, auth_required: true });
        if (url.endsWith("/claim")) return claim.promise;
        if (url.endsWith("/resolve")) return json({ detail: "expired" }, 401);
        if (url !== "/api/ops/handoffs") return undefined;
        handoffReads += 1;
        return json({
          handoffs: [
            MOCK_HANDOFF,
            { ...MOCK_HANDOFF, handoff_id: "HO-OTHER" },
            { ...CLAIMED_HANDOFF, handoff_id: "HO-DIAL", dial_status: "specialist_dialing" },
          ],
        });
      });
      await openConsole(/handoff queue/i);
      fireEvent.change(screen.getByLabelText("Supervisor name"), { target: { value: "Sam Okoro" } });
      fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
      fireEvent.click(screen.getByRole("button", { name: /HO-OTHER/ }));
      const readsBefore = handoffReads;
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /resolve escalation/i }));
      });
      await act(() => vi.advanceTimersByTimeAsync(40_000));
      expect(handoffReads).toBe(readsBefore);

      fireEvent.change(screen.getByLabelText(/operator/i), { target: { value: "next-operator-key" } });
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
      });
      await act(async () => claim.resolve(json({ detail: "expired" }, 401)));
      expect(screen.queryByRole("button", { name: /sign in/i })).not.toBeInTheDocument();
      expect(screen.getByLabelText("Supervisor name")).toHaveValue("Jordan Hayes");
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not show the last operator's call or queue while the next operator's copy loads", async () => {
    let answer: () => Response | Promise<Response> = () => json(MOCK_CALL);
    let queue: () => Response | Promise<Response> = () => json({ handoffs: [MOCK_HANDOFF] });
    stubConsole((url) => {
      if (url === "/api/ops-auth") return json({ authenticated: true, auth_required: true });
      if (url === "/api/ops/handoffs") return queue();
      return url === "/api/ops/calls/CA_UI_1" ? answer() : undefined;
    });
    const { receive } = stubRelaySocket();
    await openConsole();
    expect(await screen.findByText("Card frozen.")).toBeInTheDocument();
    answer = () => json({ detail: "expired" }, 401);
    receive({ type: "turn_completed", timestamp: "", payload: { call_sid: "CA_UI_1" } });
    fireEvent.change(await screen.findByLabelText("Operator token"), {
      target: { value: "next-operator-key" },
    });
    answer = stalled;
    queue = stalled;
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    });
    expect(screen.queryByRole("button", { name: "Sign in" })).not.toBeInTheDocument();
    expect(screen.queryByText("Card frozen.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /force handoff/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: /handoff queue/i })[0]);
    expect(screen.queryByRole("button", { name: /claim handoff/i })).not.toBeInTheDocument();
    expect(screen.queryByText("Queue is clear")).not.toBeInTheDocument();
    expect(screen.getByText("The queue has not loaded yet")).toBeInTheDocument();
  });

  it("keeps a reported dial failure when the answer to the redial arrives after it", async () => {
    const redial = deferred<Response>();
    const failed = { ...CLAIMED_HANDOFF, updated_at: "2026-12-24T22:05:00Z" };
    const reads = [json({ handoffs: [CLAIMED_HANDOFF] }), json({ handoffs: [failed] })];
    stubConsole((url) => {
      if (url.endsWith("/dial")) return redial.promise;
      return url === "/api/ops/handoffs" ? (reads.shift() ?? stalled()) : undefined;
    });
    const { receive } = stubRelaySocket();
    await openConsole(/handoff queue/i);
    const redialButton = () => screen.getByRole("button", { name: /specialist/i });
    fireEvent.click(redialButton());
    receive({ type: "handoff_updated", timestamp: "", payload: {} });
    await vi.waitFor(() => expect(reads).toHaveLength(0));
    await act(async () => {
      redial.resolve(
        json({
          ...CLAIMED_HANDOFF,
          dial_status: "specialist_dialing",
          updated_at: "2026-12-24T22:04:59Z",
        }),
      );
    });
    expect(redialButton()).toBeEnabled();
  });

  it("keeps a claim on screen when a queue read that started before it answers late", async () => {
    const early = deferred<Response>();
    const reads: Array<Response | Promise<Response>> = [
      json({ handoffs: [MOCK_HANDOFF] }),
      early.promise,
    ];
    stubConsole((url) => {
      if (url.endsWith("/claim")) return json({ ...CLAIMED_HANDOFF, dial_status: "specialist_dialing" });
      return url === "/api/ops/handoffs" ? (reads.shift() ?? stalled()) : undefined;
    });
    const { receive } = stubRelaySocket();
    await openConsole(/handoff queue/i);
    receive({ type: "turn_completed", timestamp: "", payload: {} });
    await vi.waitFor(() => expect(reads).toHaveLength(0));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /claim handoff/i }));
    });
    await act(async () => {
      early.resolve(json({ handoffs: [MOCK_HANDOFF] }));
    });
    expect(screen.getByText("Claimed by Jordan Hayes")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /claim handoff/i })).not.toBeInTheDocument();
  });

  it("says that sign-out failed, and only announces a sign-out that happened", async () => {
    let failing = true;
    vi.stubGlobal("WebSocket", class {
      close() {}
    });
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) !== "/api/ops-auth") return json({ calls: [], handoffs: [], runs: [], scenarios: [] });
      if (init?.method === "DELETE" && failing) throw new TypeError("Failed to fetch");
      return json({ authenticated: init?.method !== "DELETE", auth_required: true });
    });
    await openConsole();
    const signOut = async () => {
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
      });
    };
    await signOut();
    expect(screen.getByRole("alert")).toHaveTextContent(/sign-out failed/i);
    expect(screen.queryByText(/signed out/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Operator Sign-In" })).not.toBeInTheDocument();

    failing = false;
    await signOut();
    expect(screen.getByRole("heading", { name: "Operator Sign-In" })).toBeInTheDocument();
    expect(screen.getByText("Signed out of operator session.")).toBeInTheDocument();
  });

  it("describes a confirmation by its consequence as well as its request", () => {
    render(
      <ConfirmDialog
        open
        title="Drain this voice node?"
        description="This node starts reporting not-ready at once."
        consequence="New callers go to a specialist conference."
        confirmLabel="Confirm"
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByRole("alertdialog")).toHaveAccessibleDescription(
      "This node starts reporting not-ready at once. New callers go to a specialist conference.",
    );
  });
});
