"""
sandbox_app/whatsapp_service.py — Customer WhatsApp Notification Worker

WHAT:  Selects WhatsApp template and formats outbound customer reminders.
WHY:   Provides a realistic config/operational issue ("Customers are not receiving
       WhatsApp messages") where code requests an unapproved template name
       (`payment_reminder_v3`) instead of the config-approved `payment_reminder_v2`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).resolve().parent / "config" / "whatsapp_config.json"


def load_whatsapp_config() -> dict[str, Any]:
    """Load approved Meta WhatsApp templates from config."""
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def build_reminder_payload(customer_id: str, amount_due: float, template_name: str = "payment_reminder_v3") -> dict[str, Any]:
    """Validate template approval and prepare outbound message payload."""
    cfg = load_whatsapp_config()
    approved = cfg.get("approved_templates", {})
    if template_name not in approved or approved[template_name].get("status") != "APPROVED":
        return {
            "sent": False,
            "error_code": "ERR_WA_TEMPLATE_404",
            "reason": f"Template '{template_name}' is not approved in whatsapp_config.json",
            "suggested_template": cfg.get("default_template"),
        }
    return {
        "sent": True,
        "customer_id": customer_id,
        "template": template_name,
        "amount_due": round(amount_due, 2),
    }
