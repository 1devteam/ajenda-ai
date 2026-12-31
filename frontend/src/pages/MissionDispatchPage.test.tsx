import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MissionDispatchPage from "./MissionDispatchPage";
import type { CustomerSession } from "../types";

const auth = vi.hoisted(() => ({ session: null as CustomerSession | null }));
vi.mock("../auth/AuthProvider", () => ({ useAuth: () => auth }));
let container: HTMLDivElement;
let root: Root;
let receipt: boolean;
let queueReceipt: boolean;
let blocked: boolean;
let foreignReceipt: boolean;
let queuedCount: number;
let materializationReads: number;
const missionId = "mission-a";
const taskId = "task-a";

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  auth.session = { tenantId: "tenant-a", authMode: "api_key", apiKey: "test-key", phase: "operational" };
  receipt = false;
  queueReceipt = false;
  blocked = false;
  foreignReceipt = false;
  queuedCount = 0;
  materializationReads = 0;
  const response = (data: unknown, status = 200) => new Response(JSON.stringify(data), {status});
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.endsWith("/lifecycle")) return response({
      mission: { mission_id: missionId, tenant_id: "tenant-a", objective: "New instruction", status: "planned" },
      intake: {allowed_actions: ["record.search"]},
      completeness: {has_plan:true,has_task_graph:true,has_materialization:true,has_runtime_admission:true},
      missing_next_steps: [], optional_closeout_steps: [],
    });
    if (url.endsWith("/runtime-task-materialization")) {
      expect(init.method ?? "GET").toBe("GET");
      materializationReads++;
      return receipt ? response({
        mission_id:missionId, tenant_id:"tenant-a",materialization_status:"materialized",
        created_execution_task_ids:[taskId],task_count:1,blockers:[],warnings:[],
      }) : response({detail:"not found"},404);
    }
    if (url.endsWith("/runtime-readiness")) return response({ready:true,readiness_status:"ready",blockers:[],warnings:[]});
    if (url.endsWith("/runtime-dispatch-readiness")) return response({
      mission_id:missionId,tenant_id:"tenant-a",queued_task_count:queuedCount,task_count:receipt ? 1 : 0,blockers:[],warnings:[],
      queue_admission_reference:queueReceipt ? {
        mission_id:missionId,tenant_id:foreignReceipt ? "tenant-b" : "tenant-a",admission_status:"admitted",admitted_execution_task_ids:[taskId],materialized_execution_task_ids:[taskId],
      } : null,
    });
    if (url.endsWith("/runtime-evidence") || url.endsWith("/deliverable")) return response({detail:"not found"},404);
    if (url.endsWith("/launch")) {
      if (blocked) return response({queued_task_ids:[],blockers:[{
        code:"runtime_task_preview_incomplete",message:"The selected node could not be materialized.",
      }]});
      receipt = true;
      queueReceipt = true;
      return response({queued_task_ids:[taskId],blockers:[]});
    }
    if (url.includes("/tasks/")) return response({status:"completed",metadata_json:{}});
    throw new Error("Unexpected request: "+url);
  }));
  container=document.createElement("div");document.body.append(container);root=createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount());container.remove();vi.unstubAllGlobals(); });
async function render() {
  await act(async () => root.render(<MemoryRouter initialEntries={[ "/missions/"+missionId+"/dispatch" ]}>
    <Routes><Route path="/missions/:missionId/dispatch" element={<MissionDispatchPage/>}/></Routes>
  </MemoryRouter>));
}
function state(label:string) {
  return Array.from(container.querySelectorAll(".dispatch-step")).find(n=>n.querySelector("strong")?.textContent===label)
    ?.querySelector(".dispatch-step-status")?.textContent;
}
async function start() {
  const button=Array.from(container.querySelectorAll("button")).find(n=>n.textContent==="Start execution")!;
  await act(async()=>button.click());
}
describe("mission launch receipts",()=>{
  it("reads persisted materialization and queue receipt even after tasks are no longer queued",async()=>{
    receipt=true;queueReceipt=true;
    await render();
    expect(materializationReads).toBeGreaterThan(0);
    expect(state("Task materialization")).toBe("complete");
    expect(state("Queue admission")).toBe("complete");
    expect(container.textContent).toContain("Materialized tasks");
  });
  it("refreshes the actual receipts after automatic launch",async()=>{
    await render();
    expect(state("Task materialization")).toBe("pending");
    await start();
    expect(state("Task materialization")).toBe("complete");
    expect(state("Queue admission")).toBe("complete");
  });
  it("does not turn queue green from a count alone or a foreign receipt",async()=>{
    queuedCount=2;
    await render();
    expect(state("Queue admission")).toBe("pending");
    expect(state("Task materialization")).toBe("pending");
  });
  it("does not trust a queue receipt belonging to another tenant",async()=>{
    receipt=true;queueReceipt=true;foreignReceipt=true;
    await render();
    expect(state("Task materialization")).toBe("complete");
    expect(state("Queue admission")).toBe("blocked");
  });
  it("shows actual failure instead of fabricated completion or a generic instruction",async()=>{
    blocked=true;
    await render();
    await start();
    expect(state("Task materialization")).toBe("pending");
    expect(state("Queue admission")).toBe("pending");
    expect(container.textContent).toContain("runtime_task_preview_incomplete");
    expect(container.textContent).toContain("The selected node could not be materialized.");
    expect(container.textContent).not.toContain("Mission launched");
  });
});
