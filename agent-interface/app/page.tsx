"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

interface Action {
  tool: string;
  args: Record<string, unknown>;
  reason: string;
  warnings: string[];
}

interface Plan {
  id: string;
  summary: string;
  actions: Action[];
}

interface Attempt {
  plan: Plan;
  results: { ok: boolean; message: string }[];
  verification: string;
  goal_achieved: boolean;
}

interface Session {
  session_id: string;
  status:
    | "running"
    | "awaiting_issue_selection"
    | "awaiting_decision"
    | "awaiting_retry"
    | "no_action"
    | "done"
    | "cancelled"
    | "error";
  error: string | null;
  steps: { at: number; text: string }[];
  diagnostic_report: string;
  issues: string[];
  plan: Plan | null;
  attempts: Attempt[];
  goal_achieved: boolean;
  max_attempts: number;
}

interface Message {
  role: "user" | "ai";
  text: string;
  plan?: Plan;
  goalBadge?: "achieved" | "not-achieved";
}

interface UsageRole {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost: number | null;
}

interface UsageData {
  roles: Record<string, UsageRole>;
  total_cost: number | null;
}

type Phase = "idle" | "busy" | "awaiting_decision" | "awaiting_retry" | "awaiting_issue_selection" | "no_action";

const SESSION_KEY = "kubecheck-session";

async function api<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = typeof data?.detail === "string" ? data.detail : `Request failed (HTTP ${res.status}).`;
    throw Object.assign(new Error(detail), { status: res.status });
  }
  return data as T;
}

function PlanView({ plan }: { plan: Plan }) {
  return (
    <ol className="plan-actions">
      {plan.actions.map((action, i) => (
        <li key={i}>
          <div className="plan-tool">{action.tool}</div>
          <div>{action.reason}</div>
          <dl className="plan-args">
            {Object.entries(action.args).map(([key, value]) => (
              <React.Fragment key={key}>
                <dt>{key}</dt>
                <dd>
                  <pre>{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>
                </dd>
              </React.Fragment>
            ))}
          </dl>
          {action.warnings.map((warning) => (
            <div key={warning} className="plan-warning">
              {warning}
            </div>
          ))}
        </li>
      ))}
    </ol>
  );
}

export default function Home() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [guidanceInput, setGuidanceInput] = useState("");
  const [issues, setIssues] = useState<string[]>([]);
  const [selectedIssues, setSelectedIssues] = useState<Set<number>>(new Set());
  const [steps, setSteps] = useState<Session["steps"]>([]);
  const [elapsed, setElapsed] = useState(0);
  const [theme, setTheme] = useState<"light" | "dark">("dark");

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const pollRef = useRef(0);
  // How much of the session is already in the chat, so polling never repeats a message.
  const shownRef = useRef({ report: false, planId: "", attempts: 0 });

  useEffect(() => {
    if (phase !== "busy") {
      setElapsed(0);
      return;
    }
    const started = Date.now();
    const id = setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(id);
  }, [phase]);

  const fetchUsage = useCallback(async () => {
    try {
      setUsage(await api<UsageData>("usage"));
    } catch (err) {
      console.error("Failed to fetch usage:", err);
    }
  }, []);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, phase, steps.length]);

  useEffect(() => {
    const saved = localStorage.getItem("kubecheck-theme");
    if (saved === "light" || saved === "dark") {
      setTheme(saved);
    } else {
      setTheme(window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
    }
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("kubecheck-theme", theme);
  }, [theme]);

  useEffect(() => {
    const timeout = setTimeout(() => fetchUsage(), 0);
    return () => clearTimeout(timeout);
  }, [fetchUsage]);

  const addMessage = (msg: Message) => setMessages((prev) => [...prev, msg]);

  const showSession = (session: Session) => {
    const shown = shownRef.current;
    if (session.diagnostic_report && !shown.report) {
      shown.report = true;
      addMessage({ role: "ai", text: session.diagnostic_report });
    }
    for (const [i, attempt] of session.attempts.slice(shown.attempts).entries()) {
      const results = attempt.results.map((r) => `- ${r.ok ? "Done" : "**Failed**"}: ${r.message}`).join("\n");
      addMessage({
        role: "ai",
        text: `### Attempt ${shown.attempts + i + 1} of ${session.max_attempts}\n\n${attempt.verification}\n\n${results}`,
        goalBadge: attempt.goal_achieved ? "achieved" : "not-achieved",
      });
    }
    shown.attempts = session.attempts.length;

    const planOpen = session.status === "awaiting_decision" || session.status === "no_action";
    if (planOpen && session.plan && session.plan.id !== shown.planId) {
      shown.planId = session.plan.id;
      const heading = session.status === "no_action" ? "Needs a human" : "Proposed fix";
      addMessage({ role: "ai", text: `### ${heading}\n\n${session.plan.summary}`, plan: session.plan });
    }
    if (session.status === "error") addMessage({ role: "ai", text: session.error ?? "Something went wrong." });

    if (session.status === "awaiting_issue_selection") {
      setIssues(session.issues);
      setSelectedIssues(new Set(session.issues.map((_, i) => i)));
    }
    if (planOpen || session.status === "awaiting_retry" || session.status === "awaiting_issue_selection") {
      setPhase(session.status as Phase);
    } else {
      localStorage.removeItem(SESSION_KEY);
      setSessionId(null);
      setPhase("idle");
    }
    fetchUsage();
  };

  const follow = async (id: string) => {
    const poll = ++pollRef.current;
    setPhase("busy");
    setSteps([]);
    let failures = 0;
    while (poll === pollRef.current) {
      try {
        const session = await api<Session>(`sessions/${id}`);
        failures = 0;
        if (poll !== pollRef.current) return;
        if (session.status !== "running") return showSession(session);
        setSteps(session.steps);
      } catch (err) {
        if (++failures >= 20 || (err as { status?: number }).status === 404) {
          addMessage({ role: "ai", text: `Lost contact with the agent: ${(err as Error).message}` });
          setPhase("idle");
          return;
        }
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
  };

  // Send an action for the current session, then follow it until it pauses again.
  const act = async (path: string, body: Record<string, unknown>) => {
    if (!sessionId) return;
    const before = phase;
    setPhase("busy");
    setSteps([]);
    try {
      await api(path, { session_id: sessionId, ...body });
    } catch (err) {
      addMessage({ role: "ai", text: (err as Error).message });
      setPhase(before);
      return;
    }
    follow(sessionId);
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const query = input.trim();
    if (!query || phase === "busy") return;
    setInput("");
    addMessage({ role: "user", text: query });
    setSessionId(null);
    setPhase("busy");
    setSteps([]);
    shownRef.current = { report: false, planId: "", attempts: 0 };
    try {
      const { session_id } = await api<{ session_id: string }>("query", { query });
      setSessionId(session_id);
      localStorage.setItem(SESSION_KEY, session_id);
      follow(session_id);
    } catch (err) {
      addMessage({ role: "ai", text: (err as Error).message });
      setPhase("idle");
    }
  };

  const handleDecision = (approved: boolean, plan: Plan) => {
    addMessage({ role: "user", text: approved ? "Apply this fix" : "Discard this fix" });
    act("decision", { approved, plan_id: plan.id });
  };

  const handleRetry = (retry: boolean) => act("retry", { retry });

  const handleGuidance = (e: React.FormEvent) => {
    e.preventDefault();
    const instruction = guidanceInput.trim();
    if (!instruction) return;
    setGuidanceInput("");
    addMessage({ role: "user", text: instruction });
    act("guidance", { instruction });
  };

  const handleIssueSelection = () => act("select-issues", { selected_indices: Array.from(selectedIssues) });

  const handleCancel = () => {
    if (sessionId) api("cancel", { session_id: sessionId }).catch(() => undefined);
  };

  // After a page reload, pick up the session that was open.
  useEffect(() => {
    const id = localStorage.getItem(SESSION_KEY);
    if (!id) return;
    const poll = pollRef;
    const timeout = setTimeout(() => {
      setSessionId(id);
      follow(id);
    }, 0);
    return () => {
      clearTimeout(timeout);
      poll.current++;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const toggleIssue = (idx: number) => {
    setSelectedIssues((prev) => {
      const next = new Set(prev);
      if (next.has(idx)) next.delete(idx);
      else next.add(idx);
      return next;
    });
  };

  const hasStarted = messages.length > 0 || phase === "busy";

  const composer = (
    <div className="composer">
      <form onSubmit={handleSend} className="chat-input-form">
        <textarea
          value={input}
          onChange={(e) => {
            setInput(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = `${Math.min(e.target.scrollHeight, 180)}px`;
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              handleSend(e);
            }
          }}
          rows={1}
          placeholder={
            phase === "busy"
              ? "Working… cancel above to type a new request"
              : hasStarted
                ? "Ask something else, or describe another problem…"
                : "Describe the problem, or ask about the cluster…"
          }
          className="chat-input"
          disabled={phase === "busy"}
        />
        <button type="submit" disabled={phase === "busy" || !input.trim()} className="chat-send-btn">
          Send
        </button>
      </form>
    </div>
  );

  return (
    <div className="app-container">
      <aside className="sidebar">
        <div className="brand">
          <h1 className="brand-name">KubeCheck</h1>
        </div>

        <div className="usage-block">
          <div className="side-heading">Since backend start</div>
          {usage ? (
            <>
              {Object.entries(usage.roles).map(([role, r]) => (
                <div key={role} className="usage-line">
                  <span>{role}</span>
                  <span>{(r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens).toLocaleString()} tok</span>
                </div>
              ))}
              <div className="usage-line usage-total">
                <span>cost</span>
                <span>{usage.total_cost !== null ? `$${usage.total_cost.toFixed(4)}` : "n/a"}</span>
              </div>
            </>
          ) : (
            <div className="usage-line">
              <span>loading</span>
            </div>
          )}
        </div>

        <button
          className="theme-toggle"
          onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
          aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
        >
          {theme === "dark" ? "Light theme" : "Dark theme"}
        </button>
      </aside>

      <main className="main-chat">
        {!hasStarted && (
          <div className="hero">
            <h2 className="hero-greeting">How can I help?</h2>
            {composer}
          </div>
        )}

        {hasStarted && (
        <div className="chat-messages">
          {
            messages.map((msg, idx) => (
              <div key={idx} className={`message-row ${msg.role} animate-message`}>
                <div className="message-bubble">
                  <div className="message-sender">{msg.role === "user" ? "You" : "KubeCheck"}</div>

                  {msg.goalBadge && (
                    <div className={`goal-badge ${msg.goalBadge}`}>
                      {msg.goalBadge === "achieved" ? "Goal Achieved" : "Goal Not Confirmed"}
                    </div>
                  )}

                  <div className="markdown-body">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.text}</ReactMarkdown>
                  </div>

                  {msg.plan && msg.plan.actions.length > 0 && <PlanView plan={msg.plan} />}

                  {phase === "awaiting_decision" && msg.plan && idx === messages.length - 1 && (
                    <div className="decision-panel">
                      <div className="decision-prompt">Nothing has changed on the cluster yet. Approving runs exactly the steps above.</div>
                      <div className="decision-actions">
                        <button className="decision-btn approve" onClick={() => handleDecision(true, msg.plan!)}>
                          Apply this fix
                        </button>
                        <button className="decision-btn reject" onClick={() => handleDecision(false, msg.plan!)}>
                          Discard
                        </button>
                      </div>
                      <form onSubmit={handleGuidance} className="guidance-form">
                        <input
                          type="text"
                          value={guidanceInput}
                          onChange={(ev) => setGuidanceInput(ev.target.value)}
                          placeholder="or tell it to do something different…"
                          className="guidance-input"
                        />
                        <button type="submit" disabled={!guidanceInput.trim()} className="guidance-send-btn">
                          Send
                        </button>
                      </form>
                    </div>
                  )}

                  {phase === "no_action" && idx === messages.length - 1 && (
                    <div className="decision-panel">
                      <div className="decision-prompt">The agent has no permitted action for this.</div>
                      <form onSubmit={handleGuidance} className="guidance-form">
                        <input
                          type="text"
                          value={guidanceInput}
                          onChange={(ev) => setGuidanceInput(ev.target.value)}
                          placeholder="or tell it to do something different…"
                          className="guidance-input"
                        />
                        <button type="submit" disabled={!guidanceInput.trim()} className="guidance-send-btn">
                          Send
                        </button>
                      </form>
                    </div>
                  )}

                  {phase === "awaiting_retry" && idx === messages.length - 1 && (
                    <div className="decision-panel">
                      <div className="decision-prompt">That did not resolve it.</div>
                      <div className="decision-actions">
                        <button className="decision-btn approve" onClick={() => handleRetry(true)}>
                          Try a different fix
                        </button>
                        <button className="decision-btn reject" onClick={() => handleRetry(false)}>
                          Stop here
                        </button>
                      </div>
                      <form onSubmit={handleGuidance} className="guidance-form">
                        <input
                          type="text"
                          value={guidanceInput}
                          onChange={(ev) => setGuidanceInput(ev.target.value)}
                          placeholder="or tell it what to try instead…"
                          className="guidance-input"
                        />
                        <button type="submit" disabled={!guidanceInput.trim()} className="guidance-send-btn">
                          Send
                        </button>
                      </form>
                    </div>
                  )}

                  {phase === "awaiting_issue_selection" && idx === messages.length - 1 && (
                    <div className="issue-select-panel">
                      <div className="decision-prompt">Which should it fix?</div>
                      {issues.map((issue, i) => (
                        <label key={i} className="issue-checkbox-row">
                          <input
                            type="checkbox"
                            checked={selectedIssues.has(i)}
                            onChange={() => toggleIssue(i)}
                          />
                          <span>{issue}</span>
                        </label>
                      ))}
                      <div className="decision-actions">
                        <button
                          className="decision-btn approve"
                          disabled={selectedIssues.size === 0}
                          onClick={handleIssueSelection}
                        >
                          {selectedIssues.size === issues.length
                            ? `Fix all ${issues.length}`
                            : `Fix ${selectedIssues.size} of ${issues.length}`}
                        </button>
                        <button
                          className="decision-btn neutral"
                          onClick={() => setSelectedIssues(new Set(issues.map((_, i) => i)))}
                        >
                          Select all
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              </div>
            ))
          }

          {phase === "busy" && (
            <div className="message-row ai animate-message">
              <div className="message-bubble">
                <div className="message-sender">KubeCheck</div>
                <div className="busy-line">
                  <div className="status-dot running" />
                  <span>{steps.at(-1)?.text ?? "Starting…"}</span>
                </div>
                {steps.length > 1 && (
                  <ul className="step-list">
                    {steps.slice(-9, -1).map((step, i) => (
                      <li key={`${step.at}-${i}`}>{step.text}</li>
                    ))}
                  </ul>
                )}
                <div className="busy-meta">
                  <span>
                    {elapsed}s elapsed
                  </span>
                  <button className="cancel-btn" onClick={handleCancel}>
                    Cancel
                  </button>
                </div>
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>
        )}

        {hasStarted && <div className="chat-input-container">{composer}</div>}
      </main>
    </div>
  );
}
