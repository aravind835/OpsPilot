"""WhatsApp reminder sending through the messaging provider."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "..", "config", "whatsapp.json")


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def send_reminder(config, template, phone):
    tpl = config["templates"].get(template)
    if tpl is None:
        return {"sent": False, "error": "TEMPLATE_UNKNOWN", "template": template}
    if tpl["status"] != "APPROVED":
        return {"sent": False, "error": "TEMPLATE_NOT_APPROVED", "template": template,
                "template_status": tpl["status"]}
    return {"sent": True, "template": template, "phone": phone}


def template_status(config):
    return {name: tpl["status"] for name, tpl in config["templates"].items()}
