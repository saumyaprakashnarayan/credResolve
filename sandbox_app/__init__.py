"""
sandbox_app — Isolated Target Operations & Lending Services Sandbox

WHAT:  Realistic sample multi-service application (Collections Dashboard, Dialer,
       WhatsApp Notifications, Reports Export, Finance Reconciliation) with
       seeded DB data, structured JSONL logs, JSON configs, intentional bugs,
       compliance guardrails, and pytest verification tests.
WHY:   Satisfies Deliverable #4 ("A sample application or sandbox for
       demonstrating bug investigation and resolution") and proves the agent
       does real root-cause analysis against live artifacts rather than faking
       canned outputs.
WHERE: Read-only DB queries & log/code inspection read from `sandbox_app/`;
       code edits and `pytest` runs execute ONLY inside copied git workspaces
       under `.sandbox_runs/<case_id>/` so the template stays reproducible.
"""
