import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";
import {
  composeMission,
  confirmMissionComposition,
  listMissions,
} from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import PageErrorAlert from "../components/PageErrorAlert";
import PageHeader from "../components/ui/PageHeader";
import type {
  MissionComposeConfirmResponse,
  MissionComposeResponse,
  MissionListItem,
} from "../types";
import { newIdempotencyKey } from "../utils/errors";
import { PREPARE_ACTION_OPTIONS, PERFORM_ACTION_OPTIONS, NEVER_DO_OPTIONS, toggleActionList } from "../config/operatingCharter";

import { MISSION_PERMISSION_GROUPS, togglePermissionGroup } from "../config/missionPermissionGroups";

const PERMISSION_OPTIONS = [
  ...new Map([...PREPARE_ACTION_OPTIONS, ...PERFORM_ACTION_OPTIONS, ...NEVER_DO_OPTIONS]
    .map((item) => [item.action, item] as const)).values(),
];

const PLACEHOLDER =
  "Search Ajenda's approved business profile and governed internal memory, then prepare an evidence-backed company brief and a draft introduction explaining who Ajenda is, what it provides, who it serves, and why it is different. Do not browse the web, contact anyone, send email, modify CRM records, or perform any external action.";

export default function MissionsPage() {
  const { session } = useAuth();
  const navigate = useNavigate();
  const [instruction, setInstruction] = useState("");
  // null = inherit existing governance; [] = explicitly authorize no actions.
  const [selectedActions, setSelectedActions] = useState<string[] | null>(null);
  const [showPermissions, setShowPermissions] = useState(false);
  function replacePermissionSelection(next: string[] | null) {
    setSelectedActions(next);
    setProposal(null);
    setConfirmed(null);
    setConfirmIdempotencyKey(null);
  }
  const [interpretationThreadId, setInterpretationThreadId] = useState<string | null>(null);
  const [proposal, setProposal] = useState<MissionComposeResponse | null>(null);
  const [confirmed, setConfirmed] = useState<MissionComposeConfirmResponse | null>(null);
  const [missions, setMissions] = useState<MissionListItem[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [listError, setListError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [listLoading, setListLoading] = useState(false);
  // Stable per-proposal key so confirm retries do not create duplicate missions.
  const [confirmIdempotencyKey, setConfirmIdempotencyKey] = useState<string | null>(null);

  const refreshMissions = useCallback(async () => {
    if (!session) {
      setMissions([]);
      return;
    }
    setListLoading(true);
    setListError(null);
    try {
      const response = await listMissions(session, { limit: 50 });
      setMissions(response.missions);
    } catch (err) {
      setListError(err);
    } finally {
      setListLoading(false);
    }
  }, [session]);

  useEffect(() => {
    void refreshMissions();
  }, [refreshMissions]);

  async function handleCompose(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session) {
      return;
    }
    // Validate non-empty with trim; send original textarea value unchanged.
    if (!instruction.trim()) {
      return;
    }

    setLoading(true);
    setError(null);
    setProposal(null);
    setConfirmed(null);
    setConfirmIdempotencyKey(null);
    try {
      const result = await composeMission(session, {
        instruction,
        interpretation_thread_id: interpretationThreadId ?? undefined,
        allowed_actions: selectedActions ?? undefined,
      });
      setProposal(result);
      // One UUID v4 per proposal; reused on confirm retries (middleware requires UUID).
      setConfirmIdempotencyKey(newIdempotencyKey());
      if (result.interpretation_thread_id) {
        setInterpretationThreadId(result.interpretation_thread_id);
      }
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }

  async function handleConfirm() {
    if (!session || !proposal || loading || confirming || !proposal.ready_to_start) {
      return;
    }
    setConfirming(true);
    setError(null);
    const idempotencyKey = confirmIdempotencyKey ?? newIdempotencyKey();
    if (!confirmIdempotencyKey) {
      setConfirmIdempotencyKey(idempotencyKey);
    }
    try {
      // Proposal-ID confirmation — backend revalidates server-side.
      // Reuse the same idempotency key across retries for this proposal.
      const result = await confirmMissionComposition(session, proposal.proposal_id, {
        idempotency_key: idempotencyKey,
      });
      setConfirmed(result);
      setProposal(null);
      setInstruction("");
      setSelectedActions(null);
      setShowPermissions(false);
      setInterpretationThreadId(null);
      setConfirmIdempotencyKey(null);
      await refreshMissions();
      // Composition creates plan + graph; open execution and auto-run remaining ladder.
      navigate(`/missions/${result.mission_id}?execute=1`);
    } catch (err) {
      setError(err);
    } finally {
      setConfirming(false);
    }
  }

  const sourceIntent = proposal?.composition?.intent as {
    objective_scope_status?: "complete" | "partial" | null;
    objective_scopes?: Array<{
      scope_id: string; source_text: string; intent: {requested_quantity?: number | null; requested_outcomes?: string[]};
    }>;
  } | undefined;
  const localScopePreviews = proposal?.composition?.scoped_previews as Array<{
    scope_id: string; local_plan_ready: boolean; named_job_keys?: string[];
  }> | undefined;
  const scopedResultPending = Boolean(sourceIntent?.objective_scope_status);
  const scopeBindingBlocked = Boolean(
    !proposal?.ready_to_start &&
    sourceIntent?.objective_scope_status === "complete" &&
    localScopePreviews?.length &&
    localScopePreviews.every(item => item.local_plan_ready) &&
    proposal?.clarifications.some(item => item.field === "planner.scoped_result_binding"),
  );

  return (
    <main>
      <PageHeader
        eyebrow="Missions"
        title="Plan a mission"
        lead="Describe what you want Ajenda to accomplish. Be clear about the outcome, who or what it involves, and what the finished work should contain."
      />

      <section className={`cc-mission-workspace${proposal ? " has-brief" : ""}`}>
        <div className="cc-mission-conversation">
          <div className="cc-conversation-intro">
            <span className="cc-ai-mark">A</span>
            <div>
              <strong>What should we accomplish?</strong>
              <p>
                Tell me naturally. I&apos;ll turn the request into a governed plan. If material information is missing,
                I&apos;ll tell you what to include when you restate the complete mission.
              </p>
            </div>
          </div>
        <form className="form-grid mission-create-form" onSubmit={(event) => void handleCompose(event)}>
          <label>
            <span className="sr-only">Mission request</span>
            <textarea
              className="mission-textarea"
              value={instruction}
              onChange={(event) => {
                setInstruction(event.target.value);
                setProposal(null);
                setConfirmed(null);
              }}
              placeholder={PLACEHOLDER}
              rows={4}
              disabled={loading || confirming}
              required
            />
          </label>

          <fieldset disabled={loading || confirming}>
            <legend>Mission permissions</legend>
            <label>
              <input type="checkbox" checked={selectedActions !== null}
                onChange={(event) => {
                  replacePermissionSelection(event.target.checked ? [] : null);
                  setShowPermissions(false);
                }} />
              Limit actions for this mission
            </label>
            <p className="field-hint">Choose which actions Ajenda may consider. The existing operating charter,
              credentials, and approval requirements still apply. Selecting an action never grants execution authority.</p>
            {selectedActions !== null ? (
              <>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(210px, 100%), 1fr))", gap: "0.75rem" }}>
                  {MISSION_PERMISSION_GROUPS.map((group) => {
                    const count = group.actions.filter(action => selectedActions.includes(action)).length;
                    const checked = count === group.actions.length;
                    const mixed = count > 0 && !checked;
                    return (
                      <label key={group.label} style={{
                        display: "flex", alignItems: "flex-start", gap: "0.6rem",
                        border: "1px solid #374151", borderRadius: "0.5rem", padding: "0.75rem",
                        cursor: "pointer",
                      }}>
                        <input type="checkbox" checked={checked} style={{ width: "auto", flexShrink: 0, marginTop: "0.15rem" }}
                          ref={(input) => { if (input) input.indeterminate = mixed; }}
                          onChange={(event) => replacePermissionSelection(
                            togglePermissionGroup(selectedActions, group.actions, event.target.checked))} />
                        <span><strong>{group.label}</strong>
                          <span className="field-hint" style={{ display: "block" }}>{group.description}</span>
                          <small>{count} of {group.actions.length} selected</small>
                        </span>
                      </label>
                    );
                  })}
                </div>
                <button type="button" className="ghost-button"
                  onClick={() => setShowPermissions((current) => !current)}>
                  {showPermissions ? "Hide advanced actions" : "Advanced actions"} ({selectedActions.length} selected)
                </button>
                {selectedActions.length === 0 ? <p className="field-hint">No actions selected. Ajenda can interpret the mission, but cannot run actions.</p> : null}
                {showPermissions ? (
                  <div className="mission-permission-options">
                    {PERMISSION_OPTIONS.map((item) => (
                      <label key={item.action}>
                        <input type="checkbox" checked={selectedActions.includes(item.action)}
                          onChange={(event) => replacePermissionSelection(toggleActionList(selectedActions, item.action, event.target.checked))} />
                        {item.label}
                      </label>
                    ))}
                  </div>
                ) : null}
              </>
            ) : <p className="field-hint">Using existing governance settings.</p>}
          </fieldset>

          <div className="cc-composer-actions">
            <span>Enter the details Ajenda needs to define success.</span>
            <button type="submit" className="primary-button" disabled={!session || loading || !instruction.trim()}>
              {loading ? "Planning…" : "Plan mission"}
            </button>
          </div>
        </form>
        <PageErrorAlert error={error} />
        </div>

      {proposal ? (
        <aside className="cc-mission-brief">
          <p className="cc-section-kicker">Mission brief</p>
          <h2>{proposal.ready_to_start ? "Ready to review" : "Needs attention"}</h2>
          <p className="mission-card-objective">{proposal.mission_brief.objective}</p>

          {proposal.mission_brief.success_criteria.length > 0 ? (
            <div className="mission-card-meta">
              <strong>Success looks like</strong>
              <ul>
                {proposal.mission_brief.success_criteria.map((item) => (
                  <li key={item.description}>{item.description}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {proposal.mission_brief.constraints.length > 0 ? (
            <p className="mission-card-meta">
              <strong>Limits:</strong> {proposal.mission_brief.constraints.join("; ")}
            </p>
          ) : null}

          {scopedResultPending && (
            <div className="mission-card-meta">
              <strong>{sourceIntent?.objective_scope_status === "complete" ? "Independent objectives reconstructed" : "Partially reconstructed objectives"}</strong>
              <ul>
                {sourceIntent?.objective_scopes?.map((scope) => {
                  const local = localScopePreviews?.find((item) => item.scope_id === scope.scope_id);
                  return <li key={scope.scope_id}>
                    <strong>{scope.source_text}</strong>
                    {typeof scope.intent.requested_quantity === "number" ? <span> · Quantity: {scope.intent.requested_quantity}</span> : null}
                    <p>{local?.named_job_keys?.join(", ")}</p>
                    <span>{local?.local_plan_ready ? "Local plan prepared" : "Local capability or input needs attention"}</span>
                  </li>;
                })}
              </ul>
              <p className="field-hint">{proposal.ready_to_start ? "Each objective has its own executable plan. Governance authorizes the work; result fulfillment is assessed separately." : "The combined plan is not executable until each objective is bound to its own result and acceptance evidence."}</p>
            </div>
          )}

          <div className="mission-card-meta">
            <strong>{proposal.planned_steps.length === 0 ? "No executable plan yet" : scopedResultPending ? "Executable combined plan" : "Work Ajenda will run"}</strong>
            {proposal.planned_steps.length > 0 ? (
              <>
                <ol>
                  {proposal.planned_steps.map((step) => (
                    <li key={step.step_key}>{step.title}</li>
                  ))}
                </ol>
                <p className="field-hint">
                  Ajenda selected these steps from its full skill catalog for this outcome. You do not configure skills
                  here.
                </p>
              </>
            ) : null}
          </div>

          {proposal.missing_connections.length > 0 ? (
            <div className="callout">
              <strong>Connections that would improve this mission</strong>
              <ul>
                {proposal.missing_connections.map((item) => (
                  <li key={`${String(item.provider)}-${String(item.action)}`}>
                    {String(item.provider ?? "connection")}: {String(item.message ?? "not connected")}
                  </li>
                ))}
              </ul>
              <p className="muted">
                Missing connections are reported — Ajenda will not fake success.{" "}
                <Link to="/credentials">Manage connections</Link>
              </p>
            </div>
          ) : null}

          {proposal.clarifications.some((item) => item.field.startsWith("algorithm.charter")) ? (
            <div className="cc-clarification">
              <strong>Blocked by governance</strong>
              <ul>{proposal.clarifications.filter((item) => item.field.startsWith("algorithm.charter"))
                .map((item) => <li key={item.field + item.question}>{item.question}</li>)}</ul>
              <p>Review the mission's action selections and current operating charter. Changing the objective is not required to resolve a permission denial.</p>
            </div>
          ) : null}

          {proposal.clarifications.some((item) => !item.field.startsWith("algorithm.charter") && item.field !== "planner.scoped_result_binding") ? (
            <div className="cc-clarification">
              <strong>Restate the complete mission</strong>
              <ul>
                {proposal.clarifications.filter((item) => !item.field.startsWith("algorithm.charter") && item.field !== "planner.scoped_result_binding").map((item) => (
                  <li key={`${item.field}-${item.question}`}>{item.question}</li>
                ))}
              </ul>
              <p>
                Do not send a short fragment alone. Rewrite the full mission in the box on the left,
                include every missing detail above, then plan again. Ajenda will not merge partial
                answers into the previous plan.
              </p>
            </div>
          ) : null}

          {proposal.forbidden_actions.includes("gtm.email_send") ? (
            <p className="muted">
              <strong>Send is off</strong> for this mission (charter). Drafts stay in review until you allow sending.
            </p>
          ) : null}

          <div className="mission-card-actions">
            <button
              type="button"
              className="primary-button"
              disabled={!session || confirming || !proposal.ready_to_start}
              onClick={() => void handleConfirm()}
            >
              {confirming ? "Starting…" : "Start mission"}
            </button>
            <button
              type="button"
              className="ghost-button"
              disabled={loading}
              onClick={() => {
                setProposal(null);
              }}
            >
              {scopeBindingBlocked ? "Edit request (optional)" : "Revise request"}
            </button>
          </div>
          {scopeBindingBlocked ? (
            <p className="field-hint" role="status">
              Ajenda understood the objectives and prepared each local plan, but could not bind their results to separate
              acceptance evidence. This is an internal planning limitation. You do not need to rewrite the mission.
            </p>
          ) : null}
        </aside>
      ) : null}
      </section>

      {confirmed ? (
        <section className="panel success-panel">
          <h2>Mission created</h2>
          <p>
            Mission <code>{confirmed.mission_id}</code> is ready. Opening execution…
          </p>
          <Link className="action-link" to={`/missions/${confirmed.mission_id}`}>
            Continue to execution
          </Link>
        </section>
      ) : null}

      <section className="cc-mission-index" id="running">
        <div className="panel-heading-row">
          <div>
            <p className="cc-section-kicker">Mission activity</p>
            <h2>Recent missions</h2>
          </div>
          <button
            type="button"
            className="ghost-button"
            disabled={!session || listLoading}
            onClick={() => void refreshMissions()}
          >
            {listLoading ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        {missions.length === 0 ? (
          <p className="muted">No missions yet. Use a template or write a request above.</p>
        ) : (
          <ul className="mission-list">
            {missions.map((mission) => (
              <li className="mission-card" key={mission.mission_id}>
                <div className="mission-card-header">
                  <span id={mission.status === "planned" ? "staged" : mission.status === "completed" ? "history" : undefined} className={`status-pill status-${mission.status}`}>{mission.status === "planned" ? "staged" : mission.status}</span>
                  <time dateTime={mission.created_at}>{new Date(mission.created_at).toLocaleString()}</time>
                </div>
                <p className="mission-card-objective">{mission.objective}</p>
                {mission.scope_limits.length > 0 ? (
                  <p className="mission-card-meta">
                    <strong>Scope:</strong> {mission.scope_limits.join("; ")}
                  </p>
                ) : null}
                <div className="mission-card-actions">
                  <Link className="action-link" to={`/missions/${mission.mission_id}`}>
                    Open mission
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        )}
        <PageErrorAlert error={listError} className="inline-error compact-error" />
      </section>

    </main>
  );
}
