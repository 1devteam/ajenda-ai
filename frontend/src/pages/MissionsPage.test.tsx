import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MissionsPage from "./MissionsPage";
import { MISSION_PERMISSION_GROUPS } from "../config/missionPermissionGroups";
import { PREPARE_ACTION_OPTIONS, PERFORM_ACTION_OPTIONS, NEVER_DO_OPTIONS } from "../config/operatingCharter";
import type { CustomerSession } from "../types";

const auth = vi.hoisted(() => ({ session: null as CustomerSession | null }));
vi.mock("../auth/AuthProvider", () => ({ useAuth: () => auth }));
let root: Root;
let container: HTMLDivElement;
let requests: Record<string, unknown>[];
beforeEach(async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  auth.session = { tenantId: "tenant-a", authMode: "api_key", apiKey: "test-key", phase: "operational" };
  requests = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.includes("/v1/missions/compose")) {
      const body = JSON.parse(String(init.body));
      requests.push(body);
      const blocked = Array.isArray(body.allowed_actions) && !body.allowed_actions.includes("record.search");
      const scoped = body.instruction.includes("independent objective witness");
      return new Response(JSON.stringify({
        proposal_id: "p", interpretation_thread_id: "t", mission_brief: { objective: body.instruction, success_criteria: [], constraints: [] },
        planned_steps: [], missing_connections: [], forbidden_actions: [], allowed_actions: [],
        clarifications: scoped ? [{field:"planner.scoped_result_binding",question:"Result binding pending",reason:"scope"}] : blocked ? [{field:"algorithm.charter_blocked",question:"Permission denied",reason:"charter"}] : [],
        ready_to_start: !blocked && !scoped,
        composition: scoped ? {intent:{objective_scope_status:"complete",objective_scopes:[
          {scope_id:"scope-a",source_text:"Review two companies",intent:{requested_quantity:2}},
          {scope_id:"scope-b",source_text:"Review seven companies",intent:{requested_quantity:7}},
        ]},scoped_previews:[
          {scope_id:"scope-a",local_plan_ready:true,named_job_keys:["crm.read_records"]},
          {scope_id:"scope-b",local_plan_ready: body.instruction.includes("both ready"),named_job_keys:["crm.read_records"]}
        ]} : {}, assigned_verticals: [], jobs: [], selected_abilities: [],
      }), {status:200});
    }
    if (url.includes("/v1/missions")) return new Response(JSON.stringify({missions:[]}), {status:200});
    throw new Error("Unexpected request: " + url);
  }));
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
  await act(async () => root.render(<MemoryRouter><MissionsPage /></MemoryRouter>));
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); vi.unstubAllGlobals(); });
async function fill(value: string) {
  const input = container.querySelector("textarea")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", {bubbles:true}));
  });
}
async function submit() {
  await act(async () => container.querySelector("form")!.dispatchEvent(new Event("submit", {bubbles:true,cancelable:true})));
}
async function toggle(label: string) {
  const el=[...container.querySelectorAll("label")].find(e=>e.textContent?.includes(label))!.querySelector("input")!;
  await act(async () => el.click());
}
describe("mission permission selection", () => {
  it("covers each existing action exactly once and initially hides granular controls", async () => {
    const all = MISSION_PERMISSION_GROUPS.flatMap(group => [...group.actions]);
    const known = [...new Set([...PREPARE_ACTION_OPTIONS, ...PERFORM_ACTION_OPTIONS, ...NEVER_DO_OPTIONS].map(item => item.action))];
    expect([...all].sort()).toEqual([...known].sort());
    expect(new Set(all).size).toBe(all.length);
    await fill("Review existing CRM companies.");
    await toggle("Limit actions for this mission");
    expect(container.querySelectorAll('input[type="checkbox"]').length).toBe(7);
    await toggle("Internal read & analysis");
    await submit();
    expect(requests[0].allowed_actions).toEqual(MISSION_PERMISSION_GROUPS[0].actions);
    expect(requests[0].allowed_actions).not.toContain("crm.mutate");
    expect(requests[0].allowed_actions).not.toContain("gtm.email_send");
    for (const group of MISSION_PERMISSION_GROUPS.slice(1)) await toggle(group.label);
    await submit();
    expect(requests[1].allowed_actions).toEqual(all);
    await toggle("External actions");
    await submit();
    expect(requests[2].allowed_actions).toEqual(all.filter(a => !MISSION_PERMISSION_GROUPS[5].actions.includes(a)));
  });

  it("shows independent quantities without offering execution before result binding", async () => {
    await fill("independent objective witness");
    await submit();
    expect(container.textContent).toContain("Independent objectives reconstructed");
    expect(container.textContent).toContain("Quantity: 2");
    expect(container.textContent).toContain("Quantity: 7");
    expect(container.textContent).toContain("Local plan prepared");
    expect(container.textContent).toContain("Local capability or input needs attention");
    const start = [...container.querySelectorAll("button")].find(b => b.textContent?.trim() === "Start mission");
    expect(start?.disabled).toBe(true);
    expect(container.textContent).not.toContain("Restate the complete mission");
  });
  it("does not blame the operator when both local plans are ready but result binding is absent", async () => {
    await fill("independent objective witness both ready");
    await submit();
    expect(container.textContent).toContain("No executable plan yet");
    expect(container.textContent).toContain("This is an internal planning limitation");
    expect(container.textContent).toContain("You do not need to rewrite the mission");
    expect(container.textContent).not.toContain("Resolve the reported permission");
    expect(container.textContent).not.toContain("Executable combined plan");
    const start = [...container.querySelectorAll("button")].find(b => b.textContent?.trim() === "Start mission");
    expect(start?.disabled).toBe(true);
  });
  it("preserves omission and explicit empty and invalidates stale proposal", async () => {
    await fill("Review three existing companies from Ajenda internal CRM records.");
    await submit();
    expect(Object.hasOwn(requests[0], "allowed_actions")).toBe(false);
    await toggle("Limit actions for this mission");
    expect(container.querySelector(".cc-mission-brief")).toBeNull();
    await submit();
    expect(requests[1].allowed_actions).toEqual([]);
    expect(container.textContent).toContain("Blocked by governance");
    expect(container.textContent).not.toContain("Restate the complete mission");
    const advanced = [...container.querySelectorAll("button")].find(b => b.textContent?.includes("Advanced actions"))!;
    await act(async () => advanced.click());
    await toggle("Internal record search");
    await submit();
    expect(requests[2].allowed_actions).toEqual(["record.search"]);
    expect(requests[2].instruction).toEqual(requests[0].instruction);
    await toggle("Limit actions for this mission");
    await submit();
    expect(Object.hasOwn(requests[3], "allowed_actions")).toBe(false);
  });
});
