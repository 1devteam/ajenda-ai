// UI-only groupings of the existing action IDs. The server retains all authority.
export const MISSION_PERMISSION_GROUPS: ReadonlyArray<{
  label: string;
  description: string;
  actions: readonly string[];
}> = [
  {
    "label": "Internal read & analysis",
    "description": "Read existing records, memory, CRM, and internal evidence.",
    "actions": [
      "retrieval.hybrid_search",
      "record.search",
      "record.read",
      "knowledge.retrieve_current",
      "decision.recommend_next_action",
      "document.search",
      "document.read",
      "crm.read",
      "crm.observe",
      "crm.verify_effect",
      "calendar.read",
      "runtime.verify_controls",
      "analysis.evaluate_goal_progress"
    ]
  },
  {
    "label": "Public web research",
    "description": "Search and verify public information; no write requests.",
    "actions": [
      "web.research",
      "web.search",
      "web.page_read",
      "research.observe_contacts",
      "research.verify_public_candidates",
      "research.verify_public_identity",
      "research.synthesize_report",
      "sales.research",
      "crm.research"
    ]
  },
  {
    "label": "Connected account reads",
    "description": "Read existing connected records, calendars, inboxes, and profiles.",
    "actions": [
      "salesforce.soql_read",
      "provider.external_read",
      "linkedin.profile_read",
      "github.repo_read",
      "gtm.email_check",
      "google_calendar.events_read"
    ]
  },
  {
    "label": "Drafts & preparation",
    "description": "Prepare reports, drafts, recommendations, and reconciliation proposals.",
    "actions": [
      "sales.recommend_next_action",
      "gtm.email_draft",
      "sales.draft_followup",
      "document.generate",
      "crm.reconcile",
      "vertical.finance.prepare_reconciliation",
      "vertical.finance.prepare_invoice_drafts"
    ]
  },
  {
    "label": "Internal changes",
    "description": "Update records, CRM, qualification, enrichment, or financial data.",
    "actions": [
      "vertical.finance.sync_revenue",
      "gtm.crm_upsert",
      "crm.mutate",
      "record.write",
      "sales.log_activity",
      "sales.create_followup_task",
      "sales.qualify",
      "sales.score_lead",
      "gtm.lead_enrich"
    ]
  },
  {
    "label": "External actions",
    "description": "Send, publish, schedule, or use network tools that may have effects.",
    "actions": [
      "web.browser_session",
      "http.request",
      "gtm.email_send",
      "web.open_write",
      "gtm.social_publish",
      "webhook.dispatch",
      "calendar.create_event"
    ]
  }
];

export function togglePermissionGroup(
  selected: readonly string[], actions: readonly string[], enabled: boolean,
): string[] {
  const group = new Set(actions);
  return enabled ? [...new Set([...selected, ...actions])] : selected.filter(action => !group.has(action));
}
